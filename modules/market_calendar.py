"""
ATLAS V2 - NSE Market Calendar & Trading Holiday Module
Determines NSE market trading days, weekends, and gazetted market holidays.
Prevents pipeline execution and API calls on closed market days.
"""

from datetime import datetime, date, timedelta
from typing import Set, Optional
import pytz

# Gazetted NSE Trading Holidays (Standard Indian Equity Market Holidays)
# Covers 2024 - 2027 calendar years
NSE_HOLIDAYS_STR: Set[str] = {
    # 2024
    "2024-01-22", "2024-01-26", "2024-03-08", "2024-03-25", "2024-03-29",
    "2024-04-11", "2024-04-17", "2024-05-01", "2024-05-20", "2024-06-17",
    "2024-07-17", "2024-08-15", "2024-10-02", "2024-11-01", "2024-11-15",
    "2024-12-25",
    # 2025
    "2025-01-26", "2025-02-26", "2025-03-14", "2025-03-31", "2025-04-10",
    "2025-04-14", "2025-04-18", "2025-05-01", "2025-06-07", "2025-08-15",
    "2025-08-27", "2025-10-02", "2025-10-21", "2025-10-22", "2025-11-05",
    "2025-12-25",
    # 2026
    "2026-01-26", "2026-02-16", "2026-03-03", "2026-03-20", "2026-04-03",
    "2026-04-14", "2026-05-01", "2026-05-27", "2026-08-15", "2026-09-04",
    "2026-10-02", "2026-10-20", "2026-11-08", "2026-11-24", "2026-12-25",
    # 2027
    "2027-01-26", "2027-03-08", "2027-03-23", "2027-03-26", "2027-04-14",
    "2027-05-01", "2027-08-15", "2027-10-02", "2027-11-08", "2027-12-25"
}


class NSEMarketCalendar:
    """Provides market schedule resolution for NSE equities."""

    def __init__(self, holidays: Optional[Set[str]] = None):
        self.holidays = holidays or NSE_HOLIDAYS_STR

    def is_weekend(self, target_date: date) -> bool:
        """Saturday = 5, Sunday = 6."""
        return target_date.weekday() >= 5

    def is_holiday(self, target_date: date) -> bool:
        """Checks if date is an official NSE trading holiday."""
        date_str = target_date.strftime("%Y-%m-%d")
        return date_str in self.holidays

    def is_trading_day(self, target_date: Optional[date] = None) -> bool:
        """Returns True only if target date is a weekday and not an NSE holiday."""
        if target_date is None:
            kolkata_tz = pytz.timezone("Asia/Kolkata")
            target_date = datetime.now(kolkata_tz).date()

        if self.is_weekend(target_date):
            return False
        if self.is_holiday(target_date):
            return False
        return True

    def get_holiday_reason(self, target_date: date) -> Optional[str]:
        """Provides reason why the market is closed."""
        if self.is_weekend(target_date):
            return f"Weekend ({target_date.strftime('%A')})"
        date_str = target_date.strftime("%Y-%m-%d")
        if date_str in self.holidays:
            return f"Official NSE Trading Holiday ({date_str})"
        return None

    def get_next_trading_day(self, current_date: date) -> date:
        """Finds the next valid market trading session."""
        nxt = current_date + timedelta(days=1)
        while not self.is_trading_day(nxt):
            nxt += timedelta(days=1)
        return nxt
