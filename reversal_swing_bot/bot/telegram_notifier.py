"""Telegram Bot API notifier with retries and error rate-limiting."""

from __future__ import annotations

import logging
import time
from typing import Optional

import requests

from bot.config import BotConfig, SecretsConfig
from bot.paper_engine import PaperTrade, TradeStats
from bot.strategy import QueuedSignal

logger = logging.getLogger(__name__)


class TelegramNotifier:
    """Sends plain, readable notifications via Telegram Bot API."""

    def __init__(
        self,
        secrets: SecretsConfig,
        max_retries: int = 3,
        error_cooldown_seconds: float = 900.0,
    ) -> None:
        self.enabled = secrets.telegram_enabled
        self._bot_token = secrets.telegram_bot_token
        self._chat_id = secrets.telegram_chat_id
        self._max_retries = max_retries
        self._error_cooldown_seconds = error_cooldown_seconds
        self._last_error_sent: dict[str, float] = {}

        if not self.enabled:
            logger.info("Telegram notifications disabled (bot token or chat id not set).")

    def send_message(self, text: str) -> bool:
        """Send a plain text message to the configured Telegram chat with 3x retry."""
        if not self.enabled:
            return False

        url = f"https://api.telegram.org/bot{self._bot_token}/sendMessage"
        payload = {"chat_id": self._chat_id, "text": text}

        for attempt in range(self._max_retries):
            try:
                resp = requests.post(url, json=payload, timeout=10)
                if resp.status_code == 200:
                    return True
                logger.warning(
                    "Telegram API returned status %d (attempt %d/%d)",
                    resp.status_code,
                    attempt + 1,
                    self._max_retries,
                )
            except Exception as exc:
                logger.warning(
                    "Telegram send failed (attempt %d/%d): %s",
                    attempt + 1,
                    self._max_retries,
                    type(exc).__name__,
                )
            if attempt + 1 < self._max_retries:
                time.sleep(1.5 * (attempt + 1))

        logger.error("Failed to send Telegram message after %d attempts.", self._max_retries)
        return False

    def notify_started(self, cfg: BotConfig) -> None:
        msg = (
            "REVERSAL SWING BOT STARTED (PAPER MODE)\n"
            f"Symbols: {len(cfg.symbols)} tickers ({cfg.timeframe})\n"
            f"Evening Scan: {cfg.evening_scan_time} | Morning Entry: {cfg.morning_entry_time} ({cfg.timezone})\n"
            f"Capital: {cfg.paper.start_capital:,.0f} | Risk/Trade: {cfg.paper.risk_per_trade_pct}%\n"
            f"Max Open Trades: {cfg.paper.max_open_trades} | SL: {cfg.strategy.sl_buffer_atr_mult}x ATR | RR: {cfg.strategy.target_rr}"
        )
        self.send_message(msg)

    def notify_stopped(self, reason: str = "Shutdown requested") -> None:
        self.send_message(f"REVERSAL SWING BOT STOPPED\nReason: {reason}")

    def notify_signal_queued(self, signal: QueuedSignal) -> None:
        msg = (
            "SIGNAL QUEUED (FOR NEXT OPEN)\n"
            f"Symbol: {signal.symbol} ({signal.timeframe})\n"
            f"Signal Date: {signal.signal_time}\n"
            f"Signal Close: {signal.signal_close:.2f}\n"
            f"Planned Initial SL: {signal.initial_sl:.2f}"
        )
        self.send_message(msg)

    def notify_signal_skipped(self, signal: QueuedSignal, reason: str) -> None:
        msg = (
            "QUEUED SIGNAL SKIPPED\n"
            f"Symbol: {signal.symbol} ({signal.timeframe})\n"
            f"Signal Close: {signal.signal_close:.2f}\n"
            f"Reason: {reason}"
        )
        self.send_message(msg)

    def notify_new_trade(
        self,
        trade: PaperTrade,
        current_equity: float,
        start_capital: float,
    ) -> None:
        eq_chg_pct = ((current_equity - start_capital) / start_capital) * 100.0
        msg = (
            "NEW PAPER TRADE\n"
            f"ID: {trade.id}\n"
            f"Symbol: {trade.symbol} ({trade.timeframe})\n"
            f"Entry: {trade.entry_price:.2f}\n"
            f"Initial SL: {trade.initial_sl:.2f}\n"
            f"Target: {trade.target:.2f}\n"
            f"Risk Points: {trade.risk_points:.2f} | Risk Amount: {trade.risk_amount:,.2f}\n"
            f"Qty: {trade.qty}\n"
            f"Current Equity: {current_equity:,.2f} ({eq_chg_pct:+.2f}%)\n"
            f"Time: {trade.entry_time}"
        )
        self.send_message(msg)

    def notify_target_hit(self, trade: PaperTrade, trail_distance_mult: float) -> None:
        trail_dist = trade.risk_points * trail_distance_mult
        msg = (
            "TARGET HIT (TRAILING ACTIVE)\n"
            f"Symbol: {trade.symbol}\n"
            f"Target Price: {trade.target:.2f}\n"
            f"New Trailing SL: {trade.current_sl:.2f}\n"
            f"Trail Distance: {trail_dist:.2f} pts"
        )
        self.send_message(msg)

    def notify_trail_update(self, trade: PaperTrade, old_sl: float) -> None:
        msg = (
            "TRAILING SL UPDATED\n"
            f"Symbol: {trade.symbol}\n"
            f"SL: {old_sl:.2f} -> {trade.current_sl:.2f}"
        )
        self.send_message(msg)

    def notify_trade_closed(self, trade: PaperTrade, stats: TradeStats) -> None:
        msg = (
            "PAPER TRADE CLOSED\n"
            f"Symbol: {trade.symbol}\n"
            f"Reason: {trade.exit_reason}\n"
            f"Entry: {trade.entry_price:.2f} | Exit: {trade.exit_price:.2f}\n"
            f"Risk Amount: {trade.risk_amount:,.2f}\n"
            f"PnL: {trade.pnl_points:+.2f} pts ({trade.pnl_r:+.2f} R) | {trade.pnl_amount:+,.2f}\n"
            f"Current Equity: {stats.current_equity:,.2f} ({stats.total_return_pct:+.2f}%)\n"
            f"Running Win Rate: {stats.win_rate:.1f}% ({stats.wins}W/{stats.losses}L) | Total: {stats.total_pnl_points:+.2f} pts"
        )
        self.send_message(msg)

    def notify_error(self, error_key: str, message: str) -> None:
        now = time.monotonic()
        last = self._last_error_sent.get(error_key)
        if last is not None and (now - last) < self._error_cooldown_seconds:
            return
        self._last_error_sent[error_key] = now
        self.send_message(f"BOT ERROR [{error_key}]\n{message}")

    def notify_daily_summary(
        self,
        date_str: str,
        closed_today: list[PaperTrade],
        open_count: int,
        queued_count: int,
    ) -> None:
        wins = sum(1 for t in closed_today if (t.pnl_points or 0.0) > 0)
        losses = sum(1 for t in closed_today if (t.pnl_points or 0.0) <= 0)
        pts = sum(float(t.pnl_points or 0.0) for t in closed_today)
        msg = (
            f"DAILY SUMMARY ({date_str})\n"
            f"Closed Today: {len(closed_today)} | Wins: {wins} | Losses: {losses}\n"
            f"Points Today: {pts:+.2f}\n"
            f"Open Trades: {open_count} | Queued for Next Open: {queued_count}"
        )
        self.send_message(msg)
