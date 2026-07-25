from app.portfolio.summary import create_summary
from app.portfolio.redistribution import redistribute_capital
from app.portfolio.optimizer import optimize_portfolio
from app.config.settings import load_settings
from app.portfolio.allocator import allocate_capital
from app.portfolio.position_size import calculate_position_size
from app.risk.atr_stop import calculate_atr_stop
from app.risk.atr_target import calculate_atr_target

config = load_settings()
MAX_POSITIONS = config["max_open_positions"]


def build_portfolio(stocks, capital):
    """
    Build final portfolio from analyzed stocks.
    """

    # ==========================
    # Step 1 : Filter Tradable Stocks
    # ==========================

    tradable = [
        stock
        for stock in stocks
        if stock["decision"]["tradable"]
    ]

    if not tradable:
        return []

    # ==========================
    # Step 2 : Highest Score First
    # ==========================

    tradable.sort(
        key=lambda stock: stock["decision"]["score"],
        reverse=True
    )

    # ==========================
    # Step 3 : Maximum Positions
    # ==========================

    optimized = optimize_portfolio(
        tradable,
        capital,
        config
    )

    selected = optimized["selected_stocks"]
    investable = optimized["investable_capital"]

    # ==========================
    # Step 4 : Dynamic Allocation
    # ==========================

    allocated_stocks = allocate_capital(
        selected,
        investable
    )

    allocated_stocks = redistribute_capital(
        allocated_stocks,
        investable
    )

    # ==========================
    # Step 5 : Position Size + ATR Stop
    # ==========================

    portfolio = []

    for stock in allocated_stocks:

        # ATR Stop Loss
        stop_loss = calculate_atr_stop(
            stock["price"],
            stock["atr"]
        )
        risk = round(
            stock["price"] - stop_loss,
            2
        )
        # ATR Target 
        target = calculate_atr_target(

            stock["price"],

            stock["atr"]

        )
        reward = round(

            target - stock["price"],

            2

        )
        rr = round(

            reward / risk,

            2

        ) if risk > 0 else 0.0

        position = calculate_position_size(
            stock["allocation"],
            stock["price"]
        )

        if position is None:
            continue

        portfolio.append({

        "symbol": stock["symbol"],

        "price": stock["price"],

        "score": stock["decision"]["score"],

        "signal": stock["decision"]["signal"],

        "allocation": round(stock["allocation"],2),

        "quantity": position["quantity"],

        "capital_used": position["capital_used"],

        "remaining": position["remaining"],

        "atr": stock["atr"],

        "stop_loss": stop_loss,

        "risk_per_share": risk,

        "target": target,

        "reward_per_share": reward,

        "rr": rr

    })

    # ==========================
    # Step 6 : Portfolio Summary
    # ==========================

    summary = create_summary(
        portfolio,
        capital,
        optimized
    )

    print("\n📊 Portfolio Summary:")
    print(f"   Capital: ₹{summary['capital']}")
    print(f"   Invested: ₹{summary['invested']}")
    print(f"   Cash Reserved: ₹{summary['cash_reserved']}")
    print(f"   Positions: {summary['position_count']}")

    return portfolio