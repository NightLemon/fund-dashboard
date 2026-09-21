"""Offline quote, same-day quality and controlled-request-header boundaries."""

from datetime import timedelta, timezone

import httpx
import pytest
from pydantic import ValidationError

from app.crawler.adapters import HttpFetcher, HttpFetchResult, IndexQuoteAdapter
from app.crawler.contracts import RunStatus, SourceDefinition
from app.crawler.registry import INDEX_QUOTE_SECIDS, get_source
from app.models import crawler as models
from tests.test_crawler_pipeline import env, NOW


def quote_body(symbol="sh000300", *, code="000300", name="沪深300", latest="10300", previous="10000",
               change="3.00", stamp=None):
    data = [""] * 50
    data[0], data[1], data[2], data[3], data[4], data[32] = "1", str(name), str(code), str(latest), str(previous), str(change)
    data[30] = str(stamp) if stamp is not None else (NOW - timedelta(seconds=30)).astimezone(timezone(timedelta(hours=8))).strftime("%Y%m%d%H%M%S")
    return (f'v_{symbol}="' + "~".join(data) + '";\n').encode("gbk")


def test_index_quote_preserves_source_prices_and_validates_ratio():
    adapter = IndexQuoteAdapter()
    assert adapter.build_target("1.000300") == "https://qt.gtimg.cn/q=sh000300"
    assert adapter.build_target("0.399006") == "https://qt.gtimg.cn/q=sz399006"
    source = get_source("index_quote")
    assert source.allowed_domains == ("qt.gtimg.cn",) and source.registry_version == "2"
    assert source.parser_version == source.schema_version == adapter.parser_version == "index_quote.v2"
    row = adapter.parse(quote_body())[0]
    assert row["raw_latest"] == 10300 and row["raw_previous"] == 10000 and row["change_pct"] == 3
    assert row["name"] == "沪深300" and row["symbol"] == "sh000300"
    assert row["as_of"] == "2026-09-21T10:59:30+08:00" and "latest_price" not in row


def test_reviewed_secids_match_numeric_domestic_legacy_mapping():
    from app.services.akshare_client import INDEX_NAME_TO_SECID
    assert INDEX_QUOTE_SECIDS == {info.secid for info in INDEX_NAME_TO_SECID.values()
                                  if info.secid[:2] in {"0.", "1."} and info.secid[2:].isdigit()}


@pytest.mark.parametrize("change,accepted", [("2.98", True), ("3.02", True), ("2.979", False), ("3.021", False)])
def test_change_consistency_includes_exact_tolerance_boundary(change, accepted):
    if accepted:
        assert IndexQuoteAdapter().parse(quote_body(change=change))[0]["change_pct"] == float(change)
    else:
        with pytest.raises(ValueError, match="percentage"):
            IndexQuoteAdapter().parse(quote_body(change=change))


@pytest.mark.parametrize("target", [
    "https://qt.gtimg.cn/q=sh000300,sh000905", "https://qt.gtimg.cn/q=sh000300?token=secret",
    "https://qt.gtimg.cn/q=sh000300#fragment", "https://qt.gtimg.cn/q=sh000300?", "https://qt.gtimg.cn/q=sh000300#",
    "https://qt.gtimg.cn/q=sh000300/other", "https://qt.gtimg.cn/other?q=sh000300",
    "https://qt.gtimg.cn/q=sz000300", "https://qt.gtimg.cn/q=sh999999", "https://qt.gtimg.cn/q=hkHSI",
    "https://qt.gtimg.cn/q=%73h000300", "https://qt.gtimg.cn/q=sh000300;alert(1)",
    "https://qt.gtimg.cn.evil.test/q=sh000300", "http://qt.gtimg.cn/q=sh000300",
    "https://push2.eastmoney.com/api/qt/stock/get?secid=1.000300&fields=f57,f58,f43,f60,f170,f86",
])
def test_index_quote_rejects_non_template_targets(target):
    with pytest.raises(ValueError):
        IndexQuoteAdapter().build_target(target)


