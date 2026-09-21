"""Portable SQLAlchemy 2 ingestion tables. JSON uses the dialect's native binding."""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class SourceDefinition(Base):
    __tablename__ = "crawler_sources"
    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    registry_version: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class RawArtifact(Base):
    __tablename__ = "crawler_artifacts"
    artifact_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class QualityReport(Base):
    __tablename__ = "crawler_quality_reports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    artifact_hash: Mapped[str] = mapped_column(ForeignKey("crawler_artifacts.artifact_hash"))
    observation_id: Mapped[str] = mapped_column(ForeignKey("crawler_observations.id"), index=True)
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    parser_version: Mapped[str] = mapped_column(String(128))
    schema_version: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class ParseBatch(Base):
    """The parse cache is independent from time-sensitive per-run quality checks."""
    __tablename__ = "crawler_parse_batches"
    __table_args__ = (
        UniqueConstraint("artifact_hash", "parser_version", "schema_version", name="uq_crawler_parse"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    artifact_hash: Mapped[str] = mapped_column(ForeignKey("crawler_artifacts.artifact_hash"))
    parser_version: Mapped[str] = mapped_column(String(128))
    schema_version: Mapped[str] = mapped_column(String(128))
    source_id: Mapped[str] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(String(128))
    payload: Mapped[list[dict[str, Any]]] = mapped_column(JSON)


class CrawlRun(Base):
    __tablename__ = "crawler_runs"
    __table_args__ = (
        UniqueConstraint("source_id", "canonical_target", "schedule_slot", name="uq_crawler_fetch"),
        Index("ix_crawler_runs_source_started", "source_id", "started_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("crawler_sources.source_id"))
    canonical_target: Mapped[str] = mapped_column(String(2048))
    schedule_slot: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32), index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    owner: Mapped[str | None] = mapped_column(String(128))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    observation_id: Mapped[str | None] = mapped_column(ForeignKey("crawler_observations.id", name="fk_run_observation", use_alter=True))
    artifact_hash: Mapped[str | None] = mapped_column(ForeignKey("crawler_artifacts.artifact_hash"))
    quality_report_id: Mapped[str | None] = mapped_column(ForeignKey("crawler_quality_reports.id", name="fk_run_report", use_alter=True))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class ArtifactObservation(Base):
    __tablename__ = "crawler_observations"
    __table_args__ = (UniqueConstraint("run_id", "attempt", name="uq_crawler_observation_attempt"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("crawler_runs.id"), index=True)
    attempt: Mapped[int] = mapped_column(Integer)
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    artifact_hash: Mapped[str] = mapped_column(ForeignKey("crawler_artifacts.artifact_hash"), index=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class NormalizedRecord(Base):
    __tablename__ = "crawler_normalized_records"
    __table_args__ = (
        UniqueConstraint("quality_report_id", "record_key", name="uq_crawler_normalized_record"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    quality_report_id: Mapped[str] = mapped_column(ForeignKey("crawler_quality_reports.id"), index=True)
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    artifact_hash: Mapped[str] = mapped_column(String(64), index=True)
    parser_version: Mapped[str] = mapped_column(String(128))
    schema_version: Mapped[str] = mapped_column(String(128))
    record_key: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class RepairIncident(Base):
    __tablename__ = "crawler_repair_incidents"
    __table_args__ = (UniqueConstraint("run_id", "observation_id", "category", name="uq_crawler_run_incident"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("crawler_runs.id"), index=True)
    observation_id: Mapped[str | None] = mapped_column(ForeignKey("crawler_observations.id"), index=True)
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    category: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    retain_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    detail: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
