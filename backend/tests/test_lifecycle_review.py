"""Event-driven lifecycle regressions; real SQLite sessions and service stages.

No sleeps/polling and no network. The engine's begin/end initialization contract
is exercised directly; this module deliberately does not emulate that contract.
"""

import asyncio
import importlib
import json
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi import HTTPException, WebSocketDisconnect
from sqlalchemy import select, text

from app.api import common, funds, websocket
from app.models.fund import Fund, FundHolding, FundNAVHistory, UserPosition
from app.services import scheduler
from app.services.akshare_client import HoldingRecord, IndexInfo, IndexPrice, NAVRecord, akshare_client
from app.services.estimation_engine import FundEstimation, estimation_engine
from app.services.holdings_service import HoldingsService, holdings_service
from app.services.nav_service import nav_service
from app.services.price_service import price_service
from app.utils import market_calendar


CODE = "110011"
OTHER = "000001"
ROOT = "/api/v1"


@pytest.mark.parametrize("label", ["2026年2季度股票投资明细", "2026年2季度 股票投资明细", "2026Q2"])
def test_original_akshare_quarter_labels_remain_readable(label):
    from app.services.holdings_service import _quarter_key
    assert _quarter_key(label) == (2026, 2)


def holding(quarter="2026Q2", stock="600000"):
    return HoldingRecord(stock, f"股票{stock}", 10, None, None, quarter)


def stored(quarter, stock="600000", **kwargs):
    kwargs.setdefault("fetched_at", market_calendar.market_now())
    return FundHolding(
        fund_code=CODE, quarter=quarter, stock_code=stock,
        stock_name=f"股票{stock}", weight_pct=10, **kwargs,
    )


async def wait(event):
    await asyncio.wait_for(event.wait(), timeout=2)


async def stop(*tasks):
    for task in tasks:
        if task is not None and not task.done():
            task.cancel()
    await asyncio.gather(*(task for task in tasks if task is not None), return_exceptions=True)


class ControlledSocket:
    def __init__(self, *, fail_accept=False):
        self.accept_started = asyncio.Event()
        self.release_accept = asyncio.Event()
        self.receiving = asyncio.Event()
        self.closed = asyncio.Event()
        self.disconnect = asyncio.Event()
        self.accepted = False
        self.fail_accept = fail_accept
        self.close_code = None
        self.sent = []

    async def accept(self):
        self.accept_started.set()
        await self.release_accept.wait()
        if self.fail_accept:
            raise RuntimeError("handshake failed")
        self.accepted = True

    async def receive_text(self):
        self.receiving.set()
        await self.disconnect.wait()
        raise WebSocketDisconnect()

    async def send_text(self, payload):
        assert self.accepted, "broadcast reached a pending handshake"
        self.sent.append(json.loads(payload))

    async def close(self, *, code, reason):
        self.close_code = code
        self.closed.set()


def test_ws_broadcast_during_handshake_keeps_subscription(api):
    async def scenario():
        ws = ControlledSocket()
        task = asyncio.create_task(websocket.websocket_endpoint(ws))
        try:
            await wait(ws.accept_started)
            assert ws in websocket._pending_clients and ws not in websocket._clients
            await websocket.broadcast_estimations()
            assert not ws.sent
            ws.release_accept.set()
            await wait(ws.receiving)
            assert ws not in websocket._pending_clients and ws in websocket._clients
            await websocket.broadcast_estimations()
            assert len(ws.sent) == 1 and ws.sent[0]["type"] == "estimation_update"
            ws.disconnect.set()
            await asyncio.wait_for(task, timeout=2)
            assert not websocket._clients and not websocket._pending_clients
        finally:
            await stop(task)
    api.call(scenario)


