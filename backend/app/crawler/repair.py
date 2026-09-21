"""Generate human review evidence packs; this module never repairs or publishes."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.crawler.export import _atomic_bytes, _json, _timestamp
from app.models import crawler as m

_SECRET_KEY = re.compile(r"(authorization|cookie|token|secret|password|api[_-]?key)", re.I)
_SECRET_VALUE = re.compile(r"(?i)(bearer\s+|(?:token|secret|password|api[_-]?key)=)[^\s&,]+")


class EvidenceNotFound(LookupError):
    pass


def redact(value: Any, key: str = "") -> Any:
    """Keep metadata useful while avoiding credential leakage in portable evidence."""
    if _SECRET_KEY.search(key):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(name): redact(item, str(name)) for name, item in value.items()}
    if isinstance(value, list):
        return [redact(item, key) for item in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub(lambda match: f"{match.group(1)}[REDACTED]", value)
    return value


def _suggestion(category: str) -> dict[str, Any]:
    scoped = {
        "auth": ["verify permitted credentials and source access policy"],
        "captcha": ["obtain an approved source or manual review path"],
        "rate_limit": ["review scheduler rate limit and backoff configuration"],
        "parse": ["review the parser and fixture against this retained artifact"],
        "quality": ["review validation rules and accepted source contract"],
        "policy": ["review source allowlist and terms before any retry"],
    }
    return {
        "allowed_scope": scoped.get(category, ["review adapter, source contract, and retained evidence"]),
        "excluded_scope": ["automatic database mutation", "automatic merge", "automatic publish or deployment"],
        "rollback": "Keep the current production parser and source configuration; revert any separately approved change and re-run a new crawl with a new observation.",
    }


def _observation_metadata(observation: m.ArtifactObservation, artifact: m.RawArtifact | None) -> dict[str, Any]:
    return redact({
        "id": observation.id,
        "run_id": observation.run_id,
        "attempt": observation.attempt,
        "source_id": observation.source_id,
        "artifact_hash": observation.artifact_hash,
        "captured_at": _timestamp(observation.captured_at),
        "expires_at": _timestamp(observation.expires_at),
        "observation": observation.payload,
        "artifact": artifact.payload if artifact else None,
    })


async def build_evidence_pack(
    sessions: async_sessionmaker[AsyncSession], incident_id: str, *, history_limit: int = 5,
) -> dict[str, Any]:
    """Build an immutable JSON-serializable review pack from existing evidence."""
    async with sessions() as session:
        incident = await session.get(m.RepairIncident, incident_id)
        if incident is None:
            raise EvidenceNotFound(f"incident {incident_id!r} was not found")
        run = await session.get(m.CrawlRun, incident.run_id)
        observation = await session.get(m.ArtifactObservation, incident.observation_id) if incident.observation_id else None
        artifact = await session.get(m.RawArtifact, observation.artifact_hash) if observation else None
        report = await session.scalar(select(m.QualityReport).where(m.QualityReport.observation_id == incident.observation_id)) if observation else None
        history_statement = (
            select(m.ArtifactObservation, m.RawArtifact, m.QualityReport)
            .join(m.CrawlRun, m.ArtifactObservation.run_id == m.CrawlRun.id)
            .join(m.RawArtifact, m.ArtifactObservation.artifact_hash == m.RawArtifact.artifact_hash)
            .join(m.QualityReport, m.QualityReport.observation_id == m.ArtifactObservation.id)
            .where(m.ArtifactObservation.source_id == incident.source_id, m.CrawlRun.status == "succeeded", m.QualityReport.status == "accepted")
            .order_by(m.ArtifactObservation.captured_at.desc(), m.ArtifactObservation.id.desc())
            .limit(min(max(history_limit, 1), 20))
        )
        historical = [
            {**_observation_metadata(success_observation, success_artifact), "parser_version": success_report.parser_version,
             "schema_version": success_report.schema_version, "quality_report_id": success_report.id}
            for success_observation, success_artifact, success_report in (await session.execute(history_statement)).tuples()
        ]
    return redact({
        "evidence_version": "crawler-repair-evidence-v1",
        "incident": incident.payload,
        "failed_run": {
            "id": run.id if run else incident.run_id,
            "status": run.status if run else "unavailable",
            "source_id": incident.source_id,
            "observation_id": incident.observation_id,
            "artifact_hash": incident.payload.get("artifact_hash"),
        },
        "current_observation": _observation_metadata(observation, artifact) if observation else None,
        "current_parse": {
            "quality_report_id": report.id if report else None,
            "parser_version": report.parser_version if report else None,
            "schema_version": report.schema_version if report else None,
            "quality_status": report.status if report else None,
        },
        "historical_successes": historical,
        "history_note": None if historical else "No retained accepted historical observation exists for this source.",
        "failure_category": incident.category,
        "recommended_change": _suggestion(incident.category),
    })


async def write_evidence_pack(sessions: async_sessionmaker[AsyncSession], incident_id: str, output: str | Path) -> dict[str, Any]:
    pack = await build_evidence_pack(sessions, incident_id)
    _atomic_bytes(Path(output), (_json(pack) + "\n").encode("utf-8"))
    return {"incident_id": incident_id, "output": str(output), "historical_success_count": len(pack["historical_successes"])}


def _arguments(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build a read-only crawler repair evidence pack")
    parser.add_argument("--incident-id", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--database-url", default=settings.database_url)
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = _arguments(argv)

    async def run() -> dict[str, Any]:
        engine = create_async_engine(args.database_url)
        try:
            return await write_evidence_pack(async_sessionmaker(engine, expire_on_commit=False), args.incident_id, args.output)
        finally:
            await engine.dispose()

    print(_json(asyncio.run(run())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
