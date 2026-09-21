"""Synthetic SQLite/eager queue tests, never evidence of real Redis workers."""

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from celery.exceptions import Retry
from fastapi import FastAPI
import httpx
import pytest
from kombu.exceptions import OperationalError as BrokerOperationalError
from redis.exceptions import (AuthenticationError, ConnectionError as RedisConnectionError,
                              ResponseError, TimeoutError as RedisTimeoutError)
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.api import crawler as api
from app.crawler.adapters import HttpFetchResult, LocalDynamicAdapter
from app.crawler.browser import PlaywrightFetcher
from app.crawler.celery_app import celery_app
from app.crawler.contracts import ErrorCategory, RunStatus, SourceMode
from app.crawler.errors import CrawlError
from app.crawler.pipeline import CrawlerPipeline
from app.crawler.registry import canonicalize_target, get_source
from app.crawler.repository import LeaseLost
from app.crawler import tasks
from app.crawler.rate_limit import RedisTokenBucket, REDIS_BUCKET_SCRIPT
from app.models import crawler as models
from tests.test_crawler_pipeline import env, CATALOG, NOW, NoWaitLimiter, ScriptedFetcher


def _deliver(task, run_id, *, retries=0, headers=None):
    """Run a worker request locally; tests mock only message publication."""
    task.push_request(id="offline-delivery", args=[run_id], kwargs={}, retries=retries,
                      headers=headers, called_directly=False, is_eager=False)
    try:
        return task.run(run_id)
    finally:
        task.pop_request()


def _task_runtime(env, monkeypatch, fetcher):
    @asynccontextmanager
    async def runtime():
        yield env.repo, env.store

    monkeypatch.setattr(tasks, "runtime", runtime)
    monkeypatch.setattr(tasks.settings, "crawler_eager", True)
    monkeypatch.setattr(tasks, "utc_now", lambda: env.now[0])
    monkeypatch.setattr(tasks, "HttpFetcher", lambda: fetcher)
    monkeypatch.setattr(tasks, "CrawlerPipeline", lambda *args, **kwargs:
                        CrawlerPipeline(*args, clock=lambda: env.now[0], **kwargs))


async def test_prepare_identity_and_duplicate_delivery(env):
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, CATALOG)])
    first = await pipeline.prepare("fund_catalog", "catalog", "slot")
    second = await pipeline.prepare("fund_catalog", "all", "slot")
    assert first.id == second.id and first.status == RunStatus.QUEUED and not fetcher.calls
    result = await pipeline.execute(first.id)
    duplicate = await pipeline.execute(first.id)
    assert result.run.id == duplicate.run.id and duplicate.cached
    assert len(fetcher.calls) == 1 and await env.count(models.ArtifactObservation) == 1


async def test_committed_observation_survives_worker_crash_and_lease_takeover(env, monkeypatch):
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, CATALOG)])
    run = await pipeline.prepare("fund_catalog", "catalog", "slot")
    save = env.repo.save_observation
    async def crash_after_commit(*args, **kwargs):
        await save(*args, **kwargs)
        raise asyncio.CancelledError("Simulated process loss after durable evidence")
    monkeypatch.setattr(env.repo, "save_observation", crash_after_commit)
    with pytest.raises(asyncio.CancelledError):
        await pipeline.execute(run.id, owner="lost-worker", lease_seconds=10)
    persisted = await env.repo.get_run(run.id)
    assert persisted.status == RunStatus.RUNNING and persisted.observation_id and persisted.attempts == 1
    denied = await pipeline.execute(run.id, owner="early-worker", lease_seconds=10)
    assert denied.run.owner == "lost-worker" and denied.run.status == RunStatus.RUNNING
    monkeypatch.setattr(env.repo, "save_observation", save)
    env.now[0] += timedelta(seconds=11)
    recovered = await pipeline.execute(run.id, owner="replacement-worker", lease_seconds=10)
    assert recovered.run.status == RunStatus.SUCCEEDED and recovered.run.owner == "replacement-worker"
    assert len(fetcher.calls) == 1 and await env.count(models.ArtifactObservation) == 1


