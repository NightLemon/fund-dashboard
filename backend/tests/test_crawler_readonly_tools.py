import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.crawler import contracts as c
from app.crawler.export import export_dataset
from app.crawler.readonly_tools import ReadOnlyCrawlerTools
from app.crawler.repair import EvidenceNotFound, build_evidence_pack, write_evidence_pack
from app.database import Base
from app.models import crawler as m


NOW = datetime(2026, 9, 21, tzinfo=timezone.utc)
HASH = "a" * 64


async def _seed(sessions):
    source = c.SourceDefinition(source_id="fund_nav", description="fixture", allowed_domains=("example.test",),
                                parser_version="parser-1", schema_version="schema-1")
    blob = c.RawArtifact(artifact_hash=HASH, storage_path="artifacts/aa/blob", byte_size=3)
    successful = c.CrawlRun(id="run-ok", source_id="fund_nav", canonical_target="https://example.test/nav",
                            schedule_slot="daily", parser_version="parser-1", schema_version="schema-1",
                            status=c.RunStatus.SUCCEEDED, attempts=1, started_at=NOW, finished_at=NOW)
    failed = c.CrawlRun(id="run-failed", source_id="fund_nav", canonical_target="https://example.test/nav",
                        schedule_slot="retry", parser_version="parser-2", schema_version="schema-1",
                        status=c.RunStatus.FAILED, attempts=1, started_at=NOW, finished_at=NOW)
    good_obs = c.ArtifactObservation(id="obs-ok", run_id=successful.id, attempt=1, artifact_hash=HASH, source_id="fund_nav",
                                     canonical_target=successful.canonical_target, status_code=200,
                                     headers={"Content-Type": "application/json"}, captured_at=NOW,
                                     expires_at=NOW + timedelta(days=1))
    bad_obs = c.ArtifactObservation(id="obs-failed", run_id=failed.id, attempt=1, artifact_hash=HASH, source_id="fund_nav",
                                    canonical_target=failed.canonical_target, status_code=403,
                                    headers={"Authorization": "Bearer should-not-leak"}, captured_at=NOW,
                                    expires_at=NOW + timedelta(days=1))
    good_report = c.QualityReport(id="report-ok", source_id="fund_nav", artifact_hash=HASH, observation_id=good_obs.id,
                                  parser_version="parser-1", schema_version="schema-1", status=c.QualityStatus.ACCEPTED,
                                  record_count=1, evaluated_at=NOW, output_hash="output-ok")
    bad_report = c.QualityReport(id="report-failed", source_id="fund_nav", artifact_hash=HASH, observation_id=bad_obs.id,
                                 parser_version="parser-2", schema_version="schema-1", status=c.QualityStatus.REJECTED,
                                 record_count=0, evaluated_at=NOW)
    record = c.NormalizedRecord(id="record-1", quality_report_id=good_report.id, source_id="fund_nav", artifact_hash=HASH,
                                parser_version="parser-1", schema_version="schema-1", record_key="2026-09-21",
                                payload={"unit_nav": 1.23})
    incident = c.RepairIncident(id="incident-1", run_id=failed.id, source_id="fund_nav", artifact_hash=HASH,
                                observation_id=bad_obs.id, category=c.ErrorCategory.AUTH,
                                detail="provider rejected the request", retain_until=NOW + timedelta(days=90))
    no_history = c.RepairIncident(id="incident-no-history", run_id=failed.id, source_id="unseen_source",
                                  category=c.ErrorCategory.PARSE, detail="no retained example",
                                  retain_until=NOW + timedelta(days=90))
    async with sessions() as session, session.begin():
        session.add(m.SourceDefinition(source_id=source.source_id, registry_version=source.registry_version,
                                       payload=source.model_dump(mode="json")))
        session.add(m.RawArtifact(artifact_hash=blob.artifact_hash, payload=blob.model_dump(mode="json")))
        for run in (successful, failed):
            session.add(m.CrawlRun(id=run.id, source_id=run.source_id, canonical_target=run.canonical_target,
                                   schedule_slot=run.schedule_slot, status=run.status.value, attempts=run.attempts,
                                   owner=None, lease_expires_at=None, observation_id=None, artifact_hash=None,
                                   quality_report_id=None, started_at=run.started_at, finished_at=run.finished_at,
                                   payload=run.model_dump(mode="json")))
        for observation in (good_obs, bad_obs):
            session.add(m.ArtifactObservation(id=observation.id, run_id=observation.run_id, attempt=observation.attempt,
                                               source_id=observation.source_id, artifact_hash=observation.artifact_hash,
                                               captured_at=observation.captured_at, expires_at=observation.expires_at,
                                               payload=observation.model_dump(mode="json")))
        for report in (good_report, bad_report):
            session.add(m.QualityReport(id=report.id, source_id=report.source_id, artifact_hash=report.artifact_hash,
                                        observation_id=report.observation_id, parser_version=report.parser_version,
                                        schema_version=report.schema_version, status=report.status.value,
                                        payload=report.model_dump(mode="json")))
        session.add(m.NormalizedRecord(**record.model_dump()))
        session.add(m.RepairIncident(id=incident.id, run_id=incident.run_id, source_id=incident.source_id,
                                     observation_id=incident.observation_id, category=incident.category.value,
                                     status=incident.status, created_at=incident.created_at, retain_until=incident.retain_until,
                                     detail=incident.detail, payload=incident.model_dump(mode="json")))
        session.add(m.RepairIncident(id=no_history.id, run_id=no_history.run_id, source_id=no_history.source_id,
                                     observation_id=None, category=no_history.category.value, status=no_history.status,
                                     created_at=no_history.created_at, retain_until=no_history.retain_until, detail=no_history.detail,
                                     payload=no_history.model_dump(mode="json")))


