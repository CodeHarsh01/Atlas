"""Indicator and strategy-rule tests."""

from __future__ import annotations

from dataclasses import replace

import pandas as pd

from reversal_swing_bot.bot.indicators import add_indicators, ema, series_max_drawdown_pct
from reversal_swing_bot.bot.strategy import (
    append_provisional_candle,
    compute_pct_above,
    evaluate_signals,
    latest_signal,
)

from conftest import build_signal_frame


def _evaluated(frame: pd.DataFrame, config):
    return evaluate_signals(frame, config.strategy)


def test_ema_reuses_slow_series_when_trend_equals_slow(signal_frame, real_config):
    out = add_indicators(
        signal_frame,
        fast_ema=real_config.strategy.fast_ema,
        slow_ema=real_config.strategy.slow_ema,
        trend_ema=real_config.strategy.slow_ema,
        atr_length=real_config.strategy.atr_length,
    )
    assert out["ema_trend"].equals(out["ema_slow"])


def test_trend_ema_is_configurable(signal_frame, real_config):
    out = add_indicators(
        signal_frame,
        fast_ema=real_config.strategy.fast_ema,
        slow_ema=real_config.strategy.slow_ema,
        trend_ema=100,
        atr_length=real_config.strategy.atr_length,
    )
    assert not out["ema_trend"].equals(out["ema_slow"])
    assert out["ema_trend"].equals(ema(signal_frame["close"], 100))


def test_clean_uptrend_with_prior_support_is_a_signal(real_config):
    frame = build_signal_frame(config=real_config)
    is_signal, row = latest_signal(frame, real_config.strategy)
    assert is_signal
    assert bool(row["recent_support"])
    assert row["close"] > row["ema_slow"]
    assert row["close"] > row["ema_fast"]
    assert row["close"] > row["open"]


def test_support_on_current_candle_alone_is_rejected(real_config):
    frame = build_signal_frame(config=real_config, support_offset=0)
    indicators = add_indicators(
        frame,
        fast_ema=real_config.strategy.fast_ema,
        slow_ema=real_config.strategy.slow_ema,
        trend_ema=real_config.strategy.trend_ema,
        atr_length=real_config.strategy.atr_length,
    )
    last = len(frame) - 1
    frame.iloc[last, frame.columns.get_loc("low")] = (
        float(indicators["ema_slow"].iloc[last]) * 0.98
    )
    is_signal, row = latest_signal(frame, real_config.strategy)
    assert bool(row["is_support_bar"])
    assert not bool(row["recent_support"])
    assert not is_signal


def test_support_at_five_candles_is_included(real_config):
    frame = build_signal_frame(config=real_config, support_offset=5)
    is_signal, _ = latest_signal(frame, real_config.strategy)
    assert is_signal


def test_support_at_six_candles_is_excluded(real_config):
    frame = build_signal_frame(config=real_config, support_offset=6)
    is_signal, row = latest_signal(frame, real_config.strategy)
    assert not bool(row["recent_support"])
    assert not is_signal


def test_trigger_uses_pct_above_when_close_is_below_ema20(real_config):
    frame = build_signal_frame(config=real_config)
    indicators = add_indicators(
        frame,
        fast_ema=real_config.strategy.fast_ema,
        slow_ema=real_config.strategy.slow_ema,
        trend_ema=real_config.strategy.trend_ema,
        atr_length=real_config.strategy.atr_length,
    )
    last = len(frame) - 1
    ema_fast = float(indicators["ema_fast"].iloc[last])
    close = ema_fast - 2.0
    frame.iloc[last, frame.columns.get_loc("close")] = close
    frame.iloc[last, frame.columns.get_loc("open")] = close - 0.5
    frame.iloc[last, frame.columns.get_loc("high")] = ema_fast + 6.0
    frame.iloc[last, frame.columns.get_loc("low")] = ema_fast - 3.0

    is_signal, row = latest_signal(frame, real_config.strategy)
    assert row["close"] < row["ema_fast"]
    assert row["pct_above"] >= real_config.strategy.min_pct_above_fast_ema
    assert row["close"] > row["ema_slow"]
    assert is_signal