async def test_lease_fences_old_worker_after_takeover(env):
    started, release = asyncio.Event(), asyncio.Event()
    class PausingFetcher:
        calls = 0
        async def fetch(self, source, target):
            self.calls += 1
            if self.calls == 1:
                started.set()
                await release.wait()
                return HttpFetchResult(200, CATALOG.replace(b"fund one", b"old worker"))
            return HttpFetchResult(200, CATALOG)
    pipeline, _ = env.pipeline([])
    pipeline.fetcher = PausingFetcher()
    run = await pipeline.prepare("fund_catalog", "catalog", "slot")
    old = asyncio.create_task(pipeline.execute(run.id, owner="old", lease_seconds=10))
    await started.wait()
    env.now[0] += timedelta(seconds=11)
    new = await pipeline.execute(run.id, owner="new", lease_seconds=10)
    release.set()
    stale = await old
    assert new.run.status == stale.run.status == RunStatus.SUCCEEDED
    assert stale.run.owner == "new" and stale.records[0].payload["name"] == "fund one"
    assert await env.count(models.ArtifactObservation) == 1


async def test_same_blob_has_distinct_status_target_and_source_observations(env):
    pipeline, fetcher = env.pipeline([HttpFetchResult(403, CATALOG, {"Set-Cookie": "secret"}),
                                    HttpFetchResult(200, CATALOG), HttpFetchResult(200, CATALOG)])
    denied = await pipeline.run("fund_catalog", "catalog", "denied")
    accepted = await pipeline.run("fund_catalog", "https://fund.eastmoney.com/another", "accepted")
    other_source = await pipeline.run("tracking_index", "000001", "other-source")
    assert await env.count(models.RawArtifact) == 1 and await env.count(models.ArtifactObservation) == 3
    assert denied.observation.id != accepted.observation.id and accepted.observation.id != other_source.observation.id
    assert denied.observation.headers == {}
    with pytest.raises(CrawlError) as error:
        await pipeline.replay(denied.observation.id)
    assert error.value.category == ErrorCategory.AUTH
    replay = await pipeline.replay(accepted.observation.id)
    assert replay.quality_report.status.value == "accepted"
    assert replay.observation.canonical_target.endswith("/another")
    assert other_source.observation.source_id == "tracking_index" and other_source.run.error_category == ErrorCategory.PARSE
    assert len(fetcher.calls) == 3


async def test_requeue_preserves_observation_history_and_increments_attempts(env):
    pipeline, fetcher = env.pipeline([HttpFetchResult(403, CATALOG), HttpFetchResult(200, CATALOG)])
    blocked = await pipeline.run("fund_catalog", "catalog", "slot")
    run = await env.repo.requeue(blocked.run.id)
    assert run.id == blocked.run.id and run.status == RunStatus.QUEUED and run.generation == 1
    assert run.observation_id is None and run.attempts == 1 and run.attempt_limit == 4
    completed = await pipeline.execute(run.id)
    assert completed.run.status == RunStatus.SUCCEEDED and completed.observation.attempt == 2
    with pytest.raises(CrawlError):
        await pipeline.replay(blocked.observation.id)
    assert await env.count(models.ArtifactObservation) == 2 and len(fetcher.calls) == 2


async def test_retention_preserves_failure_evidence_for_ninety_days(env):
    pipeline, _ = env.pipeline([HttpFetchResult(200, CATALOG), HttpFetchResult(403, CATALOG)])
    success = await pipeline.run("fund_catalog", "catalog", "success")
    failure = await pipeline.run("fund_catalog", "catalog", "failure")
    env.now[0] += timedelta(days=31)
    result = await env.repo.cleanup(env.now[0], env.store)
    assert result == {"observations_deleted": 1, "blobs_deleted": 0}
    assert await env.repo.get_observation(success.observation.id) is None
    assert await env.repo.get_observation(failure.observation.id) is not None
    assert env.store.read(failure.artifact.artifact_hash) == CATALOG
    env.now[0] += timedelta(days=60)
    result = await env.repo.cleanup(env.now[0], env.store)
    assert result == {"observations_deleted": 1, "blobs_deleted": 1}
    with pytest.raises(FileNotFoundError):
        env.store.read(failure.artifact.artifact_hash)
    assert await env.count(models.ParseBatch) == 0 and await env.count(models.NormalizedRecord) == 0
    assert (await env.repo.list_incidents())[0].observation_id is None


def test_celery_routes_delivery_safety_and_cleanup_only_beat(monkeypatch):
    assert celery_app.conf.task_acks_late and celery_app.conf.task_reject_on_worker_lost
    assert celery_app.conf.broker_transport_options["visibility_timeout"] == 180
    assert celery_app.conf.task_serializer == "json" and celery_app.conf.accept_content == ["json"]
    assert {item["task"] for item in celery_app.conf.beat_schedule.values()} == {"app.crawler.tasks.cleanup_artifacts"}
    calls = []
    async def execute(run_id, mode):
        calls.append((run_id, mode))
        return {"run_id": run_id, "mode": mode.value}
    monkeypatch.setattr(tasks, "_execute", execute)
    assert tasks.execute_http.apply(args=["synthetic-http"], throw=True).get()["mode"] == "http"
    assert tasks.execute_browser.apply(args=["synthetic-browser"], throw=True).get()["mode"] == "browser"
    assert calls == [("synthetic-http", SourceMode.HTTP), ("synthetic-browser", SourceMode.BROWSER)]
    browser = Mock()
    monkeypatch.setattr(tasks.execute_browser, "apply_async", browser)
    tasks.enqueue_run(SimpleNamespace(id="stable", generation=2, source_id="local_dynamic_lab"))
    browser.assert_called_once_with(args=["stable"], task_id="stable:2")


