"""Offline source regressions. conftest.deny_network remains enabled throughout."""

import importlib
import json
import math
from dataclasses import fields
from datetime import datetime
from html import escape
from unittest.mock import Mock

import pandas as pd
import pytest
import requests

sources = importlib.import_module("app.services.akshare_client")
DAY = 86_400_000
SEPT_9 = 1_788_883_200_000  # 2026-09-09 00:00:00 Asia/Shanghai


def response(text="", status=200):
    result = Mock(text=text, status_code=status, encoding=None)
    if status >= 400:
        result.raise_for_status.side_effect = requests.HTTPError(f"HTTP {status}")
    return result


@pytest.fixture(autouse=True)
def block_akshare_and_sleep(monkeypatch):
    # Any unexpected AkShare call must fail before it can reach its transport.
    for name in ("fund_portfolio_hold_em", "fund_open_fund_info_em", "fund_name_em",
                 "fund_overview_em", "stock_zh_a_spot_em"):
        monkeypatch.setattr(sources.ak, name, Mock(side_effect=AssertionError(f"Unexpected AkShare: {name}")))
    sleeper = Mock()
    monkeypatch.setattr(sources.time, "sleep", sleeper)
    return sleeper


@pytest.fixture
def client():
    return sources.AkshareClient()


@pytest.fixture
def http(monkeypatch):
    def install(handler):
        sequence = iter(handler) if isinstance(handler, list) else None

        def dispatch(url, **kwargs):
            assert kwargs["timeout"] == 12
            assert kwargs["headers"]["Referer"].startswith("https://")
            value = next(sequence) if sequence is not None else (
                handler(url, **kwargs) if callable(handler) and not isinstance(handler, Mock) else handler
            )
            if isinstance(value, Exception):
                raise value
            return value

        get = Mock(side_effect=dispatch)
        monkeypatch.setattr(sources._requests, "get", get)
        return get
    return install


def holdings_table(quarter=2, code="00700", *, year=2026, weight="9.41%",
                   shares="2,200.00", value="63,744.62", currency="万元人民币"):
    columns = ["序号", "股票 代码", "股票名称", "最新价", "涨跌幅", "相关资讯",
               "占净值\u00a0 比例", "持股数 （万股）", f"持仓市值 （{currency}）"]
    cells = ["1", code, "腾讯控股", "--", "--", "行情", weight, shares, value]
    return (
        f"<div class='box'><h4 class='t'>测试基金&nbsp;&nbsp;{year}年{quarter}季度股票投资明细</h4>"
        "<table><thead><tr>" + "".join(f"<th>{escape(c)}</th>" for c in columns)
        + "</tr></thead><tbody><tr>" + "".join(f"<td><span>{escape(c)}</span></td>" for c in cells)
        + "</tr></tbody></table></div>"
    )


def holdings_js(html, suffix=";\r\n", *, fund_code=None):
    if fund_code is not None:
        html = f'<a href="https://fund.eastmoney.com/{fund_code}.html">测试基金</a>' + (html or "<div>暂无数据</div>")
    return 'var apidata={content:' + json.dumps(html) + ',arryear:[2026,2025],curyear:2026}' + suffix


def nav_js(unit=None, cumulative=None, *, fund_code=None):
    if unit is None:
        unit = [{"x": SEPT_9, "y": 4.1192, "equityReturn": -0.63}]
    if cumulative is None:
        cumulative = [[SEPT_9, 5.9092]]
    identity = f"var fS_code = {json.dumps(fund_code)};\n" if fund_code is not None else ""
    return identity + f"var Data_netWorthTrend = {json.dumps(unit)};\nvar Data_ACWorthTrend = {json.dumps(cumulative)};\n"


def sina(symbol, price="101", prev="100", *, overrides=None):
    parts = ["0"] * 33
    parts[:6] = ["测试股票", "100", prev, price, "102", "99"]
    parts[30:33] = ["2026-09-09", "15:00:00", "00"]
    if overrides:
        for index, value in overrides.items():
            parts[index] = value
    return f'var hq_str_{symbol}="' + ",".join(parts) + '";\n'


