#!/usr/bin/env python3
"""Print the live feed for every configured symbol.

Use this beside TradingView before trusting the yfinance feed:

    python check_feed.py

Shows last price, last 1-minute bar timestamp, delay in seconds and STALE flag.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR.parent) not in sys.path:
    sys.path.insert(0, str(BASE_DIR.parent))

from reversal_swing_bot.bot.config import load_config  # noqa: E402
from reversal_swing_bot.bot.market_hours import local_now  # noqa: E402
from reversal_swing_bot.bot.providers import YFinanceProvider  # noqa: E402
from reversal_swing_bot.bot.runtime import load_environment, setup_logging  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check yfinance feed freshness")
    parser.add_argument(
        "--config",
        default=str(BASE_DIR / "config.yaml"),
        help="path to config.yaml",
    )
    parser.add_argument(
        "--symbols",
        default="",
        help="optional comma-separated subset, e.g. RELIANCE.NS,TCS.NS",
    )
    args = parser.parse_args(argv)

    load_environment(BASE_DIR)
    config = load_config(args.config)
    setup_logging(config)
    provider = YFinanceProvider(timezone=config.timezone)
    symbols = (
        [s.strip() for s in args.symbols.split(",") if s.strip()]
        if args.symbols
        else list(config.symbols)
    )
    now = local_now(None, config.timezone)
    quotes = provider.get_live_quotes(symbols)
    history = {}
    try:
        history = provider.get_history(symbols, include_today=False)
    except Exception:  # noqa: BLE001 - feed check should still print quotes
        history = {}

    print(f"Feed check at {now.isoformat()} ({config.timezone})")
    print(
        f"{'SYMBOL':<18} {'LAST':>10} {'BAR TIME':<27} {'DELAY(s)':>9} "
        f"{'HIST LAST':<12} FLAG"
    )
    for symbol in symbols:
        quote = quotes.get(symbol)
        hist = history.get(symbol)
        hist_last = (
            hist.index[-1].date().isoformat() if hist is not None and len(hist) else "n/a"
        )
        if quote is None or not quote.has_data:
            print(
                f"{symbol:<18} {'n/a':>10} {'n/a':<27} {'n/a':>9} "
                f"{hist_last:<12} STALE (no data)"
            )
            continue
        age = quote.staleness_seconds(now, config.timezone)
        stale = age is None or age > config.max_quote_age_seconds
        age_text = f"{age:.1f}" if age is not None else "n/a"
        bar_time = (
            quote.timestamp.isoformat() if quote.timestamp is not None else "n/a"
        )
        print(
            f"{symbol:<18} {float(quote.last_price or 0):>10.2f} {bar_time:<27} "
            f"{age_text:>9} {hist_last:<12} {'STALE' if stale else 'OK'}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
