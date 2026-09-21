import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from app.crawler.errors import CrawlError


class RetryPolicy:
    def __init__(self, max_attempts: int = 3, base_delay: float = 0.5, max_inline_delay: float = 30):
        if not isinstance(max_attempts, int) or not 1 <= max_attempts <= 3:
            raise ValueError("Retry budget must be between one and three total attempts")
        if not all(math.isfinite(v) and v >= 0 for v in (base_delay, max_inline_delay)):
            raise ValueError("Retry delays must be finite and nonnegative")
        self.max_attempts, self.base_delay, self.max_inline_delay = max_attempts, base_delay, max_inline_delay

    def delay(self, error: CrawlError, attempt: int, now: datetime) -> float | None:
        if not error.retryable or attempt >= self.max_attempts:
            return None
        delay = self.base_delay * 2 ** (attempt - 1)
        if error.retry_after:
            try:
                raw = error.retry_after.strip()
                if raw.isdigit():
                    upstream_delay = float(raw)
                else:
                    deadline = parsedate_to_datetime(raw)
                    if deadline.tzinfo is None:
                        deadline = deadline.replace(tzinfo=timezone.utc)
                    upstream_delay = max(0, (deadline - now).total_seconds())
                if math.isfinite(upstream_delay):
                    delay = max(delay, upstream_delay)
                else:
                    return None
            except (ValueError, TypeError, OverflowError):
                pass
        # Do not truncate Retry-After and hit the upstream before its deadline.
        return delay if delay <= self.max_inline_delay else None