def tencent(symbol, *, overrides=None):
    parts = [""] * 88
    parts[0:6] = ["1", "测试行情", ("." if symbol.startswith("us") else "") + symbol[2:],
                  "101", "100", "9999"]  # Index 5 is OPEN, never change_pct.
    timestamp = ("2026-09-09 16:14:36" if symbol.startswith("us") else
                 "2026/09/09 16:14:36" if symbol.startswith("hk") else "20260909161436")
    parts[30:33] = [timestamp, "1", "1.00"]
    if overrides:
        for index, value in overrides.items():
            parts[index] = value
    return f'v_{symbol}="' + "~".join(parts) + '";\n'


@pytest.mark.parametrize("suffix", [";", ";\r\n", ";; \n"])
@pytest.mark.parametrize("currency", ["万元", "万元人民币"])
def test_holdings_wrapper_latest_quarter_and_columns(client, http, suffix, currency):
    html = (holdings_table(1, "600519") + holdings_table(4, "00700", currency=currency)
            + holdings_table(2, "000001"))
    resp = response(holdings_js(html, suffix))
    get = http(resp)
    records = client.fetch_fund_holdings("110011", "2026")
    assert len(records) == 1
    record = records[0]
    assert record.stock_code == "00700"
    assert record.stock_name == "腾讯控股"
    assert record.quarter == "2026年4季度"
    assert record.weight_pct == 9.41
    assert record.shares_held == 2200
    assert record.market_value == 63744.62
    params = get.call_args.kwargs["params"]
    assert params | {"rt": "ignored"} == {
        "type": "jjcc", "code": "110011", "topline": "10000", "year": "2026",
        "month": "", "rt": "ignored",
    }
    resp.raise_for_status.assert_called_once()
    sources.ak.fund_portfolio_hold_em.assert_not_called()


@pytest.mark.parametrize("wrapper", [lambda html: json.dumps({"content": html}),
                                    lambda html: 'callback({content:' + json.dumps(html) + '});'])
def test_holdings_json_and_callback_wrappers(client, http, wrapper):
    http(response(wrapper(holdings_table(code="000001", shares="--", value=""))))
    record = client.fetch_fund_holdings("110011", "2026")[0]
    assert record.stock_code == "000001"
    assert record.shares_held is None and record.market_value is None


@pytest.mark.parametrize("field,bad", [
    ("weight", "NaN"), ("weight", "Infinity"), ("weight", "-Infinity"),
    ("weight", "--"), ("weight", "101%"), ("weight", "-1%"),
    ("shares", "nan"), ("shares", "-1"), ("value", "inf"), ("value", "bad"),
])
def test_holdings_invalid_numbers_are_errors_not_empty(client, http, field, bad):
    get = http(response(holdings_js(holdings_table(**{field: bad}))))
    with pytest.raises(sources.DataSourceError) as error:
        client.fetch_fund_holdings("110011", "2026")
    assert error.value.source == "holdings/110011/2026"
    assert get.call_count == 1


@pytest.mark.parametrize("payload", [
    "<html>upstream maintenance</html>", "var apidata={content:broken()};",
    "var apidata={content:42};", "var apidata={content:null};",
    holdings_js("<div>new unsupported schema</div>"),
    holdings_js(holdings_table().replace("占净值", "unknown")),
    holdings_js(holdings_table(year=2025)),
    holdings_js(holdings_table().replace("<tbody><tr>", "<tbody><tr><td>extra</td>")),
    'var apidata={content:"" + dangerousFunction()};',
])
def test_holdings_bad_payload_is_not_success(client, http, payload):
    get = http(response(payload))
    with pytest.raises(sources.DataSourceError):
        client.fetch_fund_holdings("110011", "2026")
    assert get.call_count == 1


def test_latest_quarter_missing_table_does_not_borrow_old_table(client, http):
    html = "<h4>2026年4季度</h4>" + holdings_table(1)
    http(response(holdings_js(html)))
    with pytest.raises(sources.DataSourceError, match="missing latest-quarter table"):
        client.fetch_fund_holdings("110011", "2026")


@pytest.mark.parametrize("html", ["", "<div>暂无数据</div>", "<div>暂无相关数据</div>"])
def test_holdings_explicit_no_disclosure_is_empty(client, http, html):
    http(response(holdings_js(html)))
    assert client.fetch_fund_holdings("110011", "2026") == []


