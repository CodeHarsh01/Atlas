"""Historical backtest replay tests."""

from __future__ import annotations

from dataclasses import replace

from reversal_swing_bot.backtest import format_stats_table, run_backtest

from conftest import append_candle, build_signal_frame


def test_backtest_enters_on_signal_day_and_exits_on_gap(real_config):
    frame = build_signal_frame(end_day="2026-12-09", config=real_config)
    frame = append_candle(
        frame,
        day="2026-12-10",
        open_price=120.0,
        high=121.0,
        low=119.0,
        close=120.0,
    )
    result = run_backtest({"AAA.NS": frame}, real_config, start="2026-12-09")
    assert result.stats.total_trades == 1
    assert result.stats.losses == 1
    assert result.open_trades == ()
    closed = result.closed_trades[0]
    assert closed.exit_reason == "SL HIT"
    assert closed.exit_time == "2026-12-10"
    assert result.signals >= 1


def test_backtest_is_deterministic(real_config):
    frame = build_signal_frame(end_day="2026-12-09", config=real_config)
    frame = append_candle(
        frame,
        day="2026-12-10",
        open_price=120.0,
        high=121.0,
        low=119.0,
        close=120.0,
    )
    first = run_backtest({"AAA.NS": frame}, real_config)
    second = run_backtest({"AAA.NS": frame}, real_config)
    assert [t.id for t in first.trades] == [t.id for t in second.trades]
    assert first.stats.total_trades == second.stats.total_trades
    assert first.stats.total_points == second.stats.total_points


def test_backtest_respects_max_open_trades(real_config):
    cfg = replace(real_config, paper=replace(real_config.paper, max_open_trades=1))
    frame_a = build_signal_frame(end_day="2026-12-09", config=cfg)
    frame_b = build_signal_frame(end_day="2026-12-09", config=cfg)
    result = run_backtest({"AAA.NS": frame_a, "BBB.NS": frame_b}, cfg)
    assert len(result.open_trades) == 1
    assert result.skipped >= 1
    assert result.signals >= 2


def test_backtest_without_data_is_empty(real_config):
    result = run_backtest({}, real_config)
    assert result.stats.total_trades == 0
    assert result.open_trades == ()
    assert result.start == ""


def test_backtest_summary_mentions_key_metrics(real_config):
    frame = build_signal_frame(end_day="2026-12-09", config=real_config)
    result = run_backtest({"AAA.NS": frame}, real_config)
    text = format_stats_table(result, start_capital=real_config.paper.start_capital)
    assert "REVERSAL SWING BACKTEST" in text
    assert "Win rate" in text
    assert "Max drawdown" in text
