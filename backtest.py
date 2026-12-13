#!/usr/bin/env python3
"""Historical backtest using the exact live strategy and paper engine.

Entry model (mirrors the live jobs):

* A signal is evaluated on day D's final daily candle.
* Entry happens at day D's close plus slippage, because Job A enters on the
  provisional candle a few minutes before the close.
* Once open, a trade is managed from D+1 onwards. The stop is checked before
  the target on every candle, gap-downs exit at the open, and a trailing stop
  ratchets from the next candle.
* Signals are evaluated with the same ``evaluate_signals`` / ``create_paper_trade``
  / ``apply_candle`` functions the scheduled bot uses, so rules cannot drift.

This is a research tool only. It never places orders.
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from bot.config import Config, load_config  # noqa: E402
from bot.paper_engine import (  # noqa: E402
    PaperTrade,
    TradeStats,
    apply_candle,
    compute_stats,
    create_paper_trade,
    set_equity_after,
    sizing_equity,
)
from bot.providers import YFinanceProvider  # noqa: E402
from bot.runtime import load_environment, setup_logging  # noqa: E402
from bot.strategy import evaluate_signals  # noqa: E402


LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class BacktestResult:
    """Closed trades, still-open trades, signals and performance statistics."""

    trades: tuple[PaperTrade, ...]
    open_trades: tuple[PaperTrade, ...]
    stats: TradeStats
    signals: int
    skipped: int
    start: str
    end: str

    @property
    def closed_trades(self) -> tuple[PaperTrade, ...]:
        return tuple(t for t in self.trades if t.status == "CLOSED")


def run_backtest(
    data_by_symbol: Mapping[str, pd.DataFrame],
    config: Config,
    *,
    compounding: Optional[bool] = None,
    entry_mode: str = "pre_close",
    risk_per_trade_pct: Optional[float] = None,
    start: Optional[str | date] = None,
    end: Optional[str | date] = None,
) -> BacktestResult:
    """Replay the strategy across historical daily OHLC data.

    ``entry_mode`` may be ``"pre_close"`` (enter on signal day close + slippage)
    or ``"next_open"`` (enter on the next trading day's open + slippage).
    """
    if entry_mode not in {"pre_close", "next_open"}:
        raise ValueError(f"entry_mode must be 'pre_close' or 'next_open', got {entry_mode!r}")

    paper_cfg = config.paper
    if compounding is not None:
        paper_cfg = replace(paper_cfg, compounding=bool(compounding))
    if risk_per_trade_pct is not None:
        paper_cfg = replace(paper_cfg, risk_per_trade_pct=float(risk_per_trade_pct))
    start_day = _as_date(start)
    end_day = _as_date(end)

    evaluated: dict[str, pd.DataFrame] = {}
    for symbol, frame in data_by_symbol.items():
        if frame is None or len(frame) == 0:
            continue
        clean = _clean_frame(frame)
        if clean is None:
            LOGGER.warning("Skipping %s: unusable backtest data", symbol)
            continue
        evaluated[symbol] = evaluate_signals(clean, config.strategy)

    if not evaluated:
        return BacktestResult(
            trades=(),
            open_trades=(),
            stats=compute_stats([], paper_cfg.start_capital),
            signals=0,
            skipped=0,
            start=start_day.isoformat() if start_day else "",
            end=end_day.isoformat() if end_day else "",
        )

    all_dates = sorted(
        {
            pd.Timestamp(value).normalize()
            for frame in evaluated.values()
            for value in frame.index
        }
    )
    if start_day is not None:
        all_dates = [d for d in all_dates if d.date() >= start_day]
    if end_day is not None:
        all_dates = [d for d in all_dates if d.date() <= end_day]

    open_trades: list[PaperTrade] = []
    all_trades: list[PaperTrade] = []
    pending_next_open: list[tuple[str, str, pd.Series]] = []
    signals = 0
    skipped = 0
    realized_equity = float(paper_cfg.start_capital)

    for stamp in all_dates:
        day = stamp.date()
        day_s = day.isoformat()

        # 0) If entry_mode == "next_open", enter signals queued from the previous day at today's open.
        if entry_mode == "next_open" and pending_next_open:
            equity = sizing_equity(paper_cfg.start_capital, all_trades, paper_cfg.compounding)
            slip = paper_cfg.slippage_pct / 100.0
            for symbol, sig_day_s, sig_row in pending_next_open:
                frame = evaluated.get(symbol)
                if frame is None or stamp not in frame.index:
                    skipped += 1
                    continue
                if paper_cfg.one_trade_per_symbol and any(t.symbol == symbol for t in open_trades):
                    skipped += 1
                    continue
                if len(open_trades) >= paper_cfg.max_open_trades:
                    skipped += 1
                    continue
                cur_row = frame.loc[stamp]
                if isinstance(cur_row, pd.DataFrame):
                    cur_row = cur_row.iloc[-1]
                open_px = _float(cur_row.get("open"))
                ema50 = _float(sig_row.get("ema_slow"))
                atr_value = _float(sig_row.get("atr"))
                sig_close = _float(sig_row.get("close"))
                if not _finite(open_px) or not _finite(ema50) or not _finite(atr_value) or open_px <= 0:
                    skipped += 1
                    continue
                entry_price = open_px * (1.0 + slip)
                stop_loss = ema50 - config.strategy.sl_buffer_atr_mult * atr_value
                trade, reason = create_paper_trade(
                    symbol=symbol,
                    signal_date=sig_day_s,
                    entry_time=pd.Timestamp(stamp).isoformat(),
                    entry_price=entry_price,
                    stop_loss=stop_loss,
                    equity=equity,
                    open_trades=open_trades,
                    cfg=paper_cfg,
                    target_rr=config.strategy.target_rr,
                    trail_distance_mult=config.strategy.trail_distance_mult,
                    signal_status="CONFIRMED",
                    ema20=_float(sig_row.get("ema_fast")),
                    ema50=ema50,
                    ema100=ema50 if config.strategy.trend_ema == config.strategy.slow_ema else _float(sig_row.get("ema_trend")),
                    atr=atr_value,
                    signal_close=sig_close,
                )
                if reason is not None or trade is None:
                    skipped += 1
                    continue
                open_trades.append(trade)
                all_trades.append(trade)
            pending_next_open = []

        # 1) Manage trades entered on earlier days with today's final candle.
        still_open: list[PaperTrade] = []
        for trade in open_trades:
            frame = evaluated.get(trade.symbol)
            if frame is None or stamp not in frame.index:
                still_open.append(trade)
                continue
            row = frame.loc[stamp]
            if isinstance(row, pd.DataFrame):  # duplicate timestamps safeguard
                row = row.iloc[-1]
            last_day = trade.last_managed_date or trade.signal_date
            if day_s <= last_day:
                still_open.append(trade)
                continue
            updated, event = apply_candle(
                trade,
                candle_date=day_s,
                candle_open=_float(row.get("open")),
                candle_high=_float(row.get("high")),
                candle_low=_float(row.get("low")),
                slippage_pct=paper_cfg.slippage_pct,
            )
            if event.closed:
                realized_equity += float(updated.pnl_amount or 0.0)
                updated = set_equity_after(updated, realized_equity - float(updated.pnl_amount or 0.0))
                all_trades.append(updated)
                continue
            still_open.append(updated)
        open_trades = still_open

        # 2) Enter at today's close when today's final candle is a signal.
        equity = sizing_equity(paper_cfg.start_capital, all_trades, paper_cfg.compounding)
        for symbol in sorted(evaluated):
            frame = evaluated[symbol]
            if stamp not in frame.index:
                continue
            row = frame.loc[stamp]
            if isinstance(row, pd.DataFrame):
                row = row.iloc[-1]
            if not bool(row.get("long_signal", False)):
                continue
            signals += 1
            if entry_mode == "next_open":
                pending_next_open.append((symbol, day_s, row))
                continue
            if paper_cfg.one_trade_per_symbol and any(
                t.symbol == symbol for t in open_trades
            ):
                skipped += 1
                continue
            if len(open_trades) >= paper_cfg.max_open_trades:
                skipped += 1
                continue

            ema50 = _float(row.get("ema_slow"))
            atr_value = _float(row.get("atr"))
            close = _float(row.get("close"))
            if not _finite(ema50) or not _finite(atr_value) or not _finite(close) or close <= 0:
                skipped += 1
                continue
            slip = paper_cfg.slippage_pct / 100.0
            entry_price = close * (1.0 + slip)
            stop_loss = ema50 - config.strategy.sl_buffer_atr_mult * atr_value
            trade, reason = create_paper_trade(
                symbol=symbol,
                signal_date=day_s,
                entry_time=pd.Timestamp(stamp).isoformat(),
                entry_price=entry_price,
                stop_loss=stop_loss,
                equity=equity,
                open_trades=open_trades,
                cfg=paper_cfg,
                target_rr=config.strategy.target_rr,
                trail_distance_mult=config.strategy.trail_distance_mult,
                signal_status="CONFIRMED",
                ema20=_float(row.get("ema_fast")),
                ema50=ema50,
                ema100=ema50 if config.strategy.trend_ema == config.strategy.slow_ema else _float(row.get("ema_trend")),
                atr=atr_value,
                signal_close=close,
            )
            if reason is not None or trade is None:
                skipped += 1
                continue
            open_trades.append(trade)
            all_trades.append(trade)

    stats = compute_stats(all_trades, paper_cfg.start_capital)
    return BacktestResult(
        trades=tuple(all_trades),
        open_trades=tuple(open_trades),
        stats=stats,
        signals=signals,
        skipped=skipped,
        start=all_dates[0].date().isoformat() if all_dates else "",
        end=all_dates[-1].date().isoformat() if all_dates else "",
    )


def format_stats_table(
    result: BacktestResult, *, start_capital: float = 100_000.0
) -> str:
    """Format the backtest summary as a compact table."""
    stats = result.stats
    lines = [
        "=" * 56,
        " REVERSAL SWING BACKTEST (LONG ONLY, DAILY) ",
        "=" * 56,
        f" Period                 : {result.start or 'n/a'} -> {result.end or 'n/a'}",
        f" Signals evaluated      : {result.signals}",
        f" Entries skipped        : {result.skipped}",
        f" Closed trades          : {stats.total_trades}",
        f" Still open at end      : {len(result.open_trades)}",
        f" Wins / Losses          : {stats.wins} / {stats.losses}",
        f" Win rate               : {stats.win_rate:.2f}%",
        f" Total points           : {stats.total_points:+.2f}",
        f" Avg points / trade     : {stats.avg_points:+.2f}",
        f" Avg R / trade          : {stats.avg_r:+.2f}",
        f" Target hits            : {stats.target_hits}",
        f" Best / worst (points)  : {stats.best_trade:+.2f} / {stats.worst_trade:+.2f}",
        f" Start capital          : {start_capital:,.2f}",
        f" Final equity (closed)  : {stats.final_equity:,.2f}",
        f" Return since start     : {stats.return_pct:+.2f}%",
        f" Peak equity            : {stats.peak_equity:,.2f}",
        f" Max drawdown           : {stats.max_drawdown_pct:.2f}%",
        "=" * 56,
    ]
    return "\n".join(lines)


def _trades_csv(trades: Sequence[PaperTrade]) -> str:
    columns = [
        "id",
        "symbol",
        "signal_date",
        "entry_time",
        "entry_price",
        "initial_sl",
        "current_sl",
        "target",
        "risk_points",
        "trail_distance",
        "qty",
        "status",
        "signal_status",
        "target_hit",
        "exit_time",
        "exit_price",
        "exit_reason",
        "pnl_points",
        "pnl_r",
        "pnl_amount",
    ]
    frame = pd.DataFrame([{col: getattr(t, col) for col in columns} for t in trades])
    return frame.to_csv(index=False)


def _clean_frame(frame: pd.DataFrame) -> Optional[pd.DataFrame]:
    renamed = {str(c).strip().lower(): c for c in frame.columns}
    missing = [c for c in ("open", "high", "low", "close") if c not in renamed]
    if missing:
        return None
    out = pd.DataFrame(
        {
            name: pd.to_numeric(frame[renamed[name]], errors="coerce")
            for name in ("open", "high", "low", "close")
        }
    )
    out["volume"] = (
        pd.to_numeric(frame[renamed["volume"]], errors="coerce").fillna(0.0)
        if "volume" in renamed
        else 0.0
    )
    out = out.dropna(subset=["open", "high", "low", "close"])
    if len(out) == 0:
        return None
    out.index = pd.DatetimeIndex(pd.to_datetime(out.index)).normalize()
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out


def _as_date(value: Optional[str | date]) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def _float(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if pd.notna(number) and abs(number) != float("inf") else None


def _finite(value: Optional[float]) -> bool:
    return value is not None and pd.notna(value) and abs(float(value)) != float("inf")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Backtest the Reversal Swing strategy on daily history"
    )
    parser.add_argument(
        "--config", default=str(BASE_DIR / "config.yaml"), help="path to config.yaml"
    )
    parser.add_argument(
        "--bars", type=int, default=0, help="use only the last N daily bars (0 = all)"
    )
    parser.add_argument(
        "--symbols",
        default="",
        help="optional comma-separated subset, e.g. RELIANCE.NS,TCS.NS",
    )
    parser.add_argument("--start", default="", help="inclusive start date YYYY-MM-DD")
    parser.add_argument("--end", default="", help="inclusive end date YYYY-MM-DD")
    parser.add_argument(
        "--no-compounding",
        action="store_true",
        help="size every trade from the original start capital",
    )
    parser.add_argument(
        "--entry",
        choices=["pre_close", "next_open"],
        default="pre_close",
        help="entry timing: pre_close (default) or next_open",
    )
    parser.add_argument(
        "--risk-sweep",
        default="",
        help="comma-separated risk %% values, e.g. 0.5,1,1.5,2,3",
    )
    parser.add_argument(
        "--years",
        type=int,
        default=5,
        help="years of daily history to download (default 5)",
    )
    parser.add_argument(
        "--csv", default="", help="optional path to write closed+open trades CSV"
    )
    args = parser.parse_args(argv)

    load_environment(BASE_DIR)
    config = load_config(args.config)
    setup_logging(config)
    symbols = (
        [s.strip() for s in args.symbols.split(",") if s.strip()]
        if args.symbols
        else list(config.symbols)
    )
    provider = YFinanceProvider(
        timezone=config.timezone,
        history_period=f"{max(1, int(args.years))}y",
    )
    LOGGER.info("Downloading %sy daily history for %s symbols", max(1, int(args.years)), len(symbols))
    history = provider.get_history(symbols, include_today=False)
    if args.bars and args.bars > 0:
        history = {
            symbol: frame.tail(int(args.bars))
            for symbol, frame in history.items()
            if frame is not None and len(frame)
        }
    if not history:
        print("No history returned; check your internet connection and symbols.")
        return 1

    if args.risk_sweep:
        risk_values = [float(x.strip()) for x in args.risk_sweep.split(",") if x.strip()]
        print(f"{'Risk %':>8} | {'Trades':>6} | {'Return %':>10} | {'Max DD %':>10} | {'Final Equity':>14}")
        print("-" * 60)
        for risk_pct in risk_values:
            sweep_res = run_backtest(
                history,
                config,
                compounding=not args.no_compounding,
                entry_mode=args.entry,
                risk_per_trade_pct=risk_pct,
                start=args.start or None,
                end=args.end or None,
            )
            st = sweep_res.stats
            print(
                f"{risk_pct:8.2f} | {st.total_trades:6d} | {st.return_pct:+10.2f} | "
                f"{st.max_drawdown_pct:10.2f} | {st.final_equity:14,.2f}"
            )
        return 0

    result = run_backtest(
        history,
        config,
        compounding=not args.no_compounding,
        entry_mode=args.entry,
        start=args.start or None,
        end=args.end or None,
    )
    print(format_stats_table(result, start_capital=config.paper.start_capital))
    if args.csv:
        Path(args.csv).expanduser().write_text(
            _trades_csv(list(result.trades)), encoding="utf-8"
        )
        print(f"Trades written to {args.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
