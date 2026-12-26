from datetime import datetime, timezone

from sqlalchemy import Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, mapped_column, relationship


def utcnow():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Source(Base):
    __tablename__ = "sources"
    id = mapped_column(Integer, primary_key=True)
    name = mapped_column(String(64), unique=True, index=True)
    base_url = mapped_column(String(512), default="")
    poll_tier = mapped_column(String(16), default="medium")  # high=5m medium=15m low=60m
    series = relationship("Series", back_populates="source", cascade="all, delete-orphan")


class Series(Base):
    __tablename__ = "series"
    __table_args__ = (UniqueConstraint("source_id", "series_id", name="uq_source_series"),)
    id = mapped_column(Integer, primary_key=True)
    source_id = mapped_column(ForeignKey("sources.id"), index=True)
    series_id = mapped_column(String(128), index=True)
    name = mapped_column(String(256), default="")
    country = mapped_column(String(8), default="", index=True)
    unit = mapped_column(String(64), default="")
    importance = mapped_column(String(16), default="medium", index=True)  # high|medium|low
    poll_minutes = mapped_column(Integer, default=15)

    source = relationship("Source", back_populates="series")


class Observation(Base):
    """One data point. Dedup key is (series_id, period_label) — re-polling upserts."""

    __tablename__ = "observations"
    __table_args__ = (UniqueConstraint("series_id", "period_label", name="uq_series_period"),)
    id = mapped_column(Integer, primary_key=True)
    series_pk = mapped_column(ForeignKey("series.id"), index=True)
    series_id = mapped_column(String(128), index=True)
    source_name = mapped_column(String(64), index=True)
    period_label = mapped_column(String(32))
    period_start = mapped_column(Date, index=True)
    value = mapped_column(Float, nullable=True)
    ingested_at = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Document(Base):
    __tablename__ = "documents"
    id = mapped_column(Integer, primary_key=True)
    title = mapped_column(String(256), index=True)
    source_ref = mapped_column(String(256), default="")
    owner_id = mapped_column(String(128), default="public", index=True)
    visibility = mapped_column(String(16), default="public", index=True)  # public|private
    quarantined = mapped_column(Integer, default=0)  # 1 = flagged by injection detector
    created_at = mapped_column(DateTime(timezone=True), default=utcnow)
    chunks = relationship("Chunk", back_populates="document", cascade="all, delete-orphan")


class Chunk(Base):
    __tablename__ = "chunks"
    id = mapped_column(Integer, primary_key=True)
    document_id = mapped_column(ForeignKey("documents.id"), index=True)
    chunk_index = mapped_column(Integer, default=0)
    text = mapped_column(Text)
    embedding = mapped_column(Text, default="[]")  # JSON array; see rag.embed (portable sqlite/postgres)
    owner_id = mapped_column(String(128), default="public", index=True)
    visibility = mapped_column(String(16), default="public", index=True)
    document = relationship("Document", back_populates="chunks")


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id = mapped_column(Integer, primary_key=True)
    actor = mapped_column(String(128), default="anonymous", index=True)
    tool = mapped_column(String(64), index=True)
    args_json = mapped_column(Text, default="{}")
    result = mapped_column(String(32), default="ok")  # ok|blocked|denied|error
    detail = mapped_column(Text, default="")
    latency_ms = mapped_column(Float, default=0.0)
    created_at = mapped_column(DateTime(timezone=True), default=utcnow)


class RequestMetric(Base):
    __tablename__ = "request_metrics"
    id = mapped_column(Integer, primary_key=True)
    method = mapped_column(String(8))
    path = mapped_column(String(256))
    status = mapped_column(Integer)
    latency_ms = mapped_column(Float, default=0.0)
    tokens_est = mapped_column(Integer, default=0)
    cost_est_usd = mapped_column(Float, default=0.0)
    created_at = mapped_column(DateTime(timezone=True), default=utcnow)
