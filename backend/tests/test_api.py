import asyncio
import json
import threading
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.api import funds, websocket
from app.models.fund import EstimationSnapshot, Fund, FundNAVHistory, UserPosition
from app.schemas.fund import FundSearchResult
from app.services.akshare_client import (
    FundBasicInfo, HoldingRecord, IndexInfo, NAVRecord, StockPrice, akshare_client,
)
from app.services.estimation_engine import (
    FundEstimation, StockContributionData, estimation_engine,
)
from app.services.holdings_service import holdings_service
from app.services.nav_service import nav_service
from app.services.price_service import price_service
from app.utils import market_calendar


ROOT = "/api/v1"


def tracked(code="110011", *, active=True, **kwargs):
    return Fund(code=code, name=f"测试基金{code}", fund_type="混合型", is_active=active, **kwargs)


def estimate(code="110011", **kwargs):
    values = dict(
        fund_code=code, base_nav=1.0, estimated_nav=1.02,
        estimated_change_pct=2.0, disclosed_stock_weight=10.0,
        holdings_quarter="2026Q2",
        stock_contributions=[StockContributionData("600000", "测试股票", 10, 2, 0.2)],
    )
    values.update(kwargs)
    return FundEstimation(**values)


def holding():
    return HoldingRecord("600000", "测试股票", 10.0, None, None, "2026Q2")


def seed_nav_dates(*codes):
    # Manual estimates carry their own base value, but must still satisfy the
    # real publication/date guard. Do not create NAV values for unrelated funds.
    previous = market_calendar.previous_trading_date()
    for code in codes:
        nav_service._base_dates[code] = previous
        nav_service._published_dates[code] = previous


def test_real_app_lifespan_health_and_empty_responses(api):
    api.init_db.assert_awaited_once()
    api.start_scheduler.assert_called_once()
    assert api.client.get("/health").json() == {"status": "ok"}
    for path in ("/funds", "/estimation"):
        response = api.client.get(ROOT + path)
        assert response.status_code == 200
        assert response.json() == []
    status = api.client.get(ROOT + "/estimation/status")
    assert status.status_code == 200
    assert status.json() == {
        "market_open": False, "tracked_fund_count": 0,
        "last_price_refresh": None, "unique_stocks_count": 0,
    }
    assert api.client.get(ROOT + "/portfolio").json() == {
        "positions": [], "total_cost": 0, "total_value": None,
        "total_profit_loss": None, "total_profit_loss_pct": None,
    }


def test_fund_crud_reactivation_and_nullable_list(api):
    response = api.client.post(ROOT + "/funds", json={"code": "110011"})
    assert response.status_code == 200  # Preserve the existing creation contract.
    assert response.json()["is_active"] is True
    assert api.client.post(ROOT + "/funds", json={"code": "110011"}).status_code == 400
    item = api.client.get(ROOT + "/funds").json()[0]
    assert item["code"] == "110011"
    for key in ("base_nav", "estimated_nav", "estimated_change_pct", "updated_at"):
        assert item[key] is None
    assert api.client.get(ROOT + "/estimation/110011").status_code == 404
    response = api.client.delete(ROOT + "/funds/110011")
    assert response.status_code == 200 and response.json() == {"ok": True}
    assert api.client.get(ROOT + "/funds").json() == []
    assert api.client.delete(ROOT + "/funds/110011").status_code == 404

    async def assert_soft_delete():
        async with api.sessions() as db:
            row = await db.get(Fund, "110011")
            assert row is not None and not row.is_active
    api.call(assert_soft_delete)
    api.catalog.side_effect = RuntimeError("offline")
    assert api.client.post(ROOT + "/funds", json={"code": "110011"}).status_code == 200
    assert api.catalog.call_count == 1  # Known inactive funds need no upstream lookup.


