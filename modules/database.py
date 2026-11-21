"""
ATLAS V2 - SQLite Authoritative Database Module
Serves as the single source of truth for market data, signals, positions,
trade history, equity snapshots, and system logs.
"""

import sqlite3
import logging
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any, Tuple
import pandas as pd
from config.settings import CONFIG

logger = logging.getLogger("ATLAS.DB")


class DatabaseManager:
    """Thread-safe and transaction-managed SQLite database handler."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path or CONFIG.db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_database()

    def get_connection(self) -> sqlite3.Connection:
        """Create a connection with foreign keys and WAL mode enabled for performance and reliability."""
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        return conn

    def init_database(self) -> None:
        """Initialize all schema tables, indexes, and constraints."""
        with self.get_connection() as conn:
            cursor = conn.cursor()

            # 1. Market Data Table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS market_data (
                    symbol TEXT NOT NULL,
                    date TEXT NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    adj_close REAL,
                    volume INTEGER NOT NULL,
                    is_valid INTEGER DEFAULT 1,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (symbol, date)
                )
            """)

            # 2. Daily Scan Signals Table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS signals (
                    date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    company TEXT,
                    close REAL NOT NULL,
                    ema50 REAL,
                    ema200 REAL,
                    rsi REAL,
                    atr REAL,
                    volume INTEGER,
                    avg_volume REAL,
                    breakout_level REAL,
                    market_filter INTEGER,
                    signal TEXT NOT NULL,
                    signal_reason TEXT,
                    ranking_score REAL DEFAULT 0.0,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (date, symbol)
                )
            """)

            # 3. Trades Table (Open and Closed Paper Trades)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS trades (
                    trade_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    company TEXT,
                    entry_date TEXT NOT NULL,
                    exit_date TEXT,
                    entry_price REAL NOT NULL,
                    exit_price REAL,
                    quantity INTEGER NOT NULL,
                    stop_loss REAL NOT NULL,
                    initial_stop_loss REAL NOT NULL,
                    target REAL NOT NULL,
                    gross_pnl REAL DEFAULT 0.0,
                    charges REAL DEFAULT 0.0,
                    net_pnl REAL DEFAULT 0.0,
                    return_pct REAL DEFAULT 0.0,
                    holding_days INTEGER DEFAULT 0,
                    exit_reason TEXT,
                    status TEXT NOT NULL CHECK(status IN ('OPEN', 'CLOSED', 'CANCELLED')),
                    strategy_version TEXT DEFAULT 'ATLAS_V2_TREND_BREAKOUT',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)

            # 4. Portfolio State & Equity Curve Snapshots
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS portfolio_snapshots (
                    date TEXT PRIMARY KEY,
                    starting_capital REAL NOT NULL,
                    available_cash REAL NOT NULL,
                    total_equity REAL NOT NULL,
                    realized_pnl REAL NOT NULL,
                    unrealized_pnl REAL NOT NULL,
                    net_pnl REAL NOT NULL,
                    open_positions_count INTEGER NOT NULL,
                    drawdown REAL NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)

            # 5. System Execution History (Prevent duplicate runs on same date)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS execution_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_date TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    details TEXT,
                    timestamp TEXT NOT NULL,
                    UNIQUE(run_date, mode)
                )
            """)

            # 6. System Event Logs (Auditable trade log & engine events)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS system_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    module TEXT NOT NULL,
                    event TEXT NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT
                )
            """)

            # Create indexing for fast query performance
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_mkt_symbol_date ON market_data(symbol, date);")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_trades_symbol ON trades(symbol);")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_signals_date ON signals(date);")
            conn.commit()
            logger.info("Database schema verified and active at %s", self.db_path)

    # -------------------------------------------------------------
    # Market Data Methods
    # -------------------------------------------------------------
    def save_market_data(self, df: pd.DataFrame, symbol: str) -> int:
        """
        Saves or updates OHLCV daily records for a symbol.
        df must contain: Date, Open, High, Low, Close, Volume (and optionally Adj Close).
        """
        if df.empty:
            return 0

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        records = []
        for idx, row in df.iterrows():
            date_str = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(row.get("Date", idx))[:10]
            adj_close = float(row["Adj Close"]) if "Adj Close" in row and pd.notna(row["Adj Close"]) else float(row["Close"])
            records.append((
                symbol,
                date_str,
                float(row["Open"]),
                float(row["High"]),
                float(row["Low"]),
                float(row["Close"]),
                adj_close,
                int(row["Volume"]),
                1,
                now_str
            ))

        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.executemany("""
                INSERT INTO market_data (symbol, date, open, high, low, close, adj_close, volume, is_valid, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, date) DO UPDATE SET
                    open = excluded.open,
                    high = excluded.high,
                    low = excluded.low,
                    close = excluded.close,
                    adj_close = excluded.adj_close,
                    volume = excluded.volume,
                    is_valid = excluded.is_valid,
                    updated_at = excluded.updated_at
            """, records)
            conn.commit()
            return len(records)

    def get_market_data(self, symbol: str, start_date: Optional[str] = None, end_date: Optional[str] = None) -> pd.DataFrame:
        """Retrieves historical OHLCV data for a symbol as a clean DataFrame sorted by Date."""
        query = "SELECT date as Date, open as Open, high as High, low as Low, close as Close, adj_close as 'Adj Close', volume as Volume FROM market_data WHERE symbol = ? AND is_valid = 1"
        params: List[Any] = [symbol]

        if start_date:
            query += " AND date >= ?"
            params.append(start_date)
        if end_date:
            query += " AND date <= ?"
            params.append(end_date)

        query += " ORDER BY date ASC"

        with self.get_connection() as conn:
            df = pd.read_sql_query(query, conn, params=params)

        if not df.empty:
            df["Date"] = pd.to_datetime(df["Date"])
            df.set_index("Date", inplace=True)
        return df

    def get_latest_market_date(self, symbol: Optional[str] = None) -> Optional[str]:
        """Returns the most recent date available in market_data table."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            if symbol:
                cursor.execute("SELECT MAX(date) FROM market_data WHERE symbol = ?", (symbol,))
            else:
                cursor.execute("SELECT MAX(date) FROM market_data")
            row = cursor.fetchone()
            return row[0] if row and row[0] else None

    # -------------------------------------------------------------
    # Signals Methods
    # -------------------------------------------------------------
    def save_signals(self, signals: List[Dict[str, Any]]) -> int:
        """Persist generated scanner signals."""
        if not signals:
            return 0
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        tuples = [
            (
                s["date"], s["symbol"], s.get("company", ""), s["close"],
                s.get("ema50"), s.get("ema200"), s.get("rsi"), s.get("atr"),
                s.get("volume"), s.get("avg_volume"), s.get("breakout_level"),
                1 if s.get("market_filter") else 0, s["signal"],
                s.get("signal_reason", ""), s.get("ranking_score", 0.0), now_str
            )
            for s in signals
        ]

        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.executemany("""
                INSERT INTO signals (
                    date, symbol, company, close, ema50, ema200, rsi, atr,
                    volume, avg_volume, breakout_level, market_filter, signal,
                    signal_reason, ranking_score, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date, symbol) DO UPDATE SET
                    company = excluded.company,
                    close = excluded.close,
                    ema50 = excluded.ema50,
                    ema200 = excluded.ema200,
                    rsi = excluded.rsi,
                    atr = excluded.atr,
                    volume = excluded.volume,
                    avg_volume = excluded.avg_volume,
                    breakout_level = excluded.breakout_level,
                    market_filter = excluded.market_filter,
                    signal = excluded.signal,
                    signal_reason = excluded.signal_reason,
                    ranking_score = excluded.ranking_score,
                    created_at = excluded.created_at
            """, tuples)
            conn.commit()
            return len(tuples)

    def get_latest_signals(self, date: Optional[str] = None) -> pd.DataFrame:
        """Fetch signals for a given date or the most recent date."""
        with self.get_connection() as conn:
            if not date:
                cursor = conn.cursor()
                cursor.execute("SELECT MAX(date) FROM signals WHERE date != 'N/A'")
                row = cursor.fetchone()
                date = row[0] if row and row[0] else None

            if not date:
                return pd.DataFrame()

            df = pd.read_sql_query(
                "SELECT * FROM signals WHERE date = ? ORDER BY ranking_score DESC",
                conn,
                params=[date]
            )
            return df

    # -------------------------------------------------------------
    # Trades & Positions Methods
    # -------------------------------------------------------------
    def get_open_positions(self) -> List[Dict[str, Any]]:
        """Return all active OPEN trades."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM trades WHERE status = 'OPEN' ORDER BY entry_date ASC")
            return [dict(row) for row in cursor.fetchall()]

    def get_completed_trades(self) -> List[Dict[str, Any]]:
        """Return all historical CLOSED trades."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM trades WHERE status = 'CLOSED' ORDER BY exit_date DESC")
            return [dict(row) for row in cursor.fetchall()]

    def is_symbol_open(self, symbol: str) -> bool:
        """Check if an open position already exists for a symbol."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM trades WHERE symbol = ? AND status = 'OPEN'", (symbol,))
            return cursor.fetchone()[0] > 0

    def insert_trade(self, trade: Dict[str, Any]) -> None:
        """Record a new open paper trade."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO trades (
                    trade_id, symbol, company, entry_date, exit_date,
                    entry_price, exit_price, quantity, stop_loss, initial_stop_loss,
                    target, gross_pnl, charges, net_pnl, return_pct,
                    holding_days, exit_reason, status, strategy_version,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                trade["trade_id"], trade["symbol"], trade.get("company", ""),
                trade["entry_date"], trade.get("exit_date"),
                float(trade["entry_price"]), trade.get("exit_price"),
                int(trade["quantity"]), float(trade["stop_loss"]), float(trade.get("initial_stop_loss", trade["stop_loss"])),
                float(trade["target"]), float(trade.get("gross_pnl", 0.0)),
                float(trade.get("charges", 0.0)), float(trade.get("net_pnl", 0.0)),
                float(trade.get("return_pct", 0.0)), int(trade.get("holding_days", 0)),
                trade.get("exit_reason"), trade.get("status", "OPEN"),
                trade.get("strategy_version", "ATLAS_V2"), now_str, now_str
            ))
            conn.commit()

    def update_trade(self, trade: Dict[str, Any]) -> None:
        """Update existing trade parameters, holding days, or close out a trade."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE trades SET
                    exit_date = ?,
                    exit_price = ?,
                    stop_loss = ?,
                    target = ?,
                    gross_pnl = ?,
                    charges = ?,
                    net_pnl = ?,
                    return_pct = ?,
                    holding_days = ?,
                    exit_reason = ?,
                    status = ?,
                    updated_at = ?
                WHERE trade_id = ?
            """, (
                trade.get("exit_date"), trade.get("exit_price"),
                float(trade.get("stop_loss", 0.0)), float(trade.get("target", 0.0)),
                float(trade.get("gross_pnl", 0.0)), float(trade.get("charges", 0.0)),
                float(trade.get("net_pnl", 0.0)), float(trade.get("return_pct", 0.0)),
                int(trade.get("holding_days", 0)), trade.get("exit_reason"),
                trade.get("status", "OPEN"), now_str, trade["trade_id"]
            ))
            conn.commit()

    # -------------------------------------------------------------
    # Portfolio State & Recovery
    # -------------------------------------------------------------
    def get_portfolio_state(self) -> Dict[str, Any]:
        """
        Reconstructs the authoritative portfolio balance from closed trades and starting capital.
        Prevents balance corruption and supports instant crash recovery.
        """
        starting_cap = CONFIG.starting_capital
        completed = self.get_completed_trades()
        open_pos = self.get_open_positions()

        realized_pnl = sum(t["net_pnl"] for t in completed)
        invested_cash = sum(t["entry_price"] * t["quantity"] for t in open_pos)
        available_cash = starting_cap + realized_pnl - invested_cash

        return {
            "starting_capital": starting_cap,
            "realized_pnl": realized_pnl,
            "invested_cash": invested_cash,
            "available_cash": available_cash,
            "open_positions": open_pos,
            "open_positions_count": len(open_pos),
            "completed_trades_count": len(completed),
        }

    def save_portfolio_snapshot(self, snapshot: Dict[str, Any]) -> None:
        """Store daily equity curve snapshot."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO portfolio_snapshots (
                    date, starting_capital, available_cash, total_equity,
                    realized_pnl, unrealized_pnl, net_pnl, open_positions_count,
                    drawdown, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    available_cash = excluded.available_cash,
                    total_equity = excluded.total_equity,
                    realized_pnl = excluded.realized_pnl,
                    unrealized_pnl = excluded.unrealized_pnl,
                    net_pnl = excluded.net_pnl,
                    open_positions_count = excluded.open_positions_count,
                    drawdown = excluded.drawdown,
                    updated_at = excluded.updated_at
            """, (
                snapshot["date"], snapshot["starting_capital"], snapshot["available_cash"],
                snapshot["total_equity"], snapshot["realized_pnl"], snapshot["unrealized_pnl"],
                snapshot["net_pnl"], snapshot["open_positions_count"], snapshot["drawdown"],
                now_str
            ))
            conn.commit()

    def get_equity_curve(self) -> pd.DataFrame:
        """Fetch chronological equity curve data."""
        with self.get_connection() as conn:
            df = pd.read_sql_query("SELECT * FROM portfolio_snapshots ORDER BY date ASC", conn)
            return df

    # -------------------------------------------------------------
    # Execution Tracking & System Logs
    # -------------------------------------------------------------
    def record_run(self, run_date: str, mode: str, status: str, details: str = "") -> None:
        """Records execution mode run for idempotency tracking."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO execution_runs (run_date, mode, status, details, timestamp)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(run_date, mode) DO UPDATE SET
                    status = excluded.status,
                    details = excluded.details,
                    timestamp = excluded.timestamp
            """, (run_date, mode, status, details, now_str))
            conn.commit()

    def has_run_completed(self, run_date: str, mode: str) -> bool:
        """Check if an execution mode has already successfully completed today."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT COUNT(*) FROM execution_runs WHERE run_date = ? AND mode = ? AND status = 'SUCCESS'",
                (run_date, mode)
            )
            return cursor.fetchone()[0] > 0

    def log_event(self, module: str, event: str, status: str, message: str) -> None:
        """Append an auditable event to system_logs."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO system_logs (timestamp, module, event, status, message)
                VALUES (?, ?, ?, ?, ?)
            """, (now_str, module, event, status, message))
            conn.commit()

    def get_recent_logs(self, limit: int = 100) -> pd.DataFrame:
        """Fetch latest system logs."""
        with self.get_connection() as conn:
            return pd.read_sql_query(
                "SELECT timestamp, module, event, status, message FROM system_logs ORDER BY id DESC LIMIT ?",
                conn,
                params=[limit]
            )
