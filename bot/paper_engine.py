"""Pure paper trading lifecycle, position sizing, and statistics engine."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, replace
from typing import Optional

from bot.config import PaperConfig
from bot.strategy import SignalEvent


@dataclass(frozen=True)
class PaperTrade:
    """Represents a simulated LONG-ONLY paper trade."""

    id: str
    symbol: str
    timeframe: str
    status: str  # "OPEN" or "CLOSED"
    entry_time: str
    entry_price: float
    initial_sl: float
    current_sl: float
    target: float
    risk_points: float
    target_hit: bool
    target_hit_time: Optional[str]
    qty: int
    equity_before: float = 0.0
    risk_amount: float = 0.0
    exit_time: Optional[str] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None
    pnl_points: Optional[float] = None
    pnl_r: Optional[float] = None
    pnl_amount: Optional[float] = None
    equity_after: Optional[float] = None


@dataclass(frozen=True)
class TradeUpdateEvent:
    """Outcome of processing a single closed candle on an open trade."""

    closed: bool = False
    target_hit_now: bool = False
    sl_trailed: bool = False
    old_sl: float = 0.0
    new_sl: float = 0.0


@dataclass(frozen=True)
class TradeStats:
    """Aggregated performance statistics across closed trades."""

    total_trades: int
    wins: int
    losses: int
    win_rate: float
    total_pnl_points: float
    avg_points_per_trade: float
    target_hits: int
    best_trade: float
    worst_trade: float
    total_pnl_amount: float
    current_equity: float
    peak_equity: float
    max_drawdown_pct: float
    total_return_pct: float


def calculate_quantity(capital: float, risk_per_trade_pct: float, risk_points: float) -> int:
    """Calculate raw risk-based position size: floor(capital * risk% / risk_points), min 1."""
    if risk_points <= 0:
        raise ValueError(f"risk_points must be positive, got {risk_points}")
    raw_qty = math.floor((capital * (risk_per_trade_pct / 100.0)) / risk_points)
    return max(1, int(raw_qty))


def calculate_position_size(
    entry_price: float,
    risk_points: float,
    current_equity: float,
    open_trades: list[PaperTrade],
    paper_cfg: PaperConfig,
) -> tuple[int, float, Optional[str]]:
    """Compute position qty and risk_amount enforcing risk budget, position cap, and cash check.

    Returns (qty, risk_amount_used, cancel_reason). If qty < 1, cancel_reason is
    "insufficient capital".
    """
    if risk_points <= 0 or entry_price <= 0:
        return 0, 0.0, "insufficient capital"

    sizing_equity = current_equity if paper_cfg.compounding else paper_cfg.start_capital
    target_risk_amount = sizing_equity * (paper_cfg.risk_per_trade_pct / 100.0)

    # 1. Base risk-based qty
    qty = math.floor(target_risk_amount / risk_points)

    # 2. Total open risk cap: total open risk <= max_open_trades * target_risk_amount
    existing_open_risk = sum(t.risk_points * t.qty for t in open_trades)
    max_total_risk = paper_cfg.max_open_trades * target_risk_amount
    remaining_risk_budget = max_total_risk - existing_open_risk
    if remaining_risk_budget <= 0:
        return 0, 0.0, "insufficient capital"
    qty = min(qty, math.floor(remaining_risk_budget / risk_points))

    # 3. Single position value cap: qty * entry <= max_position_pct% of sizing_equity
    max_pos_value = sizing_equity * (paper_cfg.max_position_pct / 100.0)
    if qty * entry_price > max_pos_value:
        qty = math.floor(max_pos_value / entry_price)

    # 4. Available cash check: available_cash = sizing_equity - open positions value
    open_positions_value = sum(t.entry_price * t.qty for t in open_trades)
    available_cash = sizing_equity - open_positions_value
    if qty * entry_price > available_cash:
        qty = math.floor(max(0.0, available_cash) / entry_price)

    if qty < 1:
        return 0, 0.0, "insufficient capital"

    actual_risk_amount = float(qty) * risk_points
    return int(qty), actual_risk_amount, None


def generate_trade_id(symbol: str, entry_time_str: str) -> str:
    """Generate a deterministic-prefix unique trade ID."""
    clean_sym = symbol.replace(".", "_").upper()
    short_uid = uuid.uuid4().hex[:6].upper()
    ts_part = entry_time_str.replace("-", "").replace(":", "").replace(" ", "T")[:15]
    return f"RS-{clean_sym}-{ts_part}-{short_uid}"


def try_open_trade(
    signal: SignalEvent,
    current_equity: float,
    open_trades: list[PaperTrade],
    paper_cfg: PaperConfig,
    entry_time: Optional[str] = None,
    trade_id: Optional[str] = None,
) -> tuple[Optional[PaperTrade], Optional[str]]:
    """Attempt to open a PaperTrade applying sizing, position cap, and cash check."""
    qty, risk_amount, cancel_reason = calculate_position_size(
        entry_price=signal.entry_price,
        risk_points=signal.risk_points,
        current_equity=current_equity,
        open_trades=open_trades,
        paper_cfg=paper_cfg,
    )
    if cancel_reason is not None or qty < 1:
        return None, cancel_reason or "insufficient capital"

    entry_ts = entry_time or signal.signal_time.isoformat()
    tid = trade_id or generate_trade_id(signal.symbol, entry_ts)
    sizing_equity = current_equity if paper_cfg.compounding else paper_cfg.start_capital

    return (
        PaperTrade(
            id=tid,
            symbol=signal.symbol,
            timeframe=signal.timeframe,
            status="OPEN",
            entry_time=entry_ts,
            entry_price=signal.entry_price,
            initial_sl=signal.initial_sl,
            current_sl=signal.initial_sl,
            target=signal.target,
            risk_points=signal.risk_points,
            target_hit=False,
            target_hit_time=None,
            qty=qty,
            equity_before=sizing_equity,
            risk_amount=risk_amount,
        ),
        None,
    )


def open_trade(
    signal: SignalEvent,
    capital: float,
    paper_cfg: PaperConfig,
    entry_time: Optional[str] = None,
    trade_id: Optional[str] = None,
) -> PaperTrade:
    """Create a new OPEN PaperTrade directly (used when no cash/cap rejection is expected)."""
    entry_ts = entry_time or signal.signal_time.isoformat()
    tid = trade_id or generate_trade_id(signal.symbol, entry_ts)
    qty = calculate_quantity(capital, paper_cfg.risk_per_trade_pct, signal.risk_points)

    return PaperTrade(
        id=tid,
        symbol=signal.symbol,
        timeframe=signal.timeframe,
        status="OPEN",
        entry_time=entry_ts,
        entry_price=signal.entry_price,
        initial_sl=signal.initial_sl,
        current_sl=signal.initial_sl,
        target=signal.target,
        risk_points=signal.risk_points,
        target_hit=False,
        target_hit_time=None,
        qty=qty,
        equity_before=capital,
        risk_amount=float(qty) * signal.risk_points,
    )


def process_candle_for_trade(
    trade: PaperTrade,
    candle_time: str,
    candle_high: float,
    candle_low: float,
    trail_distance_mult: float,
) -> tuple[PaperTrade, TradeUpdateEvent]:
    """Advance an OPEN trade by one closed candle in exact priority order:

    a) If low <= current_sl: exit at current_sl ("SL HIT" or "TRAIL SL").
    b) Else if target not yet hit and high >= target: mark TARGET HIT, enter trailing mode.
    c) If still open and in trailing mode: SL = max(SL, high - R * trail_distance_mult).
    """
    if trade.status != "OPEN":
        return trade, TradeUpdateEvent()

    old_sl = trade.current_sl

    # a) Stop loss / trailing stop check first
    if candle_low <= trade.current_sl:
        exit_price = trade.current_sl
        exit_reason = "TRAIL SL" if trade.target_hit else "SL HIT"
        pnl_points = exit_price - trade.entry_price
        pnl_r = pnl_points / trade.risk_points
        pnl_amount = pnl_points * trade.qty

        updated = replace(
            trade,
            status="CLOSED",
            exit_time=candle_time,
            exit_price=exit_price,
            exit_reason=exit_reason,
            pnl_points=pnl_points,
            pnl_r=pnl_r,
            pnl_amount=pnl_amount,
        )
        return updated, TradeUpdateEvent(
            closed=True,
            target_hit_now=False,
            sl_trailed=False,
            old_sl=old_sl,
            new_sl=old_sl,
        )

    # b) Target hit check (only if not yet hit)
    target_hit_now = False
    updated = trade
    if not trade.target_hit and candle_high >= trade.target:
        target_hit_now = True
        updated = replace(
            trade,
            target_hit=True,
            target_hit_time=candle_time,
        )

    # c) Trailing SL ratchet (only moves up)
    sl_trailed = False
    new_sl = updated.current_sl
    if updated.target_hit:
        candidate_sl = candle_high - updated.risk_points * trail_distance_mult
        if candidate_sl > updated.current_sl:
            new_sl = candidate_sl
            sl_trailed = True
            updated = replace(updated, current_sl=new_sl)

    return updated, TradeUpdateEvent(
        closed=False,
        target_hit_now=target_hit_now,
        sl_trailed=sl_trailed,
        old_sl=old_sl,
        new_sl=new_sl,
    )


def compute_trade_stats(trades: list[PaperTrade], start_capital: float) -> TradeStats:
    """Compute summary performance, realized equity, peak equity, and max drawdown %."""
    closed = sorted(
        [t for t in trades if t.status == "CLOSED" and t.pnl_points is not None],
        key=lambda t: t.exit_time or "",
    )
    total_trades = len(closed)
    if total_trades == 0:
        return TradeStats(
            total_trades=0,
            wins=0,
            losses=0,
            win_rate=0.0,
            total_pnl_points=0.0,
            avg_points_per_trade=0.0,
            target_hits=0,
            best_trade=0.0,
            worst_trade=0.0,
            total_pnl_amount=0.0,
            current_equity=start_capital,
            peak_equity=start_capital,
            max_drawdown_pct=0.0,
            total_return_pct=0.0,
        )

    points_list = [float(t.pnl_points) for t in closed if t.pnl_points is not None]
    amounts_list = [float(t.pnl_amount or 0.0) for t in closed]
    wins = sum(1 for p in points_list if p > 0)
    losses = sum(1 for p in points_list if p <= 0)
    win_rate = (wins / total_trades) * 100.0
    total_pnl_points = sum(points_list)
    avg_points = total_pnl_points / total_trades
    target_hits = sum(1 for t in closed if t.target_hit)
    best_trade = max(points_list)
    worst_trade = min(points_list)
    total_pnl_amount = sum(amounts_list)

    # Realized equity curve for peak equity and max drawdown %
    equity = start_capital
    peak = start_capital
    max_dd_pct = 0.0
    for amt in amounts_list:
        equity += amt
        if equity > peak:
            peak = equity
        if peak > 0:
            dd_pct = ((peak - equity) / peak) * 100.0
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct

    current_equity = start_capital + total_pnl_amount
    total_return_pct = ((current_equity - start_capital) / start_capital) * 100.0

    return TradeStats(
        total_trades=total_trades,
        wins=wins,
        losses=losses,
        win_rate=win_rate,
        total_pnl_points=total_pnl_points,
        avg_points_per_trade=avg_points,
        target_hits=target_hits,
        best_trade=best_trade,
        worst_trade=worst_trade,
        total_pnl_amount=total_pnl_amount,
        current_equity=current_equity,
        peak_equity=peak,
        max_drawdown_pct=max_dd_pct,
        total_return_pct=total_return_pct,
    )