def test_ws_capacity_counts_concurrent_pending_and_ready_clients(api, monkeypatch):
    monkeypatch.setattr(websocket, "_MAX_WS_CLIENTS", 2)

    async def scenario():
        first, failed, rejected = ControlledSocket(), ControlledSocket(fail_accept=True), ControlledSocket()
        tasks = [asyncio.create_task(websocket.websocket_endpoint(ws)) for ws in (first, failed, rejected)]
        try:
            await asyncio.gather(wait(first.accept_started), wait(failed.accept_started), wait(rejected.closed))
            assert websocket._pending_clients == {first, failed}
            assert not websocket._clients
            assert rejected.close_code == 1013 and not rejected.accept_started.is_set()
            await websocket.broadcast_estimations()
            first.release_accept.set()
            await wait(first.receiving)
            fourth = ControlledSocket()
            await websocket.websocket_endpoint(fourth)
            assert fourth.close_code == 1013  # One ready + one pending fills quota.
            failed.release_accept.set()
            await asyncio.wait_for(tasks[1], timeout=2)
            assert failed not in websocket._pending_clients
            replacement = ControlledSocket()
            tasks.append(asyncio.create_task(websocket.websocket_endpoint(replacement)))
            await wait(replacement.accept_started)
            assert websocket._clients == {first}
            assert websocket._pending_clients == {replacement}
        finally:
            await stop(*tasks)
        assert not websocket._clients and not websocket._pending_clients
    api.call(scenario)


@pytest.mark.parametrize("failure", ["raise", "cancel"])
def test_ws_accept_failure_or_cancellation_releases_both_sets(api, failure):
    async def scenario():
        ws = ControlledSocket(fail_accept=failure == "raise")
        task = asyncio.create_task(websocket.websocket_endpoint(ws))
        try:
            await wait(ws.accept_started)
            if failure == "cancel":
                task.cancel()
            else:
                ws.release_accept.set()
            await asyncio.gather(task, return_exceptions=True)
            assert not websocket._clients and not websocket._pending_clients
        finally:
            await stop(task)
    api.call(scenario)


@pytest.mark.parametrize("newer,older", [
    ("2026Q2", "2025年4季度"),
    ("2026年2季度", "2025Q4"),
    ("2026Q3", "2026年2季度"),
])
def test_older_disclosure_preserves_seeded_newer_db_and_restart(api, monkeypatch, newer, older):
    module = importlib.import_module("app.services.holdings_service")
    monkeypatch.setattr(module, "market_now", lambda: datetime(2026, 9, 10))
    api.insert(stored(newer), stored("2025Q3", "000001"))
    queried = []

    def fetch(code, year):
        queried.append(year)
        return [holding(older, "600001")] if older.startswith(year) else []

    monkeypatch.setattr(akshare_client, "fetch_fund_holdings", fetch)

    async def scenario():
        async with api.sessions() as db:
            before = (await db.execute(select(
                FundHolding.id, FundHolding.quarter, FundHolding.stock_code, FundHolding.fetched_at,
            ).order_by(FundHolding.id))).all()
            result = await holdings_service.refresh_holdings(CODE, db)
            assert [(row.stock_code, row.quarter) for row in result] == [("600000", newer)]
            assert holdings_service.holdings_quarter[CODE] == newer
            after = (await db.execute(select(
                FundHolding.id, FundHolding.quarter, FundHolding.stock_code, FundHolding.fetched_at,
            ).order_by(FundHolding.id))).all()
            assert after == before
        async with api.sessions() as db:
            restarted = HoldingsService()
            assert await restarted.load_holdings_from_db(CODE, db) == result
    api.call(scenario)
    assert queried == (["2026", "2025"] if older.startswith("2025") else ["2026"])


def test_fallback_does_not_downgrade_newer_memory(api, monkeypatch):
    api.insert(stored("2025Q4"))
    cached = [holding("2026年2季度", "600001")]
    holdings_service.holdings_index[CODE] = cached
    holdings_service.holdings_quarter[CODE] = cached[0].quarter
    monkeypatch.setattr(akshare_client, "fetch_fund_holdings", lambda *_: [holding("2025Q4")])

    async def scenario():
        async with api.sessions() as db:
            assert await holdings_service.refresh_holdings(CODE, db) is cached
            rows = (await db.scalars(select(FundHolding))).all()
            assert [(row.quarter, row.stock_code) for row in rows] == [("2025Q4", "600000")]
    api.call(scenario)
    assert holdings_service.holdings_index[CODE] is cached
    assert holdings_service.holdings_quarter[CODE] == "2026年2季度"