async def test_task_instantiates_fetcher_according_to_source_mode(env, monkeypatch):
    pipeline, _ = env.pipeline([])
    run = await pipeline.prepare("local_dynamic_lab", "http://dynamic-lab:8080/", "slot")
    fake = ScriptedFetcher([HttpFetchResult(200, b'{"records":[{"id":"observed"}]}')])
    factory = Mock(return_value=fake)
    monkeypatch.setattr(tasks, "PlaywrightFetcher", factory)
    @asynccontextmanager
    async def runtime():
        yield env.repo, env.store
    monkeypatch.setattr(tasks, "runtime", runtime)
    with pytest.raises(ValueError, match="wrong queue"):
        await tasks._execute(run.id, SourceMode.HTTP)
    result = await tasks._execute(run.id, SourceMode.BROWSER)
    assert result["run"]["status"] == "succeeded" and factory.call_count == 1


async def test_worker_lost_redelivery_before_lease_expiry_is_retried(env, monkeypatch):
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, CATALOG)])
    run = await pipeline.prepare("fund_catalog", "catalog", "worker-lost")
    _task_runtime(env, monkeypatch, fetcher)
    now = env.now[0]
    owned, claimed = await env.repo.acquire_run(run.id, "lost-worker", now, 120)
    assert claimed and owned.status == RunStatus.RUNNING

    with pytest.raises(tasks.LeaseBusy) as busy:
        await tasks._execute(run.id, SourceMode.HTTP)
    assert busy.value.countdown == 121
    publish = Mock()
    monkeypatch.setattr(tasks.execute_http, "apply_async", publish)
    headers = {tasks.INFRASTRUCTURE_RETRY_HEADER: 2}
    with pytest.raises(Retry) as scheduled:
        await asyncio.to_thread(_deliver, tasks.execute_http, run.id, retries=7, headers=headers)
    assert scheduled.value.when == 121 and isinstance(scheduled.value.exc, tasks.LeaseBusy)
    assert scheduled.value.sig.options["headers"] == headers
    publish.assert_called_once()
    assert not fetcher.calls
    env.now[0] += timedelta(seconds=121)
    recovered = await asyncio.to_thread(_deliver, tasks.execute_http, run.id, retries=8, headers=headers)
    duplicate = await asyncio.to_thread(_deliver, tasks.execute_http, run.id)
    assert recovered["run"]["status"] == duplicate["run"]["status"] == "succeeded"
    assert len(fetcher.calls) == 1 and await env.count(models.ArtifactObservation) == 1


@pytest.mark.parametrize("task", [tasks.execute_http, tasks.execute_browser])
@pytest.mark.parametrize("failure", [
    OperationalError("SELECT run", {}, ConnectionError("database unavailable")),
    ConnectionRefusedError("asyncpg connect refused before SQLAlchemy wrapping"),
    TimeoutError("asyncpg connect timed out before SQLAlchemy wrapping"),
    RedisConnectionError("quota unavailable"),
    RedisTimeoutError("quota timed out"),
    BrokerOperationalError("broker unavailable"),
])
def test_infrastructure_delayed_retries_are_bounded_and_keep_headers(monkeypatch, task, failure):
    monkeypatch.setattr(tasks, "_execute", AsyncMock(side_effect=failure))
    publish = Mock()
    monkeypatch.setattr(task, "apply_async", publish)
    headers = {"trace": "retained"}
    for index, countdown in enumerate([5, 10, 20, 40, 60]):
        with pytest.raises(Retry) as scheduled:
            _deliver(task, "unavailable", retries=index + 12, headers=headers)
        assert scheduled.value.when == countdown and scheduled.value.exc is failure
        headers = scheduled.value.sig.options["headers"]
        assert headers == {"trace": "retained", tasks.INFRASTRUCTURE_RETRY_HEADER: index + 1}
    with pytest.raises(type(failure)) as exhausted:
        _deliver(task, "unavailable", retries=17, headers=headers)
    assert exhausted.value is failure and publish.call_count == tasks.INFRASTRUCTURE_MAX_RETRIES


