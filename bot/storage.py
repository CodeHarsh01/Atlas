"""SQLite persistence layer (source of truth for trades, equity, queued signals, and state)."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from bot.paper_engine import PaperTrade
from bot.strategy import QueuedSignal


class TradeStorage:
    """Manages SQLite persistence for paper trades, realized equity, queued signals, and state."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self.init_db()

    def init_db(self) -> None:
        """Create tables if they do not exist and apply non-destructive column migrations."""
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trades (
                    id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    status TEXT NOT NULL,
                    entry_time TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    initial_sl REAL NOT NULL,
                    current_sl REAL NOT NULL,
                    target REAL NOT NULL,
                    risk_points REAL NOT NULL,
                    target_hit INTEGER NOT NULL DEFAULT 0,
                    target_hit_time TEXT,
                    qty INTEGER NOT NULL,
                    equity_before REAL NOT NULL DEFAULT 0.0,
                    risk_amount REAL NOT NULL DEFAULT 0.0,
                    exit_time TEXT,
                    exit_price REAL,
                    exit_reason TEXT,
                    pnl_points REAL,
                    pnl_r REAL,
                    pnl_amount REAL,
                    equity_after REAL
                )
                """
            )
            self._migrate_trades_columns()
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS queued_signals (
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    signal_time TEXT NOT NULL,
                    signal_close REAL NOT NULL,
                    initial_sl REAL NOT NULL,
                    ema_slow REAL NOT NULL,
                    atr REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    skip_reason TEXT,
                    PRIMARY KEY (symbol, signal_time)
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS state (
                    symbol TEXT PRIMARY KEY,
                    last_processed_candle_time TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS account_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    current_equity REAL NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def _migrate_trades_columns(self) -> None:
        existing = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(trades)").fetchall()
        }
        migrations = [
            ("equity_before", "REAL NOT NULL DEFAULT 0.0"),
            ("risk_amount", "REAL NOT NULL DEFAULT 0.0"),
            ("equity_after", "REAL"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing:
                self._conn.execute(f"ALTER TABLE trades ADD COLUMN {col_name} {col_def}")

    @staticmethod
    def _row_to_trade(row: sqlite3.Row) -> PaperTrade:
        return PaperTrade(
            id=row["id"],
            symbol=row["symbol"],
            timeframe=row["timeframe"],
            status=row["status"],
            entry_time=row["entry_time"],
            entry_price=float(row["entry_price"]),
            initial_sl=float(row["initial_sl"]),
            current_sl=float(row["current_sl"]),
            target=float(row["target"]),
            risk_points=float(row["risk_points"]),
            target_hit=bool(row["target_hit"]),
            target_hit_time=row["target_hit_time"],
            qty=int(row["qty"]),
            equity_before=float(row["equity_before"] or 0.0),
            risk_amount=float(row["risk_amount"] or 0.0),
            exit_time=row["exit_time"],
            exit_price=float(row["exit_price"]) if row["exit_price"] is not None else None,
            exit_reason=row["exit_reason"],
            pnl_points=float(row["pnl_points"]) if row["pnl_points"] is not None else None,
            pnl_r=float(row["pnl_r"]) if row["pnl_r"] is not None else None,
            pnl_amount=float(row["pnl_amount"]) if row["pnl_amount"] is not None else None,
            equity_after=float(row["equity_after"]) if row["equity_after"] is not None else None,
        )

    @staticmethod
    def _row_to_queued_signal(row: sqlite3.Row) -> QueuedSignal:
        return QueuedSignal(
            symbol=row["symbol"],
            timeframe=row["timeframe"],
            signal_time=row["signal_time"],
            signal_close=float(row["signal_close"]),
            initial_sl=float(row["initial_sl"]),
            ema_slow=float(row["ema_slow"]),
            atr=float(row["atr"]),
            status=row["status"],
            skip_reason=row["skip_reason"],
        )

    def insert_trade(self, trade: PaperTrade) -> None:
        """Insert a newly opened trade."""
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO trades (
                    id, symbol, timeframe, status, entry_time, entry_price,
                    initial_sl, current_sl, target, risk_points, target_hit,
                    target_hit_time, qty, equity_before, risk_amount,
                    exit_time, exit_price, exit_reason,
                    pnl_points, pnl_r, pnl_amount, equity_after
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trade.id,
                    trade.symbol,
                    trade.timeframe,
                    trade.status,
                    trade.entry_time,
                    trade.entry_price,
                    trade.initial_sl,
                    trade.current_sl,
                    trade.target,
                    trade.risk_points,
                    int(trade.target_hit),
                    trade.target_hit_time,
                    trade.qty,
                    trade.equity_before,
                    trade.risk_amount,
                    trade.exit_time,
                    trade.exit_price,
                    trade.exit_reason,
                    trade.pnl_points,
                    trade.pnl_r,
                    trade.pnl_amount,
                    trade.equity_after,
                ),
            )

    def update_trade(self, trade: PaperTrade) -> None:
        """Update mutable fields of an existing trade."""
        with self._conn:
            self._conn.execute(
                """
                UPDATE trades SET
                    status = ?,
                    current_sl = ?,
                    target_hit = ?,
                    target_hit_time = ?,
                    exit_time = ?,
                    exit_price = ?,
                    exit_reason = ?,
                    pnl_points = ?,
                    pnl_r = ?,
                    pnl_amount = ?,
                    equity_after = ?
                WHERE id = ?
                """,
                (
                    trade.status,
                    trade.current_sl,
                    int(trade.target_hit),
                    trade.target_hit_time,
                    trade.exit_time,
                    trade.exit_price,
                    trade.exit_reason,
                    trade.pnl_points,
                    trade.pnl_r,
                    trade.pnl_amount,
                    trade.equity_after,
                    trade.id,
                ),
            )

    def get_current_equity(self, start_capital: float) -> float:
        """Return stored realized current_equity, or initialize from closed trades."""
        row = self._conn.execute(
            "SELECT current_equity FROM account_state WHERE id = 1"
        ).fetchone()
        if row is not None:
            return float(row["current_equity"])
        return self.recalculate_and_store_equity(start_capital)

    def recalculate_and_store_equity(self, start_capital: float) -> float:
        """Recalculate realized equity = start_capital + sum(closed pnl_amount) and persist."""
        row = self._conn.execute(
            "SELECT COALESCE(SUM(pnl_amount), 0.0) AS realized_pnl FROM trades WHERE status = 'CLOSED'"
        ).fetchone()
        realized_pnl = float(row["realized_pnl"]) if row else 0.0
        current_equity = start_capital + realized_pnl
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO account_state (id, current_equity, updated_at)
                VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    current_equity = excluded.current_equity,
                    updated_at = excluded.updated_at
                """,
                (current_equity, now_iso),
            )
        return current_equity

    def get_open_trades(self) -> list[PaperTrade]:
        """Return all currently OPEN trades ordered by entry_time."""
        rows = self._conn.execute(
            "SELECT * FROM trades WHERE status = 'OPEN' ORDER BY entry_time ASC"
        ).fetchall()
        return [self._row_to_trade(r) for r in rows]

    def get_closed_trades(self) -> list[PaperTrade]:
        """Return all CLOSED trades ordered by exit_time."""
        rows = self._conn.execute(
            "SELECT * FROM trades WHERE status = 'CLOSED' ORDER BY exit_time ASC"
        ).fetchall()
        return [self._row_to_trade(r) for r in rows]

    def get_all_trades(self) -> list[PaperTrade]:
        """Return all trades ordered by entry_time."""
        rows = self._conn.execute(
            "SELECT * FROM trades ORDER BY entry_time ASC"
        ).fetchall()
        return [self._row_to_trade(r) for r in rows]

    def get_trades_closed_on_date(self, date_prefix: str) -> list[PaperTrade]:
        """Return closed trades whose exit_time starts with YYYY-MM-DD."""
        rows = self._conn.execute(
            "SELECT * FROM trades WHERE status = 'CLOSED' AND exit_time LIKE ? ORDER BY exit_time ASC",
            (f"{date_prefix}%",),
        ).fetchall()
        return [self._row_to_trade(r) for r in rows]

    def enqueue_signal(self, signal: QueuedSignal) -> None:
        """Insert or ignore a queued signal for next-morning entry."""
        with self._conn:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO queued_signals (
                    symbol, timeframe, signal_time, signal_close,
                    initial_sl, ema_slow, atr, status, skip_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    signal.symbol,
                    signal.timeframe,
                    signal.signal_time,
                    signal.signal_close,
                    signal.initial_sl,
                    signal.ema_slow,
                    signal.atr,
                    signal.status,
                    signal.skip_reason,
                ),
            )

    def get_pending_signals(self) -> list[QueuedSignal]:
        """Return all PENDING queued signals ordered by signal_time."""
        rows = self._conn.execute(
            "SELECT * FROM queued_signals WHERE status = 'PENDING' ORDER BY signal_time ASC, symbol ASC"
        ).fetchall()
        return [self._row_to_queued_signal(r) for r in rows]

    def update_queued_signal_status(
        self,
        symbol: str,
        signal_time: str,
        status: str,
        skip_reason: Optional[str] = None,
    ) -> None:
        """Mark a queued signal as ENTERED or SKIPPED."""
        with self._conn:
            self._conn.execute(
                """
                UPDATE queued_signals
                SET status = ?, skip_reason = ?
                WHERE symbol = ? AND signal_time = ?
                """,
                (status, skip_reason, symbol, signal_time),
            )

    def get_last_processed_candle_time(self, symbol: str) -> Optional[str]:
        """Return ISO timestamp of last processed candle for a symbol, or None."""
        row = self._conn.execute(
            "SELECT last_processed_candle_time FROM state WHERE symbol = ?",
            (symbol,),
        ).fetchone()
        return str(row["last_processed_candle_time"]) if row else None

    def set_last_processed_candle_time(self, symbol: str, candle_time: str) -> None:
        """Upsert last processed candle timestamp for a symbol."""
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO state (symbol, last_processed_candle_time)
                VALUES (?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    last_processed_candle_time = excluded.last_processed_candle_time
                """,
                (symbol, candle_time),
            )

    def close(self) -> None:
        """Close the SQLite database connection."""
        self._conn.close()
