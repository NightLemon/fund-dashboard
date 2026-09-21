"""Offline estimation/cache regressions; no live quotes, sleeps, or scheduler.

The parent conftest blocks HTTP transports. These tests additionally replace
both quote adapters and use isolated services plus a deterministic clock.
"""

import asyncio
from datetime import datetime, timedelta
from importlib import import_module
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.models.fund import Fund
from app.services.akshare_client import (
    DataSourceError, HoldingRecord, IndexPrice, StockPrice, akshare_client,
)
from app.services.estimation_engine import (
    EstimationEngine, _detect_industry_index, estimation_engine,
)
from app.services.holdings_service import HoldingsService, holdings_service
from app.services.nav_service import NAVService, nav_service
from app.services.price_service import MAX_PRICE_AGE, PriceService, price_service
from app.utils import market_calendar


def stock(code="600000", change=2.0):
    return StockPrice(code, f"股票{code}", 10.2, 10.0, change,
                      quote_time=market_calendar.market_now())


def index(secid="1.000300", change=2.0):
    return IndexPrice(secid, f"指数{secid}", change,
                      quote_time=market_calendar.market_now())


def holding(code="600000", weight=20.0):
    return HoldingRecord(code, f"股票{code}", weight, None, None, "2026Q2")


@pytest.fixture
def market(monkeypatch, clock):
    market = SimpleNamespace(
        prices=PriceService(), engine=EstimationEngine(),
        holdings=HoldingsService(), nav=NAVService(),
        stock_fetch=Mock(return_value={}), index_fetch=Mock(return_value={}),
    )
    engine_module = import_module("app.services.estimation_engine")
    monkeypatch.setattr(engine_module, "price_service", market.prices)
    monkeypatch.setattr(engine_module, "holdings_service", market.holdings)
    monkeypatch.setattr(engine_module, "nav_service", market.nav)
    monkeypatch.setattr(akshare_client, "fetch_stock_prices_batch", market.stock_fetch)
    monkeypatch.setattr(akshare_client, "fetch_index_prices", market.index_fetch)
    return market


@pytest.fixture(params=["stock", "index"])
def quotes(request, market):
    prices = market.prices
    if request.param == "stock":
        return SimpleNamespace(
            kind="stock", keys=("600000", "00700", "000001"), make=stock,
            fetch=market.stock_fetch, refresh=lambda keys: prices.refresh_prices(set(keys)),
            read=prices.get_stock_price, updated_at=prices.get_stock_updated_at,
            cache=prices._cache, cache_attr="_cache", freshness=prices._stock_freshness,
            other_key="1.000300", other_make=index, other_fetch=market.index_fetch,
            other_refresh=lambda keys: prices.refresh_index_prices(list(keys)),
            other_read=prices.get_index_change,
        )
    return SimpleNamespace(
        kind="index", keys=("1.000300", "0.399997", "1.000932"), make=index,
        fetch=market.index_fetch, refresh=lambda keys: prices.refresh_index_prices(list(keys)),
        read=prices.get_index_change, updated_at=prices.get_index_updated_at,
        cache=prices._index_cache, cache_attr="_index_cache", freshness=prices._index_freshness,
        other_key="00700", other_make=stock, other_fetch=market.stock_fetch,
        other_refresh=lambda keys: prices.refresh_prices(set(keys)),
        other_read=prices.get_stock_price,
    )


def seed_active(market, holdings=None, code="110011"):
    market.nav._latest_nav[code] = 1.0
    market.nav._base_dates[code] = market_calendar.previous_trading_date()
    market.nav._published_dates[code] = market_calendar.previous_trading_date()
    market.holdings.holdings_index[code] = [holding()] if holdings is None else holdings
    market.holdings.holdings_quarter[code] = "2026Q2"
    return code


def seed_index(market, code="161725", secid="1.000300"):
    market.nav._latest_nav[code] = 2.0
    market.nav._base_dates[code] = market_calendar.previous_trading_date()
    market.nav._published_dates[code] = market_calendar.previous_trading_date()
    market.engine.register_index_fund(code, secid, "沪深300")
    return code