def test_search_normalization_limit_and_real_no_match(api):
    assert api.client.get(ROOT + "/funds/search", params={"q": "  华夏  "}).json()[0]["code"] == "000001"
    assert len(api.client.get(ROOT + "/funds/search", params={"q": "a"}).json()) == 3
    response = api.client.get(ROOT + "/funds/search", params={"q": "不存在"})
    assert response.status_code == 200 and response.json() == []
    assert api.catalog.call_count == 1
    funds._fund_list_cache_time = api.clock.now - timedelta(hours=2)
    api.catalog.return_value = [FundBasicInfo(f"{i:06d}", f"测试{i}") for i in range(25)]
    assert len(api.client.get(ROOT + "/funds/search", params={"q": "测试"}).json()) == 20


@pytest.mark.parametrize("query", [None, "", "  \t\n", "x" * 101])
def test_invalid_search_does_not_fetch_or_cache(api, query):
    response = api.client.get(ROOT + "/funds/search", params={} if query is None else {"q": query})
    assert response.status_code == 422
    api.catalog.assert_not_called()
    assert funds._fund_list_cache is None


def test_add_and_search_use_the_same_cache_ttl(api):
    assert api.client.get(ROOT + "/funds/search", params={"q": "110011"}).status_code == 200
    assert api.client.post(ROOT + "/funds", json={"code": "110011"}).status_code == 200
    assert api.catalog.call_count == 1
    funds._fund_list_cache_time = api.clock.now - timedelta(hours=2)
    api.catalog.return_value = [FundBasicInfo("000001", "已刷新名称")]
    response = api.client.post(ROOT + "/funds", json={"code": "000001"})
    assert response.status_code == 200 and response.json()["name"] == "已刷新名称"
    assert api.catalog.call_count == 2
    assert api.client.get(ROOT + "/funds/search", params={"q": "已刷新"}).json()[0]["code"] == "000001"
    assert api.catalog.call_count == 2


def test_concurrent_searches_share_one_successful_refresh(api):
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as client:
            responses = await asyncio.gather(*(
                client.get(ROOT + "/funds/search", params={"q": code})
                for code in ("110011", "000001", "161725")
            ))
            assert all(response.status_code == 200 and len(response.json()) == 1 for response in responses)
    api.call(scenario)
    api.catalog.assert_called_once()


@pytest.mark.parametrize("bad", [
    [], None, [FundBasicInfo("１１００１１", "非法代码")],
    [FundBasicInfo("110011", "  ")], {"unexpected": []}, RuntimeError("upstream down"),
])
@pytest.mark.parametrize("with_cache", [False, True])
def test_upstream_failure_returns_503_without_poisoning_cache(api, bad, with_cache):
    previous = [FundSearchResult(code="110011", name="有效缓存")] if with_cache else None
    timestamp = api.clock.now - timedelta(hours=2) if with_cache else None
    funds._fund_list_cache = previous
    funds._fund_list_cache_time = timestamp
    if isinstance(bad, Exception):
        api.catalog.side_effect = bad
    else:
        api.catalog.return_value = bad
    for response in (
        api.client.get(ROOT + "/funds/search", params={"q": "110011"}),
        api.client.post(ROOT + "/funds", json={"code": "110011"}),
    ):
        assert response.status_code == 503
        assert "detail" in response.json()
        assert funds._fund_list_cache is previous
        assert funds._fund_list_cache_time == timestamp
    assert api.client.get(ROOT + "/funds").json() == []
    api.init_fund.assert_not_awaited()
    api.catalog.side_effect = None
    api.catalog.return_value = [FundBasicInfo("110011", "恢复")]
    response = api.client.get(ROOT + "/funds/search", params={"q": "恢复"})
    assert response.status_code == 200 and len(response.json()) == 1
    assert funds._fund_list_cache is not previous


def test_add_unknown_fund_is_404_only_after_valid_lookup(api):
    response = api.client.post(ROOT + "/funds", json={"code": "999999"})
    assert response.status_code == 404
    assert api.catalog.call_count == 1
    api.init_fund.assert_not_awaited()


