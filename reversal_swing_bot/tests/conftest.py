"""Shared fixtures and fakes for the Reversal Swing test-suite.

Tests are run from ``reversal_swing_bot/`` (or from the repository root with
``pytest reversal_swing_bot``). The parent directory is inserted on ``sys.path``
so imports always use the ``reversal_swing_bot.bot`` package rather than the
unrelated top-level ``bot`` package left in the repository root.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

import numpy as np
import pandas as pd
import pytest

PROJECT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PROJECT_DIR.parent
for candidate in (str(REPO_ROOT), str(PROJECT_DIR)):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from reversal_swing_bot.bot.config import Config, load_config  # noqa: E402
from reversal_swing_bot.bot.indicators import add_indicators  # noqa: E402
from reversal_swing_bot.bot.providers import Quote  # noqa: E402
from reversal_swing_bot.bot.storage import Storage  # noqa: E402


# --------------------------------------------------------------------- configs
@pytest.fixture
def real_config() -> Config:
    return load_config(PROJECT_DIR / "config.yaml")


@pytest.fixture
def make_config(tmp_path: Path, real_config: Config):
    """Return a tiny-symbol config rooted in a temporary directory."""

    def factory(symbols: Sequence[str] = ("AAA.NS",), **overrides: Any) -> Config:
        values = {"base_dir": tmp_path, "symbols": tuple(symbols)}
        values.update(overrides)
        return replace(real_config, **values)

    return factory


@pytest.fixture
def storage(tmp_path: Path):
    store = Storage(tmp_path / "test.db")
    try:
        yield store
    finally:
        store.close()


# ----------------------------------------------------------------------- fakes
class FakeClock:
    """Monotonic clock used by the job deadlines."""

    def __init__(self, value: float = 0.0) -> None:
        self.value = float(value)

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += float(seconds)


class FakeProvider:
    """In-memory provider; records calls so tests can assert idempotency."""

    def __init__(
        self,
        quotes: Optional[Mapping[str, Quote]] = None,
        history: Optional[Mapping[str, pd.DataFrame]] = None,
    ) -> None:
        self.quotes = dict(quotes or {})
        self.history = dict(history or {})
        self.live_calls = 0
        self.history_calls: list[tuple[tuple[str, ...], bool]] = []

    def get_live_quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        self.live_calls += 1
        return {
            symbol: self.quotes.get(
                symbol, Quote(symbol, None, None, None, None, None, "no data")
            )
            for symbol in symbols
        }

    def get_history(
        self, symbols: Sequence[str], *, include_today: bool = False
    ) -> dict[str, pd.DataFrame]:
        self.history_calls.append((tuple(symbols), include_today))
        return {
            symbol: self.history[symbol].copy()
            for symbol in symbols
            if symbol in self.history
        }


class FakeNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []
        self.errors: list[str] = []

    def send(self, text: str) -> bool:
        self.messages.append(str(text))
        return True

    def send_error(self, text: str) -> bool:
        self.errors.append(str(text))
        return True


class FakeSheets:
    """Records every Google Sheets call without touching the network."""

    NAMES = ("sync_trades", "sync_signals", "upsert_scan", "write_summary", "append_logs")

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def _record(self, name: str, *args: Any) -> bool:
        self.calls.append((name, args))
        return True

    def __getattr__(self, name: str) -> Any:
        if name in self.NAMES:
            return lambda *args, **kwargs: self._record(name, *args)
        raise AttributeError(name)

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


# --------------------------------------------------------------- data builders
def build_signal_frame(
    end_day: str = "2026-12-10",
    *,
    n: int = 160,
    config: Optional[Config] = None,
    support_offset: int = 3,
    step: float = 0.4,
) -> pd.DataFrame:
    """Build a clean daily uptrend that produces a signal on the last candle.

    ``support_offset`` is measured from the last candle (1 = previous candle,
    2 = two candles ago, ...). The support low is placed below EMA50 while the
    support close remains above it, which is exactly rule 2.
    """
    strategy = config.strategy if config is not None else load_config(
        PROJECT_DIR / "config.yaml"
    ).strategy
    dates = pd.bdate_range(end=pd.Timestamp(end_day), periods=n)
    closes = [100.0 + i * step for i in range(n)]
    frame = pd.DataFrame(
        {
            "open": [value - 0.5 for value in closes],
            "high": [value + 0.9 for value in closes],
            "low": [value - 0.9 for value in closes],
            "close": closes,
            "volume": [1_000.0] * n,
        },
        index=dates,
    )
    indicators = add_indicators(
        frame,
        fast_ema=strategy.fast_ema,
        slow_ema=strategy.slow_ema,
        trend_ema=strategy.trend_ema,
        atr_length=strategy.atr_length,
    )
    if support_offset:
        index = n - 1 - support_offset
        frame.iloc[
            index, frame.columns.get_loc("low")
        ] = float(indicators["ema_slow"].iloc[index]) * 0.98
    return frame


def split_last_candle(frame: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    """Return ``(history_without_today, today_row)``."""
    return frame.iloc[:-1].copy(), frame.iloc[-1].copy()


def quote_from_row(
    symbol: str,
    row: pd.Series,
    *,
    timestamp: pd.Timestamp,
) -> Quote:
    return Quote(
        symbol=symbol,
        open=float(row["open"]),
        high=float(row["high"]),
        low=float(row["low"]),
        last_price=float(row["close"]),
        timestamp=timestamp,
    )


def append_candle(
    frame: pd.DataFrame,
    *,
    day: str,
    open_price: float,
    high: float,
    low: float,
    close: float,
    volume: float = 1_000.0,
) -> pd.DataFrame:
    stamp = pd.Timestamp(day).normalize()
    row = pd.DataFrame(
        {
            "open": [float(open_price)],
            "high": [float(high)],
            "low": [float(low)],
            "close": [float(close)],
            "volume": [float(volume)],
        },
        index=pd.DatetimeIndex([stamp]),
    )
    return pd.concat([frame, row])


def business_day_after(day: str) -> str:
    return (pd.Timestamp(day) + pd.tseries.offsets.BDay(1)).date().isoformat()


def india_time(day: str, time: str = "15:20") -> pd.Timestamp:
    return pd.Timestamp(f"{day} {time}:00", tz="Asia/Kolkata")


@pytest.fixture
def signal_frame(real_config: Config) -> pd.DataFrame:
    return build_signal_frame(config=real_config)


@pytest.fixture
def face(real_config: Config):
    """Convenience bundle of fakes used by job tests."""
    provider = FakeProvider()
    notifier = FakeNotifier()
    sheets = FakeSheets()
    clock = FakeClock()
    return provider, notifier, sheets, clock


def make_signal_quote(
    symbol: str,
    today_frame: pd.DataFrame,
    *,
    day: str,
    now: Optional[pd.Timestamp] = None,
    age_seconds: float = 10.0,
) -> Quote:
    now = now or india_time(day)
    row = today_frame.loc[pd.Timestamp(day)]
    if isinstance(row, pd.DataFrame):
        row = row.iloc[-1]
    return quote_from_row(symbol, row, timestamp=now - pd.Timedelta(seconds=age_seconds))
