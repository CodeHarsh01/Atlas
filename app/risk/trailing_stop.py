from app.config.settings import load_settings

settings = load_settings()


def update_trailing_stop(
    highest_price,
    atr,
    current_stop
):
    """
    ATR Trailing Stop
    Only moves upward.
    """

    multiplier = settings["trailing_stop_atr_multiplier"]

    new_stop = round(
        highest_price - (atr * multiplier),
        2
    )

    return max(
        current_stop,
        new_stop
    )