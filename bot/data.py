"""Market data fetching via yfinance with retries and backoff."""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Optional

import pandas as pd
import pytz
import yfinance as yf

logger = logging.getLogger(__name__)


def _normalize_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize yfinance DataFrame columns to lowercase OHLCV and clean NaNs."""
    if df is None or df.empty:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])

    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = [str(col[0]).lower() for col in out.columns]
    else:
        out.columns = [str(col).lower() for col in out.columns]

    required = ["open", "high", "low", "close"]
    missing = [c for c in required if c not in out.columns]
    if missing:
        raise ValueError(f"Missing OHLC columns {missing} in fetched data")

    if "volume" not in out.columns:
        out["volume"] = 0.0

    out = out[["open", "high", "low", "close", "volume"]].dropna(subset=required)
    out.index = pd.to_datetime(out.index)
    out = out.sort_index()
    out = out[~out.index.duplicated(keep="last")]
    return out


def _period_for_bars(timeframe: str, bars: int) -> str:
    """Choose a yfinance period string large enough to return `bars` candles."""
    if timeframe == "1d":
        # ~252 trading days/year; request extra calendar buffer
        years = max(2, (bars // 200) + 1)
        return f"{years}y"
    if timeframe == "1wk":
        years = max(5, (bars // 45) + 1)
        return f"{years}y"
    if timeframe in {"1h", "60m", "90m"}:
        return "60d"
    return "30d"


class DataFetcher:
    """Fetches historical OHLCV candles and morning open prices via yfinance."""

    def __init__(self, max_retries: int = 3, retry_backoff_seconds: float = 2.0) -> None:
        self.max_retries = max_retries
        self.retry_backoff_seconds = retry_backoff_seconds

    def fetch_candles(
        self,
        symbol: str,
        timeframe: str = "1d",
        bars: int = 300,
    ) -> pd.DataFrame:
        """Fetch historical OHLCV candles for `symbol` with retry and backoff."""
        period = _period_for_bars(timeframe, bars)
        last_exc: Optional[Exception] = None

        for attempt in range(self.max_retries):
            try:
                ticker = yf.Ticker(symbol)
                raw = ticker.history(period=period, interval=timeframe, auto_adjust=False)
                df = _normalize_ohlcv(raw)
                if len(df) > bars:
                    df = df.iloc[-bars:].copy()
                return df
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "Data fetch failed for %s (attempt %d/%d): %s",
                    symbol,
                    attempt + 1,
                    self.max_retries,
                    exc,
                )
                if attempt + 1 < self.max_retries:
                    time.sleep(self.retry_backoff_seconds * (2**attempt))

        raise RuntimeError(
            f"Failed to fetch {timeframe} candles for {symbol} after {self.max_retries} attempts"
        ) from last_exc

    def fetch_today_open(
        self,
        symbol: str,
        timezone: str = "Asia/Kolkata",
        today_date: Optional[datetime] = None,
    ) -> Optional[float]:
        """Fetch today's opening price for `symbol` using 1d or intraday 5m fallback."""
        tz = pytz.timezone(timezone)
        target_date = (datetime.now(tz) if today_date is None else today_date).date()
        last_exc: Optional[Exception] = None

        for attempt in range(self.max_retries):
            try:
                ticker = yf.Ticker(symbol)
                daily = _normalize_ohlcv(ticker.history(period="5d", interval="1d", auto_adjust=False))
                if not daily.empty and pd.Timestamp(daily.index[-1]).date() == target_date:
                    return float(daily.iloc[-1]["open"])

                intraday = _normalize_ohlcv(
                    ticker.history(period="1d", interval="5m", auto_adjust=False)
                )
                if not intraday.empty:
                    today_bars = intraday[intraday.index.date == target_date]
                    if not today_bars.empty:
                        return float(today_bars.iloc[0]["open"])
                return None
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "Today open fetch failed for %s (attempt %d/%d): %s",
                    symbol,
                    attempt + 1,
                    self.max_retries,
                    exc,
                )
                if attempt + 1 < self.max_retries:
                    time.sleep(self.retry_backoff_seconds * (2**attempt))

        raise RuntimeError(
            f"Failed to fetch today's open for {symbol} after {self.max_retries} attempts"
        ) from last_exc