def test_nav_joins_cumulative_by_china_date_and_sorts(client, http):
    unit = [{"x": SEPT_9, "y": 4.1192, "equityReturn": -0.63},
            {"x": SEPT_9 - DAY, "y": 4.1454, "equityReturn": "--"},
            {"x": SEPT_9 - 2 * DAY, "y": 4.1492}]
    http(response(nav_js(unit, [[SEPT_9 - DAY, 5.9354], [SEPT_9, 5.9092]])))
    rows = client.fetch_fund_nav_history("110011")
    assert [row.date for row in rows] == ["2026-09-07", "2026-09-08", "2026-09-09"]
    assert [row.cumulative_nav for row in rows] == [None, 5.9354, 5.9092]
    assert rows[-1].unit_nav == 4.1192 and rows[-1].daily_change_pct == -0.63
    assert rows[0].daily_change_pct is None and rows[1].daily_change_pct is None
    sources.ak.fund_open_fund_info_em.assert_not_called()


@pytest.mark.parametrize("payload", [
    "var Data_netWorthTrend = [];", nav_js({}, []), nav_js([], {}),
    nav_js([{"x": SEPT_9, "y": float("nan")}]),
    nav_js([{"x": SEPT_9, "y": 0}]),
    nav_js([{"x": float("inf"), "y": 1}]),
    nav_js([{"x": 1e300, "y": 1}]),
    nav_js([{"x": SEPT_9, "y": 1, "equityReturn": "inf"}]),
    nav_js(cumulative=[[SEPT_9, float("inf")]]),
    nav_js(cumulative=[[SEPT_9, -1]]),
    nav_js(cumulative=[[SEPT_9, 2], [SEPT_9, 3]]),
    nav_js([{"x": SEPT_9, "y": 1}, {"x": SEPT_9, "y": 2}]),
    'var Data_netWorthTrend = [] + dangerousFunction(); var Data_ACWorthTrend = [];',
])
def test_nav_invalid_payload_is_identifiable(client, http, payload):
    get = http(response(payload))
    with pytest.raises(sources.DataSourceError) as error:
        client.fetch_fund_nav_history("110011")
    assert error.value.source == "nav/110011" and get.call_count == 1


def test_nav_explicit_empty_arrays(client, http):
    http(response(nav_js([], [])))
    assert client.fetch_fund_nav_history("110011") == []


def test_catalog_direct_json_preserves_code(client, http):
    http(response('var r = [["000001","HXCZ","华夏成长","混合型","HUA"]];\r\n'))
    assert client.fetch_fund_list() == [sources.FundBasicInfo("000001", "华夏成长", "混合型")]
    sources.ak.fund_name_em.assert_not_called()


@pytest.mark.parametrize("payload", ["<html>blocked</html>", "var r = [];", "var r = {};",
    'var r = [[1,"HX","基金","混合"]];', 'var r = [["000001"]];',
    'var r = [["000001","HX","","混合"]];',
    'var r = [["000001","HX","基金",{}]];',
    'var r = [["000001","HX","基金",null],["000001","HX","重复",null]];',
    "var r = dangerousFunction();"])
def test_catalog_failure_not_empty(client, http, payload):
    get = http(response(payload))
    with pytest.raises(sources.DataSourceError, match="fund_catalog"):
        client.fetch_fund_list()
    assert get.call_count == 1


@pytest.mark.parametrize("method,args", [
    ("fetch_fund_list", ()), ("fetch_fund_holdings", ("110011", "2026")),
    ("fetch_fund_nav_history", ("110011",)),
])
@pytest.mark.parametrize("status", [302, 404, 429, 500])
def test_non_2xx_never_treated_as_data_or_retried(client, http, method, args, status):
    resp = response("data must not be parsed", status)
    get = http(resp)
    with pytest.raises(sources.DataSourceError):
        getattr(client, method)(*args)
    assert get.call_count == 1
    resp.raise_for_status.assert_called_once()


@pytest.mark.parametrize("method,args", [
    ("fetch_fund_list", ()), ("fetch_fund_holdings", ("110011", "2026")),
    ("fetch_fund_nav_history", ("110011",)),
])
def test_transport_retries_are_bounded(client, http, block_akshare_and_sleep, method, args):
    get = http(requests.Timeout("bounded timeout"))
    with pytest.raises(sources.DataSourceError):
        getattr(client, method)(*args)
    assert get.call_count == 2
    block_akshare_and_sleep.assert_called_once_with(0.25)


