"""Actual pipeline/storage exercised through MockTransport, with no live network."""

from copy import deepcopy
from datetime import datetime, timezone
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from app.crawler.adapters import HttpFetcher
from app.models import crawler as models
from scripts import check_sources
from tests.test_crawler_pipeline import env, NOW, NoWaitLimiter
from tests.test_fundgz_source import jsonp
from tests.test_index_quote_source import quote_body
from tests.test_sources import holdings_js, holdings_table, nav_js


def tracking_html(code, name):
    return f"<title>测试基金({code})基本概况</title><table><th>跟踪标的</th><td>{name}</td></table>".encode()


def nav_body(code, *dates):
    stamps = [int(datetime.fromisoformat(value).replace(tzinfo=check_sources.CHINA).timestamp() * 1000)
              for value in (dates or ("2026-09-18",))]
    return nav_js([{"x":stamp, "y":1.2} for stamp in stamps], [], fund_code=code).encode()


def transport_payload(request, *, missing_estimate=None, mismatch_code=None, blocked=None, stale=False):
    path = request.url.path
    code = "005918" if "005918" in str(request.url) else "003095"
    if request.url.host == "qt.gtimg.cn":
        return httpx.Response(200, content=quote_body(), headers={"content-type": "text/plain; charset=GBK"})
    if "fundgz" in request.url.host:
        if code == blocked:
            return httpx.Response(403, content=b"access denied")
        if code == missing_estimate:
            return httpx.Response(200, content=b"jsonpgz();")
        body = jsonp(code=mismatch_code or code, gztime="2026-09-18 15:00" if stale else "2026-09-21 10:30")
    elif "pingzhongdata" in path:
        # The previous trading day, with synthetic values and response identity.
        body = nav_body(code)
    elif "jbgk_" in path:
        name = "沪深300指数" if code == "005918" else "无跟踪标的"
        body = tracking_html(code, name)
    else:
        if request.headers.get("referer") != "https://fundf10.eastmoney.com/":
            return httpx.Response(200, content=b"<html>404</html>")
        body = holdings_js(holdings_table(), fund_code=code).encode()
    return httpx.Response(200, content=body, headers={"content-type": "application/javascript", "set-cookie": "private"})


async def test_default_canary_records_provenance_and_honest_fallback(env):
    calls, emitted, delays = [], [], []
    def handler(request):
        calls.append(request.url)
        return transport_payload(request, missing_estimate="003095")
    async def sleep(seconds):
        delays.append(seconds)
    pipeline, _ = env.pipeline([])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pipeline.fetcher = HttpFetcher(client)
        report = await check_sources.run_canaries(pipeline, schedule_slot="canary", sleep=sleep, emit=emitted.append)
    assert report["codes"] == ["005918", "003095"] and len(calls) == len(report["steps"]) == 9
    assert delays == [2] * 8
    assert report["canaries"][0]["contract_status"] == "pass"
    assert report["canaries"][0]["observed_state"] == "normal"
    fallback = report["canaries"][1]
    assert fallback["contract_status"] == "pass" and fallback["observed_state"] == "degraded"
    assert fallback["normal_estimate"]["estimated_nav"] is None
    assert [entry["stage"] for entry in fallback["fallback_chain"]] == ["JSONP", "tracking", "holdings"]
    assert fallback["fallback_chain"][0]["status"] == "fail"
    assert "parse" in fallback["degradation_reasons"] and "no_tracking_index_disclosed" in fallback["degradation_reasons"]
    assert fallback["model_estimate"]["status"] == "not_run"
    assert fallback["evidence_complete"] and not fallback["contract_failures"]
    assert report["status"] == "pass" and report["exit_code"] == 0
    for step in report["steps"]:
        assert all(step[field] for field in ("run_id", "observation_id", "artifact_hash", "parser_version", "schema_version", "captured_at"))
        assert "as_of" in step and "quality" in step and "degradation_reasons" in step
        observation = await env.repo.get_observation(step["observation_id"])
        assert observation.canonical_target == step["canonical_target"]
        assert "set-cookie" not in observation.headers
        assert env.store.read(step["artifact_hash"])
    assert await env.count(models.CrawlRun) == await env.count(models.ArtifactObservation) == 9