def test_partial_refresh_evicts_only_requested_missing_keys(market, quotes, clock):
    a, b, c = quotes.keys
    quotes.fetch.return_value = {key: quotes.make(key) for key in (a, b, c)}
    asyncio.run(quotes.refresh([a, b, c]))
    original_time = clock.now
    clock.now += timedelta(minutes=1)
    new_a = quotes.make(a, -3.0)
    quotes.fetch.return_value = {a: new_a, "unexpected": quotes.make("unexpected")}
    asyncio.run(quotes.refresh([a, b]))
    assert quotes.cache[a] is new_a
    assert b not in quotes.cache and b not in quotes.freshness
    assert "unexpected" not in quotes.cache
    assert quotes.updated_at(a) == clock.now
    assert quotes.updated_at(c) == original_time
    assert market.prices.last_refresh == clock.now


@pytest.mark.parametrize("empty", [{}, None])
def test_empty_refresh_evicts_requested_quotes_without_advancing_status(market, quotes, clock, empty):
    a, b, _ = quotes.keys
    quotes.fetch.return_value = {key: quotes.make(key) for key in (a, b)}
    asyncio.run(quotes.refresh([a, b]))
    last_success = market.prices.last_refresh
    clock.now += timedelta(seconds=30)
    quotes.fetch.return_value = empty
    asyncio.run(quotes.refresh([a]))
    assert quotes.read(a) is None and a not in quotes.freshness
    assert quotes.read(b) is not None
    assert market.prices.last_refresh == last_success


@pytest.mark.parametrize("error", [DataSourceError("test", "offline"), RuntimeError("failed")])
def test_failed_refresh_invalidates_its_keys_and_other_source_can_still_refresh(market, quotes, clock, error):
    a, b, _ = quotes.keys
    quotes.fetch.return_value = {key: quotes.make(key) for key in (a, b)}
    asyncio.run(quotes.refresh([a, b]))
    last_success = market.prices.last_refresh
    clock.now += timedelta(seconds=30)
    quotes.fetch.side_effect = error
    # Exceptions remain visible so scheduler/initializer can log each source.
    with pytest.raises(type(error)):
        asyncio.run(quotes.refresh([a]))
    assert quotes.read(a) is None and a not in quotes.freshness
    assert quotes.read(b) is not None
    assert market.prices.last_refresh == last_success
    quotes.other_fetch.return_value = {quotes.other_key: quotes.other_make(quotes.other_key)}
    asyncio.run(quotes.other_refresh([quotes.other_key]))
    assert quotes.other_read(quotes.other_key) is not None
    assert market.prices.last_refresh == clock.now


def test_one_fund_refresh_cannot_extend_other_keys_freshness(market, quotes, clock):
    a, b, _ = quotes.keys
    quotes.fetch.return_value = {key: quotes.make(key) for key in (a, b)}
    asyncio.run(quotes.refresh([a, b]))
    first = clock.now
    clock.now += timedelta(minutes=4)
    quotes.fetch.return_value = {a: quotes.make(a, -1.0)}
    asyncio.run(quotes.refresh([a]))
    assert quotes.updated_at(b) == first
    clock.now += timedelta(minutes=1)
    assert quotes.read(a) is not None
    assert quotes.read(b) is None
    assert b not in quotes.cache and b not in quotes.freshness


def test_other_source_refresh_cannot_extend_freshness(market, quotes, clock):
    key = quotes.keys[0]
    quotes.fetch.return_value = {key: quotes.make(key)}
    asyncio.run(quotes.refresh([key]))
    clock.now += timedelta(minutes=4)
    quotes.other_fetch.return_value = {quotes.other_key: quotes.other_make(quotes.other_key)}
    asyncio.run(quotes.other_refresh([quotes.other_key]))
    last_success = clock.now
    clock.now += timedelta(minutes=1)
    assert quotes.read(key) is None
    assert quotes.other_read(quotes.other_key) is not None
    assert market.prices.last_refresh == last_success