@pytest.mark.parametrize("failure", ["empty", "error"])
def test_empty_or_failed_holdings_keeps_history_and_cache(api, monkeypatch, failure):
    api.insert(stored("2026Q2"), stored("2025Q4", "000001"))
    cached = [holding()]
    holdings_service.holdings_index[CODE] = cached
    holdings_service.holdings_quarter[CODE] = "2026Q2"

    def fetch(*_):
        if failure == "error":
            raise RuntimeError("upstream unavailable")
        return []

    monkeypatch.setattr(akshare_client, "fetch_fund_holdings", fetch)

    async def scenario():
        async with api.sessions() as db:
            if failure == "error":
                with pytest.raises(RuntimeError):
                    await holdings_service.refresh_holdings(CODE, db)
            else:
                assert await holdings_service.refresh_holdings(CODE, db) == []
            rows = (await db.scalars(select(FundHolding))).all()
            assert len(rows) == 2
            assert {row.quarter for row in rows} == {"2026Q2", "2025Q4"}
        assert holdings_service.holdings_index[CODE] is cached
    api.call(scenario)


def test_cold_load_orders_mixed_quarter_labels_by_period(api):
    api.insert(
        stored("2026Q2"),
        stored("2026年1季度", "000001", fetched_at=api.clock.now + timedelta(days=1)),
    )

    async def scenario():
        async with api.sessions() as db:
            assert await HoldingsService().load_holdings_from_db(CODE, db) == [holding()]
    api.call(scenario)


def test_equivalent_quarter_correction_replaces_legacy_rows(api, monkeypatch):
    api.insert(
        stored("2026Q2"), stored("2026年2季度", "600001"),
        stored("2026年1季度", "000001", fetched_at=api.clock.now + timedelta(days=1)),
    )
    monkeypatch.setattr(akshare_client, "fetch_fund_holdings", lambda *_: [holding("2026年2季度", "00700")])

    async def scenario():
        async with api.sessions() as db:
            await holdings_service.refresh_holdings(CODE, db)
        async with api.sessions() as db:
            restarted = HoldingsService()
            assert await restarted.load_holdings_from_db(CODE, db) == [holding("2026年2季度", "00700")]
            rows = (await db.scalars(select(FundHolding))).all()
            assert {(row.quarter, row.stock_code) for row in rows} == {
                ("2026年2季度", "00700"), ("2026年1季度", "000001"),
            }
    api.call(scenario)


class ObservedLock(asyncio.Lock):
    """Signal actual contention, rather than guessing task progress with sleeps."""
    def __init__(self):
        super().__init__()
        self.waiters = {}

    async def acquire(self):
        if (event := self.waiters.get(asyncio.current_task())) is not None:
            event.set()
        return await super().acquire()


