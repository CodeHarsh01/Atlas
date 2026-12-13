"""Trading-day, holiday and job-time calculations (Asia/Kolkata aware)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timedelta
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import pandas as pd
import pytz
import yaml

from .config import Config
from .providers import Quote


class HolidayConfigError(ValueError):
    """Raised when holidays.yaml cannot be parsed."""


@dataclass(frozen=True)
class HolidayCalendar:
    """Full holidays and optional early-close sessions."""

    holidays: Mapping[date, Optional[dt_time]]

    @classmethod
    def empty(cls) -> "HolidayCalendar":
        return cls({})

    @classmethod
    def load(cls, path: str | Path) -> "HolidayCalendar":
        file_path = Path(path)
        if not file_path.exists():
            return cls.empty()
        raw = yaml.safe_load(file_path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise HolidayConfigError("holidays.yaml must contain a mapping")
        entries = raw.get("holidays", raw)
        if not isinstance(entries, dict):
            raise HolidayConfigError("holidays must be a mapping of date -> close time")
        parsed: dict[date, Optional[dt_time]] = {}
        for key, value in entries.items():
            day = _parse_date(key)
            if day is None:
                continue
            parsed[day] = _parse_early_close(value, day)
        return cls(parsed)

    def is_holiday(self, day: date) -> bool:
        """True only for a full-day holiday (an entry with no early-close time)."""
        return day in self.holidays and self.holidays[day] is None

    def early_close(self, day: date) -> Optional[dt_time]:
        return self.holidays.get(day)


def _parse_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        return None


def _parse_early_close(value: Any, day: date) -> Optional[dt_time]:
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("early_close")
        if value is None:
            return None
    try:
        hour_s, minute_s = str(value).strip().split(":", 1)
        hour, minute = int(hour_s), int(minute_s)
        return dt_time(hour, minute)
    except (ValueError, AttributeError) as exc:
        raise HolidayConfigError(
            f"invalid early-close value for {day}: {value!r} (use 'HH:MM' or null)"
        ) from exc


def is_weekend(day: date) -> bool:
    """Saturday or Sunday."""
    return day.weekday() >= 5


def is_trading_weekday(day: date, calendar: HolidayCalendar) -> bool:
    """Weekday that is not listed as a full holiday."""
    return not is_weekend(day) and not calendar.is_holiday(day)


def previous_trading_weekday(day: date, calendar: HolidayCalendar) -> date:
    """Return the most recent trading weekday strictly before ``day``."""
    candidate = day - timedelta(days=1)
    for _ in range(30):
        if is_trading_weekday(candidate, calendar):
            return candidate
        candidate -= timedelta(days=1)
    return day - timedelta(days=1)


def close_time_for(day: date, config: Config, calendar: HolidayCalendar) -> dt_time:
    """Early-close time when listed, otherwise the configured market close."""
    early = calendar.early_close(day)
    return early if early is not None else config.market_close_time


def _combine_local(day: date, value: dt_time, timezone: str) -> datetime:
    naive = datetime.combine(day, value)
    return pytz.timezone(timezone).localize(naive)


def close_datetime(day: date, config: Config, calendar: HolidayCalendar) -> datetime:
    return _combine_local(day, close_time_for(day, config, calendar), config.timezone)


def job_a_datetime(day: date, config: Config, calendar: HolidayCalendar) -> datetime:
    """Close minus ``pre_close_minutes`` (shifted earlier on early-close days)."""
    return close_datetime(day, config, calendar) - timedelta(
        minutes=config.pre_close_minutes
    )


def job_b_datetime(day: date, config: Config, calendar: HolidayCalendar) -> datetime:
    """Close plus ``finalize_delay_minutes``."""
    return close_datetime(day, config, calendar) + timedelta(
        minutes=config.finalize_delay_minutes
    )


def local_now(now: Optional[pd.Timestamp | datetime], timezone: str) -> pd.Timestamp:
    """Coerce ``now`` to a timezone-aware local pandas timestamp."""
    tz = pytz.timezone(timezone)
    if now is None:
        return pd.Timestamp.now(tz=tz)
    stamp = pd.Timestamp(now)
    if stamp.tzinfo is None:
        return stamp.tz_localize(tz)
    return stamp.tz_convert(tz)


def has_today_bars(
    quotes: Sequence[Quote], day: date, timezone: str
) -> bool:
    """True when at least one quote contains intraday bars dated today."""
    return any(quote.has_data and quote.date(timezone) == day for quote in quotes)
