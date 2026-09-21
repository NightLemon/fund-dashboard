"""Date/publication regressions using real guards, fixed clocks and offline DBs.

Source timestamps are values captured when constructing a quote, never a live
property of the clock. Receipt TTL and source age are tested independently.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.api import websocket
from app.models.fund import Fund, FundNAVHistory, UserPosition
from app.services.akshare_client import HoldingRecord, IndexPrice, NAVRecord, StockPrice, akshare_client
from app.services.estimation_engine import FundEstimation, estimation_engine
from app.services.holdings_service import holdings_service
from app.services.nav_service import NAVService, nav_service
from app.services.price_service import MAX_PRICE_AGE, PriceService, price_service
from app.utils import market_calendar


ACTIVE, INDEX = "110011", "161725"
CODES = {ACTIVE, INDEX}
ROOT = "/api/v1"


@pytest.fixture(params=["stock", "index"])
def quote_case(request, monkeypatch, clock):
    prices = PriceService()
    fetch = Mock(return_value={})
    if request.param == "stock":
        key = "600000"
        monkeypatch.setattr(akshare_client, "fetch_stock_prices_batch", fetch)
        return SimpleNamespace(
            key=key, fetch=fetch, prices=prices,
            make=lambda stamp: StockPrice(key, "股票", 10.2, 10, 2, quote_time=stamp),
            refresh=lambda: prices.refresh_prices({key}),
            read=lambda: prices.get_stock_price(key),
            updated=lambda: prices.get_stock_updated_at(key),
            cache=prices._cache, freshness=prices._stock_freshness,
        )
    key = "1.000300"
    monkeypatch.setattr(akshare_client, "fetch_index_prices", fetch)
    return SimpleNamespace(
        key=key, fetch=fetch, prices=prices,
        make=lambda stamp: IndexPrice(key, "指数", 2, quote_time=stamp),
        refresh=lambda: prices.refresh_index_prices([key]),
        read=lambda: prices.get_index_change(key),
        updated=lambda: prices.get_index_updated_at(key),
        cache=prices._index_cache, freshness=prices._index_freshness,
    )


@pytest.mark.parametrize("hour", [10, 20])
def test_yesterday_quote_received_today_is_rejected(quote_case, clock, hour):
    clock.now = clock.now.replace(hour=hour)
    case = quote_case
    source_time = datetime(2026, 9, 9, 15)
    old = case.make(source_time)
    case.fetch.return_value = {case.key: old}
    asyncio.run(case.refresh())
    case.fetch.assert_called_once()
    assert case.read() is None and case.updated() is None
    assert case.key not in case.cache and case.key not in case.freshness
    assert case.prices.last_refresh is None
    assert old.quote_time == source_time


@pytest.mark.parametrize("bad", ["five_minutes", "six_minutes", "future", "missing", "aware"])
def test_invalid_source_time_evicts_previously_valid_quote(quote_case, clock, bad):
    case = quote_case
    case.fetch.return_value = {case.key: case.make(clock.now)}
    asyncio.run(case.refresh())
    assert case.read() is not None
    successful_receipt = clock.now
    clock.now += timedelta(seconds=30)
    stamp = {
        "five_minutes": clock.now - timedelta(minutes=5),
        "six_minutes": clock.now - timedelta(minutes=6),
        "future": clock.now + timedelta(microseconds=1),
        "missing": None,
        "aware": clock.now.replace(tzinfo=timezone(timedelta(hours=8))),
    }[bad]
    case.fetch.return_value = {case.key: case.make(stamp)}
    asyncio.run(case.refresh())
    assert case.fetch.call_count == 2
    assert case.read() is None and case.updated() is None
    assert case.key not in case.cache and case.key not in case.freshness
    assert case.prices.last_refresh == successful_receipt


def test_repeated_receipts_do_not_keep_a_stalled_source_alive(quote_case, clock):
    case = quote_case
    original_time = clock.now
    quote = case.make(original_time)
    case.fetch.return_value = {case.key: quote}
    asyncio.run(case.refresh())
    clock.now += timedelta(minutes=4)
    # The provider returns the SAME source observation, not a freshly made quote.
    asyncio.run(case.refresh())
    assert case.read() is not None and case.updated() == clock.now
    receipt = clock.now
    clock.now += timedelta(minutes=1)
    assert clock.now - receipt < MAX_PRICE_AGE
    assert quote.quote_time == original_time
    assert case.read() is None and case.updated() is None
    assert case.prices.last_refresh == receipt


def test_night_close_quote_allowed_but_receipt_expires_at_five_minutes(quote_case, clock):
    clock.now = datetime(2026, 9, 10, 20)
    assert not market_calendar.is_market_open()
    case = quote_case
    quote = case.make(datetime(2026, 9, 10, 15))
    case.fetch.return_value = {case.key: quote}
    asyncio.run(case.refresh())
    received = clock.now
    assert clock.now - quote.quote_time > MAX_PRICE_AGE
    assert case.read() is not None and case.updated() == received
    clock.now += MAX_PRICE_AGE - timedelta(microseconds=1)
    assert case.read() is not None and case.updated() == received
    clock.now += timedelta(microseconds=1)
    assert case.read() is None and case.updated() is None
    assert case.prices.last_refresh == received
    assert quote.quote_time == datetime(2026, 9, 10, 15)


@pytest.fixture
def model_inputs(api):
    api.insert(
        Fund(code=ACTIVE, name="主动基金", fund_type="混合型", is_active=True),
        Fund(code=INDEX, name="指数基金", fund_type="指数型", is_active=True),
        FundNAVHistory(fund_code=ACTIVE, nav_date="2026-09-09", unit_nav=1),
        FundNAVHistory(fund_code=INDEX, nav_date="2026-09-09", unit_nav=2),
        UserPosition(fund_code=ACTIVE, shares=100, avg_cost=1),
        UserPosition(fund_code=INDEX, shares=100, avg_cost=2),
    )

    async def load():
        async with api.sessions() as db:
            await nav_service.load_latest_nav(sorted(CODES), db)

    api.call(load)
    holdings_service.holdings_index[ACTIVE] = [
        HoldingRecord("600000", "股票", 20, None, None, "2026Q2"),
    ]
    holdings_service.holdings_quarter[ACTIVE] = "2026Q2"
    estimation_engine.register_index_fund(INDEX, "1.000300", "沪深300")

    def refresh_quotes(source_time=None):
        stamp = api.clock.now if source_time is None else source_time
        akshare_client.fetch_stock_prices_batch.return_value = {
            "600000": StockPrice("600000", "股票", 10.2, 10, 2, quote_time=stamp),
        }
        akshare_client.fetch_index_prices.return_value = {
            "1.000300": IndexPrice("1.000300", "沪深300", 2, quote_time=stamp),
        }
        api.call(price_service.refresh_prices, {"600000"})
        api.call(price_service.refresh_index_prices, ["1.000300"])

    refresh_quotes()
    assert all(nav_service.can_estimate(code) for code in CODES)
    assert set(estimation_engine.estimate_all()) == CODES
    return refresh_quotes


def test_night_official_nav_suppresses_all_model_surfaces(api, model_inputs):
    api.clock.now = datetime(2026, 9, 10, 20)
    model_inputs(datetime(2026, 9, 10, 15))
    pending = dict(estimation_engine.estimate_all())
    assert set(pending) == CODES
    assert price_service.get_stock_price("600000") is not None
    assert price_service.get_index_change("1.000300") == 2
    assert api.client.get(ROOT + "/estimation").json()

    official = {ACTIVE: 1.06, INDEX: 2.12}
    akshare_client.fetch_fund_nav_history.side_effect = lambda code: [
        NAVRecord("2026-09-10", official[code]),
    ]

    async def publish():
        async with api.sessions() as db:
            await nav_service.fetch_and_store_daily_nav(sorted(CODES), db)
    api.call(publish)
    assert nav_service._base_dates == {code: "2026-09-09" for code in CODES}
    assert nav_service._published_dates == {code: "2026-09-10" for code in CODES}
    assert all(not nav_service.can_estimate(code) for code in CODES)

    def restore_pending():
        # Independently test every reader, without an earlier reader having
        # emptied the cache. These estimates/quotes are still within receipt TTL.
        estimation_engine._estimations = dict(pending)

    restore_pending()
    assert all(estimation_engine.get_estimation(code) is None for code in CODES)
    restore_pending()
    assert estimation_engine.get_all_estimations() == {}
    restore_pending()
    assert estimation_engine.estimate_all() == {}
    for code in CODES:
        restore_pending()
        assert api.client.get(ROOT + f"/estimation/{code}").status_code == 404
    restore_pending()
    response = api.client.get(ROOT + "/estimation")
    assert response.status_code == 200 and response.json() == []
    restore_pending()
    response = api.client.get(ROOT + "/funds")
    assert response.status_code == 200
    assert {row["code"] for row in response.json()} == CODES
    for row in response.json():
        for field in ("base_nav", "estimated_nav", "estimated_change_pct", "updated_at"):
            assert row[field] is None
    restore_pending()
    response = api.client.get(ROOT + "/portfolio")
    assert response.status_code == 200
    summary = response.json()
    assert {p["fund_code"]: p["current_nav"] for p in summary["positions"]} == official
    assert summary["total_value"] == pytest.approx(318)
    for method, path, body in (
        ("post", "/portfolio", {"fund_code": ACTIVE, "shares": 100, "avg_cost": 1}),
        ("put", f"/portfolio/{INDEX}", {"shares": 100}),
    ):
        restore_pending()
        response = api.client.request(method, ROOT + path, json=body)
        assert response.status_code == (201 if method == "post" else 200)
        assert response.json()["current_nav"] == official[response.json()["fund_code"]]
    restore_pending()
    client = Mock(send_text=AsyncMock())
    websocket._clients.add(client)
    api.call(websocket.broadcast_estimations)
    payload = json.loads(client.send_text.call_args.args[0])
    assert payload["funds"] == []
    assert payload["timestamp"] == api.clock.now.isoformat()


@pytest.mark.parametrize("base_date", [None, "2026-09-08", "2026-09-10", "2026-09-11"])
def test_unusable_base_date_blocks_both_estimation_paths(api, model_inputs, base_date):
    for code in CODES:
        if base_date is None:
            nav_service._base_dates.pop(code)
        else:
            nav_service._base_dates[code] = base_date
        assert nav_service.get_previous_nav(code) > 0
        assert not nav_service.can_estimate(code)
        assert estimation_engine.get_estimation(code) is None
    assert estimation_engine.get_all_estimations() == {}
    assert estimation_engine.estimate_all() == {}
    assert price_service.get_stock_price("600000") is not None
    assert price_service.get_index_change("1.000300") == 2


@pytest.mark.parametrize("history_date", [None, "2026-09-08", "2026-09-10"])
def test_intraday_missing_previous_trading_nav_cannot_generate_index_model(api, history_date):
    api.insert(Fund(code=INDEX, name="延迟净值", fund_type="指数型"))
    if history_date is not None:
        api.insert(FundNAVHistory(fund_code=INDEX, nav_date=history_date, unit_nav=2))

    async def load():
        async with api.sessions() as db:
            await nav_service.load_latest_nav([INDEX], db)
    api.call(load)
    assert market_calendar.is_market_open()
    assert not nav_service.can_estimate(INDEX)
    assert nav_service.get_previous_nav(INDEX) == (2 if history_date == "2026-09-08" else None)
    estimation_engine.register_index_fund(INDEX, "1.000300", "沪深300")
    price_service._index_cache["1.000300"] = IndexPrice(
        "1.000300", "沪深300", 2, quote_time=api.clock.now,
    )
    assert price_service.get_index_change("1.000300") == 2
    assert estimation_engine.estimate_all() == {}
    assert api.client.get(ROOT + f"/estimation/{INDEX}").status_code == 404


@pytest.mark.parametrize("day", [12, 13])
@pytest.mark.parametrize("source_is_today", [False, True])
def test_weekend_never_applies_friday_return_again(api, model_inputs, day, source_is_today):
    api.clock.now = datetime(2026, 9, day, 10)
    friday_nav = {ACTIVE: 1.06, INDEX: 2.12}
    for code, value in friday_nav.items():
        nav_service._latest_nav[code] = value
        nav_service._published_nav[code] = value
        nav_service._base_dates[code] = "2026-09-11"
        nav_service._published_dates[code] = "2026-09-11"
        # A recent manually seeded model must also be hidden on a weekend.
        estimation_engine._estimations[code] = FundEstimation(code, value, value * 1.02, 2, 100, "2026Q2")
    assert market_calendar.previous_trading_date() == "2026-09-11"
    model_inputs(api.clock.now if source_is_today else datetime(2026, 9, 11, 15))
    assert (price_service.get_stock_price("600000") is not None) is source_is_today
    assert (price_service.get_index_change("1.000300") is not None) is source_is_today
    assert all(not nav_service.can_estimate(code) for code in CODES)
    assert estimation_engine.get_all_estimations() == {}
    assert estimation_engine.estimate_all() == {}
    summary = api.client.get(ROOT + "/portfolio").json()
    assert {p["fund_code"]: p["current_nav"] for p in summary["positions"]} == friday_nav
    assert summary["total_value"] == pytest.approx(318)


def test_stale_nav_payload_does_not_roll_back_published_or_base_dates(api):
    api.clock.now = datetime(2026, 9, 10, 20)
    akshare_client.fetch_fund_nav_history.return_value = [
        NAVRecord("2026-09-09", 1.0), NAVRecord("2026-09-10", 1.06),
    ]

    async def refresh():
        async with api.sessions() as db:
            await nav_service.fetch_and_store_daily_nav([ACTIVE], db)
    api.call(refresh)
    akshare_client.fetch_fund_nav_history.return_value = [NAVRecord("2026-09-08", 0.9)]
    api.call(refresh)
    assert nav_service.get_previous_nav(ACTIVE) == 1.0
    assert nav_service.get_published_nav(ACTIVE) == 1.06
    assert nav_service._base_dates[ACTIVE] == "2026-09-09"
    assert nav_service._published_dates[ACTIVE] == "2026-09-10"
    assert not nav_service.can_estimate(ACTIVE)

    async def restart():
        async with api.sessions() as db:
            restarted = NAVService()
            await restarted.load_latest_nav([ACTIVE], db)
            assert restarted._base_dates == nav_service._base_dates
            assert restarted._published_dates == nav_service._published_dates
            assert restarted.get_previous_nav(ACTIVE) == 1.0
            assert restarted.get_published_nav(ACTIVE) == 1.06
            assert [r["date"] for r in await restarted.get_nav_history(ACTIVE, 365, db)] == [
                "2026-09-08", "2026-09-09", "2026-09-10",
            ]
    api.call(restart)


@pytest.mark.parametrize("promote_nav", [False, True])
def test_cross_day_cached_models_are_invalid_even_within_receipt_ttl(api, model_inputs, promote_nav):
    api.clock.now = datetime(2026, 9, 10, 23, 59)
    model_inputs(datetime(2026, 9, 10, 15))
    previous = dict(estimation_engine.estimate_all())
    assert set(previous) == CODES
    api.clock.now += timedelta(minutes=2)
    if promote_nav:
        for code in CODES:
            nav_service._base_dates[code] = "2026-09-10"
            nav_service._published_dates[code] = "2026-09-10"
    assert all(nav_service.can_estimate(code) is promote_nav for code in CODES)
    assert all(api.clock.now - est.timestamp < MAX_PRICE_AGE for est in previous.values())
    for code in CODES:
        assert estimation_engine.get_estimation(code) is None
    estimation_engine._estimations = dict(previous)
    assert estimation_engine.get_all_estimations() == {}
    assert price_service.get_stock_price("600000") is None
    assert price_service.get_index_change("1.000300") is None


@pytest.mark.parametrize("blocked", [ACTIVE, INDEX])
def test_initialization_barrier_skips_only_its_fund_and_releases_after_end(api, model_inputs, blocked):
    previous = dict(estimation_engine.get_all_estimations())
    survivor = (CODES - {blocked}).pop()
    estimation_engine.begin_initialization(blocked)
    assert blocked in estimation_engine._initializing
    assert blocked not in estimation_engine._estimations
    estimation_engine._estimations[blocked] = previous[blocked]
    assert estimation_engine.get_estimation(blocked) is None
    assert estimation_engine.get_estimation(survivor) is previous[survivor]
    assert set(estimation_engine.get_all_estimations()) == {survivor}
    assert set(estimation_engine.estimate_all()) == {survivor}
    assert all(nav_service.can_estimate(code) for code in CODES)
    estimation_engine.end_initialization(blocked)
    assert blocked not in estimation_engine._initializing
    assert set(estimation_engine.estimate_all()) == CODES
    assert estimation_engine.get_estimation(blocked).estimated_nav == previous[blocked].estimated_nav


def test_manual_estimation_timestamp_default_captures_market_clock(clock):
    first = FundEstimation(ACTIVE, 1, 1.02, 2, 100, "2026Q2")
    assert first.timestamp == datetime(2026, 9, 10, 10)
    clock.now += timedelta(minutes=1)
    second = FundEstimation(ACTIVE, 1, 1.02, 2, 100, "2026Q2")
    assert second.timestamp == clock.now
    assert first.timestamp == datetime(2026, 9, 10, 10)