@pytest.mark.parametrize("code", ["12345", "1234567", "１１００１１", "١١٠٠١١", "11001a", "110011\n", " 110011"])
def test_ascii_fund_codes_in_create_schemas(api, code):
    assert api.client.post(ROOT + "/funds", json={"code": code}).status_code == 422
    assert api.client.post(ROOT + "/portfolio", json={"fund_code": code, "shares": 1, "avg_cost": 1}).status_code == 422
    api.catalog.assert_not_called()


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "1e309"])
def test_invalid_numeric_fund_code_has_json_safe_validation_error(api, literal):
    response = api.client.post(ROOT + "/funds", content=f'{{"code":{literal}}}',
                               headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "code"]
    api.catalog.assert_not_called()


@pytest.mark.parametrize("method,path,body", [
    ("get", "/funds/１２３４５６/holdings", None),
    ("get", "/funds/abc/nav-history", None),
    ("post", "/funds/abc/refresh-holdings", None),
    ("delete", "/funds/abc", None),
    ("get", "/estimation/abc", None),
    ("get", "/estimation/abc/intraday", None),
    ("put", "/portfolio/abc", {"shares": 1}),
    ("delete", "/portfolio/abc", None),
])
def test_path_codes_are_validated(api, method, path, body):
    assert api.client.request(method, ROOT + path, json=body).status_code == 422


@pytest.mark.parametrize("inactive", [False, True])
@pytest.mark.parametrize("method,path", [
    ("get", "/funds/110011/holdings"),
    ("get", "/funds/110011/nav-history"),
    ("post", "/funds/110011/refresh-holdings"),
    ("get", "/estimation/110011"),
    ("get", "/estimation/110011/intraday"),
    ("delete", "/funds/110011"),
])
def test_missing_or_inactive_fund_is_404_even_with_cached_data(api, inactive, method, path):
    if inactive:
        api.insert(tracked(active=False))
    seed_nav_dates("110011")
    holdings_service.holdings_index["110011"] = [holding()]
    estimation_engine._estimations["110011"] = estimate()
    nav_service._latest_nav["110011"] = 1.0
    assert api.client.request(method, ROOT + path).status_code == 404
    akshare_client.fetch_fund_holdings.assert_not_called()


def test_holdings_history_detail_intraday_status_and_estimation_lists(api):
    now = api.clock.now
    api.insert(
        tracked(), tracked("000001", active=False),
        FundNAVHistory(fund_code="110011", nav_date="2026-09-07", unit_nav=1.0),
        FundNAVHistory(fund_code="110011", nav_date="2026-09-08", unit_nav=1.02,
                       cumulative_nav=1.5, daily_change_pct=2),
        EstimationSnapshot(fund_code="110011", snapshot_time=now.replace(hour=0, minute=1),
                           estimated_nav=1.01, estimated_change_pct=1, base_nav=1),
        EstimationSnapshot(fund_code="110011", snapshot_time=now - timedelta(days=1),
                           estimated_nav=1.0, estimated_change_pct=0, base_nav=1),
    )
    assert api.client.get(ROOT + "/funds/110011/holdings").json() == []
    holdings_service.holdings_index["110011"] = [holding()]
    holding_item = api.client.get(ROOT + "/funds/110011/holdings").json()[0]
    assert holding_item["current_price"] is None and holding_item["contribution"] is None
    price_service._cache["600000"] = StockPrice("600000", "测试股票", 10.2, 10, 2, quote_time=now)
    price_service.last_refresh = now
    holding_item = api.client.get(ROOT + "/funds/110011/holdings").json()[0]
    assert holding_item["current_price"] == 10.2 and holding_item["contribution"] == pytest.approx(0.2)
    history = api.client.get(ROOT + "/funds/110011/nav-history").json()
    assert [h["date"] for h in history] == ["2026-09-07", "2026-09-08"]
    assert history[0]["cumulative_nav"] is None
    assert len(api.client.get(ROOT + "/funds/110011/nav-history?days=1").json()) == 1
    for days in (0, 366, "bad"):
        assert api.client.get(ROOT + f"/funds/110011/nav-history?days={days}").status_code == 422
    seed_nav_dates("110011", "000001")
    estimation_engine._estimations.update({"110011": estimate(), "000001": estimate("000001")})
    detail = api.client.get(ROOT + "/estimation/110011")
    assert detail.status_code == 200
    assert detail.json()["stock_contributions"][0]["contribution"] == 0.2
    assert {key: detail.json()[key] for key in (
        "method", "input_run_ids", "coverage_pct", "quality_flags",
    )} == {
        "method": "holdings_model",
        "input_run_ids": [],
        "coverage_pct": 10.0,
        "quality_flags": ["model_estimate"],
    }
    assert detail.json()["as_of"] is not None
    for path in ("/estimation", "/funds"):
        items = api.client.get(ROOT + path).json()
        assert len(items) == 1 and items[0]["estimated_nav"] == 1.02
        assert items[0]["method"] == "holdings_model"
        assert items[0]["coverage_pct"] == 10.0
    intraday = api.client.get(ROOT + "/estimation/110011/intraday")
    assert intraday.status_code == 200 and len(intraday.json()) == 1
    assert intraday.json()[0]["estimated_nav"] == 1.01
    status = api.client.get(ROOT + "/estimation/status").json()
    assert status["tracked_fund_count"] == 1 and status["unique_stocks_count"] == 1
    assert status["last_price_refresh"] is not None


