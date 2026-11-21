"""
ATLAS V2 - Nifty 50 Constituent Stocks Configuration
Maintains official Nifty 50 constituents with Yahoo Finance NSE ticker format (.NS).
Includes symbol validation, company names, and utilities to update the list.
"""

from typing import Dict, List, Optional
import logging

logger = logging.getLogger("ATLAS.NIFTY50")

# Current Nifty 50 Constituents (NSE Tickers mapped with Company Name and Industry)
NIFTY_50_STOCKS: Dict[str, Dict[str, str]] = {
    "ADANIENT.NS": {"symbol": "ADANIENT", "name": "Adani Enterprises Ltd.", "sector": "Metals & Mining"},
    "ADANIPORTS.NS": {"symbol": "ADANIPORTS", "name": "Adani Ports and SEZ Ltd.", "sector": "Services"},
    "APOLLOHOSP.NS": {"symbol": "APOLLOHOSP", "name": "Apollo Hospitals Enterprise Ltd.", "sector": "Healthcare"},
    "ASIANPAINT.NS": {"symbol": "ASIANPAINT", "name": "Asian Paints Ltd.", "sector": "Consumer Durables"},
    "AXISBANK.NS": {"symbol": "AXISBANK", "name": "Axis Bank Ltd.", "sector": "Financial Services"},
    "BAJAJ-AUTO.NS": {"symbol": "BAJAJ-AUTO", "name": "Bajaj Auto Ltd.", "sector": "Automobile"},
    "BAJFINANCE.NS": {"symbol": "BAJFINANCE", "name": "Bajaj Finance Ltd.", "sector": "Financial Services"},
    "BAJAJFINSV.NS": {"symbol": "BAJAJFINSV", "name": "Bajaj Finserv Ltd.", "sector": "Financial Services"},
    "BEL.NS": {"symbol": "BEL", "name": "Bharat Electronics Ltd.", "sector": "Capital Goods"},
    "BHARTIARTL.NS": {"symbol": "BHARTIARTL", "name": "Bharti Airtel Ltd.", "sector": "Telecommunication"},
    "BPCL.NS": {"symbol": "BPCL", "name": "Bharat Petroleum Corp. Ltd.", "sector": "Oil & Gas"},
    "BRITANNIA.NS": {"symbol": "BRITANNIA", "name": "Britannia Industries Ltd.", "sector": "Fast Moving Consumer Goods"},
    "CIPLA.NS": {"symbol": "CIPLA", "name": "Cipla Ltd.", "sector": "Healthcare"},
    "COALINDIA.NS": {"symbol": "COALINDIA", "name": "Coal India Ltd.", "sector": "Oil & Gas"},
    "DRREDDY.NS": {"symbol": "DRREDDY", "name": "Dr. Reddy's Laboratories Ltd.", "sector": "Healthcare"},
    "EICHERMOT.NS": {"symbol": "EICHERMOT", "name": "Eicher Motors Ltd.", "sector": "Automobile"},
    "GRASIM.NS": {"symbol": "GRASIM", "name": "Grasim Industries Ltd.", "sector": "Construction Materials"},
    "HCLTECH.NS": {"symbol": "HCLTECH", "name": "HCL Technologies Ltd.", "sector": "Information Technology"},
    "HDFCBANK.NS": {"symbol": "HDFCBANK", "name": "HDFC Bank Ltd.", "sector": "Financial Services"},
    "HDFCLIFE.NS": {"symbol": "HDFCLIFE", "name": "HDFC Life Insurance Co. Ltd.", "sector": "Financial Services"},
    "HEROMOTOCO.NS": {"symbol": "HEROMOTOCO", "name": "Hero MotoCorp Ltd.", "sector": "Automobile"},
    "HINDALCO.NS": {"symbol": "HINDALCO", "name": "Hindalco Industries Ltd.", "sector": "Metals & Mining"},
    "HINDUNILVR.NS": {"symbol": "HINDUNILVR", "name": "Hindustan Unilever Ltd.", "sector": "Fast Moving Consumer Goods"},
    "ICICIBANK.NS": {"symbol": "ICICIBANK", "name": "ICICI Bank Ltd.", "sector": "Financial Services"},
    "INDUSINDBK.NS": {"symbol": "INDUSINDBK", "name": "IndusInd Bank Ltd.", "sector": "Financial Services"},
    "INFY.NS": {"symbol": "INFY", "name": "Infosys Ltd.", "sector": "Information Technology"},
    "ITC.NS": {"symbol": "ITC", "name": "ITC Ltd.", "sector": "Fast Moving Consumer Goods"},
    "JSWSTEEL.NS": {"symbol": "JSWSTEEL", "name": "JSW Steel Ltd.", "sector": "Metals & Mining"},
    "KOTAKBANK.NS": {"symbol": "KOTAKBANK", "name": "Kotak Mahindra Bank Ltd.", "sector": "Financial Services"},
    "LT.NS": {"symbol": "LT", "name": "Larsen & Toubro Ltd.", "sector": "Construction"},
    "M&M.NS": {"symbol": "M&M", "name": "Mahindra & Mahindra Ltd.", "sector": "Automobile"},
    "MARUTI.NS": {"symbol": "MARUTI", "name": "Maruti Suzuki India Ltd.", "sector": "Automobile"},
    "NESTLEIND.NS": {"symbol": "NESTLEIND", "name": "Nestle India Ltd.", "sector": "Fast Moving Consumer Goods"},
    "NTPC.NS": {"symbol": "NTPC", "name": "NTPC Ltd.", "sector": "Power"},
    "ONGC.NS": {"symbol": "ONGC", "name": "Oil & Natural Gas Corp. Ltd.", "sector": "Oil & Gas"},
    "POWERGRID.NS": {"symbol": "POWERGRID", "name": "Power Grid Corp. of India Ltd.", "sector": "Power"},
    "RELIANCE.NS": {"symbol": "RELIANCE", "name": "Reliance Industries Ltd.", "sector": "Oil & Gas"},
    "SBILIFE.NS": {"symbol": "SBILIFE", "name": "SBI Life Insurance Co. Ltd.", "sector": "Financial Services"},
    "SBIN.NS": {"symbol": "SBIN", "name": "State Bank of India", "sector": "Financial Services"},
    "SHRIRAMFIN.NS": {"symbol": "SHRIRAMFIN", "name": "Shriram Finance Ltd.", "sector": "Financial Services"},
    "SUNPHARMA.NS": {"symbol": "SUNPHARMA", "name": "Sun Pharmaceutical Industries Ltd.", "sector": "Healthcare"},
    "TATACONSUM.NS": {"symbol": "TATACONSUM", "name": "Tata Consumer Products Ltd.", "sector": "Fast Moving Consumer Goods"},
    "TATAMOTORS.NS": {"symbol": "TATAMOTORS", "name": "Tata Motors Ltd.", "sector": "Automobile"},
    "TATASTEEL.NS": {"symbol": "TATASTEEL", "name": "Tata Steel Ltd.", "sector": "Metals & Mining"},
    "TCS.NS": {"symbol": "TCS", "name": "Tata Consultancy Services Ltd.", "sector": "Information Technology"},
    "TECHM.NS": {"symbol": "TECHM", "name": "Tech Mahindra Ltd.", "sector": "Information Technology"},
    "TITAN.NS": {"symbol": "TITAN", "name": "Titan Company Ltd.", "sector": "Consumer Durables"},
    "TRENT.NS": {"symbol": "TRENT", "name": "Trent Ltd.", "sector": "Consumer Services"},
    "ULTRACEMCO.NS": {"symbol": "ULTRACEMCO", "name": "UltraTech Cement Ltd.", "sector": "Construction Materials"},
    "WIPRO.NS": {"symbol": "WIPRO", "name": "Wipro Ltd.", "sector": "Information Technology"}
}

# Index ticker for market filter
INDEX_TICKER = "^NSEI"


def get_nifty50_tickers() -> List[str]:
    """Returns list of Yahoo Finance tickers for Nifty 50 stocks."""
    return sorted(list(NIFTY_50_STOCKS.keys()))


def get_stock_info(ticker: str) -> Optional[Dict[str, str]]:
    """Retrieve metadata for a specific ticker."""
    return NIFTY_50_STOCKS.get(ticker)


def validate_ticker(ticker: str) -> bool:
    """Validates if a ticker is in the official list or is the index ticker."""
    return ticker == INDEX_TICKER or ticker in NIFTY_50_STOCKS


def clean_symbol(ticker: str) -> str:
    """Extract standard NSE symbol from Yahoo ticker (e.g. RELIANCE.NS -> RELIANCE)."""
    if ticker.endswith(".NS"):
        return ticker[:-3]
    return ticker
