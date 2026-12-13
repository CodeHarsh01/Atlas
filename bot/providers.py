"""Replaceable market-data providers.

Providers are read-only. ``YFinanceProvider`` is the only implementation now; a
broker data provider can be added later without touching the strategy or paper
engine.

The live quote path makes ONE batched ``yf.download(period="1d",
interval="1m")`` call per attempt. Failed or empty symbols are retried at most
three times with bounded backoff.
"""

from __future__ import annotations

import logging
import math
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable, Optional, Sequence

import numpy as np
import pandas as pd
import pytz

try:  # yfinance is imported lazily-friendly but required at runtime.
    import yfinance as yf
except ImportError:  # pragma: no cover - exercised only in broken installs
    yf = None  # type: ignore[assignment]


LOGGER = logging.getLogger(__name__)

_PRICE_COLUMNS = ("open", "high", "low", "close")
_HISTORY_COLUMNS = ("open", "high", "low", "close", "volume")


@dataclass(frozen=True)
class Quote:
    """One symbol's provisional intraday candle and freshness metadata."""

    symbol: str
    open: Optional[float]
    high: Optional[float]
    low: Optional[float]
    last_price: Optional[float]
    timestamp: Optional[pd.Timestamp]
    error: Optional[str] = None

    @property
    def has_data(self) -> bool:
        return (
            self.last_price is not None
            and self.timestamp is not None
            and all(v is not None and math.isfinite(float(v)) for v in (self.open, self.high, self.low, self.last_price))
        )

    def date(self, timezone: str) -> Optional[date]:
        """Calendar date of the last bar in the configured timezone."""
        if self.timestamp is None:
            return None
        return _as_local_timestamp(self.timestamp, timezone).date()

    def staleness_seconds(self, now: pd.Timestamp, timezone: str) -> Optional[float]:
        """Age of the last 1m bar measured from its END (bar start + 1 minute)."""
        if self.timestamp is None:
            return None
        now_local = _as_local_timestamp(now, timezone)
        bar_end = _as_local_timestamp(self.timestamp, timezone) + timedelta(minutes=1)
        return max(0.0, float((now_local - bar_end).total_seconds()))


class DataProvider(ABC):
    """Read-only interface used by all jobs and the backtester."""

    @abstractmethod
    def get_history(
        self, symbols: Sequence[str], *, include_today: bool = False
    ) -> dict[str, pd.DataFrame]:
        """Return daily OHLCV history keyed by symbol.

        When ``include_today`` is False, a candle dated today must be removed
        because it may be partial. Job B sets it True after the close.
        """

    @abstractmethod
    def get_live_quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        """Return today's provisional intraday quote for each requested symbol."""


def _as_local_timestamp(value: pd.Timestamp | str, timezone: str) -> pd.Timestamp:
    tz = pytz.timezone(timezone)
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        return stamp.tz_localize(tz)
    return stamp.tz_convert(tz)


def _normalise_daily_index(index: pd.Index, timezone: str) -> pd.DatetimeIndex:
    stamps = pd.to_datetime(index)
    if isinstance(stamps, pd.DatetimeIndex) and stamps.tz is not None:
        stamps = stamps.tz_convert(timezone).tz_localize(None)
    normalised = pd.DatetimeIndex(stamps).normalize()
    return normalised


def _select_symbol_frame(data: pd.DataFrame, symbol: str) -> Optional[pd.DataFrame]:
    if data is None or len(data) == 0:
        return None
    columns = data.columns
    if isinstance(columns, pd.MultiIndex):
        level_zero = set(columns.get_level_values(0))
        level_one = set(columns.get_level_values(1))
        if symbol in level_zero:
            frame = data[symbol]
            if isinstance(frame, pd.Series):
                return None
            return frame.copy()
        if symbol in level_one:
            frame = data.xs(symbol, axis=1, level=1)
            if isinstance(frame, pd.Series):
                return None
            return frame.copy()
        return None
    return data.copy()


def _clean_history_frame(
    frame: pd.DataFrame,
    *,
    symbol: str,
    timezone: str,
    today: date,
    include_today: bool,
) -> Optional[pd.DataFrame]:
    if frame is None or len(frame) == 0:
        return None

    renamed = {str(c).strip().lower(): c for c in frame.columns}
    out = pd.DataFrame(index=frame.index)
    for target in _HISTORY_COLUMNS:
        source = renamed.get(target)
        if source is None and target == "volume":
            out["volume"] = 0.0
            continue
        if source is None:
            return None
        out[target] = pd.to_numeric(frame[source], errors="coerce")

    out = out.dropna(subset=["close"])
    if len(out) == 0:
        return None
    for column in ("open", "high", "low"):
        out[column] = out[column].fillna(out["close"])
    out["volume"] = out["volume"].fillna(0.0)

    out.index = _normalise_daily_index(out.index, timezone)
    out = out[~out.index.duplicated(keep="last")].sort_index()
    if not include_today:
        out = out[out.index.date != today]
    if len(out) == 0:
        LOGGER.warning("No usable history for %s after normalisation", symbol)
        return None
    return out


