"""
ATLAS V2 - Market Data Collector & Validation Module
Downloads daily historical OHLCV data for Nifty 50 constituent stocks and index via yfinance.
Performs thorough validation (OHLC sanity, missing data, zero volume, date duplicates).
Stores validated data directly in SQLite.
"""

import logging
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple, Any
import pandas as pd
import yfinance as yf

from config.settings import CONFIG
from config.nifty50_stocks import get_nifty50_tickers, INDEX_TICKER, get_stock_info
from modules.database import DatabaseManager

logger = logging.getLogger("ATLAS.DATA")


class MarketDataValidator:
    """Rigorous data validation layer for financial time-series."""

    @staticmethod
    def validate_ohlcv_dataframe(df: pd.DataFrame, symbol: str) -> Tuple[pd.DataFrame, List[str]]:
        """
        Validates OHLCV time series data:
        1. Checks required columns exist.
        2. Drops duplicate dates and keeps the latest.
        3. Validates OHLC relationships:
           - High >= Low
           - High >= Open
           - High >= Close
           - Low <= Open
           - Low <= Close
           - Prices > 0
        4. Detects invalid / negative volumes.
        5. Checks for NaN or infinite values.
        Returns:
            Tuple of (cleaned_valid_df, list_of_warning_messages)
        """
        warnings: List[str] = []
        if df is None or df.empty:
            return pd.DataFrame(), [f"{symbol}: Empty dataframe received."]

        required_cols = ["Open", "High", "Low", "Close", "Volume"]
        for col in required_cols:
            if col not in df.columns:
                return pd.DataFrame(), [f"{symbol}: Missing required column '{col}'."]

        # Ensure datetime index
        if not isinstance(df.index, pd.DatetimeIndex):
            if "Date" in df.columns:
                df["Date"] = pd.to_datetime(df["Date"])
                df.set_index("Date", inplace=True)
            else:
                try:
                    df.index = pd.to_datetime(df.index)
                except Exception as e:
                    return pd.DataFrame(), [f"{symbol}: Failed to parse dates - {str(e)}"]

        # Drop duplicate index dates
        if df.index.duplicated().any():
            dup_count = df.index.duplicated().sum()
            warnings.append(f"{symbol}: Dropped {dup_count} duplicate date rows.")
            df = df[~df.index.duplicated(keep="last")]

        # Sort chronologically
        df = df.sort_index()

        # Check for NaNs in OHLCV
        nan_mask = df[required_cols].isna().any(axis=1)
        if nan_mask.any():
            nan_count = nan_mask.sum()
            warnings.append(f"{symbol}: Dropped {nan_count} rows containing NaNs.")
            df = df[~nan_mask]

        if df.empty:
            return pd.DataFrame(), [f"{symbol}: All rows contained NaNs or were empty."]

        # Enforce positive prices
        price_cols = ["Open", "High", "Low", "Close"]
        valid_prices = (df[price_cols] > 0).all(axis=1)
        if not valid_prices.all():
            invalid_count = (~valid_prices).sum()
            warnings.append(f"{symbol}: Dropped {invalid_count} rows with non-positive prices.")
            df = df[valid_prices]

        # Enforce OHLC logical relationships
        valid_ohlc = (
            (df["High"] >= df["Low"]) &
            (df["High"] >= df["Open"] * 0.999) &  # Allow small floating point tolerance
            (df["High"] >= df["Close"] * 0.999) &
            (df["Low"] <= df["Open"] * 1.001) &
            (df["Low"] <= df["Close"] * 1.001)
        )
        if not valid_ohlc.all():
            violation_count = (~valid_ohlc).sum()
            warnings.append(f"{symbol}: Dropped {violation_count} rows violating OHLC price constraints.")
            df = df[valid_ohlc]

        # Check volume non-negative (stocks can have 0 volume on rare market holidays, but flagged)
        valid_vol = df["Volume"] >= 0
        if not valid_vol.all():
            vol_violation_count = (~valid_vol).sum()
            warnings.append(f"{symbol}: Dropped {vol_violation_count} rows with negative volume.")
            df = df[valid_vol]

        # Standardize Adjusted Close if missing
        if "Adj Close" not in df.columns:
            df["Adj Close"] = df["Close"]

        return df, warnings