@pytest.mark.parametrize("peer_kind", ["manual", "scheduler"])
def test_init_holdings_serializes_same_fund_but_not_other_funds(api, monkeypatch, peer_kind):
    api.insert(Fund(code=CODE, name="第一只"), Fund(code=OTHER, name="第二只"))
    monkeypatch.setattr(scheduler, "async_session", api.sessions)
    monkeypatch.setattr(akshare_client, "fetch_fund_holdings", lambda *_: [holding()])
    real_refresh = holdings_service.refresh_holdings

    async def scenario():
        entered, release, contending, other_finished = (asyncio.Event() for _ in range(4))
        lock = ObservedLock()
        common._fund_locks[CODE] = lock
        inflight = set()
        order = []

        async def refresh(code, db):
            assert code not in inflight, "same-fund holdings writers overlapped"
            inflight.add(code)
            try:
                if code == CODE:
                    if asyncio.current_task() is initializer:
                        order.append("init")
                        entered.set()
                        await release.wait()
                    else:
                        order.append("peer")
                result = await real_refresh(code, db)
                if code == OTHER:
                    other_finished.set()
                return result
            finally:
                inflight.discard(code)

        monkeypatch.setattr(holdings_service, "refresh_holdings", refresh)
        initializer = asyncio.create_task(api.real_init(CODE))
        peer = other = None
        try:
            await wait(entered)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as client:
                peer = asyncio.create_task(
                    client.post(ROOT + f"/funds/{CODE}/refresh-holdings")
                    if peer_kind == "manual" else scheduler.check_holdings_job()
                )
                lock.waiters[peer] = contending
                await wait(contending)
                assert order == ["init"]
                other = asyncio.create_task(api.real_init(OTHER))
                await asyncio.wait_for(other, timeout=2)
                assert other_finished.is_set() and not initializer.done()
                release.set()
                _, result = await asyncio.wait_for(asyncio.gather(initializer, peer), timeout=2)
                if peer_kind == "manual":
                    assert result.status_code == 200
                assert order == ["init", "peer"]
        finally:
            release.set()
            await stop(initializer, peer, other)
    api.call(scenario)


@pytest.mark.parametrize("job_name", ["fetch_daily_nav_job", "refresh_prices_job"])
def test_scheduled_nav_uses_same_stage_lock(api, monkeypatch, job_name):
    api.insert(Fund(code=CODE, name="NAV阶段"))
    monkeypatch.setattr(scheduler, "async_session", api.sessions)
    monkeypatch.setattr(scheduler, "is_trading_day", lambda: True)
    monkeypatch.setattr(scheduler, "is_near_market_hours", lambda: True)
    real_fetch = nav_service.fetch_and_store_daily_nav
    real_load = nav_service.load_latest_nav

    async def scenario():
        entered, release, contending = (asyncio.Event() for _ in range(3))
        lock = ObservedLock()
        common._fund_locks[CODE] = lock
        active = False
        peer_ran = False

        async def guarded(real, codes, db):
            nonlocal active, peer_ran
            assert not active, "NAV reload/fetch overlapped an initialization stage"
            active = True
            try:
                if asyncio.current_task() is initializer:
                    entered.set()
                    await release.wait()
                else:
                    peer_ran = True
                return await real(codes, db)
            finally:
                active = False

        async def fetch(codes, db):
            return await guarded(real_fetch, codes, db)

        async def load(codes, db):
            return await guarded(real_load, codes, db)

        monkeypatch.setattr(nav_service, "fetch_and_store_daily_nav", fetch)
        monkeypatch.setattr(nav_service, "load_latest_nav", load)
        initializer = asyncio.create_task(api.real_init(CODE))
        peer = None
        try:
            await wait(entered)
            peer = asyncio.create_task(getattr(scheduler, job_name)())
            lock.waiters[peer] = contending
            await wait(contending)
            assert not peer_ran
            release.set()
            await asyncio.wait_for(asyncio.gather(initializer, peer), timeout=2)
            assert peer_ran
        finally:
            release.set()
            await stop(initializer, peer)
    api.call(scenario)


def test_delete_with_position_does_not_cancel_a_blocked_locked_stage(api, monkeypatch):
    api.insert(Fund(code=CODE, name="有持仓"), UserPosition(fund_code=CODE, shares=1, avg_cost=1))
    real_refresh = holdings_service.refresh_holdings

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()

        async def refresh(code, db):
            entered.set()
            await release.wait()
            return await real_refresh(code, db)

        monkeypatch.setattr(holdings_service, "refresh_holdings", refresh)
        monkeypatch.setattr(funds, "_init_fund_data", api.real_init)
        funds._start_fund_init(CODE)
        task = funds._init_tasks[CODE]
        try:
            await wait(entered)
            async with api.sessions() as db:
                with pytest.raises(HTTPException) as exc:
                    await asyncio.wait_for(funds.remove_fund(CODE, db), timeout=2)
                assert exc.value.status_code == 409
            assert not task.done() and not task.cancelling()
            assert CODE in estimation_engine._initializing
            assert CODE not in funds._init_pauses
            release.set()
            await asyncio.wait_for(task, timeout=2)
        finally:
            release.set()
            await stop(task)
    api.call(scenario)


