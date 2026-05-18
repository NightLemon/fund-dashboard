import asyncio
import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.models.fund import FundNAVHistory
from app.services.akshare_client import akshare_client

logger = logging.getLogger(__name__)


class NAVService:
    def __init__(self):
        self._latest_nav: dict[str, float] = {}

    async def fetch_and_store_daily_nav(self, fund_codes: list[str], db: AsyncSession):
        today = datetime.now().strftime("%Y-%m-%d")
        count = 0
        for code in fund_codes:
            try:
                records = await asyncio.to_thread(akshare_client.fetch_fund_nav_history, code)
                if not records:
                    logger.warning("No NAV history for %s", code)
                    continue

                # Store the latest few records
                for r in records[-5:]:
                    stmt = sqlite_insert(FundNAVHistory).values(
                        fund_code=code,
                        nav_date=r.date,
                        unit_nav=r.unit_nav,
                        daily_change_pct=r.daily_change_pct,
                        fetched_at=datetime.now(),
                    ).on_conflict_do_update(
                        index_elements=["fund_code", "nav_date"],
                        set_=dict(
                            unit_nav=r.unit_nav,
                            daily_change_pct=r.daily_change_pct,
                            fetched_at=datetime.now(),
                        ),
                    )
                    await db.execute(stmt)
                await db.commit()

                # _latest_nav represents PREVIOUS trading day's NAV (base for today's estimate).
                # Skip today's record if it's already been published.
                base = next((r for r in reversed(records) if r.date < today), None)
                if base is None:
                    base = records[-1]  # fallback if no historical
                self._latest_nav[code] = base.unit_nav
                count += 1
                logger.info("NAV for %s: base=%s (%.4f), latest=%s (%.4f)",
                            code, base.date, base.unit_nav, records[-1].date, records[-1].unit_nav)
            except Exception as e:
                logger.error("Failed to fetch NAV for %s: %s", code, e)
        logger.info("Updated daily NAV for %d/%d funds", count, len(fund_codes))

    async def load_latest_nav(self, fund_codes: list[str], db: AsyncSession):
        today = datetime.now().strftime("%Y-%m-%d")
        for code in fund_codes:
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

    def get_previous_nav(self, fund_code: str) -> float | None:
        return self._latest_nav.get(fund_code)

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