@pytest.mark.parametrize("error", [ValueError("bad data"), requests.HTTPError("HTTP 503"),
                                  OSError("not necessarily network"), PermissionError("file")])
def test_retry_ignores_non_transport_errors(error):
    call = Mock(side_effect=error)
    with pytest.raises(type(error)):
        sources._retry()(call)()
    assert call.call_count == 1


def test_network_retry_can_recover(client, http):
    get = http([requests.exceptions.SSLError("TLS"), response(holdings_js(holdings_table()))])
    assert client.fetch_fund_holdings("110011", "2026")[0].stock_code == "00700"
    assert get.call_count == 2


@pytest.mark.parametrize("code,expected", [
    ("600519", "sh600519"), ("688001", "sh688001"), ("000001", "sz000001"),
    ("300001", "sz300001"), ("920002", "bj920002"), ("830001", "bj830001"),
    ("430001", "bj430001"), ("900901", "sh900901"), ("00700", "hk00700"),
    ("700", "hk00700"), ("AAPL", None), ("000001,sh600519", None),
])
def test_stock_market_mapping(client, code, expected):
    assert client._stock_symbol(code) == expected


@pytest.mark.parametrize("quote", [sources.StockPrice("600519", "股票", 101, 100, 1),
                                   sources.IndexPrice("1.000300", "指数", 1)])
def test_quote_time_is_optional_last_field_for_legacy_callers(quote):
    assert fields(quote)[-1].name == "quote_time"
    assert quote.quote_time is None


def test_sina_primary_and_direct_hk_bj_quotes(client, http):
    def handler(url, **kwargs):
        if "sinajs" in url:
            assert url.endswith("sh600519,sz000001") and "%2C" not in url
            return response(sina("sh600519") + sina("sz000001", price="0") + sina("sz300001"))
        assert url.endswith("bj920002,hk00700")
        return response(tencent("bj920002") + tencent("hk00700") + tencent("hk09988"))
    get = http(handler)
    quotes = client.fetch_stock_prices_batch({"600519", "000001", "00700", "920002"})
    assert set(quotes) == {"600519", "000001", "00700", "920002"}
    assert quotes["600519"].change_pct == pytest.approx(1)
    assert quotes["000001"].price == 100 and quotes["000001"].change_pct == 0
    assert quotes["00700"].change_pct == 1 and quotes["00700"].name == "测试行情"
    assert quotes["600519"].quote_time == quotes["000001"].quote_time == datetime(2026, 9, 9, 15)
    assert quotes["00700"].quote_time == quotes["920002"].quote_time == datetime(2026, 9, 9, 16, 14, 36)
    assert all(quote.quote_time.tzinfo is None for quote in quotes.values())
    assert all(math.isfinite(value) for quote in quotes.values()
               for value in (quote.price, quote.prev_close, quote.change_pct))
    assert get.call_count == 2


@pytest.mark.parametrize("sina_failure", [response("", 503), response("", 302),
    requests.ConnectionError("offline"), requests.Timeout("timeout"),
    response('var hq_str_sh600519="";'), response(sina("sh600519", price="nan")),
    response(sina("sh600519", prev="inf")), response(sina("sh600519", price="-1"))])
def test_sina_exceptions_status_and_invalid_data_fall_back(client, http, sina_failure):
    get = http(lambda url, **kw: sina_failure if "sinajs" in url else response(tencent("sh600519")))
    quote = client.fetch_stock_prices_batch({"600519"})["600519"]
    assert quote.price == 101 and quote.change_pct == 1
    assert quote.quote_time == datetime(2026, 9, 9, 16, 14, 36)
    assert "qt.gtimg.cn" in get.call_args.args[0]


@pytest.mark.parametrize("index,value", [
    (30, ""), (31, ""), (30, "not-a-date"), (30, "20260909"),
    (30, "2026/09/09"), (30, "2026-9-09"), (30, "0000-09-09"),
    (30, "2026-02-29"), (30, "2100-02-29"), (30, "2026-04-31"),
    (30, "2026-13-09"), (30, "2026-09-00"), (31, "150000"),
    (31, "9:00:00"), (31, "24:00:00"), (31, "15:60:00"),
    (31, "15:00:60"), (31, "15:00:00+08:00"),
])
def test_sina_bad_timestamp_falls_back_without_using_receive_time(client, http, index, value):
    get = http(lambda url, **kw: response(
        sina("sh600519", overrides={index: value}) if "sinajs" in url else tencent("sh600519")))
    quote = client.fetch_stock_prices_batch({"600519"})["600519"]
    assert quote.name == "测试行情"
    assert quote.quote_time == datetime(2026, 9, 9, 16, 14, 36)
    assert get.call_count == 2


