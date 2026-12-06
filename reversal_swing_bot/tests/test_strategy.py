"""Unit tests for Reversal Swing strategy signal conditions and gap rules."""

from __future__ import annotations

import pandas as pd
import pytest

from bot.config import GapRulesConfig, StrategyConfig
from bot.strategy import (
    QueuedSignal,
    compute_pct_above,
    drop_in_progress_candle,
    evaluate_gap_and_build_entry,
    evaluate_signals,
)


def _make_base_df(n: int = 120, base_price: float = 100.0) -> pd.DataFrame:
    """Create a steadily rising OHLCV DataFrame where all EMAs are well-behaved."""
    dates = pd.date_range("2025-01-01", periods=n, freq="B", tz="Asia/Kolkata")
    closes = [base_price + i * 0.5 for i in range(n)]
    opens = [c - 0.3 for c in closes]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": [10000] * n},
        index=dates,
    )


def test_pct_above_zero_when_high_equals_low() -> None:
    assert compute_pct_above(100.0, 100.0, 95.0) == 0.0


def test_signal_rejects_trend_fail() -> None:
    df = _make_base_df(120)
    # Force last bar close way below EMA100 while still > open
    df.iloc[-2, df.columns.get_loc("low")] = 50.0  # support bar attempt
    df.iloc[-1, df.columns.get_loc("open")] = 50.0
    df.iloc[-1, df.columns.get_loc("high")] = 60.0
    df.iloc[-1, df.columns.get_loc("low")] = 49.0
    df.iloc[-1, df.columns.get_loc("close")] = 55.0

    sig = evaluate_signals(df, StrategyConfig())
    assert bool(sig.iloc[-1]["long_signal"]) is False


def test_signal_rejects_no_recent_support() -> None:
    df = _make_base_df(120)
    # In steadily rising df, low is always close - 0.5, well above EMA50 -> no support bars
    sig = evaluate_signals(df, StrategyConfig())
    assert bool(sig.iloc[-1]["recent_support"]) is False
    assert bool(sig.iloc[-1]["long_signal"]) is False


def test_support_candle_itself_cannot_trigger() -> None:
    df = _make_base_df(120)
    # Pre-calculate EMAs to craft an exact support bar on the LAST candle only
    pre = evaluate_signals(df, StrategyConfig())
    ema50 = float(pre.iloc[-1]["ema_slow"])
    ema20 = float(pre.iloc[-1]["ema_fast"])

    # Make last candle dip to ema50 (support bar) and close bullishly above ema20
    df.iloc[-1, df.columns.get_loc("low")] = ema50 - 0.5
    df.iloc[-1, df.columns.get_loc("open")] = ema50 + 0.2
    df.iloc[-1, df.columns.get_loc("close")] = ema20 + 2.0
    df.iloc[-1, df.columns.get_loc("high")] = ema20 + 2.5

    sig = evaluate_signals(df, StrategyConfig(support_candle_can_trigger=False))
    assert bool(sig.iloc[-1]["is_support_bar"]) is True
    assert bool(sig.iloc[-1]["recent_support"]) is False
    assert bool(sig.iloc[-1]["long_signal"]) is False


def test_signal_rejects_bearish_candle() -> None:
    df = _make_base_df(120)
    pre = evaluate_signals(df, StrategyConfig())
    ema50_prev = float(pre.iloc[-2]["ema_slow"])
    ema20_last = float(pre.iloc[-1]["ema_fast"])

    # Previous bar is support bar
    df.iloc[-2, df.columns.get_loc("low")] = ema50_prev - 0.5
    df.iloc[-2, df.columns.get_loc("close")] = ema50_prev + 1.0

    # Last bar is bearish (close < open) even though close > ema20
    df.iloc[-1, df.columns.get_loc("open")] = ema20_last + 3.0
    df.iloc[-1, df.columns.get_loc("close")] = ema20_last + 1.0
    df.iloc[-1, df.columns.get_loc("high")] = ema20_last + 3.5
    df.iloc[-1, df.columns.get_loc("low")] = ema20_last + 0.5

    sig = evaluate_signals(df, StrategyConfig(require_bullish_candle=True))
    assert bool(sig.iloc[-1]["recent_support"]) is True
    assert bool(sig.iloc[-1]["long_signal"]) is False