def test_active_fund_without_history_or_intraday_is_successfully_empty(api):
    api.insert(tracked())
    for path in ("/funds/110011/nav-history", "/estimation/110011/intraday"):
        response = api.client.get(ROOT + path)
        assert response.status_code == 200 and response.json() == []


def test_refresh_holdings_stores_real_records_and_preserves_cache_on_failure(api):
    api.insert(tracked())
    akshare_client.fetch_fund_holdings.return_value = [holding()]
    response = api.client.post(ROOT + "/funds/110011/refresh-holdings")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "count": 1, "quarter": "2026Q2"}
    cached = holdings_service.holdings_index["110011"]
    akshare_client.fetch_fund_holdings.return_value = []
    assert api.client.post(ROOT + "/funds/110011/refresh-holdings").status_code == 503
    assert holdings_service.holdings_index["110011"] is cached
    akshare_client.fetch_fund_holdings.side_effect = RuntimeError("upstream down")
    assert api.client.post(ROOT + "/funds/110011/refresh-holdings").status_code == 503
    assert holdings_service.holdings_index["110011"] is cached


def test_portfolio_crud_upsert_nullable_nav_and_delete_protection(api):
    api.insert(tracked())
    body = {"fund_code": "110011", "shares": 100, "avg_cost": 1.0}
    response = api.client.post(ROOT + "/portfolio", json=body)
    assert response.status_code == 201
    pos = response.json()
    assert pos["cost_value"] == 100
    for key in ("current_nav", "current_value", "profit_loss", "profit_loss_pct"):
        assert pos[key] is None
    blocked = api.client.delete(ROOT + "/funds/110011")
    assert blocked.status_code == 409 and "position" in blocked.json()["detail"]
    assert api.client.get(ROOT + "/funds").json()[0]["is_active"] is True
    assert len(api.client.get(ROOT + "/portfolio").json()["positions"]) == 1
    nav_service._latest_nav["110011"] = 1.2
    body["shares"] = 150
    updated = api.client.post(ROOT + "/portfolio", json=body)
    assert updated.status_code == 201 and updated.json()["id"] == pos["id"]
    assert updated.json()["current_value"] == 180
    updated = api.client.put(ROOT + "/portfolio/110011", json={"shares": 200})
    assert updated.status_code == 200 and updated.json()["avg_cost"] == 1
    updated = api.client.put(ROOT + "/portfolio/110011", json={"avg_cost": 1.1, "shares": None})
    assert updated.status_code == 200 and updated.json()["shares"] == 200
    summary = api.client.get(ROOT + "/portfolio").json()
    assert summary["total_value"] == 240
    assert summary["total_profit_loss"] == pytest.approx(20)
    response = api.client.delete(ROOT + "/portfolio/110011")
    assert response.status_code == 204 and response.content == b""
    assert api.client.delete(ROOT + "/portfolio/110011").status_code == 404
    assert api.client.put(ROOT + "/portfolio/110011", json={"shares": 1}).status_code == 404
    assert api.client.delete(ROOT + "/funds/110011").status_code == 200