@pytest.mark.parametrize("width", [6, 30, 31])
def test_truncated_sina_quote_falls_back(client, http, width):
    full = sina("sh600519").split('"')[1].split(",")
    short = 'var hq_str_sh600519="' + ",".join(full[:width]) + '";'
    get = http(lambda url, **kw: response(short if "sinajs" in url else tencent("sh600519")))
    quote = client.fetch_stock_prices_batch({"600519"})["600519"]
    assert quote.name == "测试行情" and quote.quote_time == datetime(2026, 9, 9, 16, 14, 36)
    assert get.call_count == 2


@pytest.mark.parametrize("index", [2, 3])
@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_sina_all_price_fields_must_be_finite(client, http, index, value):
    http(lambda url, **kw: response(
        sina("sh600519", overrides={index: value}) if "sinajs" in url else tencent("sh600519")))
    assert client.fetch_stock_prices_batch({"600519"})["600519"].name == "测试行情"


def test_sina_derived_change_must_be_finite(client, http):
    http(lambda url, **kw: response(sina("sh600519", price="1e308", prev="1e-308")
                                   if "sinajs" in url else tencent("sh600519")))
    quote = client.fetch_stock_prices_batch({"600519"})["600519"]
    assert quote.name == "测试行情" and math.isfinite(quote.change_pct)


def test_hk_short_codes_preserve_requested_keys(client, http):
    get = http(response(tencent("hk00700")))
    quotes = client.fetch_stock_prices_batch({"700", "00700"})
    assert set(quotes) == {"700", "00700"}
    assert quotes["700"].code == "700" and quotes["00700"].code == "00700"
    assert quotes["700"].quote_time == quotes["00700"].quote_time == datetime(2026, 9, 9, 16, 14, 36)
    assert get.call_args.args[0].endswith("q=hk00700")


@pytest.mark.parametrize("index,value", [(3, "nan"), (4, "inf"), (31, "nan"), (32, "-inf"),
    (3, "0"), (4, "0"), (3, "-1"), (32, "--"), (30, ""), (2, "00999")])
def test_tencent_bad_quote_does_not_pollute_good_quote(client, http, index, value):
    http(response(tencent("hk00700", overrides={index: value}) + tencent("bj920002")))
    quotes = client.fetch_stock_prices_batch({"00700", "920002"})
    assert set(quotes) == {"920002"}


def test_total_quote_failure_is_identifiable(client, http):
    get = http(response("", 503))
    with pytest.raises(sources.DataSourceError):
        client.fetch_stock_prices_batch({"600519"})
    assert get.call_count == 2  # One HTTP attempt per provider, no status retries.


def test_partial_sina_batches_survive_failed_tencent(client, http):
    codes = {f"{i:06}" for i in range(1, 162)}
    def handler(url, **kwargs):
        symbols = url.split("=", 1)[1].split(",")
        assert len(symbols) <= 80
        if "qt.gtimg.cn" in url or symbols[0] == "sz000001":
            return response("", 503)
        return response("".join(sina(symbol) for symbol in symbols))
    get = http(handler)
    quotes = client.fetch_stock_prices_batch(codes)
    assert set(quotes) == {f"{i:06}" for i in range(81, 162)}
    assert get.call_count == 4


def test_all_index_markets_use_full_tencent_fields(client, http):
    mapping = {"1.000300": "sh000300", "0.399006": "sz399006", "100.HSI": "hkHSI",
               "100.HSTECH": "hkHSTECH", "100.HSCEI": "hkHSCEI",
               "100.NDX": "usNDX", "100.SPX": "usINX"}
    def handler(url, **kwargs):
        assert "qt.gtimg.cn" in url
        assert set(url.split("=", 1)[1].split(",")) == set(mapping.values())
        return response("".join(tencent(symbol, overrides={32: "-0.58"}) for symbol in mapping.values())
                        + tencent("sh000001"))
    get = http(handler)
    indices = client.fetch_index_prices(list(mapping) + ["100.UNKNOWN", "9.000001"])
    assert set(indices) == set(mapping)
    assert all(row.change_pct == -0.58 for row in indices.values())
    assert all(key == row.secid for key, row in indices.items())
    for secid, row in indices.items():
        expected = datetime(2026, 9, 10, 4, 14, 36) if mapping[secid].startswith("us") else datetime(2026, 9, 9, 16, 14, 36)
        assert row.quote_time == expected and row.quote_time.tzinfo is None
        assert math.isfinite(row.change_pct)
    assert get.call_count == 1


