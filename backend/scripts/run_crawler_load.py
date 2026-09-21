"""Local synthetic crawler load baseline.

This is deliberately a small, repeatable fixture benchmark.  It uses a temporary
SQLite database, a temporary content-addressed artifact store, and a localhost
fixture server.  It is *not* evidence about internet scale, Celery, Redis, or
multi-process throughput.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import threading
import time
from typing import Any

from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.crawler.adapters import Fetcher, HttpFetchResult, HttpFetcher
from app.crawler.artifacts import LocalArtifactStore
from app.crawler.contracts import RunStatus
from app.crawler.pipeline import CrawlerPipeline
from app.crawler.repository import SqlAlchemyCrawlerRepository
from app.database import Base
from app.models import crawler as crawler_models


DEFAULT_FIXTURE = b'{"records":[{"id":"fixture","value":1}]}'


class NoOpLimiter:
    """Explicitly bypasses production quota waits for this local baseline."""

    async def acquire(self) -> None:
        return None


class _FixtureHandler(BaseHTTPRequestHandler):
    fixture_body = DEFAULT_FIXTURE
    fixture_status = 200

    def do_GET(self):  # noqa: N802 - stdlib handler API
        if self.path != "/fixture":
            self.send_error(404)
            return
        self.send_response(self.fixture_status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.fixture_body)))
        self.end_headers()
        self.wfile.write(self.fixture_body)

    def log_message(self, *_args):
        return


@contextmanager
def fixture_server(body: bytes = DEFAULT_FIXTURE):
    handler = type("FixtureHandler", (_FixtureHandler,), {"fixture_body": body})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, name="crawler-fixture", daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/fixture"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _rss_bytes() -> int | None:
    """Best-effort current process RSS; missing optional support is reported."""
    try:
        import psutil

        return int(psutil.Process(os.getpid()).memory_info().rss)
    except Exception:
        try:
            import resource

            value = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
            # Linux reports KiB, macOS reports bytes. Windows normally has no
            # resource module, so this branch remains explicitly unavailable.
            return value * 1024 if value < 10_000_000 else value
        except Exception:
            return None


@dataclass(frozen=True)
class LoadEnvironment:
    engine: Any
    sessions: async_sessionmaker
    repository: SqlAlchemyCrawlerRepository
    store: LocalArtifactStore
    pipeline: CrawlerPipeline
    target: str


async def _make_environment(root: Path, target: str, fetcher: Fetcher) -> LoadEnvironment:
    db_path = root / "crawler.sqlite3"
    # A single SQLite writer connection keeps this local baseline deterministic
    # under concurrent coroutine scheduling (the network/parse work is still
    # bounded by ``concurrency``).  It also avoids Windows retaining a WAL
    # handle during temp-tree cleanup.
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}", pool_size=1, max_overflow=0)

    @event.listens_for(engine.sync_engine, "connect")
    def sqlite_pragmas(connection, _record):
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=10000")
        connection.execute("PRAGMA foreign_keys=ON")

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    repository = SqlAlchemyCrawlerRepository(sessions)
    store = LocalArtifactStore(root / "artifacts")
    pipeline = CrawlerPipeline(
        fetcher,
        repository,
        store,
        limiter_factory=lambda _source: NoOpLimiter(),
    )
    return LoadEnvironment(engine, sessions, repository, store, pipeline, target)


async def _counts(sessions: async_sessionmaker) -> dict[str, int]:
    async with sessions() as session:
        result: dict[str, int] = {}
        for name, model in (
            ("runs", crawler_models.CrawlRun),
            ("observations", crawler_models.ArtifactObservation),
            ("reports", crawler_models.QualityReport),
            ("records", crawler_models.NormalizedRecord),
        ):
            result[name] = int(await session.scalar(select(func.count()).select_from(model)))
        for name, model, column in (
            ("run_ids", crawler_models.CrawlRun, crawler_models.CrawlRun.id),
            ("observation_ids", crawler_models.ArtifactObservation, crawler_models.ArtifactObservation.id),
            ("report_ids", crawler_models.QualityReport, crawler_models.QualityReport.id),
            ("record_ids", crawler_models.NormalizedRecord, crawler_models.NormalizedRecord.id),
        ):
            result[name] = int(await session.scalar(select(func.count(func.distinct(column))).select_from(model)))
        statuses = await session.execute(
            select(crawler_models.CrawlRun.status, func.count()).group_by(crawler_models.CrawlRun.status)
        )
        result["queued"] = 0
        result["succeeded"] = 0
        result["failed"] = 0
        for status, count in statuses:
            if status == RunStatus.QUEUED.value:
                result["queued"] = int(count)
            elif status == RunStatus.SUCCEEDED.value:
                result["succeeded"] = int(count)
            elif status in {RunStatus.FAILED.value, RunStatus.BLOCKED.value, RunStatus.REJECTED.value}:
                result["failed"] += int(count)
        return result


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = (len(ordered) - 1) * percentile / 100
    lower, upper = int(index), min(int(index) + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (index - lower)


async def _execute_load(environment: LoadEnvironment, count: int, concurrency: int) -> dict[str, Any]:
    semaphore = asyncio.Semaphore(concurrency)
    latencies: list[float] = []
    duplicate_prepare = 0
    duplicate_execute = 0
    duplicate_lock = asyncio.Lock()

    async def one(index: int):
        nonlocal duplicate_prepare, duplicate_execute
        slot = f"synthetic-{index:06d}"
        async with semaphore:
            started = time.perf_counter()
            run = await environment.pipeline.prepare("local_dynamic_lab", environment.target, slot)
            duplicate = await environment.pipeline.prepare("local_dynamic_lab", environment.target, slot)
            async with duplicate_lock:
                if duplicate.id == run.id:
                    duplicate_prepare += 1
            result, duplicate_result = await asyncio.gather(
                environment.pipeline.execute(run.id, owner=f"load-{index}"),
                environment.pipeline.execute(run.id, owner=f"duplicate-{index}"),
            )
            async with duplicate_lock:
                if duplicate_result.run is not None and duplicate_result.run.id == run.id:
                    duplicate_execute += 1
            latencies.append(time.perf_counter() - started)
            return result

    results = await asyncio.gather(*(one(index) for index in range(count)))
    counts = await _counts(environment.sessions)
    duplicate_count = duplicate_prepare
    counts.update({
        "duplicate_count": duplicate_count,
        "duplicate_prepare_count": duplicate_prepare,
        "duplicate_execute_count": duplicate_execute,
        "submitted": count,
        "execution_calls": count * 2,
        "expected_unique": count,
        "unique_run_ids": len({result.run.id for result in results if result.run is not None}),
        "unique_schedule_slots": count,
    })
    counts["invariants_pass"] = int(
        counts["runs"] == count
        and counts["observations"] == count
        and counts["reports"] == count
        and counts["records"] == count
        and counts["run_ids"] == counts["runs"]
        and counts["observation_ids"] == counts["observations"]
        and counts["report_ids"] == counts["reports"]
        and counts["record_ids"] == counts["records"]
        and counts["queued"] == 0
        and counts["succeeded"] == count
        and counts["failed"] == 0
        and counts["unique_run_ids"] == count
        and duplicate_prepare == count
        and duplicate_execute == count
    )
    counts["latency_seconds"] = {
        "p50": _percentile(latencies, 50),
        "p95": _percentile(latencies, 95),
        "samples": len(latencies),
    }
    return counts


async def run_load(
    count: int = 500,
    concurrency: int = 8,
    *,
    fixture_body: bytes = DEFAULT_FIXTURE,
    fetcher: Fetcher | None = None,
) -> dict[str, Any]:
    """Run the local synthetic baseline and return a JSON-serializable report.

    ``fetcher`` is an intentional test seam.  Production/CLI runs leave it unset
    and therefore use the real localhost ``HttpFetcher``.  Tests may inject an
    in-memory fetcher because the repository's test policy denies all sockets.
    """
    if not isinstance(count, int) or count < 1:
        raise ValueError("count must be a positive integer")
    if not isinstance(concurrency, int) or concurrency < 1:
        raise ValueError("concurrency must be a positive integer")
    rss_before = _rss_bytes()
    started = time.perf_counter()
    # aiosqlite closes its worker-thread handle asynchronously on Windows;
    # ignore_cleanup_errors keeps that implementation detail from turning a
    # completed benchmark into a false failure while the OS releases the file.
    with tempfile.TemporaryDirectory(prefix="crawler-load-", ignore_cleanup_errors=True) as temporary:
        root = Path(temporary)
        if fetcher is None:
            with fixture_server(fixture_body) as target:
                async with HttpFetcherContext() as http_fetcher:
                    environment = await _make_environment(root, target, http_fetcher)
                    report = await _execute_load(environment, count, concurrency)
                    await environment.engine.dispose()
                    await asyncio.sleep(0.1)
        else:
            target = "http://127.0.0.1:1/fixture"
            environment = await _make_environment(root, target, fetcher)
            report = await _execute_load(environment, count, concurrency)
            await environment.engine.dispose()
            await asyncio.sleep(0.1)
    elapsed = time.perf_counter() - started
    rss_after = _rss_bytes()
    report.update({
        "synthetic_fixture": True,
        "scope_note": "本地合成 fixture，不代表互联网规模；不包含 Celery、Redis 或多进程证据。",
        "transport": "localhost stdlib ThreadingHTTPServer + HttpFetcher" if fetcher is None else "in_memory_test_seam",
        "transport_boundary": None if fetcher is None else "仅测试注入；仓库测试策略禁止 socket，不代表真实 HTTP 传输。",
        "elapsed_seconds": elapsed,
        "throughput_tasks_per_second": count / elapsed if elapsed else None,
        "resource_baseline": {
            "rss_before_bytes": rss_before,
            "rss_after_bytes": rss_after,
            "rss_delta_bytes": rss_after - rss_before if rss_before is not None and rss_after is not None else None,
            "available": rss_before is not None and rss_after is not None,
        },
    })
    return report


class HttpFetcherContext:
    """Own an httpx AsyncClient without making the script depend on global state."""

    async def __aenter__(self):
        import httpx

        self.client = httpx.AsyncClient(trust_env=False, follow_redirects=False)
        return HttpFetcher(self.client)

    async def __aexit__(self, _type, _value, _traceback):
        await self.client.aclose()


def _main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Run the local synthetic crawler load baseline")
    parser.add_argument("--count", type=int, default=500, help="number of unique schedule slots (default: 500)")
    parser.add_argument("--concurrency", type=int, default=8, help="maximum in-process concurrency")
    args = parser.parse_args()
    try:
        report = asyncio.run(run_load(args.count, args.concurrency))
    except Exception as exc:
        print(json.dumps({"status": "error", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1
    report["status"] = "pass" if report["invariants_pass"] else "fail"
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0 if report["invariants_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(_main())
