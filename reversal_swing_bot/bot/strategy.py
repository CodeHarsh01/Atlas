"""Pure strategy signal logic for Reversal Swing (LONG ONLY, DAILY swing)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time as dt_time
from typing import Optional

import numpy as np
import pandas as pd
import pytz

from bot.config import GapRulesConfig, StrategyConfig
from bot.indicators import add_indicators


@dataclass(frozen=True)
class QueuedSignal:
    """Signal detected after market close, queued for next-morning open entry."""

    symbol: str
    timeframe: str
    signal_time: str
    signal_close: float
    initial_sl: float
    ema_slow: float
    atr: float
    status: str = "PENDING"  # PENDING, ENTERED, SKIPPED
    skip_reason: Optional[str] = None


@dataclass(frozen=True)
class SignalEvent:
    """Validated LONG entry with computed entry price, SL, and target levels."""

    symbol: str
    timeframe: str
    signal_time: pd.Timestamp
    entry_price: float
    initial_sl: float
    target: float
    risk_points: float
    ema_slow: float
    atr: float


def timeframe_to_timedelta(timeframe: str) -> pd.Timedelta:
    """Convert bot timeframe string to pandas Timedelta."""
    mapping = {
        "1m": pd.Timedelta(minutes=1),
        "2m": pd.Timedelta(minutes=2),
        "5m": pd.Timedelta(minutes=5),
        "15m": pd.Timedelta(minutes=15),
        "30m": pd.Timedelta(minutes=30),
        "60m": pd.Timedelta(minutes=60),
        "90m": pd.Timedelta(minutes=90),
        "1h": pd.Timedelta(hours=1),
        "1d": pd.Timedelta(days=1),
        "1wk": pd.Timedelta(weeks=1),
    }
    if timeframe not in mapping:
        raise ValueError(f"Unsupported timeframe: {timeframe!r}")
    return mapping[timeframe]


def drop_in_progress_candle(
    df: pd.DataFrame,
    timeframe: str,
    now: Optional[pd.Timestamp] = None,
    timezone: str = "Asia/Kolkata",
    session_end: str = "15:30",
) -> pd.DataFrame:
    """Drop the trailing candle if it has not yet closed relative to `now`."""
    if df.empty:
        return df.copy()

    tz = pytz.timezone(timezone)
    if now is None:
        now_local = pd.Timestamp.now(tz=tz)
    else:
        now_ts = pd.Timestamp(now)
        now_local = now_ts.tz_localize(tz) if now_ts.tzinfo is None else now_ts.tz_convert(tz)

    last_open = pd.Timestamp(df.index[-1])

    if timeframe == "1d":
        end_h, end_m = (int(p) for p in session_end.split(":"))
        close_time = dt_time(end_h, end_m)
        last_date = last_open.date()
        now_date = now_local.date()
        if last_date > now_date or (last_date == now_date and now_local.time() < close_time):
            return df.iloc[:-1].copy()
        return df.copy()

    delta = timeframe_to_timedelta(timeframe)
    if last_open.tzinfo is None:
        now_cmp = now_local.tz_localize(None)
    else:
        now_cmp = now_local.tz_convert(last_open.tzinfo)

    if last_open + delta > now_cmp:
        return df.iloc[:-1].copy()
    return df.copy()


def compute_pct_above(high: float, low: float, ema_fast: float) -> float:
    """Compute percentage of candle range above EMA20; 0.0 when high == low."""
    if high <= low:
        return 0.0
    return float((high - max(low, ema_fast)) / (high - low) * 100.0)


def evaluate_signals(df: pd.DataFrame, cfg: StrategyConfig) -> pd.DataFrame:
    """Evaluate Reversal Swing LONG signal conditions across all closed candles.

    Conditions on candle i:
      1. Uptrend: close > EMA100.
      2. Support bar: low <= EMA50 AND close > EMA50.
      3. Recent support: at least one support bar in previous `support_lookback`
         candles (i-1 .. i-N), NOT counting candle i itself when
         `support_candle_can_trigger` is False.
      4. Trigger: close > EMA20 OR pct_above >= min_pct_above_fast_ema.
      5. Bullish: close > open (if require_bullish_candle is True).
      6. close > EMA50.
    LONG SIGNAL = 1 AND 3 AND 4 AND 5 AND 6.
    """
    if df.empty:
        out = df.copy()
        for col in ("ema_fast", "ema_slow", "ema_trend", "atr", "pct_above"):
            out[col] = pd.Series(dtype=float)
        for col in ("is_support_bar", "recent_support", "long_signal"):
            out[col] = pd.Series(dtype=bool)
        return out

    out = add_indicators(
        df,
        fast_ema=cfg.fast_ema,
        slow_ema=cfg.slow_ema,
        trend_ema=cfg.trend_ema,
        atr_length=cfg.atr_length,
    )

    high = out["high"].astype(float)
    low = out["low"].astype(float)
    open_ = out["open"].astype(float)
    close = out["close"].astype(float)
    ema_fast = out["ema_fast"].astype(float)
    ema_slow = out["ema_slow"].astype(float)
    ema_trend = out["ema_trend"].astype(float)

    # 1. Uptrend
    cond_uptrend = close > ema_trend

    # 2. Support bar definition
    is_support_bar = (low <= ema_slow) & (close > ema_slow)

    # 3. Recent support within lookback
    lookback = cfg.support_lookback
    if cfg.support_candle_can_trigger:
        recent_support = (
            is_support_bar.astype(int)
            .rolling(window=lookback + 1, min_periods=1)
            .max()
            .astype(bool)
        )
    else:
        recent_support = (
            is_support_bar.shift(1, fill_value=False)
            .astype(int)
            .rolling(window=lookback, min_periods=1)
            .max()
            .astype(bool)
        )

    # 4. Trigger: close > EMA20 or pct_above >= threshold
    candle_range = high - low
    raw_pct = np.where(
        candle_range > 0.0,
        (high - np.maximum(low, ema_fast)) / candle_range * 100.0,
        0.0,
    )
    pct_above = pd.Series(raw_pct, index=out.index, dtype=float)
    cond_trigger = (close > ema_fast) | (pct_above >= cfg.min_pct_above_fast_ema)

    # 5. Bullish candle
    cond_bullish = (
        (close > open_) if cfg.require_bullish_candle else pd.Series(True, index=out.index)
    )

    # 6. Close above slow EMA
    cond_above_slow = close > ema_slow

    long_signal = cond_uptrend & recent_support & cond_trigger & cond_bullish & cond_above_slow

    out["is_support_bar"] = is_support_bar
    out["recent_support"] = recent_support
    out["pct_above"] = pct_above
    out["long_signal"] = long_signal.fillna(False).astype(bool)
    return out


def build_queued_signal(
    df_signals: pd.DataFrame,
    index: int,
    symbol: str,
    timeframe: str,
    cfg: StrategyConfig,
) -> Optional[QueuedSignal]:
    """Create a QueuedSignal from closed candle `index` if long_signal is True."""
    if index < 0 or index >= len(df_signals):
        return None

    row = df_signals.iloc[index]
    if not bool(row["long_signal"]):
        return None

    signal_close = float(row["close"])
    ema_slow = float(row["ema_slow"])
    atr = float(row["atr"])
    initial_sl = ema_slow - cfg.sl_buffer_atr_mult * atr

    if initial_sl >= signal_close:
        return None

    return QueuedSignal(
        symbol=symbol,
        timeframe=timeframe,
        signal_time=pd.Timestamp(df_signals.index[index]).isoformat(),
        signal_close=signal_close,
        initial_sl=initial_sl,
        ema_slow=ema_slow,
        atr=atr,
        status="PENDING",
    )


def evaluate_gap_and_build_entry(
    queued: QueuedSignal,
    open_price: float,
    gap_rules: GapRulesConfig,
    strategy_cfg: StrategyConfig,
) -> tuple[Optional[SignalEvent], Optional[str]]:
    """Apply gap_rules to a queued signal at next morning's open price.

    Returns (SignalEvent, None) if valid, or (None, skip_reason) if rejected.
    """
    if open_price <= 0:
        return None, f"INVALID OPEN PRICE ({open_price})"

    gap_pct = ((open_price - queued.signal_close) / queued.signal_close) * 100.0

    if gap_rules.max_gap_up_pct is not None and gap_pct > gap_rules.max_gap_up_pct:
        return None, f"GAP UP {gap_pct:.2f}% > {gap_rules.max_gap_up_pct:.2f}%"

    if gap_rules.max_gap_down_pct is not None and gap_pct < -gap_rules.max_gap_down_pct:
        return None, f"GAP DOWN {gap_pct:.2f}% < -{gap_rules.max_gap_down_pct:.2f}%"

    if queued.initial_sl >= open_price:
        return None, f"OPEN ({open_price:.2f}) <= SL ({queued.initial_sl:.2f})"

    risk_points = open_price - queued.initial_sl
    target = open_price + risk_points * strategy_cfg.target_rr

    return (
        SignalEvent(
            symbol=queued.symbol,
            timeframe=queued.timeframe,
            signal_time=pd.Timestamp(queued.signal_time),
            entry_price=open_price,
            initial_sl=queued.initial_sl,
            target=target,
            risk_points=risk_points,
            ema_slow=queued.ema_slow,
            atr=queued.atr,
        ),
        None,
    )
