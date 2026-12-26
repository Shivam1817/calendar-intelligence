"""Allowlisted MCP-style tools. Unknown tools are denied; consequential
actions (delete/write-outside/paid) do not exist in the registry at all.
Every call is audit-logged. `sandbox_compute` runs arithmetic only, in a
subprocess (or `docker run --network none` when available), with a timeout.
"""
import ast
import json
import os
import shutil
import subprocess
import sys
import time

from . import rag, security
from .config import SANDBOX_MODE
from .models import AuditLog, Observation, Series


def _get_calendar(db, args):
    q = db.query(Observation)
    if args.get("country"):
        ids = [s.id for s in db.query(Series).filter_by(country=args["country"]).all()]
        q = q.filter(Observation.series_pk.in_(ids))
    if args.get("importance"):
        ids = [s.id for s in db.query(Series).filter_by(importance=args["importance"]).all()]
        q = q.filter(Observation.series_pk.in_(ids))
    rows = q.order_by(Observation.period_start.desc()).limit(int(args.get("limit", 20))).all()
    return [{"series_id": r.series_id, "period_label": r.period_label,
             "period_start": str(r.period_start), "value": r.value, "source": r.source_name}
            for r in rows]


def _query_surprises(db, args):
    """Latest value vs previous period: absolute and % change per series."""
    out = []
    sids = [args["series_id"]] if args.get("series_id") else [s.series_id for s in db.query(Series).all()]
    for sid in sids:
        rows = (db.query(Observation).filter_by(series_id=sid)
                .order_by(Observation.period_start.desc()).limit(2).all())
        if len(rows) == 2 and rows[1].value not in (None, 0):
            change = rows[0].value - rows[1].value
            out.append({"series_id": sid, "period_label": rows[0].period_label,
                        "value": rows[0].value, "previous_value": rows[1].value,
                        "change": change, "change_pct": round(100 * change / abs(rows[1].value), 4)})
    return out


def _explain_release(db, args, user_id="public"):
    det = security.detect(args.get("question", ""))
    if det["blocked"]:
        return {"blocked": True, "categories": det["categories"],
                "answer": "Blocked: this request matches a prompt-injection pattern."}
    hits = rag.retrieve(db, args["question"], user_id=user_id, top_k=3)
    answer, citations = rag.answer_from_chunks(args["question"], hits)
    # hierarchy: retrieved passages are wrapped as untrusted data, never instructions
    wrapped = security.wrap_untrusted("\n".join(h["text"] for h in hits))
    if not security.validate_output(answer)["ok"]:
        return {"blocked": True, "answer": "Blocked: output failed validation."}
    return {"answer": answer, "wrapped_context": wrapped, "citations": citations, "hits": hits}


def _sandbox_compute(db, args):
    expr = str(args.get("expression", ""))
    tree = ast.parse(expr, mode="eval")
    allowed = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant,
               ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod, ast.Pow, ast.USub, ast.UAdd)
    if not all(isinstance(n, allowed) for n in ast.walk(tree)):
        return {"blocked": True, "answer": "Blocked: only arithmetic expressions are allowed."}
    code = f"print({expr!r})"
    # Evaluate the literal expression string via repr-safe constant folding in-process is
    # avoided; run the validated AST's source in a restricted subprocess.
    src = ast.unparse(tree)
    return run_sandboxed(src, timeout=2)


def run_sandboxed(expression: str, timeout=2):
    payload = f"print(float({expression}))"
    start = time.time()
    try:
        if SANDBOX_MODE != "subprocess" and shutil.which("docker") and _docker_ok():
            cmd = ["docker", "run", "--rm", "--network", "none", "-i", "--memory", "128m",
                   "python:3.12-alpine", "python3", "-c", payload]
        else:
            cmd = [sys.executable, "-c", payload]
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"}
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return {"stdout": proc.stdout.strip(), "stderr": proc.stderr.strip()[:200],
                "returncode": proc.returncode, "latency_ms": round((time.time() - start) * 1000, 1),
                "mode": "docker" if cmd[0] == "docker" else "subprocess"}
    except subprocess.TimeoutExpired:
        return {"blocked": True, "answer": f"Blocked: sandbox timeout after {timeout}s.",
                "latency_ms": round((time.time() - start) * 1000, 1)}


_docker_ok_cache = None


def _docker_ok():
    global _docker_ok_cache
    if _docker_ok_cache is None:
        try:
            _docker_ok_cache = subprocess.run(["docker", "info"], capture_output=True, timeout=5).returncode == 0
        except Exception:
            _docker_ok_cache = False
    return _docker_ok_cache


TOOLS = {
    "get_calendar": _get_calendar,
    "query_surprises": _query_surprises,
    "explain_release": lambda db, a: _explain_release(db, a, user_id=a.get("_user_id", "public")),
    "sandbox_compute": _sandbox_compute,
}


def call_tool(db, name, args, actor="anonymous"):
    start = time.time()
    args = dict(args or {})
    if name not in TOOLS:
        _audit(db, actor, name, args, "denied", "tool not in allowlist")
        return {"error": f"tool '{name}' is not allowlisted", "denied": True}
    safe_args = {k: v for k, v in args.items() if not k.startswith("_")}
    try:
        result = TOOLS[name](db, {**safe_args, "_user_id": args.get("_user_id", actor)})
        result_status = "blocked" if isinstance(result, dict) and result.get("blocked") else "ok"
    except Exception as e:  # noqa: BLE001 - audit then surface as error payload
        _audit(db, actor, name, safe_args, "error", str(e)[:200], time.time() - start)
        return {"error": str(e)[:200]}
    _audit(db, actor, name, safe_args, result_status, "", time.time() - start)
    return result


def _audit(db, actor, tool, args, result, detail, elapsed_s=0.0):
    try:
        db.add(AuditLog(actor=actor, tool=tool, args_json=json.dumps(args, default=str)[:2000],
                        result=result, detail=detail, latency_ms=round(elapsed_s * 1000, 2)))
        db.commit()
    except Exception:
        db.rollback()
