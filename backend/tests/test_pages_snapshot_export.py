import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.crawler import contracts as c
from app.database import Base
from app.models import crawler as m


SCRIPT = Path(__file__).parents[1] / "scripts" / "generate_pages_snapshot.py"
SPEC = importlib.util.spec_from_file_location("pages_snapshot_export", SCRIPT)
assert SPEC and SPEC.loader
snapshot_export = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = snapshot_export
SPEC.loader.exec_module(snapshot_export)

NOW = datetime(2026, 9, 21, 8, tzinfo=timezone.utc)
HASH = "a" * 64


async def _sessions(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'crawler.sqlite').as_posix()}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _add_nav(sessions, *, code="110011", run_id="run-1", report_status="accepted", run_status="succeeded",
                   captured_at=NOW, nav_date="2026-09-20", unit_nav=1.2345, daily_change_pct=0.25):
    source = c.SourceDefinition(source_id="fund_nav", description="fixture", allowed_domains=("example.test",),
                                parser_version="fund_nav.v1", schema_version="fund_nav.v1")
    run = c.CrawlRun(id=run_id, source_id="fund_nav", canonical_target=f"https://example.test/pingzhongdata/{code}.js",
                     schedule_slot=run_id, parser_version="fund_nav.v1", schema_version="fund_nav.v1",
                     status=c.RunStatus(run_status), attempts=1, started_at=captured_at, finished_at=captured_at)
    observation = c.ArtifactObservation(id=f"obs-{run_id}", run_id=run_id, attempt=1, artifact_hash=HASH,
                                        source_id="fund_nav", canonical_target=run.canonical_target, status_code=200,
                                        captured_at=captured_at, expires_at=captured_at + timedelta(days=1))
    report = c.QualityReport(id=f"report-{run_id}", source_id="fund_nav", artifact_hash=HASH,
                             observation_id=observation.id, parser_version="fund_nav.v1", schema_version="fund_nav.v1",
                             status=c.QualityStatus(report_status), record_count=1, evaluated_at=captured_at)
    record = c.NormalizedRecord(id=f"record-{run_id}", quality_report_id=report.id, source_id="fund_nav",
                                artifact_hash=HASH, parser_version="fund_nav.v1", schema_version="fund_nav.v1",
                                record_key=nav_date, payload={"date": nav_date, "unit_nav": unit_nav,
                                                              "daily_change_pct": daily_change_pct})
    async with sessions() as session, session.begin():
        if not await session.get(m.SourceDefinition, "fund_nav"):
            session.add(m.SourceDefinition(source_id=source.source_id, registry_version=source.registry_version,
                                           payload=source.model_dump(mode="json")))
        if not await session.get(m.RawArtifact, HASH):
            session.add(m.RawArtifact(artifact_hash=HASH, payload={"fixture": True}))
        session.add(m.CrawlRun(id=run.id, source_id=run.source_id, canonical_target=run.canonical_target,
                               schedule_slot=run.schedule_slot, status=run.status.value, attempts=run.attempts,
                               owner=None, lease_expires_at=None, observation_id=None, artifact_hash=None,
                               quality_report_id=None, started_at=run.started_at, finished_at=run.finished_at,
                               payload=run.model_dump(mode="json")))
        session.add(m.ArtifactObservation(id=observation.id, run_id=run.id, attempt=1, source_id="fund_nav",
                                           artifact_hash=HASH, captured_at=observation.captured_at,
                                           expires_at=observation.expires_at, payload=observation.model_dump(mode="json")))
        session.add(m.QualityReport(id=report.id, artifact_hash=HASH, observation_id=observation.id,
                                    source_id="fund_nav", parser_version="fund_nav.v1", schema_version="fund_nav.v1",
                                    status=report.status.value, payload=report.model_dump(mode="json")))
        session.add(m.NormalizedRecord(**record.model_dump()))


