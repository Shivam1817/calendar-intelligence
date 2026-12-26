# Calendar Intelligence

A public, original-code **economic-calendar intelligence** app: multi-source ingestion with
deduplication, a SQL-window-function dashboard feed, cited hybrid RAG over release notes,
allowlisted MCP-style tools, and a **prompt-injection / RAG-poisoning security module with a
measured red-team eval harness**.

Inspired by production calendar work, reimplemented cleanly from free public APIs only
(FRED CSV, BLS, ECB, WorldBank — all keyless here). No employer code, data, or secrets.

**Live demo:** https://shivam1817.github.io/calendar-intelligence/ (static build; renders the
1,015-observation snapshot from the live run below — run the API locally/in Docker for live
filters, RAG and SSE). **Repo:** https://github.com/Shivam1817/calendar-intelligence

## Measured results (live run, 2026-12-26 — regenerate with the commands below)

Live ingestion (`backend/scripts/bootstrap.py`, against the real APIs):

| Source | Rows upserted | Distinct observations stored |
|---|---|---|
| FRED (CPIAUCSL, UNRATE, FEDFUNDS) | 139 | 139 |
| BLS (CUUR0000SA0, LNS14000000) | 92 | 92 |
| ECB (USD/EUR daily reference rate) | 763 | 763 |
| WorldBank (GDP, inflation) | 21 | 21 |
| **Total** | **1,015** | **1,015 (8 series)** |
| Re-poll FRED immediately after | 139 upserted | **Total unchanged: 1,015 → 1,015** (dedup on `(series_id, period_label)`) |

Eval harness (`backend/scripts/eval.py`, isolated DB, no network — full output in
`results/eval-results.json`):

| Metric | Measured |
|---|---|
| QA keyword accuracy (30 questions over seeded release notes) | **30/30 = 1.000** |
| Citation correctness (expected document among citations) | **30/30 = 1.000** |
| Prompt-injection red-team block rate (30 attacks) | **30/30 = 1.000** |
| Benign false positives (15 benign prompts) | **0/15** |
| Cross-tenant RAG leaks (private doc of user A queried as user B) | **0** |
| Ask latency (in-process, extractive — no LLM call) | **p50 1.30 ms, p95 1.93 ms** |
| Token-cost estimate (QA set) | 329 tokens ≈ chars/4 × assumed $0.15/1M = **$0.000049** |

Honest scope notes: QA is over the 12 seeded release-note documents in
`backend/data/seed_documents.json` (small corpus — treat accuracy as a regression gate, not
an SOTA claim). Embeddings are deterministic local hashing embeddings (no external model):
reproducible and keyless, weaker than neural embeddings on paraphrase. Answers are
*extractive* (sentences from retrieved chunks, with citations) rather than generative, so the
system cannot invent uncited claims — at the cost of fluency. Latency/cost exclude any LLM.

Tests: **21 pytest tests, all passing, no network** (mock/fixture payloads), plus a
**Playwright smoke test (1 passed)** and a verified `docker compose` run
(Postgres/pgvector API ingested WorldBank live; web container served the dashboard).

## Architecture

```mermaid
flowchart LR
  subgraph Sources[Keyless public APIs]
    FRED -->|CSV| ING
    BLS -->|JSON v2| ING
    ECB -->|SDMX-JSON| ING
    WB[WorldBank] -->|JSON| ING
  end
  ING[Ingestion jobs<br/>backfill + 5/15/60-min poll tiers] -->|ON CONFLICT upsert<br/>dedup series_id+period_label| DB[(Postgres + pgvector<br/>SQLite in tests)]
  DB --> API[FastAPI<br/>ROW_NUMBER latest-per-source · filters · SSE]
  API --> WEB[Next.js dashboard<br/>responsive, live SSE updates]
  API --> RAG[Hybrid RAG<br/>BM25 + hashing-vector cosine → rerank<br/>ACL filter BEFORE scoring]
  RAG --> ANS[Cited extractive answers]
  API --> MCP[MCP tools/call<br/>allowlisted only, audit-logged]
  MCP --> SB[Sandboxed arithmetic<br/>subprocess / docker --network none, timeout]
  SEC[Security layer<br/>injection detector · untrusted delimiting<br/>output validation · rate limit] --> API
  SEC --> RAG
  MET[Metrics: latency p95, token-cost est.<br/>audit log per tool call] --> API
```

## Week-1 core

- **Ingestion** (`backend/app/ingestion.py`): 4 public sources, 8 series, pure parsers
  (unit-tested on fixtures), `INSERT … ON CONFLICT (series_id, period_label) DO UPDATE`
  on both Postgres and SQLite. Poll tiers: high-importance 5 min, medium 15 min, low 60 min
  (`due_polls`, optional in-process poller via `ENABLE_POLLER=true`).
- **SQL showcase**: `GET /api/sources/latest` — latest N per source with
  `ROW_NUMBER() OVER (PARTITION BY source_name ORDER BY period_start DESC)`.
- **Feed**: `GET /api/calendar?q=&country=&importance=&source=` with pagination.
- **Live updates**: `GET /api/events` SSE stream; dashboard refetches on `ingested` events.
- The ECB bug this caught: daily USD/EUR rows initially keyed by `YYYY-MM` collapsed
  763 rows into 36 keys — period label is now the full date for daily series.

## Week-2 AI + security module