@pytest.mark.parametrize("inactive", [False, True])
def test_position_create_requires_active_fund(api, inactive):
    if inactive:
        api.insert(tracked(active=False))
    response = api.client.post(ROOT + "/portfolio", json={"fund_code": "110011", "shares": 1, "avg_cost": 1})
    assert response.status_code == 404


@pytest.mark.parametrize("value", ["Infinity", "-Infinity", "NaN", 0, -1, None])
@pytest.mark.parametrize("field", ["shares", "avg_cost"])
def test_position_rejects_nonfinite_or_nonpositive_create_and_update(api, field, value):
    body = {"fund_code": "110011", "shares": 1, "avg_cost": 1, field: value}
    assert api.client.post(ROOT + "/portfolio", json=body).status_code == 422
    assert api.client.put(ROOT + "/portfolio/110011", json={field: value}).status_code == 422


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity", "1e309"])
@pytest.mark.parametrize("field", ["shares", "avg_cost"])
def test_raw_nonfinite_numbers_return_serializable_422_not_500(api, literal, field):
    other = "avg_cost" if field == "shares" else "shares"
    body = f'{{"fund_code":"110011","{other}":1,"{field}":{literal}}}'
    for method, path, content in (
        ("post", "/portfolio", body),
        ("put", "/portfolio/110011", f'{{"{field}":{literal}}}'),
    ):
        response = api.client.request(method, ROOT + path, content=content,
                                      headers={"Content-Type": "application/json"})
        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["body", field]
        assert "input" not in response.json()["detail"][0]


@pytest.mark.parametrize("body", [{}, {"shares": None, "avg_cost": None}, {"unknown": 1}, {"shares": 1, "typo": 2}])
def test_position_update_requires_an_effective_known_field(api, body):
    assert api.client.put(ROOT + "/portfolio/110011", json=body).status_code == 422


def test_portfolio_partial_valuation_never_reports_a_false_total_loss(api):
    api.insert(
        tracked(), tracked("000001"),
        UserPosition(fund_code="110011", shares=100, avg_cost=1),
        UserPosition(fund_code="000001", shares=1000, avg_cost=2),
    )
    seed_nav_dates("110011")
    estimation_engine._estimations["110011"] = estimate()
    summary = api.client.get(ROOT + "/portfolio").json()
    assert summary["total_cost"] == 2100
    assert next(p for p in summary["positions"] if p["fund_code"] == "110011")["current_value"] == 102
    for key in ("total_value", "total_profit_loss", "total_profit_loss_pct"):
        assert summary[key] is None
    nav_service._latest_nav["000001"] = 2.1
    summary = api.client.get(ROOT + "/portfolio").json()
    assert summary["total_value"] == 2202
    assert summary["total_profit_loss"] == 102
    assert summary["total_profit_loss_pct"] == pytest.approx(102 / 2100 * 100)


@pytest.mark.parametrize("nav", [None, float("nan"), float("inf"), -1, 0])
def test_invalid_nav_is_unvalued_not_serialized_as_nonfinite(api, nav):
    api.insert(tracked(), UserPosition(fund_code="110011", shares=1, avg_cost=1))
    seed_nav_dates("110011")
    nav_service._latest_nav["110011"] = nav
    estimation_engine._estimations["110011"] = estimate(estimated_nav=nav)
    response = api.client.get(ROOT + "/portfolio")
    assert response.status_code == 200 and response.json()["total_value"] is None


