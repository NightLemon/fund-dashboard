"""Injectable process-local and Redis-atomic domain token buckets."""

import asyncio
import math
import time
import re
from collections.abc import Awaitable, Callable
from typing import Protocol


class RateLimiter(Protocol):
    async def acquire(self) -> None: ...


class TokenBucket:
    def __init__(self, rate: float, capacity: int = 1, *,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        if not math.isfinite(rate) or rate <= 0 or not isinstance(capacity, int) or capacity < 1:
            raise ValueError("rate and integer capacity must be positive")
        self.rate, self.capacity = rate, capacity
        self._clock, self._sleep = clock, sleep
        self._tokens = float(capacity)
        self._last = clock()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = self._clock()
                self._tokens = min(self.capacity, self._tokens + max(0, now - self._last) * self.rate)
                self._last = now
                if self._tokens >= 1:
                    self._tokens -= 1
                    return
                await self._sleep((1 - self._tokens) / self.rate)


REDIS_BUCKET_SCRIPT = """
local rate = tonumber(ARGV[1])
local capacity = tonumber(ARGV[2])
local stamp = redis.call('TIME')
local now = tonumber(stamp[1]) * 1000 + math.floor(tonumber(stamp[2]) / 1000)
local state = redis.call('HMGET', KEYS[1], 'tokens', 'last')
local tokens = tonumber(state[1]) or capacity
local last = tonumber(state[2]) or now
tokens = math.min(capacity, tokens + math.max(0, now - last) * rate / 1000)
local allowed = 0
local wait = 0
if tokens >= 1 then
    tokens = tokens - 1
    allowed = 1
else
    wait = math.ceil((1 - tokens) * 1000 / rate)
end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'last', now)
redis.call('PEXPIRE', KEYS[1], tonumber(ARGV[3]))
return {allowed, wait}
"""


class RedisTokenBucket:
    """One atomic server-clock bucket shared by every worker for this hostname.

    Client-side sleeping does not reserve tokens. Every waiter must re-enter the
    atomic script, so a delayed or competing worker cannot oversubscribe quota.
    """

    def __init__(self, redis, domain: str, rate: float, capacity: int = 1, *,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        if not math.isfinite(rate) or rate <= 0 or not isinstance(capacity, int) or capacity < 1:
            raise ValueError("rate and integer capacity must be positive")
        if not isinstance(domain, str) or len(domain) > 253 or not re.fullmatch(r"[a-z0-9.-]+|[a-f0-9:]+", domain):
            raise ValueError("Limiter keys accept a canonical hostname only")
        self.redis, self.rate, self.capacity, self._sleep = redis, rate, capacity, sleep
        self.key = f"crawler:domain-bucket:v1:{domain}"
        self.ttl_ms = max(1000, math.ceil(capacity / rate * 2000))

    async def acquire(self) -> None:
        from app.crawler.contracts import ErrorCategory
        from app.crawler.errors import CrawlError, is_transient_infrastructure_error
        while True:
            try:
                allowed, wait_ms = await self.redis.eval(REDIS_BUCKET_SCRIPT, 1, self.key,
                                                        self.rate, self.capacity, self.ttl_ms)
                if int(allowed) == 1:
                    return
                delay = float(wait_ms) / 1000
                if not math.isfinite(delay) or delay <= 0:
                    raise ValueError("Invalid quota reply")
            except Exception as exc:
                if is_transient_infrastructure_error(exc):
                    # Let the queue retry an outage without recording an upstream
                    # policy failure or consuming a network fetch attempt.
                    raise
                raise CrawlError(ErrorCategory.RATE_LIMIT, "Distributed quota backend unavailable", blocked=True) from exc
            await self._sleep(delay)
