import math
from datetime import datetime
from zoneinfo import ZoneInfo

from app.positions.storage import (
    load_positions,
    save_position
)

from app.strategy.btst.journal import (
    get_current_capital
)


IST = ZoneInfo("Asia/Kolkata")


STARTING_CAPITAL = 10_000

RISK_PER_TRADE = 0.005
ATR_MULTIPLIER = 1.5
RISK_REWARD = 4.0
MAX_POSITIONS = 3


def get_open_btst_positions():

    positions = load_positions()

    return [

        position

        for position in positions

        if position.get("status") == "OPEN"
        and position.get("mode") == "PAPER"
        and position.get("strategy") == "RELAXED_BTST"

    ]


def get_available_paper_capital():

    current_capital = get_current_capital()

    open_positions = (
        get_open_btst_positions()
    )

    capital_locked = sum(

        float(
            position.get(
                "capital_used",
                0
            )
        )

        for position in open_positions

    )

    available_capital = (
        current_capital
        - capital_locked
    )

    return max(
        0.0,
        available_capital
    )


def calculate_btst_position(
    symbol,
    entry_price,
    atr,
    paper_capital,
    open_positions
):

    if len(open_positions) >= MAX_POSITIONS:

        return None

    if entry_price <= 0:

        return None

    if atr <= 0:

        return None

    if paper_capital <= 0:

        return None

    # ==========================================
    # ACCOUNT RISK
    # ==========================================

    risk_amount = (
        paper_capital
        * RISK_PER_TRADE
    )

    # ==========================================
    # STOP LOSS
    # ==========================================

    stop_distance = (
        atr
        * ATR_MULTIPLIER
    )

    stop_loss = (
        entry_price
        - stop_distance
    )

    if stop_loss <= 0:

        return None

    # ==========================================
    # TARGET
    # ==========================================

    target_distance = (
        stop_distance
        * RISK_REWARD
    )

    target = (
        entry_price
        + target_distance
    )

    # ==========================================
    # POSITION SIZE
    # ==========================================

    quantity = math.floor(

        risk_amount
        / stop_distance

    )

    if quantity < 1:

        return None

    # ==========================================
    # CAPITAL LIMIT
    # ==========================================

    capital_required = (
        entry_price
        * quantity
    )

    if capital_required > paper_capital:

        quantity = math.floor(

            paper_capital
            / entry_price

        )

    if quantity < 1:

        return None

    capital_required = (
        entry_price
        * quantity
    )

    # ==========================================
    # ACTUAL RISK
    # ==========================================

    actual_risk = (
        stop_distance
        * quantity
    )

    expected_profit = (
        target_distance
        * quantity
    )

    # ==========================================
    # ENTRY DATE
    # ==========================================

    now = datetime.now(IST)

    # ==========================================
    # PAPER POSITION
    # ==========================================

    position = {

        "symbol": symbol,

        "status": "OPEN",

        "mode": "PAPER",

        "strategy": "RELAXED_BTST",

        "entry_date":
            now.isoformat(),

        "entry_price": round(
            entry_price,
            2
        ),

        "quantity": quantity,

        "capital_used": round(
            capital_required,
            2
        ),

        "atr": round(
            atr,
            2
        ),

        "atr_multiplier":
            ATR_MULTIPLIER,

        "stop_distance": round(
            stop_distance,
            2
        ),

        "stop_loss": round(
            stop_loss,
            2
        ),

        "target": round(
            target,
            2
        ),

        "risk_amount": round(
            actual_risk,
            2
        ),

        "target_profit": round(
            expected_profit,
            2
        ),

        "risk_reward": "1:4"

    }

    return position


def create_btst_paper_position(
    symbol,
    entry_price,
    atr,
    paper_capital=None
):

    open_positions = (
        get_open_btst_positions()
    )

    already_open = any(

        position.get("symbol") == symbol

        for position in open_positions

    )

    if already_open:

        return None

    # ==========================================
    # USE JOURNAL CAPITAL
    # ==========================================

    available_capital = (
        get_available_paper_capital()
    )

    if paper_capital is None:

        paper_capital = available_capital

    else:

        paper_capital = min(
            float(paper_capital),
            available_capital
        )

    if paper_capital <= 0:

        return None

    # ==========================================
    # CALCULATE POSITION
    # ==========================================

    position = calculate_btst_position(

        symbol=symbol,

        entry_price=entry_price,

        atr=atr,

        paper_capital=paper_capital,

        open_positions=open_positions

    )

    if position is None:

        return None

    # ==========================================
    # SAVE
    # ==========================================

    save_position(
        position
    )

    return position