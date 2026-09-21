"""Small JSON Celery messages; database identity and leases govern actual execution."""

import asyncio
from contextlib import asynccontextmanager
import math
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.crawler.adapters import HttpFetcher
from app.crawler.artifacts import LocalArtifactStore
from app.crawler.browser import PlaywrightFetcher
from app.crawler.celery_app import celery_app
from app.crawler.contracts import RunStatus, SourceMode, utc_now
from app.crawler.errors import is_task_infrastructure_error
from app.crawler.pipeline import CrawlerPipeline
from app.crawler.registry import SOURCE_REGISTRY, get_source
from app.crawler.rate_limit import RedisTokenBucket
from app.crawler.repository import SqlAlchemyCrawlerRepository


INFRASTRUCTURE_MAX_RETRIES = 5
INFRASTRUCTURE_RETRY_HEADER = "crawler_infrastructure_retries"


class LeaseBusy(RuntimeError):
    """A redelivery arrived while another worker still owns the durable run."""

    def __init__(self, countdown: int):
        super().__init__("Crawler run lease is still owned by another worker")
        self.countdown = countdown


@asynccontextmanager
async def runtime():
    # Per-task engines avoid sharing asyncpg connections across asyncio.run loops.
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        repository = SqlAlchemyCrawlerRepository(async_sessionmaker(engine, expire_on_commit=False))
        yield repository, LocalArtifactStore(settings.artifact_root)
    finally:
        await engine.dispose()


async def _execute(run_id: str, mode: SourceMode):
    async with runtime() as (repository, store):
        run = await repository.get_run(run_id)
        if run is None:
            raise ValueError("Crawler run does not exist")
        if get_source(run.source_id).mode != mode:
            raise ValueError("Crawler job was delivered to the wrong queue")
        redis = None
        try:
            limiter = None
            domain_limiter = None
            if not settings.crawler_eager:
                from redis.asyncio import Redis
                redis = Redis.from_url(settings.celery_broker_url, socket_connect_timeout=5, socket_timeout=5)
                domain = urlsplit(run.canonical_target).hostname
                buckets = {}
                def domain_limiter(host):
                    if host not in buckets:
                        policies = [source for source in SOURCE_REGISTRY.values() if host in source.allowed_domains]
                        buckets[host] = RedisTokenBucket(redis, host, min(source.requests_per_second for source in policies),
                                                        min(source.burst for source in policies))
                    return buckets[host]
                limiter = domain_limiter(domain)
            fetcher = PlaywrightFetcher(limiter_factory=domain_limiter) if mode == SourceMode.BROWSER else HttpFetcher()
            kwargs = {"limiter_factory": lambda _: limiter} if limiter is not None else {}
            result = await CrawlerPipeline(fetcher, repository, store, **kwargs).execute(run_id)
            if result.run and result.run.status == RunStatus.RUNNING:
                expires = result.run.lease_expires_at
                remaining = (expires - utc_now()).total_seconds() if expires else 0
                # ACKing a worker-lost redelivery here would strand the durable
                # run forever. Ask Celery to publish a delayed replacement just
                # beyond the current lease instead of spinning or reporting success.
                raise LeaseBusy(max(1, math.ceil(remaining) + 1))
            return result.model_dump(mode="json")
        finally:
            if redis is not None:
                await redis.aclose()


def _run_or_retry(task, run_id: str, mode: SourceMode):
    try:
        return asyncio.run(_execute(run_id, mode))
    except LeaseBusy as exc:
        raise task.retry(exc=exc, countdown=exc.countdown) from exc
    except Exception as exc:
        if not is_task_infrastructure_error(exc):
            raise
        # Lease contention can legitimately last across several deliveries and
        # must not consume the finite outage budget. Celery preserves custom
        # headers when a lease wait schedules another copy of this task.
        headers = dict(task.request.headers or {})
        retries = headers.get(INFRASTRUCTURE_RETRY_HEADER, 0)
        if not isinstance(retries, int) or retries < 0 or retries >= INFRASTRUCTURE_MAX_RETRIES:
            raise
        headers[INFRASTRUCTURE_RETRY_HEADER] = retries + 1
        raise task.retry(exc=exc, countdown=min(5 * 2 ** retries, 60), headers=headers,
                         max_retries=task.request.retries + 1) from exc


@celery_app.task(name="app.crawler.tasks.execute_http", bind=True, max_retries=None,
                 acks_late=True, reject_on_worker_lost=True)
def execute_http(self, run_id: str):
    return _run_or_retry(self, run_id, SourceMode.HTTP)


@celery_app.task(name="app.crawler.tasks.execute_browser", bind=True, max_retries=None,
                 acks_late=True, reject_on_worker_lost=True)
def execute_browser(self, run_id: str):
    return _run_or_retry(self, run_id, SourceMode.BROWSER)


@celery_app.task(name="app.crawler.tasks.cleanup_artifacts", acks_late=True, reject_on_worker_lost=True)
def cleanup_artifacts():
    async def cleanup():
        async with runtime() as (repository, store):
            return await repository.cleanup(utc_now(), store)
    return asyncio.run(cleanup())


def enqueue_run(run):
    task = execute_browser if get_source(run.source_id).mode == SourceMode.BROWSER else execute_http
    return task.apply_async(args=[run.id], task_id=f"{run.id}:{run.generation}")
