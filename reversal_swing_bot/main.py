"""Main scheduler and orchestration loop for Reversal Swing Daily Paper Trading Bot."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from dataclasses import replace
from datetime import date, datetime
from typing import Optional

import pandas as pd
import pytz

from bot.config import BotConfig, load_config
from bot.data import DataFetcher
from bot.market_hours import is_trading_day, parse_hhmm
from bot.paper_engine import (
    PaperTrade,
    compute_trade_stats,
    process_candle_for_trade,
    try_open_trade,
)
from bot.sheets import SheetsWriter
from bot.storage import TradeStorage
from bot.strategy import (
    build_queued_signal,
    drop_in_progress_candle,
    evaluate_gap_and_build_entry,
    evaluate_signals,
)
from bot.telegram_notifier import TelegramNotifier

logger = logging.getLogger("reversal_swing_bot")


def setup_logging(level: int = logging.INFO) -> None:
    """Configure standard Python logging to stdout (Railway-friendly)."""
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
        force=True,
    )


class ReversalSwingBot:
    """Coordinates evening scans, morning entries, open trade management, and reporting."""

    def __init__(
        self,
        cfg: BotConfig,
        storage: TradeStorage,
        fetcher: DataFetcher,
        sheets: SheetsWriter,
        notifier: TelegramNotifier,
    ) -> None:
        self.cfg = cfg
        self.storage = storage
        self.fetcher = fetcher
        self.sheets = sheets
        self.notifier = notifier
        self.tz = pytz.timezone(cfg.timezone)
        self._consecutive_failures: dict[str, int] = {}
        self._running = True

    def stop(self) -> None:
        """Signal the scheduler loop to exit gracefully."""
        self._running = False

    def _now(self, now: Optional[datetime] = None) -> datetime:
        if now is None:
            return datetime.now(self.tz)
        if now.tzinfo is None:
            return self.tz.localize(now)
        return now.astimezone(self.tz)

    def _record_symbol_error(self, symbol: str, exc: Exception) -> None:
        count = self._consecutive_failures.get(symbol, 0) + 1
        self._consecutive_failures[symbol] = count
        logger.exception("Error processing %s (consecutive=%d): %s", symbol, count, exc)
        if count > 3:
            msg = f"Data/processing failure for {symbol} ({count}x in a row): {exc}"
            self.notifier.notify_error(f"SYMBOL_{symbol}", msg)
            self.sheets.queue_log("ERROR", f"SYMBOL_{symbol}", msg)

    def _reset_symbol_error(self, symbol: str) -> None:
        self._consecutive_failures[symbol] = 0

    def _manage_open_trades_for_symbol(
        self,
        symbol: str,
        df_closed: pd.DataFrame,
        open_trades: list[PaperTrade],
        last_processed: Optional[str],
    ) -> bool:
        """Replay any unseen closed candles on open trades for `symbol`.

        Returns True if a trade for `symbol` exited on the latest closed candle.
        """
        symbol_trades = [t for t in open_trades if t.symbol == symbol]
        if not symbol_trades or df_closed.empty:
            return False

        latest_ts_iso = pd.Timestamp(df_closed.index[-1]).isoformat()
        exited_on_latest = False

        for trade in symbol_trades:
            entry_ts = pd.Timestamp(trade.entry_time)
            cutoff_ts = pd.Timestamp(last_processed) if last_processed else entry_ts

            # Normalize tz awareness for comparison
            idx_tz = df_closed.index.tz
            if idx_tz is not None and cutoff_ts.tzinfo is None:
                cutoff_ts = cutoff_ts.tz_localize(idx_tz)
            elif idx_tz is None and cutoff_ts.tzinfo is not None:
                cutoff_ts = cutoff_ts.tz_localize(None)

            # For morning-open entries on day D, the daily candle for day D has
            # index date == entry_ts.date(), which is >= entry_ts.date() and > last_processed.
            unseen = df_closed[df_closed.index > cutoff_ts]
            if last_processed is None:
                # If no prior state, also include the entry day's candle if its date >= entry date
                unseen = df_closed[df_closed.index.date >= entry_ts.date()]

            current_trade = trade
            for candle_ts, row in unseen.iterrows():
                if current_trade.status != "OPEN":
                    break
                c_iso = pd.Timestamp(candle_ts).isoformat()
                updated, event = process_candle_for_trade(
                    current_trade,
                    candle_time=c_iso,
                    candle_high=float(row["high"]),
                    candle_low=float(row["low"]),
                    trail_distance_mult=self.cfg.strategy.trail_distance_mult,
                )
                current_trade = updated
                self.storage.update_trade(current_trade)

                if event.target_hit_now:
                    logger.info(
                        "TARGET HIT: %s | Target=%.2f | Trail SL=%.2f",
                        current_trade.symbol,
                        current_trade.target,
                        current_trade.current_sl,
                    )
                    self.sheets.queue_trade_update(current_trade)
                    self.sheets.queue_log(
                        "INFO",
                        "TARGET_HIT",
                        f"{current_trade.symbol} @ {current_trade.target:.2f}, SL->{current_trade.current_sl:.2f}",
                    )
                    self.notifier.notify_target_hit(
                        current_trade, self.cfg.strategy.trail_distance_mult
                    )
                elif event.sl_trailed and not event.closed:
                    self.sheets.queue_trade_update(current_trade)
                    if self.cfg.notifications.notify_trail_updates:
                        self.notifier.notify_trail_update(current_trade, event.old_sl)

                if event.closed:
                    if c_iso == latest_ts_iso:
                        exited_on_latest = True
                    new_equity = self.storage.recalculate_and_store_equity(
                        self.cfg.paper.start_capital
                    )
                    current_trade = replace(current_trade, equity_after=new_equity)
                    self.storage.update_trade(current_trade)
                    stats = compute_trade_stats(
                        self.storage.get_closed_trades(), self.cfg.paper.start_capital
                    )
                    logger.info(
                        "TRADE CLOSED: %s | %s | PnL=%.2f pts (%.2f R)",
                        current_trade.symbol,
                        current_trade.exit_reason,
                        current_trade.pnl_points or 0.0,
                        current_trade.pnl_r or 0.0,
                    )
                    self.sheets.queue_trade_update(current_trade)
                    self.sheets.queue_summary(stats)
                    self.sheets.queue_log(
                        "INFO",
                        "TRADE_CLOSED",
                        f"{current_trade.symbol} {current_trade.exit_reason} PnL={current_trade.pnl_points:+.2f}",
                    )
                    self.notifier.notify_trade_closed(current_trade, stats)

        return exited_on_latest

    def recover_on_startup(self, now: Optional[datetime] = None) -> None:
        """Replay any missed closed daily candles for open trades loaded from SQLite."""
        open_trades = self.storage.get_open_trades()
        if not open_trades:
            logger.info("Startup recovery: no open trades in SQLite.")
            return

        now_local = self._now(now)
        open_symbols = sorted({t.symbol for t in open_trades})
        logger.info("Startup recovery: checking %d open trade(s) across %s", len(open_trades), open_symbols)

        for symbol in open_symbols:
            try:
                df = self.fetcher.fetch_candles(symbol, self.cfg.timeframe, self.cfg.history_bars)
                df_closed = drop_in_progress_candle(
                    df,
                    self.cfg.timeframe,
                    now=pd.Timestamp(now_local),
                    timezone=self.cfg.timezone,
                    session_end=self.cfg.market.session_end,
                )
                if df_closed.empty:
                    continue
                last_processed = self.storage.get_last_processed_candle_time(symbol)
                self._manage_open_trades_for_symbol(symbol, df_closed, open_trades, last_processed)
                latest_iso = pd.Timestamp(df_closed.index[-1]).isoformat()
                self.storage.set_last_processed_candle_time(symbol, latest_iso)
                self._reset_symbol_error(symbol)
            except Exception as exc:
                self._record_symbol_error(symbol, exc)

        self.sheets.flush()

    def run_evening_scan(self, now: Optional[datetime] = None) -> None:
        """After market close: manage open trades on closed daily candles and queue new signals."""
        now_local = self._now(now)
        logger.info("Starting evening scan at %s", now_local.isoformat())
        open_trades = self.storage.get_open_trades()

        for symbol in self.cfg.symbols:
            try:
                df = self.fetcher.fetch_candles(symbol, self.cfg.timeframe, self.cfg.history_bars)
                df_closed = drop_in_progress_candle(
                    df,
                    self.cfg.timeframe,
                    now=pd.Timestamp(now_local),
                    timezone=self.cfg.timezone,
                    session_end=self.cfg.market.session_end,
                )
                if df_closed.empty:
                    logger.debug("No closed candles for %s", symbol)
                    continue

                last_processed = self.storage.get_last_processed_candle_time(symbol)
                latest_iso = pd.Timestamp(df_closed.index[-1]).isoformat()

                # 1. Manage open trades first
                exited_on_latest = self._manage_open_trades_for_symbol(
                    symbol, df_closed, open_trades, last_processed
                )

                # 2. Scan for new signal only if latest candle has not been processed yet
                if last_processed != latest_iso and not exited_on_latest:
                    has_open = any(
                        t.symbol == symbol and t.status == "OPEN"
                        for t in self.storage.get_open_trades()
                    )
                    if not (self.cfg.paper.one_trade_per_symbol and has_open):
                        df_sig = evaluate_signals(df_closed, self.cfg.strategy)
                        queued = build_queued_signal(
                            df_sig,
                            len(df_sig) - 1,
                            symbol,
                            self.cfg.timeframe,
                            self.cfg.strategy,
                        )
                        if queued is not None:
                            self.storage.enqueue_signal(queued)
                            logger.info(
                                "SIGNAL QUEUED: %s @ %.2f (SL=%.2f)",
                                queued.symbol,
                                queued.signal_close,
                                queued.initial_sl,
                            )
                            self.sheets.queue_log(
                                "INFO",
                                "SIGNAL_QUEUED",
                                f"{queued.symbol} close={queued.signal_close:.2f} sl={queued.initial_sl:.2f}",
                            )
                            self.notifier.notify_signal_queued(queued)

                self.storage.set_last_processed_candle_time(symbol, latest_iso)
                self._reset_symbol_error(symbol)
            except Exception as exc:
                self._record_symbol_error(symbol, exc)

        self.sheets.flush()
        logger.info("Evening scan completed.")

    def run_morning_entry(self, now: Optional[datetime] = None) -> None:
        """At market open: enter queued signals in paper mode after applying gap_rules."""
        now_local = self._now(now)
        pending = self.storage.get_pending_signals()
        if not pending:
            logger.info("Morning entry: no pending queued signals.")
            return

        logger.info("Morning entry: processing %d queued signal(s).", len(pending))
        open_trades = self.storage.get_open_trades()
        current_equity = self.storage.get_current_equity(self.cfg.paper.start_capital)

        for queued in pending:
            try:
                if self.cfg.paper.one_trade_per_symbol and any(
                    t.symbol == queued.symbol for t in open_trades
                ):
                    reason = "ALREADY OPEN"
                    self.storage.update_queued_signal_status(
                        queued.symbol, queued.signal_time, "SKIPPED", reason
                    )
                    self.notifier.notify_signal_skipped(queued, reason)
                    continue

                if len(open_trades) >= self.cfg.paper.max_open_trades:
                    reason = "MAX OPEN TRADES REACHED"
                    self.storage.update_queued_signal_status(
                        queued.symbol, queued.signal_time, "SKIPPED", reason
                    )
                    self.notifier.notify_signal_skipped(queued, reason)
                    continue

                open_price = self.fetcher.fetch_today_open(
                    queued.symbol, self.cfg.timezone, today_date=now_local
                )
                if open_price is None:
                    reason = "NO MORNING OPEN PRICE"
                    self.storage.update_queued_signal_status(
                        queued.symbol, queued.signal_time, "SKIPPED", reason
                    )
                    self.sheets.queue_log("WARNING", "SIGNAL_SKIPPED", f"{queued.symbol}: {reason}")
                    self.notifier.notify_signal_skipped(queued, reason)
                    continue

                signal_event, skip_reason = evaluate_gap_and_build_entry(
                    queued, open_price, self.cfg.gap_rules, self.cfg.strategy
                )
                if signal_event is None:
                    reason = skip_reason or "GAP FILTER REJECTED"
                    self.storage.update_queued_signal_status(
                        queued.symbol, queued.signal_time, "SKIPPED", reason
                    )
                    self.sheets.queue_log("INFO", "SIGNAL_SKIPPED", f"{queued.symbol}: {reason}")
                    self.notifier.notify_signal_skipped(queued, reason)
                    continue

                trade, cancel_reason = try_open_trade(
                    signal_event,
                    current_equity=current_equity,
                    open_trades=open_trades,
                    paper_cfg=self.cfg.paper,
                    entry_time=now_local.isoformat(),
                )
                if trade is None:
                    reason = cancel_reason or "insufficient capital"
                    self.storage.update_queued_signal_status(
                        queued.symbol, queued.signal_time, "SKIPPED", reason
                    )
                    self.sheets.queue_log("INFO", "SIGNAL_SKIPPED", f"{queued.symbol}: {reason}")
                    self.notifier.notify_signal_skipped(queued, reason)
                    continue

                self.storage.insert_trade(trade)
                self.storage.update_queued_signal_status(
                    queued.symbol, queued.signal_time, "ENTERED"
                )
                open_trades.append(trade)

                logger.info(
                    "NEW PAPER TRADE: %s | Entry=%.2f | SL=%.2f | Target=%.2f | Qty=%d | RiskAmt=%.2f",
                    trade.symbol,
                    trade.entry_price,
                    trade.initial_sl,
                    trade.target,
                    trade.qty,
                    trade.risk_amount,
                )
                self.sheets.queue_trade_entry(trade)
                self.sheets.queue_log(
                    "INFO",
                    "NEW_TRADE",
                    f"{trade.symbol} entry={trade.entry_price:.2f} sl={trade.initial_sl:.2f} qty={trade.qty}",
                )
                self.notifier.notify_new_trade(
                    trade, current_equity, self.cfg.paper.start_capital
                )
                self._reset_symbol_error(queued.symbol)
            except Exception as exc:
                self._record_symbol_error(queued.symbol, exc)

        self.sheets.flush()

    def run_daily_summary(self, now: Optional[datetime] = None) -> None:
        """Send end-of-day summary notification and flush Sheets."""
        now_local = self._now(now)
        date_str = now_local.strftime("%Y-%m-%d")
        closed_today = self.storage.get_trades_closed_on_date(date_str)
        open_count = len(self.storage.get_open_trades())
        queued_count = len(self.storage.get_pending_signals())
        self.notifier.notify_daily_summary(date_str, closed_today, open_count, queued_count)
        self.sheets.flush()

    def run_forever(self, poll_seconds: int = 20) -> None:
        """Main continuous scheduler loop."""
        self.recover_on_startup()
        self.notifier.notify_started(self.cfg)
        self.sheets.queue_log("INFO", "BOT_STARTED", f"{len(self.cfg.symbols)} symbols")
        self.sheets.flush()

        morning_t = parse_hhmm(self.cfg.morning_entry_time)
        evening_t = parse_hhmm(self.cfg.evening_scan_time)
        summary_t = parse_hhmm(self.cfg.notifications.daily_summary_time)

        last_morning_date: Optional[date] = None
        last_evening_date: Optional[date] = None
        last_summary_date: Optional[date] = None

        try:
            while self._running:
                now_local = self._now()
                today = now_local.date()

                if is_trading_day(today, self.cfg.market.trading_days):
                    cur_t = now_local.time()

                    if cur_t >= morning_t and cur_t < evening_t and last_morning_date != today:
                        self.run_morning_entry(now_local)
                        last_morning_date = today

                    if cur_t >= evening_t and last_evening_date != today:
                        self.run_evening_scan(now_local)
                        last_evening_date = today

                    if cur_t >= summary_t and last_summary_date != today:
                        self.run_daily_summary(now_local)
                        last_summary_date = today

                time.sleep(poll_seconds)
        except Exception as exc:
            logger.exception("Unexpected scheduler error: %s", exc)
            self.notifier.notify_error("SCHEDULER_FATAL", str(exc))
            self.sheets.queue_log("ERROR", "SCHEDULER_FATAL", str(exc))
            self.sheets.flush()
            raise
        finally:
            self.notifier.notify_stopped("Shutdown")
            self.sheets.queue_log("INFO", "BOT_STOPPED", "Clean shutdown")
            self.sheets.flush()


def main() -> None:
    """CLI entrypoint for the Reversal Swing Paper Trading Bot."""
    parser = argparse.ArgumentParser(description="Reversal Swing Daily Paper Trading Bot")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--env", default=".env", help="Path to .env file")
    parser.add_argument(
        "--once",
        choices=["morning", "evening", "summary"],
        default=None,
        help="Run a single phase immediately and exit (useful for cron or testing)",
    )
    args = parser.parse_args()

    setup_logging()
    cfg = load_config(args.config, args.env)
    storage = TradeStorage(cfg.storage.db_path)
    fetcher = DataFetcher(
        max_retries=cfg.scheduler.max_data_retries,
        retry_backoff_seconds=cfg.scheduler.retry_backoff_seconds,
    )
    sheets = SheetsWriter(cfg.secrets, timezone=cfg.timezone)
    notifier = TelegramNotifier(cfg.secrets)

    bot = ReversalSwingBot(cfg, storage, fetcher, sheets, notifier)

    def _handle_signal(signum: int, _frame: object) -> None:
        logger.info("Received signal %d, stopping bot...", signum)
        bot.stop()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    try:
        if args.once == "morning":
            bot.run_morning_entry()
        elif args.once == "evening":
            bot.run_evening_scan()
        elif args.once == "summary":
            bot.run_daily_summary()
        else:
            bot.run_forever()
    finally:
        storage.close()


if __name__ == "__main__":
    main()
