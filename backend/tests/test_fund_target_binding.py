"""Synthetic identity fixtures exercise real persisted parsing and replay."""

import pytest

from app.crawler.adapters import EastmoneyAdapter, HttpFetchResult
from app.crawler.contracts import QualityStatus, RunStatus
from app.crawler.registry import get_source
from app.models import crawler as models
from tests.test_crawler_pipeline import env
from tests.test_sources import holdings_js, holdings_table, nav_js


def payload(source_id, code="005918", *, empty=False):
    if source_id == "fund_nav":
        return nav_js(fund_code=code).encode()
    if source_id == "fund_holdings":
        return holdings_js("" if empty else holdings_table(), fund_code=code).encode()
    name = "无跟踪标的" if empty else "沪深300指数"
    return f"<title>测试基金({code})基本概况</title><table><th>跟踪标的</th><td>{name}</td></table>".encode()


def target(source_id, code):
    return f"{code}/2026" if source_id == "fund_holdings" else code


@pytest.mark.parametrize("source_id,empty", [("fund_nav", False), ("fund_holdings", False),
    ("tracking_index", False), ("fund_holdings", True), ("tracking_index", True)])
@pytest.mark.parametrize("wrong_first", [False, True])
async def test_binding_rechecks_cached_body_without_poisoning_other_targets(env, source_id, empty, wrong_first):
    body = payload(source_id, empty=empty)
    pipeline, fetcher = env.pipeline([HttpFetchResult(200, body)] * 3)
    codes = ["003095", "005918"] if wrong_first else ["005918", "003095"]
    results = [await pipeline.run(source_id, target(source_id, code), "binding") for code in codes]
    accepted, rejected = results[::-1] if wrong_first else results
    assert accepted.run.status == RunStatus.SUCCEEDED
    assert len(accepted.records) == (0 if empty else 1)
    assert accepted.quality_report.record_count == (0 if empty else 1)
    assert rejected.run.status == RunStatus.FAILED and rejected.records == []
    assert rejected.quality_report.status == QualityStatus.PARSE_FAILED
    assert [issue.rule for issue in rejected.quality_report.issues] == ["target_binding"]
    assert results[1].cached
    assert await env.count(models.ParseBatch) == await env.count(models.RawArtifact) == 1
    assert await env.count(models.NormalizedRecord) == (0 if empty else 1)
    repeated = await pipeline.run(source_id, target(source_id, "005918"), "new-slot")
    assert repeated.run.status == RunStatus.SUCCEEDED and repeated.cached
    for original in results:
        replayed = await pipeline.replay(original.observation.id)
        assert replayed.quality_report == original.quality_report and replayed.records == original.records
    assert len(fetcher.calls) == 3


@pytest.mark.parametrize("source_id", ["fund_nav", "fund_holdings", "tracking_index"])
async def test_v2_identity_contract_does_not_reuse_v1_parse_cache(env, source_id):
    source = get_source(source_id)
    assert source.parser_version == source.schema_version == f"{source_id}.v2"
    adapter = EastmoneyAdapter(source_id)
    body = payload(source_id)
    blob = env.store.put(body, source=source, target=adapter.build_target(target(source_id, "005918")))
    await env.repo.ensure_source(source)
    async with env.sessions.begin() as session:
        session.add(models.RawArtifact(artifact_hash=blob.artifact_hash, payload=blob.model_dump(mode="json")))
    await env.repo.save_parse(source_id, blob.artifact_hash, f"{source_id}.v1", f"{source_id}.v1", [], None)
    pipeline, _ = env.pipeline([HttpFetchResult(200, body)])
    result = await pipeline.run(source_id, target(source_id, "005918"), "v2")
    assert result.run.status == RunStatus.SUCCEEDED and not result.cached and len(result.records) == 1
    assert await env.count(models.ParseBatch) == 2
    with pytest.raises(ValueError, match="not registered"):
        await pipeline.replay(result.observation.id, parser_version=f"{source_id}.v1", schema_version=f"{source_id}.v1")


@pytest.mark.parametrize("source_id,body", [
    ("fund_nav", nav_js().encode()),
    ("fund_nav", nav_js(fund_code=5918).encode()),
    ("fund_nav", b'var fS_code="005918";var fS_code="003095";' + nav_js().encode()),
    ("fund_nav", b'var fS_code="005918" + execute();' + nav_js().encode()),
    ("tracking_index", "<table><th>跟踪标的</th><td>无跟踪标的</td></table>".encode()),
    ("tracking_index", b"<title>005918 003095</title>" + payload("tracking_index", empty=True)),
    ("tracking_index", payload("tracking_index").replace(b"005918", b"0059189")),
    ("fund_holdings", holdings_js("").encode()),
    ("fund_holdings", holdings_js(holdings_table()).encode()),
    ("fund_holdings", payload("fund_holdings").replace(b"fund.eastmoney.com", b"fund.eastmoney.com.evil.test")),
    ("fund_holdings", holdings_js('<a href="https://fund.eastmoney.com/003095.html">other</a>' + holdings_table(), fund_code="005918").encode()),
])
async def test_missing_malformed_or_ambiguous_response_identity_is_never_accepted(env, source_id, body):
    pipeline, _ = env.pipeline([HttpFetchResult(200, body)])
    result = await pipeline.run(source_id, target(source_id, "005918"), "bad-identity")
    assert result.run.status == RunStatus.FAILED and not result.records
    assert result.quality_report.status == QualityStatus.PARSE_FAILED
    assert await env.count(models.NormalizedRecord) == 0


@pytest.mark.parametrize("empty", [False, True])
async def test_holdings_response_and_empty_disclosure_are_bound_to_requested_year(env, empty):
    body = payload("fund_holdings", empty=empty)
    pipeline, _ = env.pipeline([HttpFetchResult(200, body)])
    result = await pipeline.run("fund_holdings", "005918/2025", f"wrong-year-{empty}")
    assert result.run.status == RunStatus.FAILED and result.records == []
    assert result.quality_report.status == QualityStatus.PARSE_FAILED
    assert [issue.rule for issue in result.quality_report.issues] == ["target_binding"]
    assert await env.count(models.NormalizedRecord) == 0


async def test_holdings_normalized_quarter_must_match_response_target_year(env):
    body = holdings_js(holdings_table(year=2025), fund_code="005918").encode()
    pipeline, _ = env.pipeline([HttpFetchResult(200, body)])
    result = await pipeline.run("fund_holdings", "005918/2026", "wrong-record-year")
    assert result.run.status == RunStatus.FAILED and result.records == []
    assert [issue.rule for issue in result.quality_report.issues] == ["target_binding"]


@pytest.mark.parametrize("prefix", ["http:", "https:", ""])
def test_reviewed_holdings_links_support_http_https_and_protocol_relative(prefix):
    adapter = EastmoneyAdapter("fund_holdings")
    body = payload("fund_holdings", empty=True).replace(b"https:", prefix.encode())
    adapter.validate_response(body, adapter.build_target("005918/2026"))
    assert adapter.parse(body) == []