@pytest.mark.parametrize("create_position_during_join", [False, True])
def test_delete_joins_outside_lock_and_rechecks_positions(api, monkeypatch, create_position_during_join):
    api.insert(Fund(code=CODE, name="删除竞态"))

    async def scenario():
        entered, cleaning, release_cleanup = (asyncio.Event() for _ in range(3))

        async def blocked_refresh(code, db):
            entered.set()
            await asyncio.Event().wait()

        async def initialize(code):
            try:
                await api.real_init(code)
            finally:
                # This runs AFTER the real stage unwinds. Holding fund_lock while
                # joining this task would deadlock, even after task.cancel().
                async with common.fund_lock(code):
                    nav_service._latest_nav[code] = 2
                    cleaning.set()
                await release_cleanup.wait()

        monkeypatch.setattr(holdings_service, "refresh_holdings", blocked_refresh)
        monkeypatch.setattr(funds, "_init_fund_data", initialize)
        funds._start_fund_init(CODE)
        task = funds._init_tasks[CODE]
        removing = None
        try:
            await wait(entered)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as client:
                removing = asyncio.create_task(client.delete(ROOT + f"/funds/{CODE}"))
                await wait(cleaning)
                assert not removing.done()
                if create_position_during_join:
                    response = await client.post(ROOT + "/portfolio", json={
                        "fund_code": CODE, "shares": 1, "avg_cost": 1,
                    })
                    assert response.status_code == 201
                release_cleanup.set()
                response = await asyncio.wait_for(removing, timeout=2)
                assert response.status_code == (409 if create_position_during_join else 200)
                assert task.cancelled() and CODE not in funds._init_tasks
                assert CODE not in estimation_engine._initializing
                async with api.sessions() as db:
                    fund = await db.get(Fund, CODE)
                    assert fund.is_active is create_position_during_join
                if not create_position_during_join:
                    assert CODE not in nav_service._latest_nav
        finally:
            release_cleanup.set()
            await stop(task, removing)
    api.call(scenario)


def test_delete_rechecks_if_borrowed_stage_ends_during_preflight(api, monkeypatch):
    api.insert(Fund(code=CODE, name="阶段退出竞态"))

    async def scenario():
        entered, release, stage_exited = (asyncio.Event() for _ in range(3))

        class StageLock(asyncio.Lock):
            def release(self):
                super().release()
                if asyncio.current_task() is initializer and entered.is_set():
                    stage_exited.set()

        lock = StageLock()
        common._fund_locks[CODE] = lock

        async def refresh(code, db):
            entered.set()
            await release.wait()
            return []

        monkeypatch.setattr(holdings_service, "refresh_holdings", refresh)
        monkeypatch.setattr(funds, "_init_fund_data", api.real_init)
        funds._start_fund_init(CODE)
        initializer = funds._init_tasks[CODE]
        try:
            await wait(entered)
            async with api.sessions() as db:
                real_scalar = db.scalar
                reads = 0

                async def scalar(statement):
                    nonlocal reads
                    result = await real_scalar(statement)
                    reads += 1
                    if reads == 1:
                        assert result is None
                        release.set()
                        await wait(stage_exited)
                        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as client:
                            response = await client.post(ROOT + "/portfolio", json={
                                "fund_code": CODE, "shares": 1, "avg_cost": 1,
                            })
                            assert response.status_code == 201
                    return result

                monkeypatch.setattr(db, "scalar", scalar)
                with pytest.raises(HTTPException) as exc:
                    await asyncio.wait_for(funds.remove_fund(CODE, db), timeout=2)
                assert exc.value.status_code == 409 and reads == 2
                assert not initializer.cancelling()
            await asyncio.wait_for(initializer, timeout=2)
        finally:
            release.set()
            await stop(initializer)
    api.call(scenario)


