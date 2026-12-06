"""Historical backtest replaying the exact Reversal Swing strategy and paper engine."""

from __future__ import annotations

import argparse
import logging
from dataclasses import replace
from typing import Optional

import pandas as pd

from bot.config import BotConfig, load_config
from bot.data import DataFetcher
from bot.paper_engine import (
    PaperTrade,
    TradeStats,
    compute_trade_stats,
    process_candle_for_trade,
    try_open_trade,
)
from bot.strategy import (
    QueuedSignal,
    build_queued_signal,
    evaluate_gap_and_build_entry,
    evaluate_signals,
)

logger = logging.getLogger("reversal_swing_backtest")


def run_backtest_on_data(
    data_by_symbol: dict[str, pd.DataFrame],
    cfg: BotConfig,
    compounding: Optional[bool] = None,
) -> tuple[list[PaperTrade], TradeStats]:
    """Replay the exact daily swing strategy across historical DataFrames per symbol."""
    paper_cfg = (
        cfg.paper
        if compounding is None
        else replace(cfg.paper, compounding=compounding)
    )

    signals_by_symbol: dict[str, pd.DataFrame] = {
        sym: evaluate_signals(df, cfg.strategy)
        for sym, df in data_by_symbol.items()
        if not df.empty
    }

    all_dates = sorted(
        {pd.Timestamp(ts) for df in signals_by_symbol.values() for ts in df.index}
    )

    open_trades: list[PaperTrade] = []
    closed_trades: list[PaperTrade] = []
    pending_signals: dict[str, QueuedSignal] = {}
    current_equity = paper_cfg.start_capital

    for current_ts in all_dates:
        exited_today: set[str] = set()

        # 1. Morning open: enter queued signals using realized current_equity snapshot
        morning_equity = current_equity
        for symbol in list(pending_signals.keys()):
            df_sig = signals_by_symbol[symbol]
            if current_ts not in df_sig.index:
                continue
            queued = pending_signals.pop(symbol)

            if paper_cfg.one_trade_per_symbol and any(t.symbol == symbol for t in open_trades):
                continue
            if len(open_trades) >= paper_cfg.max_open_trades:
                continue

            open_price = float(df_sig.loc[current_ts, "open"])
            sig_event, _ = evaluate_gap_and_build_entry(
                queued, open_price, cfg.gap_rules, cfg.strategy
            )
            if sig_event is not None:
                trade, _ = try_open_trade(
                    sig_event,
                    current_equity=morning_equity,
                    open_trades=open_trades,
                    paper_cfg=paper_cfg,
                    entry_time=current_ts.isoformat(),
                )
                if trade is not None:
                    open_trades.append(trade)

        # 2. Evening close: manage open trades on today's closed candle
        still_open: list[PaperTrade] = []
        for trade in open_trades:
            df_sig = signals_by_symbol[trade.symbol]
            if current_ts not in df_sig.index:
                still_open.append(trade)
                continue

            row = df_sig.loc[current_ts]
            updated, event = process_candle_for_trade(
                trade,
                candle_time=current_ts.isoformat(),
                candle_high=float(row["high"]),
                candle_low=float(row["low"]),
                trail_distance_mult=cfg.strategy.trail_distance_mult,
            )
            if event.closed:
                current_equity += float(updated.pnl_amount or 0.0)
                updated = replace(updated, equity_after=current_equity)
                closed_trades.append(updated)
                exited_today.add(trade.symbol)
            else:
                still_open.append(updated)
        open_trades = still_open

        # 3. Evening close: scan for new signals to queue for next morning
        for symbol, df_sig in signals_by_symbol.items():
            if current_ts not in df_sig.index or symbol in exited_today:
                continue
            if paper_cfg.one_trade_per_symbol and any(t.symbol == symbol for t in open_trades):
                continue

            idx = int(df_sig.index.get_loc(current_ts))
            queued = build_queued_signal(df_sig, idx, symbol, cfg.timeframe, cfg.strategy)
            if queued is not None:
                pending_signals[symbol] = queued

    stats = compute_trade_stats(closed_trades, paper_cfg.start_capital)
    return closed_trades, stats


def format_stats_table(stats: TradeStats, open_count: int = 0) -> str:
    """Format backtest results as a clean TradingView-style summary table."""
    lines = [
        "=" * 48,
        " REVERSAL SWING BACKTEST SUMMARY (LONG ONLY)",
        "=" * 48,
        f" Total Closed Trades : {stats.total_trades}",
        f" Wins                : {stats.wins}",
        f" Losses              : {stats.losses}",
        f" Win Rate            : {stats.win_rate:.2f}%",
        f" Total Points        : {stats.total_pnl_points:+.2f}",
        f" Avg Points / Trade  : {stats.avg_points_per_trade:+.2f}",
        f" Target Hits         : {stats.target_hits}",
        f" Best Trade (pts)    : {stats.best_trade:+.2f}",
        f" Worst Trade (pts)   : {stats.worst_trade:+.2f}",
        f" Total PnL Amount    : {stats.total_pnl_amount:+,.2f}",
        f" Final Equity        : {stats.current_equity:,.2f}",
        f" Total Return (%)    : {stats.total_return_pct:+.2f}%",
        f" Peak Equity         : {stats.peak_equity:,.2f}",
        f" Max Drawdown (%)    : {stats.max_drawdown_pct:.2f}%",
        f" Still Open at End   : {open_count}",
        "=" * 48,
    ]
    return "\n".join(lines)


def main() -> None:
    """CLI entrypoint for historical backtesting."""
    parser = argparse.ArgumentParser(description="Backtest Reversal Swing Strategy")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--bars", type=int, default=None, help="Override history_bars")
    parser.add_argument(
        "--compounding",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Compound position sizing from realized equity (use --no-compounding to disable)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s | %(message)s")
    cfg = load_config(args.config, env_path=None)
    bars = args.bars or cfg.history_bars

    fetcher = DataFetcher(
        max_retries=cfg.scheduler.max_data_retries,
        retry_backoff_seconds=cfg.scheduler.retry_backoff_seconds,
    )

    data_by_symbol: dict[str, pd.DataFrame] = {}
    for symbol in cfg.symbols:
        try:
            df = fetcher.fetch_candles(symbol, cfg.timeframe, bars)
            if not df.empty:
                data_by_symbol[symbol] = df
        except Exception as exc:
            logger.warning("Skipping %s: %s", symbol, exc)

    closed_trades, stats = run_backtest_on_data(data_by_symbol, cfg, compounding=args.compounding)
    print(format_stats_table(stats))


if __name__ == "__main__":
    main()
