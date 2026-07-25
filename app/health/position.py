def position_health(position, analysis):
    """
    Score the health of an open position.

    Uses the output of analyze_stock() which returns:
        analysis["trend"]["trend"]        e.g. "STRONG BULLISH", "BULLISH", "SIDEWAYS"
        analysis["momentum"]["momentum"]  e.g. "STRONG", "MODERATE", "WEAK"
        analysis["momentum"]["rsi_zone"]  e.g. "HEALTHY", "OVERBOUGHT", "NEUTRAL", "WEAK"
        position["pnl_percent"]
        position["current_price"]
        position["stop_loss"]
    """

    score = 0

    # ==========================
    # Trend (25 pts)
    # ==========================

    trend = analysis["trend"]["trend"]

    if trend == "STRONG BULLISH":
        score += 25
    elif trend == "BULLISH":
        score += 20
    elif trend == "SIDEWAYS":
        score += 10

    # ==========================
    # Momentum (25 pts)
    # ==========================

    momentum = analysis["momentum"]["momentum"]

    if momentum == "STRONG":
        score += 25
    elif momentum == "MODERATE":
        score += 15
    elif momentum == "WEAK":
        score += 5

    # ==========================
    # Profit (10 pts)
    # ==========================

    pnl = position["pnl_percent"]

    if pnl > 10:
        score += 10
    elif pnl > 5:
        score += 8
    elif pnl > 0:
        score += 5

    # ==========================
    # Distance from Stop Loss (20 pts)
    # ==========================

    current_price = position["current_price"]
    stop_loss = position["stop_loss"]

    if current_price > 0:
        distance = (current_price - stop_loss) / current_price * 100
    else:
        distance = 0

    if distance > 5:
        score += 20
    elif distance > 2:
        score += 15
    else:
        score += 5

    # ==========================
    # RSI Zone / Volume proxy (20 pts)
    # ==========================

    rsi_zone = analysis["momentum"]["rsi_zone"]

    if rsi_zone == "HEALTHY":
        score += 20
    elif rsi_zone == "NEUTRAL":
        score += 12
    elif rsi_zone == "OVERBOUGHT":
        score += 8
    else:
        score += 3

    # ==========================
    # Recommendation
    # ==========================

    if score >= 90:
        action = "STRONG HOLD"
    elif score >= 75:
        action = "HOLD"
    elif score >= 60:
        action = "WATCH"
    else:
        action = "EXIT"

    return {
        "health": score,
        "recommendation": action
    }