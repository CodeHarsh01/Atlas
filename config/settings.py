"""
ATLAS V2 - Configuration Settings Module (Google Sheets Only Architecture)
Centralizes trading parameters, Google Sheets connection parameters, and Telegram notifications.
SQLite is completely removed. Google Sheets is the single persistent source of truth.
"""

import os
from pathlib import Path
from dataclasses import dataclass
from dotenv import load_dotenv

# Base directory of the project
BASE_DIR = Path(__file__).resolve().parent.parent

# Load .env if present
load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class TradingConfig:
    # Virtual Capital & Portfolio Management
    starting_capital: float = float(os.getenv("STARTING_CAPITAL", "10000.0"))
    risk_per_trade_pct: float = float(os.getenv("RISK_PER_TRADE_PCT", "0.005"))  # 0.5% default risk
    max_open_positions: int = int(os.getenv("MAX_OPEN_POSITIONS", "3"))
    max_holding_days: int = int(os.getenv("MAX_HOLDING_DAYS", "15"))
    max_portfolio_risk_pct: float = float(os.getenv("MAX_PORTFOLIO_RISK_PCT", "0.02"))  # 2.0%
    trading_direction: str = "LONG"
    market: str = "NSE"
    index_ticker: str = "^NSEI"

    # Strategy Parameters
    ema_fast: int = int(os.getenv("EMA_FAST", "50"))
    ema_slow: int = int(os.getenv("EMA_SLOW", "200"))
    rsi_period: int = int(os.getenv("RSI_PERIOD", "14"))
    rsi_min: float = float(os.getenv("RSI_MIN", "50.0"))
    rsi_max: float = float(os.getenv("RSI_MAX", "70.0"))
    atr_period: int = int(os.getenv("ATR_PERIOD", "14"))
    stop_loss_atr_mult: float = float(os.getenv("STOP_LOSS_ATR_MULT", "2.0"))
    risk_reward_ratio: float = float(os.getenv("RISK_REWARD_RATIO", "2.0"))
    volume_ma_period: int = int(os.getenv("VOLUME_MA_PERIOD", "20"))
    volume_breakout_mult: float = float(os.getenv("VOLUME_BREAKOUT_MULT", "1.5"))
    breakout_period: int = int(os.getenv("BREAKOUT_PERIOD", "20"))

    # Execution & Cost Simulation
    slippage_pct: float = float(os.getenv("SLIPPAGE_PCT", "0.0005"))  # 0.05%
    transaction_cost_pct: float = float(os.getenv("TRANSACTION_COST_PCT", "0.0015"))  # 0.15% delivery charges

    # Google Sheets Integration (SOLE PERSISTENT DATABASE)
    google_service_account_file: str = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "")
    google_service_account_json: str = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    google_sheet_name: str = os.getenv("GOOGLE_SHEET_NAME", "ATLAS V2 - Trading Database")
    enable_google_sheets_sync: bool = os.getenv("ENABLE_GOOGLE_SHEETS_SYNC", "True").lower() in ("true", "1", "yes")

    # Telegram Notification Settings
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")
    telegram_enabled: bool = os.getenv("TELEGRAM_ENABLED", "True").lower() in ("true", "1", "yes")

    # Timezone & Scheduling
    timezone: str = os.getenv("TIMEZONE", "Asia/Kolkata")

    # File and Directory Paths (No SQLite database path)
    base_dir: Path = BASE_DIR
    data_dir: Path = BASE_DIR / os.getenv("DATA_DIR", "data")
    log_dir: Path = BASE_DIR / os.getenv("LOG_DIR", "logs")
    log_file: Path = BASE_DIR / os.getenv("LOG_DIR", "logs") / "atlas_v2.log"
    log_level: str = os.getenv("LOG_LEVEL", "INFO")


# Global configuration instance
CONFIG = TradingConfig()

# Ensure required runtime folders exist
CONFIG.data_dir.mkdir(parents=True, exist_ok=True)
CONFIG.log_dir.mkdir(parents=True, exist_ok=True)
