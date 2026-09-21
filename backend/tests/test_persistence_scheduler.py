from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from app.api import funds, websocket
from app.models.fund import Fund, FundHolding, FundNAVHistory
from app.services import scheduler
from app.services.akshare_client import HoldingRecord, NAVRecord, akshare_client
from app.services.holdings_service import holdings_service
from app.services.nav_service import nav_service
from app.services.price_service import price_service
from app.utils import market_calendar


@pytest.mark.parametrize("date,expected", [
    ("2026-02-16", False), ("2026-02-24", True),
    ("2026-04-06", False), ("2026-04-07", True),
    ("2026-09-25", False), ("2026-09-28", True),
    ("2026-09-26", False), ("2026-10-07", False),
])
def test_market_calendar_corrected_holidays(date, expected):
    assert market_calendar.is_trading_day(datetime.fromisoformat(date)) is expected


def test_market_hours_convert_aware_utc_and_scheduler_timezone():
    assert market_calendar.is_market_open(datetime(2026, 9, 9, 2, tzinfo=timezone.utc))
    assert not market_calendar.is_market_open(datetime(2026, 9, 9, 4, tzinfo=timezone.utc))
    assert scheduler.scheduler.timezone.utcoffset(None) == timedelta(hours=8)


def test_store_full_supported_history_sorted_and_cumulative_nav(api, monkeypatch):
    today = api.clock.now
    api.insert(Fund(code="110011", name="历史测试"))
    records = [
        NAVRecord((today - timedelta(days=i)).date().isoformat(), 2 + i / 100, 3 + i / 100, 0.5)
        for i in range(370)
    ]
    monkeypatch.setattr(akshare_client, "fetch_fund_nav_history", Mock(return_value=records))

    async def scenario():
        async with api.sessions() as db:
            await nav_service.fetch_and_store_daily_nav(["110011"], db)
    api.call(scenario)
    response = api.client.get("/api/v1/funds/110011/nav-history?days=365")
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 365
    assert rows == sorted(rows, key=lambda row: row["date"])
    assert rows[-1]["cumulative_nav"] == 3
    assert nav_service.get_previous_nav("110011") == 2.01
    assert nav_service.get_published_nav("110011") == 2
    assert nav_service._base_dates["110011"] == "2026-09-09"
    assert nav_service._published_dates["110011"] == "2026-09-10"
    assert not nav_service.can_estimate("110011")
    position = api.client.post("/api/v1/portfolio", json={
        "fund_code": "110011", "shares": 100, "avg_cost": 1,
    }).json()
    assert position["current_nav"] == 2


def test_today_only_nav_not_used_as_previous_base(api, monkeypatch):
    monkeypatch.setattr(akshare_client, "fetch_fund_nav_history", Mock(return_value=[
        NAVRecord(api.clock.now.date().isoformat(), 1.2, 1.4),
    ]))
    nav_service._latest_nav["110011"] = 10
    nav_service._base_dates["110011"] = "2026-09-09"

    async def scenario():
        async with api.sessions() as db:
            await nav_service.fetch_and_store_daily_nav(["110011"], db)
    api.call(scenario)
    assert nav_service.get_previous_nav("110011") is None
    assert nav_service.get_published_nav("110011") == 1.2
    assert "110011" not in nav_service._base_dates
    assert nav_service._published_dates["110011"] == "2026-09-10"
    assert not nav_service.can_estimate("110011")


def test_corrected_disclosure_replaces_removed_stocks_and_loads_latest_quarter(api, monkeypatch):
    api.insert(
        FundHolding(fund_code="110011", quarter="2026年2季度", stock_code="600000", stock_name="已移除", weight_pct=10,
                    fetched_at=api.clock.now),
        FundHolding(fund_code="110011", quarter="2025年4季度", stock_code="000001", stock_name="旧季度", weight_pct=10,
                    fetched_at=api.clock.now + timedelta(days=1)),
    )
    monkeypatch.setattr(akshare_client, "fetch_fund_holdings", Mock(return_value=[
        HoldingRecord("00700", "腾讯", 8, None, None, "2026年2季度"),
    ]))

    async def scenario():
        async with api.sessions() as db:
            await holdings_service.refresh_holdings("110011", db)
            holdings_service.holdings_index.clear()
            loaded = await holdings_service.load_holdings_from_db("110011", db)
            assert [row.stock_code for row in loaded] == ["00700"]
            rows = (await db.scalars(select(FundHolding).where(FundHolding.quarter == "2026年2季度"))).all()
            assert len(rows) == 1
    api.call(scenario)


def test_price_job_promotes_nav_and_isolates_failures(api, monkeypatch):
    monkeypatch.setattr(scheduler, "async_session", api.sessions)
    monkeypatch.setattr(scheduler, "is_near_market_hours", lambda: True)
    monkeypatch.setattr(scheduler, "_get_active_fund_codes", AsyncMock(return_value=["110011"]))
    load = AsyncMock()
    stocks = AsyncMock(side_effect=RuntimeError("stock source offline"))
    indices = AsyncMock(side_effect=RuntimeError("index source offline"))
    estimate = Mock()
    broadcast = AsyncMock()
    monkeypatch.setattr(nav_service, "load_latest_nav", load)
    monkeypatch.setattr(holdings_service, "get_unique_stocks", lambda: {"600000"})
    monkeypatch.setattr(scheduler.estimation_engine, "get_needed_index_secids", lambda: ["1.000300"])
    monkeypatch.setattr(price_service, "refresh_prices", stocks)
    monkeypatch.setattr(price_service, "refresh_index_prices", indices)
    monkeypatch.setattr(scheduler.estimation_engine, "estimate_all", estimate)
    monkeypatch.setattr(websocket, "broadcast_estimations", broadcast)
    api.call(scheduler.refresh_prices_job)
    load.assert_awaited_once()
    stocks.assert_awaited_once()
    indices.assert_awaited_once()
    estimate.assert_called_once()
    broadcast.assert_awaited_once()


def test_scheduled_holdings_skips_deleted_and_continues_after_failure(api, monkeypatch):
    api.insert(Fund(code="110011", name="第一只"), Fund(code="000001", name="第二只"),
               Fund(code="161725", name="已移除", is_active=False))
    monkeypatch.setattr(scheduler, "async_session", api.sessions)
    monkeypatch.setattr(scheduler, "_get_active_fund_codes", AsyncMock(return_value=["110011", "161725", "000001"]))
    refresh = AsyncMock(side_effect=[RuntimeError("offline"), []])
    monkeypatch.setattr(holdings_service, "refresh_holdings", refresh)
    monkeypatch.setattr(price_service, "refresh_prices", AsyncMock())
    api.call(scheduler.check_holdings_job)
    assert [call.args[0] for call in refresh.await_args_list] == ["110011", "000001"]