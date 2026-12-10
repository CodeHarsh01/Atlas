"""Paper-engine tests: sizing, stop/target priority, gaps and trailing."""

from __future__ import annotations

from dataclasses import replace

import pytest

from reversal_swing_bot.bot.paper_engine import (
    PaperTrade,
    apply_candle,
    calculate_position_size,
    compute_stats,
    create_paper_trade,
    generate_trade_id,
    mark_signal_status,
)


def _paper(real_config, **overrides):
    return replace(real_config.paper, **overrides)


def _open_trade(
    *,
    symbol: str = "AAA.NS",
    entry_price: float = 100.0,
    stop_loss: float = 95.0,
    qty: int = 10,
    trail_distance: float = 3.75,
    target_hit: bool = False,
    current_sl: float | None = None,
) -> PaperTrade:
    risk = entry_price - stop_loss
    return PaperTrade(
        id=generate_trade_id(symbol, "2026-12-09"),
        symbol=symbol,
        status="OPEN",
        signal_date="2026-12-09",
        entry_time="2026-12-09T15:20:00+05:30",
        entry_price=entry_price,
        initial_sl=stop_loss,
        current_sl=stop_loss if current_sl is None else current_sl,
        target=entry_price + risk * 1.25,
        risk_points=risk,
        trail_distance=trail_distance,
        target_hit=target_hit,
        target_hit_time="2026-12-10" if target_hit else None,
        qty=qty,
        equity_before=100_000.0,
        risk_amount=risk * qty,
        signal_status="PROVISIONAL",
        last_managed_date="2026-12-09",
    )


def test_create_paper_trade_sets_target_and_trail(real_config):
    trade, reason = create_paper_trade(
        symbol="AAA.NS",
        signal_date="2026-12-09",
        entry_time="2026-12-09T15:20:00+05:30",
        entry_price=100.0,
        stop_loss=95.0,
        equity=100_000.0,
        open_trades=[],
        cfg=_paper(real_config),
    )
    assert reason is None and trade is not None
    assert trade.target == pytest.approx(106.25)
    assert trade.trail_distance == pytest.approx(3.75)
    assert trade.risk_points == pytest.approx(5.0)
    assert trade.id == "RS-AAA_NS-20261209"
    assert trade.status == "OPEN"


def test_position_size_uses_risk_budget(real_config):
    qty, risk_amount, reason = calculate_position_size(
        entry_price=100.0,
        risk_points=10.0,
        equity=100_000.0,
        open_trades=[],
        cfg=_paper(real_config, risk_per_trade_pct=1.0, max_position_pct=100.0),
    )
    assert reason is None
    assert qty == 100
    assert risk_amount == pytest.approx(1_000.0)


def test_position_size_respects_max_position_percentage(real_config):
    qty, _, reason = calculate_position_size(
        entry_price=100.0,
        risk_points=10.0,
        equity=100_000.0,
        open_trades=[],
        cfg=_paper(real_config, risk_per_trade_pct=1.0, max_position_pct=5.0),
    )
    assert reason is None
    assert qty == 50


def test_position_size_respects_available_cash(real_config):
    existing = _open_trade(entry_price=100.0, qty=990)
    qty, _, reason = calculate_position_size(
        entry_price=100.0,
        risk_points=10.0,
        equity=100_000.0,
        open_trades=[existing],
        cfg=_paper(real_config, risk_per_trade_pct=1.0, max_position_pct=100.0),
    )
    assert reason is None
    assert qty == 10


def test_position_size_rejects_when_budget_too_small(real_config):
    qty, _, reason = calculate_position_size(
        entry_price=100.0,
        risk_points=200.0,
        equity=1_000.0,
        open_trades=[],
        cfg=_paper(real_config),
    )
    assert qty == 0
    assert reason == "insufficient capital"


def test_stop_is_checked_before_target_on_the_same_candle(real_config):
    trade = _open_trade()
    updated, event = apply_candle(
        trade,
        candle_date="2026-12-10",
        candle_open=100.0,
        candle_high=120.0,  # target would have been hit
        candle_low=90.0,    # but the stop is touched first
        slippage_pct=0.0,
    )
    assert event.closed
    assert updated.exit_reason == "SL HIT"
    assert updated.exit_price == pytest.approx(95.0)
    assert updated.pnl_points == pytest.approx(-5.0)


def test_gap_down_exits_at_open_with_slippage(real_config):
    trade = _open_trade()
    updated, event = apply_candle(
        trade,
        candle_date="2026-12-10",
        candle_open=90.0,
        candle_high=92.0,
        candle_low=89.0,
        slippage_pct=0.05,
    )
    assert event.closed
    assert updated.exit_reason == "SL HIT"
    assert updated.exit_price == pytest.approx(90.0 * (1 - 0.0005))


def test_target_hit_trails_and_exits_next_day(real_config):
    trade = _open_trade()
    updated, event = apply_candle(
        trade,
        candle_date="2026-12-10",
        candle_open=100.0,
        candle_high=108.0,
        candle_low=100.0,
        slippage_pct=0.0,
    )
    assert not event.closed
    assert event.target_hit_now
    assert updated.target_hit
    assert updated.current_sl == pytest.approx(104.25)
    assert updated.last_managed_date == "2026-12-10"

    closed, event2 = apply_candle(
        updated,
        candle_date="2026-12-11",
        candle_open=105.0,
        candle_high=106.0,
        candle_low=103.0,
        slippage_pct=0.0,
    )
    assert event2.closed
    assert closed.exit_reason == "TRAIL SL"
    assert closed.exit_price == pytest.approx(104.25)
    assert closed.pnl_points > 0


def test_trailing_stop_never_moves_down(real_config):
    trade = _open_trade(target_hit=True, current_sl=104.25)
    updated, event = apply_candle(
        trade,
        candle_date="2026-12-10",
        candle_open=105.0,
        candle_high=106.0,
        candle_low=105.0,
        slippage_pct=0.0,
    )
    assert event.closed is False
    assert event.sl_trailed is False
    assert updated.current_sl == pytest.approx(104.25)


def test_mark_signal_status_and_stats(real_config):
    trade = _open_trade()
    confirmed = mark_signal_status(trade, True)
    flipped = mark_signal_status(trade, False)
    assert confirmed.signal_status == "CONFIRMED"
    assert flipped.signal_status == "FLIPPED"

    first = replace(
        _open_trade(symbol="AAA.NS"),
        status="CLOSED",
        exit_time="2026-12-10",
        exit_price=106.0,
        exit_reason="TARGET",
        pnl_points=6.0,
        pnl_r=1.2,
        pnl_amount=60.0,
        equity_after=100_060.0,
    )
    second = replace(
        _open_trade(symbol="BBB.NS"),
        status="CLOSED",
        exit_time="2026-12-11",
        exit_price=94.0,
        exit_reason="SL HIT",
        pnl_points=-6.0,
        pnl_r=-1.2,
        pnl_amount=-60.0,
        equity_after=100_000.0,
    )
    stats = compute_stats([first, second], 100_000.0)
    assert stats.total_trades == 2
    assert stats.wins == 1
    assert stats.losses == 1
    assert stats.win_rate == pytest.approx(50.0)
    assert stats.total_points == pytest.approx(0.0)
    assert stats.final_equity == pytest.approx(100_000.0)
    assert stats.peak_equity == pytest.approx(100_060.0)
    assert stats.max_drawdown_pct > 0
