"""Pure Reversal Swing signal logic.

Rules are implemented exactly as specified. No network or file access belongs
in this module.

Signal on candle ``i``:
 1. Uptrend: close > the trend EMA. Its length is ``cfg.trend_ema``
    (config default 50); it is never hardcoded. This is the ONLY trend condition.
 2. Support bar: low <= EMA50 AND close > EMA50.
 3. Recent support: a support bar exists in candles i-1 .. i-5 (not candle i).
 4. Trigger: close > EMA20 OR pct_above >= 60, where
    pct_above = (high - max(low, EMA20)) / (high - low) * 100 (0 if high == low).
 5. Bullish: close > open.
 6. close > EMA50.

LONG SIGNAL = 1 AND 3 AND 4 AND 5 AND 6. Condition 2 defines the support bar
used by condition 3.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from .config import StrategyConfig
from .indicators import add_indicators


SIGNAL_COLUMNS = (
    "ema_fast",
    "ema_slow",
    "ema_trend",
    "atr",
    "is_support_bar",
    "recent_support",
    "pct_above",
    "long_signal",
)


def compute_pct_above(high: float, low: float, ema_fast: float) -> float:
    """Fraction of the candle range above EMA20, expressed as a percentage."""
    if not np.isfinite(high) or not np.isfinite(low) or high <= low:
        return 0.0
    if not np.isfinite(ema_fast):
        return 0.0
    return float((high - max(low, ema_fast)) / (high - low) * 100.0)


def evaluate_signals(df: pd.DataFrame, cfg: StrategyConfig) -> pd.DataFrame:
    """Return ``df`` plus indicators and boolean signal-condition columns.

    The final row is the candle being evaluated. Rows without enough history
    for a given indicator simply cannot satisfy the corresponding comparison.
    """
    if df is None or len(df) == 0:
        out = pd.DataFrame(index=getattr(df, "index", None))
        for col in ("ema_fast", "ema_slow", "ema_trend", "atr", "pct_above"):
            out[col] = pd.Series(dtype="float64")
        for col in ("is_support_bar", "recent_support", "long_signal"):
            out[col] = pd.Series(dtype="bool")
        return out

    out = add_indicators(
        df,
        fast_ema=cfg.fast_ema,
        slow_ema=cfg.slow_ema,
        trend_ema=cfg.trend_ema,
        atr_length=cfg.atr_length,
    )

    high = out["high"].astype("float64")
    low = out["low"].astype("float64")
    open_ = out["open"].astype("float64")
    close = out["close"].astype("float64")
    ema_fast = out["ema_fast"].astype("float64")
    ema_slow = out["ema_slow"].astype("float64")
    ema_trend = out["ema_trend"].astype("float64")

    # 1. Uptrend: the only trend condition.
    cond_uptrend = close > ema_trend

    # 2. Support bar definition.
    is_support_bar = (low <= ema_slow) & (close > ema_slow)

    # 3. Recent support in i-1 .. i-lookback, never candle i itself.
    lookback = cfg.support_lookback
    prior_support = is_support_bar.shift(1, fill_value=False).astype("int64")
    recent_support = (
        prior_support.rolling(window=lookback, min_periods=1).max().fillna(0).astype(bool)
    )

    # 4. Trigger: close above EMA20 OR at least 60% of range above EMA20.
    candle_range = high - low
    raw_pct = np.where(
        candle_range > 0.0,
        (high - np.maximum(low, ema_fast)) / candle_range * 100.0,
        0.0,
    )
    pct_above = pd.Series(raw_pct, index=out.index, dtype="float64").fillna(0.0)
    cond_trigger = (close > ema_fast) | (pct_above >= cfg.min_pct_above_fast_ema)

    # 5. Bullish candle.
    cond_bullish = (
        (close > open_)
        if cfg.require_bullish_candle
        else pd.Series(True, index=out.index, dtype=bool)
    )

    # 6. Close above EMA50.
    cond_above_slow = close > ema_slow

    long_signal = (
        cond_uptrend
        & recent_support
        & cond_trigger
        & cond_bullish
        & cond_above_slow
    )

    out["is_support_bar"] = is_support_bar.fillna(False).astype(bool)
    out["recent_support"] = recent_support.fillna(False).astype(bool)
    out["pct_above"] = pct_above
    out["long_signal"] = long_signal.fillna(False).astype(bool)
    return out


def latest_signal(df: pd.DataFrame, cfg: StrategyConfig) -> tuple[bool, pd.Series]:
    """Evaluate the last candle and return ``(is_signal, row)``.

    ``row`` includes the indicator columns. If ``df`` is empty, a blank row is
    returned and the signal is False.
    """
    evaluated = evaluate_signals(df, cfg)
    if len(evaluated) == 0:
        return False, pd.Series(dtype="float64")
    row = evaluated.iloc[-1]
    return bool(row.get("long_signal", False)), row


def _index_date(value: Any) -> date | None:
    """Extract a calendar date from a daily index value."""
    try:
        stamp = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(stamp):
        return None
    return stamp.date()


def has_candle_on(df: pd.DataFrame, day: date) -> bool:
    """Return True if ``df`` contains a row dated ``day`` (daily bars)."""
    if df is None or len(df) == 0:
        return False
    for value in df.index:
        if _index_date(value) == day:
            return True
    return False


def today_candle(df: pd.DataFrame, day: date) -> pd.Series | None:
    """Return the row dated ``day`` or None."""
    if df is None or len(df) == 0:
        return None
    for position, value in enumerate(df.index):
        if _index_date(value) == day:
            return df.iloc[position]
    return None


def append_provisional_candle(
    history: pd.DataFrame,
    *,
    day: date,
    open_price: float,
    high: float,
    low: float,
    close: float,
    volume: float = 0.0,
) -> pd.DataFrame:
    """Replace any partial candle for ``day`` and append today's provisional bar.

    Daily history is expected to have a DatetimeIndex. The provision bar is
    appended as a tz-naive daily timestamp so it aligns with yfinance daily bars.
    """
    if high < low:
        raise ValueError("provisional candle has high < low")
    if not all(np.isfinite(v) for v in (open_price, high, low, close)):
        raise ValueError("provisional candle contains a non-finite price")

    out = history.copy() if history is not None else pd.DataFrame()
    if len(out):
        keep = []
        for value in out.index:
            keep.append(_index_date(value) != day)
        out = out.loc[keep]
    if "volume" not in out.columns:
        out["volume"] = pd.Series(dtype="float64")

    row = {
        "open": float(open_price),
        "high": float(high),
        "low": float(low),
        "close": float(close),
        "volume": float(volume),
    }
    new_row = pd.DataFrame([row], index=pd.DatetimeIndex([pd.Timestamp(day)]))
    out = pd.concat([out, new_row], axis=0)
    out.index = pd.DatetimeIndex(pd.to_datetime(out.index)).normalize()
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out