@pytest.mark.parametrize("timestamp,expected", [
    ("2026-09-09 16:14:36", datetime(2026, 9, 10, 4, 14, 36)),  # EDT: UTC-4 -> UTC+8.
    ("2026-01-09 16:14:36", datetime(2026, 1, 10, 5, 14, 36)),  # EST: UTC-5 -> UTC+8.
    ("2026-03-06 16:00:00", datetime(2026, 3, 7, 5)),
    ("2026-03-09 16:00:00", datetime(2026, 3, 10, 4)),
    ("2026-10-30 16:00:00", datetime(2026, 10, 31, 4)),
    ("2026-11-02 16:00:00", datetime(2026, 11, 3, 5)),
    ("2024-02-29 09:30:00", datetime(2024, 2, 29, 22, 30)),
])
def test_us_source_time_converts_dst_and_date_rollover(client, http, timestamp, expected):
    http(response(tencent("usNDX", overrides={30: timestamp})))
    quote = client.fetch_index_prices(["100.NDX"])["100.NDX"]
    assert quote.quote_time == expected
    assert quote.quote_time.tzinfo is None


@pytest.mark.parametrize("provider,symbol,payload,expected", [
    ("sina", "sh600519", sina("sh600519", overrides={30: "2024-02-29", 31: "15:00:03"}),
     datetime(2024, 2, 29, 15, 0, 3)),
    ("tencent", "sh600519", tencent("sh600519", overrides={30: "20000229150003"}),
     datetime(2000, 2, 29, 15, 0, 3)),
    ("tencent", "hk00700", tencent("hk00700", overrides={30: "2024/02/29 16:14:36"}),
     datetime(2024, 2, 29, 16, 14, 36)),
    ("tencent", "usNDX", tencent("usNDX", overrides={30: "2024-02-29 16:14:36"}),
     datetime(2024, 3, 1, 5, 14, 36)),
])
def test_source_preserves_history_without_consulting_wall_clock(
        client, http, monkeypatch, provider, symbol, payload, expected):
    class NoReceiveTime(datetime):
        @classmethod
        def now(cls, tz=None):
            raise AssertionError("Source parsing must not replace/filter time using the receive clock")

    monkeypatch.setattr(sources, "datetime", NoReceiveTime)
    http(response(payload))
    quote = client._fetch_quote_batches({symbol}, provider)[symbol]
    assert quote.quote_time == expected and quote.quote_time.tzinfo is None


@pytest.mark.parametrize("symbol,timestamp", [
    ("sh000300", "2026090916143"), ("sh000300", "202609091614360"),
    ("sh000300", "2026-09-09 16:14:36"), ("sh000300", "20260229161436"),
    ("sh000300", "21000229161436"), ("sh000300", "20260431161436"),
    ("sh000300", "20261309161436"), ("sh000300", "20260900240000"),
    ("sh000300", "20260909240000"), ("sh000300", "20260909166036"),
    ("sh000300", "20260909161460"), ("sh000300", "00000909161436"),
    ("bj920002", "2026/09/09 16:14:36"),
    ("hkHSI", "20260909161436"), ("hkHSI", "2026-09-09 16:14:36"),
    ("hkHSI", "2026/9/09 16:14:36"), ("hkHSI", "2026/02/29 16:14:36"),
    ("hkHSI", "2026/09/09 24:14:36"), ("hkHSI", "2026/09/09 16:60:36"),
    ("hkHSI", "2026/09/09 16:14:60"),
    ("usNDX", "20260909161436"), ("usNDX", "2026/09/09 16:14:36"),
    ("usNDX", "2026-09-09T16:14:36"), ("usNDX", "2026-09-09 16:14:36-04:00"),
    ("usNDX", "2026-9-09 16:14:36"), ("usNDX", "2026-02-29 16:14:36"),
    ("usNDX", "2026-09-09 24:14:36"), ("usNDX", "2026-09-09 16:60:36"),
    ("usNDX", "2026-09-09 16:14:60"),
    ("usNDX", "2026-03-08 02:30:00"),  # Nonexistent spring-forward local time.
    ("usNDX", "2026-11-01 01:30:00"),  # Ambiguous fall-back local time; no offset supplied.
])
def test_tencent_invalid_timestamp_drops_only_bad_quote(client, http, symbol, timestamp):
    http(response(tencent(symbol, overrides={30: timestamp}) + tencent("sz399006")))
    quotes = client._fetch_quote_batches({symbol, "sz399006"}, "tencent")
    assert set(quotes) == {"sz399006"}
    assert quotes["sz399006"].quote_time == datetime(2026, 9, 9, 16, 14, 36)


