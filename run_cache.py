#!/usr/bin/env python3
"""Job 0: cache daily history (run around cache_time, default 15:00 IST)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from bot.jobs import run_cache  # noqa: E402
from bot.runtime import bootstrap, resolve_cache_dir  # noqa: E402


def main() -> int:
    config, provider, storage, notifier, sheets, calendar = bootstrap(BASE_DIR)
    try:
        result = run_cache(
            config=config,
            storage=storage,
            provider=provider,
            notifier=notifier,
            sheets=sheets,
            calendar=calendar,
            cache_dir=resolve_cache_dir(config),
        )
        logging.getLogger("reversal_swing_bot").info(
            "CACHE result: %s (%s)", result.status, result.message
        )
        return 0 if result.status != "FAILED" else 1
    finally:
        storage.close()


if __name__ == "__main__":
    raise SystemExit(main())
