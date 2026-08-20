from datetime import datetime
from zoneinfo import ZoneInfo

from app.positions.storage import (
    load_positions,
    update_position
)

from app.strategy.btst.journal import (
    record_trade
)


IST = ZoneInfo("Asia/Kolkata")


def process_btst_exits(fetch_stock_data):

    positions = load_positions()

    open_positions = [

        position

        for position in positions

        if (
            position.get("status") == "OPEN"
            and position.get("mode") == "PAPER"
            and position.get("strategy") == "RELAXED_BTST"
        )

    ]

    closed_positions = []

    for position in open_positions:

        symbol = position["symbol"]

        # ==================================================
        # ENTRY DATE CHECK
        # ==================================================

        entry_date = position.get(
            "entry_date"
        )

        if not entry_date:

            continue

        try:

            entry_day = datetime.fromisoformat(
                entry_date
            ).date()

        except (
            ValueError,
            TypeError
        ):

            continue

        today = datetime.now(
            IST
        ).date()

        # ==================================================
        # NEVER EXIT SAME DAY
        # ==================================================

        if today <= entry_day:

            continue

        # ==================================================
        # POSITION DATA
        # ==================================================

        entry_price = float(
            position["entry_price"]
        )

        quantity = int(
            position["quantity"]
        )

        stop_loss = float(
            position["stop_loss"]
        )

        target = float(
            position["target"]
        )

        # ==================================================
        # FETCH NEXT DAY DATA
        # ==================================================

        data = fetch_stock_data(

            symbol + ".NS",

            "5d",

            "1d"

        )

        if data is None or data.empty:

            continue

        # ==================================================
        # FIRST CANDLE AFTER ENTRY
        # ==================================================

        exit_candle = None

        for index, candle in data.iterrows():

            try:

                candle_date = index.date()

            except AttributeError:

                continue

            if candle_date > entry_day:

                exit_candle = candle

                break

        if exit_candle is None:

            continue

        # ==================================================
        # OHLC
        # ==================================================

        day_open = float(
            exit_candle["Open"]
        )

        day_high = float(
            exit_candle["High"]
        )

        day_low = float(
            exit_candle["Low"]
        )

        day_close = float(
            exit_candle["Close"]
        )

        # ==================================================
        # EXIT LOGIC
        # ==================================================

        exit_reason = None
        exit_price = None

        # Gap-down
        if day_open <= stop_loss:

            exit_reason = "SL_GAP_OPEN"

            exit_price = day_open

        # Gap-up
        elif day_open >= target:

            exit_reason = "TARGET_GAP_OPEN"

            exit_price = day_open

        # Intraday SL
        elif day_low <= stop_loss:

            exit_reason = "STOP_LOSS"

            exit_price = stop_loss

        # Intraday target
        elif day_high >= target:

            exit_reason = "TARGET"

            exit_price = target

        # Next-day close
        else:

            exit_reason = "NEXT_DAY_CLOSE"

            exit_price = day_close

        # ==================================================
        # P&L
        # ==================================================

        pnl = (
            exit_price
            - entry_price
        ) * quantity

        pnl_percent = (

            (
                exit_price
                - entry_price
            )
            / entry_price

        ) * 100

        # ==================================================
        # UPDATE POSITION
        # ==================================================

        update_position(

            symbol,

            {

                "status": "CLOSED",

                "exit_price": round(
                    exit_price,
                    2
                ),

                "exit_reason":
                    exit_reason,

                "pnl": round(
                    pnl,
                    2
                ),

                "pnl_percent": round(
                    pnl_percent,
                    2
                ),

                "exit_date":
                    str(today),

                "closed_at":
                    datetime.now(
                        IST
                    ).isoformat()

            }

        )

        # ==================================================
        # STEP 8 — TRADE JOURNAL
        # ==================================================

        record_trade(

            symbol=symbol,

            entry_date=entry_date,

            exit_date=str(today),

            entry_price=entry_price,

            exit_price=exit_price,

            quantity=quantity,

            pnl=pnl,

            pnl_percent=pnl_percent,

            exit_reason=exit_reason,

            capital_used=float(
                position.get(
                    "capital_used",
                    0
                )
            )

        )

        # ==================================================
        # CLOSED POSITION RESULT
        # ==================================================

        closed_positions.append({

            "symbol": symbol,

            "entry_price": round(
                entry_price,
                2
            ),

            "exit_price": round(
                exit_price,
                2
            ),

            "quantity": quantity,

            "pnl": round(
                pnl,
                2
            ),

            "pnl_percent": round(
                pnl_percent,
                2
            ),

            "exit_reason":
                exit_reason

        })

    return closed_positions