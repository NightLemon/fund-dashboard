import asyncio
import logging
from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.database import async_session
from app.models.fund import Fund, EstimationSnapshot
from app.services.estimation_engine import estimation_engine
from app.services.holdings_service import holdings_service
from app.services.nav_service import nav_service
from app.services.price_service import price_service
from app.utils.market_calendar import is_near_market_hours, is_trading_day
from app.config import settings

logger = logging.getLogger(__name__)

scheduler = AsyncIOScheduler()


async def _get_active_fund_codes() -> list[str]:
    async with async_session() as db:
        result = await db.execute(
            select(Fund.code).where(Fund.is_active == True)
        )
        return [r[0] for r in result.all()]


async def refresh_prices_job():
    if not is_near_market_hours():
        return

    needed = holdings_service.get_unique_stocks()
    if not needed and not estimation_engine.get_needed_index_secids():
        return

    if needed:
        await price_service.refresh_prices(needed)

    # Also refresh index prices for index/ETF feeder funds
    index_secids = estimation_engine.get_needed_index_secids()
    if index_secids:
        await price_service.refresh_index_prices(index_secids)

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

    now = datetime.now()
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

    async with async_session() as db:
        await nav_service.fetch_and_store_daily_nav(codes, db)


async def check_holdings_job():
    codes = await _get_active_fund_codes()
    if not codes:
        return

    async with async_session() as db:
        for code in codes:
            await holdings_service.refresh_holdings(code, db)

    # Rebuild unique stocks set after holdings update
    await price_service.refresh_prices(holdings_service.get_unique_stocks())


async def cleanup_snapshots_job():
    from datetime import timedelta
    cutoff = datetime.now() - timedelta(days=30)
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
        hour="18,20,22", minute=5,
        id="fetch_daily_nav",
    )
    scheduler.add_job(
        check_holdings_job, "cron",
        day_of_week="mon", hour=8,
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