async def test_404_html_retained_index_proxy_normal_and_holdings_only_degraded(env):
    html = b"<html><h1>404 Not Found</h1></html>"
    def handler(request):
        if "fundgz" in request.url.host:
            return httpx.Response(200, content=html, headers={"content-type": "text/html"})
        return transport_payload(request)
    pipeline, _ = env.pipeline([])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pipeline.fetcher = HttpFetcher(client)
        report = await check_sources.run_canaries(pipeline, schedule_slot="observed-404", sleep=AsyncMock())
    normal, degraded = report["canaries"]
    assert report["exit_code"] == 0 and normal["observed_state"] == "normal" and degraded["observed_state"] == "degraded"
    model = normal["model_estimate"]
    assert model["status"] == "pass" and model["method"] == "tracking_index_proxy"
    assert model["coverage_pct"] == 100 and "not_holdings_coverage" in model["quality_flags"]
    assert model["estimated_nav"] == round(model["base_nav"] * 1.03, 4)
    assert model["input_run_ids"] == [step["run_id"] for step in report["steps"]
                                       if step["fund_code"] == "005918" and step["source_id"] in {"fund_nav", "tracking_index", "index_quote"}]
    assert degraded["model_estimate"]["status"] == degraded["holdings_model"]["status"] == "not_run"
    assert "parse" in normal["degradation_reasons"] and "parse" in degraded["degradation_reasons"]
    for step in report["steps"]:
        if step["source_id"] == "fundgz":
            assert step["http_status"] == 200 and step["status"] == "fail"
            assert env.store.read(step["artifact_hash"]) == html


@pytest.mark.parametrize("failure", ["quote_404", "quote_wrong_code", "quote_previous_day", "unknown_index", "overseas_index", "same_day_nav_only"])
async def test_index_proxy_refuses_missing_identity_time_mapping_or_previous_nav(env, failure):
    def handler(request):
        if "fundgz" in request.url.host:
            return httpx.Response(200, content=b"<html>404</html>")
        if request.url.host == "qt.gtimg.cn":
            if failure == "quote_404":
                return httpx.Response(200, content=b"<html>404</html>")
            if failure == "quote_wrong_code":
                return httpx.Response(200, content=quote_body(symbol="sh000905", code="000905"))
            if failure == "quote_previous_day":
                return httpx.Response(200, content=quote_body(stamp="20260920150000"))
        if "jbgk_" in request.url.path and failure in {"unknown_index", "overseas_index"}:
            name = "无法识别指数" if failure == "unknown_index" else "恒生指数"
            return httpx.Response(200, content=tracking_html("005918", name))
        if "pingzhongdata" in request.url.path and failure == "same_day_nav_only":
            return httpx.Response(200, content=nav_body("005918", "2026-09-21"))
        return transport_payload(request)
    pipeline, _ = env.pipeline([])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pipeline.fetcher = HttpFetcher(client)
        report = await check_sources.run_canaries(pipeline, ["005918"], schedule_slot=failure, sleep=AsyncMock())
    canary = report["canaries"][0]
    assert report["exit_code"] == 1 and canary["contract_status"] == "fail" and canary["observed_state"] == "degraded"
    assert canary["model_estimate"]["status"] == "not_run" and canary["normal_estimate"]["estimated_nav"] is None
    if failure in {"unknown_index", "overseas_index"}:
        assert not any(step["source_id"] == "index_quote" for step in report["steps"])
        assert canary["index_resolution"]["status"] == "not_run"


@pytest.mark.parametrize("missing", ["nav", "fallback", "observation", "provenance", "reason"])
async def test_degraded_contract_rejects_missing_inputs_or_evidence(env, monkeypatch, missing):
    original = check_sources.step_evidence
    def evidence(code, source_id, result):
        step = deepcopy(original(code, source_id, result))
        if missing == "observation" and source_id == "fund_holdings":
            step["observation_id"] = None
        if missing == "provenance" and source_id == "fund_nav":
            step["field_provenance"] = {}
        if missing == "reason" and source_id == "fundgz":
            step["degradation_reasons"] = []
        return step
    monkeypatch.setattr(check_sources, "step_evidence", evidence)
    def handler(request):
        if missing == "nav" and "pingzhongdata" in request.url.path:
            return httpx.Response(403, content=b"access denied")
        if missing == "fallback" and "FundArchivesDatas" in request.url.path:
            return httpx.Response(200, content=holdings_js("", fund_code="003095").encode())
        return transport_payload(request, missing_estimate="003095")
    pipeline, _ = env.pipeline([])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pipeline.fetcher = HttpFetcher(client)
        report = await check_sources.run_canaries(pipeline, ["003095"], schedule_slot=missing, sleep=AsyncMock())
    result = report["canaries"][0]
    assert result["contract_status"] == "fail" and report["exit_code"] == 1
    if missing in {"observation", "provenance", "reason"}:
        assert result["observed_state"] == "degraded" and not result["evidence_complete"]
        assert "incomplete_evidence" in result["contract_failures"]
    else:
        assert result["observed_state"] == "unavailable"