@pytest.mark.parametrize("symbol", ["sh000300", "bj920002", "hkHSI", "usNDX"])
@pytest.mark.parametrize("width", [6, 30, 31, 32])
def test_tencent_truncated_full_quotes_are_rejected(client, http, symbol, width):
    parts = tencent(symbol).split('"')[1].split("~")
    http(response(f'v_{symbol}="' + "~".join(parts[:width]) + '";'))
    with pytest.raises(sources.DataSourceError):
        client._fetch_quote_batches({symbol}, "tencent")


@pytest.mark.parametrize("symbol", ["sh000300", "bj920002", "hkHSI", "usNDX"])
@pytest.mark.parametrize("timestamp", ["", "--", "NaN", "Infinity", "20260909161436.0"])
def test_tencent_missing_or_numeric_timestamp_is_not_a_quote(client, http, symbol, timestamp):
    http(response(tencent(symbol, overrides={30: timestamp})))
    with pytest.raises(sources.DataSourceError):
        client._fetch_quote_batches({symbol}, "tencent")


@pytest.mark.parametrize("secid,symbol", [("1.000300", "sh000300"), ("100.HSI", "hkHSI"),
                                         ("100.NDX", "usNDX")])
@pytest.mark.parametrize("index", [3, 4, 31, 32])
@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_all_tencent_index_numeric_fields_must_be_finite(client, http, secid, symbol, index, value):
    http(response(tencent(symbol, overrides={index: value}) + tencent("sz399006")))
    assert set(client.fetch_index_prices([secid, "0.399006"])) == {"0.399006"}


def test_missing_us_timezone_data_preserves_other_quotes(client, http, monkeypatch, caplog):
    monkeypatch.setattr(sources, "ZoneInfo", Mock(side_effect=sources.ZoneInfoNotFoundError("missing")))
    http(response(tencent("usNDX") + tencent("hkHSI")))
    assert set(client.fetch_index_prices(["100.NDX", "100.HSI"])) == {"100.HSI"}
    assert "tzdata" in caplog.text


def test_unavailable_sp500_is_not_fabricated(client, http):
    http(response(tencent("usNDX")))
    assert set(client.fetch_index_prices(["100.NDX", "100.SPX"])) == {"100.NDX"}


@pytest.mark.parametrize("payload", ['v_pv_none_match="1";',
    'v_hkHSI="1~恒生指数~HSI~25274~-42~-0.17";',
    tencent("hkHSI", overrides={3: "0", 4: "0", 32: "0"})])
def test_short_or_empty_index_quotes_are_errors(client, http, payload):
    http(response(payload))
    with pytest.raises(sources.DataSourceError):
        client.fetch_index_prices(["100.HSI"])


def test_tencent_batch_failure_preserves_other_index_batches(client, http):
    secids = [f"1.{i:06}" for i in range(1, 162)]
    def handler(url, **kwargs):
        symbols = url.split("=", 1)[1].split(",")
        assert len(symbols) <= 80
        if symbols[0] == "sh000081":
            return response("", 502)
        return response("".join(tencent(symbol) for symbol in symbols))
    get = http(handler)
    quotes = client.fetch_index_prices(secids)
    assert set(quotes) == set(secids[:80] + secids[160:])
    assert get.call_count == 3