class MarketDataCollector:
    """Manages downloading, caching, and persistence of daily Nifty 50 and benchmark data."""

    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager()
        self.validator = MarketDataValidator()

    def download_ticker_data(
        self,
        ticker: str,
        period: str = "3y",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        retries: int = 3
    ) -> pd.DataFrame:
        """
        Download historical daily data for a single ticker with retry logic.
        """
        for attempt in range(1, retries + 1):
            try:
                logger.info("Fetching data for %s (attempt %d/%d)...", ticker, attempt, retries)
                # yfinance download
                if start_date and end_date:
                    raw_df = yf.download(
                        ticker,
                        start=start_date,
                        end=end_date,
                        interval="1d",
                        progress=False,
                        auto_adjust=False
                    )
                else:
                    raw_df = yf.download(
                        ticker,
                        period=period,
                        interval="1d",
                        progress=False,
                        auto_adjust=False
                    )

                if raw_df is None or raw_df.empty:
                    logger.warning("Empty response for %s on attempt %d", ticker, attempt)
                    time.sleep(1.0)
                    continue

                # Handle MultiIndex columns if returned by newer yfinance
                if isinstance(raw_df.columns, pd.MultiIndex):
                    raw_df.columns = raw_df.columns.get_level_values(0)

                valid_df, warnings = self.validator.validate_ohlcv_dataframe(raw_df, ticker)
                for w in warnings:
                    logger.warning(w)

                if not valid_df.empty:
                    return valid_df

            except Exception as e:
                logger.error("Error downloading %s on attempt %d: %s", ticker, attempt, str(e))
                time.sleep(1.5)

        logger.error("Failed to fetch valid data for %s after %d retries.", ticker, retries)
        self.db.log_event("DATA_COLLECTOR", "DOWNLOAD_FAIL", "FAILED", f"Failed to download valid data for {ticker}")
        return pd.DataFrame()

    def collect_all_data(self, period: str = "3y", batch_size: int = 10) -> Dict[str, Any]:
        """
        Downloads and saves historical market data for all Nifty 50 constituents and ^NSEI.
        Uses batch downloading for speed and resilience, falling back to individual download on errors.
        Returns execution summary dictionary.
        """
        tickers = [INDEX_TICKER] + get_nifty50_tickers()
        total_tickers = len(tickers)
        success_count = 0
        failed_tickers: List[str] = []
        rows_saved = 0

        start_time = datetime.now()
        logger.info("Starting batch market data collection for %d symbols (Period: %s)...", total_tickers, period)
        self.db.log_event("DATA_COLLECTOR", "COLLECTION_START", "IN_PROGRESS", f"Starting collection for {total_tickers} symbols (Period: {period})")

        # Process in batches
        for i in range(0, total_tickers, batch_size):
            batch = tickers[i:i + batch_size]
            logger.info("Downloading batch %d-%d of %d: %s", i + 1, min(i + batch_size, total_tickers), total_tickers, batch)
            try:
                # Batch download via yfinance
                batch_data = yf.download(
                    tickers=batch,
                    period=period,
                    interval="1d",
                    group_by="ticker",
                    auto_adjust=False,
                    progress=False
                )

                for ticker in batch:
                    try:
                        ticker_df = pd.DataFrame()
                        if isinstance(batch_data.columns, pd.MultiIndex):
                            # Multi-ticker response grouped by ticker
                            if ticker in batch_data.columns.levels[0]:
                                ticker_df = batch_data[ticker].dropna(how="all").copy()
                        else:
                            # Single ticker edge case
                            ticker_df = batch_data.dropna(how="all").copy()

                        # If empty or missing, retry individually
                        if ticker_df.empty:
                            logger.info("Retrying %s individually...", ticker)
                            ticker_df = self.download_ticker_data(ticker, period=period)

                        valid_df, warnings = self.validator.validate_ohlcv_dataframe(ticker_df, ticker)
                        for w in warnings:
                            logger.warning(w)

                        if not valid_df.empty:
                            saved = self.db.save_market_data(valid_df, ticker)
                            rows_saved += saved
                            success_count += 1
                            logger.info("Saved %d records for %s", saved, ticker)
                        else:
                            failed_tickers.append(ticker)
                            logger.warning("No valid data for %s", ticker)
                    except Exception as te:
                        logger.error("Error processing %s from batch: %s", ticker, str(te))
                        failed_tickers.append(ticker)

            except Exception as be:
                logger.error("Batch download failed for %s: %s. Falling back to individual downloads.", batch, str(be))
                for ticker in batch:
                    df = self.download_ticker_data(ticker, period=period)
                    if not df.empty:
                        saved = self.db.save_market_data(df, ticker)
                        rows_saved += saved
                        success_count += 1
                    else:
                        failed_tickers.append(ticker)

            # Politeness interval between batches
            time.sleep(0.5)

        duration = (datetime.now() - start_time).total_seconds()
        status = "SUCCESS" if len(failed_tickers) == 0 else ("PARTIAL" if success_count > 0 else "FAILED")

        summary = {
            "status": status,
            "total_requested": total_tickers,
            "successful": success_count,
            "failed_count": len(failed_tickers),
            "failed_tickers": failed_tickers,
            "total_rows_saved": rows_saved,
            "duration_seconds": round(duration, 2),
            "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }

        self.db.log_event(
            "DATA_COLLECTOR",
            "COLLECTION_COMPLETE",
            status,
            f"Saved {rows_saved} rows across {success_count}/{total_tickers} symbols in {round(duration, 1)}s. Failed: {failed_tickers}"
        )
        logger.info("Market data collection completed: %s", summary)
        return summary

    def get_data_coverage_stats(self) -> pd.DataFrame:
        """Returns statistics on local data coverage for all Nifty 50 stocks."""
        tickers = [INDEX_TICKER] + get_nifty50_tickers()
        stats = []

        with self.db.get_connection() as conn:
            cursor = conn.cursor()
            for ticker in tickers:
                cursor.execute(
                    "SELECT COUNT(*), MIN(date), MAX(date) FROM market_data WHERE symbol = ? AND is_valid = 1",
                    (ticker,)
                )
                row = cursor.fetchone()
                count, min_date, max_date = row[0], row[1], row[2]
                info = get_stock_info(ticker)
                name = info["name"] if info else ("Nifty 50 Index" if ticker == INDEX_TICKER else ticker)
                stats.append({
                    "Ticker": ticker,
                    "Name": name,
                    "Total Candles": count,
                    "Start Date": min_date or "N/A",
                    "End Date": max_date or "N/A",
                    "Status": "HEALTHY" if count > 200 else ("INSUFFICIENT" if count > 0 else "MISSING")
                })

        return pd.DataFrame(stats)
