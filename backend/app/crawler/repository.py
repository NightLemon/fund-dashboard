"""Transactional queue claims and evidence persistence, with lease fencing."""

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.crawler import contracts as c
from app.models import crawler as m


class LeaseLost(RuntimeError):
    pass


def _data(value: c.Contract) -> dict[str, Any]:
    return value.model_dump(mode="json")


def _utc(value: datetime | None):
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


def _run(row: m.CrawlRun) -> c.CrawlRun:
    return c.CrawlRun.model_validate({**row.payload, "status": row.status, "attempts": row.attempts,
        "owner": row.owner, "lease_expires_at": _utc(row.lease_expires_at),
        "artifact_hash": row.artifact_hash, "observation_id": row.observation_id,
        "quality_report_id": row.quality_report_id, "finished_at": _utc(row.finished_at)})


def _values(run: c.CrawlRun):
    return dict(status=run.status.value, attempts=run.attempts, owner=run.owner,
                lease_expires_at=run.lease_expires_at, artifact_hash=run.artifact_hash,
                observation_id=run.observation_id, quality_report_id=run.quality_report_id,
                finished_at=run.finished_at, payload=_data(run))


def _fence(run: c.CrawlRun, now: datetime):
    return and_(m.CrawlRun.id == run.id, m.CrawlRun.owner == run.owner,
                m.CrawlRun.status == c.RunStatus.RUNNING.value, m.CrawlRun.lease_expires_at > now)


async def _lock_blob(session: AsyncSession, digest: str):
    if session.bind.dialect.name == "postgresql":
        key = int.from_bytes(bytes.fromhex(digest[:16]), "big", signed=True)
        await session.execute(select(func.pg_advisory_xact_lock(key)))
    else:
        # A SQLite write statement acquires its writer lock even when no row
        # matches. This fences filesystem GC against a new blob registration.
        await session.execute(update(m.RawArtifact).where(m.RawArtifact.artifact_hash == digest).values(payload=m.RawArtifact.payload))


class SqlAlchemyCrawlerRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions

    async def ensure_source(self, source: c.SourceDefinition) -> None:
        async with self.sessions() as session, session.begin():
            row = await session.get(m.SourceDefinition, source.source_id)
            if row:
                row.registry_version, row.payload = source.registry_version, _data(source)
                return
            try:
                async with session.begin_nested():
                    session.add(m.SourceDefinition(source_id=source.source_id, registry_version=source.registry_version, payload=_data(source)))
                    await session.flush()
            except IntegrityError:
                if await session.get(m.SourceDefinition, source.source_id) is None:
                    raise

    async def prepare_run(self, run: c.CrawlRun) -> c.CrawlRun:
        async with self.sessions() as session, session.begin():
            try:
                async with session.begin_nested():
                    session.add(m.CrawlRun(id=run.id, source_id=run.source_id, canonical_target=run.canonical_target,
                                          schedule_slot=run.schedule_slot, started_at=run.started_at, **_values(run)))
                    await session.flush()
                return run
            except IntegrityError:
                row = await session.get(m.CrawlRun, run.id)
                if row is None:
                    raise
                return _run(row)

    async def acquire_run(self, run_id: str, owner: str, now: datetime, lease_seconds: float) -> tuple[c.CrawlRun, bool]:
        async with self.sessions() as session, session.begin():
            claimable = or_(m.CrawlRun.status == c.RunStatus.QUEUED.value,
                           and_(m.CrawlRun.status == c.RunStatus.RUNNING.value, m.CrawlRun.lease_expires_at <= now))
            result = await session.execute(update(m.CrawlRun).where(m.CrawlRun.id == run_id, claimable).values(
                status=c.RunStatus.RUNNING.value, owner=owner, lease_expires_at=now + timedelta(seconds=lease_seconds)))
            row = await session.get(m.CrawlRun, run_id)
            if row is None:
                raise ValueError("Crawler run does not exist")
            return _run(row), result.rowcount == 1

    async def save_run(self, run: c.CrawlRun, now: datetime) -> None:
        async with self.sessions() as session, session.begin():
            result = await session.execute(update(m.CrawlRun).where(_fence(run, now)).values(**_values(run)))
            if result.rowcount != 1:
                raise LeaseLost("Crawler lease is no longer owned by this execution")

    async def heartbeat(self, run: c.CrawlRun, now: datetime, lease_seconds: float) -> None:
        run.lease_expires_at = now + timedelta(seconds=lease_seconds)
        await self.save_run(run, now)

    async def requeue(self, run_id: str) -> c.CrawlRun:
        async with self.sessions() as session, session.begin():
            row = await session.get(m.CrawlRun, run_id)
            if row is None:
                raise ValueError("Crawler run does not exist")
            run = _run(row)
            if run.status not in (c.RunStatus.FAILED, c.RunStatus.BLOCKED):
                raise ValueError("Only failed or blocked runs can be explicitly requeued")
            old_status = run.status.value
            run.status, run.owner, run.lease_expires_at = c.RunStatus.QUEUED, None, None
            run.observation_id, run.artifact_hash, run.quality_report_id = None, None, None
            run.error_category, run.error_message, run.finished_at = None, None, None
            run.generation += 1
            run.attempt_limit = run.attempts + 3
            result = await session.execute(update(m.CrawlRun).where(m.CrawlRun.id == run_id, m.CrawlRun.status == old_status).values(**_values(run)))
            if result.rowcount != 1:
                raise ValueError("Run state changed before requeue")
            return run

    async def claim_dispatch(self, run_id: str, now: datetime) -> str | None:
        """Fence producers and recover lost deliveries or expired worker leases."""
        token = f"dispatch-{uuid4()}"
        async with self.sessions() as session, session.begin():
            claimable = or_(
                and_(m.CrawlRun.status == c.RunStatus.QUEUED.value,
                     or_(m.CrawlRun.owner.is_(None), m.CrawlRun.lease_expires_at.is_(None),
                         m.CrawlRun.lease_expires_at <= now)),
                and_(m.CrawlRun.status == c.RunStatus.RUNNING.value, m.CrawlRun.lease_expires_at <= now),
            )
            result = await session.execute(update(m.CrawlRun).where(m.CrawlRun.id == run_id,
                claimable).values(status=c.RunStatus.QUEUED.value,
                                 owner=token, lease_expires_at=now + timedelta(seconds=60)))
            return token if result.rowcount == 1 else None

    async def finish_dispatch(self, run_id: str, token: str, published: bool) -> None:
        async with self.sessions() as session, session.begin():
            # A confirmed publish is not a durable worker acknowledgement. Keep
            # its finite lease so a repeated POST can recover a lost/exhausted
            # delivery; acquire_run still fences duplicate messages. NULL leases
            # from older producers are recoverable through claim_dispatch too.
            await session.execute(update(m.CrawlRun).where(m.CrawlRun.id == run_id,
                m.CrawlRun.status == c.RunStatus.QUEUED.value, m.CrawlRun.owner == token).values(
                    owner=token if published else None,
                    lease_expires_at=m.CrawlRun.lease_expires_at if published else None))

    async def get_run(self, run_id: str) -> c.CrawlRun | None:
        async with self.sessions() as session:
            row = await session.get(m.CrawlRun, run_id)
            return _run(row) if row else None

    async def list_runs(self, limit: int = 100) -> list[c.CrawlRun]:
        async with self.sessions() as session:
            rows = await session.scalars(select(m.CrawlRun).order_by(m.CrawlRun.started_at.desc()).limit(min(max(limit, 1), 1000)))
            return [_run(row) for row in rows]

    async def save_observation(self, run: c.CrawlRun, blob: c.RawArtifact, observation: c.ArtifactObservation, now: datetime, *, publish=None) -> None:
        async with self.sessions() as session, session.begin():
            # Acquire the run row write lock before creating or linking evidence.
            result = await session.execute(update(m.CrawlRun).where(_fence(run, now)).values(owner=run.owner))
            if result.rowcount != 1:
                raise LeaseLost("Expired execution cannot publish evidence")
            await _lock_blob(session, blob.artifact_hash)
            try:
                async with session.begin_nested():
                    session.add(m.RawArtifact(artifact_hash=blob.artifact_hash, payload=_data(blob)))
                    await session.flush()
            except IntegrityError:
                if await session.scalar(select(m.RawArtifact).where(m.RawArtifact.artifact_hash == blob.artifact_hash).with_for_update()) is None:
                    raise
            if publish is not None:
                publish()
            session.add(m.ArtifactObservation(id=observation.id, run_id=run.id, attempt=observation.attempt,
                source_id=observation.source_id, artifact_hash=blob.artifact_hash, captured_at=observation.captured_at,
                expires_at=observation.expires_at, payload=_data(observation)))
            await session.flush()
            run.artifact_hash, run.observation_id = blob.artifact_hash, observation.id
            await session.execute(update(m.CrawlRun).where(m.CrawlRun.id == run.id).values(**_values(run)))

    async def get_artifact(self, digest: str) -> c.RawArtifact | None:
        async with self.sessions() as session:
            row = await session.get(m.RawArtifact, digest)
            return c.RawArtifact.model_validate(row.payload) if row else None

    async def get_observation(self, observation_id: str) -> c.ArtifactObservation | None:
        async with self.sessions() as session:
            row = await session.get(m.ArtifactObservation, observation_id)
            return c.ArtifactObservation.model_validate(row.payload) if row else None

    async def get_parse(self, digest: str, parser: str, schema: str):
        async with self.sessions() as session:
            row = await session.scalar(select(m.ParseBatch).where(m.ParseBatch.artifact_hash == digest,
                m.ParseBatch.parser_version == parser, m.ParseBatch.schema_version == schema))
            return (row.source_id, row.payload, row.error) if row else None

    async def save_parse(self, source_id: str, digest: str, parser: str, schema: str, rows: list[dict], error: str | None):
        async with self.sessions() as session, session.begin():
            try:
                async with session.begin_nested():
                    session.add(m.ParseBatch(id=str(uuid4()), source_id=source_id, artifact_hash=digest,
                        parser_version=parser, schema_version=schema, payload=rows, error=error))
                    await session.flush()
                return source_id, rows, error
            except IntegrityError:
                existing = await session.scalar(select(m.ParseBatch).where(m.ParseBatch.artifact_hash == digest,
                    m.ParseBatch.parser_version == parser, m.ParseBatch.schema_version == schema))
                if existing is None:
                    raise
                return existing.source_id, existing.payload, existing.error

    async def save_evaluation(self, report: c.QualityReport, records: list[c.NormalizedRecord]) -> None:
        async with self.sessions() as session, session.begin():
            try:
                async with session.begin_nested():
                    session.add(m.QualityReport(id=report.id, source_id=report.source_id, artifact_hash=report.artifact_hash,
                        observation_id=report.observation_id, parser_version=report.parser_version, schema_version=report.schema_version,
                        status=report.status.value, payload=_data(report)))
                    await session.flush()
                    session.add_all([m.NormalizedRecord(**record.model_dump()) for record in records])
                    await session.flush()
            except IntegrityError:
                if await session.get(m.QualityReport, report.id) is None:
                    raise

    async def get_report(self, report_id: str) -> c.QualityReport | None:
        async with self.sessions() as session:
            row = await session.get(m.QualityReport, report_id)
            return c.QualityReport.model_validate(row.payload) if row else None

    async def list_records(self, report_id: str) -> list[c.NormalizedRecord]:
        async with self.sessions() as session:
            rows = await session.scalars(select(m.NormalizedRecord).where(m.NormalizedRecord.quality_report_id == report_id).order_by(m.NormalizedRecord.record_key))
            return [c.NormalizedRecord.model_validate(row) for row in rows]

    async def finish_failure(self, run: c.CrawlRun, incident: c.RepairIncident, now: datetime) -> None:
        async with self.sessions() as session, session.begin():
            result = await session.execute(update(m.CrawlRun).where(_fence(run, now)).values(**_values(run)))
            if result.rowcount != 1:
                raise LeaseLost("Expired execution cannot finish a run")
            session.add(m.RepairIncident(id=incident.id, run_id=run.id, source_id=run.source_id,
                observation_id=incident.observation_id, category=incident.category.value, status=incident.status,
                created_at=incident.created_at, retain_until=incident.retain_until,
                detail=incident.detail, payload=_data(incident)))

    async def list_incidents(self, limit: int = 100) -> list[c.RepairIncident]:
        async with self.sessions() as session:
            rows = await session.scalars(select(m.RepairIncident).order_by(m.RepairIncident.created_at.desc()).limit(min(max(limit, 1), 1000)))
            return [c.RepairIncident.model_validate(row.payload) for row in rows]

    async def cleanup(self, now: datetime, store) -> dict[str, int]:
        observations_deleted, blobs_deleted = 0, 0
        async with self.sessions() as session, session.begin():
            protected = select(m.RepairIncident.observation_id).where(m.RepairIncident.retain_until > now,
                                                                      m.RepairIncident.observation_id.is_not(None))
            active_runs = select(m.CrawlRun.id).where(m.CrawlRun.status.in_(["queued", "running"]))
            observations = list(await session.scalars(select(m.ArtifactObservation).where(
                m.ArtifactObservation.expires_at <= now, m.ArtifactObservation.id.not_in(protected),
                m.ArtifactObservation.run_id.not_in(active_runs)).with_for_update()))
            for observation in observations:
                reports = select(m.QualityReport.id).where(m.QualityReport.observation_id == observation.id)
                await session.execute(update(m.CrawlRun).where(m.CrawlRun.observation_id == observation.id).values(
                    observation_id=None, artifact_hash=None, quality_report_id=None))
                await session.execute(delete(m.NormalizedRecord).where(m.NormalizedRecord.quality_report_id.in_(reports)))
                await session.execute(delete(m.QualityReport).where(m.QualityReport.observation_id == observation.id))
                # Incident history remains readable after its 90-day evidence window.
                incidents = await session.scalars(select(m.RepairIncident).where(m.RepairIncident.observation_id == observation.id))
                for incident in incidents:
                    incident.observation_id = None
                    incident.payload = {**incident.payload, "observation_id": None, "artifact_hash": None}
                await session.flush()
                await session.delete(observation)
                observations_deleted += 1
            await session.flush()
            referenced = select(m.ArtifactObservation.artifact_hash)
            blobs = list(await session.scalars(select(m.RawArtifact).where(m.RawArtifact.artifact_hash.not_in(referenced)).with_for_update()))
            for blob in blobs:
                await session.execute(delete(m.ParseBatch).where(m.ParseBatch.artifact_hash == blob.artifact_hash))
                await session.delete(blob)
                blobs_deleted += 1
        # Delete files only after the database transaction committed. The same
        # digest lock in save_observation prevents racing a new reference; that
        # writer republishes its bytes while holding this lock. Orphans left by a
        # killed collector are found on the next pass without losing live evidence.
        for digest in store.digests():
            async with self.sessions() as session, session.begin():
                await _lock_blob(session, digest)
                if await session.get(m.RawArtifact, digest) is None:
                    store.delete(digest)
        return {"observations_deleted": observations_deleted, "blobs_deleted": blobs_deleted}


# Structural duck typing keeps custom offline repositories injectable.
CrawlerRepository = SqlAlchemyCrawlerRepository
