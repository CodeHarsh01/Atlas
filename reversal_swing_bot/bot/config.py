"""Configuration loading and validation.

The YAML file intentionally contains only user-editable strategy, paper and
schedule settings. Runtime paths (database, cache, logs) are derived from the
location of ``config.yaml`` so the project can be moved without editing paths.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time as dt_time
from pathlib import Path
from typing import Any, Iterable

import pytz
import yaml


class ConfigError(ValueError):
    """Raised when config.yaml is missing, malformed, or unsupported."""


@dataclass(frozen=True)
class StrategyConfig:
    """Exact Reversal Swing strategy parameters (LONG only, daily)."""

    fast_ema: int = 20
    slow_ema: int = 50
    trend_ema: int = 50
    atr_length: int = 14
    support_lookback: int = 5
    min_pct_above_fast_ema: float = 60.0
    require_bullish_candle: bool = True
    support_candle_can_trigger: bool = False
    sl_buffer_atr_mult: float = 1.2
    target_rr: float = 1.25
    trail_distance_mult: float = 0.75
    require_50_above_100: bool = False
    require_100_rising: bool = False
    use_adx: bool = False


@dataclass(frozen=True)
class PaperConfig:
    """Paper account and position-sizing settings."""

    start_capital: float = 100_000.0
    risk_per_trade_pct: float = 1.0
    compounding: bool = True
    max_open_trades: int = 5
    max_position_pct: float = 20.0
    one_trade_per_symbol: bool = True
    slippage_pct: float = 0.05


@dataclass(frozen=True)
class NotificationsConfig:
    """Notification switches."""

    notify_trail_updates: bool = False


@dataclass(frozen=True)
class Config:
    """Fully resolved application configuration."""

    base_dir: Path
    symbols_file: str
    symbols: tuple[str, ...]
    timezone: str
    market_close: str
    pre_close_minutes: int
    cache_time: str
    finalize_delay_minutes: int
    job_a_timeout_seconds: int
    max_quote_age_seconds: int
    max_stale_symbols_pct: float
    strategy: StrategyConfig
    paper: PaperConfig
    notifications: NotificationsConfig

    @property
    def tz(self) -> pytz.BaseTzInfo:
        """Return the configured timezone object."""
        return pytz.timezone(self.timezone)

    @property
    def data_dir(self) -> Path:
        return self.base_dir / "data"

    @property
    def history_cache_dir(self) -> Path:
        return self.data_dir / "history"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "paper_trades.db"

    @property
    def log_path(self) -> Path:
        return self.data_dir / "bot.log"

    @property
    def market_close_time(self) -> dt_time:
        return _parse_time(self.market_close, "market_close")

    @property
    def cache_time_value(self) -> dt_time:
        return _parse_time(self.cache_time, "cache_time")


def _parse_time(value: str, field_name: str) -> dt_time:
    try:
        hour_s, minute_s = str(value).strip().split(":", 1)
        hour, minute = int(hour_s), int(minute_s)
        return dt_time(hour, minute)
    except (ValueError, AttributeError) as exc:
        raise ConfigError(f"{field_name} must be 'HH:MM', got {value!r}") from exc


def _read_symbols(path: Path) -> tuple[str, ...]:
    if not path.exists():
        raise ConfigError(f"symbols file not found: {path}")
    symbols: list[str] = []
    seen: set[str] = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line in seen:
            continue
        seen.add(line)
        symbols.append(line)
    if not symbols:
        raise ConfigError(f"symbols file is empty: {path}")
    return tuple(symbols)


def _require_mapping(raw: Any, name: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ConfigError(f"{name} must be a mapping in config.yaml")
    return raw


def _bool(value: Any, field_name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "yes", "1"}:
            return True
        if lowered in {"false", "no", "0"}:
            return False
    raise ConfigError(f"{field_name} must be a boolean, got {value!r}")


def _number(value: Any, field_name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{field_name} must be numeric, got {value!r}") from exc
    return number


def _int(value: Any, field_name: str) -> int:
    number = _number(value, field_name)
    if not number.is_integer():
        raise ConfigError(f"{field_name} must be an integer, got {value!r}")
    return int(number)


def _build_strategy(raw: Any) -> StrategyConfig:
    values = _require_mapping(raw, "strategy")
    cfg = StrategyConfig(
        fast_ema=_int(values.get("fast_ema", 20), "strategy.fast_ema"),
        slow_ema=_int(values.get("slow_ema", 50), "strategy.slow_ema"),
        trend_ema=_int(values.get("trend_ema", 50), "strategy.trend_ema"),
        atr_length=_int(values.get("atr_length", 14), "strategy.atr_length"),
        support_lookback=_int(values.get("support_lookback", 5), "strategy.support_lookback"),
        min_pct_above_fast_ema=_number(
            values.get("min_pct_above_fast_ema", 60), "strategy.min_pct_above_fast_ema"
        ),
        require_bullish_candle=_bool(
            values.get("require_bullish_candle", True), "strategy.require_bullish_candle"
        ),
        support_candle_can_trigger=_bool(
            values.get("support_candle_can_trigger", False),
            "strategy.support_candle_can_trigger",
        ),
        sl_buffer_atr_mult=_number(
            values.get("sl_buffer_atr_mult", 1.2), "strategy.sl_buffer_atr_mult"
        ),
        target_rr=_number(values.get("target_rr", 1.25), "strategy.target_rr"),
        trail_distance_mult=_number(
            values.get("trail_distance_mult", 0.75), "strategy.trail_distance_mult"
        ),
        require_50_above_100=_bool(
            values.get("require_50_above_100", False), "strategy.require_50_above_100"
        ),
        require_100_rising=_bool(
            values.get("require_100_rising", False), "strategy.require_100_rising"
        ),
        use_adx=_bool(values.get("use_adx", False), "strategy.use_adx"),
    )
    # These filters are intentionally not part of the specified strategy.
    unsupported = {
        "require_50_above_100": cfg.require_50_above_100,
        "require_100_rising": cfg.require_100_rising,
        "use_adx": cfg.use_adx,
        "support_candle_can_trigger": cfg.support_candle_can_trigger,
    }
    enabled = [name for name, is_on in unsupported.items() if is_on]
    if enabled:
        raise ConfigError(
            "These filters are OFF in the specified Reversal Swing strategy and are not "
            f"implemented: {', '.join(enabled)}. Keep them false."
        )
    if cfg.fast_ema <= 0 or cfg.slow_ema <= 0 or cfg.trend_ema <= 0:
        raise ConfigError("EMA lengths must be positive")
    if cfg.atr_length <= 0:
        raise ConfigError("strategy.atr_length must be positive")
    if cfg.support_lookback < 1:
        raise ConfigError("strategy.support_lookback must be at least 1")
    if cfg.target_rr <= 0 or cfg.trail_distance_mult <= 0 or cfg.sl_buffer_atr_mult < 0:
        raise ConfigError("target_rr/trail_distance_mult must be > 0 and sl buffer >= 0")
    return cfg


def _build_paper(raw: Any) -> PaperConfig:
    values = _require_mapping(raw, "paper")
    cfg = PaperConfig(
        start_capital=_number(values.get("start_capital", 100000), "paper.start_capital"),
        risk_per_trade_pct=_number(
            values.get("risk_per_trade_pct", 1.0), "paper.risk_per_trade_pct"
        ),
        compounding=_bool(values.get("compounding", True), "paper.compounding"),
        max_open_trades=_int(values.get("max_open_trades", 5), "paper.max_open_trades"),
        max_position_pct=_number(
            values.get("max_position_pct", 20), "paper.max_position_pct"
        ),
        one_trade_per_symbol=_bool(
            values.get("one_trade_per_symbol", True), "paper.one_trade_per_symbol"
        ),
        slippage_pct=_number(values.get("slippage_pct", 0.05), "paper.slippage_pct"),
    )
    if cfg.start_capital <= 0:
        raise ConfigError("paper.start_capital must be > 0")
    if not 0 < cfg.risk_per_trade_pct <= 100:
        raise ConfigError("paper.risk_per_trade_pct must be in (0, 100]")
    if cfg.max_open_trades < 1:
        raise ConfigError("paper.max_open_trades must be >= 1")
    if not 0 < cfg.max_position_pct <= 100:
        raise ConfigError("paper.max_position_pct must be in (0, 100]")
    if cfg.slippage_pct < 0:
        raise ConfigError("paper.slippage_pct must be >= 0")
    return cfg


def _build_notifications(raw: Any) -> NotificationsConfig:
    values = _require_mapping(raw, "notifications")
    return NotificationsConfig(
        notify_trail_updates=_bool(
            values.get("notify_trail_updates", False), "notifications.notify_trail_updates"
        )
    )


def load_config(path: str | Path) -> Config:
    """Load and validate ``config.yaml`` plus its symbol list.

    Paths in the YAML are resolved relative to the directory containing the
    config file. Environment secrets are loaded separately by the run scripts.
    """
    config_path = Path(path).resolve()
    if not config_path.exists():
        raise ConfigError(f"config file not found: {config_path}")
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ConfigError("config.yaml must contain a mapping at the top level")

    base_dir = config_path.parent
    symbols_file = str(raw.get("symbols_file", "symbols.txt"))
    symbols_path = Path(symbols_file)
    if not symbols_path.is_absolute():
        symbols_path = base_dir / symbols_path

    timezone = str(raw.get("timezone", "Asia/Kolkata"))
    try:
        pytz.timezone(timezone)
    except pytz.UnknownTimeZoneError as exc:
        raise ConfigError(f"unknown timezone: {timezone!r}") from exc

    pre_close = _int(raw.get("pre_close_minutes", 10), "pre_close_minutes")
    delay = _int(raw.get("finalize_delay_minutes", 25), "finalize_delay_minutes")
    timeout = _int(raw.get("job_a_timeout_seconds", 90), "job_a_timeout_seconds")
    max_age = _int(raw.get("max_quote_age_seconds", 90), "max_quote_age_seconds")
    stale_pct = _number(raw.get("max_stale_symbols_pct", 20), "max_stale_symbols_pct")
    if pre_close < 0 or delay < 0:
        raise ConfigError("pre_close_minutes and finalize_delay_minutes must be >= 0")
    if timeout <= 0:
        raise ConfigError("job_a_timeout_seconds must be > 0")
    if max_age <= 0:
        raise ConfigError("max_quote_age_seconds must be > 0")
    if not 0 <= stale_pct <= 100:
        raise ConfigError("max_stale_symbols_pct must be in [0, 100]")

    market_close_value = str(raw.get("market_close", "15:30"))
    cache_time_value = str(raw.get("cache_time", "15:00"))
    _parse_time(market_close_value, "market_close")
    _parse_time(cache_time_value, "cache_time")

    return Config(
        base_dir=base_dir,
        symbols_file=symbols_file,
        symbols=_read_symbols(symbols_path),
        timezone=timezone,
        market_close=market_close_value,
        pre_close_minutes=pre_close,
        cache_time=cache_time_value,
        finalize_delay_minutes=delay,
        job_a_timeout_seconds=timeout,
        max_quote_age_seconds=max_age,
        max_stale_symbols_pct=stale_pct,
        strategy=_build_strategy(raw.get("strategy", {})),
        paper=_build_paper(raw.get("paper", {})),
        notifications=_build_notifications(raw.get("notifications", {})),
    )