def test_freshness_expires_at_exactly_five_minutes(market, quotes, clock):
    key = quotes.keys[0]
    quotes.fetch.return_value = {key: quotes.make(key, 0.0)}
    asyncio.run(quotes.refresh([key]))
    assert MAX_PRICE_AGE == timedelta(minutes=5)
    clock.now += MAX_PRICE_AGE - timedelta(microseconds=1)
    assert quotes.read(key) is not None  # A real unchanged quote is valid.
    clock.now += timedelta(microseconds=1)
    assert quotes.read(key) is None and quotes.updated_at(key) is None


@pytest.mark.parametrize("hour,minute", [(9, 20), (11, 31), (12, 0), (13, 0), (20, 0)])
@pytest.mark.parametrize("age", [MAX_PRICE_AGE - timedelta(microseconds=1), MAX_PRICE_AGE])
def test_source_age_gate_also_applies_outside_market_sessions(quotes, clock, hour, minute, age):
    clock.now = datetime(2026, 9, 10, hour, minute)
    key = quotes.keys[0]
    quote = quotes.make(key)
    quote.quote_time = clock.now - age
    # At night, an intraday stalled quote is not the day's closing observation.
    if hour == 20:
        quote.quote_time = clock.now.replace(hour=10)
    quotes.fetch.return_value = {key: quote}
    asyncio.run(quotes.refresh([key]))
    expected = hour != 20 and age < MAX_PRICE_AGE
    assert (quotes.read(key) is not None) is expected
    assert (key in quotes.freshness) is expected


def test_stalled_morning_source_cannot_be_revived_at_lunch(quotes, market, clock):
    key = quotes.keys[0]
    quote = quotes.make(key)
    quotes.fetch.return_value = {key: quote}
    asyncio.run(quotes.refresh([key]))
    received = clock.now
    clock.now += MAX_PRICE_AGE
    assert quotes.read(key) is None
    clock.now = clock.now.replace(hour=12, minute=0)
    asyncio.run(quotes.refresh([key]))
    assert quotes.read(key) is None and quotes.updated_at(key) is None
    assert key not in quotes.cache and key not in quotes.freshness
    assert market.prices.last_refresh == received


@pytest.mark.parametrize("stamp", [(14, 59), (15, 0), (16, 0)])
def test_only_same_day_closing_observations_have_evening_source_age_exception(quotes, clock, stamp):
    clock.now = datetime(2026, 9, 10, 20)
    key = quotes.keys[0]
    quote = quotes.make(key)
    quote.quote_time = clock.now.replace(hour=stamp[0], minute=stamp[1])
    quotes.fetch.return_value = {key: quote}
    asyncio.run(quotes.refresh([key]))
    expected = stamp >= (15, 0)
    assert (quotes.read(key) is not None) is expected
    clock.now += MAX_PRICE_AGE
    assert quotes.read(key) is None


async def complete_newer_refresh_first(
    quotes, older_keys, newer_keys, older_result, newer_result, after_newer,
):
    """Hold the real adapter thread until the newer refresh has completed."""
    started, release = asyncio.Event(), Event()
    loop = asyncio.get_running_loop()
    calls = iter([(True, older_result), (False, newer_result)])

    def fetch(keys):
        older, result = next(calls)
        if older:
            loop.call_soon_threadsafe(started.set)
            if not release.wait(timeout=5):
                raise AssertionError("Older adapter was not released")
        if isinstance(result, Exception):
            raise result
        return result

    quotes.fetch.side_effect = fetch
    older_task = asyncio.create_task(quotes.refresh(older_keys))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        newer = await asyncio.wait_for(
            asyncio.gather(quotes.refresh(newer_keys), return_exceptions=True), timeout=5,
        )
        after_newer(newer[0])
    finally:
        release.set()
        older = await asyncio.wait_for(
            asyncio.gather(older_task, return_exceptions=True), timeout=5,
        )
    return older[0]