async def test_normal_estimate_still_requires_published_nav_evidence(env):
    def handler(request):
        if "pingzhongdata" in request.url.path:
            return httpx.Response(403, content=b"access denied")
        return transport_payload(request)
    pipeline, _ = env.pipeline([])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pipeline.fetcher = HttpFetcher(client)
        report = await check_sources.run_canaries(pipeline, ["005918"], schedule_slot="missing-nav", sleep=AsyncMock())
    result = report["canaries"][0]
    assert result["observed_state"] == "normal" and result["contract_status"] == "fail"
    assert "published_nav_unavailable" in result["contract_failures"] and report["exit_code"] == 1


async def test_degraded_contract_accepts_tracking_input_without_holdings(env):
    def handler(request):
        if request.url.host == "qt.gtimg.cn":
            return httpx.Response(200, content=b"<html>404</html>")
        if "jbgk_" in request.url.path:
            return httpx.Response(200, content=tracking_html("003095", "沪深300指数"))
        if "FundArchivesDatas" in request.url.path:
            return httpx.Response(200, content=holdings_js("", fund_code="003095").encode())
        return transport_payload(request, missing_estimate="003095")
    pipeline, _ = env.pipeline([])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pipeline.fetcher = HttpFetcher(client)
        report = await check_sources.run_canaries(pipeline, ["003095"], schedule_slot="tracking-only", sleep=AsyncMock())
    result = report["canaries"][0]
    assert result["contract_status"] == "pass" and result["observed_state"] == "degraded"
    assert result["fallback_inputs_available"] and result["model_estimate"]["status"] == "not_run"
    assert result["fallback_chain"][-1]["record_count"] == 0 and report["exit_code"] == 0


async def test_canary_success_is_schema_and_freshness_based_without_fixed_values(env):
    pipeline, _ = env.pipeline([])
    def handler(request):
        response = transport_payload(request)
        if "fundgz" in request.url.host:
            response = httpx.Response(200, content=jsonp(gsz="99.8765", dwjz="101.2345", gszzl="-1.34"))
        return response
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pipeline.fetcher = HttpFetcher(client)
        report = await check_sources.run_canaries(pipeline, ["005918"], schedule_slot="different-values", sleep=AsyncMock())
    assert report["status"] == "pass" and report["exit_code"] == 0
    assert report["canaries"][0]["normal_estimate"]["estimated_nav"] == report["steps"][0]["sample"]["estimated_nav"]
    assert report["canaries"][0]["model_estimate"]["status"] == "not_run"


@pytest.mark.parametrize("kind,expected", [("mismatch", "quality:target_binding"), ("stale", "quality:freshness"),
                                         ("blocked", "auth"), ("previous-day", "estimate_not_from_capture_day")])
async def test_canary_does_not_hide_identity_staleness_or_access_failures(env, kind, expected):
    calls = []
    def handler(request):
        calls.append(str(request.url))
        if kind == "previous-day" and "fundgz" in request.url.host:
            return httpx.Response(200, content=jsonp(gztime="2026-09-20 15:00"))
        return transport_payload(request, mismatch_code="003095" if kind == "mismatch" else None,
                                 blocked="005918" if kind == "blocked" else None, stale=kind == "stale")
    pipeline, _ = env.pipeline([])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pipeline.fetcher = HttpFetcher(client)
        report = await check_sources.run_canaries(pipeline, ["005918"], schedule_slot=kind, sleep=AsyncMock())
    first = report["steps"][0]
    assert first["status"] != "pass" and expected in first["degradation_reasons"]
    assert report["canaries"][0]["status"] == "pass" and report["exit_code"] == 0
    assert report["canaries"][0]["observed_state"] == "normal"
    assert report["canaries"][0]["normal_estimate"]["method"] == "tracking_index_proxy"
    assert len([url for url in calls if "fundgz" in url]) == 1
    assert report["canaries"][0]["model_estimate"]["status"] == "pass"


def test_canary_cli_requires_live_before_creating_evidence(tmp_path, monkeypatch):
    run = AsyncMock()
    monkeypatch.setattr(check_sources, "run_live", run)
    output = tmp_path / "must-not-exist"
    with pytest.raises(SystemExit) as error:
        check_sources.main(["--output-dir", str(output)])
    assert error.value.code == 2 and not output.exists()
    run.assert_not_called()


