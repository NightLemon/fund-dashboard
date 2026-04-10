import asyncio
import logging
from datetime import datetime

from app.services.akshare_client import akshare_client, StockPrice, IndexPrice

logger = logging.getLogger(__name__)


class PriceService:
    def __init__(self):
        self._cache: dict[str, StockPrice] = {}
        self._index_cache: dict[str, IndexPrice] = {}  # secid -> IndexPrice
        self.last_refresh: datetime | None = None

    async def refresh_prices(self, needed_stocks: set[str] | None = None):
        if needed_stocks:
            prices = await asyncio.to_thread(akshare_client.fetch_stock_prices_batch, needed_stocks)
        else:
            prices = await asyncio.to_thread(akshare_client.fetch_stock_prices_batch, set(self._cache.keys()))

        if not prices:
            logger.warning("No stock prices returned")
            return

        self._cache.update(prices)
        self.last_refresh = datetime.now()
        logger.info("Refreshed %d stock prices", len(prices))

    async def refresh_index_prices(self, secids: list[str]):
        if not secids:
            return
        prices = await asyncio.to_thread(akshare_client.fetch_index_prices, secids)
        if prices:
            self._index_cache.update(prices)
            logger.info("Refreshed %d index prices", len(prices))

    def get_stock_price(self, code: str) -> StockPrice | None:
        return self._cache.get(code)

    def get_stock_changes(self, codes: set[str]) -> dict[str, float]:
        return {
            code: self._cache[code].change_pct
            for code in codes
            if code in self._cache
        }

    def get_index_change(self, secid: str) -> float | None:
        idx = self._index_cache.get(secid)
        return idx.change_pct if idx else None

    @property
    def cache_size(self) -> int:
        return len(self._cache)


price_service = PriceService()