@pytest.mark.parametrize("older_outcome", ["success", "empty", "error"])
@pytest.mark.parametrize("newer_outcome", ["success", "empty", "error"])
def test_superseded_refresh_cannot_overwrite_or_clear_newer_result(
    market, quotes, clock, older_outcome, newer_outcome,
):
    key = quotes.keys[0]
    quotes.fetch.return_value = {key: quotes.make(key)}
    asyncio.run(quotes.refresh([key]))
    initial_receipt = clock.now
    older_quote = quotes.make(key, -3.0)
    clock.now += timedelta(seconds=30)
    newer_quote = quotes.make(key, 4.0)
    newer_receipt = clock.now

    def result(outcome, quote):
        return {"success": {key: quote}, "empty": {}, "error": RuntimeError("offline")}[outcome]

    def assert_newer_state():
        if newer_outcome == "success":
            assert quotes.cache[key] is newer_quote
            assert quotes.updated_at(key) == newer_receipt
            assert market.prices.last_refresh == newer_receipt
        else:
            assert quotes.read(key) is None and key not in quotes.freshness
            assert market.prices.last_refresh == initial_receipt

    def after_newer(value):
        assert isinstance(value, RuntimeError) if newer_outcome == "error" else value is None
        assert_newer_state()
        clock.now += timedelta(seconds=30)

    older = asyncio.run(complete_newer_refresh_first(
        quotes, [key], [key], result(older_outcome, older_quote),
        result(newer_outcome, newer_quote), after_newer,
    ))
    assert isinstance(older, RuntimeError) if older_outcome == "error" else older is None
    assert_newer_state()


@pytest.mark.parametrize("older_outcome", ["success", "empty", "error"])
@pytest.mark.parametrize("overlap", [False, True])
def test_concurrent_refresh_generation_is_per_key(quotes, clock, older_outcome, overlap):
    a, b, _ = quotes.keys
    quotes.fetch.return_value = {key: quotes.make(key) for key in (a, b)}
    asyncio.run(quotes.refresh([a, b]))
    older_a, older_b, newer_b = quotes.make(a, -1), quotes.make(b, -2), quotes.make(b, 3)
    result = {
        "success": {a: older_a, b: older_b}, "empty": {}, "error": RuntimeError("offline"),
    }[older_outcome]

    def after_newer(value):
        assert value is None
        # A blocked request for another key must not serialize this refresh.
        assert quotes.cache[b] is newer_b

    older = asyncio.run(complete_newer_refresh_first(
        quotes, [a, b] if overlap else [a], [b], result, {b: newer_b}, after_newer,
    ))
    assert isinstance(older, RuntimeError) if older_outcome == "error" else older is None
    assert quotes.cache[b] is newer_b
    if older_outcome == "success":
        assert quotes.cache[a] is older_a
    else:
        assert quotes.read(a) is None and a not in quotes.freshness


@pytest.mark.parametrize("other_source", [False, True])
def test_unobserved_legacy_quotes_are_anchored_before_any_refresh(market, quotes, clock, other_source):
    a, b, _ = quotes.keys
    quotes.cache.update({key: quotes.make(key) for key in (a, b)})
    market.prices.last_refresh = clock.now
    clock.now += timedelta(minutes=4)
    if other_source:
        quotes.other_fetch.return_value = {quotes.other_key: quotes.other_make(quotes.other_key)}
        asyncio.run(quotes.other_refresh([quotes.other_key]))
    else:
        quotes.fetch.return_value = {a: quotes.make(a)}
        asyncio.run(quotes.refresh([a]))
    clock.now += timedelta(minutes=1)
    assert quotes.read(b) is None


def test_legacy_cache_without_last_refresh_gets_only_one_grace_period(market, quotes, clock):
    key = quotes.keys[0]
    quotes.cache[key] = quotes.make(key)
    assert quotes.read(key) is not None
    assert quotes.updated_at(key) == clock.now
    assert market.prices.last_refresh is None
    clock.now += timedelta(minutes=4)
    assert quotes.read(key) is not None
    clock.now += timedelta(minutes=1)
    assert quotes.read(key) is None


