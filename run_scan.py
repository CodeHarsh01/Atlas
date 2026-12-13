#!/usr/bin/env python3
"""Job A: pre-close provisional-candle scan and paper entries.

Scheduled at market close minus ``pre_close_minutes`` (default 15:20 IST).
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from bot.jobs import run_scan  # noqa: E402
from bot.runtime import bootstrap, resolve_cache_dir  # noqa: E402


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Job A: pre-close scan and paper entry")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate without writing to SQLite, Sheets, or Telegram",
    )
    args = parser.parse_args(argv)

    config, provider, storage, notifier, sheets, calendar = bootstrap(
        BASE_DIR, dry_run=args.dry_run
    )
    try:
        result = run_scan(
            config=config,
            storage=storage,
            provider=provider,
            notifier=notifier,
            sheets=sheets,
            calendar=calendar,
            cache_dir=resolve_cache_dir(config),
        )
        logging.getLogger("reversal_swing_bot").info(
            "SCAN result: %s signals=%s entered=%s",
            result.status,
            result.signals_found,
            result.trades_entered,
        )
        return 0 if result.status != "FAILED" else 1
    finally:
        storage.close()


if __name__ == "__main__":
    raise SystemExit(main())
