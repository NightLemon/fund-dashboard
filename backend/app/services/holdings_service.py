import asyncio
import logging
import re
from datetime import datetime

from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.models.fund import FundHolding
from app.services.akshare_client import akshare_client, HoldingRecord
from app.utils.market_calendar import market_now

logger = logging.getLogger(__name__)


def _quarter_key(quarter: str) -> tuple[int, int]:
    """Compare source labels and legacy labels by disclosure period, not text."""
    match = re.fullmatch(
        r"([0-9]{4})\s*(?:年\s*([1-4])\s*季度(?:\s*股票投资明细)?|[Qq]\s*([1-4]))",
        quarter.strip(),
    )
    if match is None:
        raise ValueError(f"Invalid holdings quarter: {quarter!r}")
    return int(match[1]), int(match[2] or match[3])


class HoldingsService:
    def __init__(self):
        # In-memory index: fund_code -> latest holdings
        self.holdings_index: dict[str, list[HoldingRecord]] = {}
        self.holdings_quarter: dict[str, str] = {}

    async def refresh_holdings(self, fund_code: str, db: AsyncSession) -> list[HoldingRecord]:
        year = str(market_now().year)
        records = await asyncio.to_thread(akshare_client.fetch_fund_holdings, fund_code, year)

        if not records:
            # Try previous year if current year has no data
            records = await asyncio.to_thread(akshare_client.fetch_fund_holdings, fund_code, str(int(year) - 1))

        if not records:
            logger.warning("No holdings found for %s", fund_code)
            return []

        quarter = records[0].quarter
        period = _quarter_key(quarter)
        if any(record.quarter != quarter for record in records):
            raise ValueError("Holdings response contains multiple disclosures")

        rows = (await db.scalars(
            select(FundHolding).where(FundHolding.fund_code == fund_code)
            .order_by(FundHolding.fetched_at.desc(), FundHolding.id.desc())
        )).all()
        persisted = self._latest_records(rows)
        retained = self.holdings_index.get(fund_code, [])
        if persisted and (not retained or _quarter_key(persisted[0].quarter) > _quarter_key(retained[0].quarter)):
            retained = persisted
        if retained and period < _quarter_key(retained[0].quarter):
            # A previous-year fallback is not a new disclosure. In particular,
            # hydrate a cold cache from newer DB data without writing stale rows.
            self.holdings_index[fund_code] = retained
            self.holdings_quarter[fund_code] = retained[0].quarter
            logger.warning("Ignoring older holdings for %s: %s < %s", fund_code, quarter, retained[0].quarter)
            return retained

        # Replace the selected disclosure atomically so removed stocks do not
        # reappear after restart, including equivalent legacy quarter labels.
        replaced_quarters = {quarter} | {row.quarter for row in rows if _quarter_key(row.quarter) == period}
        await db.execute(delete(FundHolding).where(
            FundHolding.fund_code == fund_code,
            FundHolding.quarter.in_(replaced_quarters),
        ))
        for r in records:
            stmt = sqlite_insert(FundHolding).values(
                fund_code=fund_code,
                quarter=r.quarter,
                stock_code=r.stock_code,
                stock_name=r.stock_name,
                weight_pct=r.weight_pct,
                shares_held=r.shares_held,
                market_value=r.market_value,
                fetched_at=datetime.now(),
            ).on_conflict_do_update(
                index_elements=["fund_code", "quarter", "stock_code"],
                set_=dict(
                    weight_pct=r.weight_pct,
                    shares_held=r.shares_held,
                    market_value=r.market_value,
                    fetched_at=datetime.now(),
                ),
            )
            await db.execute(stmt)
        await db.commit()

        # Update in-memory index
        self.holdings_index[fund_code] = records
        self.holdings_quarter[fund_code] = records[0].quarter
        logger.info("Refreshed holdings for %s: %d stocks, quarter=%s",
                     fund_code, len(records), records[0].quarter)
        return records

    @staticmethod
    def _latest_records(rows) -> list[HoldingRecord]:
        if not rows:
            return []
        # Rows are ordered by receipt time: ties between equivalent labels use
        # the most recently stored disclosure, never a union of corrected stocks.
        latest_quarter = max(rows, key=lambda row: _quarter_key(row.quarter)).quarter
        return [
            HoldingRecord(
                stock_code=row.stock_code,
                stock_name=row.stock_name,
                weight_pct=row.weight_pct,
                shares_held=row.shares_held,
                market_value=row.market_value,
                quarter=row.quarter,
            )
            for row in rows if row.quarter == latest_quarter
        ]

    async def load_holdings_from_db(self, fund_code: str, db: AsyncSession) -> list[HoldingRecord]:
        result = await db.execute(
            select(FundHolding)
            .where(FundHolding.fund_code == fund_code)
            .order_by(FundHolding.fetched_at.desc(), FundHolding.id.desc())
        )
        records = self._latest_records(result.scalars().all())
        if not records:
            return []

        cached = self.holdings_index.get(fund_code, [])
        if cached and _quarter_key(cached[0].quarter) > _quarter_key(records[0].quarter):
            return cached
        self.holdings_index[fund_code] = records
        self.holdings_quarter[fund_code] = records[0].quarter
        return records

    async def build_index(self, fund_codes: list[str], db: AsyncSession):
        for code in fund_codes:
            await self.load_holdings_from_db(code, db)
        logger.info("Holdings index built for %d funds, %d unique stocks",
                     len(self.holdings_index), len(self.get_unique_stocks()))

    def get_unique_stocks(self) -> set[str]:
        stocks = set()
        for holdings in self.holdings_index.values():
            for h in holdings:
                stocks.add(h.stock_code)
        return stocks


holdings_service = HoldingsService()