@pytest.mark.parametrize("failure", [
    ValueError("unregistered parser"), ProgrammingError("SELECT missing", {}, ValueError("missing table")),
    AuthenticationError("bad Redis credentials"), ResponseError("unknown Lua command"),
    CrawlError(ErrorCategory.PARSE, "bad payload"),
])
def test_deterministic_task_failures_do_not_retry(monkeypatch, failure):
    monkeypatch.setattr(tasks, "_execute", AsyncMock(side_effect=failure))
    retry = Mock()
    monkeypatch.setattr(tasks.execute_http, "retry", retry)
    with pytest.raises(type(failure)):
        _deliver(tasks.execute_http, "poison")
    retry.assert_not_called()


def test_operational_schema_error_does_not_retry(monkeypatch):
    import sqlite3
    with sqlite3.connect(":memory:") as connection:
        try:
            connection.execute("SELECT * FROM missing_table")
        except sqlite3.OperationalError as original:
            failure = OperationalError("SELECT * FROM missing_table", {}, original)
    monkeypatch.setattr(tasks, "_execute", AsyncMock(side_effect=failure))
    retry = Mock()
    monkeypatch.setattr(tasks.execute_http, "retry", retry)
    with pytest.raises(OperationalError):
        _deliver(tasks.execute_http, "missing-schema")
    retry.assert_not_called()


@pytest.mark.parametrize("state,retryable", [
    ("08006", True), ("40001", True), ("40P01", True), ("57P03", True),
    ("42P01", False), ("42703", False), ("28P01", False), ("23505", False),
])
def test_database_sqlstate_distinguishes_outages_from_schema_and_credentials(monkeypatch, state, retryable):
    original = RuntimeError("structured database error")
    original.sqlstate = state
    failure = OperationalError("SELECT run", {}, original)
    monkeypatch.setattr(tasks, "_execute", AsyncMock(side_effect=failure))
    publish = Mock()
    monkeypatch.setattr(tasks.execute_http, "apply_async", publish)
    with pytest.raises(Retry if retryable else OperationalError):
        _deliver(tasks.execute_http, "sqlstate")
    assert publish.call_count == int(retryable)


@pytest.mark.parametrize("failure_point", ["get_run", "save_observation"])
async def test_database_outage_retries_and_recovers_same_run(env, monkeypatch, failure_point):
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, CATALOG), HttpFetchResult(200, CATALOG)])
    run = await pipeline.prepare("fund_catalog", "catalog", "db-outage")
    _task_runtime(env, monkeypatch, fetcher)
    original = getattr(env.repo, failure_point)
    failure = OperationalError("database operation", {}, ConnectionError("database unavailable"))
    monkeypatch.setattr(env.repo, failure_point, AsyncMock(side_effect=failure))
    publish = Mock()
    monkeypatch.setattr(tasks.execute_http, "apply_async", publish)
    with pytest.raises(Retry) as scheduled:
        await asyncio.to_thread(_deliver, tasks.execute_http, run.id)
    assert scheduled.value.when == 5 and scheduled.value.exc is failure
    assert await env.count(models.RepairIncident) == 0
    assert await env.count(models.ArtifactObservation) == 0
    monkeypatch.setattr(env.repo, failure_point, original)
    persisted = await env.repo.get_run(run.id)
    assert persisted.status == (RunStatus.QUEUED if failure_point == "get_run" else RunStatus.RUNNING)
    env.now[0] += timedelta(seconds=121)
    result = await asyncio.to_thread(_deliver, tasks.execute_http, run.id,
                                   retries=1, headers=scheduled.value.sig.options["headers"])
    duplicate = await asyncio.to_thread(_deliver, tasks.execute_http, run.id)
    assert result["run"]["status"] == duplicate["run"]["status"] == "succeeded"
    assert await env.count(models.ArtifactObservation) == 1
    assert len(fetcher.calls) == (1 if failure_point == "get_run" else 2)


async def test_pre_dbapi_parse_lookup_outage_retries_without_false_storage_incident(env, monkeypatch):
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, CATALOG)])
    run = await pipeline.prepare("fund_catalog", "catalog", "pre-dbapi-parse")
    _task_runtime(env, monkeypatch, fetcher)
    original = env.repo.get_report
    failure = ConnectionRefusedError("asyncpg connect refused before SQLAlchemy wrapping")
    monkeypatch.setattr(env.repo, "get_report", AsyncMock(side_effect=failure))
    monkeypatch.setattr(tasks.execute_http, "apply_async", Mock())
    with pytest.raises(Retry) as scheduled:
        await asyncio.to_thread(_deliver, tasks.execute_http, run.id)
    assert scheduled.value.when == 5 and scheduled.value.exc is failure
    assert await env.count(models.RepairIncident) == 0
    assert await env.count(models.ArtifactObservation) == 1
    monkeypatch.setattr(env.repo, "get_report", original)
    env.now[0] += timedelta(seconds=121)
    result = await asyncio.to_thread(_deliver, tasks.execute_http, run.id,
                                     retries=1, headers=scheduled.value.sig.options["headers"])
    assert result["run"]["status"] == "succeeded"
    assert len(fetcher.calls) == 1 and await env.count(models.ArtifactObservation) == 1


