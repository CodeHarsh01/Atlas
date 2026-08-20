import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo


IST = ZoneInfo("Asia/Kolkata")

STARTING_CAPITAL = 10_000.0

DATA_DIR = "data"
JOURNAL_FILE = os.path.join(
    DATA_DIR,
    "btst_experiment.json"
)


def _default_experiment():

    return {
        "experiment_name": "BTST_PAPER_10000",
        "starting_capital": STARTING_CAPITAL,
        "current_capital": STARTING_CAPITAL,
        "trades": [],
        "equity_curve": [
            {
                "timestamp": datetime.now(IST).isoformat(),
                "equity": STARTING_CAPITAL
            }
        ]
    }


def _ensure_directory():

    os.makedirs(DATA_DIR, exist_ok=True)


def _load_experiment():

    _ensure_directory()

    if not os.path.exists(JOURNAL_FILE):

        experiment = _default_experiment()

        _save_experiment(experiment)

        return experiment

    try:

        with open(
            JOURNAL_FILE,
            "r",
            encoding="utf-8"
        ) as file:

            return json.load(file)

    except (
        json.JSONDecodeError,
        OSError
    ):

        experiment = _default_experiment()

        _save_experiment(experiment)

        return experiment


def _save_experiment(experiment):

    _ensure_directory()

    temp_file = JOURNAL_FILE + ".tmp"

    with open(
        temp_file,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            experiment,
            file,
            indent=4,
            ensure_ascii=False
        )

    os.replace(
        temp_file,
        JOURNAL_FILE
    )


def initialize_experiment():

    return _load_experiment()


def reset_experiment():

    """
    Starts a completely NEW ₹10,000 experiment.

    IMPORTANT:
    This only resets the BTST statistics/journal.
    Existing old positions/history are NOT deleted.
    """

    experiment = _default_experiment()

    _save_experiment(experiment)

    print("\n" + "=" * 60)
    print("NEW BTST PAPER-TRADING EXPERIMENT")
    print("=" * 60)
    print(
        f"Starting Capital : ₹{STARTING_CAPITAL:,.2f}"
    )
    print("Trade Count      : 0")
    print("=" * 60)

    return experiment


def get_current_capital():

    experiment = _load_experiment()

    return float(
        experiment.get(
            "current_capital",
            STARTING_CAPITAL
        )
    )


def record_trade(
    symbol,
    entry_date,
    exit_date,
    entry_price,
    exit_price,
    quantity,
    pnl,
    pnl_percent,
    exit_reason,
    capital_used=0,
    setup="RELAXED_BTST"
):

    experiment = _load_experiment()

    current_capital = float(
        experiment["current_capital"]
    )

    new_capital = (
        current_capital
        + float(pnl)
    )

    trade_number = (
        len(experiment["trades"])
        + 1
    )

    result = (
        "WIN"
        if pnl > 0
        else "LOSS"
        if pnl < 0
        else "BREAKEVEN"
    )

    trade = {

        "trade_no": trade_number,

        "symbol": symbol,

        "strategy": setup,

        "entry_date": entry_date,

        "exit_date": exit_date,

        "entry_price": round(
            float(entry_price),
            2
        ),

        "exit_price": round(
            float(exit_price),
            2
        ),

        "quantity": int(quantity),

        "capital_used": round(
            float(capital_used),
            2
        ),

        "pnl": round(
            float(pnl),
            2
        ),

        "pnl_percent": round(
            float(pnl_percent),
            2
        ),

        "result": result,

        "exit_reason": exit_reason,

        "closed_at": datetime.now(
            IST
        ).isoformat()

    }

    experiment["trades"].append(
        trade
    )

    experiment["current_capital"] = round(
        new_capital,
        2
    )

    experiment["equity_curve"].append({

        "timestamp": datetime.now(
            IST
        ).isoformat(),

        "equity": round(
            new_capital,
            2
        )

    })

    _save_experiment(
        experiment
    )

    return trade


