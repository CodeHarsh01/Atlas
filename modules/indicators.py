"""
ATLAS V2 - Technical Indicators Module
Provides mathematically rigorous, rolling-window calculations without look-ahead bias.
Computes EMA, RSI (Wilder's), ATR, 20-day Average Volume, and Previous 20-day Highest High.
"""

from typing import Optional
import numpy as np
import pandas as pd


class TechnicalIndicators:
    """Calculates swing trading indicators with strict avoidance of look-ahead bias."""

    @staticmethod
    def calculate_ema(series: pd.Series, span: int) -> pd.Series:
        """
        Calculates Exponential Moving Average (EMA).
        Uses adjust=False to match standard market charting behavior.
        """
        if series is None or len(series) < span:
            return pd.Series(np.nan, index=series.index if series is not None else None)
        return series.ewm(span=span, adjust=False).mean()

    @staticmethod
    def calculate_rsi(series: pd.Series, period: int = 14) -> pd.Series:
        """
        Calculates Relative Strength Index (RSI) using Wilder's exponential smoothing method.
        Avoids future leakage.
        """
        if series is None or len(series) <= period:
            return pd.Series(np.nan, index=series.index if series is not None else None)

        delta = series.diff()
        gain = delta.clip(lower=0.0)
        loss = -delta.clip(upper=0.0)

        # Wilder's smoothing (alpha = 1 / period)
        avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
        avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()

        rs = avg_gain / avg_loss.replace(0.0, np.nan)
        rsi = 100.0 - (100.0 / (1.0 + rs))

        # Handle zero loss edge cases
        rsi = rsi.where(avg_loss != 0.0, 100.0)
        # Handle zero gain edge cases
        rsi = rsi.where(avg_gain != 0.0, 0.0)
        # First 'period' rows should be NaN
        rsi.iloc[:period] = np.nan

        return rsi

    @staticmethod
    def calculate_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
        """
        Calculates Average True Range (ATR) using Wilder's smoothing.
        df must contain 'High', 'Low', 'Close'.
        """
        if df is None or len(df) <= period:
            return pd.Series(np.nan, index=df.index if df is not None else None)

        high = df["High"]
        low = df["Low"]
        prev_close = df["Close"].shift(1)

        tr1 = high - low
        tr2 = (high - prev_close).abs()
        tr3 = (low - prev_close).abs()

        true_range = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)

        # Wilder's smoothed ATR
        atr = true_range.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
        atr.iloc[:period] = np.nan
        return atr

    @staticmethod
    def calculate_volume_sma(series: pd.Series, window: int = 20) -> pd.Series:
        """Calculates simple rolling moving average of volume."""
        if series is None or len(series) < window:
            return pd.Series(np.nan, index=series.index if series is not None else None)
        return series.rolling(window=window, min_periods=window).mean()

    @staticmethod
    def calculate_prev_highest_high(series: pd.Series, window: int = 20) -> pd.Series:
        """
        Calculates highest high over the preceding 'window' sessions.
        CRITICAL: Shifts by 1 to exclude the current trading day's high!
        """
        if series is None or len(series) <= window:
            return pd.Series(np.nan, index=series.index if series is not None else None)
        return series.shift(1).rolling(window=window, min_periods=window).max()

    @staticmethod
    def calculate_daily_return(series: pd.Series) -> pd.Series:
        """Calculates daily percentage return."""
        return series.pct_change() * 100.0

    @classmethod
    def add_all_indicators(
        cls,
        df: pd.DataFrame,
        ema_fast: int = 50,
        ema_slow: int = 200,
        rsi_period: int = 14,
        atr_period: int = 14,
        vol_window: int = 20,
        breakout_window: int = 20
    ) -> pd.DataFrame:
        """
        Adds all required technical indicators as new columns to the DataFrame.
        Returns a copy of the DataFrame with indicators.
        """
        if df is None or df.empty:
            return pd.DataFrame()

        df_out = df.copy()
        df_out[f"EMA_{ema_fast}"] = cls.calculate_ema(df_out["Close"], ema_fast)
        df_out[f"EMA_{ema_slow}"] = cls.calculate_ema(df_out["Close"], ema_slow)
        df_out[f"RSI_{rsi_period}"] = cls.calculate_rsi(df_out["Close"], rsi_period)
        df_out[f"ATR_{atr_period}"] = cls.calculate_atr(df_out, atr_period)
        df_out[f"VOL_SMA_{vol_window}"] = cls.calculate_volume_sma(df_out["Volume"], vol_window)
        df_out[f"PREV_HIGH_{breakout_window}"] = cls.calculate_prev_highest_high(df_out["High"], breakout_window)
        df_out["DAILY_RET_PCT"] = cls.calculate_daily_return(df_out["Close"])

        return df_out