async def test_redis_outage_retries_before_fetch_and_recovers(env, monkeypatch):
    from redis.asyncio import Redis
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, CATALOG)])
    run = await pipeline.prepare("fund_catalog", "catalog", "redis-outage")
    _task_runtime(env, monkeypatch, fetcher)
    monkeypatch.setattr(tasks.settings, "crawler_eager", False)
    redis = SimpleNamespace(eval=AsyncMock(side_effect=RedisConnectionError("quota unavailable")),
                            aclose=AsyncMock())
    monkeypatch.setattr(Redis, "from_url", Mock(return_value=redis))
    monkeypatch.setattr(tasks.execute_http, "apply_async", Mock())
    with pytest.raises(Retry) as scheduled:
        await asyncio.to_thread(_deliver, tasks.execute_http, run.id)
    assert isinstance(scheduled.value.exc, RedisConnectionError) and scheduled.value.when == 5
    persisted = await env.repo.get_run(run.id)
    assert persisted.status == RunStatus.RUNNING and persisted.attempts == 0 and not fetcher.calls
    assert await env.count(models.RepairIncident) == 0
    redis.eval.side_effect, redis.eval.return_value = None, [1, 0]
    env.now[0] += timedelta(seconds=121)
    result = await asyncio.to_thread(_deliver, tasks.execute_http, run.id,
                                   retries=1, headers=scheduled.value.sig.options["headers"])
    assert result["run"]["status"] == "succeeded" and len(fetcher.calls) == 1
    assert redis.aclose.await_count == 2


async def test_redis_limiter_shared_domain_concurrent_client_contract():
    class AtomicFakeRedis:
        def __init__(self):
            self.lock, self.calls, self.used = asyncio.Lock(), [], False
        async def eval(self, script, keys, key, rate, capacity, ttl):
            async with self.lock:
                self.calls.append((script, keys, key, rate, capacity, ttl))
                if not self.used:
                    self.used = True
                    return [1, 0]
                return [0, 500]
    redis, sleeps = AtomicFakeRedis(), []
    async def sleep(seconds):
        sleeps.append(seconds)
        redis.used = False  # Simulated server time advanced to the refill instant.
        await asyncio.sleep(0)
    one = RedisTokenBucket(redis, "fund.eastmoney.com", 2, sleep=sleep)
    two = RedisTokenBucket(redis, "fund.eastmoney.com", 2, sleep=sleep)
    await asyncio.gather(one.acquire(), two.acquire())
    assert sleeps == [0.5]
    assert len(redis.calls) == 3 and {call[2] for call in redis.calls} == {"crawler:domain-bucket:v1:fund.eastmoney.com"}
    assert all(call[0] == REDIS_BUCKET_SCRIPT and call[1] == 1 for call in redis.calls)
    assert "redis.call('TIME')" in REDIS_BUCKET_SCRIPT and "redis.call('HSET'" in REDIS_BUCKET_SCRIPT
    with pytest.raises(ValueError):
        RedisTokenBucket(redis, "https://user:secret@fund.eastmoney.com/path?token=x", 2)


async def test_distributed_limiter_failure_stops_before_fetch(env):
    backend = SimpleNamespace(eval=AsyncMock(side_effect=ConnectionError("redis://secret@private")))
    limiter = RedisTokenBucket(backend, "fund.eastmoney.com", 0.5)
    pipeline, fetcher = env.pipeline([])
    pipeline._limiter_factory = lambda _: limiter
    result = await pipeline.run("fund_catalog", "catalog", "quota-unavailable")
    assert result.run.status == RunStatus.BLOCKED and result.run.error_category == ErrorCategory.RATE_LIMIT
    assert result.run.attempts == 0 and not fetcher.calls and "secret" not in result.run.error_message