def test_bearish_candle_is_rejected(real_config):
    frame = build_signal_frame(config=real_config)
    last = len(frame) - 1
    close = float(frame.iloc[last]["close"])
    frame.iloc[last, frame.columns.get_loc("open")] = close + 0.5
    frame.iloc[last, frame.columns.get_loc("high")] = close + 1.0
    is_signal, row = latest_signal(frame, real_config.strategy)
    assert row["close"] < row["open"]
    assert not is_signal


def test_uptrend_uses_configured_trend_ema(real_config):
    # A 20-period trend EMA sits above the 50-period EMA in an uptrend, so a
    # close between them passes rule 6 (close > EMA50) but fails rule 1.
    strategy = replace(real_config.strategy, trend_ema=20)
    cfg = replace(real_config, strategy=strategy)
    frame = build_signal_frame(config=cfg)
    indicators = add_indicators(
        frame,
        fast_ema=strategy.fast_ema,
        slow_ema=strategy.slow_ema,
        trend_ema=strategy.trend_ema,
        atr_length=strategy.atr_length,
    )
    last = len(frame) - 1
    midpoint = (
        float(indicators["ema_slow"].iloc[last])
        + float(indicators["ema_trend"].iloc[last])
    ) / 2
    frame.iloc[last, frame.columns.get_loc("close")] = midpoint
    frame.iloc[last, frame.columns.get_loc("open")] = midpoint - 0.5
    frame.iloc[last, frame.columns.get_loc("high")] = midpoint + 0.9
    frame.iloc[last, frame.columns.get_loc("low")] = midpoint - 0.9

    is_signal, row = latest_signal(frame, strategy)
    assert row["close"] > row["ema_slow"]
    assert row["close"] < row["ema_trend"]
    assert not is_signal


def test_rule_six_close_above_slow_is_required_even_when_uptrend_passes(real_config):
    strategy = replace(real_config.strategy, trend_ema=100)
    cfg = replace(real_config, strategy=strategy)
    frame = build_signal_frame(config=cfg)
    indicators = add_indicators(
        frame,
        fast_ema=strategy.fast_ema,
        slow_ema=strategy.slow_ema,
        trend_ema=strategy.trend_ema,
        atr_length=strategy.atr_length,
    )
    last = len(frame) - 1
    ema_fast = float(indicators["ema_fast"].iloc[last])
    ema_slow = float(indicators["ema_slow"].iloc[last])
    close = ema_slow - 2.0
    frame.iloc[last, frame.columns.get_loc("close")] = close
    frame.iloc[last, frame.columns.get_loc("open")] = close - 0.5
    frame.iloc[last, frame.columns.get_loc("high")] = ema_fast + 10.0
    frame.iloc[last, frame.columns.get_loc("low")] = close - 3.0

    is_signal, row = latest_signal(frame, strategy)
    assert row["close"] > row["ema_trend"]
    assert row["close"] < row["ema_slow"]
    assert not is_signal


def test_pct_above_handles_zero_range():
    assert compute_pct_above(100.0, 100.0, 99.0) == 0.0
    assert compute_pct_above(110.0, 100.0, 100.0) == 100.0
    assert compute_pct_above(110.0, 100.0, 105.0) == 50.0


def test_provisional_candle_replaces_today_and_keeps_signal(real_config):
    frame = build_signal_frame(config=real_config, end_day="2026-12-10")
    history, today = frame.iloc[:-1], frame.iloc[-1]
    provisional = append_provisional_candle(
        history,
        day=pd.Timestamp("2026-12-10").date(),
        open_price=float(today["open"]),
        high=float(today["high"]),
        low=float(today["low"]),
        close=float(today["close"]),
    )
    assert len(provisional) == len(history) + 1
    is_signal, row = latest_signal(provisional, real_config.strategy)
    assert is_signal
    assert pd.Timestamp(provisional.index[-1]).date().isoformat() == "2026-12-10"


def test_series_max_drawdown():
    assert series_max_drawdown_pct([100, 110, 99, 120]) == (110 - 99) / 110 * 100
    assert series_max_drawdown_pct([]) == 0.0
