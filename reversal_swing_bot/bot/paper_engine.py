"""Pure paper-trading engine: sizing, lifecycle and statistics.

No network, clock, or filesystem access. The live jobs and the backtester both
call these functions so their behaviour cannot drift apart.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Iterable, Optional, Sequence

from .config import PaperConfig
from .indicators import series_max_drawdown_pct


@dataclass(frozen=True)
class PaperTrade:
    """A simulated LONG-only trade."""

    id: str
    symbol: str
    status: str  # OPEN / CLOSED
    signal_date: str  # YYYY-MM-DD
    entry_time: str
    entry_price: float
    initial_sl: float
    current_sl: float
    target: float
    risk_points: float
    trail_distance: float
    target_hit: bool
    target_hit_time: Optional[str]
    qty: int
    equity_before: float
    risk_amount: float
    signal_status: str  # PROVISIONAL / CONFIRMED / FLIPPED
    exit_time: Optional[str] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None
    pnl_points: Optional[float] = None
    pnl_r: Optional[float] = None
    pnl_amount: Optional[float] = None
    equity_after: Optional[float] = None
    last_managed_date: Optional[str] = None
    # Informational snapshot of the signal candle (useful for audits).
    ema20: Optional[float] = None
    ema50: Optional[float] = None
    ema100: Optional[float] = None
    atr: Optional[float] = None
    signal_close: Optional[float] = None
    quote_time: Optional[str] = None
    quote_staleness_seconds: Optional[float] = None


@dataclass(frozen=True)
class TradeEvent:
    """What happened to a trade while processing one daily candle."""

    closed: bool = False
    target_hit_now: bool = False
    sl_trailed: bool = False
    old_sl: float = 0.0
    new_sl: float = 0.0
    exit_reason: Optional[str] = None


@dataclass(frozen=True)
class TradeStats:
    """Performance statistics for the Summary sheet and backtester."""

    total_trades: int
    wins: int
    losses: int
    win_rate: float
    total_points: float
    avg_points: float
    avg_r: float
    target_hits: int
    best_trade: float
    worst_trade: float
    final_equity: float
    return_pct: float
    peak_equity: float
    max_drawdown_pct: float


def generate_trade_id(symbol: str, signal_date: str) -> str:
    """Deterministic trade ID; unique on (symbol, signal_date)."""
    clean = symbol.upper().replace(".", "_").replace("-", "_").replace("&", "_")
    compact_date = str(signal_date).replace("-", "")
    return f"RS-{clean}-{compact_date}"


def realized_pnl(closed_trades: Iterable[PaperTrade]) -> float:
    """Sum realized rupee PnL of closed trades."""
    return float(
        sum(float(t.pnl_amount or 0.0) for t in closed_trades if t.status == "CLOSED")
    )


def sizing_equity(
    start_capital: float,
    all_trades: Sequence[PaperTrade],
    compounding: bool,
) -> float:
    """Equity used for sizing: realized equity, or start capital if not compounding."""
    if not compounding:
        return float(start_capital)
    closed = [t for t in all_trades if t.status == "CLOSED"]
    return float(start_capital + realized_pnl(closed))


def open_positions_value(open_trades: Iterable[PaperTrade]) -> float:
    """Entry-value of currently open positions."""
    return float(sum(t.entry_price * t.qty for t in open_trades if t.status == "OPEN"))


def calculate_position_size(
    *,
    entry_price: float,
    risk_points: float,
    equity: float,
    open_trades: Sequence[PaperTrade],
    cfg: PaperConfig,
) -> tuple[int, float, Optional[str]]:
    """Return ``(qty, actual_risk_amount, skip_reason)``.

    Applies, in order: risk-per-trade budget, the max-position-percentage cap,
    and available cash (equity minus the entry value of open positions).
    """
    if entry_price <= 0 or risk_points <= 0 or equity <= 0:
        return 0, 0.0, "insufficient capital"

    risk_budget = equity * (cfg.risk_per_trade_pct / 100.0)
    qty = math.floor(risk_budget / risk_points)

    max_position_value = equity * (cfg.max_position_pct / 100.0)
    qty = min(qty, math.floor(max_position_value / entry_price))

    available_cash = equity - open_positions_value(open_trades)
    qty = min(qty, math.floor(max(0.0, available_cash) / entry_price))

    qty = int(max(0, qty))
    if qty < 1:
        return 0, 0.0, "insufficient capital"
    return qty, float(qty) * risk_points, None


def create_paper_trade(
    *,
    symbol: str,
    signal_date: str,
    entry_time: str,
    entry_price: float,
    stop_loss: float,
    equity: float,
    open_trades: Sequence[PaperTrade],
    cfg: PaperConfig,
    target_rr: float = 1.25,
    trail_distance_mult: float = 0.75,
    signal_status: str = "PROVISIONAL",
    ema20: Optional[float] = None,
    ema50: Optional[float] = None,
    ema100: Optional[float] = None,
    atr: Optional[float] = None,
    signal_close: Optional[float] = None,
    quote_time: Optional[str] = None,
    quote_staleness_seconds: Optional[float] = None,
) -> tuple[Optional[PaperTrade], Optional[str]]:
    """Build an OPEN trade after validating SL and sizing.

    Returns ``(trade, None)`` or ``(None, skip_reason)``.
    """
    if not math.isfinite(entry_price) or entry_price <= 0:
        return None, "invalid entry price"
    if not math.isfinite(stop_loss):
        return None, "invalid SL"
    risk_points = float(entry_price - stop_loss)
    if risk_points <= 0:
        return None, "invalid SL"

    qty, actual_risk, reason = calculate_position_size(
        entry_price=entry_price,
        risk_points=risk_points,
        equity=equity,
        open_trades=open_trades,
        cfg=cfg,
    )
    if reason is not None or qty < 1:
        return None, reason or "insufficient capital"

    trade = PaperTrade(
        id=generate_trade_id(symbol, signal_date),
        symbol=symbol,
        status="OPEN",
        signal_date=signal_date,
        entry_time=entry_time,
        entry_price=float(entry_price),
        initial_sl=float(stop_loss),
        current_sl=float(stop_loss),
        target=float(entry_price + risk_points * target_rr),
        risk_points=risk_points,
        trail_distance=float(risk_points * trail_distance_mult),
        target_hit=False,
        target_hit_time=None,
        qty=qty,
        equity_before=float(equity),
        risk_amount=float(actual_risk),
        signal_status=signal_status,
        ema20=_finite_or_none(ema20),
        ema50=_finite_or_none(ema50),
        ema100=_finite_or_none(ema100),
        atr=_finite_or_none(atr),
        signal_close=_finite_or_none(signal_close),
        quote_time=quote_time,
        quote_staleness_seconds=quote_staleness_seconds,
    )
    return trade, None


def apply_candle(
    trade: PaperTrade,
    *,
    candle_date: str,
    candle_open: float,
    candle_high: float,
    candle_low: float,
    slippage_pct: float,
) -> tuple[PaperTrade, TradeEvent]:
    """Advance an OPEN trade by one final daily candle.

    Priority:
      a) low <= current SL: exit at ``min(open, SL)`` worse by slippage.
         Reason is SL HIT unless the target had already been hit (TRAIL SL).
      b) target not yet hit and high >= target: mark TARGET HIT, trail mode.
      c) if trailing: SL = max(SL, high - trail_distance). Applies next day.
    """
    if trade.status != "OPEN":
        return trade, TradeEvent(old_sl=trade.current_sl, new_sl=trade.current_sl)

    old_sl = float(trade.current_sl)
    slip = max(0.0, float(slippage_pct)) / 100.0

    # a) Stop is checked before the target on the same candle.
    if candle_low <= trade.current_sl:
        raw_exit = min(float(candle_open), float(trade.current_sl))
        exit_price = raw_exit * (1.0 - slip)
        exit_reason = "TRAIL SL" if trade.target_hit else "SL HIT"
        pnl_points = exit_price - trade.entry_price
        pnl_r = pnl_points / trade.risk_points if trade.risk_points else 0.0
        pnl_amount = pnl_points * trade.qty
        closed = replace(
            trade,
            status="CLOSED",
            exit_time=candle_date,
            exit_price=float(exit_price),
            exit_reason=exit_reason,
            pnl_points=float(pnl_points),
            pnl_r=float(pnl_r),
            pnl_amount=float(pnl_amount),
            last_managed_date=candle_date,
        )
        return closed, TradeEvent(
            closed=True,
            target_hit_now=False,
            sl_trailed=False,
            old_sl=old_sl,
            new_sl=old_sl,
            exit_reason=exit_reason,
        )

    updated = trade
    target_hit_now = False
    if not trade.target_hit and candle_high >= trade.target:
        target_hit_now = True
        updated = replace(
            updated,
            target_hit=True,
            target_hit_time=candle_date,
        )

    sl_trailed = False
    new_sl = float(updated.current_sl)
    if updated.target_hit:
        candidate = float(candle_high) - float(updated.trail_distance)
        if candidate > updated.current_sl:
            new_sl = candidate
            sl_trailed = True
            updated = replace(updated, current_sl=new_sl)

    updated = replace(updated, last_managed_date=candle_date)
    return updated, TradeEvent(
        closed=False,
        target_hit_now=target_hit_now,
        sl_trailed=sl_trailed,
        old_sl=old_sl,
        new_sl=new_sl,
    )


def mark_signal_status(trade: PaperTrade, final_signal: bool) -> PaperTrade:
    """Return the trade marked CONFIRMED or FLIPPED after the final candle."""
    return replace(trade, signal_status="CONFIRMED" if final_signal else "FLIPPED")


def set_equity_after(trade: PaperTrade, equity_before_close: float) -> PaperTrade:
    """Attach ``equity_after`` to a just-closed trade."""
    if trade.pnl_amount is None:
        return trade
    return replace(trade, equity_after=float(equity_before_close + trade.pnl_amount))


def compute_stats(
    trades: Sequence[PaperTrade],
    start_capital: float,
) -> TradeStats:
    """Compute closed-trade performance, realized equity and max drawdown."""
    closed = sorted(
        [t for t in trades if t.status == "CLOSED" and t.pnl_points is not None],
        key=lambda t: (t.exit_time or "", t.id),
    )
    target_hits = sum(1 for t in trades if t.target_hit)
    if not closed:
        return TradeStats(
            total_trades=0,
            wins=0,
            losses=0,
            win_rate=0.0,
            total_points=0.0,
            avg_points=0.0,
            avg_r=0.0,
            target_hits=target_hits,
            best_trade=0.0,
            worst_trade=0.0,
            final_equity=float(start_capital),
            return_pct=0.0,
            peak_equity=float(start_capital),
            max_drawdown_pct=0.0,
        )

    points = [float(t.pnl_points or 0.0) for t in closed]
    r_values = [float(t.pnl_r or 0.0) for t in closed]
    amounts = [float(t.pnl_amount or 0.0) for t in closed]
    wins = sum(1 for value in points if value > 0)
    losses = len(points) - wins
    total_points = sum(points)
    total_amount = sum(amounts)

    equity_curve = [float(start_capital)]
    equity = float(start_capital)
    for amount in amounts:
        equity += amount
        equity_curve.append(equity)

    final_equity = float(start_capital + total_amount)
    return TradeStats(
        total_trades=len(closed),
        wins=wins,
        losses=losses,
        win_rate=(wins / len(closed)) * 100.0,
        total_points=float(total_points),
        avg_points=float(total_points / len(closed)),
        avg_r=float(sum(r_values) / len(r_values)),
        target_hits=int(target_hits),
        best_trade=float(max(points)),
        worst_trade=float(min(points)),
        final_equity=final_equity,
        return_pct=(final_equity - start_capital) / start_capital * 100.0,
        peak_equity=float(max(equity_curve)),
        max_drawdown_pct=series_max_drawdown_pct(equity_curve),
    )


def _finite_or_none(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None