def test_initializer_metadata_holdings_and_price_failures_do_not_block_nav_or_estimate(api, monkeypatch):
    api.insert(tracked())
    akshare_client.fetch_fund_tracking_index.side_effect = RuntimeError("metadata failed")
    monkeypatch.setattr(estimation_engine, "auto_detect_industry", Mock(side_effect=RuntimeError("fallback failed")))
    failed_holdings = AsyncMock(side_effect=RuntimeError("holdings failed"))
    monkeypatch.setattr(holdings_service, "refresh_holdings", failed_holdings)
    holdings_service.holdings_index["110011"] = [holding()]
    estimation_engine._index_funds["110011"] = ("1.000300", "沪深300")
    akshare_client.fetch_fund_nav_history.return_value = [NAVRecord("2026-09-09", 1.25)]
    stock_refresh = AsyncMock(side_effect=RuntimeError("prices failed"))
    index_refresh = AsyncMock()
    estimate_all = Mock()
    monkeypatch.setattr(price_service, "refresh_prices", stock_refresh)
    monkeypatch.setattr(price_service, "refresh_index_prices", index_refresh)
    monkeypatch.setattr(estimation_engine, "estimate_all", estimate_all)
    api.call(api.real_init, "110011")
    failed_holdings.assert_awaited_once()
    assert nav_service.get_previous_nav("110011") == 1.25
    stock_refresh.assert_awaited_once()
    index_refresh.assert_awaited_once()
    estimate_all.assert_called_once()
    assert api.client.get(ROOT + "/funds/110011/nav-history").json()[0]["unit_nav"] == 1.25


def test_initializer_successful_index_metadata_and_nav_failure_isolation(api, monkeypatch):
    api.insert(tracked())
    akshare_client.fetch_fund_tracking_index.return_value = IndexInfo("沪深300", "000300", "1.000300")
    akshare_client.fetch_fund_holdings.return_value = [holding()]
    monkeypatch.setattr(nav_service, "fetch_and_store_daily_nav", AsyncMock(side_effect=RuntimeError("NAV failed")))
    price_refresh = AsyncMock()
    index_refresh = AsyncMock()
    estimate_all = Mock()
    monkeypatch.setattr(price_service, "refresh_prices", price_refresh)
    monkeypatch.setattr(price_service, "refresh_index_prices", index_refresh)
    monkeypatch.setattr(estimation_engine, "estimate_all", estimate_all)
    api.call(api.real_init, "110011")
    assert estimation_engine._index_funds["110011"] == ("1.000300", "沪深300")
    price_refresh.assert_awaited_once()
    index_refresh.assert_awaited_once()
    estimate_all.assert_called_once()
    assert api.client.get(ROOT + "/funds").json()[0]["is_index_fund"] is True


def test_initializer_failed_db_transaction_does_not_poison_nav_session(api, monkeypatch):
    api.insert(tracked())

    async def broken_holdings(code, db):
        # A real failed transaction, not just a mock raising before DB access.
        db.add(Fund(code=code, name="duplicate primary key"))
        await db.flush()

    monkeypatch.setattr(holdings_service, "refresh_holdings", broken_holdings)
    akshare_client.fetch_fund_nav_history.return_value = [NAVRecord("2026-09-09", 1.25)]
    api.call(api.real_init, "110011")
    assert nav_service.get_previous_nav("110011") == 1.25
    assert api.client.get(ROOT + "/funds/110011/nav-history").json()[0]["unit_nav"] == 1.25


def test_initializer_rechecks_active_state_between_stages(api, monkeypatch):
    api.insert(tracked())

    async def deactivate_during_refresh(code, db):
        fund = await db.get(Fund, code)
        fund.is_active = False
        await db.commit()
        holdings_service.holdings_index[code] = [holding()]
        nav_service._latest_nav[code] = 1
        return [holding()]

    monkeypatch.setattr(holdings_service, "refresh_holdings", deactivate_during_refresh)
    fetch_nav = AsyncMock()
    monkeypatch.setattr(nav_service, "fetch_and_store_daily_nav", fetch_nav)
    api.call(api.real_init, "110011")
    fetch_nav.assert_not_awaited()
    assert "110011" not in holdings_service.holdings_index
    assert "110011" not in nav_service._latest_nav