class YFinanceProvider(DataProvider):
    """Free yfinance implementation (possibly delayed; never places orders)."""

    def __init__(
        self,
        *,
        timezone: str = "Asia/Kolkata",
        max_retries: int = 3,
        retry_backoff_seconds: float = 2.0,
        history_period: str = "2y",
        download_func: Optional[Callable[..., pd.DataFrame]] = None,
        sleep_func: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_retries < 1:
            raise ValueError("max_retries must be at least 1")
        self.timezone = timezone
        self.max_retries = max_retries
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self.history_period = history_period
        self._download = download_func or (yf.download if yf is not None else None)
        self._sleep = sleep_func
        if self._download is None:
            raise RuntimeError("yfinance is not installed; pip install -r requirements.txt")

    # ------------------------------------------------------------------ history
    def get_history(
        self, symbols: Sequence[str], *, include_today: bool = False
    ) -> dict[str, pd.DataFrame]:
        requested = list(dict.fromkeys(str(s) for s in symbols))
        if not requested:
            return {}
        today = _as_local_timestamp(pd.Timestamp.now(tz="UTC"), self.timezone).date()
        result: dict[str, pd.DataFrame] = {}
        missing = list(requested)

        for attempt in range(1, self.max_retries + 1):
            data = self._download_batch(
                missing,
                period=self.history_period,
                interval="1d",
                auto_adjust=False,
                actions=False,
            )
            for symbol in list(missing):
                frame = _select_symbol_frame(data, symbol) if data is not None else None
                cleaned = _clean_history_frame(
                    frame,
                    symbol=symbol,
                    timezone=self.timezone,
                    today=today,
                    include_today=include_today,
                )
                if cleaned is not None:
                    result[symbol] = cleaned
                    missing.remove(symbol)
            if not missing:
                break
            if attempt < self.max_retries:
                LOGGER.warning(
                    "History retry %s/%s for %s missing symbol(s)",
                    attempt,
                    self.max_retries - 1,
                    len(missing),
                )
                self._sleep(self.retry_backoff_seconds * attempt)

        if missing:
            LOGGER.error("History unavailable after retries: %s", ", ".join(missing))
        return result

    def _download_batch(self, symbols: Sequence[str], **kwargs: object) -> Optional[pd.DataFrame]:
        if not symbols:
            return None
        try:
            data = self._download(  # type: ignore[misc]
                list(symbols),
                group_by="ticker",
                threads=True,
                progress=False,
                **kwargs,
            )
        except Exception as exc:  # noqa: BLE001 - provider must not crash a job
            LOGGER.warning("Download failed (%s symbols): %s", len(symbols), exc)
            return None
        if data is None or len(data) == 0:
            return None
        return data

    # --------------------------------------------------------------- live quotes
    def get_live_quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        requested = list(dict.fromkeys(str(s) for s in symbols))
        if not requested:
            return {}
        now_utc = pd.Timestamp.now(tz="UTC")
        today = _as_local_timestamp(now_utc, self.timezone).date()
        quotes: dict[str, Quote] = {}
        missing = list(requested)

        for attempt in range(1, self.max_retries + 1):
            data = self._download_batch(
                missing,
                period="1d",
                interval="1m",
                auto_adjust=False,
                prepost=False,
            )
            for symbol in list(missing):
                frame = _select_symbol_frame(data, symbol) if data is not None else None
                quote = self._build_quote(frame, symbol, today)
                quotes[symbol] = quote
                if quote.has_data:
                    missing.remove(symbol)
            if not missing:
                break
            if attempt < self.max_retries:
                LOGGER.warning(
                    "Live quote retry %s/%s for %s missing symbol(s)",
                    attempt,
                    self.max_retries - 1,
                    len(missing),
                )
                self._sleep(self.retry_backoff_seconds * attempt)

        # Ensure callers always receive an entry for every requested symbol.
        for symbol in requested:
            quotes.setdefault(symbol, Quote(symbol, None, None, None, None, None, "no data"))
        return quotes

    def _build_quote(
        self, frame: Optional[pd.DataFrame], symbol: str, today: date
    ) -> Quote:
        if frame is None or len(frame) == 0:
            return Quote(symbol, None, None, None, None, None, "no intraday data")
        renamed = {str(c).strip().lower(): c for c in frame.columns}
        needed = ["open", "high", "low", "close"]
        if any(name not in renamed for name in needed):
            return Quote(symbol, None, None, None, None, None, "missing OHLC columns")

        bars = pd.DataFrame(
            {
                name: pd.to_numeric(frame[renamed[name]], errors="coerce")
                for name in needed
            },
            index=frame.index,
        )
        bars = bars.dropna(subset=["close"])
        if len(bars) == 0:
            return Quote(symbol, None, None, None, None, None, "no intraday closes")

        index = pd.to_datetime(bars.index)
        if isinstance(index, pd.DatetimeIndex) and index.tz is not None:
            index = index.tz_convert(self.timezone)
        else:
            index = index.tz_localize(self.timezone)
        bars.index = index
        bars = bars.sort_index()
        bars = bars[bars.index.date == today]
        if len(bars) == 0:
            return Quote(symbol, None, None, None, None, None, "no bars for today")

        first = bars.iloc[0]
        last = bars.iloc[-1]
        open_price = float(first["open"]) if pd.notna(first["open"]) else float(first["close"])
        high = float(bars["high"].max())
        low = float(bars["low"].min())
        last_price = float(last["close"])
        timestamp = pd.Timestamp(bars.index[-1])
        if not all(np.isfinite(v) for v in (open_price, high, low, last_price)):
            return Quote(symbol, None, None, None, None, None, "non-finite prices")
        if high < low:
            high, low = low, high
        return Quote(symbol, open_price, high, low, last_price, timestamp)