def get_statistics():

    experiment = _load_experiment()

    trades = experiment.get(
        "trades",
        []
    )

    total_trades = len(trades)

    winning_trades = sum(
        1
        for trade in trades
        if trade["pnl"] > 0
    )

    losing_trades = sum(
        1
        for trade in trades
        if trade["pnl"] < 0
    )

    breakeven_trades = sum(
        1
        for trade in trades
        if trade["pnl"] == 0
    )

    gross_profit = sum(

        trade["pnl"]

        for trade in trades

        if trade["pnl"] > 0

    )

    gross_loss = abs(
        sum(

            trade["pnl"]

            for trade in trades

            if trade["pnl"] < 0

        )
    )

    total_pnl = sum(
        trade["pnl"]
        for trade in trades
    )

    if total_trades > 0:

        win_rate = (
            winning_trades
            / total_trades
        ) * 100

    else:

        win_rate = 0.0

    if gross_loss > 0:

        profit_factor = (
            gross_profit
            / gross_loss
        )

    elif gross_profit > 0:

        profit_factor = float("inf")

    else:

        profit_factor = 0.0

    # ======================================================
    # MAX DRAWDOWN
    # ======================================================

    equity_curve = [

        float(point["equity"])

        for point in experiment.get(
            "equity_curve",
            []
        )

    ]

    peak = (
        equity_curve[0]
        if equity_curve
        else STARTING_CAPITAL
    )

    max_drawdown = 0.0

    max_drawdown_percent = 0.0

    for equity in equity_curve:

        if equity > peak:

            peak = equity

        drawdown = (
            peak - equity
        )

        if drawdown > max_drawdown:

            max_drawdown = drawdown

            if peak > 0:

                max_drawdown_percent = (
                    drawdown / peak
                ) * 100

    return {

        "starting_capital":
            STARTING_CAPITAL,

        "current_capital":
            float(
                experiment[
                    "current_capital"
                ]
            ),

        "total_pnl":
            round(
                total_pnl,
                2
            ),

        "total_trades":
            total_trades,

        "winning_trades":
            winning_trades,

        "losing_trades":
            losing_trades,

        "breakeven_trades":
            breakeven_trades,

        "win_rate":
            round(
                win_rate,
                2
            ),

        "gross_profit":
            round(
                gross_profit,
                2
            ),

        "gross_loss":
            round(
                gross_loss,
                2
            ),

        "profit_factor":
            profit_factor,

        "max_drawdown":
            round(
                max_drawdown,
                2
            ),

        "max_drawdown_percent":
            round(
                max_drawdown_percent,
                2
            )

    }


def print_statistics():

    stats = get_statistics()

    profit_factor = (
        "∞"
        if stats["profit_factor"] == float("inf")
        else f"{stats['profit_factor']:.2f}"
    )

    print("\n")
    print("=" * 60)
    print("BTST PAPER-TRADING STATISTICS")
    print("=" * 60)

    print(
        f"Starting Capital : "
        f"₹{stats['starting_capital']:,.2f}"
    )

    print(
        f"Current Capital  : "
        f"₹{stats['current_capital']:,.2f}"
    )

    print(
        f"Total P&L        : "
        f"₹{stats['total_pnl']:,.2f}"
    )

    print(
        f"Number of Trades : "
        f"{stats['total_trades']}"
    )

    print(
        f"Winning Trades   : "
        f"{stats['winning_trades']}"
    )

    print(
        f"Losing Trades    : "
        f"{stats['losing_trades']}"
    )

    print(
        f"Win Rate         : "
        f"{stats['win_rate']:.2f}%"
    )

    print(
        f"Gross Profit     : "
        f"₹{stats['gross_profit']:,.2f}"
    )

    print(
        f"Gross Loss       : "
        f"₹{stats['gross_loss']:,.2f}"
    )

    print(
        f"Profit Factor    : "
        f"{profit_factor}"
    )

    print(
        f"Max Drawdown     : "
        f"₹{stats['max_drawdown']:,.2f}"
    )

    print(
        f"Max Drawdown %   : "
        f"{stats['max_drawdown_percent']:.2f}%"
    )

    print("=" * 60)


def print_trade_journal():

    experiment = _load_experiment()

    trades = experiment.get(
        "trades",
        []
    )

    if not trades:

        print(
            "\nBTST Trade Journal: No trades yet."
        )

        return

    print("\n")
    print("=" * 110)
    print("BTST TRADE JOURNAL")
    print("=" * 110)

    for trade in trades:

        print(

            f"#{trade['trade_no']} | "

            f"{trade['symbol']} | "

            f"Entry ₹{trade['entry_price']:.2f} | "

            f"Exit ₹{trade['exit_price']:.2f} | "

            f"Qty {trade['quantity']} | "

            f"P&L ₹{trade['pnl']:.2f} | "

            f"{trade['result']} | "

            f"{trade['exit_reason']}"

        )

    print("=" * 110)