@pytest.mark.parametrize("inactive", [False, True])
def test_initializer_does_not_refresh_missing_or_inactive_funds(api, inactive):
    if inactive:
        api.insert(tracked(active=False))
    nav_service._latest_nav["110011"] = 1
    api.call(api.real_init, "110011")
    akshare_client.fetch_fund_tracking_index.assert_not_called()
    akshare_client.fetch_fund_holdings.assert_not_called()
    assert "110011" not in nav_service._latest_nav


def test_delete_cancels_and_joins_initializer_before_clearing_caches(api, monkeypatch):
    monkeypatch.setattr(funds, "_init_fund_data", api.real_init)

    async def scenario():
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def blocked_holdings(code, db):
            holdings_service.holdings_index[code] = [holding()]
            holdings_service.holdings_quarter[code] = "2026Q2"
            seed_nav_dates(code)
            estimation_engine._estimations[code] = estimate()
            estimation_engine._index_funds[code] = ("1.000300", "沪深300")
            estimation_engine._industry_indices[code] = ("1.000932", "消费")
            nav_service._latest_nav[code] = 1
            nav_service._published_nav[code] = 1
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                # Even cancellation-time publication must be removed after join.
                nav_service._latest_nav[code] = 2
                cancelled.set()

        monkeypatch.setattr(holdings_service, "refresh_holdings", blocked_holdings)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as client:
            assert (await client.post(ROOT + "/funds", json={"code": "110011"})).status_code == 200
            await asyncio.wait_for(started.wait(), timeout=2)
            task = funds._init_tasks["110011"]
            response = await asyncio.wait_for(client.delete(ROOT + "/funds/110011"), timeout=2)
            assert response.status_code == 200
            assert cancelled.is_set() and task.cancelled()
            assert "110011" not in funds._init_tasks
            for cache in (
                holdings_service.holdings_index, holdings_service.holdings_quarter,
                estimation_engine._estimations, estimation_engine._index_funds,
                estimation_engine._fund_types, estimation_engine._industry_indices,
                nav_service._latest_nav, nav_service._published_nav,
                nav_service._base_dates, nav_service._published_dates,
                estimation_engine._initializing, funds._init_owners,
                funds._init_stages, funds._init_pauses,
            ):
                assert "110011" not in cache
            assert (await client.get(ROOT + "/funds")).json() == []
            monkeypatch.setattr(funds, "_init_fund_data", api.init_fund)
            assert (await client.post(ROOT + "/funds", json={"code": "110011"})).status_code == 200
            await asyncio.gather(*list(funds._init_tasks.values()))
            assert "110011" not in funds._init_tasks
    api.call(scenario)


def test_concurrent_position_create_and_fund_delete_cannot_orphan_a_position(api):
    api.insert(tracked())

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as client:
            created, removed = await asyncio.gather(
                client.post(ROOT + "/portfolio", json={"fund_code": "110011", "shares": 1, "avg_cost": 1}),
                client.delete(ROOT + "/funds/110011"),
            )
            assert (created.status_code, removed.status_code) in {(201, 409), (404, 200)}
            async with api.sessions() as db:
                fund = await db.get(Fund, "110011")
                position = await db.scalar(select(UserPosition))
                assert fund.is_active or position is None
    api.call(scenario)


def test_cancelled_threaded_metadata_result_cannot_resurrect_deleted_fund(api, monkeypatch):
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def slow_metadata(code):
        started.set()
        try:
            if not release.wait(timeout=5):
                raise TimeoutError("test did not release metadata fetch")
            return IndexInfo("沪深300", "000300", "1.000300")
        finally:
            finished.set()

    monkeypatch.setattr(akshare_client, "fetch_fund_tracking_index", slow_metadata)
    monkeypatch.setattr(funds, "_init_fund_data", api.real_init)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as client:
            try:
                assert (await client.post(ROOT + "/funds", json={"code": "110011"})).status_code == 200
                assert await asyncio.to_thread(started.wait, 2)
                task = funds._init_tasks["110011"]
                response = await asyncio.wait_for(client.delete(ROOT + "/funds/110011"), timeout=2)
                assert response.status_code == 200 and task.cancelled()
            finally:
                release.set()
            assert await asyncio.to_thread(finished.wait, 2)
            assert "110011" not in estimation_engine._index_funds
            assert "110011" not in holdings_service.holdings_index
            async with api.sessions() as db:
                fund = await db.get(Fund, "110011")
                assert not fund.is_active and fund.tracking_index_secid is None
            akshare_client.fetch_fund_holdings.assert_not_called()
    api.call(scenario)


