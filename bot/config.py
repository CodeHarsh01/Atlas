"""Configuration loader and validator for Reversal Swing Daily Paper Trading Bot."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import pytz
import yaml
from dotenv import load_dotenv

VALID_TIMEFRAMES = {"1d", "1wk", "15m", "1h"}


class ConfigError(ValueError):
    """Raised when configuration or environment settings are invalid."""


@dataclass(frozen=True)
class MarketConfig:
    """Market session and timezone configuration."""

    name: str = "NSE"
    timezone: str = "Asia/Kolkata"
    session_start: str = "09:15"
    session_end: str = "15:30"
    trading_days: tuple[int, ...] = (0, 1, 2, 3, 4)


@dataclass(frozen=True)
class StrategyConfig:
    """Exact Reversal Swing strategy parameters."""

    fast_ema: int = 20
    slow_ema: int = 50
    trend_ema: int = 100
    atr_length: int = 14
    support_lookback: int = 5
    min_pct_above_fast_ema: float = 60.0
    require_bullish_candle: bool = True
    support_candle_can_trigger: bool = False
    sl_buffer_atr_mult: float = 1.8
    target_rr: float = 1.2
    trail_distance_mult: float = 1.0
    require_50_above_100: bool = False
    require_100_rising: bool = False
    slope_check_bars: int = 20
    use_adx: bool = False


@dataclass(frozen=True)
class GapRulesConfig:
    """Gap filter rules applied at next-morning open before entering queued signals."""

    max_gap_up_pct: Optional[float] = 3.0
    max_gap_down_pct: Optional[float] = 2.0
    skip_if_open_below_sl: bool = True


@dataclass(frozen=True)
class PaperConfig:
    """Paper trading simulation parameters."""

    start_capital: float = 100000.0
    risk_per_trade_pct: float = 1.0
    compounding: bool = True
    max_position_pct: float = 20.0
    max_open_trades: int = 5
    one_trade_per_symbol: bool = True


@dataclass(frozen=True)
class NotificationsConfig:
    """Notification preferences."""

    notify_trail_updates: bool = False
    daily_summary_time: str = "16:15"


@dataclass(frozen=True)
class StorageConfig:
    """SQLite storage settings."""

    db_path: str = "data/paper_trades.db"


@dataclass(frozen=True)
class SchedulerConfig:
    """Scheduler timing and retry settings."""

    max_data_retries: int = 3
    retry_backoff_seconds: float = 2.0


@dataclass(frozen=True)
class SecretsConfig:
    """Secrets loaded strictly from environment variables / .env."""

    telegram_bot_token: str = field(default="", repr=False)
    telegram_chat_id: str = field(default="", repr=False)
    google_service_account_file: str = field(default="", repr=False)
    google_service_account_json: str = field(default="", repr=False)
    google_sheet_name: str = field(default="", repr=False)

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)

    @property
    def sheets_enabled(self) -> bool:
        has_creds = bool(self.google_service_account_file or self.google_service_account_json)
        return bool(has_creds and self.google_sheet_name)


@dataclass(frozen=True)
class BotConfig:
    """Top-level validated bot configuration."""

    symbols: tuple[str, ...]
    symbols_file: str
    timeframe: str
    history_bars: int
    timezone: str
    evening_scan_time: str
    morning_entry_time: str
    market: MarketConfig
    strategy: StrategyConfig
    gap_rules: GapRulesConfig
    paper: PaperConfig
    notifications: NotificationsConfig
    storage: StorageConfig
    scheduler: SchedulerConfig
    secrets: SecretsConfig


def _validate_hhmm(value: str, field_name: str) -> tuple[int, int]:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ConfigError(f"{field_name} must be in HH:MM format, got {value!r}")
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise ConfigError(f"{field_name} must be in HH:MM format, got {value!r}") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ConfigError(f"{field_name} out of range: {value!r}")
    return hour, minute


def load_symbols_file(path: Path) -> tuple[str, ...]:
    """Load ticker symbols from a text file (one per line, # comments ignored)."""
    if not path.exists():
        raise ConfigError(f"Symbols file not found: {path}")
    symbols: list[str] = []
    seen: set[str] = set()
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if line and line not in seen:
            symbols.append(line)
            seen.add(line)
    if not symbols:
        raise ConfigError(f"No symbols found in {path}")
    return tuple(symbols)


def _validate_config(cfg: BotConfig) -> None:
    if not cfg.symbols or any(not isinstance(s, str) or not s.strip() for s in cfg.symbols):
        raise ConfigError("symbols must be a non-empty list of ticker strings")

    if cfg.timeframe not in VALID_TIMEFRAMES:
        raise ConfigError(
            f"timeframe {cfg.timeframe!r} not supported; choose from {sorted(VALID_TIMEFRAMES)}"
        )

    if cfg.history_bars < cfg.strategy.trend_ema:
        raise ConfigError(
            f"history_bars ({cfg.history_bars}) must be >= trend_ema ({cfg.strategy.trend_ema})"
        )

    try:
        pytz.timezone(cfg.timezone)
        pytz.timezone(cfg.market.timezone)
    except pytz.UnknownTimeZoneError as exc:
        raise ConfigError(f"Unknown timezone: {exc}") from exc

    start_hm = _validate_hhmm(cfg.market.session_start, "market.session_start")
    end_hm = _validate_hhmm(cfg.market.session_end, "market.session_end")
    if start_hm >= end_hm:
        raise ConfigError("market.session_start must be earlier than market.session_end")

    _validate_hhmm(cfg.evening_scan_time, "evening_scan_time")
    _validate_hhmm(cfg.morning_entry_time, "morning_entry_time")
    _validate_hhmm(cfg.notifications.daily_summary_time, "notifications.daily_summary_time")

    if not cfg.market.trading_days or any(d not in range(7) for d in cfg.market.trading_days):
        raise ConfigError("market.trading_days must contain integers in 0..6")

    st = cfg.strategy
    for name, val in (
        ("fast_ema", st.fast_ema),
        ("slow_ema", st.slow_ema),
        ("trend_ema", st.trend_ema),
        ("atr_length", st.atr_length),
        ("support_lookback", st.support_lookback),
        ("slope_check_bars", st.slope_check_bars),
    ):
        if val <= 0:
            raise ConfigError(f"strategy.{name} must be > 0, got {val}")

    if not (0 <= st.min_pct_above_fast_ema <= 100):
        raise ConfigError("strategy.min_pct_above_fast_ema must be between 0 and 100")
    if st.sl_buffer_atr_mult < 0:
        raise ConfigError("strategy.sl_buffer_atr_mult must be >= 0")
    if st.target_rr <= 0:
        raise ConfigError("strategy.target_rr must be > 0")
    if st.trail_distance_mult <= 0:
        raise ConfigError("strategy.trail_distance_mult must be > 0")

    if st.require_50_above_100 or st.require_100_rising or st.use_adx:
        raise ConfigError(
            "require_50_above_100, require_100_rising, and use_adx must remain false "
            "to preserve the exact Reversal Swing strategy specification"
        )

    if cfg.gap_rules.max_gap_up_pct is not None and cfg.gap_rules.max_gap_up_pct < 0:
        raise ConfigError("gap_rules.max_gap_up_pct must be >= 0")
    if cfg.gap_rules.max_gap_down_pct is not None and cfg.gap_rules.max_gap_down_pct < 0:
        raise ConfigError("gap_rules.max_gap_down_pct must be >= 0")

    pp = cfg.paper
    if pp.start_capital <= 0:
        raise ConfigError("paper.start_capital must be > 0")
    if pp.risk_per_trade_pct <= 0:
        raise ConfigError("paper.risk_per_trade_pct must be > 0")
    if not (0 < pp.max_position_pct <= 100):
        raise ConfigError("paper.max_position_pct must be in (0, 100]")
    if pp.max_open_trades < 1:
        raise ConfigError("paper.max_open_trades must be >= 1")

    if cfg.scheduler.max_data_retries < 1:
        raise ConfigError("scheduler.max_data_retries must be >= 1")


def load_config(
    config_path: str | Path = "config.yaml",
    env_path: str | Path | None = ".env",
) -> BotConfig:
    """Load and validate configuration from YAML, symbols file, and environment variables."""
    config_file = Path(config_path)
    if not config_file.exists():
        raise ConfigError(f"Config file not found: {config_file}")

    if env_path is not None:
        env_file = Path(env_path)
        if env_file.exists():
            load_dotenv(env_file, override=False)

    raw: dict[str, Any] = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}

    symbols_file = str(raw.get("symbols_file", "symbols.txt"))
    if "symbols" in raw and raw["symbols"]:
        symbols = tuple(str(s).strip() for s in raw["symbols"] if str(s).strip())
    else:
        sym_path = Path(symbols_file)
        if not sym_path.is_absolute():
            sym_path = config_file.parent / sym_path
        symbols = load_symbols_file(sym_path)

    tz_str = str(raw.get("timezone", "Asia/Kolkata"))
    market_raw = raw.get("market", {})
    strategy_raw = raw.get("strategy", {})
    gap_raw = raw.get("gap_rules", {})
    paper_raw = raw.get("paper", {})
    notif_raw = raw.get("notifications", {})
    storage_raw = raw.get("storage", {})
    sched_raw = raw.get("scheduler", {})

    max_gap_up = gap_raw.get("max_gap_up_pct", 3.0)
    max_gap_down = gap_raw.get("max_gap_down_pct", 2.0)

    cfg = BotConfig(
        symbols=symbols,
        symbols_file=symbols_file,
        timeframe=str(raw.get("timeframe", "1d")),
        history_bars=int(raw.get("history_bars", 300)),
        timezone=tz_str,
        evening_scan_time=str(raw.get("evening_scan_time", "16:00")),
        morning_entry_time=str(raw.get("morning_entry_time", "09:20")),
        market=MarketConfig(
            name=str(market_raw.get("name", "NSE")),
            timezone=str(market_raw.get("timezone", tz_str)),
            session_start=str(market_raw.get("session_start", "09:15")),
            session_end=str(market_raw.get("session_end", "15:30")),
            trading_days=tuple(market_raw.get("trading_days", [0, 1, 2, 3, 4])),
        ),
        strategy=StrategyConfig(
            fast_ema=int(strategy_raw.get("fast_ema", 20)),
            slow_ema=int(strategy_raw.get("slow_ema", 50)),
            trend_ema=int(strategy_raw.get("trend_ema", 100)),
            atr_length=int(strategy_raw.get("atr_length", 14)),
            support_lookback=int(strategy_raw.get("support_lookback", 5)),
            min_pct_above_fast_ema=float(strategy_raw.get("min_pct_above_fast_ema", 60)),
            require_bullish_candle=bool(strategy_raw.get("require_bullish_candle", True)),
            support_candle_can_trigger=bool(strategy_raw.get("support_candle_can_trigger", False)),
            sl_buffer_atr_mult=float(strategy_raw.get("sl_buffer_atr_mult", 1.8)),
            target_rr=float(strategy_raw.get("target_rr", 1.2)),
            trail_distance_mult=float(strategy_raw.get("trail_distance_mult", 1.0)),
            require_50_above_100=bool(strategy_raw.get("require_50_above_100", False)),
            require_100_rising=bool(strategy_raw.get("require_100_rising", False)),
            slope_check_bars=int(strategy_raw.get("slope_check_bars", 20)),
            use_adx=bool(strategy_raw.get("use_adx", False)),
        ),
        gap_rules=GapRulesConfig(
            max_gap_up_pct=float(max_gap_up) if max_gap_up is not None else None,
            max_gap_down_pct=float(max_gap_down) if max_gap_down is not None else None,
            skip_if_open_below_sl=bool(gap_raw.get("skip_if_open_below_sl", True)),
        ),
        paper=PaperConfig(
            start_capital=float(paper_raw.get("start_capital", 100000)),
            risk_per_trade_pct=float(paper_raw.get("risk_per_trade_pct", 1.0)),
            compounding=bool(paper_raw.get("compounding", True)),
            max_position_pct=float(paper_raw.get("max_position_pct", 20.0)),
            max_open_trades=int(paper_raw.get("max_open_trades", 5)),
            one_trade_per_symbol=bool(paper_raw.get("one_trade_per_symbol", True)),
        ),
        notifications=NotificationsConfig(
            notify_trail_updates=bool(notif_raw.get("notify_trail_updates", False)),
            daily_summary_time=str(notif_raw.get("daily_summary_time", "16:15")),
        ),
        storage=StorageConfig(
            db_path=os.getenv("DB_PATH", "").strip()
            or str(storage_raw.get("db_path", "data/paper_trades.db")),
        ),
        scheduler=SchedulerConfig(
            max_data_retries=int(sched_raw.get("max_data_retries", 3)),
            retry_backoff_seconds=float(sched_raw.get("retry_backoff_seconds", 2.0)),
        ),
        secrets=SecretsConfig(
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
            google_service_account_file=os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "").strip(),
            google_service_account_json=os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip(),
            google_sheet_name=os.getenv("GOOGLE_SHEET_NAME", "").strip(),
        ),
    )

    _validate_config(cfg)
    return cfg
