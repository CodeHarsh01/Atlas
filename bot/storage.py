"""SQLite source of truth and the local daily-history cache."""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

import pandas as pd

from .paper_engine import PaperTrade


LOGGER = logging.getLogger(__name__)

TRADE_COLUMNS = (
    "id",
    "symbol",
    "status",
    "signal_date",
    "entry_time",
    "entry_price",
    "initial_sl",
    "current_sl",
    "target",
    "risk_points",
    "trail_distance",
    "target_hit",
    "target_hit_time",
    "qty",
    "equity_before",
    "risk_amount",
    "signal_status",
    "exit_time",
    "exit_price",
    "exit_reason",
    "pnl_points",
    "pnl_r",
    "pnl_amount",
    "equity_after",
    "last_managed_date",
    "ema20",
    "ema50",
    "ema100",
    "atr",
    "signal_close",
    "quote_time",
    "quote_staleness_seconds",
)

SIGNAL_COLUMNS = (
    "date",
    "symbol",
    "decision",
    "reason",
    "scan_price",
    "ema20",
    "ema50",
    "ema100",
    "atr",
    "quote_staleness_seconds",
    "final_status",
)

RUN_COLUMNS = (
    "date",
    "job",
    "start_time",
    "duration_seconds",
    "status",
    "symbols_scanned",
    "stale_count",
    "signals_found",
    "trades_entered",
    "errors",
)

_CORE_TRADE_COLUMNS = frozenset(TRADE_COLUMNS) - {
    "ema20",
    "ema50",
    "ema100",
    "atr",
    "signal_close",
    "quote_time",
    "quote_staleness_seconds",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('OPEN', 'CLOSED')),
    signal_date TEXT NOT NULL,
    entry_time TEXT NOT NULL,
    entry_price REAL NOT NULL,
    initial_sl REAL NOT NULL,
    current_sl REAL NOT NULL,
    target REAL NOT NULL,
    risk_points REAL NOT NULL,
    trail_distance REAL NOT NULL,
    target_hit INTEGER NOT NULL DEFAULT 0,
    target_hit_time TEXT,
    qty INTEGER NOT NULL,
    equity_before REAL NOT NULL,
    risk_amount REAL NOT NULL,
    signal_status TEXT NOT NULL,
    exit_time TEXT,
    exit_price REAL,
    exit_reason TEXT,
    pnl_points REAL,
    pnl_r REAL,
    pnl_amount REAL,
    equity_after REAL,
    last_managed_date TEXT,
    ema20 REAL,
    ema50 REAL,
    ema100 REAL,
    atr REAL,
    signal_close REAL,
    quote_time TEXT,
    quote_staleness_seconds REAL,
    UNIQUE (symbol, signal_date)
);
CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);
CREATE INDEX IF NOT EXISTS idx_trades_signal_date ON trades(signal_date);
CREATE INDEX IF NOT EXISTS idx_trades_symbol ON trades(symbol);

CREATE TABLE IF NOT EXISTS signals (
    date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT,
    scan_price REAL,
    ema20 REAL,
    ema50 REAL,
    ema100 REAL,
    atr REAL,
    quote_staleness_seconds REAL,
    final_status TEXT,
    PRIMARY KEY (date, symbol)
);
CREATE INDEX IF NOT EXISTS idx_signals_date ON signals(date);

