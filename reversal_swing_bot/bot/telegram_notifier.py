"""Telegram notifications.

Failures are swallowed (after three bounded retries) so a notification outage
can never stop trading jobs. Secrets are never logged.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable, Optional

import requests

from .paper_engine import PaperTrade, TradeStats


LOGGER = logging.getLogger(__name__)


class TelegramNotifier:
    """Small requests-based Telegram sender with retries and error rate limiting."""

    def __init__(
        self,
        token: Optional[str],
        chat_id: Optional[str],
        *,
        timeout_seconds: float = 10.0,
        max_retries: int = 3,
        retry_backoff_seconds: float = 1.0,
        session: Any = None,
        sleep_func: Callable[[float], None] = time.sleep,
        error_rate_limit_seconds: float = 300.0,
    ) -> None:
        self._token = (token or "").strip()
        self._chat_id = str(chat_id or "").strip()
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(1, int(max_retries))
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self._session = session or requests
        self._sleep = sleep_func
        self.error_rate_limit_seconds = max(0.0, error_rate_limit_seconds)
        self._last_error_at: dict[str, float] = {}
        self._clock = time.monotonic

    @classmethod
    def from_env(cls) -> "TelegramNotifier":
        return cls(
            os.environ.get("TELEGRAM_BOT_TOKEN"),
            os.environ.get("TELEGRAM_CHAT_ID"),
        )

    @property
    def enabled(self) -> bool:
        return bool(self._token and self._chat_id)

    def send(self, text: str) -> bool:
        """Send a message, retrying at most ``max_retries`` times."""
        if not self.enabled or not str(text).strip():
            return False
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        payload = {
            "chat_id": self._chat_id,
            "text": str(text)[:4096],
            "disable_web_page_preview": True,
        }
        for attempt in range(1, self.max_retries + 1):
            try:
                response = self._session.post(
                    url, json=payload, timeout=self.timeout_seconds
                )
                if hasattr(response, "raise_for_status"):
                    response.raise_for_status()
                return True
            except Exception as exc:  # noqa: BLE001 - notifications must never crash
                if attempt < self.max_retries:
                    LOGGER.warning(
                        "Telegram send failed (attempt %s/%s): %s",
                        attempt,
                        self.max_retries,
                        type(exc).__name__,
                    )
                    self._sleep(self.retry_backoff_seconds * attempt)
                else:
                    LOGGER.error(
                        "Telegram send failed permanently after %s attempts: %s",
                        self.max_retries,
                        type(exc).__name__,
                    )
        return False

    def send_error(self, text: str) -> bool:
        """Send an error alert, suppressing identical alerts for a short window."""
        key = str(text).splitlines()[0][:120]
        now = self._clock()
        previous = self._last_error_at.get(key)
        if (
            previous is not None
            and self.error_rate_limit_seconds > 0
            and now - previous < self.error_rate_limit_seconds
        ):
            LOGGER.warning("Suppressed duplicate error alert: %s", key)
            return False
        self._last_error_at[key] = now
        return self.send(f"ERROR ALERT\n{text}")


# --------------------------------------------------------------------- messages
def format_scan_report(
    *,
    day: str,
    status: str,
    symbols_scanned: int,
    stale_count: int,
    signals_found: int,
    entered: int,
    skipped: list[tuple[str, str]],
    duration_seconds: float,
    stale_pct: float,
    avg_staleness: Optional[float],
    max_staleness: Optional[float],
    note: Optional[str] = None,
) -> str:
    lines = [
        "SCAN REPORT",
        f"Date: {day}",
        f"Status: {status}",
        f"Symbols scanned: {symbols_scanned}",
        f"Stale symbols: {stale_count} ({stale_pct:.1f}%)",
        f"Signals: {signals_found}",
        f"Entered trades: {entered}",
        f"Skipped: {len(skipped)}",
        f"Quote staleness avg/max: {_fmt_duration(avg_staleness)} / {_fmt_duration(max_staleness)}",
        f"Duration: {duration_seconds:.1f}s",
    ]
    if skipped:
        lines.append("Skip reasons:")
        for symbol, reason in skipped[:15]:
            lines.append(f"  {symbol}: {reason}")
        if len(skipped) > 15:
            lines.append(f"  ... and {len(skipped) - 15} more")
    if note:
        lines.append(note)
    return "\n".join(lines)


def format_cache_report(
    *,
    day: str,
    status: str,
    total: int,
    saved: int,
    failures: list[str],
    duration_seconds: float,
) -> str:
    lines = [
        "CACHE REPORT",
        f"Date: {day}",
        f"Status: {status}",
        f"Symbols requested: {total}",
        f"Cached: {saved}",
        f"Failures: {len(failures)}",
        f"Duration: {duration_seconds:.1f}s",
    ]
    if failures:
        shown = failures[:20]
        lines.append("Failed: " + ", ".join(shown))
        if len(failures) > len(shown):
            lines.append(f"... and {len(failures) - len(shown)} more")
    return "\n".join(lines)


def format_new_trade(trade: PaperTrade, price_age_seconds: Optional[float]) -> str:
    return "\n".join(
        [
            "NEW PAPER TRADE",
            f"Symbol: {trade.symbol}",
            f"Entry: {trade.entry_price:.2f}",
            f"SL: {trade.initial_sl:.2f}",
            f"Target: {trade.target:.2f}",
            f"Risk points: {trade.risk_points:.2f}",
            f"Trail distance: {trade.trail_distance:.2f}",
            f"Qty: {trade.qty}",
            f"Risk amount: {trade.risk_amount:.2f}",
            f"Equity: {trade.equity_before:.2f}",
            f"Price age: {_fmt_duration(price_age_seconds)}",
        ]
    )


def format_target_hit(trade: PaperTrade, new_sl: float) -> str:
    return "\n".join(
        [
            "TARGET HIT",
            f"Symbol: {trade.symbol}",
            f"Target: {trade.target:.2f}",
            f"New SL: {new_sl:.2f}",
            f"Trail distance: {trade.trail_distance:.2f} points",
        ]
    )


def format_trail_update(trade: PaperTrade, old_sl: float, new_sl: float) -> str:
    return "\n".join(
        [
            "TRAIL UPDATE",
            f"Symbol: {trade.symbol}",
            f"SL: {old_sl:.2f} -> {new_sl:.2f}",
        ]
    )


def format_trade_closed(
    trade: PaperTrade,
    *,
    win_rate: float,
    total_points: float,
    equity: float,
) -> str:
    return "\n".join(
        [
            "TRADE CLOSED",
            f"Symbol: {trade.symbol}",
            f"Reason: {trade.exit_reason}",
            f"Entry: {trade.entry_price:.2f}",
            f"Exit: {float(trade.exit_price or 0):.2f}",
            f"PnL points: {float(trade.pnl_points or 0):.2f}",
            f"PnL R: {float(trade.pnl_r or 0):.2f}",
            f"PnL amount: {float(trade.pnl_amount or 0):.2f}",
            f"Equity: {equity:.2f}",
            f"Running win rate: {win_rate:.1f}%",
            f"Total points: {total_points:.2f}",
        ]
    )


def format_close_report(
    *,
    day: str,
    status: str,
    closed: list[PaperTrade],
    targets_hit: list[PaperTrade],
    open_trades: list[PaperTrade],
    flips: list[PaperTrade],
    confirmed: int,
    today_points: float,
    equity: float,
    errors: list[str],
) -> str:
    lines = [
        "CLOSE REPORT",
        f"Date: {day}",
        f"Status: {status}",
        f"Trades closed today: {len(closed)}",
        f"Targets hit today: {len(targets_hit)}",
        f"Signals confirmed: {confirmed}",
        f"Signals flipped: {len(flips)}",
        f"Today's points: {today_points:.2f}",
        f"Equity: {equity:.2f}",
        f"Open trades: {len(open_trades)}",
    ]
    for trade in closed:
        lines.append(
            f"  CLOSED {trade.symbol}: {trade.exit_reason} "
            f"@ {float(trade.exit_price or 0):.2f}, "
            f"{float(trade.pnl_points or 0):.2f} pts / "
            f"{float(trade.pnl_amount or 0):.2f}"
        )
    for trade in targets_hit:
        lines.append(f"  TARGET {trade.symbol} @ {trade.target:.2f}")
    for trade in open_trades:
        lines.append(
            f"  OPEN {trade.symbol}: qty {trade.qty}, SL {trade.current_sl:.2f}, "
            f"target {trade.target:.2f}"
        )
    for trade in flips:
        lines.append(f"  FLIPPED {trade.symbol}")
    if errors:
        lines.append("Errors: " + "; ".join(errors[:10]))
    return "\n".join(lines)


def format_bot_started(job: str, day: str) -> str:
    return f"Bot started: {job} ({day})"


def summary_metrics(stats: TradeStats) -> dict[str, Any]:
    """Convenience mapping used by Sheets Summary and logs."""
    return {
        "total_trades": stats.total_trades,
        "wins": stats.wins,
        "losses": stats.losses,
        "win_rate_pct": stats.win_rate,
        "total_points": stats.total_points,
        "avg_points": stats.avg_points,
        "avg_r": stats.avg_r,
        "target_hits": stats.target_hits,
        "best_trade": stats.best_trade,
        "worst_trade": stats.worst_trade,
        "current_equity": stats.final_equity,
        "peak_equity": stats.peak_equity,
        "max_drawdown_pct": stats.max_drawdown_pct,
        "return_pct": stats.return_pct,
    }


def _fmt_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "n/a"
    return f"{float(seconds):.1f}s"
