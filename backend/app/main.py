import asyncio
import json
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import text

from . import ingestion, rag, security, tools as toolmod
from .config import POLLER_ENABLED, RATE_LIMIT_PER_MIN, TOKEN_PRICE_PER_M
from .db import SessionLocal, get_db, init_db
from .models import AuditLog, Chunk, Document, Observation, RequestMetric, Series, Source

init_db()


class RateLimiter:
    """Fixed-window per-IP limiter (in-memory; swap for Redis in multi-instance deploys)."""

    def __init__(self, per_min):
        self.per_min = per_min
        self.hits = {}

    def allow(self, key, now=None):
        now = now or time.time()
        q = self.hits.setdefault(key, deque())
        while q and q[0] < now - 60:
            q.popleft()
        if len(q) >= self.per_min:
            return False
        q.append(now)
        return True


limiter = RateLimiter(RATE_LIMIT_PER_MIN)
_sse_queues = []

# poller state: source -> epoch minutes of last run
_last_poll = {}


async def _poller():
    while True:
        try:
            now_min = time.time() / 60
            tmp = {k: v / 60 for k, v in _last_poll.items()}
            for name in ingestion.due_polls(tmp, now_min):
                db = SessionLocal()
                try:
                    ingestion.seed_catalog(db)
                    ingestion.poll_source(db, name)
                    _last_poll[name] = time.time()
                    await _broadcast({"type": "ingested", "source": name})
                except Exception:
                    pass
                finally:
                    db.close()
        except Exception:
            pass
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app):
    try:  # seed catalog + release-note docs once, so a fresh deploy answers questions
        from .seed import seed_documents
        _db = SessionLocal(); ingestion.seed_catalog(_db); seed_documents(_db); _db.close()
    except Exception:
        pass
    task = asyncio.create_task(_poller()) if POLLER_ENABLED else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="Calendar Intelligence", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class ObservabilityMiddleware:
    """Pure ASGI middleware (BaseHTTPMiddleware buffers SSE streams, so it
    cannot be used here). Records latency/status/token-cost per request."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start = time.time()
        ip = (scope.get("client") or ["unknown"])[0]
        path = scope.get("path", "")
        if not limiter.allow(ip):
            resp = JSONResponse({"error": "rate limit exceeded"}, status_code=429)
            await resp(scope, receive, send)
            return
        status = {"code": 200}
        tokens = {"n": 0}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status["code"] = message.get("status", 200)
                headers = [(k, v) for k, v in message.get("headers", []) if k != b"x-tokens-est"]
                for k, v in message.get("headers", []):
                    if k == b"x-tokens-est":
                        tokens["n"] = int(v.decode() or 0)
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            if path != "/api/events":  # long-lived stream: recording on close would skew p95
                latency_ms = round((time.time() - start) * 1000, 2)
                try:
                    db = SessionLocal()
                    db.add(RequestMetric(method=scope.get("method", "GET"), path=path[:256],
                                         status=status["code"], latency_ms=latency_ms,
                                         tokens_est=tokens["n"],
                                         cost_est_usd=tokens["n"] / 1_000_000 * TOKEN_PRICE_PER_M))
                    db.commit(); db.close()
                except Exception:
                    pass


app.add_middleware(ObservabilityMiddleware)


async def _broadcast(payload):
    for q in list(_sse_queues):
        q.put_nowait(payload)


@app.get("/health")
def health():
    return {"status": "ok", "service": "calendar-intelligence"}


@app.get("/api/sources")
def sources(db=Depends(get_db)):
    ingestion.seed_catalog(db)
    return [{"name": s.name, "base_url": s.base_url, "poll_tier": s.poll_tier,
             "series_count": db.query(Series).filter_by(source_id=s.id).count()} for s in db.query(Source).all()]


@app.get("/api/sources/latest")
def latest_per_source(limit_per_source: int = Query(5, ge=1, le=50), db=Depends(get_db)):
    """SQL showcase: latest N rows per source via ROW_NUMBER() window function."""
    sql = text("""
        SELECT series_id, source_name, period_label, period_start, value, rn FROM (
          SELECT series_id, source_name, period_label, period_start, value,
                 ROW_NUMBER() OVER (PARTITION BY source_name ORDER BY period_start DESC) AS rn
          FROM observations
        ) t WHERE rn <= :n ORDER BY source_name, period_start DESC
    """)
    rows = db.execute(sql, {"n": limit_per_source}).mappings().all()
    out = {}
    for r in rows:
        out.setdefault(r["source_name"], []).append(
            {k: (str(v) if k == "period_start" else v) for k, v in dict(r).items() if k != "rn"})
    return {"limit_per_source": limit_per_source, "sources": out}


@app.get("/api/calendar")
def calendar(q: str = "", country: str = "", importance: str = "", source: str = "",
             limit: int = Query(50, ge=1, le=500), offset: int = 0, db=Depends(get_db)):
    query = db.query(Observation)
    if source:
        query = query.filter(Observation.source_name == source)
    if country or importance:
        sq = db.query(Series)
        if country:
            sq = sq.filter(Series.country == country)
        if importance:
            sq = sq.filter(Series.importance == importance)
        query = query.filter(Observation.series_pk.in_([s.id for s in sq.all()]))
    if q:
        ids = [s.id for s in db.query(Series).filter(Series.name.ilike(f"%{q}%")).all()]
        query = query.filter(Observation.series_pk.in_(ids) | Observation.series_id.ilike(f"%{q}%"))
    total = query.count()
    rows = query.order_by(Observation.period_start.desc()).offset(offset).limit(limit).all()
    return {"total": total, "limit": limit, "offset": offset, "items": [
        {"series_id": r.series_id, "source": r.source_name, "period_label": r.period_label,
         "period_start": str(r.period_start), "value": r.value} for r in rows]}


@app.post("/api/ingest/{source_name}")
async def ingest(source_name: str, db=Depends(get_db)):
    if source_name not in ingestion.SOURCE_URLS:
        return JSONResponse({"error": "unknown source"}, status_code=404)
    ingestion.seed_catalog(db)
    result = ingestion.poll_source(db, source_name)
    _last_poll[source_name] = time.time()
    await _broadcast({"type": "ingested", "source": source_name, "result": result})
    return result


@app.get("/api/events")
async def events(request: Request):
    queue: asyncio.Queue = asyncio.Queue()
    _sse_queues.append(queue)

    async def gen():
        try:
            yield "data: " + json.dumps({"type": "connected", "at": datetime.now(timezone.utc).isoformat()}) + "\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=15)
                    yield "data: " + json.dumps(payload) + "\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            if queue in _sse_queues:
                _sse_queues.remove(queue)

    return StreamingResponse(gen(), media_type="text/event-stream")


class AskRequest(BaseModel):
    question: str
    user_id: str = "public"
    top_k: int = 5


@app.post("/api/ask")
def ask(req: AskRequest, db=Depends(get_db)):
    result = toolmod.call_tool(db, "explain_release",
                               {"question": req.question, "_user_id": req.user_id}, actor=req.user_id)
    tokens = max(1, len(req.question) // 4)
    return JSONResponse(result, headers={"x-tokens-est": str(tokens)})


class DocIn(BaseModel):
    title: str
    text: str
    user_id: str = "public"
    visibility: str = "public"


def index_document(db, title, text, owner_id="public", visibility="public", source_ref=""):
    det = security.detect(text)
    doc = Document(title=title, source_ref=source_ref, owner_id=owner_id,
                   visibility=visibility, quarantined=1 if det["blocked"] else 0)
    db.add(doc); db.flush()
    for i, chunk in enumerate(rag.chunk_text(text)):
        db.add(Chunk(document_id=doc.id, chunk_index=i, text=chunk,
                     embedding=json.dumps(rag.embed(chunk)), owner_id=owner_id, visibility=visibility))
    db.commit()
    return {"document_id": doc.id, "chunks": len(rag.chunk_text(text)),
            "quarantined": bool(det["blocked"]), "categories": det["categories"]}


@app.post("/api/documents")
def add_document(doc: DocIn, db=Depends(get_db)):
    if doc.visibility not in ("public", "private"):
        return JSONResponse({"error": "visibility must be public|private"}, status_code=422)
    return index_document(db, doc.title, doc.text, doc.user_id, doc.visibility)


@app.post("/mcp")
def mcp(payload: dict, db=Depends(get_db)):
    from .mcp_server import handle
    return handle(db, payload)


@app.get("/api/metrics")
def metrics(db=Depends(get_db)):
    rows = db.query(RequestMetric).order_by(RequestMetric.latency_ms.desc()).all()
    lat = sorted(r.latency_ms for r in rows)
    def pct(p):
        return round(lat[min(len(lat) - 1, int(p / 100 * len(lat)))], 2) if lat else 0.0
    return {"requests": len(rows), "latency_ms": {"p50": pct(50), "p95": pct(95), "max": round(max(lat), 2) if lat else 0},
            "tokens_est_total": sum(r.tokens_est for r in rows),
            "cost_est_usd_total": round(sum(r.cost_est_usd for r in rows), 6),
            "token_price_per_m_usd_assumption": TOKEN_PRICE_PER_M}


@app.get("/api/audit")
def audit(limit: int = Query(50, ge=1, le=500), db=Depends(get_db)):
    rows = db.query(AuditLog).order_by(AuditLog.id.desc()).limit(limit).all()
    return [{"id": r.id, "actor": r.actor, "tool": r.tool, "result": r.result,
             "detail": r.detail, "latency_ms": r.latency_ms,
             "created_at": r.created_at.isoformat() if r.created_at else None} for r in rows]
