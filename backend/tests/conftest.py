import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["DATABASE_URL"] = "sqlite:///./test_calendar.db"
os.environ["SANDBOX_MODE"] = "subprocess"
for suffix in ("", "-wal", "-shm"):
    try:
        os.remove("./test_calendar.db" + suffix)
    except FileNotFoundError:
        pass

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import ingestion  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402
from app.main import app, index_document  # noqa: E402
from app.seed import seed_documents  # noqa: E402


@pytest.fixture(scope="module")
def db():
    init_db()
    s = SessionLocal()
    ingestion.seed_catalog(s)
    seed_documents(s)
    # fixture observations (no network)
    rows = [
        {"series_id": "CPIAUCSL", "period_label": "2025-11", "period_start": ingestion._d(2025, 11), "value": 320.0},
        {"series_id": "CPIAUCSL", "period_label": "2025-12", "period_start": ingestion._d(2025, 12), "value": 322.5},
        {"series_id": "UNRATE", "period_label": "2025-12", "period_start": ingestion._d(2025, 12), "value": 4.6},
        {"series_id": "UNRATE", "period_label": "2025-11", "period_start": ingestion._d(2025, 11), "value": 4.4},
        {"series_id": "EXR.D.USD.EUR.SP00.A", "period_label": "2025-12", "period_start": ingestion._d(2025, 12), "value": 1.08},
    ]
    ingestion.upsert_observations(s, "FRED", rows)
    yield s
    s.close()


@pytest.fixture(scope="module")
def client(db):
    return TestClient(app, raise_server_exceptions=True)