CREATE TABLE IF NOT EXISTS runs (
    date TEXT NOT NULL,
    job TEXT NOT NULL,
    start_time TEXT NOT NULL,
    duration_seconds REAL,
    status TEXT NOT NULL,
    symbols_scanned INTEGER NOT NULL DEFAULT 0,
    stale_count INTEGER NOT NULL DEFAULT 0,
    signals_found INTEGER NOT NULL DEFAULT 0,
    trades_entered INTEGER NOT NULL DEFAULT 0,
    errors TEXT,
    PRIMARY KEY (date, job)
);
"""


class Storage:
    """Thin, explicit SQLite repository. All writes are committed immediately."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.legacy_backup_path: Optional[Path] = None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if self._has_incompatible_schema():
            self.legacy_backup_path = self._backup_legacy_database()
            LOGGER.warning(
                "Existing database %s has an incompatible schema. Moved it to %s "
                "and started a fresh database; the old file is preserved.",
                self.db_path,
                self.legacy_backup_path,
            )
        self._conn = self._connect()
        try:
            self._conn.executescript(_SCHEMA)
        except sqlite3.OperationalError:
            # Safety net for an unexpected legacy table that preflight missed.
            self._conn.close()
            self.legacy_backup_path = self._backup_legacy_database()
            LOGGER.exception(
                "Database schema could not be created. Moved %s to %s and retrying "
                "with a fresh database.",
                self.db_path,
                self.legacy_backup_path,
            )
            self._conn = self._connect()
            self._conn.executescript(_SCHEMA)
        self._conn.commit()
        self._migrate_trade_columns()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _has_incompatible_schema(self) -> bool:
        """Return True when an existing ``trades`` table lacks core columns.

        A previous bot version stored a different schema in the same default
        path (``/data/bot.db``). The old file is preserved instead of deleted.
        """
        if not self.db_path.exists() or self.db_path.stat().st_size == 0:
            return False
        conn: Optional[sqlite3.Connection] = None
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=30)
            table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'trades'"
            ).fetchone()
            if table is None:
                return False
            columns = {row[1] for row in conn.execute("PRAGMA table_info(trades)")}
            return bool(_CORE_TRADE_COLUMNS - columns)
        except sqlite3.DatabaseError:
            return True
        finally:
            if conn is not None:
                conn.close()

    def _backup_legacy_database(self) -> Path:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        candidate = self.db_path.with_name(
            f"{self.db_path.stem}.legacy-{stamp}{self.db_path.suffix}"
        )
        backup = candidate
        counter = 1
        while backup.exists():
            backup = candidate.with_name(f"{candidate.stem}-{counter}{candidate.suffix}")
            counter += 1
        self.db_path.replace(backup)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(self.db_path) + suffix)
            if sidecar.exists():
                try:
                    sidecar.replace(Path(str(backup) + suffix))
                except OSError:
                    LOGGER.warning("Could not move SQLite sidecar %s", sidecar)
        return backup

    def _migrate_trade_columns(self) -> None:
        existing = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(trades)").fetchall()
        }
        additions = {
            "ema20": "REAL",
            "ema50": "REAL",
            "ema100": "REAL",
            "atr": "REAL",
            "signal_close": "REAL",
            "quote_time": "TEXT",
            "quote_staleness_seconds": "REAL",
        }
        for name, sql_type in additions.items():
            if name not in existing:
                self._conn.execute(f"ALTER TABLE trades ADD COLUMN {name} {sql_type}")
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Storage":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    # ------------------------------------------------------------------ trades
    def insert_trade(self, trade: PaperTrade) -> bool:
        """Insert a trade; returns False when the unique (symbol, date) exists."""
        values = _trade_values(trade)
        placeholders = ", ".join("?" for _ in TRADE_COLUMNS)
        sql = (
            f"INSERT OR IGNORE INTO trades ({', '.join(TRADE_COLUMNS)}) "
            f"VALUES ({placeholders})"
        )
        with self._conn:
            cursor = self._conn.execute(sql, values)
        return cursor.rowcount > 0

    def update_trade(self, trade: PaperTrade) -> None:
        values = _trade_values(trade)
        assignments = ", ".join(f"{col} = ?" for col in TRADE_COLUMNS if col != "id")
        with self._conn:
            self._conn.execute(
                f"UPDATE trades SET {assignments} WHERE id = ?",
                _without_id(values) + (trade.id,),
            )

    def get_trade(self, trade_id: str) -> Optional[PaperTrade]:
        row = self._conn.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
        return _row_to_trade(row) if row else None

    def get_trade_for(self, symbol: str, signal_date: str) -> Optional[PaperTrade]:
        row = self._conn.execute(
            "SELECT * FROM trades WHERE symbol = ? AND signal_date = ?",
            (symbol, signal_date),
        ).fetchone()
        return _row_to_trade(row) if row else None

    def get_trades(self) -> list[PaperTrade]:
        rows = self._conn.execute("SELECT * FROM trades ORDER BY entry_time, id").fetchall()
        return [_row_to_trade(row) for row in rows]

    def count_trades(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM trades").fetchone()
        return int(row[0]) if row else 0

    def get_open_trades(self) -> list[PaperTrade]:
        rows = self._conn.execute(
            "SELECT * FROM trades WHERE status = 'OPEN' ORDER BY entry_time, id"
        ).fetchall()
        return [_row_to_trade(row) for row in rows]

    def get_closed_trades(self) -> list[PaperTrade]:
        rows = self._conn.execute(
            "SELECT * FROM trades WHERE status = 'CLOSED' ORDER BY exit_time, id"
        ).fetchall()
        return [_row_to_trade(row) for row in rows]

    def get_trades_on(self, day: str) -> list[PaperTrade]:
        rows = self._conn.execute(
            "SELECT * FROM trades WHERE signal_date = ? ORDER BY entry_time, id",
            (day,),
        ).fetchall()
        return [_row_to_trade(row) for row in rows]

    def has_entry_on(self, symbol: str, day: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM trades WHERE symbol = ? AND signal_date = ? LIMIT 1",
            (symbol, day),
        ).fetchone()
        return row is not None

    def has_open_symbol(self, symbol: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM trades WHERE symbol = ? AND status = 'OPEN' LIMIT 1",
            (symbol,),
        ).fetchone()
        return row is not None

    def realized_equity(self, start_capital: float) -> float:
        row = self._conn.execute(
            "SELECT COALESCE(SUM(pnl_amount), 0.0) AS pnl "
            "FROM trades WHERE status = 'CLOSED'"
        ).fetchone()
        return float(start_capital + (row["pnl"] if row else 0.0))

    # ----------------------------------------------------------------- signals
    def upsert_signal(self, signal: dict[str, Any]) -> None:
        values = tuple(signal.get(col) for col in SIGNAL_COLUMNS)
        updates = ", ".join(
            f"{col} = excluded.{col}"
            for col in SIGNAL_COLUMNS
            if col not in {"date", "symbol"}
        )
        with self._conn:
            self._conn.execute(
                f"INSERT INTO signals ({', '.join(SIGNAL_COLUMNS)}) "
                f"VALUES ({', '.join('?' for _ in SIGNAL_COLUMNS)}) "
                f"ON CONFLICT(date, symbol) DO UPDATE SET {updates}, "
                "final_status = COALESCE(excluded.final_status, signals.final_status)",
                values,
            )

    def update_signal_final(self, day: str, symbol: str, final_status: str) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE signals SET final_status = ? WHERE date = ? AND symbol = ?",
                (final_status, day, symbol),
            )

    def get_signal(self, day: str, symbol: str) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM signals WHERE date = ? AND symbol = ?", (day, symbol)
        ).fetchone()
        return dict(row) if row else None

    def get_signals(self, day: Optional[str] = None) -> list[dict[str, Any]]:
        if day is None:
            rows = self._conn.execute("SELECT * FROM signals ORDER BY date, symbol").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM signals WHERE date = ? ORDER BY symbol", (day,)
            ).fetchall()
        return [dict(row) for row in rows]

    def count_skipped(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM signals WHERE decision = 'SKIPPED'"
        ).fetchone()
        return int(row["n"] if row else 0)

    # -------------------------------------------------------------------- runs
    def upsert_run(self, run: dict[str, Any]) -> None:
        values = tuple(run.get(col) for col in RUN_COLUMNS)
        updates = ", ".join(
            f"{col} = excluded.{col}" for col in RUN_COLUMNS if col not in {"date", "job"}
        )
        with self._conn:
            self._conn.execute(
                f"INSERT INTO runs ({', '.join(RUN_COLUMNS)}) "
                f"VALUES ({', '.join('?' for _ in RUN_COLUMNS)}) "
                f"ON CONFLICT(date, job) DO UPDATE SET {updates}",
                values,
            )

    def get_run(self, day: str, job: str) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM runs WHERE date = ? AND job = ?", (day, job)
        ).fetchone()
        return dict(row) if row else None

    def get_runs(self) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM runs ORDER BY date, job").fetchall()
        return [dict(row) for row in rows]


