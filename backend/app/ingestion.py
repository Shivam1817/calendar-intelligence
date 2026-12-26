"""Ingestion for 4 keyless public APIs: FRED (CSV), BLS, ECB (SDMX-JSON), WorldBank.

Each client returns standardised rows:
  {series_id, period_label, period_start (date), value (float|None)}
`upsert_observations` dedups on (series_id, period_label) via ON CONFLICT.
Clients accept an httpx.Client so tests inject a MockTransport (no network).
"""
import csv
import io
from datetime import date

import httpx
from sqlalchemy import select

from .models import Observation, Series, Source

POLL_TIERS = {"high": 5, "medium": 15, "low": 60}  # minutes

# series catalog: (source, series_id, name, country, unit, importance)
CATALOG = [
    ("FRED", "CPIAUCSL", "CPI All Urban Consumers (SA)", "US", "index", "high"),
    ("FRED", "UNRATE", "Unemployment Rate (SA)", "US", "percent", "high"),
    ("FRED", "FEDFUNDS", "Federal Funds Effective Rate", "US", "percent", "medium"),
    ("BLS", "CUUR0000SA0", "CPI-U All Items (NSA)", "US", "index", "high"),
    ("BLS", "LNS14000000", "Unemployment Rate (SA)", "US", "percent", "high"),
    ("ECB", "EXR.D.USD.EUR.SP00.A", "USD/EUR reference rate", "EA", "rate", "medium"),
    ("WorldBank", "NY.GDP.MKTP.CD", "GDP (current US$)", "US", "USD", "low"),
    ("WorldBank", "FP.CPI.TOTL.ZG", "Inflation, consumer prices (annual %)", "US", "percent", "low"),
]
SOURCE_URLS = {
    "FRED": "https://fred.stlouisfed.org/graph/fredgraph.csv",
    "BLS": "https://api.bls.gov/publicAPI/v2/timeseries/data/",
    "ECB": "https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A",
    "WorldBank": "https://api.worldbank.org/v2/country/US/indicator",
}


def seed_catalog(db):
    for src_name, sid, name, country, unit, importance in CATALOG:
        src = db.query(Source).filter_by(name=src_name).one_or_none()
        if not src:
            src = Source(name=src_name, base_url=SOURCE_URLS[src_name],
                         poll_tier={"high": "high", "medium": "medium", "low": "low"}[importance])
            db.add(src); db.flush()
        if not db.query(Series).filter_by(source_id=src.id, series_id=sid).one_or_none():
            db.add(Series(source_id=src.id, series_id=sid, name=name, country=country,
                          unit=unit, importance=importance,
                          poll_minutes=POLL_TIERS[importance]))
    db.commit()


def _d(y, m, day=1):
    try:
        return date(int(y), int(m), int(day))
    except Exception:
        return date(int(y), 1, 1)


# ---- parsers (pure, unit-tested with fixtures) ----
def parse_fred_csv(text, series_id):
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        raw = (r.get(series_id) or "").strip()
        if raw in ("", "."):
            continue
        y, m, d = r["observation_date"].split("-")
        rows.append({"series_id": series_id, "period_label": r["observation_date"][:7],
                     "period_start": _d(y, m, d), "value": float(raw)})
    return rows


def parse_bls_json(payload, series_id):
    rows = []
    series = (payload.get("Results") or {}).get("series") or []
    for s in series:
        for item in s.get("data", []):
            if item.get("period", "").startswith("M13") or str(item.get("value")) == "-":
                continue
            rows.append({"series_id": series_id,
                         "period_label": f"{item['year']}-{item['period'][1:]}",
                         "period_start": _d(item["year"], item["period"][1:]),
                         "value": float(item["value"])})
    return rows


def parse_ecb_json(payload, series_id):
    rows = []
    try:
        dims = payload["structure"]["dimensions"]["observation"]
        time_dim = next(d for d in dims if d["id"] == "TIME_PERIOD")
        periods = [v["id"] for v in time_dim["values"]]
        series_map = payload["dataSets"][0]["series"]
        for key, s in series_map.items():
            for idx, obs in (s.get("observations") or {}).items():
                y, m, *rest = periods[int(idx)].split("-")
                # ECB EXR is daily: keep the full date as period_label so daily
                # observations do not collapse onto one monthly dedup key.
                rows.append({"series_id": series_id, "period_label": periods[int(idx)],
                             "period_start": _d(y, m, rest[0] if rest else 1),
                             "value": float(obs[0]) if obs and obs[0] is not None else None})
    except Exception:
        return []
    return rows


