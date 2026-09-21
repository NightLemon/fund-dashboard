import asyncio
import logging
from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.database import async_session
from app.api.common import fund_lock
from app.models.fund import Fund, EstimationSnapshot
from app.services.estimation_engine import estimation_engine
from app.services.holdings_service import holdings_service
from app.services.nav_service import nav_service
from app.services.price_service import price_service
from app.utils.market_calendar import (
    is_near_market_hours, is_trading_day, market_now, MARKET_TIMEZONE,
)
from app.config import settings

logger = logging.getLogger(__name__)

scheduler = AsyncIOScheduler(timezone=MARKET_TIMEZONE)


async def _get_active_fund_codes(*, code: str | None = None) -> list[str]:
    async with async_session() as db:
        query = select(Fund.code).where(Fund.is_active == True)
        if code is not None:
            query = query.where(Fund.code == code)
        result = await db.execute(query)
        return [r[0] for r in result.all()]


async def refresh_prices_job():
    if not is_near_market_hours():
        return

    # Promote yesterday's newly published NAV before today's first quote. Merely
    # fetching NAV in the evening otherwise leaves the base one day behind.
    codes = await _get_active_fund_codes()
    for code in codes:
        async with fund_lock(code):
            try:
                if not await _get_active_fund_codes(code=code):
                    continue
                async with async_session() as db:
                    await nav_service.load_latest_nav([code], db)
            except Exception:
                # Estimation validates NAV dates; a DB outage must not prevent
                # independent quote sources from recovering for other funds.
                logger.exception("NAV reload failed for %s; continuing with quotes", code)

    needed = holdings_service.get_unique_stocks()
    if not needed and not estimation_engine.get_needed_index_secids():
        return

    if needed:
        try:
            await price_service.refresh_prices(needed)
        except Exception:
            logger.exception("Stock refresh failed; continuing with index refresh")

    # Also refresh index prices for index/ETF feeder funds
    index_secids = estimation_engine.get_needed_index_secids()
    if index_secids:
        try:
            await price_service.refresh_index_prices(index_secids)
        except Exception:
            logger.exception("Index refresh failed; invalidating unavailable estimates")

    estimation_engine.estimate_all()

    # Broadcast via WebSocket
    from app.api.websocket import broadcast_estimations
    await broadcast_estimations()


async def save_snapshots_job():
    if not is_near_market_hours():
        return

    estimations = estimation_engine.get_all_estimations()
    if not estimations:
        return

    now = market_now()
    async with async_session() as db:
        for code, est in estimations.items():
            stmt = sqlite_insert(EstimationSnapshot).values(
                fund_code=code,
                snapshot_time=now,
                estimated_nav=est.estimated_nav,
                estimated_change_pct=est.estimated_change_pct,
                base_nav=est.base_nav,
            ).on_conflict_do_update(
                index_elements=["fund_code", "snapshot_time"],
                set_=dict(
                    estimated_nav=est.estimated_nav,
                    estimated_change_pct=est.estimated_change_pct,
                    base_nav=est.base_nav,
                ),
            )
            await db.execute(stmt)
        await db.commit()
    logger.debug("Saved %d estimation snapshots", len(estimations))


async def fetch_daily_nav_job():
    if not is_trading_day():
        return

    codes = await _get_active_fund_codes()
    if not codes:
        return

    for code in codes:
        async with fund_lock(code):
            try:
                async with async_session() as db:
                    fund = await db.get(Fund, code)
                    if fund and fund.is_active:
                        await nav_service.fetch_and_store_daily_nav([code], db)
            except Exception:
                logger.exception("Daily NAV refresh failed for %s; continuing", code)


async def check_holdings_job():
    codes = await _get_active_fund_codes()
    if not codes:
        return

    for code in codes:
        async with fund_lock(code):
            try:
                async with async_session() as db:
                    fund = await db.get(Fund, code)
                    if fund and fund.is_active:
                        await holdings_service.refresh_holdings(code, db)
            except Exception:
                logger.exception("Holdings refresh failed for %s; continuing", code)

    # Rebuild unique stocks set after holdings update
    try:
        await price_service.refresh_prices(holdings_service.get_unique_stocks())
    except Exception:
        logger.exception("Post-holdings quote refresh failed")
    estimation_engine.estimate_all()


async def cleanup_snapshots_job():
    from datetime import timedelta
    cutoff = market_now() - timedelta(days=30)
    async with async_session() as db:
        await db.execute(
            EstimationSnapshot.__table__.delete().where(
                EstimationSnapshot.snapshot_time < cutoff
            )
        )
        await db.commit()
    logger.info("Cleaned up snapshots older than 30 days")


def start_scheduler():
    scheduler.add_job(
        refresh_prices_job, "interval",
        seconds=settings.price_refresh_interval,
        id="refresh_prices",
    )
    scheduler.add_job(
        save_snapshots_job, "interval",
        seconds=settings.snapshot_interval,
        id="save_snapshots",
    )
    scheduler.add_job(
        fetch_daily_nav_job, "cron",
        hour=",".join(map(str, settings.nav_fetch_hours)), minute=5,
        id="fetch_daily_nav",
    )
    scheduler.add_job(
        check_holdings_job, "cron",
        day_of_week=settings.holdings_check_day, hour=8,
        id="check_holdings",
    )
    scheduler.add_job(
        cleanup_snapshots_job, "cron",
        hour=0, minute=30,
        id="cleanup_snapshots",
    )
    scheduler.start()
    logger.info("Scheduler started with %d jobs", len(scheduler.get_jobs()))


def stop_scheduler():
    scheduler.shutdown(wait=False)
    logger.info("Scheduler stopped")