async def test_production_task_injects_redis_limiter(env, monkeypatch):
    from redis.asyncio import Redis
    pipeline, _ = env.pipeline([])
    run = await pipeline.prepare("fund_catalog", "catalog", "production-injection")
    redis = SimpleNamespace(eval=AsyncMock(return_value=[1, 0]), aclose=AsyncMock())
    factory = Mock(return_value=redis)
    monkeypatch.setattr(Redis, "from_url", factory)
    monkeypatch.setattr(tasks.settings, "crawler_eager", False)
    monkeypatch.setattr(tasks, "HttpFetcher", lambda: ScriptedFetcher([HttpFetchResult(200, CATALOG)]))
    @asynccontextmanager
    async def runtime():
        yield env.repo, env.store
    monkeypatch.setattr(tasks, "runtime", runtime)
    result = await tasks._execute(run.id, SourceMode.HTTP)
    assert result["run"]["status"] == "succeeded"
    redis.eval.assert_awaited_once()
    assert redis.eval.await_args.args[2] == "crawler:domain-bucket:v1:fund.eastmoney.com"
    redis.aclose.assert_awaited_once()


@pytest.mark.parametrize("target", ["http://dynamic-lab/", "http://dynamic-lab:8081/", "https://dynamic-lab:8080/", "http://postgres:5432/", "http://redis:6379/", "http://169.254.169.254/"])
def test_local_container_allowlist_does_not_expand_to_private_network(target):
    with pytest.raises(ValueError):
        canonicalize_target(get_source("local_dynamic_lab"), target)


def test_dynamic_lab_source_mode_and_parser_match_fixture():
    source = get_source("local_dynamic_lab")
    assert source.mode == SourceMode.BROWSER
    assert canonicalize_target(source, "http://dynamic-lab:8080/") == "http://dynamic-lab:8080/"
    body = b'<article data-test="quote-card" id="quote-card-v2"><p data-field="price">123.45</p></article><article data-test="lazy-record">A</article><article data-test="lazy-record">B</article><template data-crawler-frame="captured"><article data-test="iframe-record"><span data-field="value">42</span></article></template>'
    rows = LocalDynamicAdapter().parse(body)
    assert len(rows) == 4 and rows[0]["selector_id"] == "quote-card-v2" and rows[-1]["value"] == 42


async def test_browser_rejects_public_sources_before_launch():
    with pytest.raises(CrawlError) as error:
        await PlaywrightFetcher().fetch(get_source("fund_nav"), "https://fund.eastmoney.com/x")
    assert error.value.blocked and error.value.category == ErrorCategory.POLICY


async def test_browser_route_blocks_external_redirect_and_download_without_navigation():
    # Drive the actual interception policy with fake browser primitives and an
    # offline MockTransport, without asserting this is Chromium execution.
    class Route:
        def __init__(self):
            self.request = SimpleNamespace(url="http://dynamic-lab:8080/", method="GET")
            self.abort = AsyncMock()
            self.fulfill = AsyncMock()
    class Context:
        async def route(self, pattern, callback):
            self.callback = callback
        async def route_web_socket(self, pattern, callback):
            pass
        async def new_page(self):
            context = self
            class Page:
                def set_default_timeout(self, timeout):
                    pass
                def on(self, event, handler):
                    pass
                async def goto(self, target, **kwargs):
                    context.request = Route()
                    await context.callback(context.request)
                    return SimpleNamespace(status=200)
            return Page()
    for response in (httpx.Response(302, headers={"location": "http://169.254.169.254/"}),
                     httpx.Response(200, headers={"content-disposition": "attachment; filename=x"}, content=b"x")):
        context = Context()
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
            with pytest.raises(CrawlError) as error:
                await PlaywrightFetcher()._render(context, get_source("local_dynamic_lab"), "http://dynamic-lab:8080/", client)
        assert error.value.blocked
        context.request.abort.assert_awaited_once()
        context.request.fulfill.assert_not_awaited()


