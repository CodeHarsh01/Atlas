"""Shared bootstrap for the thin scheduled-job entry points."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from .config import Config, load_config
from .market_hours import HolidayCalendar
from .providers import YFinanceProvider
from .sheets import SheetsClient
from .storage import Storage
from .telegram_notifier import TelegramNotifier


def load_environment(base_dir: Path) -> None:
    """Load ``.env`` without overriding real environment variables."""
    load_dotenv(base_dir / ".env", override=False)


def resolve_db_path(config: Config) -> Path:
    """Resolve ``DB_PATH`` from the environment, defaulting to ``config.db_path``.

    Railway sets ``DB_PATH=/data/bot.db`` on a mounted volume. Local users can
    set ``DB_PATH=data/paper_trades.db`` to keep the scheduled worker and the
    manual run scripts on the same database.
    """
    raw = os.environ.get("DB_PATH", "").strip()
    if not raw:
        return config.db_path
    path = Path(raw).expanduser()
    return path if path.is_absolute() else (config.base_dir / path)


def resolve_cache_dir(config: Config) -> Path:
    """Resolve ``CACHE_DIR``, defaulting to ``config.history_cache_dir``."""
    raw = os.environ.get("CACHE_DIR", "").strip()
    if not raw:
        return config.history_cache_dir
    path = Path(raw).expanduser()
    return path if path.is_absolute() else (config.base_dir / path)


def setup_logging(config: Config, level: int = logging.INFO) -> logging.Logger:
    """Configure standard logging to console and ``data/bot.log``."""
    config.data_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        root.addHandler(console)
        file_handler = logging.FileHandler(config.log_path, encoding="utf-8")
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    return logging.getLogger("reversal_swing_bot")


def bootstrap(base_dir: str | Path) -> tuple[
    Config,
    YFinanceProvider,
    Storage,
    TelegramNotifier,
    SheetsClient,
    HolidayCalendar,
]:
    """Load config, secrets, calendar and construct production dependencies."""
    root = Path(base_dir).resolve()
    load_environment(root)
    config = load_config(root / "config.yaml")
    setup_logging(config)
    provider = YFinanceProvider(timezone=config.timezone)
    storage = Storage(resolve_db_path(config))
    notifier = TelegramNotifier.from_env()
    sheets = SheetsClient.from_env(config.base_dir)
    calendar = HolidayCalendar.load(config.base_dir / "holidays.yaml")
    return config, provider, storage, notifier, sheets, calendar
