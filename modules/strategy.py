"""
ATLAS V2 - Trend + Breakout Trading Strategy Module (Google Sheets Architecture)
Scans Nifty 50 stocks for high-probability swing setups based on trend filters,
volume expansion, momentum range, and multi-week price breakout.
Persists generated signals to Google Sheets 'Daily Signals' worksheet.
"""

import logging
from typing import Dict, List, Optional, Any, Tuple
import pandas as pd

from config.settings import CONFIG, TradingConfig
from config.nifty50_stocks import get_nifty50_tickers, INDEX_TICKER, get_stock_info
from modules.indicators import TechnicalIndicators
from modules.google_sheets import GoogleSheetsStorage

logger = logging.getLogger("ATLAS.STRATEGY")


class TrendBreakoutStrategy:
    """
    Implements ATLAS V2 Swing Trading Rules:
    1. Market Filter: Nifty 50 index Close > EMA 50
    2. Stock Close > EMA 50
    3. EMA 50 > EMA 200 (Golden / Uptrend confirmation)
    4. RSI (14) between 50 and 70 (Healthy momentum, not overbought)
    5. Close > Previous 20-day Highest High (excluding today)
    6. Volume > 1.5 * 20-day Average Volume (Breakout volume expansion)
    """

    def __init__(self, config: Optional[TradingConfig] = None, storage: Optional[GoogleSheetsStorage] = None):
        self.config = config or CONFIG
        self.storage = storage or GoogleSheetsStorage()

    def check_market_filter(self, date: Optional[str] = None) -> Tuple[bool, Dict[str, Any]]:
        """Evaluates whether the broader market (Nifty 50 Index) is in an uptrend."""
        nifty_df = self.storage.get_market_data(INDEX_TICKER)
        if nifty_df.empty or len(nifty_df) < self.config.ema_fast:
            logger.warning("Insufficient Nifty 50 index data for market filter.")
            return False, {"reason": "Insufficient index data", "index_close": 0.0, "index_ema50": 0.0}

        nifty_df = TechnicalIndicators.add_all_indicators(
            nifty_df,
            ema_fast=self.config.ema_fast,
            ema_slow=self.config.ema_slow,
            rsi_period=self.config.rsi_period,
            atr_period=self.config.atr_period,
            vol_window=self.config.volume_ma_period,
            breakout_window=self.config.breakout_period
        )

        if date and date != "N/A":
            date_indices = nifty_df.index.strftime("%Y-%m-%d")
            if date not in date_indices:
                sub = nifty_df[date_indices <= date]
                if sub.empty:
                    return False, {"reason": "No index data on or before specified date"}
                latest = sub.iloc[-1]
                eval_date = sub.index[-1].strftime("%Y-%m-%d")
            else:
                latest = nifty_df.loc[date]
                eval_date = date
        else:
            latest = nifty_df.iloc[-1]
            eval_date = nifty_df.index[-1].strftime("%Y-%m-%d")

        close_price = float(latest["Close"])
        ema50 = float(latest[f"EMA_{self.config.ema_fast}"])
        is_bullish = close_price > ema50

        details = {
            "date": eval_date,
            "index_close": round(close_price, 2),
            "index_ema50": round(ema50, 2),
            "is_bullish": is_bullish,
            "reason": f"Nifty 50 ({close_price:.1f}) {'above' if is_bullish else 'below'} EMA50 ({ema50:.1f})"
        }
        return is_bullish, details

    def evaluate_stock_signal(
        self,
        symbol: str,
        df: pd.DataFrame,
        market_bullish: bool,
        target_date: Optional[str] = None
    ) -> Dict[str, Any]:
        """Evaluates strategy conditions for a single stock on target date."""
        stock_info = get_stock_info(symbol)
        company_name = stock_info["name"] if stock_info else symbol

        if df.empty or len(df) < self.config.ema_slow:
            return {
                "date": target_date or "N/A",
                "symbol": symbol,
                "company": company_name,
                "close": 0.0,
                "signal": "NO TRADE",
                "signal_reason": f"Insufficient historical data ({len(df)} candles, requires > {self.config.ema_slow})",
                "market_filter": market_bullish,
                "ranking_score": 0.0
            }

        if target_date and target_date != "N/A":
            target_str = str(target_date)[:10]
            date_indices = df.index.strftime("%Y-%m-%d")
            if target_str not in date_indices:
                sub = df[date_indices <= target_str]
                if sub.empty:
                    return {
                        "date": target_str,
                        "symbol": symbol,
                        "company": company_name,
                        "close": 0.0,
                        "signal": "NO TRADE",
                        "signal_reason": "No data on or prior to target date",
                        "market_filter": market_bullish,
                        "ranking_score": 0.0
                    }
                row = sub.iloc[-1]
                signal_date = sub.index[-1].strftime("%Y-%m-%d")
            else:
                row = df.loc[target_str]
                if isinstance(row, pd.DataFrame):
                    row = row.iloc[-1]
                signal_date = target_str
        else:
            row = df.iloc[-1]
            signal_date = df.index[-1].strftime("%Y-%m-%d")

        close = float(row["Close"])
        ema50 = float(row[f"EMA_{self.config.ema_fast}"])
        ema200 = float(row[f"EMA_{self.config.ema_slow}"])
        rsi = float(row[f"RSI_{self.config.rsi_period}"])
        atr = float(row[f"ATR_{self.config.atr_period}"])
        volume = int(row["Volume"])
        avg_volume = float(row[f"VOL_SMA_{self.config.volume_ma_period}"])
        prev_high = float(row[f"PREV_HIGH_{self.config.breakout_period}"])

        if pd.isna(ema50) or pd.isna(ema200) or pd.isna(rsi) or pd.isna(atr) or pd.isna(avg_volume) or pd.isna(prev_high):
            return {
                "date": signal_date,
                "symbol": symbol,
                "company": company_name,
                "close": round(close, 2),
                "ema50": round(ema50, 2) if pd.notna(ema50) else None,
                "ema200": round(ema200, 2) if pd.notna(ema200) else None,
                "rsi": round(rsi, 2) if pd.notna(rsi) else None,
                "atr": round(atr, 2) if pd.notna(atr) else None,
                "volume": volume,
                "avg_volume": round(avg_volume, 2) if pd.notna(avg_volume) else None,
                "breakout_level": round(prev_high, 2) if pd.notna(prev_high) else None,
                "market_filter": market_bullish,
                "signal": "NO TRADE",
                "signal_reason": "Indicators warming up (NaN detected)",
                "ranking_score": 0.0
            }

        cond_market = market_bullish
        cond_close_ema50 = close > ema50
        cond_ema_trend = ema50 > ema200
        cond_rsi = self.config.rsi_min <= rsi <= self.config.rsi_max
        cond_breakout = close > prev_high
        cond_volume = volume > (self.config.volume_breakout_mult * avg_volume) if avg_volume > 0 else False

        failures = []
        if not cond_market:
            failures.append("Market filter bearish (Nifty 50 < EMA50)")
        if not cond_close_ema50:
            failures.append(f"Close ({close:.1f}) <= EMA50 ({ema50:.1f})")
        if not cond_ema_trend:
            failures.append(f"EMA50 ({ema50:.1f}) <= EMA200 ({ema200:.1f})")
        if not cond_rsi:
            failures.append(f"RSI ({rsi:.1f}) outside [{self.config.rsi_min}, {self.config.rsi_max}]")
        if not cond_breakout:
            failures.append(f"Close ({close:.1f}) <= 20D High ({prev_high:.1f})")
        if not cond_volume:
            vol_ratio = round(volume / avg_volume, 2) if avg_volume > 0 else 0
            failures.append(f"Volume ({vol_ratio}x avg) <= {self.config.volume_breakout_mult}x requirement")

        rel_vol = (volume / avg_volume) if avg_volume > 0 else 1.0
        breakout_pct = ((close - prev_high) / prev_high) if prev_high > 0 else 0.0
        trend_pct = ((close - ema50) / ema50) if ema50 > 0 else 0.0

        ranking_score = round(
            (min(rel_vol, 5.0) / 5.0) * 40.0 +
            (min(max(breakout_pct, 0.0), 0.10) / 0.10) * 30.0 +
            (min(max(trend_pct, 0.0), 0.20) / 0.20) * 30.0,
            2
        )

        is_buy = len(failures) == 0
        signal = "BUY" if is_buy else "NO TRADE"
        reason = "All Trend + Breakout conditions met" if is_buy else "; ".join(failures)

        return {
            "date": signal_date,
            "symbol": symbol,
            "company": company_name,
            "close": round(close, 2),
            "ema50": round(ema50, 2),
            "ema200": round(ema200, 2),
            "rsi": round(rsi, 2),
            "atr": round(atr, 2),
            "volume": volume,
            "avg_volume": round(avg_volume, 2),
            "breakout_level": round(prev_high, 2),
            "market_filter": market_bullish,
            "signal": signal,
            "signal_reason": reason,
            "ranking_score": ranking_score if is_buy else 0.0
        }

    def scan_universe(self, date: Optional[str] = None) -> List[Dict[str, Any]]:
        """Scans all Nifty 50 stocks for buy signals and saves to Google Sheets."""
        eval_date = date or self.storage.get_latest_market_date() or "N/A"
        market_bullish, market_details = self.check_market_filter(date=eval_date)
        tickers = get_nifty50_tickers()
        results: List[Dict[str, Any]] = []

        logger.info("Scanning %d stocks for date %s (Market Bullish: %s)...", len(tickers), eval_date, market_bullish)

        for ticker in tickers:
            df = self.storage.get_market_data(ticker)
            if not df.empty and len(df) >= self.config.ema_slow:
                df_with_ind = TechnicalIndicators.add_all_indicators(
                    df,
                    ema_fast=self.config.ema_fast,
                    ema_slow=self.config.ema_slow,
                    rsi_period=self.config.rsi_period,
                    atr_period=self.config.atr_period,
                    vol_window=self.config.volume_ma_period,
                    breakout_window=self.config.breakout_period
                )
                sig = self.evaluate_stock_signal(ticker, df_with_ind, market_bullish, target_date=eval_date)
            else:
                info = get_stock_info(ticker)
                sig = {
                    "date": eval_date,
                    "symbol": ticker,
                    "company": info["name"] if info else ticker,
                    "close": 0.0,
                    "signal": "NO TRADE",
                    "signal_reason": f"Insufficient data ({len(df)} candles stored)",
                    "market_filter": market_bullish,
                    "ranking_score": 0.0
                }
            results.append(sig)

        # Batch save to Google Sheets
        self.storage.save_signals(results)

        buy_signals = [s for s in results if s["signal"] == "BUY"]
        buy_signals.sort(key=lambda x: x["ranking_score"], reverse=True)

        logger.info("Scan completed: %d BUY signals generated out of %d stocks.", len(buy_signals), len(results))
        return results