def test_delete_pauses_initializer_already_queued_for_stage_lock(api, monkeypatch):
    api.insert(Fund(code=CODE, name="排队初始化"))

    async def scenario():
        lock = ObservedLock()
        common._fund_locks[CODE] = lock
        init_waiting, delete_waiting = asyncio.Event(), asyncio.Event()
        await lock.acquire()
        holding_lock = True
        monkeypatch.setattr(funds, "_init_fund_data", api.real_init)
        funds._start_fund_init(CODE)
        task = funds._init_tasks[CODE]
        lock.waiters[task] = init_waiting

        async def remove():
            async with api.sessions() as db:
                return await funds.remove_fund(CODE, db)

        removing = None
        try:
            await wait(init_waiting)
            removing = asyncio.create_task(remove())
            lock.waiters[removing] = delete_waiting
            await wait(delete_waiting)
            lock.release()
            holding_lock = False
            assert await asyncio.wait_for(removing, timeout=2) == {"ok": True}
            assert task.cancelled()
            akshare_client.fetch_fund_tracking_index.assert_not_called()
            assert not funds._init_stages and not funds._init_pauses
        finally:
            if holding_lock:
                lock.release()
            await stop(task, removing)
    api.call(scenario)


def test_init_cancelled_before_first_instruction_cleans_publication_barrier(api):
    async def scenario():
        funds._start_fund_init(CODE)
        task = funds._init_tasks[CODE]
        assert CODE in estimation_engine._initializing
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert CODE not in estimation_engine._initializing
        assert CODE not in funds._init_tasks and CODE not in funds._init_owners
        api.init_fund.assert_not_awaited()
    api.call(scenario)


def test_old_init_callback_cannot_end_or_remove_a_new_task(api, monkeypatch):
    async def scenario():
        new_started, release = asyncio.Event(), asyncio.Event()
        calls = 0

        async def initialize(code):
            nonlocal calls
            calls += 1
            if calls == 1:
                # Enqueue replacement BEFORE this task's done callback is queued.
                asyncio.get_running_loop().call_soon(funds._start_fund_init, code)
            else:
                new_started.set()
                await release.wait()

        monkeypatch.setattr(funds, "_init_fund_data", initialize)
        funds._start_fund_init(CODE)
        old = funds._init_tasks[CODE]
        new = None
        try:
            await wait(new_started)
            new = funds._init_tasks[CODE]
            assert old.done() and new is not old and not new.done()
            assert funds._init_owners[CODE] is new
            assert CODE in estimation_engine._initializing
            release.set()
            await asyncio.wait_for(new, timeout=2)
            assert CODE not in funds._init_tasks and CODE not in estimation_engine._initializing
        finally:
            release.set()
            await stop(old, new)
    api.call(scenario)


