#!/usr/bin/env python3
"""Job A: pre-close provisional-candle scan and paper entries.

Scheduled at market close minus ``pre_close_minutes`` (default 15:20 IST).
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR.parent) not in sys.path:
    sys.path.insert(0, str(BASE_DIR.parent))

from reversal_swing_bot.bot.jobs import run_scan  # noqa: E402
from reversal_swing_bot.bot.runtime import bootstrap, resolve_cache_dir  # noqa: E402


def main() -> int:
    config, provider, storage, notifier, sheets, calendar = bootstrap(BASE_DIR)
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
