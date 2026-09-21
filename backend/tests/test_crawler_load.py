"""Fast offline acceptance checks for the local synthetic crawler baseline."""

from __future__ import annotations

from collections import defaultdict

import pytest

from app.crawler.adapters import HttpFetchResult
from scripts.run_crawler_load import DEFAULT_FIXTURE, run_load


class MemoryFetcher:
    def __init__(self, body: bytes = DEFAULT_FIXTURE):
        self.body = body
        self.calls: list[str] = []

    async def fetch(self, _source, target):
        self.calls.append(target)
        return HttpFetchResult(200, self.body)


class RecoveringFetcher(MemoryFetcher):
    """A deterministic transport outage on the first process attempt."""

    def __init__(self):
        super().__init__()
        self.attempts = defaultdict(int)

    async def fetch(self, _source, target):
        self.attempts[target] += 1
        self.calls.append(target)
        if self.attempts[target] == 1:
            return HttpFetchResult(503, b"fixture outage")
        return HttpFetchResult(200, self.body)


@pytest.mark.asyncio
async def test_twenty_tasks_have_duplicate_identity_and_no_evidence_loss():
    fetcher = MemoryFetcher()
    report = await run_load(20, concurrency=4, fetcher=fetcher)

    assert report["invariants_pass"] == 1
    assert report["runs"] == report["observations"] == report["reports"] == report["records"] == 20
    assert report["duplicate_count"] == 20
    assert report["duplicate_execute_count"] == 20
    assert report["queued"] == report["failed"] == 0
    # One network fetch per unique identity; duplicate execute calls are fenced.
    assert len(fetcher.calls) == 20


@pytest.mark.asyncio
async def test_bad_fixture_is_recorded_as_failed_without_records():
    fetcher = MemoryFetcher(b'{"records":[{"value":1}]}')
    report = await run_load(3, concurrency=2, fetcher=fetcher)

    assert report["runs"] == report["observations"] == report["reports"] == 3
    assert report["failed"] == 3
    assert report["records"] == 0
    assert report["queued"] == 0
    assert report["invariants_pass"] == 0


@pytest.mark.asyncio
async def test_transient_fixture_outage_recovers_with_retry():
    fetcher = RecoveringFetcher()
    report = await run_load(2, concurrency=2, fetcher=fetcher)

    assert report["succeeded"] == 2 and report["failed"] == 0
    # The retry is intentionally retained as a second observation/evidence
    # attempt; the run/report/record identities remain one-per-schedule-slot.
    assert report["runs"] == report["reports"] == report["records"] == 2
    assert report["observations"] >= 3
    assert len(fetcher.calls) == 3
