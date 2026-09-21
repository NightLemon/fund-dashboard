"""Offline fixtures for the real application, including its controlled lifespan.

All sessions and initialization target a per-test SQLite file. No test is allowed
to use an HTTP network transport, and the production scheduler never starts.
"""

import asyncio
from datetime import datetime
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from weakref import WeakValueDictionary

import httpx
import pytest
import requests
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.database as database
import app.main as main
from app.api import common, estimation, funds, websocket
from app.services.akshare_client import FundBasicInfo, akshare_client
from app.services.estimation_engine import estimation_engine
from app.services.holdings_service import holdings_service
from app.services.nav_service import nav_service
from app.services.price_service import price_service


@pytest.fixture(autouse=True)
def deny_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("Network access is forbidden in offline API tests")

    async def blocked_async(*args, **kwargs):
        blocked()

    monkeypatch.setattr(requests.sessions.Session, "request", blocked)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked_async)


@pytest.fixture
def clock(monkeypatch):
    """One China-local business clock; explicit per-test clock patches still win.

    Opt in through api/market so independent source parser tests keep their own
    real source dates. Advancing this clock never mutates existing quote objects.
    """
    clock = SimpleNamespace(now=datetime(2026, 9, 10, 10, 0))
    for name in (
        "app.utils.market_calendar", "app.services.nav_service",
        "app.services.price_service", "app.services.estimation_engine",
        "app.services.holdings_service", "app.services.scheduler",
        "app.api.estimation", "app.api.websocket",
    ):
        monkeypatch.setattr(import_module(name), "market_now", lambda: clock.now)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is None
            return clock.now

    # The catalog's non-market TTL still uses datetime.now(). Do not replace
    # datetime in price/NAV services: their business clock is market_now().
    monkeypatch.setattr(funds, "datetime", FrozenDateTime)
    return clock


@pytest.fixture
def api(monkeypatch, tmp_path, clock):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'api.sqlite3').as_posix()}",
        pool_size=5, max_overflow=0,
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def init_test_db():
        async with engine.begin() as connection:
            await connection.run_sync(database.Base.metadata.create_all)

    async def override_db():
        async with sessions() as session:
            yield session

    # Patch both the dependency and factories captured by the actual lifespan and
    # background initializer; merely overriding get_db would not be sufficient.
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "async_session", sessions)
    monkeypatch.setattr(main, "async_session", sessions)
    monkeypatch.setattr(funds, "async_session", sessions)
    init_db = AsyncMock(side_effect=init_test_db)
    start_scheduler = Mock()
    stop_scheduler = Mock()
    monkeypatch.setattr(main, "init_db", init_db)
    monkeypatch.setattr(main, "start_scheduler", start_scheduler)
    monkeypatch.setattr(main, "stop_scheduler", stop_scheduler)
    monkeypatch.setattr(main.app, "dependency_overrides", {
        **main.app.dependency_overrides, database.get_db: override_db,
    })

    for service, names in (
        (holdings_service, ("holdings_index", "holdings_quarter")),
        (nav_service, ("_latest_nav", "_published_nav", "_base_dates", "_published_dates")),
        (price_service, ("_cache", "_index_cache", "_stock_freshness", "_index_freshness")),
        (estimation_engine, ("_estimations", "_index_funds", "_fund_types", "_industry_indices")),
    ):
        for name in names:
            monkeypatch.setattr(service, name, {})
    monkeypatch.setattr(price_service, "last_refresh", None)
    monkeypatch.setattr(funds, "_fund_list_cache", None)
    monkeypatch.setattr(funds, "_fund_list_cache_time", None)
    monkeypatch.setattr(funds, "_fund_list_lock", asyncio.Lock())
    for name in ("_init_tasks", "_init_owners", "_init_stages", "_init_pauses"):
        monkeypatch.setattr(funds, name, {})
    monkeypatch.setattr(estimation_engine, "_initializing", set())
    monkeypatch.setattr(common, "_fund_locks", WeakValueDictionary())
    monkeypatch.setattr(websocket, "_clients", set())
    monkeypatch.setattr(websocket, "_pending_clients", set())
    monkeypatch.setattr(estimation, "is_market_open", lambda: False)
    monkeypatch.setattr(websocket, "is_market_open", lambda: False)

    # Fail closed for any new upstream method; only deterministic stubs below
    # are permitted. Production service implementations remain usable in tests.
    for name in dir(akshare_client):
        if name.startswith("fetch_"):
            monkeypatch.setattr(akshare_client, name, Mock(
                side_effect=AssertionError(f"Unexpected upstream call: {name}")
            ))
    catalog = Mock(return_value=[
        FundBasicInfo("110011", "易方达中小盘A", "混合型"),
        FundBasicInfo("000001", "华夏成长A", "混合型"),
        FundBasicInfo("161725", "招商中证白酒指数A", "指数型"),
    ])
    monkeypatch.setattr(akshare_client, "fetch_fund_list", catalog)
    monkeypatch.setattr(akshare_client, "fetch_fund_tracking_index", Mock(return_value=None))
    monkeypatch.setattr(akshare_client, "fetch_fund_holdings", Mock(return_value=[]))
    monkeypatch.setattr(akshare_client, "fetch_fund_nav_history", Mock(return_value=[]))
    monkeypatch.setattr(akshare_client, "fetch_stock_prices_batch", Mock(return_value={}))
    monkeypatch.setattr(akshare_client, "fetch_index_prices", Mock(return_value={}))

    real_init = funds._init_fund_data
    init_fund = AsyncMock()
    monkeypatch.setattr(funds, "_init_fund_data", init_fund)

    async def insert(rows):
        async with sessions() as session:
            session.add_all(rows)
            await session.commit()

    with TestClient(main.app) as client:
        assert client.portal is not None
        env = SimpleNamespace(
            client=client, call=client.portal.call, sessions=sessions, clock=clock,
            insert=lambda *rows: client.portal.call(insert, rows),
            catalog=catalog, init_fund=init_fund, real_init=real_init,
            init_db=init_db, start_scheduler=start_scheduler,
            stop_scheduler=stop_scheduler, app=main.app,
        )
        try:
            yield env
        finally:
            client.portal.call(funds.shutdown_fund_initializers)
            client.portal.call(engine.dispose)
    stop_scheduler.assert_called_once()