@pytest.mark.asyncio
async def test_generates_deterministic_strict_public_snapshot(tmp_path):
    engine, sessions = await _sessions(tmp_path)
    try:
        await _add_nav(sessions, nav_date="2026-09-19", run_id="older", unit_nav=1.1)
        await _add_nav(sessions, nav_date="2026-09-20", run_id="newer", unit_nav=1.2, daily_change_pct=None)
        funds = snapshot_export.parse_funds(["110011|示例基金|混合型"])
        first = tmp_path / "snapshot.json"
        second = tmp_path / "snapshot-copy.json"
        result = await snapshot_export.generate_pages_snapshot(sessions, first, funds, generated_at=NOW, now=NOW)
        await snapshot_export.generate_pages_snapshot(sessions, second, funds, generated_at=NOW, now=NOW)
        payload = json.loads(first.read_text(encoding="utf-8"))
        assert first.read_bytes() == second.read_bytes()
        assert set(payload) == {"schema_version", "dataset_version", "generated_at", "source", "funds"}
        assert payload["schema_version"] == 1 and payload["source"] == "fund-intelligence-lab"
        assert payload["dataset_version"].startswith("sha256:") and result == payload
        assert payload["funds"] == [{
            "code": "110011", "name": "示例基金", "fund_type": "混合型", "base_nav": 1.2,
            "base_nav_date": "2026-09-20", "published_change_pct": None,
            "estimated_nav": None, "estimated_change_pct": None, "updated_at": None,
            "data_source": "eastmoney-history", "is_degraded": True,
            "data_message": "展示基金已公布净值；版本化快照为非实时数据，不提供实时估值。",
            "as_of": "2026-09-21T08:00:00Z", "quality_flags": ["published_nav", "no_realtime_estimate"],
            "provenance": {"run_ids": ["newer"]},
        }]
        assert "holdings" not in first.read_text(encoding="utf-8").lower()
        with pytest.raises(snapshot_export.SnapshotExportError, match="生成时间"):
            await snapshot_export.generate_pages_snapshot(
                sessions, tmp_path / "future-generated.json", funds, generated_at=NOW + timedelta(seconds=1), now=NOW,
            )
        with pytest.raises(snapshot_export.SnapshotExportError, match="代码无效"):
            await snapshot_export.generate_pages_snapshot(
                sessions, tmp_path / "invalid-metadata.json", [snapshot_export.FundMetadata("bad", "基金", None)], now=NOW,
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_rejects_missing_nonaccepted_future_and_duplicate_inputs(tmp_path):
    engine, sessions = await _sessions(tmp_path)
    try:
        funds = snapshot_export.parse_funds(["110011|示例基金|混合型"])
        with pytest.raises(snapshot_export.SnapshotExportError, match="缺少"):
            await snapshot_export.generate_pages_snapshot(sessions, tmp_path / "missing.json", funds, now=NOW)
        await _add_nav(sessions, report_status="rejected")
        with pytest.raises(snapshot_export.SnapshotExportError, match="缺少"):
            await snapshot_export.generate_pages_snapshot(sessions, tmp_path / "rejected.json", funds, now=NOW)
        await _add_nav(sessions, code="005918", run_id="future", captured_at=NOW + timedelta(seconds=1))
        future = snapshot_export.parse_funds(["005918|未来基金|指数型"])
        with pytest.raises(snapshot_export.SnapshotExportError, match="未来"):
            await snapshot_export.generate_pages_snapshot(sessions, tmp_path / "future.json", future, now=NOW)
        with pytest.raises(snapshot_export.SnapshotExportError, match="重复"):
            snapshot_export.parse_funds(["110011|甲|混合型", "110011|乙|混合型"])
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_atomic_write_preserves_old_file_on_replace_failure(tmp_path, monkeypatch):
    engine, sessions = await _sessions(tmp_path)
    try:
        await _add_nav(sessions)
        output = tmp_path / "snapshot.json"
        output.write_bytes(b"old snapshot")
        original_replace = os.replace
        monkeypatch.setattr(snapshot_export.os, "replace", lambda *_: (_ for _ in ()).throw(OSError("disk error")))
        with pytest.raises(OSError, match="disk error"):
            await snapshot_export.generate_pages_snapshot(
                sessions, output, snapshot_export.parse_funds(["110011|示例基金|混合型"]), generated_at=NOW, now=NOW,
            )
        assert output.read_bytes() == b"old snapshot"
        assert not list(tmp_path.glob(".snapshot.json.*"))
        monkeypatch.setattr(snapshot_export.os, "replace", original_replace)
    finally:
        await engine.dispose()