def test_refused_fund_delete_does_not_cancel_initialization_or_erase_position(api, monkeypatch):
    api.insert(tracked(), UserPosition(fund_code="110011", shares=1, avg_cost=1))

    async def scenario():
        started = asyncio.Event()

        async def initializing(code):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(funds, "_init_fund_data", initializing)
        funds._start_fund_init("110011")
        await asyncio.wait_for(started.wait(), timeout=2)
        task = funds._init_tasks["110011"]
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as client:
                assert (await client.delete(ROOT + "/funds/110011")).status_code == 409
                assert not task.done() and funds._init_tasks["110011"] is task
                assert len((await client.get(ROOT + "/portfolio")).json()["positions"]) == 1
        finally:
            await funds.shutdown_fund_initializers()
        assert task.cancelled() and not funds._init_tasks
    api.call(scenario)


def test_websocket_broadcast_ping_disconnect_and_dead_client_cleanup(api, monkeypatch):
    one_left, all_closed = threading.Event(), threading.Event()

    class ObservedClients(set):
        def discard(self, client):
            super().discard(client)
            if len(self) == 1:
                one_left.set()
            if not self:
                all_closed.set()

    monkeypatch.setattr(websocket, "_clients", ObservedClients())
    seed_nav_dates("110011")
    estimation_engine._estimations["110011"] = estimate()
    with api.client.websocket_connect(ROOT + "/ws") as first:
        with api.client.websocket_connect(ROOT + "/ws") as second:
            first.send_text("ping")
            api.call(websocket.broadcast_estimations)
            for connection in (first, second):
                payload = connection.receive_json()
                assert payload["type"] == "estimation_update"
                assert payload["market_open"] is False
                assert payload["timestamp"] == api.clock.now.isoformat()
                assert payload["funds"][0]["code"] == "110011"
                assert payload["funds"][0]["estimated_nav"] == 1.02
        assert one_left.wait(timeout=2), "Server did not process second disconnect"
        assert len(websocket._clients) == 1
    assert all_closed.wait(timeout=2), "Server did not process first disconnect"
    assert websocket._clients == set()
    assert websocket._pending_clients == set()

    async def dead_client_scenario():
        class Client:
            def __init__(self, fails=False):
                self.send_text = AsyncMock(side_effect=RuntimeError("disconnected") if fails else None)
        good, dead = Client(), Client(fails=True)
        websocket._clients.update({good, dead})
        await websocket.broadcast_estimations()
        assert websocket._clients == {good}
        assert json.loads(good.send_text.call_args.args[0])["funds"][0]["base_nav"] == 1
        websocket._clients.clear()
        await websocket.broadcast_estimations()  # No clients is a safe no-op.
    api.call(dead_client_scenario)


def test_websocket_connection_limit_and_binary_disconnect(api, monkeypatch):
    monkeypatch.setattr(websocket, "_MAX_WS_CLIENTS", 0)
    with pytest.raises(WebSocketDisconnect) as exc:
        with api.client.websocket_connect(ROOT + "/ws"):
            pass
    assert exc.value.code == 1013 and websocket._clients == set()
    assert websocket._pending_clients == set()
    monkeypatch.setattr(websocket, "_MAX_WS_CLIENTS", 20)
    with api.client.websocket_connect(ROOT + "/ws") as connection:
        connection.send_bytes(b"unexpected binary payload")
    assert websocket._clients == set()
    assert websocket._pending_clients == set()