def test_existing_fixture_resets_do_not_reuse_old_quote_metadata(market, quotes, clock):
    key = quotes.keys[0]
    quotes.fetch.return_value = {key: quotes.make(key)}
    asyncio.run(quotes.refresh([key]))
    old_quote = quotes.freshness[key][0]
    clock.now += timedelta(minutes=10)
    # Match tests/conftest.py: only replace both caches and reset last_refresh.
    market.prices._cache = {}
    market.prices._index_cache = {}
    market.prices.last_refresh = None
    new_quote = quotes.make(key, -2.0)
    getattr(market.prices, quotes.cache_attr)[key] = new_quote
    assert quotes.read(key) is not None
    assert quotes.freshness[key] == (new_quote, clock.now)
    assert quotes.freshness[key][0] is not old_quote


@pytest.mark.parametrize("change", [None, float("nan"), float("inf"), -float("inf"), True])
def test_invalid_changes_are_not_cached_or_marked_as_success(market, quotes, change):
    key = quotes.keys[0]
    quotes.fetch.return_value = {key: quotes.make(key, change)}
    asyncio.run(quotes.refresh([key]))
    assert quotes.read(key) is None
    assert market.prices.last_refresh is None


def test_explicit_empty_requests_are_noops_but_none_refreshes_cached_stocks(market):
    market.prices._cache["600000"] = stock()
    asyncio.run(market.prices.refresh_prices(set()))
    asyncio.run(market.prices.refresh_index_prices([]))
    market.stock_fetch.assert_not_called()
    market.index_fetch.assert_not_called()
    assert market.prices.last_refresh is None
    market.stock_fetch.return_value = {"600000": stock()}
    asyncio.run(market.prices.refresh_prices())
    market.stock_fetch.assert_called_once_with({"600000"})
    assert market.prices.cache_size == 1


def test_stock_change_lookup_and_cache_size_only_include_fresh_quotes(market, clock):
    market.prices._cache.update({"600000": stock(), "00700": stock("00700", 0.0)})
    assert market.prices.get_stock_changes({"600000", "00700", "missing"}) == {"600000": 2.0, "00700": 0.0}
    clock.now += MAX_PRICE_AGE
    assert market.prices.cache_size == 0
    assert market.prices.get_stock_changes({"600000", "00700"}) == {}


@pytest.mark.parametrize("with_holdings", [False, True])
def test_every_index_fund_is_recomputed_each_round_even_without_holdings(market, clock, with_holdings):
    code = seed_index(market)
    if with_holdings:
        market.holdings.holdings_index[code] = [holding()]
    market.index_fetch.return_value = {"1.000300": index(change=2.0)}
    asyncio.run(market.prices.refresh_index_prices(["1.000300"]))
    first = market.engine.estimate_all()[code]
    assert first.estimated_nav == 2.04 and first.is_index_fund
    clock.now += timedelta(seconds=30)
    market.index_fetch.return_value = {"1.000300": index(change=-1.0)}
    asyncio.run(market.prices.refresh_index_prices(["1.000300"]))
    second = market.engine.estimate_all()[code]
    assert second is not first
    assert second.estimated_change_pct == -1.0 and second.estimated_nav == 1.98
    assert second.timestamp == clock.now


@pytest.mark.parametrize("missing", ["partial", "all"])
def test_any_missing_holding_quote_rejects_the_estimate(market, missing):
    code = seed_active(market, [holding(), holding("00700", 30.0)])
    changes = {"600000": 2.0} if missing == "partial" else {}
    assert market.engine._estimate_single(code, market.holdings.holdings_index[code], changes, "2026Q2") is None


@pytest.mark.parametrize("holdings", [[], [holding(weight=0.0)], [holding(weight=float("nan"))]])
def test_empty_or_invalid_holdings_never_generate_zero_estimates(market, holdings):
    seed_active(market, holdings)
    market.prices._cache["600000"] = stock()
    assert market.engine.estimate_all() == {}