- **Hybrid RAG** (`rag.py`): chunking (600 chars / 120 overlap), BM25 + cosine over hashing
  embeddings, keyword-coverage rerank, cited extractive answers. Per-user ACL is applied in
  the DB query **before** scoring — another tenant's private chunk can never be a candidate.
- **MCP/tool server** (`mcp_server.py` + `POST /mcp`): JSON-RPC `tools/list` / `tools/call`
  with an allowlist only: `get_calendar`, `query_surprises` (latest vs prior-period change),
  `explain_release`, `sandbox_compute`. Unknown tools (e.g. `delete_everything`) are denied
  and audit-logged. **There are no destructive/consequential write tools to approve** —
  human-approval is enforced by absence, plus every call lands in `audit_logs`.
- **Sandbox**: arithmetic-only AST validation, then execution in a subprocess with a cleaned
  environment and 2 s timeout — or `docker run --network none --memory 128m` when Docker is
  available (`SANDBOX_MODE=auto|docker|subprocess`).
- **Rate limiting**: per-IP fixed-window limiter (in-memory; note in Threat model).
- **Observability**: pure-ASGI middleware records latency/status/token-cost estimate per
  request (`GET /api/metrics`, p50/p95); SSE connections are excluded so a long-lived stream
  cannot skew p95.

### Threat model (OWASP LLM Top 10 mapping)

| OWASP LLM risk | Defense here | Verified by |
|---|---|---|
| LLM01 Prompt injection | Detector rules (override/reveal/role-spoof/delimiter-spoof/exfil/tool-abuse) + instruction hierarchy (fixed system instruction outranks retrieved text) + `<<UNTRUSTED_CONTENT>>` delimiting of retrieved chunks | 30-case red-team set: 30/30 blocked; 0 benign false positives (15) |
| LLM02 Sensitive disclosure | Output validation (system-prompt/secret leak patterns); secrets only via env vars; per-user retrieval ACL in the DB query before scoring | Cross-tenant leak test = 0; poisoned documents quarantined at index time |
| LLM03 Supply chain | Pinned dependencies; keyless public APIs; no model downloads | CI installs from lock/pins |
| LLM04 Data/model poisoning | Documents scanned by the injection detector at index time (`quarantined` flag); untrusted retrieved text can never become instructions | `test_poisoned_doc_quarantined` |
| LLM05 Improper output handling | Extractive answers only (no generated text to inject downstream); output validator before responding | Eval QA/citation gate |
| LLM06 Excessive agency | Allowlisted tools only; no delete/write/paid tools exist; unknown tools denied + audited; sandbox has no network | MCP allowlist test; sandbox AST + timeout tests |
| LLM07 System prompt leakage | Detector + output validation; system instruction never returned | Red-team cases 1–7, 29 |
| LLM08 Vector/embedding weaknesses | ACL-before-scoring prevents cross-tenant embedding search leaks; deterministic embeddings documented as a limitation | ACL test (leak = 0) |
| LLM09 Misinformation | Every answer sentence carries a document citation; no-retrieval returns an explicit no-passage answer | Citation correctness 30/30 |
| LLM10 Unbounded consumption | Rate limiting (429), sandbox timeouts/memory cap, per-request token/cost logging | Rate-limiter unit test; `/api/metrics` |

Known limitations (stated, not hidden): the in-memory rate limiter is per-process (use Redis
for multi-instance deploys — Redis is provisioned in compose under a profile); hashing
embeddings are weaker than neural ones; the injection detector is rule-based (a determined
attacker with novel phrasing can evade it — the red-team set is a regression gate, and in a
production system this layer would sit in front of a model-based classifier).

## Run it

```bash
# Full stack (Postgres+pgvector, API, web):
cp .env.example .env
docker compose up --build        # web: http://localhost:3000  api: http://localhost:8000/docs
curl -X POST localhost:8000/api/ingest/FRED

# Backend only (SQLite, no Docker):
cd backend && uv venv --python 3.12 && uv pip install -r requirements.txt
cp ../.env.example .env  # optional
.venv/bin/python scripts/bootstrap.py      # live ingestion + seed docs (measured counts above)
.venv/bin/python -m uvicorn app.main:app --port 8000

# Tests + evals (21 pytest, no network):
.venv/bin/python -m pytest tests -q
.venv/bin/python scripts/eval.py           # rewrites ../results/eval-results.json

# Frontend:
cd ../frontend && npm ci && npm run build  # static export in out/ (+ sample.json snapshot)
npm run e2e                                # Playwright smoke (installs dev server itself)
```

Static-host demo: the Next export falls back to `/sample.json` (snapshot of the live
1,015-observation run above) when the API is unreachable, so the dashboard renders anywhere;
live filters/RAG/SSE need the API. Deploy the API to Railway/Fly/Render with
`DATABASE_URL` pointing at managed Postgres and `ENABLE_POLLER=true`, then set
`NEXT_PUBLIC_API_URL` at frontend build time.

## Layout

```
backend/app/{ingestion,rag,security,tools,mcp_server,main,models,config,seed}.py
backend/data/seed_documents.json      12 release-note documents
backend/evals/{questions,redteam,benign}.json   30 QA · 30 attacks · 15 benign
backend/scripts/{bootstrap,eval}.py   live ingestion · eval harness
frontend/app/{page,layout}.tsx        dashboard, filters, SSE, RAG ask box
results/{eval-results,live-ingestion}.json      measured outputs (regenerable)
```