@pytest.mark.parametrize("field,value", [
    ("code", "000905x"), ("code", 300), ("code", "000905"), ("name", ""), ("latest", 0), ("latest", "NaN"),
    ("latest", True), ("previous", -1), ("previous", None), ("change", "Infinity"), ("change", 4),
    ("change", -100), ("stamp", 0), ("stamp", True), ("stamp", "1789959570"),
    ("stamp", "20260921115960"), ("stamp", "20260230103000"), ("stamp", "2026-09-21 10:30:00"),
])
def test_index_quote_rejects_invalid_values(field, value):
    with pytest.raises(ValueError):
        IndexQuoteAdapter().parse(quote_body(**{field: value}))


@pytest.mark.parametrize("body", [b"<html>404</html>", b'{"rc":0,"data":null}', b"\xff",
                                  b'v_sh000300="1~index~000300~10300~10000";',
                                  quote_body() + quote_body(), quote_body() + b"alert(1);",
                                  quote_body(symbol="sz000300"), quote_body().replace(b"v_sh000300", b"v_sh000905"),
                                  quote_body()[:-4]])
def test_index_quote_rejects_non_quote_payloads(body):
    with pytest.raises(ValueError):
        IndexQuoteAdapter().parse(body)


async def test_index_quote_target_binding_does_not_poison_parse_cache(env):
    body = quote_body()
    pipeline, _ = env.pipeline([HttpFetchResult(200, body), HttpFetchResult(200, body)])
    wrong = await pipeline.run("index_quote", "1.000905", "wrong")
    assert wrong.run.status == RunStatus.FAILED and wrong.quality_report.issues[0].rule == "target_binding"
    right = await pipeline.run("index_quote", "1.000300", "right")
    assert right.run.status == RunStatus.SUCCEEDED and right.cached
    assert await env.count(models.ParseBatch) == await env.count(models.RawArtifact) == 1
    assert (await pipeline.replay(wrong.observation.id)).records == []


@pytest.mark.parametrize("offset,accepted", [(-30, True), (-20 * 3600, False), (1, False)])
async def test_index_quote_capture_day_is_enforced_in_generic_pipeline(env, offset, accepted):
    body = quote_body(stamp=(NOW + timedelta(seconds=offset)).astimezone(timezone(timedelta(hours=8))).strftime("%Y%m%d%H%M%S"))
    pipeline, _ = env.pipeline([HttpFetchResult(200, body)])
    result = await pipeline.run("index_quote", "1.000300", "time")
    assert (result.run.status == RunStatus.SUCCEEDED) == accepted
    if not accepted:
        assert result.run.status == RunStatus.REJECTED and result.quality_report.issues[0].rule == "freshness"
        assert result.observation and env.store.read(result.artifact.artifact_hash) == body


@pytest.mark.parametrize("headers", [
    {"Authorization": "secret"}, {"Cookie": "secret"}, {"X-Api-Key": "secret"}, {"X-Token": "secret"},
    {"Proxy-Authorization": "secret"}, {"Host": "evil.test"}, {"Accept": "text/html\r\nCookie: secret"},
    {"Referer": "https://fundf10.eastmoney.com/?token=secret"}, {"Referer": "https://user:secret@fundf10.eastmoney.com/"},
    {"Referer": "https://evil.test/"}, {"accept": "text/html", "Accept": "text/plain"},
])
def test_sensitive_or_unsafe_static_headers_are_rejected(headers):
    data = get_source("fund_holdings").model_dump()
    with pytest.raises(ValidationError):
        SourceDefinition.model_validate({**data, "request_headers": headers})


async def test_referer_is_source_scoped_and_client_credentials_never_inherited():
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=b"public", headers={"set-cookie": "upstream=private"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), auth=("user", "secret"),
                                cookies={"session": "private"}, headers={"X-Token": "private", "Referer": "https://evil.test/"}) as client:
        fetcher = HttpFetcher(client)
        await fetcher.fetch(get_source("fund_holdings"), "https://fundf10.eastmoney.com/FundArchivesDatas.aspx")
        await fetcher.fetch(get_source("fund_nav"), "https://fund.eastmoney.com/pingzhongdata/005918.js")
    assert requests[0].headers["referer"] == "https://fundf10.eastmoney.com/" and "referer" not in requests[1].headers
    for request in requests:
        assert all(name not in request.headers for name in ("authorization", "cookie", "x-token"))
    mutated = get_source("fund_holdings")
    mutated.request_headers["Cookie"] = "private"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValidationError):
            await HttpFetcher(client).fetch(mutated, "https://fundf10.eastmoney.com/x")
    assert len(requests) == 2
