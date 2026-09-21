"""Offline crawler boundaries. These fixtures are synthetic, not upstream evidence."""

from datetime import datetime, timedelta, timezone
import hashlib
import json

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateTable

from app.crawler.adapters import EastmoneyAdapter, HttpFetcher, LocalDynamicAdapter
from app.crawler.artifacts import LocalArtifactStore
from app.crawler.contracts import ErrorCategory, QualityStatus, SourceDefinition, SourceMode
from app.crawler.errors import CrawlError, exception_error, response_error
from app.crawler.quality import evaluate_quality
from app.crawler.rate_limit import TokenBucket
from app.crawler.registry import SOURCE_REGISTRY, canonicalize_target, get_source
from app.crawler.retry import RetryPolicy
from app.models import crawler as models


NOW = datetime(2026, 9, 21, 3, tzinfo=timezone.utc)


def test_registry_declares_versions_and_policies():
    assert set(SOURCE_REGISTRY) == {"fundgz", "index_quote", "fund_catalog", "fund_nav", "fund_holdings", "tracking_index", "local_dynamic_lab"}
    for name in SOURCE_REGISTRY:
        source = get_source(name)
        assert source.parser_version and source.schema_version and source.timeout_seconds > 0
        assert source.requests_per_second > 0 and source.retention_days > 0
        assert source.local_only == (name == "local_dynamic_lab")
    changed = get_source("fund_nav")
    changed.quality.numeric_ranges.clear()
    assert get_source("fund_nav").quality.numeric_ranges
    with pytest.raises(ValueError):
        get_source("unknown")


@pytest.mark.parametrize("field,value", [("timeout_seconds", 0), ("requests_per_second", float("nan")),
                                        ("burst", 0), ("retention_days", -1), ("parser_version", "")])
def test_source_contract_rejects_invalid_policy(field, value):
    data = get_source("fund_nav").model_dump()
    data[field] = value
    with pytest.raises(ValidationError):
        SourceDefinition.model_validate(data)


@pytest.mark.parametrize("url", [
    "https://fund.eastmoney.com.evil.test/x", "http://fund.eastmoney.com/x", "file:///etc/passwd",
    "https://user:pass@fund.eastmoney.com/x", "https://fund.eastmoney.com:8443/x",
    "https://fund.eastmoney.com/x?access_token=secret", "https://127.0.0.1/x",
    "https://fund.eastmoney.com\\@evil.test/x", "https://fund.eastmoney.com/\npath",
])
def test_public_source_policy_rejects_unsafe_urls(url):
    with pytest.raises(ValueError):
        canonicalize_target(get_source("fund_nav"), url)


def test_canonicalization_and_local_only_exception():
    assert canonicalize_target(get_source("fund_nav"), "https://FUND.eastmoney.com:443/x?b=2&a=1#fragment") == "https://fund.eastmoney.com/x?a=1&b=2"
    assert canonicalize_target(get_source("local_dynamic_lab"), "http://127.0.0.1:8123/lab").startswith("http://127.0.0.1:8123/")
    with pytest.raises(ValueError):
        canonicalize_target(get_source("local_dynamic_lab"), "https://example.com/lab")
    with pytest.raises(ValueError, match="budget"):
        canonicalize_target(get_source("fund_nav"), "https://fund.eastmoney.com/" + "中" * 1000)


def test_artifacts_are_deduplicated_atomic_and_redacted(tmp_path):
    store, source = LocalArtifactStore(tmp_path), get_source("fund_catalog")
    target = "https://fund.eastmoney.com/js/fundcode_search.js"
    artifact = store.put(b"payload", source=source, target=target, captured_at=NOW,
                         headers={"Authorization": "secret", "Cookie": "session", "Set-Cookie": "private",
                                  "X-Api-Key": "secret", "Content-Type": "text/javascript"})
    same = store.put(b"payload", source=source, target=target, captured_at=NOW + timedelta(days=1))
    assert same == artifact
    assert store.read(artifact.artifact_hash) == b"payload"
    assert artifact.artifact_hash == hashlib.sha256(b"payload").hexdigest()
    metadata = (tmp_path / artifact.storage_path).with_suffix(".json").read_text()
    assert "secret" not in metadata and "session" not in metadata and "Authorization" not in metadata
    assert len(list(tmp_path.rglob("*.bin"))) == 1
    assert len(list(tmp_path.rglob("*.json"))) == 1
    assert not list(tmp_path.rglob(".artifact-*"))
    assert set(type(artifact).model_fields) == {"artifact_hash", "storage_path", "byte_size"}