def test_real_zero_stock_return_is_not_treated_as_missing(market):
    code = seed_active(market)
    market.prices._cache["600000"] = stock(change=0.0)
    result = market.engine.estimate_all()[code]
    assert result.estimated_nav == 1.0 and result.estimated_change_pct == 0.0
    assert result.stock_contributions[0].change_pct == 0.0


@pytest.mark.parametrize("nav", [None, 0.0, -1.0, float("nan"), float("inf")])
def test_missing_or_invalid_base_nav_invalidates_both_estimation_paths(market, nav):
    active, tracked_index = seed_active(market), seed_index(market)
    market.prices._cache["600000"] = stock()
    market.prices._index_cache["1.000300"] = index()
    assert set(market.engine.estimate_all()) == {active, tracked_index}
    market.nav._latest_nav.update({active: nav, tracked_index: nav})
    assert market.engine.estimate_all() == {}


def test_disclosed_weighted_average_and_hk_quotes_preserve_original_algorithm(market):
    code = seed_active(market, [holding(weight=20.0), holding("00700", 30.0)])
    market.prices._cache.update({"600000": stock(change=4.0), "00700": stock("00700", -2.0)})
    result = market.engine.estimate_all()[code]
    # 20% * 4% + 30% * -2% = 0.2pp, average = 0.4%; undisclosed 35% adds 0.14pp.
    assert result.disclosed_stock_weight == 50.0
    assert result.estimated_change_pct == 0.34 and result.estimated_nav == 1.0034
    contributions = {item.code: item for item in result.stock_contributions}
    assert contributions["600000"].contribution == 0.8
    assert contributions["00700"].change_pct == -2.0
    assert contributions["00700"].contribution == -0.6


@pytest.mark.parametrize("fund_type,expected", [
    ("股票型", 1.84), ("混合型", 1.7), ("平衡混合型", 1.1),
    ("偏债混合型", 0.5), ("债券型", 0.4),
])
def test_category_allocation_and_no_negative_undisclosed_weight_are_preserved(market, fund_type, expected):
    code = seed_active(market)
    market.engine.register_fund_type(code, fund_type)
    market.prices._cache["600000"] = stock(change=2.0)
    assert market.engine.estimate_all()[code].estimated_change_pct == expected


@pytest.mark.parametrize("state,expected", [
    ("missing", 0.34), ("expired", 0.34), ("zero", 0.2), ("negative", -0.5),
])
def test_industry_proxy_missing_or_expired_uses_disclosed_average(market, clock, state, expected):
    code = seed_active(market, [holding(weight=20.0), holding("00700", 30.0)])
    market.engine.register_industry_index(code, "1.000932", "中证消费")
    if state != "missing":
        market.index_fetch.return_value = {"1.000932": index("1.000932", 0.0 if state == "zero" else -2.0)}
        asyncio.run(market.prices.refresh_index_prices(["1.000932"]))
    if state == "expired":
        clock.now += MAX_PRICE_AGE
    market.stock_fetch.return_value = {"600000": stock(change=4.0), "00700": stock("00700", -2.0)}
    asyncio.run(market.prices.refresh_prices({"600000", "00700"}))
    assert market.engine.estimate_all()[code].estimated_change_pct == expected


