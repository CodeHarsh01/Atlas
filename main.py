import sys
import pandas as pd

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
from app.strategy.btst.exit import process_btst_exits
from app.strategy.btst.paper import (
    create_btst_paper_position,
    get_open_btst_positions,
    MAX_POSITIONS
)

from app.health.checker import run_health_check
from app.telegram.notifier import (
    notify_buys,
    notify_summary,
    notify_sells,
    notify_weekly
)

from app.positions.storage import load_positions

from app.indicators import add_all_indicators
from app.market.fetcher import fetch_stock_data

from app.config.settings import (
    load_settings,
    load_watchlist
)

from app.logger.logger import log
from app.logger.error_logger import log_error
from app.scheduler.run_lock import already_ran, mark_run
from datetime import datetime
from zoneinfo import ZoneInfo

from app.scheduler.run_lock import (
    already_ran,
    mark_run,
    current_session
)

from app.scheduler.weekly_lock import (
    weekly_report_sent,
    mark_weekly_report_sent
)

def run_daily():

    log("ATLAS BTST PAPER MODE Started")

    run_health_check()

    settings = load_settings()

    watchlist = load_watchlist()

    # ========================================================
    # STEP 1 : LOAD EXISTING PAPER POSITIONS
    # ========================================================

    positions = load_positions()

    open_positions = [

        position

        for position in positions

        if position.get("status") == "OPEN"
        and position.get("mode") == "PAPER"
        and position.get("strategy") == "RELAXED_BTST"

    ]

    print("\n===== OPEN BTST PAPER POSITIONS =====\n")

    for position in open_positions:

        print(position)

    log(
        f"Open BTST Paper Positions : {len(open_positions)}"
    )

    # ========================================================
    # STEP 2 : MAX POSITION CHECK
    # ========================================================

    if len(open_positions) >= MAX_POSITIONS:

        print(
            f"\nMaximum {MAX_POSITIONS} BTST positions already open."
        )

        log(
            "Maximum BTST paper positions reached."
        )

        return

    # ========================================================
    # STEP 3 : PAPER CAPITAL
    # ========================================================

    # For now we start with ₹10,000 paper capital.
    #
    # Later this will be connected to the paper portfolio
    # balance so that profits/losses compound automatically.

    paper_capital = PAPER_STARTING_CAPITAL

    print(
        f"\nPaper Capital : ₹{paper_capital:,.2f}"
    )

    # ========================================================
    # STEP 4 : MARKET SCAN
    # ========================================================

    btst_candidates = []

    for symbol in watchlist:

        # ----------------------------------------------
        # Ignore stocks already held
        # ----------------------------------------------

        already_open = any(

            position.get("symbol") == symbol

            for position in open_positions

        )

        if already_open:

            continue

        # ----------------------------------------------
        # Fetch data
        # ----------------------------------------------

        data = fetch_stock_data(

            symbol + ".NS",

            settings["default_period"],

            settings["default_interval"]

        )

        if data is None or data.empty:

            log(
                f"Warning: No data fetched for {symbol}"
            )

            continue

        # ----------------------------------------------
        # Indicators
        # ----------------------------------------------

        data = add_all_indicators(data)

        if data is None or data.empty:

            continue

        if len(data) < 20:

            continue

        latest = data.iloc[-1]

        # ----------------------------------------------
        # ATR
        # ----------------------------------------------

        atr = latest.get("ATR")

        if pd.isna(atr) or atr <= 0:

            continue

        # ----------------------------------------------
        # RELAXED BTST SIGNAL
        # ----------------------------------------------

        signal = generate_btst_signal(data)

        if not signal:

            continue

        # ----------------------------------------------
        # Entry
        # ----------------------------------------------

        entry_price = float(
            latest["Close"]
        )

        btst_candidates.append({

            "symbol": symbol,

            "entry_price": entry_price,

            "atr": float(atr)

        })

    log(
        f"BTST Signals Found : {len(btst_candidates)}"
    )

    # ========================================================
    # STEP 5 : CREATE PAPER POSITIONS
    # ========================================================

    if not btst_candidates:

        print(
            "\nNo Relaxed BTST signals found."
        )

        return

    print(
        "\n===== RELAXED BTST PAPER SIGNALS =====\n"
    )

    positions_to_add = []

    available_slots = (
        MAX_POSITIONS
        - len(open_positions)
    )

    for candidate in btst_candidates:

        if len(positions_to_add) >= available_slots:

            break

        paper_position = calculate_btst_position(

            symbol=candidate["symbol"],

            entry_price=candidate["entry_price"],

            atr=candidate["atr"],

            paper_capital=paper_capital,

            open_positions=open_positions
            + positions_to_add

        )

        if paper_position is None:

            continue

        positions_to_add.append(
            paper_position
        )

        print(
            f"\nPAPER BUY : {candidate['symbol']}"
        )

        print(
            f"Entry     : ₹{paper_position['entry_price']}"
        )

        print(
            f"Quantity  : {paper_position['quantity']}"
        )

        print(
            f"ATR       : ₹{paper_position['atr']}"
        )

        print(
            f"SL        : ₹{paper_position['stop_loss']}"
        )

        print(
            f"Target    : ₹{paper_position['target']}"
        )

        print(
            f"Risk      : ₹{paper_position['risk_amount']}"
        )

        print(
            f"Target P&L: ₹{paper_position['target_profit']}"
        )

        print(
            "RR        : 1:4"
        )

        print(
            "Mode      : PAPER"
        )

    # ========================================================
    # STEP 6 : PAPER POSITION OUTPUT
    # ========================================================

    if not positions_to_add:

        print(
            "\nNo valid paper positions created."
        )

        return

    print(
        "\n===== PAPER POSITIONS CREATED =====\n"
    )

    for position in positions_to_add:

        print(position)

    # ========================================================
    # IMPORTANT
    # ========================================================
    #
    # We DO NOT call:
    #
    # add_position()
    #
    # because that belongs to the old real/Swing
    # position system.
    #
    # The next step will create a dedicated BTST
    # paper storage function.
    #
    # ========================================================

    log(
        f"Paper BTST Positions Created : "
        f"{len(positions_to_add)}"
    )

    log(

        f"New BUY Signals : {len(portfolio)}"

    )

    # ==========================================
    # STEP 7 : Auto Add Positions
    # ==========================================

    if portfolio:

        print("\n===== BUY RECOMMENDATIONS =====\n")

        for position in portfolio:

            print(position)

            if settings["auto_add_positions"]:

                if add_position(position):

                    print(f"Added Position : {position['symbol']}")

        notify_buys(portfolio)

    else:

        print("\nNo new BUY opportunities.")

    # ==========================================
    # STEP 8 : Daily Summary
    # ==========================================

    updated_positions = load_positions()

    open_positions = [
        p for p in updated_positions
        if p["status"] == "OPEN"
    ]

    notify_summary(open_positions)

# ==========================================
# STEP 9 : Weekly Report
# ==========================================

now = datetime.now(ZoneInfo("Asia/Kolkata"))

if (
    now.weekday() == 4            # Friday
    and current_session() == "afternoon"
    and not weekly_report_sent()
):

    notify_weekly()

    mark_weekly_report_sent()

log("Telegram Notifications Sent")
log("ATLAS Finished Successfully")

if __name__ == "__main__":

    try:

        if not should_run():

            print(
                "Outside trading window. Exiting..."
            )

        elif already_ran():

            print(
                "ATLAS already executed for this session."
            )

        else:

            print(
                "BTST trading window detected."
            )

            run_daily()

            mark_run()

    except Exception as error:

        log_error(error)

        raise 