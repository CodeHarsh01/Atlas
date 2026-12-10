"""Technical indicators used by the Reversal Swing strategy.

All functions are pure: they do not mutate the input and perform no I/O.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


REQUIRED_PRICE_COLUMNS = ("open", "high", "low", "close")


def _prices(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy with lower-case OHLC column names."""
    missing = [c for c in REQUIRED_PRICE_COLUMNS if c not in df.columns]
    if missing:
        lowered = {c: c.lower() for c in df.columns}
        candidate = df.rename(columns=lowered)
        missing = [c for c in REQUIRED_PRICE_COLUMNS if c not in candidate.columns]
        if missing:
            raise ValueError(f"price data is missing columns: {', '.join(missing)}")
        df = candidate
    return df.copy()


def ema(series: pd.Series, span: int) -> pd.Series:
    """Exponential moving average using ``ewm(span=span, adjust=False)``."""
    if span <= 0:
        raise ValueError("EMA span must be positive")
    return pd.Series(series, dtype="float64").ewm(span=span, adjust=False).mean()


def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """Wilder true range: max(H-L, |H-prevC|, |L-prevC|)."""
    high = pd.Series(high, dtype="float64")
    low = pd.Series(low, dtype="float64")
    close = pd.Series(close, dtype="float64")
    previous_close = close.shift(1)
    ranges = pd.concat(
        [
            high - low,
            (high - previous_close).abs(),
            (low - previous_close).abs(),
        ],
        axis=1,
    )
    return ranges.max(axis=1, skipna=True)


def atr(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    length: int = 14,
) -> pd.Series:
    """Wilder ATR via ``ewm(alpha=1/length, adjust=False)`` on true range."""
    if length <= 0:
        raise ValueError("ATR length must be positive")
    tr = true_range(high, low, close)
    return tr.ewm(alpha=1.0 / length, adjust=False).mean()


def add_indicators(
    df: pd.DataFrame,
    *,
    fast_ema: int = 20,
    slow_ema: int = 50,
    trend_ema: int = 100,
    atr_length: int = 14,
) -> pd.DataFrame:
    """Attach EMA20/50/100 and ATR columns to a daily OHLC dataframe.

    Output columns: ``ema_fast``, ``ema_slow``, ``ema_trend``, ``atr``.
    """
    out = _prices(df)
    close = out["close"].astype("float64")
    out["ema_fast"] = ema(close, fast_ema)
    slow_series = ema(close, slow_ema)
    out["ema_slow"] = slow_series
    # The trend EMA comes from config. If it equals the slow EMA, reuse the
    # already-computed series instead of calculating the same thing twice.
    out["ema_trend"] = (
        slow_series if int(trend_ema) == int(slow_ema) else ema(close, trend_ema)
    )
    out["atr"] = atr(
        out["high"].astype("float64"),
        out["low"].astype("float64"),
        close,
        atr_length,
    )
    return out


def series_max_drawdown_pct(equity_curve: list[float]) -> float:
    """Maximum peak-to-trough drawdown percentage for an equity curve."""
    if not equity_curve:
        return 0.0
    peak = equity_curve[0]
    worst = 0.0
    for equity in equity_curve:
        peak = max(peak, equity)
        if peak > 0:
            worst = max(worst, (peak - equity) / peak * 100.0)
    return float(worst)


def as_float(value: object, default: float = float("nan")) -> float:
    """Best-effort conversion to a finite float; returns ``default`` otherwise."""
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return result if np.isfinite(result) else default
