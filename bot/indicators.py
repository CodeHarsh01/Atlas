"""Technical indicators for Reversal Swing strategy (pure functions)."""

from __future__ import annotations

import pandas as pd


def compute_ema(series: pd.Series, span: int) -> pd.Series:
    """Compute Exponential Moving Average using pandas ewm(span=n, adjust=False)."""
    if span <= 0:
        raise ValueError(f"EMA span must be positive, got {span}")
    return series.astype(float).ewm(span=span, adjust=False).mean()


def compute_true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """Compute True Range series."""
    h = high.astype(float)
    l = low.astype(float)
    prev_close = close.astype(float).shift(1)
    tr1 = h - l
    tr2 = (h - prev_close).abs()
    tr3 = (l - prev_close).abs()
    return pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)


def compute_atr(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    length: int = 14,
) -> pd.Series:
    """Compute Wilder's RMA ATR using ewm(alpha=1/length, adjust=False) on True Range."""
    if length <= 0:
        raise ValueError(f"ATR length must be positive, got {length}")
    tr = compute_true_range(high, low, close)
    return tr.ewm(alpha=1.0 / length, adjust=False).mean()


def add_indicators(
    df: pd.DataFrame,
    fast_ema: int = 20,
    slow_ema: int = 50,
    trend_ema: int = 100,
    atr_length: int = 14,
) -> pd.DataFrame:
    """Return a copy of OHLCV DataFrame with EMA and ATR columns added."""
    out = df.copy()
    out["ema_fast"] = compute_ema(out["close"], fast_ema)
    out["ema_slow"] = compute_ema(out["close"], slow_ema)
    out["ema_trend"] = compute_ema(out["close"], trend_ema)
    out["atr"] = compute_atr(out["high"], out["low"], out["close"], length=atr_length)
    return out

