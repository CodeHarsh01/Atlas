from datetime import datetime


def review_trade(trade):
    """
    Reviews a completed trade.
    """

    review = {}

    # ==========================
    # Entry Quality
    # ==========================

    if trade["pnl_percent"] >= 10:

        review["entry_quality"] = "EXCELLENT"

    elif trade["pnl_percent"] >= 5:

        review["entry_quality"] = "GOOD"

    elif trade["pnl_percent"] >= 0:

        review["entry_quality"] = "AVERAGE"

    else:

        review["entry_quality"] = "POOR"

    # ==========================
    # Exit Quality
    # ==========================

    reason = trade["exit_reason"]

    if reason == "TRAILING_STOP":

        review["exit_quality"] = "EXCELLENT"

    elif reason == "SELL_SIGNAL":

        review["exit_quality"] = "GOOD"

    elif reason == "TIME_STOP":

        review["exit_quality"] = "NEUTRAL"

    elif reason == "STOP_LOSS":

        review["exit_quality"] = "RISK CONTROL"

    else:

        review["exit_quality"] = "UNKNOWN"

    # ==========================
    # Holding Period
    # ==========================

    buy = datetime.strptime(
        trade["buy_date"],
        "%Y-%m-%d"
    )

    sell = datetime.strptime(
        trade["sell_date"],
        "%Y-%m-%d"
    )

    days = (sell - buy).days

    review["holding_days"] = days

    if days < 3:

        review["holding_quality"] = "TOO SHORT"

    elif days <= 15:

        review["holding_quality"] = "OPTIMAL"

    elif days <= 30:

        review["holding_quality"] = "GOOD"

    else:

        review["holding_quality"] = "LONG TERM"

    # ==========================
    # Overall Rating
    # ==========================

    rating = 5

    if review["entry_quality"] == "EXCELLENT":
        rating += 2

    elif review["entry_quality"] == "GOOD":
        rating += 1

    if review["exit_quality"] == "EXCELLENT":
        rating += 2

    elif review["exit_quality"] == "GOOD":
        rating += 1

    if review["holding_quality"] == "OPTIMAL":
        rating += 1

    review["rating"] = min(rating, 10)

    return review