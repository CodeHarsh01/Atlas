"""Unit tests for paper trade lifecycle, SQLite recovery, and duplicate prevention."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest
import pytz

from bot.config import (
    BotConfig,
    GapRulesConfig,
    MarketConfig,
    NotificationsConfig,
    PaperConfig,
    SchedulerConfig,
    SecretsConfig,
    StorageConfig,
    StrategyConfig,
    load_config,
)
from bot.paper_engine import (
    compute_trade_stats,
    open_trade,
    process_candle_for_trade,
    try_open_trade,
)
from bot.sheets import TRADES_HEADERS, SheetsWriter
from bot.storage import TradeStorage
from bot.strategy import SignalEvent
from bot.telegram_notifier import TelegramNotifier
from main import ReversalSwingBot


def _sample_signal(symbol: str = "RELIANCE.NS") -> SignalEvent:
    return SignalEvent(
        symbol=symbol,
        timeframe="1d",
        signal_time=pd.Timestamp("2026-12-03T00:00:00+05:30"),
        entry_price=100.0,
        initial_sl=90.0,
        target=112.0,  # 1.2 RR on R=10
        risk_points=10.0,
        ema_slow=95.0,
        atr=2.77,
    )


def test_sl_hit_before_target() -> None:
    trade = open_trade(_sample_signal(), capital=100000.0, paper_cfg=PaperConfig())
    updated, event = process_candle_for_trade(
        trade,
        candle_time="2026-12-04",
        candle_high=105.0,
        candle_low=89.0,
        trail_distance_mult=1.0,
    )
    assert event.closed is True
    assert updated.status == "CLOSED"
    assert updated.exit_reason == "SL HIT"
    assert updated.exit_price == 90.0
    assert updated.pnl_points == -10.0
    assert updated.pnl_r == -1.0


def test_sl_and_target_same_candle_sl_first() -> None:
    trade = open_trade(_sample_signal(), capital=100000.0, paper_cfg=PaperConfig())
    updated, event = process_candle_for_trade(
        trade,
        candle_time="2026-12-04",
        candle_high=115.0,  # reaches target 112
        candle_low=88.0,    # also breaches SL 90
        trail_distance_mult=1.0,
    )
    assert event.closed is True
    assert updated.exit_reason == "SL HIT"
    assert updated.target_hit is False


def test_target_hit_then_trail_only_ratchets_up_then_exit() -> None:
    trade = open_trade(_sample_signal(), capital=100000.0, paper_cfg=PaperConfig())

    # Candle 1: hits target 112 with high=114 -> trail SL = max(90, 114 - 10) = 104
    t1, ev1 = process_candle_for_trade(trade, "2026-12-04", candle_high=114.0, candle_low=99.0, trail_distance_mult=1.0)
    assert ev1.closed is False
    assert ev1.target_hit_now is True
    assert t1.target_hit is True
    assert t1.current_sl == pytest.approx(104.0)

    # Candle 2: lower high=110 -> candidate SL = 100 < 104, SL must NOT move down
    t2, ev2 = process_candle_for_trade(t1, "2026-12-05", candle_high=110.0, candle_low=105.0, trail_distance_mult=1.0)
    assert ev2.closed is False
    assert ev2.sl_trailed is False
    assert t2.current_sl == pytest.approx(104.0)

    # Candle 3: higher high=120 -> SL ratchets up to 110
    t3, ev3 = process_candle_for_trade(t2, "2026-12-08", candle_high=120.0, candle_low=108.0, trail_distance_mult=1.0)
    assert ev3.closed is False
    assert ev3.sl_trailed is True
    assert t3.current_sl == pytest.approx(110.0)

    # Candle 4: low <= 110 -> exits at 110 with TRAIL SL
    t4, ev4 = process_candle_for_trade(t3, "2026-12-09", candle_high=113.0, candle_low=109.5, trail_distance_mult=1.0)
    assert ev4.closed is True
    assert t4.status == "CLOSED"
    assert t4.exit_reason == "TRAIL SL"
    assert t4.exit_price == pytest.approx(110.0)
    assert t4.pnl_points == pytest.approx(10.0)


class _StubFetcher:
    def __init__(self, df: pd.DataFrame) -> None:
        self._df = df

    def fetch_candles(self, symbol: str, timeframe: str = "1d", bars: int = 300) -> pd.DataFrame:
        return self._df

    def fetch_today_open(self, symbol: str, timezone: str = "Asia/Kolkata", today_date=None):
        return 100.0


def _test_bot_config(symbol: str = "RELIANCE.NS") -> BotConfig:
    return BotConfig(
        symbols=(symbol,),
        symbols_file="symbols.txt",
        timeframe="1d",
        history_bars=300,
        timezone="Asia/Kolkata",
        evening_scan_time="16:00",
        morning_entry_time="09:20",
        market=MarketConfig(),
        strategy=StrategyConfig(),
        gap_rules=GapRulesConfig(),
        paper=PaperConfig(),
        notifications=NotificationsConfig(),
        storage=StorageConfig(db_path=":memory:"),
        scheduler=SchedulerConfig(),
        secrets=SecretsConfig(),
    )


def test_restart_recovery_replays_missed_candles_and_no_duplicates() -> None:
    cfg = _test_bot_config("RELIANCE.NS")
    storage = TradeStorage(":memory:")
    sheets = SheetsWriter(cfg.secrets)
    notifier = TelegramNotifier(cfg.secrets)

    # Insert an OPEN trade entered on 2026-12-01, last processed was 2026-12-01
    trade = open_trade(
        _sample_signal("RELIANCE.NS"),
        capital=100000.0,
        paper_cfg=cfg.paper,
        entry_time="2026-12-01T09:20:00+05:30",
        trade_id="TRADE-RECOVER-1",
    )
    storage.insert_trade(trade)
    storage.set_last_processed_candle_time("RELIANCE.NS", "2026-12-01T00:00:00+05:30")

    # Missed candles: Dec 02 hits target (114), Dec 03 hits trailed SL (104)
    dates = pd.to_datetime(
        ["2026-12-01", "2026-12-02", "2026-12-03"]
    ).tz_localize("Asia/Kolkata")
    df = pd.DataFrame(
        {
            "open": [100.0, 102.0, 108.0],
            "high": [105.0, 114.0, 111.0],
            "low": [98.0, 100.0, 103.0],
            "close": [103.0, 112.0, 105.0],
            "volume": [1000, 1000, 1000],
        },
        index=dates,
    )

    bot = ReversalSwingBot(cfg, storage, _StubFetcher(df), sheets, notifier)
    now_after_close = pytz.timezone("Asia/Kolkata").localize(datetime(2026, 12, 3, 16, 0))
    bot.recover_on_startup(now=now_after_close)

    closed = storage.get_closed_trades()
    assert len(closed) == 1
    assert closed[0].id == "TRADE-RECOVER-1"
    assert closed[0].exit_reason == "TRAIL SL"
    assert closed[0].exit_price == pytest.approx(104.0)

    # Calling evening scan on the exact same candle must not duplicate anything
    bot.run_evening_scan(now=now_after_close)
    assert len(storage.get_all_trades()) == 1
    assert len(storage.get_pending_signals()) == 0
    storage.close()


def test_load_default_config_and_symbols() -> None:
    root = Path(__file__).resolve().parent.parent
    cfg = load_config(root / "config.yaml", env_path=None)
    assert cfg.timeframe == "1d"
    assert cfg.strategy.sl_buffer_atr_mult == 1.8
    assert cfg.strategy.target_rr == 1.2
    assert len(cfg.symbols) >= 90
    assert "RELIANCE.NS" in cfg.symbols


def test_railway_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path(__file__).resolve().parent.parent
    monkeypatch.setenv("DB_PATH", "/data/custom_paper.db")
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", '{"type": "service_account"}')
    monkeypatch.setenv("GOOGLE_SHEET_NAME", "My Paper Sheet")

    cfg = load_config(root / "config.yaml", env_path=None)
    assert cfg.storage.db_path == "/data/custom_paper.db"
    assert cfg.secrets.sheets_enabled is True
    assert "service_account" not in repr(cfg.secrets)


def test_compounding_and_non_compounding_sizing() -> None:
    sig = SignalEvent(
        symbol="TCS.NS",
        timeframe="1d",
        signal_time=pd.Timestamp("2026-12-03T00:00:00+05:30"),
        entry_price=100.0,
        initial_sl=90.0,
        target=112.0,
        risk_points=10.0,
        ema_slow=95.0,
        atr=2.77,
    )
    # 1% of 200,000 = 2,000 -> 200 shares, capped by 20% of 200,000 = 40,000 -> 400 shares (not capped)
    cfg_comp = PaperConfig(start_capital=100000.0, risk_per_trade_pct=1.0, compounding=True, max_position_pct=20.0)
    t_comp, reason1 = try_open_trade(sig, current_equity=200000.0, open_trades=[], paper_cfg=cfg_comp)
    assert reason1 is None and t_comp is not None
    assert t_comp.qty == 200
    assert t_comp.equity_before == 200000.0
    assert t_comp.risk_amount == pytest.approx(2000.0)

    # Compounding OFF: uses start_capital=100,000 -> 1% = 1,000 -> 100 shares
    cfg_flat = PaperConfig(start_capital=100000.0, risk_per_trade_pct=1.0, compounding=False, max_position_pct=20.0)
    t_flat, reason2 = try_open_trade(sig, current_equity=200000.0, open_trades=[], paper_cfg=cfg_flat)
    assert reason2 is None and t_flat is not None
    assert t_flat.qty == 100
    assert t_flat.equity_before == 100000.0


def test_position_cap_cash_check_and_insufficient_capital() -> None:
    # Tight SL (R=1.0) on entry=100 -> risk qty would be 1000 shares (100,000 value = 100%),
    # so max_position_pct=20% must cap it to 200 shares (20,000 value).
    sig = SignalEvent(
        symbol="INFY.NS",
        timeframe="1d",
        signal_time=pd.Timestamp("2026-12-03T00:00:00+05:30"),
        entry_price=100.0,
        initial_sl=99.0,
        target=101.2,
        risk_points=1.0,
        ema_slow=99.5,
        atr=0.5,
    )
    cfg = PaperConfig(start_capital=100000.0, risk_per_trade_pct=1.0, compounding=True, max_position_pct=20.0, max_open_trades=5)
    t1, r1 = try_open_trade(sig, current_equity=100000.0, open_trades=[], paper_cfg=cfg)
    assert r1 is None and t1 is not None
    assert t1.qty == 200

    # Cash check: if 99,950 is already tied up in open positions, available cash = 50 < 100 -> cancel!
    existing = open_trade(sig, capital=100000.0, paper_cfg=cfg)
    from dataclasses import replace
    big_open = replace(existing, entry_price=99950.0, qty=1, risk_points=1.0)
    t_cancel, reason = try_open_trade(sig, current_equity=100000.0, open_trades=[big_open], paper_cfg=cfg)
    assert t_cancel is None
    assert reason == "insufficient capital"


def test_realized_equity_peak_and_max_drawdown() -> None:
    storage = TradeStorage(":memory:")
    sig = _sample_signal("RELIANCE.NS")
    cfg = PaperConfig(start_capital=100000.0)

    # Trade 1: +20,000 -> equity = 120,000 (peak = 120,000)
    t1 = open_trade(sig, capital=100000.0, paper_cfg=cfg, entry_time="2026-12-01", trade_id="T1")
    from dataclasses import replace
    t1_closed = replace(t1, status="CLOSED", exit_time="2026-12-02", exit_price=120.0, exit_reason="TRAIL SL", pnl_points=20.0, pnl_r=2.0, pnl_amount=20000.0)
    storage.insert_trade(t1_closed)
    eq1 = storage.recalculate_and_store_equity(100000.0)
    assert eq1 == pytest.approx(120000.0)

    # Trade 2: -12,000 -> equity = 108,000 -> drawdown from 120,000 = 10.0%
    t2 = open_trade(sig, capital=120000.0, paper_cfg=cfg, entry_time="2026-12-03", trade_id="T2")
    t2_closed = replace(t2, status="CLOSED", exit_time="2026-12-04", exit_price=90.0, exit_reason="SL HIT", pnl_points=-10.0, pnl_r=-1.0, pnl_amount=-12000.0)
    storage.insert_trade(t2_closed)
    eq2 = storage.recalculate_and_store_equity(100000.0)
    assert eq2 == pytest.approx(108000.0)

    stats = compute_trade_stats(storage.get_closed_trades(), start_capital=100000.0)
    assert stats.current_equity == pytest.approx(108000.0)
    assert stats.peak_equity == pytest.approx(120000.0)
    assert stats.max_drawdown_pct == pytest.approx(10.0)
    assert stats.total_return_pct == pytest.approx(8.0)
    assert "Equity Before Trade" in TRADES_HEADERS
    assert "Risk Amount" in TRADES_HEADERS
    assert "Equity After Trade" in TRADES_HEADERS
    storage.close()
