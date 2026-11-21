"""
ATLAS V2 - Telegram Notification Module
Delivers real-time paper trading updates and audit alerts using the official Telegram Bot API.
Features robust HTML formatting, retry logic with backoff, non-blocking fault tolerance,
and duplicate alert suppression.
"""

import time
import html
import logging
from typing import Dict, List, Optional, Any, Set, Tuple
import requests

from config.settings import CONFIG, TradingConfig

logger = logging.getLogger("ATLAS.TELEGRAM")


class TelegramNotifier:
    """Manages secure, fault-tolerant notifications via Telegram Bot API."""

    def __init__(self, config: Optional[TradingConfig] = None):
        self.config = config or CONFIG
        self.token = self.config.telegram_bot_token.strip()
        self.chat_id = self.config.telegram_chat_id.strip()
        self.enabled = self.config.telegram_enabled and bool(self.token) and bool(self.chat_id)
        # In-memory deduplication set to avoid repeated notifications during retries
        self._sent_message_hashes: Set[str] = set()

    @property
    def is_configured(self) -> bool:
        """Checks if Telegram token and chat ID are populated."""
        return bool(self.token) and bool(self.chat_id)

    def _sanitize_log_url(self, url: str) -> str:
        """Masks bot token in log outputs to prevent credential leakage."""
        if self.token and self.token in url:
            return url.replace(self.token, "BOT_TOKEN_PROTECTED")
        return url

    def send_message(self, text: str, parse_mode: str = "HTML", timeout: int = 10, retries: int = 3) -> bool:
        """
        Sends an HTML-formatted message to the configured Telegram chat.
        Never throws exceptions that would interrupt the trading system.
        """
        if not self.enabled:
            logger.debug("Telegram notifications are disabled or not configured.")
            return False

        # Deduplication check
        msg_hash = str(hash(text))
        if msg_hash in self._sent_message_hashes:
            logger.info("Suppressed duplicate Telegram alert.")
            return True

        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        safe_url = self._sanitize_log_url(url)
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True
        }

        for attempt in range(1, retries + 1):
            try:
                response = requests.post(url, json=payload, timeout=timeout)
                if response.status_code == 200:
                    self._sent_message_hashes.add(msg_hash)
                    logger.info("Telegram notification sent successfully.")
                    return True
                else:
                    logger.warning(
                        "Telegram API returned HTTP %d on attempt %d: %s",
                        response.status_code, attempt, response.text
                    )
            except requests.exceptions.RequestException as e:
                logger.warning(
                    "Network error sending Telegram notification on attempt %d (%s): %s",
                    attempt, safe_url, str(e)
                )

            if attempt < retries:
                time.sleep(1.5 * attempt)

        logger.error("Failed to send Telegram notification after %d retries.", retries)
        return False

    # -------------------------------------------------------------
    # Formatted Event Notifications
    # -------------------------------------------------------------
    def notify_scan_started(self, run_date: str) -> bool:
        """Event 1: Daily scan started."""
        msg = (
            f"🔍 <b>[ATLAS V2] Daily Scan Started</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📅 <b>Date:</b> {html.escape(run_date)}\n"
            f"🎯 <b>Universe:</b> Nifty 50 Constituents\n"
            f"🛡️ <b>Mode:</b> Paper Trading Only"
        )
        return self.send_message(msg)

    def notify_scan_completed(self, run_date: str, total_scanned: int, buy_signals_count: int) -> bool:
        """Event 2: Number of stocks successfully scanned."""
        msg = (
            f"✅ <b>[ATLAS V2] Daily Scan Completed</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📅 <b>Date:</b> {html.escape(run_date)}\n"
            f"📊 <b>Stocks Scanned:</b> {total_scanned}\n"
            f"🎯 <b>Buy Signals Detected:</b> {buy_signals_count}"
        )
        return self.send_message(msg)

    def notify_buy_signals(self, signals: List[Dict[str, Any]]) -> bool:
        """Event 3: New buy signals detected."""
        if not signals:
            return False

        lines = [
            f"🚀 <b>[ATLAS V2] Buy Signals Detected ({len(signals)})</b>",
            "━━━━━━━━━━━━━━━━━━"
        ]
        for s in signals:
            lines.append(
                f"• <b>{html.escape(s['symbol'])}</b> ({html.escape(str(s.get('company', '')))}):\n"
                f"  Close: ₹{s['close']:.2f} | RSI: {s.get('rsi', 0):.1f} | 20D High: ₹{s.get('breakout_level', 0):.2f}\n"
                f"  Score: {s.get('ranking_score', 0):.1f}"
            )
        lines.append("<i>Execution scheduled for next session open.</i>")
        return self.send_message("\n".join(lines))

    def notify_trade_opened(self, trade: Dict[str, Any]) -> bool:
        """Event 4: Paper trade opened."""
        risk_amt = (trade["entry_price"] - trade["stop_loss"]) * trade["quantity"]
        msg = (
            f"🟢 <b>[ATLAS V2] Paper Trade Opened</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📌 <b>Symbol:</b> {html.escape(trade['symbol'])}\n"
            f"🏢 <b>Company:</b> {html.escape(str(trade.get('company', trade['symbol'])))}\n"
            f"📦 <b>Quantity:</b> {trade['quantity']} shares\n"
            f"💵 <b>Entry Price:</b> ₹{trade['entry_price']:.2f}\n"
            f"🛑 <b>Stop Loss:</b> ₹{trade['stop_loss']:.2f}\n"
            f"🎯 <b>Target:</b> ₹{trade['target']:.2f}\n"
            f"⚠️ <b>Risk Amount:</b> ₹{risk_amt:.2f} (0.5% risk rule)\n"
            f"📅 <b>Date:</b> {html.escape(trade['entry_date'])}"
        )
        return self.send_message(msg)

    def notify_trade_exited(self, trade: Dict[str, Any]) -> bool:
        """Event 5: Trade exited."""
        net_pnl = trade.get("net_pnl", 0.0)
        pnl_icon = "🟢" if net_pnl >= 0 else "🔴"
        msg = (
            f"{pnl_icon} <b>[ATLAS V2] Paper Trade Closed</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📌 <b>Symbol:</b> {html.escape(trade['symbol'])}\n"
            f"💵 <b>Exit Price:</b> ₹{trade.get('exit_price', 0.0):.2f}\n"
            f"📊 <b>Gross P&L:</b> ₹{trade.get('gross_pnl', 0.0):+,.2f}\n"
            f"🧾 <b>Transaction Costs:</b> ₹{trade.get('charges', 0.0):.2f}\n"
            f"💰 <b>Net P&L:</b> ₹{net_pnl:+,.2f} ({trade.get('return_pct', 0.0):+.2f}%)\n"
            f"🏷️ <b>Reason:</b> {html.escape(str(trade.get('exit_reason', 'N/A')))}\n"
            f"⏱️ <b>Holding Period:</b> {trade.get('holding_days', 0)} sessions\n"
            f"📅 <b>Exit Date:</b> {html.escape(str(trade.get('exit_date', '')))}"
        )
        return self.send_message(msg)

    def notify_daily_portfolio_summary(self, summary: Dict[str, Any]) -> bool:
        """Event 6: Daily portfolio summary."""
        net_pnl = summary.get("net_pnl", 0.0)
        ret_pct = summary.get("return_pct", 0.0)
        pnl_icon = "📈" if net_pnl >= 0 else "📉"

        msg = (
            f"{pnl_icon} <b>[ATLAS V2] Daily Portfolio Summary</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📅 <b>Date:</b> {html.escape(str(summary.get('date', '')))}\n"
            f"🏦 <b>Starting Capital:</b> ₹{summary.get('starting_capital', 10000.0):,.2f}\n"
            f"💼 <b>Total Equity:</b> ₹{summary.get('total_equity', 10000.0):,.2f}\n"
            f"💵 <b>Available Cash:</b> ₹{summary.get('available_cash', 10000.0):,.2f}\n"
            f"📊 <b>Realized P&L:</b> ₹{summary.get('realized_pnl', 0.0):+,.2f}\n"
            f"⏳ <b>Unrealized P&L:</b> ₹{summary.get('unrealized_pnl', 0.0):+,.2f}\n"
            f"💰 <b>Total Net P&L:</b> ₹{net_pnl:+,.2f} ({ret_pct:+.2f}%)\n"
            f"📂 <b>Open Positions:</b> {summary.get('open_positions_count', 0)}\n"
            f"🏆 <b>Win Rate:</b> {summary.get('win_rate', 0.0):.1f}% | <b>PF:</b> {summary.get('profit_factor', 0.0):.2f}\n"
            f"📉 <b>Max Drawdown:</b> {summary.get('drawdown', 0.0):.1f}%\n"
            f"🛡️ <i>Single Source of Truth: Google Sheets</i>"
        )
        return self.send_message(msg)

    def notify_no_trade_day(self, date: str, reason: str = "Market/breakout criteria not satisfied") -> bool:
        """Event 7: No-trade day notification."""
        msg = (
            f"🛡️ <b>[ATLAS V2] No-Trade Day</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📅 <b>Date:</b> {html.escape(date)}\n"
            f"ℹ️ <b>Reason:</b> {html.escape(reason)}\n"
            f"💡 <i>Capital safely parked 100% in cash. Zero trades forced.</i>"
        )
        return self.send_message(msg)

    def notify_data_warning(self, symbol: str, warning_msg: str) -> bool:
        """Event 8: Data download failure or stale data warning."""
        msg = (
            f"⚠️ <b>[ATLAS V2] Market Data Warning</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📌 <b>Symbol:</b> {html.escape(symbol)}\n"
            f"⚠️ <b>Warning:</b> {html.escape(warning_msg)}\n"
            f"<i>Stock excluded from current signal evaluation to prevent invalid trades.</i>"
        )
        return self.send_message(msg)

    def notify_sheets_failure(self, err_msg: str) -> bool:
        """Event 9: Google Sheets API failure."""
        msg = (
            f"🚨 <b>[ATLAS V2] Google Sheets Error</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"❌ <b>Details:</b> {html.escape(err_msg)}\n"
            f"<i>Execution halted safely without state corruption.</i>"
        )
        return self.send_message(msg)

    def notify_system_error(self, err_msg: str, module: str = "SYSTEM") -> bool:
        """Event 10: Unexpected system exception."""
        msg = (
            f"🔥 <b>[ATLAS V2] System Exception Alert</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"⚙️ <b>Module:</b> {html.escape(module)}\n"
            f"❌ <b>Error:</b> {html.escape(str(err_msg))}\n"
            f"<i>Logged in Google Sheets System Logs.</i>"
        )
        return self.send_message(msg)

    def notify_recovery_success(self, details: str) -> bool:
        """Event 11: Successful recovery after restart."""
        msg = (
            f"🔄 <b>[ATLAS V2] Crash Recovery Complete</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"✅ <b>Status:</b> Portfolio state recovered from Google Sheets.\n"
            f"ℹ️ <b>Details:</b> {html.escape(details)}"
        )
        return self.send_message(msg)

    def notify_backtest_summary(self, report: Dict[str, Any]) -> bool:
        """Event 12: Backtest completion summary."""
        om = report.get("overall_metrics", {})
        msg = (
            f"📊 <b>[ATLAS V2] Historical Backtest Summary</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🗓️ <b>Period:</b> {html.escape(str(report.get('period_start', '')))} to {html.escape(str(report.get('period_end', '')))}\n"
            f"🏦 <b>Starting Capital:</b> ₹{report.get('starting_capital', 10000.0):,.2f}\n"
            f"📈 <b>Net Return:</b> {om.get('total_return_pct', 0.0):+.2f}% (₹{om.get('net_pnl', 0.0):+,.2f})\n"
            f"🎯 <b>Total Trades:</b> {om.get('total_trades', 0)} | <b>Win Rate:</b> {om.get('win_rate', 0.0):.1f}%\n"
            f"⚖️ <b>Profit Factor:</b> {om.get('profit_factor', 0.0):.2f}\n"
            f"📉 <b>Max Drawdown:</b> {om.get('max_drawdown_pct', 0.0):.1f}%\n"
            f"📊 <b>Nifty 50 Benchmark:</b> {report.get('benchmark_return_pct', 0.0):+.2f}%"
        )
        return self.send_message(msg)

    def notify_weekly_performance(self, summary: Dict[str, Any]) -> bool:
        """Event 13: Weekly performance report on Friday market close."""
        pnl = summary.get("weekly_realized_pnl", 0.0)
        pnl_icon = "🟢" if pnl >= 0 else "🔴"
        best = summary.get("best_trade")
        best_str = f"{best['symbol']} (+₹{best['net_pnl']:.2f})" if best else "None"

        msg = (
            f"{pnl_icon} <b>[ATLAS V2] Weekly Performance Report</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🗓️ <b>Week:</b> {html.escape(str(summary.get('week_start', '')))} to {html.escape(str(summary.get('week_end', '')))}\n"
            f"💼 <b>Total Equity:</b> ₹{summary.get('total_equity', 10000.0):,.2f}\n"
            f"💵 <b>Cash Balance:</b> ₹{summary.get('available_cash', 10000.0):,.2f}\n"
            f"📊 <b>Weekly Realized P&L:</b> ₹{pnl:+,.2f}\n"
            f"🎯 <b>Closed Trades This Week:</b> {summary.get('weekly_trades_count', 0)}\n"
            f"🏆 <b>Weekly Win Rate:</b> {summary.get('weekly_win_rate', 0.0):.1f}%\n"
            f"🥇 <b>Best Trade:</b> {html.escape(best_str)}\n"
            f"📂 <b>Active Open Positions:</b> {summary.get('open_positions_count', 0)}\n"
            f"📈 <b>Overall Return:</b> {summary.get('overall_return_pct', 0.0):+.2f}%\n"
            f"🛡️ <i>Google Sheets Single Source of Truth</i>"
        )
        return self.send_message(msg)

    def notify_server_started(self, details: Dict[str, Any]) -> bool:
        """Event 14: Automated cloud daemon startup alert."""
        msg = (
            f"⚡ <b>[ATLAS V2] Cloud Trading Daemon Started</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🌐 <b>Host/Port:</b> {html.escape(str(details.get('host', '0.0.0.0')))}:{details.get('port', 8080)}\n"
            f"🕒 <b>Timezone:</b> {html.escape(str(details.get('timezone', 'Asia/Kolkata')))}\n"
            f"⏰ <b>Daily Run Schedule:</b> Mon-Fri 16:15 IST\n"
            f"📊 <b>Weekly Report:</b> Friday 16:45 IST\n"
            f"🛡️ <b>Database:</b> Google Sheets ('{html.escape(str(details.get('sheet_name', 'ATLAS_V2_PaperTrading')))}')\n"
            f"🤖 <b>Paper Broker:</b> Active (Strict Zero Real Money)\n"
            f"🚀 <i>System ready and listening for health checks.</i>"
        )
        return self.send_message(msg)

    def send_test_message(self) -> Tuple[bool, str]:
        """Validates Telegram bot connectivity with an immediate test ping."""
        if not self.is_configured:
            return False, "Telegram Bot Token or Chat ID is missing in .env (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID)."

        msg = (
            f"🧪 <b>[ATLAS V2] Telegram Notification Test</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"✅ Telegram Bot integration is working perfectly!\n"
            f"📅 <b>Timestamp:</b> {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"🛡️ <b>Mode:</b> Paper Trading Automated Alerts"
        )
        success = self.send_message(msg)
        if success:
            return True, "Test notification delivered successfully."
        return False, "Failed to send Telegram message. Please verify TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID."