def parse_worldbank_json(payload, series_id):
    rows = []
    for item in (payload[1] if len(payload) > 1 and payload[1] else []):
        if item.get("value") is None:
            continue
        rows.append({"series_id": series_id, "period_label": str(item["date"]),
                     "period_start": _d(item["date"], 1), "value": float(item["value"])})
    return rows


# ---- fetchers ----
def fetch_source(source_name, client: httpx.Client):
    if source_name == "FRED":
        out = []
        for sid in ("CPIAUCSL", "UNRATE", "FEDFUNDS"):
            r = client.get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd=2023-01-01")
            r.raise_for_status()
            out += parse_fred_csv(r.text, sid)
        return out
    if source_name == "BLS":
        r = client.post("https://api.bls.gov/publicAPI/v2/timeseries/data/",
                        json={"seriesid": ["CUUR0000SA0", "LNS14000000"],
                              "startyear": "2023", "endyear": "2026"})
        r.raise_for_status()
        out = []
        for s in (r.json().get("Results") or {}).get("series") or []:
            out += parse_bls_json({"Results": {"series": [s]}}, s["seriesID"])
        return out
    if source_name == "ECB":
        r = client.get("https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A"
                       "?format=jsondata&startPeriod=2024-01-01")
        r.raise_for_status()
        return parse_ecb_json(r.json(), "EXR.D.USD.EUR.SP00.A")
    if source_name == "WorldBank":
        out = []
        for sid in ("NY.GDP.MKTP.CD", "FP.CPI.TOTL.ZG"):
            r = client.get(f"https://api.worldbank.org/v2/country/US/indicator/{sid}"
                           "?format=json&per_page=100&date=2015:2026")
            r.raise_for_status()
            out += parse_worldbank_json(r.json(), sid)
        return out
    raise ValueError(f"unknown source {source_name}")


def upsert_observations(db, source_name, rows):
    """Insert with ON CONFLICT (series_id, period_label) update of value.
    Uses dialect-specific insert (postgres/sqlite); counts are measured, returned."""
    dialect = db.bind.dialect.name if db.bind else "sqlite"
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        make = pg_insert
    else:
        from sqlalchemy.dialects.sqlite import insert as pg_insert
        make = pg_insert
    series_rows = {s.series_id: s for s in db.query(Series).all()}
    inserted = updated = skipped = 0
    for row in rows:
        s = series_rows.get(row["series_id"])
        if not s:
            skipped += 1
            continue
        stmt = make(Observation).values(
            series_pk=s.id, series_id=row["series_id"], source_name=source_name,
            period_label=row["period_label"], period_start=row["period_start"], value=row["value"])
        stmt = stmt.on_conflict_do_update(
            index_elements=["series_id", "period_label"],
            set_={"value": stmt.excluded.value, "period_start": stmt.excluded.period_start})
        # ON CONFLICT always affects a row; distinguish insert vs update by pre-check count in caller tests.
        db.execute(stmt)
        inserted += 1
    db.commit()
    return {"rows_upserted": inserted, "skipped_unknown_series": skipped}


def poll_source(db, source_name, client=None):
    owned = client is None
    client = client or httpx.Client(timeout=30)
    try:
        rows = fetch_source(source_name, client)
        return {"source": source_name, **upsert_observations(db, source_name, rows)}
    finally:
        if owned:
            client.close()


def due_polls(last_run_by_source: dict, now_minutes: float):
    """Return sources whose poll tier is due. Tiers: high 5m, medium 15m, low 60m."""
    due = []
    for name, tier_min in (("FRED", 5), ("BLS", 5), ("ECB", 15), ("WorldBank", 60)):
        last = last_run_by_source.get(name)
        if last is None or (now_minutes - last) >= tier_min:
            due.append(name)
    return due