def test_empty_or_unsupported_symbols_do_not_request(client, http):
    get = http(response())
    assert client.fetch_stock_prices_batch(set()) == {}
    assert client.fetch_stock_prices_batch({"AAPL", "1234567"}) == {}
    assert client.fetch_index_prices([]) == {}
    assert client.fetch_index_prices(["100.UNKNOWN", "garbage"]) == {}
    get.assert_not_called()


@pytest.mark.parametrize("tracking,expected", [("沪深300指数", "1.000300"),
    ("恒生科技指数", "100.HSTECH"), ("--", None), (None, None), ("unknown", None)])
def test_metadata_is_bounded_and_parsed(client, http, tracking, expected):
    get = http(response(f"<table><tr><th>跟踪标的</th><td>{tracking or '--'}</td></tr></table>"))
    result = client.fetch_fund_tracking_index("110011")
    assert (result.secid if result else None) == expected
    assert get.call_count == 1
    assert "jbgk_110011.html" in get.call_args.args[0]


def test_metadata_failure_is_not_a_non_index_fund(client, http):
    get = http(response("<html>upstream schema changed</html>"))
    with pytest.raises(sources.DataSourceError, match="metadata/110011"):
        client.fetch_fund_tracking_index("110011")
    assert get.call_count == 1


def test_legacy_all_stock_prices_filters_nonfinite(client, monkeypatch):
    rows = [{"代码": "000001", "名称": "平安银行", "最新价": 11.7, "昨收": 11.78, "涨跌幅": -0.68},
            {"代码": "600519", "名称": "贵州茅台", "最新价": float("inf"), "昨收": 1, "涨跌幅": 1}]
    monkeypatch.setattr(sources.ak, "stock_zh_a_spot_em", Mock(return_value=pd.DataFrame(rows)))
    quotes = client.fetch_all_stock_prices()
    assert set(quotes) == {"000001"}
    assert quotes["000001"].quote_time is None


@pytest.mark.parametrize("method,args", [
    ("fetch_fund_holdings", ("../110011", "2026")),
    ("fetch_fund_holdings", ("110011", "2026&code=000001")),
    ("fetch_fund_nav_history", ("110011?other",)),
])
def test_invalid_input_never_reaches_transport(client, http, method, args):
    get = http(response())
    with pytest.raises(ValueError):
        getattr(client, method)(*args)
    get.assert_not_called()


@pytest.mark.parametrize("source_id,method,args,payload", [
    ("fund_catalog", "fetch_fund_list", (), 'var r = [["000001","PY","基金","混合",""]];'),
    ("fund_nav", "fetch_fund_nav_history", ("000001",), nav_js()),
    ("fund_holdings", "fetch_fund_holdings", ("000001", "2026"), holdings_js(holdings_table())),
    ("tracking_index", "fetch_fund_tracking_index", ("000001",), '<table><th>跟踪标的</th><td>沪深300指数</td></table>'),
])
def test_legacy_fund_readers_delegate_to_shared_parse_and_normalize(client, http, monkeypatch, source_id, method, args, payload):
    from app.crawler.adapters import EastmoneyAdapter
    events = []
    parse, normalize = EastmoneyAdapter.parse, EastmoneyAdapter.normalize
    def record_parse(self, body):
        events.append(("parse", self.source_id))
        return parse(self, body)
    def record_normalize(self, rows):
        events.append(("normalize", self.source_id))
        return normalize(self, rows)
    monkeypatch.setattr(EastmoneyAdapter, "parse", record_parse)
    monkeypatch.setattr(EastmoneyAdapter, "normalize", record_normalize)
    http(response(payload))
    getattr(client, method)(*args)
    assert events == [("parse", source_id), ("normalize", source_id)]


def test_shared_catalog_normalization_preserves_legacy_order(client, http):
    http(response('var otherName = [["110011","PY","first","混合", ""],["000001","PY","second",null, ""]];'))
    rows = client.fetch_fund_list()
    assert [row.code for row in rows] == ["110011", "000001"]
    assert rows[1].fund_type is None


def test_shared_nav_allows_explicit_missing_cumulative_value(client, http):
    http(response(nav_js(cumulative=[[SEPT_9, "--"]])))
    assert client.fetch_fund_nav_history("000001")[0].cumulative_nav is None


def test_shared_holdings_rejects_a_missing_wrapper(client, http):
    http(response('content:"";'))
    with pytest.raises(sources.DataSourceError, match="holdings"):
        client.fetch_fund_holdings("000001", "2026")