@pytest.mark.parametrize("code", ["005918", "003095"])
@pytest.mark.parametrize("dates,reason", [
    (("2026-09-09",), "previous_trading_day_nav_unavailable"),
    (("2026-09-17",), "previous_trading_day_nav_unavailable"),
    (("2026-09-18", "2026-09-21"), "official_nav_already_published_for_quote_day"),
])
async def test_proxy_does_not_use_older_nav_or_ignore_new_official_nav(env, code, dates, reason):
    def handler(request):
        if "fundgz" in request.url.host:
            return httpx.Response(200, content=b"jsonpgz();")
        if "pingzhongdata" in request.url.path:
            return httpx.Response(200, content=nav_body(code, *dates))
        if "jbgk_" in request.url.path:
            return httpx.Response(200, content=tracking_html(code, "沪深300指数"))
        return transport_payload(request)
    pipeline, _ = env.pipeline([])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pipeline.fetcher = HttpFetcher(client)
        report = await check_sources.run_canaries(pipeline, [code], schedule_slot=reason, sleep=AsyncMock())
    canary = report["canaries"][0]
    assert next(step for step in report["steps"] if step["source_id"] == "fund_nav")["status"] == "pass"
    assert canary["observed_state"] == "degraded"
    assert canary["normal_estimate"]["status"] == "fail" and canary["normal_estimate"]["estimated_nav"] is None
    assert canary["model_estimate"]["reason"] == reason
    assert canary["model_estimate"]["expected_base_nav_date"] == "2026-09-18"
    assert report["exit_code"] == (1 if code == "005918" else 0)


@pytest.mark.parametrize("quote_day,base_day", [("2026-09-21", "2026-09-18"),
                                               ("2026-09-28", "2026-09-24")])
async def test_proxy_uses_market_calendar_across_weekend_and_holiday(env, quote_day, base_day):
    env.now[0] = datetime.fromisoformat(quote_day).replace(hour=3, tzinfo=timezone.utc)
    def handler(request):
        if "fundgz" in request.url.host:
            return httpx.Response(200, content=b"jsonpgz();")
        if "pingzhongdata" in request.url.path:
            return httpx.Response(200, content=nav_body("005918", base_day))
        if request.url.host == "qt.gtimg.cn":
            return httpx.Response(200, content=quote_body(stamp=quote_day.replace("-", "") + "103000"))
        return transport_payload(request)
    pipeline, _ = env.pipeline([])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pipeline.fetcher = HttpFetcher(client)
        report = await check_sources.run_canaries(pipeline, ["005918"], schedule_slot=quote_day, sleep=AsyncMock())
    model = report["canaries"][0]["model_estimate"]
    assert report["exit_code"] == 0 and model["status"] == "pass"
    assert model["base_nav_date"] == model["expected_base_nav_date"] == base_day


@pytest.mark.parametrize("exit_code", [0, 1])
def test_canary_cli_accepts_custom_codes_and_propagates_contract_result(tmp_path, monkeypatch, exit_code):
    run = AsyncMock(return_value={"exit_code": exit_code})
    monkeypatch.setattr(check_sources, "run_live", run)
    assert check_sources.main(["--live", "--codes", "003095", "--output-dir", str(tmp_path), "--schedule-slot", "manual"]) == exit_code
    run.assert_awaited_once_with(["003095"], tmp_path, 2.0, "manual")


@pytest.mark.parametrize("extra", [["--codes", "../../x"], ["--interval", "0"], ["--interval", "nan"]])
def test_canary_cli_rejects_bad_codes_and_unsafe_frequency(extra, monkeypatch):
    run = AsyncMock()
    monkeypatch.setattr(check_sources, "run_live", run)
    with pytest.raises(SystemExit):
        check_sources.main(["--live", *extra])
    run.assert_not_called()


@pytest.mark.parametrize("code", ["005918", "003095"])
async def test_live_entry_persists_isolated_evidence_with_offline_transport(tmp_path, monkeypatch, capsys, code):
    pipeline_class, runner = check_sources.CrawlerPipeline, check_sources.run_canaries
    async def no_wait_runner(*args, **kwargs):
        return await runner(*args, **kwargs, sleep=AsyncMock())
    monkeypatch.setattr(check_sources, "run_canaries", no_wait_runner)
    monkeypatch.setattr(check_sources, "CrawlerPipeline", lambda fetcher, repo, store: pipeline_class(
        fetcher, repo, store, clock=lambda: NOW, limiter_factory=lambda _: NoWaitLimiter()))
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport_payload)) as client:
        monkeypatch.setattr(check_sources, "HttpFetcher", lambda: HttpFetcher(client))
        report = await check_sources.run_live([code], tmp_path / "canary-evidence", 2, "offline-entry")
    assert report["status"] == "pass"
    assert report["canaries"][0]["contract_status"] == "pass" and report["canaries"][0]["observed_state"] == "normal"
    root = tmp_path / "canary-evidence"
    assert (root / "canary.sqlite3").is_file()
    saved = json.loads(next(root.glob("report-*.json")).read_text(encoding="utf-8"))
    count = 5 if code == "005918" else 4
    assert saved["schedule_slot"] == "offline-entry" and len(saved["steps"]) == count
    assert len(list((root / "artifacts").rglob("*.bin"))) == count
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [line["event"] for line in lines] == ["step"] * count + ["canary", "summary"]
    assert lines[-1]["report_path"] == report["report_path"]
