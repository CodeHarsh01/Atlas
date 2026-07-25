from collections import Counter


def calculate_statistics(trades):
    """
    Basic trading statistics.
    Accepts a list of closed trade dicts from the journal.
    """

    closed = [
        trade
        for trade in trades
        if trade.get("status") == "CLOSED"
    ]

    if not closed:
        return {
            "total_trades": 0,
            "wins": 0,
            "losses": 0,
            "win_rate": 0,
            "avg_win": 0,
            "avg_loss": 0,
            "best_trade": None,
            "worst_trade": None,
            "best_sector": None
        }

    wins = [
        trade
        for trade in closed
        if trade["pnl"] > 0
    ]

    losses = [
        trade
        for trade in closed
        if trade["pnl"] <= 0
    ]

    avg_win = round(
        sum(t["pnl"] for t in wins) / len(wins),
        2
    ) if wins else 0

    avg_loss = round(
        sum(t["pnl"] for t in losses) / len(losses),
        2
    ) if losses else 0

    best_trade = max(
        closed,
        key=lambda trade: trade["pnl"]
    )

    worst_trade = min(
        closed,
        key=lambda trade: trade["pnl"]
    )

    sectors = Counter()

    for trade in closed:
        if "sector" in trade:
            sectors[trade["sector"]] += trade["pnl"]

    best_sector = None

    if sectors:
        best_sector = sectors.most_common(1)[0][0]

    return {
        "total_trades": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(
            (len(wins) / len(closed)) * 100,
            2
        ),
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "best_trade": best_trade,
        "worst_trade": worst_trade,
        "best_sector": best_sector
    }
