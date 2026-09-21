"""Queue -> leased execution -> observation -> deterministic parsing and quality."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timedelta
import math
from uuid import NAMESPACE_URL, uuid4, uuid5

from app.crawler.adapters import Fetcher, SourceAdapter, default_adapters
from app.crawler.artifacts import LocalArtifactStore, safe_headers
from app.crawler.contracts import (ArtifactObservation, CrawlRun, ErrorCategory, NormalizedRecord,
    PipelineResult, QualityIssue, QualityReport, QualityStatus, RepairIncident, RunStatus, SourceDefinition, utc_now)
from app.crawler.errors import CrawlError, exception_error, is_task_infrastructure_error, response_error
from app.crawler.quality import evaluate_quality, record_key, stable_json
from app.crawler.rate_limit import RateLimiter, TokenBucket
from app.crawler.registry import canonicalize_target, get_source
from app.crawler.repository import CrawlerRepository, LeaseLost
from app.crawler.retry import RetryPolicy


class CrawlerPipeline:
    def __init__(self, fetcher: Fetcher, repository: CrawlerRepository, artifact_store: LocalArtifactStore,
                 adapters: Mapping[tuple[str, str, str], SourceAdapter] | None = None, *,
                 retry_policy: RetryPolicy | None = None, clock: Callable[[], datetime] = utc_now,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 limiter_factory: Callable[[SourceDefinition], RateLimiter] | None = None,
                 source_resolver: Callable[[str], SourceDefinition] = get_source):
        self.fetcher, self.repository, self.artifact_store = fetcher, repository, artifact_store
        self.adapters = dict(default_adapters() if adapters is None else adapters)
        self.retry_policy = retry_policy or RetryPolicy()
        self.clock, self.sleep, self.source_resolver = clock, sleep, source_resolver
        self._limiter_factory = limiter_factory or (lambda source: TokenBucket(source.requests_per_second, source.burst))
        self._limiters = {}

    def _adapter(self, source: SourceDefinition, parser: str, schema: str) -> SourceAdapter:
        adapter = self.adapters.get((source.source_id, parser, schema))
        if adapter is None or (adapter.source_id, adapter.parser_version, adapter.schema_version) != (source.source_id, parser, schema):
            raise ValueError("Requested parser/schema implementation is not registered")
        return adapter

    async def prepare(self, source_id: str, target: str, schedule_slot: str) -> CrawlRun:
        source = self.source_resolver(source_id)
        if not source.enabled:
            raise ValueError("Crawler source is disabled")
        adapter = self._adapter(source, source.parser_version, source.schema_version)
        canonical = canonicalize_target(source, adapter.build_target(target))
        run = CrawlRun(id=str(uuid5(NAMESPACE_URL, stable_json([source_id, canonical, schedule_slot]))),
            source_id=source_id, canonical_target=canonical, schedule_slot=schedule_slot,
            parser_version=adapter.parser_version, schema_version=adapter.schema_version, started_at=self.clock(),
            attempt_limit=self.retry_policy.max_attempts)
        await self.repository.ensure_source(source)
        return await self.repository.prepare_run(run)

    async def run(self, source_id: str, target: str, schedule_slot: str) -> PipelineResult:
        prepared = await self.prepare(source_id, target, schedule_slot)
        return await self.execute(prepared.id)

    async def execute(self, run_id: str, owner: str | None = None, lease_seconds: float = 120) -> PipelineResult:
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("Lease duration must be finite and positive")
        run, claimed = await self.repository.acquire_run(run_id, owner or str(uuid4()), self.clock(), lease_seconds)
        if not claimed:
            return await self._existing_result(run)
        try:
            return await self._execute_owned(run, lease_seconds)
        except LeaseLost:
            return await self._existing_result(await self.repository.get_run(run.id))

    async def _execute_owned(self, run: CrawlRun, lease_seconds: float) -> PipelineResult:
        source = self.source_resolver(run.source_id)
        adapter = self._adapter(source, run.parser_version, run.schema_version)
        if not source.enabled:
            return await self._fail(run, CrawlError(ErrorCategory.POLICY, "Source is disabled", blocked=True))
        canonicalize_target(source, run.canonical_target)
        if source.source_id not in self._limiters:
            self._limiters[source.source_id] = self._limiter_factory(source)
        limiter = self._limiters[source.source_id]
        observation = await self.repository.get_observation(run.observation_id) if run.observation_id else None
        # A committed response survives a killed worker. Resume processing that exact
        # response before considering another network attempt.
        if observation and observation.attempt == run.attempts:
            body = self.artifact_store.read(observation.artifact_hash)
            error = response_error(observation.status_code, body, observation.headers)
            if error is None:
                return await self._complete_parse(run, source, adapter, observation)
            if not await self._retry(run, error, lease_seconds, observation.captured_at):
                return await self._fail(run, error)
        while run.attempts < run.attempt_limit:
            await self.repository.heartbeat(run, self.clock(), lease_seconds)
            try:
                await limiter.acquire()
            except CrawlError as error:
                return await self._fail(run, error)
            run.attempts += 1
            await self.repository.save_run(run, self.clock())
            repository_write = False
            try:
                async with asyncio.timeout(source.timeout_seconds):
                    response = await self.fetcher.fetch(source, run.canonical_target)
                if response.url is not None:
                    try:
                        same = canonicalize_target(source, response.url) == run.canonical_target
                    except ValueError:
                        same = False
                    if not same:
                        raise CrawlError(ErrorCategory.POLICY, "Fetcher returned an unapproved target", blocked=True)
                now = self.clock()
                blob = self.artifact_store.put(response.body, source=source, target=run.canonical_target)
                headers = safe_headers(response.headers)
                observation = ArtifactObservation(run_id=run.id, attempt=run.attempts, source_id=run.source_id,
                    canonical_target=run.canonical_target, artifact_hash=blob.artifact_hash,
                    status_code=response.status_code, headers=headers, content_type=headers.get("content-type"),
                    captured_at=now, expires_at=now + timedelta(days=source.retention_days))
                repository_write = True
                await self.repository.save_observation(run, blob, observation, now,
                    publish=lambda: self.artifact_store.put(response.body, source=source, target=run.canonical_target))
                repository_write = False
                error = response_error(response.status_code, response.body, response.headers)
                if error:
                    raise error
            except LeaseLost:
                raise
            except Exception as exc:
                if repository_write and is_task_infrastructure_error(exc):
                    # An evidence commit outage is not an upstream/parser
                    # failure. Preserve the lease for a later fenced takeover.
                    raise
                error = exception_error(exc)
                if not await self._retry(run, error, lease_seconds):
                    return await self._fail(run, error)
                continue
            return await self._complete_parse(run, source, adapter, observation)
        return await self._fail(run, CrawlError(ErrorCategory.TRANSPORT, "Execution attempt budget exhausted after worker interruption"))

    async def _retry(self, run: CrawlRun, error: CrawlError, lease_seconds: float,
                     captured_at: datetime | None = None) -> bool:
        attempt = self.retry_policy.max_attempts - (run.attempt_limit - run.attempts)
        delay = self.retry_policy.delay(error, attempt, captured_at or self.clock())
        if delay is None:
            return False
        if captured_at is not None:
            delay = max(0, delay - (self.clock() - captured_at).total_seconds())
        await self.repository.heartbeat(run, self.clock(), max(lease_seconds, delay + 5))
        from app.crawler.metrics import RETRIES
        RETRIES.labels(run.source_id, error.category.value).inc()
        await self.sleep(delay)
        return True

    async def _complete_parse(self, run: CrawlRun, source: SourceDefinition, adapter: SourceAdapter,
                              observation: ArtifactObservation) -> PipelineResult:
        try:
            report, records, cached = await self._parse(source, adapter, observation)
        except (ValueError, OSError) as exc:
            if is_task_infrastructure_error(exc):
                # asyncpg initial-connect failures may surface before
                # SQLAlchemy can wrap them; do not persist a false STORAGE
                # incident for a database outage.
                raise
            return await self._fail(run, CrawlError(ErrorCategory.STORAGE, f"Evidence unavailable ({type(exc).__name__})"))
        run.quality_report_id = report.id
        if report.status != QualityStatus.ACCEPTED:
            category = ErrorCategory.PARSE if report.status == QualityStatus.PARSE_FAILED else ErrorCategory.QUALITY
            return await self._fail(run, CrawlError(category, "Payload failed parsing or quality checks"), report, cached)
        run.status, run.finished_at = RunStatus.SUCCEEDED, self.clock()
        await self.repository.save_run(run, self.clock())
        from app.crawler.metrics import record_result
        record_result(run, report)
        return PipelineResult(run=run, artifact=await self.repository.get_artifact(observation.artifact_hash),
                              observation=observation, quality_report=report, records=records, cached=cached)

    async def replay(self, observation_id: str, parser_version: str | None = None,
                     schema_version: str | None = None) -> PipelineResult:
        observation = await self.repository.get_observation(observation_id)
        if observation is None:
            raise ValueError("Observation does not exist or has expired")
        source = self.source_resolver(observation.source_id)
        run = await self.repository.get_run(observation.run_id)
        adapter = self._adapter(source, parser_version or run.parser_version, schema_version or run.schema_version)
        body = self.artifact_store.read(observation.artifact_hash)
        error = response_error(observation.status_code, body, observation.headers)
        if error:
            raise error
        report, records, cached = await self._parse(source, adapter, observation)
        return PipelineResult(artifact=await self.repository.get_artifact(observation.artifact_hash),
                              observation=observation, quality_report=report, records=records, cached=cached)

    async def _parse(self, source: SourceDefinition, adapter: SourceAdapter, observation: ArtifactObservation):
        digest, parser, schema = observation.artifact_hash, adapter.parser_version, adapter.schema_version
        report_id = str(uuid5(NAMESPACE_URL, stable_json([observation.id, parser, schema])))
        previous_report = await self.repository.get_report(report_id)
        if previous_report:
            return previous_report, await self.repository.list_records(report_id), True
        existing = await self.repository.get_parse(digest, parser, schema)
        if existing is None:
            body = self.artifact_store.read(digest)
            try:
                rows, parse_error = adapter.normalize(adapter.parse(body)), None
            except Exception as exc:
                rows, parse_error = [], f"Parser rejected payload ({type(exc).__name__})"
            existing = await self.repository.save_parse(source.source_id, digest, parser, schema, rows, parse_error)
            cached = False
        else:
            cached = True
        parsed_source, rows, parse_error = existing
        if parsed_source != source.source_id:
            raise ValueError("Parser version belongs to a different source")
        error_rule = "parse"
        validator = getattr(adapter, "validate_target", None)
        response_validator = getattr(adapter, "validate_response", None)
        if parse_error is None and (validator is not None or response_validator is not None):
            # Storage failures belong to evidence availability, not identity
            # validation, including when normalized parsing came from cache.
            response_body = self.artifact_store.read(digest) if response_validator is not None else None
            try:
                if response_validator is not None:
                    response_validator(response_body, observation.canonical_target)
                if validator is not None:
                    validator(rows, observation.canonical_target)
            except Exception:
                # Target-dependent rejection belongs to this observation only.
                # Never poison the hash/parser/schema cache for another target.
                parse_error = "Response identity does not match the canonical target"
                error_rule = "target_binding"
        if parse_error:
            report = QualityReport(source_id=source.source_id, artifact_hash=digest, parser_version=parser,
                schema_version=schema, status=QualityStatus.PARSE_FAILED, record_count=len(rows),
                issues=[QualityIssue(rule=error_rule, message=parse_error)], evaluated_at=observation.captured_at)
        else:
            report = evaluate_quality(rows, source, digest, observation.captured_at, parser, schema)
        report.id, report.observation_id = report_id, observation.id
        records = []
        if report.status == QualityStatus.ACCEPTED:
            for row in rows:
                key = record_key(row, source)
                records.append(NormalizedRecord(id=str(uuid5(NAMESPACE_URL, f"{report_id}/{key}")),
                    quality_report_id=report_id, source_id=source.source_id, artifact_hash=digest,
                    parser_version=parser, schema_version=schema, record_key=key, payload=row))
        records.sort(key=lambda row: row.record_key)
        await self.repository.save_evaluation(report, records)
        return report, records, cached

    async def _existing_result(self, run: CrawlRun) -> PipelineResult:
        artifact = await self.repository.get_artifact(run.artifact_hash) if run.artifact_hash else None
        observation = await self.repository.get_observation(run.observation_id) if run.observation_id else None
        report = await self.repository.get_report(run.quality_report_id) if run.quality_report_id else None
        records = await self.repository.list_records(report.id) if report and run.status == RunStatus.SUCCEEDED else []
        return PipelineResult(run=run, artifact=artifact, observation=observation, quality_report=report, records=records, cached=True)

    async def _fail(self, run: CrawlRun, error: CrawlError, report: QualityReport | None = None,
                    cached: bool = False) -> PipelineResult:
        run.status = RunStatus.BLOCKED if error.blocked else RunStatus.REJECTED if error.category == ErrorCategory.QUALITY else RunStatus.FAILED
        now = self.clock()
        run.error_category, run.error_message, run.finished_at = error.category, str(error), now
        incident = RepairIncident(run_id=run.id, source_id=run.source_id, artifact_hash=run.artifact_hash,
            observation_id=run.observation_id, category=error.category, detail=str(error), created_at=now,
            retain_until=now + timedelta(days=90))
        await self.repository.finish_failure(run, incident, now)
        from app.crawler.metrics import record_result
        record_result(run, report)
        result = await self._existing_result(run)
        result.cached = cached
        return result
