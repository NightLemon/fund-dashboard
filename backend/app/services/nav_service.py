import asyncio
import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.models.fund import FundNAVHistory
from app.services.akshare_client import akshare_client
from app.utils.market_calendar import market_now, is_trading_day, previous_trading_date

logger = logging.getLogger(__name__)


class NAVService:
    def __init__(self):
        self._latest_nav: dict[str, float] = {}
        self._published_nav: dict[str, float] = {}
        self._base_dates: dict[str, str] = {}
        self._published_dates: dict[str, str] = {}

    async def fetch_and_store_daily_nav(self, fund_codes: list[str], db: AsyncSession):
        today = market_now().strftime("%Y-%m-%d")
        count = 0
        for code in fund_codes:
            try:
                records = await asyncio.to_thread(akshare_client.fetch_fund_nav_history, code)
                if not records:
                    logger.warning("No NAV history for %s", code)
                    continue

                records = sorted((record for record in records if record.date <= today),
                                 key=lambda record: record.date)
                if not records:
                    raise ValueError("NAV history contains only future dates")
                # The public history API supports up to 365 observations.
                for r in records[-365:]:
                    stmt = sqlite_insert(FundNAVHistory).values(
                        fund_code=code,
                        nav_date=r.date,
                        unit_nav=r.unit_nav,
                        cumulative_nav=r.cumulative_nav,
                        daily_change_pct=r.daily_change_pct,
                        fetched_at=market_now(),
                    ).on_conflict_do_update(
                        index_elements=["fund_code", "nav_date"],
                        set_=dict(
                            unit_nav=r.unit_nav,
                            cumulative_nav=r.cumulative_nav,
                            daily_change_pct=r.daily_change_pct,
                            fetched_at=market_now(),
                        ),
                    )
                    await db.execute(stmt)
                await db.commit()
                # Reload by date from persisted history: a stale upstream snapshot
                # must not move the latest published/base caches backwards.
                await self.load_latest_nav([code], db)
                count += 1
                logger.info("NAV for %s: base=%s, published=%s", code,
                            self._base_dates.get(code), self._published_dates.get(code))
            except Exception as e:
                await db.rollback()
                logger.error("Failed to fetch NAV for %s: %s", code, e)
        logger.info("Updated daily NAV for %d/%d funds", count, len(fund_codes))

    async def load_latest_nav(self, fund_codes: list[str], db: AsyncSession):
        today = market_now().strftime("%Y-%m-%d")
        for code in fund_codes:
            latest = await db.scalar(
                select(FundNAVHistory).where(FundNAVHistory.fund_code == code)
                .where(FundNAVHistory.nav_date <= today)
                .order_by(FundNAVHistory.nav_date.desc()).limit(1)
            )
            if latest:
                self._published_nav[code] = latest.unit_nav
                self._published_dates[code] = latest.nav_date
            else:
                self._published_nav.pop(code, None)
                self._published_dates.pop(code, None)
            # Use the latest NAV strictly before today as the base.
            result = await db.execute(
                select(FundNAVHistory)
                .where(FundNAVHistory.fund_code == code)
                .where(FundNAVHistory.nav_date < today)
                .order_by(FundNAVHistory.nav_date.desc())
                .limit(1)
            )
            row = result.scalar_one_or_none()
            if row:
                self._latest_nav[code] = row.unit_nav
                self._base_dates[code] = row.nav_date
            else:
                self._latest_nav.pop(code, None)
                self._base_dates.pop(code, None)

    def get_previous_nav(self, fund_code: str) -> float | None:
        return self._latest_nav.get(fund_code)

    def get_published_nav(self, fund_code: str) -> float | None:
        return self._published_nav.get(fund_code, self._latest_nav.get(fund_code))

    def can_estimate(self, fund_code: str) -> bool:
        """Only apply today's return to the preceding trading day's NAV.

        Once today's official NAV is published, the approximate model is no
        longer authoritative. Missing/delayed QDII NAVs must not be extrapolated
        as if they were yesterday's domestic NAV.
        """
        now = market_now()
        return (
            is_trading_day(now)
            and self._base_dates.get(fund_code) == previous_trading_date(now)
            and self._published_dates.get(fund_code, "") < now.date().isoformat()
        )

    def clear_fund(self, fund_code: str) -> None:
        for cache in (self._latest_nav, self._published_nav, self._base_dates, self._published_dates):
            cache.pop(fund_code, None)

    async def get_nav_history(self, fund_code: str, days: int, db: AsyncSession) -> list[dict]:
        result = await db.execute(
            select(FundNAVHistory)
            .where(FundNAVHistory.fund_code == fund_code)
            .order_by(FundNAVHistory.nav_date.desc())
            .limit(days)
        )
        rows = result.scalars().all()
        return [
            {
                "date": r.nav_date,
                "unit_nav": r.unit_nav,
                "cumulative_nav": r.cumulative_nav,
                "daily_change_pct": r.daily_change_pct,
            }
            for r in reversed(rows)
        ]


nav_service = NAVService()