def _trade_values(trade: PaperTrade) -> tuple[Any, ...]:
    return tuple(
        int(getattr(trade, col)) if col == "target_hit" else getattr(trade, col)
        for col in TRADE_COLUMNS
    )


def _without_id(values: tuple[Any, ...]) -> tuple[Any, ...]:
    index = TRADE_COLUMNS.index("id")
    return values[:index] + values[index + 1 :]


def _row_to_trade(row: sqlite3.Row) -> PaperTrade:
    data = dict(row)
    data["target_hit"] = bool(data.get("target_hit"))
    return PaperTrade(**{col: data.get(col) for col in TRADE_COLUMNS})


class HistoryCache:
    """Per-symbol CSV cache of unadjusted daily candles (never today's partial)."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def filename(self, symbol: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", symbol)
        return f"{safe}.csv"

    def path(self, symbol: str) -> Path:
        return self.directory / self.filename(symbol)

    def save(self, symbol: str, df: pd.DataFrame) -> None:
        if df is None or len(df) == 0:
            return
        frame = df.copy()
        frame.columns = [str(c).lower() for c in frame.columns]
        keep = [c for c in ("open", "high", "low", "close", "volume") if c in frame.columns]
        if len(keep) < 4:
            raise ValueError(f"history for {symbol} lacks OHLC columns")
        frame = frame[keep]
        frame.index = pd.DatetimeIndex(pd.to_datetime(frame.index)).normalize()
        frame = frame[~frame.index.duplicated(keep="last")].sort_index()
        target = self.path(symbol)
        temp = target.with_suffix(".csv.tmp")
        frame.to_csv(temp, index_label="date")
        temp.replace(target)

    def load(self, symbol: str) -> Optional[pd.DataFrame]:
        target = self.path(symbol)
        if not target.exists():
            return None
        try:
            frame = pd.read_csv(target, parse_dates=["date"], index_col="date")
        except Exception as exc:  # noqa: BLE001 - corrupt cache should not crash a job
            LOGGER.warning("Could not read cache for %s: %s", symbol, exc)
            return None
        if len(frame) == 0:
            return None
        frame.columns = [str(c).lower() for c in frame.columns]
        frame.index = pd.DatetimeIndex(pd.to_datetime(frame.index)).normalize()
        frame = frame[~frame.index.duplicated(keep="last")].sort_index()
        return frame

    def load_many(self, symbols: Iterable[str]) -> dict[str, pd.DataFrame]:
        result: dict[str, pd.DataFrame] = {}
        for symbol in symbols:
            frame = self.load(symbol)
            if frame is not None:
                result[symbol] = frame
        return result

    def save_many(self, frames: dict[str, pd.DataFrame]) -> None:
        for symbol, frame in frames.items():
            self.save(symbol, frame)

    def missing(self, symbols: Sequence[str]) -> list[str]:
        return [symbol for symbol in symbols if not self.path(symbol).exists()]