@pytest.mark.parametrize("direct", [False, True])
def test_init_hides_partial_models_and_estimates_only_after_end(api, monkeypatch, direct):
    api.insert(Fund(code=CODE, name="指数初始化", fund_type="指数型"))
    monkeypatch.setattr(akshare_client, "fetch_fund_tracking_index", lambda _: IndexInfo("沪深300", "000300", "1.000300"))
    akshare_client.fetch_fund_nav_history.return_value = [NAVRecord("2026-09-09", 1.0)]
    akshare_client.fetch_index_prices.return_value = {
        "1.000300": IndexPrice("1.000300", "沪深300", 2.0, quote_time=api.clock.now),
    }
    real_prices = price_service.refresh_index_prices
    real_estimate = estimation_engine.estimate_all

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        estimates = []

        async def prices(secids):
            result = await real_prices(secids)
            entered.set()
            await release.wait()
            return result

        def estimate():
            estimates.append(CODE in estimation_engine._initializing)
            return real_estimate()

        monkeypatch.setattr(price_service, "refresh_index_prices", prices)
        monkeypatch.setattr(estimation_engine, "estimate_all", estimate)
        if direct:
            task = asyncio.create_task(api.real_init(CODE))
        else:
            monkeypatch.setattr(funds, "_init_fund_data", api.real_init)
            funds._start_fund_init(CODE)
            task = funds._init_tasks[CODE]
            assert CODE in estimation_engine._initializing
        try:
            await wait(entered)
            assert CODE in estimation_engine._initializing
            assert nav_service.can_estimate(CODE)
            assert price_service.get_index_change("1.000300") == 2.0
            estimation_engine._estimations[CODE] = FundEstimation(CODE, 1, 1.02, 2, 100, "2026Q2")
            assert estimation_engine.get_estimation(CODE) is None
            assert CODE not in estimation_engine.get_all_estimations()
            assert CODE not in real_estimate()
            assert not estimates
            release.set()
            await asyncio.wait_for(task, timeout=2)
            assert estimates == [False]
            assert CODE not in estimation_engine._initializing
            completed = estimation_engine.get_estimation(CODE)
            assert completed is not None and completed.estimated_nav == 1.02
        finally:
            release.set()
            await stop(task)
    api.call(scenario)


def test_parallel_initializers_complete_with_no_connection_pool_overflow(api, monkeypatch):
    engine = api.sessions.kw["bind"]
    pool = engine.pool
    assert pool._max_overflow == 0
    codes = [f"{i:06d}" for i in range(1, pool.size() + 1)]
    api.insert(*(Fund(code=code, name=f"并发{code}") for code in codes))

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        waiting = set()

        async def holdings(code, db):
            # require_active_fund already checked out this stage's connection.
            waiting.add(code)
            if len(waiting) == len(codes):
                entered.set()
            await release.wait()
            return []

        monkeypatch.setattr(holdings_service, "refresh_holdings", holdings)
        monkeypatch.setattr(funds, "_init_fund_data", api.real_init)
        for code in codes:
            funds._start_fund_init(code)
        tasks = list(funds._init_tasks.values())
        try:
            await wait(entered)
            assert pool.checkedout() == pool.size()
            assert pool.overflow() == 0
            assert estimation_engine._initializing == set(codes)
            release.set()
            await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
            assert not funds._init_tasks and not funds._init_owners
            assert not funds._init_stages and not funds._init_pauses
            assert not estimation_engine._initializing
            assert pool.checkedout() == 0
        finally:
            release.set()
            await stop(*tasks)
    api.call(scenario)


def test_nav_reload_db_failure_does_not_block_other_funds_or_quotes(api, monkeypatch):
    yesterday = market_calendar.previous_trading_date(api.clock.now)
    api.insert(
        Fund(code=OTHER, name="DB故障"), Fund(code=CODE, name="仍可重载"),
        FundNAVHistory(fund_code=CODE, nav_date=yesterday, unit_nav=1.25),
    )
    monkeypatch.setattr(scheduler, "async_session", api.sessions)
    monkeypatch.setattr(scheduler, "is_near_market_hours", lambda: True)
    holdings_service.holdings_index[CODE] = [holding()]
    estimation_engine.register_index_fund(CODE, "1.000300", "沪深300")
    real_load = nav_service.load_latest_nav
    loaded = []
    sources = []

    async def load(codes, db):
        if codes == [OTHER]:
            await db.execute(text("SELECT * FROM lifecycle_missing_table"))
        await real_load(codes, db)
        loaded.extend(codes)

    def stocks(_):
        sources.append("stocks")
        raise RuntimeError("independent stock source outage")

    def indices(_):
        sources.append("indices")
        return {}

    monkeypatch.setattr(nav_service, "load_latest_nav", load)
    monkeypatch.setattr(akshare_client, "fetch_stock_prices_batch", stocks)
    monkeypatch.setattr(akshare_client, "fetch_index_prices", indices)
    api.call(scheduler.refresh_prices_job)
    assert loaded == [CODE]
    assert sources == ["stocks", "indices"]