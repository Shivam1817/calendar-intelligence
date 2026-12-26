from app import ingestion


def test_parse_fred_csv():
    rows = ingestion.parse_fred_csv("observation_date,CPIAUCSL\n2025-11-01,320.1\n2025-12-01,.\n2026-01-01,325.0\n", "CPIAUCSL")
    assert [r["value"] for r in rows] == [320.1, 325.0]


def test_parse_bls_json():
    payload = {"Results": {"series": [{"seriesID": "CUUR0000SA0", "data": [
        {"year": "2025", "period": "M12", "periodName": "December", "value": "324.054", "footnotes": [{}]},
        {"year": "2025", "period": "M11", "periodName": "November", "value": "-", "footnotes": [{"code": "X"}]},
    ]}]}}
    rows = ingestion.parse_bls_json(payload, "CUUR0000SA0")
    assert len(rows) == 1 and rows[0]["period_label"] == "2025-12"


def test_parse_worldbank_json():
    payload = [{"page": 1}, [{"date": "2024", "value": 29.0}, {"date": "2025", "value": None}]]
    rows = ingestion.parse_worldbank_json(payload, "NY.GDP.MKTP.CD")
    assert len(rows) == 1 and rows[0]["value"] == 29.0


def test_parse_ecb_json():
    payload = {
        "structure": {"dimensions": {"observation": [
            {"id": "TIME_PERIOD", "values": [{"id": "2025-12-01"}, {"id": "2025-12-02"}]}]}},
        "dataSets": [{"series": {"0:0:0": {"observations": {"0": [1.08], "1": [1.09]}}}}],
    }
    rows = ingestion.parse_ecb_json(payload, "EXR.D.USD.EUR.SP00.A")
    assert len(rows) == 2 and rows[1]["value"] == 1.09


def test_dedup_on_conflict(db):
    from app.models import Observation
    rows = [{"series_id": "CPIAUCSL", "period_label": "2025-12",
             "period_start": ingestion._d(2025, 12), "value": 999.0}]
    ingestion.upsert_observations(db, "FRED", rows)
    ingestion.upsert_observations(db, "FRED", rows)  # re-poll must not duplicate
    n = db.query(Observation).filter_by(series_id="CPIAUCSL", period_label="2025-12").count()
    assert n == 1
    assert db.query(Observation).filter_by(series_id="CPIAUCSL", period_label="2025-12").one().value == 999.0


def test_poll_tiers():
    assert ingestion.POLL_TIERS == {"high": 5, "medium": 15, "low": 60}
    due0 = ingestion.due_polls({}, 1000.0)
    assert set(due0) == {"FRED", "BLS", "ECB", "WorldBank"}
    due6 = ingestion.due_polls({"FRED": 1000.0, "BLS": 1000.0, "ECB": 1000.0, "WorldBank": 1000.0}, 1006.0)
    assert set(due6) == {"FRED", "BLS"}