@pytest.mark.parametrize("key", ["../secret", "/absolute", "a" * 63, "A" * 64, "a" * 64 + "/x"])
def test_artifact_paths_reject_non_digest_keys(tmp_path, key):
    store = LocalArtifactStore(tmp_path)
    with pytest.raises(ValueError):
        store.read(key)
    with pytest.raises(ValueError):
        store.metadata(key)


def test_artifact_detects_corrupted_body_and_symlink_escape(tmp_path):
    store = LocalArtifactStore(tmp_path / "store")
    item = store.put(b"evidence", source=get_source("fund_catalog"),
                     target="https://fund.eastmoney.com/x", captured_at=NOW)
    (store.root / item.storage_path).write_bytes(b"changed")
    with pytest.raises(ValueError, match="integrity"):
        store.read(item.artifact_hash)
    outside = tmp_path / "outside"
    outside.mkdir()
    digest = hashlib.sha256(b"escape").hexdigest()
    try:
        (store.root / digest[:2]).symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Host does not allow symlink creation; digest/traversal checks still exercised")
    with pytest.raises(ValueError, match="escapes"):
        store.put(b"escape", source=get_source("fund_catalog"), target="https://fund.eastmoney.com/x")
    assert not list(outside.iterdir())


@pytest.mark.parametrize("status,category,retryable,blocked", [
    (401, ErrorCategory.AUTH, False, True), (403, ErrorCategory.AUTH, False, True),
    (429, ErrorCategory.RATE_LIMIT, True, False), (500, ErrorCategory.SERVER, True, False),
    (503, ErrorCategory.SERVER, True, False), (404, ErrorCategory.HTTP, False, False),
    (302, ErrorCategory.HTTP, False, False),
])
def test_response_classification(status, category, retryable, blocked):
    error = response_error(status, b"upstream", {"Retry-After": "4"})
    assert (error.category, error.retryable, error.blocked) == (category, retryable, blocked)


def test_captcha_and_timeout_classification():
    error = response_error(200, "<html>请完成验证码</html>".encode(), {})
    assert error.category == ErrorCategory.CAPTCHA and error.blocked and not error.retryable
    for exc in (TimeoutError("secret"), httpx.ReadTimeout("secret")):
        error = exception_error(exc)
        assert error.category == ErrorCategory.TIMEOUT and error.retryable and "secret" not in str(error)
    assert exception_error(ConnectionError()).category == ErrorCategory.TRANSPORT
    assert not exception_error(ValueError("secret")).retryable


def test_retry_budget_and_retry_after():
    policy = RetryPolicy()
    error = CrawlError(ErrorCategory.RATE_LIMIT, "limited", retryable=True, retry_after="7")
    assert policy.delay(error, 1, NOW) == 7
    error.retry_after = "Mon, 21 Sep 2026 03:00:09 GMT"
    assert policy.delay(error, 2, NOW) == 9
    error.retry_after = "9999"
    assert policy.delay(error, 1, NOW) is None
    error.retry_after = "bad value"
    assert policy.delay(error, 2, NOW) == 1
    assert policy.delay(error, 3, NOW) is None
    with pytest.raises(ValueError):
        RetryPolicy(max_attempts=4)


async def test_token_bucket_refills_and_enforces_capacity():
    time, sleeps = [0.0], []
    async def sleep(delay):
        sleeps.append(delay)
        time[0] += delay
    bucket = TokenBucket(2, 2, clock=lambda: time[0], sleep=sleep)
    await bucket.acquire()
    await bucket.acquire()
    await bucket.acquire()
    assert sleeps == [0.5]
    time[0] += 100
    await bucket.acquire()
    await bucket.acquire()
    await bucket.acquire()
    assert sleeps == [0.5, 0.5]