@pytest.mark.parametrize("kind", ["stock", "index"])
@pytest.mark.parametrize("failure", ["empty", "error"])
def test_invalidated_inputs_stop_publishing_before_and_after_recalculation(market, clock, kind, failure):
    active, tracked_index = seed_active(market), seed_index(market)
    market.stock_fetch.return_value = {"600000": stock()}
    market.index_fetch.return_value = {"1.000300": index()}
    asyncio.run(market.prices.refresh_prices({"600000"}))
    asyncio.run(market.prices.refresh_index_prices(["1.000300"]))
    assert set(market.engine.estimate_all()) == {active, tracked_index}
    clock.now += timedelta(seconds=20)
    if kind == "stock":
        fetch, refresh, args = market.stock_fetch, market.prices.refresh_prices, {"600000"}
        invalid, survivor = active, tracked_index
    else:
        fetch, refresh, args = market.index_fetch, market.prices.refresh_index_prices, ["1.000300"]
        invalid, survivor = tracked_index, active
    if failure == "error":
        fetch.side_effect = DataSourceError("test", "offline")
        with pytest.raises(DataSourceError):
            asyncio.run(refresh(args))
    else:
        fetch.return_value = {}
        asyncio.run(refresh(args))
    assert market.engine.get_estimation(invalid) is None
    assert set(market.engine.get_all_estimations()) == {survivor}
    assert set(market.engine.estimate_all()) == {survivor}


def test_removed_funds_and_lost_holdings_are_dropped_on_recalculation(market):
    active, tracked_index = seed_active(market), seed_index(market)
    market.prices._cache["600000"] = stock()
    market.prices._index_cache["1.000300"] = index()
    assert len(market.engine.estimate_all()) == 2
    market.holdings.holdings_index[active] = []
    market.engine.unregister_index_fund(tracked_index)
    assert market.engine.estimate_all() == {}
    assert market.engine.get_all_estimations() == {}


def test_recomputation_does_not_renew_quote_or_estimation_timestamp(market, clock):
    active, tracked_index = seed_active(market), seed_index(market)
    market.prices._cache["600000"] = stock()
    market.prices._index_cache["1.000300"] = index()
    first_time = clock.now
    assert len(market.engine.estimate_all()) == 2
    clock.now += timedelta(minutes=4)
    assert {est.timestamp for est in market.engine.estimate_all().values()} == {first_time}
    clock.now += timedelta(minutes=1)
    # No scheduler call: reading alone expires both estimates.
    assert market.engine.get_estimation(active) is None
    assert market.engine.get_estimation(tracked_index) is None
    assert market.engine.get_all_estimations() == {}
    assert market.engine.estimate_all() == {}


def test_active_timestamp_uses_oldest_stock_or_industry_input(market, clock):
    code = seed_active(market)
    market.engine.register_industry_index(code, "1.000932", "中证消费")
    first_time = clock.now
    market.index_fetch.return_value = {"1.000932": index("1.000932", 3.0)}
    asyncio.run(market.prices.refresh_index_prices(["1.000932"]))
    clock.now += timedelta(minutes=1)
    stock_time = clock.now
    market.stock_fetch.return_value = {"600000": stock()}
    asyncio.run(market.prices.refresh_prices({"600000"}))
    assert market.engine.estimate_all()[code].timestamp == first_time
    clock.now += timedelta(minutes=1)
    market.index_fetch.return_value = {"1.000932": index("1.000932", 3.0)}
    asyncio.run(market.prices.refresh_index_prices(["1.000932"]))
    assert market.engine.get_estimation(code) is None  # Input changed; must recalculate.
    assert market.engine.estimate_all()[code].timestamp == stock_time


def test_failed_industry_proxy_invalidates_old_estimate_then_falls_back(market):
    code = seed_active(market)
    market.engine.register_industry_index(code, "1.000932", "中证消费")
    market.prices._cache["600000"] = stock(change=2.0)
    market.prices._index_cache["1.000932"] = index("1.000932", -2.0)
    assert market.engine.estimate_all()[code].estimated_change_pct == -0.9
    asyncio.run(market.prices.refresh_index_prices(["1.000932"]))
    assert market.engine.get_estimation(code) is None
    assert market.engine.estimate_all()[code].estimated_change_pct == 1.7


@pytest.mark.parametrize("name", [
    "科技创新", "成长精选", "价值精选", "蓝筹精选", "金融精选", "新能源", "光伏",
    "半导体", "芯片", "军工", "国防", "医药", "医疗", "互联网", "地产",
])
def test_unverified_and_generic_industry_proxies_are_not_guessed(name):
    assert _detect_industry_index(name) is None


