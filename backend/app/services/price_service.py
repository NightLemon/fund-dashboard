import asyncio
import logging
from datetime import datetime, timedelta
from math import isfinite
from typing import TypeVar

from app.services.akshare_client import akshare_client, StockPrice, IndexPrice
from app.utils.market_calendar import market_now, is_trading_day

logger = logging.getLogger(__name__)

MAX_PRICE_AGE = timedelta(minutes=5)
_Price = TypeVar("_Price", StockPrice, IndexPrice)


class PriceService:
    def __init__(self):
        self._cache: dict[str, StockPrice] = {}
        self._index_cache: dict[str, IndexPrice] = {}  # secid -> IndexPrice
        # Bind receipt times to the actual quote objects as well as their keys.
        # This also tolerates legacy fixtures replacing/seeding either cache.
        self._stock_freshness: dict[str, tuple[StockPrice, datetime]] = {}
        self._index_freshness: dict[str, tuple[IndexPrice, datetime]] = {}
        # Only the most recently started refresh owns a key's next update.
        # Keep separate maps so unrelated securities/sources never wait on I/O.
        self._stock_requests: dict[str, object] = {}
        self._index_requests: dict[str, object] = {}
        self.last_refresh: datetime | None = None

    async def refresh_prices(self, needed_stocks: set[str] | None = None):
        requested = set(self._cache) if needed_stocks is None else set(needed_stocks)
        if not requested:
            return
        self._seed_legacy_freshness()
        request = self._begin_request(self._stock_requests, requested)
        try:
            prices = await asyncio.to_thread(akshare_client.fetch_stock_prices_batch, requested)
        except (Exception, asyncio.CancelledError):
            requested = self._finish_request(self._stock_requests, requested, request)
            self._discard_prices(self._cache, self._stock_freshness, requested)
            # The caller must isolate stock/index failures and still recompute.
            raise

        requested = self._finish_request(self._stock_requests, requested, request)
        if not requested:
            return
        # A partial/empty response invalidates every requested key it omitted.
        self._discard_prices(self._cache, self._stock_freshness, requested)
        prices = {
            code: price for code, price in (prices or {}).items()
            if code in requested and isinstance(price, StockPrice)
            and price.code == code and self._valid_change(price)
        }
        if not prices:
            logger.warning("No stock prices returned")
            return

        refreshed_at = market_now()
        self._cache.update(prices)
        self._stock_freshness.update({
            code: (price, refreshed_at) for code, price in prices.items()
        })
        self.last_refresh = refreshed_at
        logger.info("Refreshed %d stock prices", len(prices))

    async def refresh_index_prices(self, secids: list[str]):
        if not secids:
            return
        requested = set(secids)
        self._seed_legacy_freshness()
        request = self._begin_request(self._index_requests, requested)
        try:
            prices = await asyncio.to_thread(akshare_client.fetch_index_prices, secids)
        except (Exception, asyncio.CancelledError):
            requested = self._finish_request(self._index_requests, requested, request)
            self._discard_prices(self._index_cache, self._index_freshness, requested)
            raise

        requested = self._finish_request(self._index_requests, requested, request)
        if not requested:
            return
        self._discard_prices(self._index_cache, self._index_freshness, requested)
        prices = {
            secid: price for secid, price in (prices or {}).items()
            if secid in requested and isinstance(price, IndexPrice)
            and price.secid == secid and self._valid_change(price)
        }
        if not prices:
            logger.warning("No index prices returned")
            return

        refreshed_at = market_now()
        self._index_cache.update(prices)
        self._index_freshness.update({
            secid: (price, refreshed_at) for secid, price in prices.items()
        })
        self.last_refresh = refreshed_at
        logger.info("Refreshed %d index prices", len(prices))

    @staticmethod
    def _begin_request(requests: dict[str, object], codes: set[str]) -> object:
        request = object()
        requests.update({code: request for code in codes})
        return request

    @staticmethod
    def _finish_request(requests: dict[str, object], codes: set[str], request: object) -> set[str]:
        """Claim only keys not superseded, including after a newer failure.

        Ownership and cache updates run on the event loop without an intervening
        await; adapter threads return values and never mutate service state.
        Removing completed ownership cannot revive older requests because their
        unique token no longer matches even when the key has no active request.
        """
        owned = {code for code in codes if requests.get(code) is request}
        for code in owned:
            requests.pop(code)
        return owned

    @staticmethod
    def _valid_change(price: StockPrice | IndexPrice) -> bool:
        change = price.change_pct
        quote_time = price.quote_time
        now = market_now()
        if (
            quote_time is None or quote_time.tzinfo is not None
            or quote_time.date() != now.date() or quote_time > now
        ):
            return False
        # The current product uses the A-share calendar (15:00 close). Preserve
        # same-day closing quotes for evening estimation, with receipt TTL still
        # enforced below. Lunch/pre-open closures never exempt a stalled source,
        # and an earlier intraday quote cannot become a final quote after close.
        close_time = now.replace(hour=15, minute=0, second=0, microsecond=0)
        closing_quote = is_trading_day(now) and close_time <= quote_time <= now
        if now - quote_time >= MAX_PRICE_AGE and not closing_quote:
            return False
        return (
            isinstance(change, (int, float)) and not isinstance(change, bool)
            and isfinite(change)
            and (not isinstance(price, StockPrice) or (
                isfinite(price.price) and price.price > 0
                and isfinite(price.prev_close) and price.prev_close > 0
            ))
        )

    @staticmethod
    def _discard_prices(
        cache: dict[str, _Price],
        freshness: dict[str, tuple[_Price, datetime]],
        codes: set[str],
    ):
        for code in codes:
            cache.pop(code, None)
            freshness.pop(code, None)

    def _seed_legacy_freshness(self):
        """Freeze directly seeded quotes BEFORE any source advances last_refresh.

        Production refreshes always supply per-key times. Legacy cache fixtures
        use their existing last_refresh (or first observation time) once only;
        subsequent refreshes of other keys/sources cannot extend those times.
        """
        seeded_at = self.last_refresh or market_now()
        for cache, freshness in (
            (self._cache, self._stock_freshness),
            (self._index_cache, self._index_freshness),
        ):
            for code in freshness.keys() - cache.keys():
                freshness.pop(code, None)
            for code, price in cache.items():
                previous = freshness.get(code)
                if previous is None or previous[0] is not price:
                    freshness[code] = (price, seeded_at)

    def _get_fresh_price(
        self,
        cache: dict[str, _Price],
        freshness: dict[str, tuple[_Price, datetime]],
        code: str,
    ) -> _Price | None:
        price = cache.get(code)
        if price is None:
            freshness.pop(code, None)
            return None
        now = market_now()
        previous = freshness.get(code)
        if previous is None or previous[0] is not price:
            previous = (price, self.last_refresh or now)
            freshness[code] = previous
        age = now - previous[1]
        if not self._valid_change(price) or not timedelta(0) <= age < MAX_PRICE_AGE:
            self._discard_prices(cache, freshness, {code})
            return None
        return price

    def get_stock_price(self, code: str) -> StockPrice | None:
        return self._get_fresh_price(self._cache, self._stock_freshness, code)

    def get_stock_changes(self, codes: set[str]) -> dict[str, float]:
        return {
            code: price.change_pct
            for code in codes
            if (price := self.get_stock_price(code)) is not None
        }

    def get_stock_updated_at(self, code: str) -> datetime | None:
        if self.get_stock_price(code) is None:
            return None
        return self._stock_freshness[code][1]

    def get_index_change(self, secid: str) -> float | None:
        idx = self._get_fresh_price(self._index_cache, self._index_freshness, secid)
        return idx.change_pct if idx is not None else None

    def get_index_updated_at(self, secid: str) -> datetime | None:
        if self._get_fresh_price(self._index_cache, self._index_freshness, secid) is None:
            return None
        return self._index_freshness[secid][1]

    @property
    def cache_size(self) -> int:
        return sum(self.get_stock_price(code) is not None for code in list(self._cache))


price_service = PriceService()
