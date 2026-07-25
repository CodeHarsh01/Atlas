def portfolio_health(positions):

    if not positions:

        return {

            "health": 100,

            "risk": "LOW",

            "recommendation": "NO POSITIONS"

        }

    total = len(positions)

    profitable = 0

    losing = 0

    risk_score = 0

    invested = 0

    for position in positions:

        invested += position["capital"]

        if position["pnl"] >= 0:

            profitable += 1

        else:

            losing += 1

        # Distance from Stop Loss

        distance = (

            position["current_price"]

            - position["stop_loss"]

        ) / position["current_price"] * 100

        if distance < 2:

            risk_score += 25

        elif distance < 5:

            risk_score += 15

        else:

            risk_score += 5

    avg_risk = risk_score / total

    health = round(

        (profitable / total) * 70

        +

        (100 - avg_risk) * 0.30,

        2

    )

    if health >= 85:

        recommendation = "PORTFOLIO STRONG"

    elif health >= 70:

        recommendation = "NORMAL"

    elif health >= 50:

        recommendation = "DEFENSIVE"

    else:

        recommendation = "REDUCE RISK"

    return {

        "health": health,

        "positions": total,

        "profitable": profitable,

        "losing": losing,

        "capital": invested,

        "recommendation": recommendation

    }