def test_quality_required_range_duplicates_and_freshness():
    rows = [{"date": "2026-01-01", "unit_nav": -1}, {"date": "2026-01-01", "unit_nav": None}]
    report = evaluate_quality(rows, get_source("fund_nav"), "a" * 64, NOW, "fund_nav.v1", "fund_nav.v1")
    assert report.status == QualityStatus.REJECTED
    assert {issue.rule for issue in report.issues} == {"required", "range", "duplicate", "freshness"}
    report = evaluate_quality([{"date": "2020-01-01", "unit_nav": 1}, {"date": "2026-09-21", "unit_nav": 2}],
                              get_source("fund_nav"), "a" * 64, NOW, "fund_nav.v1", "fund_nav.v1")
    assert report.status == QualityStatus.ACCEPTED


def test_eastmoney_parsers_decode_literals_without_javascript():
    catalog = EastmoneyAdapter("fund_catalog")
    assert catalog.parse(b'var r = [["000001","PY","name","type","P"]];')[0]["code"] == "000001"
    with pytest.raises(ValueError):
        catalog.parse(b'var r = [] + execute();')
    nav = EastmoneyAdapter("fund_nav")
    body = b'var Data_netWorthTrend=[{"x":1788883200000,"y":1.2}]; var Data_ACWorthTrend=[[1788883200000,1.3]];'
    assert nav.parse(body) == [{"date": "2026-09-09", "unit_nav": 1.2, "cumulative_nav": 1.3, "daily_change_pct": None}]
    with pytest.raises(ValueError):
        nav.parse(b'var Data_netWorthTrend=[];')
    tracking = EastmoneyAdapter("tracking_index")
    assert tracking.parse("<table><th>跟踪标的</th><td>沪深300指数</td></table>".encode()) == [{"tracking_index_name": "沪深300指数"}]
    assert tracking.parse("<table><th>跟踪标的</th><td>无跟踪标的</td></table>".encode()) == []
    html = '<h4>2026年2季度</h4><table><tr><th>股票代码</th><th>股票名称</th><th>占净值比例</th></tr><tr><td>00700</td><td>腾讯</td><td>9.4%</td></tr></table>'
    holdings = EastmoneyAdapter("fund_holdings").parse(('var apidata={content:' + json.dumps(html) + '};').encode())
    assert holdings[0]["stock_code"] == "00700" and holdings[0]["weight_pct"] == 9.4
    assert holdings[0]["quarter"] == "2026Q2"


def test_dynamic_adapter_requires_snapshot_data():
    adapter = LocalDynamicAdapter()
    assert adapter.parse(b'<script id="crawler-data" type="application/json">{"records":[{"id":"one"}]}</script>') == [{"id": "one"}]
    with pytest.raises(ValueError):
        adapter.parse(b"<html>render pending</html>")


async def test_http_fetcher_does_not_follow_redirects_and_bounds_bytes():
    calls = []
    async def handler(request):
        calls.append(request)
        return httpx.Response(302, headers={"Location": "https://evil.test"}, content=b"redirect")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await HttpFetcher(client).fetch(get_source("fund_catalog"), "https://fund.eastmoney.com/x")
    assert result.status_code == 302 and len(calls) == 1
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"12345"))) as client:
        source = get_source("fund_catalog").model_copy(update={"max_body_bytes": 3})
        with pytest.raises(CrawlError, match="size limit"):
            await HttpFetcher(client).fetch(source, "https://fund.eastmoney.com/x")


def test_crawler_ddl_compiles_for_sqlite_and_postgres():
    tables = [models.SourceDefinition, models.CrawlRun, models.RawArtifact, models.NormalizedRecord,
              models.QualityReport, models.ParseBatch, models.RepairIncident, models.ArtifactObservation]
    for dialect in (sqlite.dialect(), postgresql.dialect()):
        for model in tables:
            assert str(CreateTable(model.__table__).compile(dialect=dialect))
    # Compilation is dialect compatibility evidence, not a running Postgres test.