async def test_api_jobs_replay_requeue_and_safe_errors(env, monkeypatch):
    pipeline, _ = env.pipeline([HttpFetchResult(403, CATALOG), HttpFetchResult(200, CATALOG)])
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.get_pipeline] = lambda: pipeline
    queued = Mock()
    monkeypatch.setattr(api, "enqueue_run", queued)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        body = {"source_id": "fund_catalog", "target": "catalog", "schedule_slot": "slot"}
        first = await client.post("/api/crawler/jobs", json=body)
        duplicate = await client.post("/api/crawler/jobs", json=body)
        assert first.status_code == duplicate.status_code == 202
        run_id = first.json()["run_id"]
        assert duplicate.json()["run_id"] == run_id
        assert queued.call_count == 1
        blocked = await pipeline.execute(run_id)
        response = await client.post(f"/api/crawler/runs/{run_id}/replay", json={"observation_id": blocked.observation.id})
        assert response.status_code == 409 and response.json()["detail"]["category"] == "auth"
        assert (await client.post(f"/api/crawler/runs/{run_id}/requeue")).status_code == 202
        completed = await pipeline.execute(run_id)
        replay = await client.post(f"/api/crawler/runs/{run_id}/replay", json={"observation_id": completed.observation.id})
        assert replay.status_code == 200 and replay.json()["records"][0]["payload"]["code"] == "000001"
        assert (await client.get("/api/crawler/sources")).status_code == 200
        assert (await client.get(f"/api/crawler/runs/{run_id}")).json()["status"] == "succeeded"
        assert (await client.get("/api/crawler/incidents")).json()
        assert (await client.post(f"/api/crawler/runs/{run_id}/requeue")).status_code == 409
        assert (await client.post("/api/crawler/runs/not-this-run/replay", json={"observation_id": completed.observation.id})).status_code == 404
        invalid = await client.post("/api/crawler/jobs", json={**body, "target": "https://user:private@evil.test/x"})
        assert invalid.status_code == 403 and "private" not in invalid.text


async def test_repeat_post_recovers_publish_failure_and_lost_delivery_idempotently(env, monkeypatch):
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, CATALOG)])
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.get_pipeline] = lambda: pipeline
    publish = Mock(side_effect=[BrokerOperationalError("offline"), None, None])
    monkeypatch.setattr(api, "enqueue_run", publish)
    body = {"source_id": "fund_catalog", "target": "catalog", "schedule_slot": "lost-publish"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post("/api/crawler/jobs", json=body)).status_code == 503
        response = await client.post("/api/crawler/jobs", json=body)
        assert response.status_code == 202
        run_id = response.json()["run_id"]
        assert (await client.post("/api/crawler/jobs", json=body)).json()["run_id"] == run_id
        assert publish.call_count == 2
        env.now[0] += timedelta(seconds=61)
        recovered = await client.post("/api/crawler/jobs", json=body)
        assert recovered.status_code == 202 and recovered.json()["run_id"] == run_id
        assert publish.call_count == 3 and await env.count(models.CrawlRun) == 1
        first, duplicate = await pipeline.execute(run_id), await pipeline.execute(run_id)
        assert first.run.status == duplicate.run.status == RunStatus.SUCCEEDED
        assert len(fetcher.calls) == 1 and await env.count(models.ArtifactObservation) == 1
        await client.post("/api/crawler/jobs", json=body)
        assert publish.call_count == 3


@pytest.mark.parametrize("legacy_null_lease", [False, True])
async def test_dispatch_takeover_fences_stale_producer(env, legacy_null_lease):
    pipeline, _ = env.pipeline([])
    run = await pipeline.prepare("fund_catalog", "catalog", "dispatch-fence")
    old = await env.repo.claim_dispatch(run.id, env.now[0])
    assert old
    await env.repo.finish_dispatch(run.id, old, True)
    if legacy_null_lease:
        async with env.sessions() as session, session.begin():
            row = await session.get(models.CrawlRun, run.id)
            row.lease_expires_at = None
    else:
        assert await env.repo.claim_dispatch(run.id, env.now[0]) is None
        env.now[0] += timedelta(seconds=61)
    claims = await asyncio.gather(env.repo.claim_dispatch(run.id, env.now[0]),
                                  env.repo.claim_dispatch(run.id, env.now[0]))
    winners = [token for token in claims if token is not None]
    assert len(winners) == 1
    await env.repo.finish_dispatch(run.id, old, False)
    assert (await env.repo.get_run(run.id)).owner == winners[0]