@pytest.mark.parametrize("name,expected", [
    ("中证白酒", ("0.399997", "中证白酒")),
    ("消费精选", ("1.000932", "中证消费")),
    ("食品精选", ("1.000932", "中证消费")),
    ("银行精选", ("0.399986", "中证银行")),
    ("环保精选", ("0.399806", "中证环保")),
])
def test_retained_proxy_codes_and_labels(name, expected):
    assert _detect_industry_index(name) == expected


def test_redetection_removes_previous_bad_proxy(market):
    market.engine.register_industry_index("110011", "0.399806", "深证科技")
    market.engine.auto_detect_industry("110011", "科技成长")
    assert "110011" not in market.engine._industry_indices
    assert market.engine.get_needed_index_secids() == []


def test_api_missing_quotes_return_null_holdings_and_no_partial_estimation(api, clock):
    api.insert(Fund(code="110011", name="测试基金", fund_type="混合型", is_active=True))
    holdings_service.holdings_index["110011"] = [holding(), holding("00700", 30.0)]
    holdings_service.holdings_quarter["110011"] = "2026Q2"
    nav_service._latest_nav["110011"] = 1.0
    nav_service._base_dates["110011"] = market_calendar.previous_trading_date()
    nav_service._published_dates["110011"] = market_calendar.previous_trading_date()
    price_service._cache["600000"] = stock()
    price_service.last_refresh = clock.now
    assert estimation_engine.estimate_all() == {}
    response = api.client.get("/api/v1/funds/110011/holdings")
    assert response.status_code == 200
    items = {item["stock_code"]: item for item in response.json()}
    assert items["600000"]["contribution"] == pytest.approx(0.4)
    for field in ("current_price", "change_pct", "contribution"):
        assert items["00700"][field] is None
    assert api.client.get("/api/v1/estimation/110011").status_code == 404
    assert api.client.get("/api/v1/estimation").json() == []
    listed = api.client.get("/api/v1/funds").json()[0]
    for field in ("estimated_nav", "estimated_change_pct", "updated_at"):
        assert listed[field] is None


@pytest.mark.parametrize("invalidation", ["expired", "empty", "failure"])
def test_api_index_only_estimate_disappears_when_its_quote_is_invalid(api, clock, invalidation):
    api.insert(Fund(code="161725", name="测试指数基金", fund_type="指数型", is_active=True))
    nav_service._latest_nav["161725"] = 2.0
    nav_service._base_dates["161725"] = market_calendar.previous_trading_date()
    nav_service._published_dates["161725"] = market_calendar.previous_trading_date()
    estimation_engine.register_index_fund("161725", "1.000300", "沪深300")
    akshare_client.fetch_index_prices.return_value = {"1.000300": index()}
    api.call(price_service.refresh_index_prices, ["1.000300"])
    estimation_engine.estimate_all()
    response = api.client.get("/api/v1/estimation/161725")
    assert response.status_code == 200 and response.json()["estimated_nav"] == 2.04
    assert response.json()["is_index_fund"] is True
    original_status = api.client.get("/api/v1/estimation/status").json()["last_price_refresh"]
    assert original_status is not None  # Index-only refresh must update status.
    if invalidation == "expired":
        clock.now += MAX_PRICE_AGE
    elif invalidation == "empty":
        akshare_client.fetch_index_prices.return_value = {}
        api.call(price_service.refresh_index_prices, ["1.000300"])
    else:
        akshare_client.fetch_index_prices.side_effect = DataSourceError("test", "offline")
        with pytest.raises(DataSourceError):
            api.call(price_service.refresh_index_prices, ["1.000300"])
    # No explicit recalculation: queries must fail closed by themselves.
    assert api.client.get("/api/v1/estimation/161725").status_code == 404
    assert api.client.get("/api/v1/estimation").json() == []
    assert api.client.get("/api/v1/funds").json()[0]["estimated_nav"] is None
    assert api.client.get("/api/v1/estimation/status").json()["last_price_refresh"] == original_status
