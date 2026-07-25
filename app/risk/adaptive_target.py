def update_target(
    current_target,
    current_price,
    atr,
    score
):
    """
    Adaptive target extension.

    Extends target only when
    trend remains strong.
    """

    # Don't extend weak trades
    if score < 85:
        return current_target

    # Price hasn't reached target
    if current_price < current_target:
        return current_target

    # Extend target
    return round(
        current_target + (atr * 2),
        2
    )