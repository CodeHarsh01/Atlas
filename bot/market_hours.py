"""NSE market hours, trading days, and holiday calendar utilities."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Iterable, Optional

import pytz

from bot.config import BotConfig

# Standard NSE Equity holidays (YYYY-MM-DD) for 2025-2026; weekends are also skipped.
DEFAULT_NSE_HOLIDAYS: frozenset[date] = frozenset(
    {
        # 2025
        date(2025, 2, 26),  # Mahashivratri
        date(2025, 3, 14),  # Holi
        date(2025, 3, 31),  # Id-Ul-Fitr
        date(2025, 4, 10),  # Shri Mahavir Jayanti
        date(2025, 4, 14),  # Dr. Baba Saheb Ambedkar Jayanti
        date(2025, 4, 18),  # Good Friday
        date(2025, 5, 1),   # Maharashtra Day
        date(2025, 8, 15),  # Independence Day
        date(2025, 8, 27),  # Ganesh Chaturthi
        date(2025, 10, 2),  # Mahatma Gandhi Jayanti / Dussehra
        date(2025, 10, 21), # Diwali Laxmi Pujan
        date(2025, 10, 22), # Diwali Balipratipada
        date(2025, 11, 5),  # Prakash Gurpurb Sri Guru Nanak Dev Ji
        date(2025, 12, 25), # Christmas
        # 2026
        date(2026, 1, 26),  # Republic Day
        date(2026, 3, 3),   # Holi
        date(2026, 3, 20),  # Id-Ul-Fitr
        date(2026, 3, 26),  # Shri Ram Navami
        date(2026, 3, 31),  # Shri Mahavir Jayanti
        date(2026, 4, 3),   # Good Friday
        date(2026, 4, 14),  # Dr. Baba Saheb Ambedkar Jayanti
        date(2026, 5, 1),   # Maharashtra Day
        date(2026, 5, 28),  # Bakri Id
        date(2026, 6, 26),  # Muharram
        date(2026, 9, 14),  # Ganesh Chaturthi
        date(2026, 10, 2),  # Mahatma Gandhi Jayanti
        date(2026, 10, 20), # Dussehra
        date(2026, 11, 10), # Diwali Balipratipada
        date(2026, 11, 24), # Prakash Gurpurb Sri Guru Nanak Dev Ji
        date(2026, 12, 25), # Christmas
    }
)


def parse_hhmm(hhmm: str) -> time:
    """Parse 'HH:MM' string into a datetime.time object."""
    hour_s, min_s = hhmm.strip().split(":")
    return time(int(hour_s), int(min_s))


def is_trading_day(
    dt: datetime | date,
    trading_days: Iterable[int] = (0, 1, 2, 3, 4),
    holidays: Optional[frozenset[date]] = None,
) -> bool:
    """Return True if `dt` is a configured weekday and not an NSE holiday."""
    d = dt.date() if isinstance(dt, datetime) else dt
    holiday_set = DEFAULT_NSE_HOLIDAYS if holidays is None else holidays
    return d.weekday() in tuple(trading_days) and d not in holiday_set


def to_market_time(dt: datetime, timezone: str = "Asia/Kolkata") -> datetime:
    """Convert naive or aware datetime to the market's timezone."""
    tz = pytz.timezone(timezone)
    if dt.tzinfo is None:
        return tz.localize(dt)
    return dt.astimezone(tz)


def is_market_open(
    now: Optional[datetime],
    cfg: BotConfig,
    holidays: Optional[frozenset[date]] = None,
) -> bool:
    """Return True if the market is currently open on a valid trading day."""
    tz = pytz.timezone(cfg.timezone)
    local_now = datetime.now(tz) if now is None else to_market_time(now, cfg.timezone)

    if not is_trading_day(local_now, cfg.market.trading_days, holidays):
        return False

    start_t = parse_hhmm(cfg.market.session_start)
    end_t = parse_hhmm(cfg.market.session_end)
    return start_t <= local_now.time() <= end_t


def next_trading_datetime(
    now: datetime,
    target_hhmm: str,
    timezone: str = "Asia/Kolkata",
    trading_days: Iterable[int] = (0, 1, 2, 3, 4),
    holidays: Optional[frozenset[date]] = None,
) -> datetime:
    """Return the next trading day's datetime at `target_hhmm` strictly after `now`."""
    tz = pytz.timezone(timezone)
    local_now = to_market_time(now, timezone)
    target_t = parse_hhmm(target_hhmm)

    candidate_date = local_now.date()
    for _ in range(30):
        if is_trading_day(candidate_date, trading_days, holidays):
            candidate_dt = tz.localize(datetime.combine(candidate_date, target_t))
            if candidate_dt > local_now:
                return candidate_dt
        candidate_date += timedelta(days=1)

    raise RuntimeError("Could not find a trading day within the next 30 days")