def test_signal_triggers_via_close_above_ema20() -> None:
    df = _make_base_df(120)
    pre = evaluate_signals(df, StrategyConfig())
    ema50_prev = float(pre.iloc[-2]["ema_slow"])
    ema20_last = float(pre.iloc[-1]["ema_fast"])

    # Bar -2 is a support bar
    df.iloc[-2, df.columns.get_loc("low")] = ema50_prev - 0.5
    df.iloc[-2, df.columns.get_loc("close")] = ema50_prev + 1.0

    # Bar -1 closes bullishly above EMA20 (even with huge lower wick so pct_above < 60)
    df.iloc[-1, df.columns.get_loc("low")] = ema20_last - 10.0
    df.iloc[-1, df.columns.get_loc("open")] = ema20_last - 1.0
    df.iloc[-1, df.columns.get_loc("close")] = ema20_last + 1.0
    df.iloc[-1, df.columns.get_loc("high")] = ema20_last + 1.5

    sig = evaluate_signals(df, StrategyConfig())
    assert float(sig.iloc[-1]["pct_above"]) < 60.0
    assert bool(sig.iloc[-1]["long_signal"]) is True


def test_signal_triggers_via_60_pct_rule_when_close_below_ema20() -> None:
    df = _make_base_df(120)
    pre = evaluate_signals(df, StrategyConfig())
    ema50_prev = float(pre.iloc[-2]["ema_slow"])
    ema20_last = float(pre.iloc[-1]["ema_fast"])

    # Bar -2 is a support bar
    df.iloc[-2, df.columns.get_loc("low")] = ema50_prev - 0.5
    df.iloc[-2, df.columns.get_loc("close")] = ema50_prev + 1.0

    # Bar -1 has close <= ema_fast (e.g. midway between ema50 and ema20),
    # while high extends well above ema20_last so pct_above >= 60%.
    mid_close = (ema50_prev + ema20_last) / 2.0
    df.iloc[-1, df.columns.get_loc("low")] = mid_close - 1.0
    df.iloc[-1, df.columns.get_loc("open")] = mid_close - 0.5
    df.iloc[-1, df.columns.get_loc("close")] = mid_close
    df.iloc[-1, df.columns.get_loc("high")] = ema20_last + 30.0

    sig = evaluate_signals(df, StrategyConfig())
    assert float(sig.iloc[-1]["close"]) <= float(sig.iloc[-1]["ema_fast"])
    assert float(sig.iloc[-1]["pct_above"]) >= 60.0
    assert bool(sig.iloc[-1]["long_signal"]) is True


def test_drop_in_progress_daily_candle() -> None:
    dates = pd.date_range("2026-12-03", periods=3, freq="B", tz="Asia/Kolkata")
    df = pd.DataFrame(
        {"open": [1, 2, 3], "high": [2, 3, 4], "low": [1, 2, 3], "close": [1.5, 2.5, 3.5]},
        index=dates,
    )
    # 2026-12-07 is Monday; last bar is 2026-12-07
    before_close = pd.Timestamp("2026-12-07 14:00:00", tz="Asia/Kolkata")
    after_close = pd.Timestamp("2026-12-07 16:00:00", tz="Asia/Kolkata")

    dropped = drop_in_progress_candle(df, "1d", now=before_close)
    kept = drop_in_progress_candle(df, "1d", now=after_close)
    assert len(dropped) == 2
    assert len(kept) == 3


def test_gap_rules_evaluation() -> None:
    queued = QueuedSignal(
        symbol="RELIANCE.NS",
        timeframe="1d",
        signal_time="2026-12-04T00:00:00+05:30",
        signal_close=100.0,
        initial_sl=95.0,
        ema_slow=98.0,
        atr=1.67,
    )
    gap_cfg = GapRulesConfig(max_gap_up_pct=3.0, max_gap_down_pct=2.0, skip_if_open_below_sl=True)
    strat_cfg = StrategyConfig(target_rr=1.2)

    # Gap up > 3%
    ev, reason = evaluate_gap_and_build_entry(queued, 103.5, gap_cfg, strat_cfg)
    assert ev is None and reason is not None and "GAP UP" in reason

    # Gap down > 2%
    ev, reason = evaluate_gap_and_build_entry(queued, 97.5, gap_cfg, strat_cfg)
    assert ev is None and reason is not None and "GAP DOWN" in reason

    # Open <= SL
    ev, reason = evaluate_gap_and_build_entry(
        queued, 94.0, GapRulesConfig(max_gap_up_pct=None, max_gap_down_pct=None), strat_cfg
    )
    assert ev is None and reason is not None and "SL" in reason

    # Valid open
    ev, reason = evaluate_gap_and_build_entry(queued, 101.0, gap_cfg, strat_cfg)
    assert reason is None and ev is not None
    assert ev.entry_price == 101.0
    assert ev.risk_points == pytest.approx(6.0)
    assert ev.target == pytest.approx(101.0 + 6.0 * 1.2)