async def test_repeat_post_recovers_expired_worker_and_keeps_committed_evidence(env, monkeypatch):
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, CATALOG)])
    run = await pipeline.prepare("fund_catalog", "catalog", "expired-worker")
    save = env.repo.save_observation

    async def crash_after_commit(*args, **kwargs):
        await save(*args, **kwargs)
        raise asyncio.CancelledError("worker stopped after durable commit")

    monkeypatch.setattr(env.repo, "save_observation", crash_after_commit)
    with pytest.raises(asyncio.CancelledError):
        await pipeline.execute(run.id, owner="expired", lease_seconds=10)
    monkeypatch.setattr(env.repo, "save_observation", save)
    owned = await env.repo.get_run(run.id)
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.get_pipeline] = lambda: pipeline
    publish = Mock()
    monkeypatch.setattr(api, "enqueue_run", publish)
    body = {"source_id": "fund_catalog", "target": "catalog", "schedule_slot": "expired-worker"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        active = await client.post("/api/crawler/jobs", json=body)
        assert active.json()["status"] == "running" and publish.call_count == 0
        env.now[0] += timedelta(seconds=11)
        responses = await asyncio.gather(client.post("/api/crawler/jobs", json=body),
                                          client.post("/api/crawler/jobs", json=body))
        assert all(response.status_code == 202 for response in responses)
        assert publish.call_count == 1
        queued = await env.repo.get_run(run.id)
        assert queued.status == RunStatus.QUEUED
        assert queued.attempts == owned.attempts == 1 and queued.observation_id == owned.observation_id
        assert queued.generation == owned.generation == 0
        with pytest.raises(LeaseLost):
            await env.repo.save_run(owned, env.now[0])
        first, duplicate = await pipeline.execute(run.id), await pipeline.execute(run.id)
        assert first.run.status == duplicate.run.status == RunStatus.SUCCEEDED
        assert first.observation.id == owned.observation_id
        assert len(fetcher.calls) == 1 and await env.count(models.ArtifactObservation) == 1


async def test_exhausted_infrastructure_budget_can_recover_via_expired_run_post(env, monkeypatch):
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, CATALOG)])
    run = await pipeline.prepare("fund_catalog", "catalog", "exhausted")
    _task_runtime(env, monkeypatch, fetcher)
    original = env.repo.heartbeat
    failure = OperationalError("heartbeat", {}, ConnectionError("database unavailable"))
    monkeypatch.setattr(env.repo, "heartbeat", AsyncMock(side_effect=failure))
    retry = Mock()
    monkeypatch.setattr(tasks.execute_http, "retry", retry)
    with pytest.raises(OperationalError):
        await asyncio.to_thread(_deliver, tasks.execute_http, run.id,
                                headers={tasks.INFRASTRUCTURE_RETRY_HEADER: tasks.INFRASTRUCTURE_MAX_RETRIES})
    retry.assert_not_called()
    persisted = await env.repo.get_run(run.id)
    assert persisted.status == RunStatus.RUNNING and persisted.attempts == 0
    monkeypatch.setattr(env.repo, "heartbeat", original)
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.get_pipeline] = lambda: pipeline
    publish = Mock()
    monkeypatch.setattr(api, "enqueue_run", publish)
    env.now[0] += timedelta(seconds=121)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/crawler/jobs", json={
            "source_id": "fund_catalog", "target": "catalog", "schedule_slot": "exhausted"})
    assert response.status_code == 202 and response.json() == {"run_id": run.id, "status": "queued"}
    publish.assert_called_once()
    completed = await pipeline.execute(run.id)
    assert completed.run.status == RunStatus.SUCCEEDED and len(fetcher.calls) == 1


@pytest.mark.parametrize("response", [HttpFetchResult(403, CATALOG), HttpFetchResult(200, b"bad parser data")])
async def test_repeated_post_does_not_redispatch_terminal_policy_or_parser_failure(env, monkeypatch, response):
    pipeline, _ = env.pipeline([response])
    finished = await pipeline.run("fund_catalog", "catalog", "terminal")
    assert finished.run.status in {RunStatus.BLOCKED, RunStatus.FAILED}
    env.now[0] += timedelta(days=1)
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.get_pipeline] = lambda: pipeline
    publish = Mock()
    monkeypatch.setattr(api, "enqueue_run", publish)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        repeated = await client.post("/api/crawler/jobs", json={
            "source_id": "fund_catalog", "target": "catalog", "schedule_slot": "terminal"})
    assert repeated.json()["status"] == finished.run.status.value
    assert await env.repo.claim_dispatch(finished.run.id, env.now[0]) is None
    publish.assert_not_called()


async def test_cached_parse_response_read_failure_is_storage_not_target_binding(env, monkeypatch):
    pipeline, _ = env.pipeline([HttpFetchResult(200, CATALOG), HttpFetchResult(200, CATALOG)])
    accepted = await pipeline.run("fund_catalog", "catalog", "seed-cache")
    assert accepted.run.status == RunStatus.SUCCEEDED
    save = env.repo.save_observation

    async def storage_unavailable_after_capture(*args, **kwargs):
        await save(*args, **kwargs)
        monkeypatch.setattr(env.store, "read", Mock(side_effect=PermissionError("evidence unavailable")))

    monkeypatch.setattr(env.repo, "save_observation", storage_unavailable_after_capture)
    unavailable = await pipeline.run("fund_catalog", "catalog", "cached-storage-failure")
    assert unavailable.run.status == RunStatus.FAILED
    assert unavailable.run.error_category == ErrorCategory.STORAGE
    assert unavailable.quality_report is None
    assert await env.count(models.QualityReport) == await env.count(models.ParseBatch) == 1
