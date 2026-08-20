import pandas as pd


def generate_btst_signal(data):

    if data is None or data.empty:
        return False

    if len(data) < 20:
        return False

    current = data.iloc[-1]
    previous = data.iloc[-2]

    # Previous candle RED
    previous_red = previous["Close"] < previous["Open"]

    # Current candle GREEN
    current_green = current["Close"] > current["Open"]

    # EMA 20 trend filter
    ema20 = data["Close"].ewm(span=20, adjust=False).mean().iloc[-1]
    trend_up = current["Close"] > ema20

    # Strong close
    strong_close = current["Close"] > previous["Open"]

    # Relaxed volume filter
    volume_average = data["Volume"].rolling(20).mean().iloc[-1]

    volume_ok = (
        not pd.isna(volume_average)
        and current["Volume"] > volume_average
    )

    # RSI 14
    delta = data["Close"].diff()

    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = gain.rolling(14).mean()
    avg_loss = loss.rolling(14).mean()

    rs = avg_gain / avg_loss.replace(0, pd.NA)

    rsi = 100 - (100 / (1 + rs))

    current_rsi = rsi.iloc[-1]

    rsi_ok = (
        not pd.isna(current_rsi)
        and 40 < current_rsi < 70
    )

    return (
        previous_red
        and current_green
        and trend_up
        and strong_close
        and volume_ok
        and rsi_ok
    )