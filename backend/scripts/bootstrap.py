"""Seed catalog + release-note documents, then poll all 4 live sources once.
Usage (from backend/):  python scripts/bootstrap.py
Prints measured per-source counts (also written to ../results/live-ingestion.json).
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import ingestion  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402
from app.seed import seed_documents  # noqa: E402


def main():
    init_db()
    db = SessionLocal()
    ingestion.seed_catalog(db)
    print("documents seeded:", seed_documents(db))
    results = {}
    for src in ["FRED", "BLS", "ECB", "WorldBank"]:
        results[src] = ingestion.poll_source(db, src)
        print(src, results[src])
    from app.models import Observation
    from sqlalchemy import func
    counts = dict(db.query(Observation.source_name, func.count(Observation.id)).group_by(Observation.source_name).all())
    total = db.query(Observation).count()
    print("counts:", counts, "total:", total)
    out = {"poll": results, "counts": counts, "total": total}
    path = os.path.join(os.path.dirname(__file__), "..", "..", "results", "live-ingestion.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(out, open(path, "w"), indent=2)
    return out


if __name__ == "__main__":
    main()