async def _counts(sessions):
    async with sessions() as session:
        return {model.__tablename__: await session.scalar(select(func.count()).select_from(model))
                for model in (m.CrawlRun, m.RawArtifact, m.ArtifactObservation, m.QualityReport, m.NormalizedRecord, m.RepairIncident)}


@pytest.mark.asyncio
async def test_export_repair_and_local_readonly_api_are_stable_and_non_mutating(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'crawler.sqlite').as_posix()}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        await _seed(sessions)
        before = await _counts(sessions)

        first = await export_dataset(sessions, tmp_path / "accepted.ndjson", generated_at=NOW)
        second = await export_dataset(sessions, tmp_path / "accepted-copy.ndjson", generated_at=NOW)
        assert first["record_count"] == 1 and first["sha256"] == second["sha256"]
        assert (tmp_path / "accepted.ndjson").read_bytes() == (tmp_path / "accepted-copy.ndjson").read_bytes()
        row = json.loads((tmp_path / "accepted.ndjson").read_text(encoding="utf-8"))
        assert row["provenance"]["run_id"] == "run-ok" and row["provenance"]["artifact_hash"] == HASH

        pack = await build_evidence_pack(sessions, "incident-1")
        assert pack["failure_category"] == "auth" and pack["historical_successes"][0]["parser_version"] == "parser-1"
        assert "should-not-leak" not in json.dumps(pack) and "[REDACTED]" in json.dumps(pack)
        assert (await build_evidence_pack(sessions, "incident-no-history"))["history_note"]
        await write_evidence_pack(sessions, "incident-1", tmp_path / "incident.json")
        with pytest.raises(EvidenceNotFound):
            await build_evidence_pack(sessions, "missing")

        tools = ReadOnlyCrawlerTools(sessions, tmp_path)
        assert (await tools.list_runs())[0]["id"] in {"run-ok", "run-failed"}
        assert {item["id"] for item in await tools.list_incidents()} == {"incident-1", "incident-no-history"}
        manifest = tools.get_manifest("accepted.ndjson.manifest.json")
        assert manifest["sha256"] == first["sha256"]
        with pytest.raises(ValueError):
            tools.get_manifest("../outside.manifest.json")
        assert await _counts(sessions) == before
    finally:
        await engine.dispose()
