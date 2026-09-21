from datetime import datetime, timedelta, timezone
import logging

logger = logging.getLogger(__name__)

MARKET_TIMEZONE = timezone(timedelta(hours=8), name="Asia/Shanghai")


def market_now() -> datetime:
    """Shanghai wall-clock time, independent of the host/container timezone."""
    return datetime.now(MARKET_TIMEZONE).replace(tzinfo=None)


def _market_time(dt: datetime | None) -> datetime:
    if dt is None:
        return market_now()
    if dt.tzinfo is not None:
        return dt.astimezone(MARKET_TIMEZONE).replace(tzinfo=None)
    return dt  # Naive caller values are explicitly China local time.

# Chinese public holidays for 2025-2026 (A-share market closed)
# Update this list annually
_HOLIDAYS = {
    # 2025
    "2025-01-01", "2025-01-28", "2025-01-29", "2025-01-30", "2025-01-31",
    "2025-02-01", "2025-02-02", "2025-02-03", "2025-02-04",
    "2025-04-04", "2025-04-05", "2025-04-06",
    "2025-05-01", "2025-05-02", "2025-05-03", "2025-05-04", "2025-05-05",
    "2025-06-01", "2025-06-02",
    "2025-10-01", "2025-10-02", "2025-10-03", "2025-10-04", "2025-10-05",
    "2025-10-06", "2025-10-07", "2025-10-08",
    # 2026
    "2026-01-01", "2026-01-02",
    "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20",
    "2026-02-21", "2026-02-22", "2026-02-23",
    "2026-04-04", "2026-04-05", "2026-04-06",
    "2026-05-01", "2026-05-02", "2026-05-03", "2026-05-04", "2026-05-05",
    "2026-06-19", "2026-06-20", "2026-06-21",
    "2026-09-25", "2026-09-26", "2026-09-27",
    "2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04", "2026-10-05",
    "2026-10-06", "2026-10-07",
}

# Morning session: 9:30 - 11:30, Afternoon session: 13:00 - 15:00
_MORNING_OPEN = (9, 30)
_MORNING_CLOSE = (11, 30)
_AFTERNOON_OPEN = (13, 0)
_AFTERNOON_CLOSE = (15, 0)


def is_trading_day(dt: datetime | None = None) -> bool:
    dt = _market_time(dt)
    if dt.weekday() >= 5:  # Saturday, Sunday
        return False
    return dt.strftime("%Y-%m-%d") not in _HOLIDAYS


def is_market_open(dt: datetime | None = None) -> bool:
    dt = _market_time(dt)
    if not is_trading_day(dt):
        return False
    t = (dt.hour, dt.minute)
    return (_MORNING_OPEN <= t <= _MORNING_CLOSE) or (_AFTERNOON_OPEN <= t <= _AFTERNOON_CLOSE)


def previous_trading_date(dt: datetime | None = None) -> str:
    previous = _market_time(dt) - timedelta(days=1)
    while not is_trading_day(previous):
        previous -= timedelta(days=1)
    return previous.date().isoformat()


def is_near_market_hours(dt: datetime | None = None) -> bool:
    """Returns True if within extended market hours (9:15 - 15:05) on a trading day."""
    dt = _market_time(dt)
    if not is_trading_day(dt):
        return False
    t = (dt.hour, dt.minute)
    return (9, 15) <= t <= (15, 5)


# Startup check: warn if current year has no holiday data
_holiday_years = {d[:4] for d in _HOLIDAYS}
_current_year = str(market_now().year)
if _current_year not in _holiday_years:
    logger.warning("No holiday data for %s — market calendar may be inaccurate. "
                    "Update _HOLIDAYS in market_calendar.py.", _current_year)
