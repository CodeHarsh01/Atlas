#!/usr/bin/env python3
"""Verify persistent storage on Railway / local volumes and log DB diagnostics."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from bot.config import load_config  # noqa: E402
from bot.runtime import (  # noqa: E402
    load_environment,
    resolve_db_path,
    setup_logging,
    verify_storage_path,
)
from bot.storage import Storage  # noqa: E402
from bot.telegram_notifier import TelegramNotifier  # noqa: E402


def run_check_storage(base_dir: Path = BASE_DIR) -> int:
    """Verify DB_PATH, increment storage_test.txt, and report DB status."""
    load_environment(base_dir)
    config = load_config(base_dir / "config.yaml")
    logger = setup_logging(config)
    notifier = TelegramNotifier.from_env()
    db_path = resolve_db_path(config)

    verify_storage_path(db_path, notifier)

    counter_file = db_path.parent / "storage_test.txt"
    previous = 0
    if counter_file.exists():
        try:
            previous = int(counter_file.read_text(encoding="utf-8").strip() or "0")
        except ValueError:
            previous = 0
    current = previous + 1
    counter_file.write_text(f"{current}\n", encoding="utf-8")

    msg = f"Storage test: run #{current}"
    logger.info(msg)
    notifier.send(msg)

    db_exists = db_path.exists()
    db_size = db_path.stat().st_size if db_exists else 0
    trade_count = 0
    if db_exists:
        storage = Storage(db_path)
        try:
            trade_count = storage.count_trades()
        finally:
            storage.close()

    logger.info(
        "DB_PATH=%s exists=%s size_bytes=%d trades_rows=%d",
        db_path,
        db_exists,
        db_size,
        trade_count,
    )
    return 0


def main() -> int:
    return run_check_storage(BASE_DIR)


if __name__ == "__main__":
    raise SystemExit(main())
