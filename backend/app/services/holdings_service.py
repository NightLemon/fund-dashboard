import asyncio
import logging
from datetime import datetime

from sqlalchemy import select, and_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.models.fund import FundHolding
from app.services.akshare_client import akshare_client, HoldingRecord

logger = logging.getLogger(__name__)


class HoldingsService:
    def __init__(self):
        # In-memory index: fund_code -> latest holdings
        self.holdings_index: dict[str, list[HoldingRecord]] = {}
        self.holdings_quarter: dict[str, str] = {}

    async def refresh_holdings(self, fund_code: str, db: AsyncSession) -> list[HoldingRecord]:
        year = str(datetime.now().year)
        records = await asyncio.to_thread(akshare_client.fetch_fund_holdings, fund_code, year)

        if not records:
            # Try previous year if current year has no data
            records = await asyncio.to_thread(akshare_client.fetch_fund_holdings, fund_code, str(int(year) - 1))

        if not records:
            logger.warning("No holdings found for %s", fund_code)
            return []

        # Upsert into DB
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

    async def load_holdings_from_db(self, fund_code: str, db: AsyncSession) -> list[HoldingRecord]:
        # Get the latest quarter for this fund
        result = await db.execute(
            select(FundHolding)
            .where(FundHolding.fund_code == fund_code)
            .order_by(FundHolding.fetched_at.desc())
        )
        rows = result.scalars().all()
        if not rows:
            return []

        latest_quarter = rows[0].quarter
        records = [
            HoldingRecord(
                stock_code=r.stock_code,
                stock_name=r.stock_name,
                weight_pct=r.weight_pct,
                shares_held=r.shares_held,
                market_value=r.market_value,
                quarter=r.quarter,
            )
            for r in rows if r.quarter == latest_quarter
        ]
        self.holdings_index[fund_code] = records
        self.holdings_quarter[fund_code] = latest_quarter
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
