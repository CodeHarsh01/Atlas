"""
Unit tests for NSE Market Calendar module.
Tests weekend detection, official NSE holiday validation, and next trading day resolution.
"""

from datetime import date
import pytest
from modules.market_calendar import NSEMarketCalendar


def test_weekend_detection():
    calendar = NSEMarketCalendar()
    # Saturday: 2025-02-15, Sunday: 2025-02-16
    saturday = date(2025, 2, 15)
    sunday = date(2025, 2, 16)
    monday = date(2025, 2, 17)

    assert calendar.is_weekend(saturday) is True
    assert calendar.is_weekend(sunday) is True
    assert calendar.is_weekend(monday) is False

    assert calendar.is_trading_day(saturday) is False
    assert calendar.is_trading_day(sunday) is False
    assert "Weekend" in calendar.get_holiday_reason(saturday)


def test_nse_gazetted_holidays():
    calendar = NSEMarketCalendar()
    # Republic Day 2024-01-26 (Friday)
    republic_day = date(2024, 1, 26)
    # Independence Day 2025-08-15 (Friday)
    independence_day = date(2025, 8, 15)
    # Regular trading day: 2025-08-14 (Thursday)
    regular_day = date(2025, 8, 14)

    assert calendar.is_holiday(republic_day) is True
    assert calendar.is_trading_day(republic_day) is False
    assert "Holiday" in calendar.get_holiday_reason(republic_day)

    assert calendar.is_holiday(independence_day) is True
    assert calendar.is_trading_day(independence_day) is False

    assert calendar.is_holiday(regular_day) is False
    assert calendar.is_trading_day(regular_day) is True
    assert calendar.get_holiday_reason(regular_day) is None


def test_get_next_trading_day():
    calendar = NSEMarketCalendar()
    # Friday 2025-08-15 is Independence Day (Holiday)
    # Thursday 2025-08-14 is trading day. Next day is Friday (Holiday) -> Saturday (Weekend) -> Sunday (Weekend) -> Monday 2025-08-18 (Trading day)
    thursday = date(2025, 8, 14)
    next_day = calendar.get_next_trading_day(thursday)
    assert next_day == date(2025, 8, 18)
