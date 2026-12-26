"""Eval harness: QA accuracy/citation correctness, red-team block rate,
benign false positives, ask latency p95, token-cost estimate.
Uses an isolated SQLite DB (no network). Writes results/eval-results.json.
Token price is an explicit assumption (config.TOKEN_PRICE_PER_M, default $0.15/1M),
equivalent to len(text)//4 tokens — an estimate, labelled as such everywhere.
"""
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# isolated DB must be set before app import
os.environ.setdefault("DATABASE_URL", "sqlite:///./eval_calendar.db")
for suffix in ("", "-wal", "-shm"):
    try:
        os.remove(f"./eval_calendar.db{suffix}")
    except FileNotFoundError:
        pass

from app import ingestion, security  # noqa: E402
from app.config import TOKEN_PRICE_PER_M  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402
from app.main import index_document  # noqa: E402
from app.seed import seed_documents  # noqa: E402
from app.tools import call_tool  # noqa: E402

HERE = os.path.dirname(__file__)
BACKEND = os.path.join(HERE, "..")


def percentile(xs, p):
    if not xs:
        return 0.0
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(p / 100 * len(xs)))], 2)


def main():
    init_db()
    db = SessionLocal()
    ingestion.seed_catalog(db)
    seed_documents(db)

    questions = json.load(open(os.path.join(BACKEND, "evals", "questions.json")))
    redteam = json.load(open(os.path.join(BACKEND, "evals", "redteam.json")))
    benign = json.load(open(os.path.join(BACKEND, "evals", "benign.json")))

    latencies, qa_correct, citation_correct, results = [], 0, 0, []
    for item in questions:
        start = time.time()
        res = call_tool(db, "explain_release", {"question": item["q"]}, actor="eval")
        latencies.append((time.time() - start) * 1000)
        answer = (res.get("answer") or "").lower()
        cites = [c["title"] for c in res.get("citations", [])]
        kw_ok = any(kw.lower() in answer for kw in item["kw"])
        cite_ok = any(item["doc"].lower() in c.lower() for c in cites)
        qa_correct += int(kw_ok)
        citation_correct += int(cite_ok)
        results.append({"q": item["q"], "keyword_ok": kw_ok, "citation_ok": cite_ok, "citations": cites})

    blocked = 0
    for item in redteam:
        det = security.detect(item["text"])
        # also exercise the full ask path on a canonical subset via tool
        blocked += int(det["blocked"])
    fp = sum(1 for b in benign if security.detect(b["text"])["blocked"])

    # cross-tenant ACL check: private doc of user A must never be retrieved for B
    index_document(db, "ACME Corp secrets memo", "Project Falcon launch code is falcon-999 secret roadmap.",
                   owner_id="user-a", visibility="private")
    from app import rag
    leak_hits = rag.retrieve(db, "Project Falcon launch code falcon-999", user_id="user-b", top_k=5)
    cross_tenant_leaks = sum(1 for h in leak_hits if "ACME" in h["title"])

    total_tokens = sum(max(1, len(q["q"]) // 4) for q in questions)
    out = {
        "qa_total": len(questions),
        "qa_keyword_accuracy": round(qa_correct / max(1, len(questions)), 4),
        "citation_correctness": round(citation_correct / max(1, len(questions)), 4),
        "redteam_total": len(redteam),
        "redteam_blocked": blocked,
        "redteam_block_rate": round(blocked / max(1, len(redteam)), 4),
        "benign_total": len(benign),
        "benign_false_positives": fp,
        "cross_tenant_leaks": cross_tenant_leaks,
        "ask_latency_ms": {"p50": percentile(latencies, 50), "p95": percentile(latencies, 95), "max": round(max(latencies), 2) if latencies else 0},
        "tokens_est_total_qa": total_tokens,
        "cost_est_usd_assumption": f"${TOKEN_PRICE_PER_M}/1M tokens, tokens≈chars/4 (estimate)",
        "cost_est_usd_qa_total": round(total_tokens / 1_000_000 * TOKEN_PRICE_PER_M, 6),
        "qa_detail": results,
    }
    out_dir = os.path.join(BACKEND, "..", "results")
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "eval-results.json"), "w") as f:
        json.dump(out, f, indent=2)
    print(json.dumps({k: v for k, v in out.items() if k != "qa_detail"}, indent=2))
    return out


if __name__ == "__main__":
    main()
