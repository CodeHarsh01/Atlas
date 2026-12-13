"""Shared bootstrap and storage-safety helpers for scheduled-job entry points."""

from __future__ import annotations

import logging
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Optional

import requests

from .config import Config, load_config
from .market_hours import HolidayCalendar
from .providers import YFinanceProvider
from .sheets import SheetsClient
from .storage import Storage
from .telegram_notifier import TelegramNotifier


LOGGER = logging.getLogger(__name__)


def load_environment(base_dir: Path) -> None:
    """Load ``.env`` without overriding real environment variables."""
    from dotenv import load_dotenv

    load_dotenv(base_dir / ".env", override=False)


def resolve_db_path(config: Config) -> Path:
    """Resolve ``DB_PATH`` from the environment, defaulting to ``config.db_path``.

    Railway sets ``DB_PATH=/data/bot.db`` on a mounted volume.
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


def is_under_data_mount(path: Path) -> bool:
    """Return True if ``path`` is located under ``/data``."""
    posix = path.as_posix()
    if posix.startswith("/data/"):
        return True
    data_root = Path("/data")
    return path.parent == data_root or data_root in path.parents


def verify_storage_path(
    db_path: Path,
    notifier: Optional[TelegramNotifier] = None,
    *,
    is_railway: Optional[bool] = None,
) -> None:
    """Verify DB_PATH parent exists, is writable, and is under /data on Railway.

    Never silently falls back to a local path. Alerts via Telegram and raises
    ``SystemExit(1)`` on failure.
    """
    railway = (
        bool(os.environ.get("RAILWAY_ENVIRONMENT", "").strip())
        if is_railway is None
        else bool(is_railway)
    )
    parent = db_path.parent
    errors: list[str] = []

    if railway and not is_under_data_mount(db_path):
        errors.append(
            f"RAILWAY_ENVIRONMENT is set but DB_PATH ({db_path}) is not under /data"
        )

    if not parent.exists() or not parent.is_dir():
        errors.append(f"DB_PATH parent directory does not exist: {parent}")
    else:
        try:
            fd, probe_name = tempfile.mkstemp(prefix=".write_probe_", dir=str(parent))
            os.close(fd)
            Path(probe_name).unlink(missing_ok=True)
        except OSError as exc:
            errors.append(f"DB_PATH parent directory is not writable ({parent}): {exc}")

    if errors:
        msg = "STORAGE CHECK FAILED: " + "; ".join(errors)
        LOGGER.error(msg)
        if notifier is not None and getattr(notifier, "enabled", False):
            notifier.send_error(msg)
        raise SystemExit(1)


def send_telegram_document(
    notifier: TelegramNotifier,
    file_path: Path,
    caption: str = "",
    *,
    timeout_seconds: float = 30.0,
) -> bool:
    """Send a file (e.g. SQLite DB backup) to Telegram as a document."""
    if not getattr(notifier, "enabled", False) or not file_path.exists():
        return False
    token = getattr(notifier, "_token", "")
    chat_id = getattr(notifier, "_chat_id", "")
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendDocument"
    try:
        with file_path.open("rb") as handle:
            resp = requests.post(
                url,
                data={"chat_id": chat_id, "caption": caption[:1024]},
                files={"document": (file_path.name, handle)},
                timeout=timeout_seconds,
            )
            resp.raise_for_status()
        return True
    except Exception as exc:  # noqa: BLE001 - backup failure must not crash Job B
        LOGGER.error("Failed to send Telegram document %s: %s", file_path.name, type(exc).__name__)
        return False


class NoOpNotifier:
    """Dry-run notifier that logs instead of sending Telegram messages."""

    enabled = False

    def send(self, text: str) -> bool:
        LOGGER.info("[DRY-RUN TELEGRAM]\n%s", text)
        return False

    def send_error(self, text: str) -> bool:
        LOGGER.warning("[DRY-RUN TELEGRAM ALERT]\n%s", text)
        return False


class NoOpSheets:
    """Dry-run Sheets client that logs instead of writing to Google Sheets."""

    enabled = False

    def __getattr__(self, name: str) -> Any:
        def _noop(*args: Any, **kwargs: Any) -> None:
            LOGGER.debug("[DRY-RUN SHEETS] %s skipped", name)

        return _noop


def open_dry_run_storage(db_path: Path) -> Storage:
    """Open an in-memory Storage cloned from ``db_path`` (if it exists) for --dry-run."""
    storage = Storage(":memory:")
    if db_path.exists():
        src = sqlite3.connect(str(db_path))
        try:
            src.backup(storage._conn)
        finally:
            src.close()
    return storage


def setup_logging(config: Config, level: int = logging.INFO) -> logging.Logger:
    """Configure standard logging to console and ``data/bot.log`` (if writable)."""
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
        try:
            config.data_dir.mkdir(parents=True, exist_ok=True)
            file_handler = logging.FileHandler(config.log_path, encoding="utf-8")
            file_handler.setFormatter(formatter)
            root.addHandler(file_handler)
        except OSError:
            pass
    return logging.getLogger("reversal_swing_bot")


def bootstrap(
    base_dir: str | Path,
    *,
    verify_storage: bool = False,
    dry_run: bool = False,
) -> tuple[
    Config,
    YFinanceProvider,
    Storage,
    Any,
    Any,
    HolidayCalendar,
]:
    """Load config, secrets, calendar and construct production (or dry-run) dependencies."""
    root = Path(base_dir).resolve()
    load_environment(root)
    config = load_config(root / "config.yaml")
    setup_logging(config)
    provider = YFinanceProvider(timezone=config.timezone)
    real_notifier = TelegramNotifier.from_env()
    db_path = resolve_db_path(config)

    if verify_storage and not dry_run:
        verify_storage_path(db_path, real_notifier)

    if dry_run:
        storage = open_dry_run_storage(db_path)
        notifier: Any = NoOpNotifier()
        sheets: Any = NoOpSheets()
    else:
        storage = Storage(db_path)
        notifier = real_notifier
        sheets = SheetsClient.from_env(config.base_dir)

    calendar = HolidayCalendar.load(config.base_dir / "holidays.yaml")
    return config, provider, storage, notifier, sheets, calendar
