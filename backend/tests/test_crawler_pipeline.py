"""Offline integration against actual SQLite constraints and immutable artifacts."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.crawler.adapters import HttpFetchResult, LocalDynamicAdapter, default_adapters
from app.crawler.artifacts import LocalArtifactStore
from app.crawler.contracts import ErrorCategory, QualityStatus, RunStatus
from app.crawler.errors import CrawlError
from app.crawler.pipeline import CrawlerPipeline
from app.crawler.registry import get_source
from app.crawler.repository import SqlAlchemyCrawlerRepository
from app.database import Base
from app.models import crawler as models


NOW = datetime(2026, 9, 21, 3, tzinfo=timezone.utc)
CATALOG = b'var r = [["000001","PY","fund one","equity","P"]];'


class ScriptedFetcher:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    async def fetch(self, source, target):
        self.calls.append((source, target))
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


class NoWaitLimiter:
    async def acquire(self):
        pass


@pytest.fixture
async def env(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'crawler.sqlite').as_posix()}")
    @event.listens_for(engine.sync_engine, "connect")
    def foreign_keys(connection, record):
        connection.execute("PRAGMA foreign_keys=ON")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    repository = SqlAlchemyCrawlerRepository(sessions)
    store, delays, now = LocalArtifactStore(tmp_path / "artifacts"), [], [NOW]
    async def sleep(delay):
        delays.append(delay)
        now[0] += timedelta(seconds=delay)
    def pipeline(responses, **kwargs):
        fetcher = ScriptedFetcher(responses)
        worker = CrawlerPipeline(fetcher, repository, store, clock=lambda: now[0], sleep=sleep,
                                 limiter_factory=lambda _: NoWaitLimiter(), **kwargs)
        return worker, fetcher
    async def count(model):
        async with sessions() as session:
            return await session.scalar(select(func.count()).select_from(model))
    yield SimpleNamespace(pipeline=pipeline, repo=repository, store=store, count=count, delays=delays,
                          now=now, sessions=sessions)
    await engine.dispose()


async def test_fetch_idempotency_and_new_schedule_parse_dedup(env):
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, CATALOG), HttpFetchResult(200, CATALOG)])
    first = await pipeline.run("fund_catalog", "catalog", "2026-09-21")
    duplicate = await pipeline.run("fund_catalog", "all", "2026-09-21")
    assert first.run.status == RunStatus.SUCCEEDED
    assert duplicate.run.id == first.run.id and duplicate.cached and len(fetcher.calls) == 1
    env.now[0] += timedelta(days=1)
    second = await pipeline.run("fund_catalog", "catalog", "2026-09-22")
    assert second.run.id != first.run.id and second.cached and len(fetcher.calls) == 2
    assert await env.count(models.RawArtifact) == 1
    assert await env.count(models.ParseBatch) == 1
    assert await env.count(models.CrawlRun) == 2


async def test_concurrent_same_schedule_claim_fetches_only_once(env):
    started, release = asyncio.Event(), asyncio.Event()
    class WaitingFetcher:
        calls = 0
        async def fetch(self, source, target):
            self.calls += 1
            started.set()
            await release.wait()
            return HttpFetchResult(200, CATALOG)
    pipeline, _ = env.pipeline([])
    pipeline.fetcher = fetcher = WaitingFetcher()
    first_task = asyncio.create_task(pipeline.run("fund_catalog", "catalog", "slot"))
    await started.wait()
    duplicate = await pipeline.run("fund_catalog", "all", "slot")
    assert duplicate.run.status == RunStatus.RUNNING and duplicate.cached
    release.set()
    first = await first_task
    assert first.run.status == RunStatus.SUCCEEDED and fetcher.calls == 1


async def test_malformed_payload_is_saved_once_and_never_refetched_for_replay(env):
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, b"<html>upstream changed</html>")])
    first = await pipeline.run("fund_catalog", "catalog", "slot")
    duplicate = await pipeline.run("fund_catalog", "catalog", "slot")
    replay = await pipeline.replay(first.observation.id)
    assert first.run.status == RunStatus.FAILED and first.run.error_category == ErrorCategory.PARSE
    assert first.quality_report.status == QualityStatus.PARSE_FAILED
    assert duplicate.run.id == first.run.id and replay.cached
    assert len(fetcher.calls) == 1 and env.delays == []
    assert await env.count(models.RawArtifact) == 1 and await env.count(models.RepairIncident) == 1
    assert await env.count(models.NormalizedRecord) == 0


@pytest.mark.parametrize("status,body,category", [(401, b"auth", ErrorCategory.AUTH),
                                                (403, b"denied", ErrorCategory.AUTH),
                                                (200, b"<html>captcha challenge</html>", ErrorCategory.CAPTCHA)])
async def test_auth_and_captcha_are_blocked_without_retry(env, status, body, category):
    pipeline, fetcher = env.pipeline([HttpFetchResult(status, body)])
    result = await pipeline.run("fund_catalog", "catalog", "slot")
    assert result.run.status == RunStatus.BLOCKED and result.run.error_category == category
    assert result.run.attempts == 1 and len(fetcher.calls) == 1 and env.delays == []
    assert await env.count(models.ParseBatch) == 0
    incidents = await env.repo.list_incidents()
    assert incidents[0].requires_human and incidents[0].artifact_hash == result.artifact.artifact_hash
    with pytest.raises(CrawlError) as failure:
        await pipeline.replay(result.observation.id)
    assert failure.value.blocked


async def test_retry_after_then_server_then_success_with_three_attempts(env):
    pipeline, fetcher = env.pipeline([HttpFetchResult(429, b"rate", {"Retry-After": "7"}),
                                      HttpFetchResult(503, b"outage"), HttpFetchResult(200, CATALOG)])
    result = await pipeline.run("fund_catalog", "catalog", "slot")
    assert result.run.status == RunStatus.SUCCEEDED and result.run.attempts == 3
    assert env.delays == [7, 1] and len(fetcher.calls) == 3
    assert await env.count(models.RawArtifact) == 3


@pytest.mark.parametrize("failure,category", [(TimeoutError(), ErrorCategory.TIMEOUT),
                                             (HttpFetchResult(503, b"down"), ErrorCategory.SERVER),
                                             (HttpFetchResult(429, b"rate"), ErrorCategory.RATE_LIMIT)])
async def test_transient_failures_stop_after_three_attempts(env, failure, category):
    pipeline, fetcher = env.pipeline([failure, failure, failure])
    result = await pipeline.run("fund_catalog", "catalog", "slot")
    assert result.run.status == RunStatus.FAILED and result.run.error_category == category
    assert result.run.attempts == 3 and len(fetcher.calls) == 3
    assert env.delays == [0.5, 1]


async def test_real_asyncio_source_timeout_keeps_upstream_retry_policy(env):
    class HangingFetcher:
        calls = 0
        async def fetch(self, source, target):
            self.calls += 1
            await asyncio.sleep(1)

    source = get_source("fund_catalog").model_copy(update={"timeout_seconds": 0.01})
    fetcher = HangingFetcher()
    async def retry_sleep(delay):
        env.delays.append(delay)
        env.now[0] += timedelta(seconds=delay)
    pipeline = CrawlerPipeline(fetcher, env.repo, env.store, clock=lambda: env.now[0], sleep=retry_sleep,
                               limiter_factory=lambda _: NoWaitLimiter(),
                               source_resolver=lambda source_id: source if source_id == source.source_id else get_source(source_id))
    result = await pipeline.run("fund_catalog", "catalog", "real-asyncio-timeout")
    assert result.run.status == RunStatus.FAILED and result.run.error_category == ErrorCategory.TIMEOUT
    assert result.run.attempts == fetcher.calls == 3 and env.delays == [0.5, 1]


async def test_long_retry_after_does_not_retry_early(env):
    pipeline, fetcher = env.pipeline([HttpFetchResult(429, b"slow down", {"Retry-After": "600"})])
    result = await pipeline.run("fund_catalog", "catalog", "slot")
    assert result.run.error_category == ErrorCategory.RATE_LIMIT
    assert len(fetcher.calls) == 1 and env.delays == []


async def test_replay_is_deterministic_and_explicit_versions_are_enforced(env):
    class AdapterV2(LocalDynamicAdapter):
        parser_version = "local_dynamic_lab.v2"
        def normalize(self, records):
            return [{**row, "new_field": True} for row in super().normalize(records)]
    adapters = default_adapters()
    v2 = AdapterV2()
    adapters[(v2.source_id, v2.parser_version, v2.schema_version)] = v2
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, b'{"records":[{"id":"a","value":1}]}')], adapters=adapters)
    first = await pipeline.run("local_dynamic_lab", "http://127.0.0.1:8123/lab", "slot")
    env.now[0] += timedelta(days=100)
    replay = await pipeline.replay(first.observation.id)
    assert replay.quality_report == first.quality_report and replay.records == first.records
    changed = await pipeline.replay(first.observation.id, parser_version=v2.parser_version)
    assert changed.records[0].payload["new_field"] and changed.quality_report.output_hash != replay.quality_report.output_hash
    assert await env.count(models.ParseBatch) == 2 and len(fetcher.calls) == 1
    with pytest.raises(ValueError, match="not registered"):
        await pipeline.replay(first.observation.id, parser_version="unknown.v9")
    with pytest.raises(ValueError, match="not registered"):
        await pipeline.replay(first.observation.id, schema_version="unknown.v9")


@pytest.mark.parametrize("body", [b'{"records":[{"value":1}]}', b'{"records":[{"id":"a"},{"id":"a"}]}'])
async def test_quality_rejection_creates_incident_without_accepted_records(env, body):
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, body)])
    result = await pipeline.run("local_dynamic_lab", "http://127.0.0.1/lab", "slot")
    assert result.run.status == RunStatus.REJECTED and result.quality_report.status == QualityStatus.REJECTED
    assert result.records == [] and await env.count(models.NormalizedRecord) == 0
    assert (await env.repo.list_incidents())[0].category == ErrorCategory.QUALITY
    assert len(fetcher.calls) == 1


async def test_new_schedule_rechecks_freshness_without_reparsing(env):
    body = b'var fS_code="000001";var Data_netWorthTrend=[{"x":1788883200000,"y":1.2}];var Data_ACWorthTrend=[];'
    pipeline, _ = env.pipeline([HttpFetchResult(200, body), HttpFetchResult(200, body)])
    first = await pipeline.run("fund_nav", "000001", "first")
    assert first.run.status == RunStatus.SUCCEEDED
    env.now[0] += timedelta(days=5)
    stale = await pipeline.run("fund_nav", "000001", "second")
    assert stale.cached and stale.run.status == RunStatus.REJECTED
    assert {issue.rule for issue in stale.quality_report.issues} == {"freshness"}
    replay = await pipeline.replay(first.observation.id)
    assert replay.quality_report == first.quality_report and replay.quality_report.status == QualityStatus.ACCEPTED
    assert await env.count(models.ParseBatch) == 1


async def test_pipeline_rejects_off_allowlist_before_fetch_or_claim(env):
    pipeline, fetcher = env.pipeline([])
    with pytest.raises(ValueError, match="allowlist"):
        await pipeline.run("fund_nav", "https://evil.test/000001", "slot")
    assert not fetcher.calls and await env.count(models.CrawlRun) == 0


async def test_fetcher_redirect_escape_is_blocked(env):
    pipeline, _ = env.pipeline([HttpFetchResult(200, CATALOG, url="https://fund.eastmoney.com/other")])
    result = await pipeline.run("fund_catalog", "catalog", "slot")
    assert result.run.status == RunStatus.BLOCKED and result.run.error_category == ErrorCategory.POLICY
    assert await env.count(models.ParseBatch) == 0
