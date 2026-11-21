"""
ATLAS V2 - Scheduling & Automation Module (Google Sheets Only Architecture)
Orchestrates the complete automated trading pipeline:
1. Market holiday and weekend filtering via NSEMarketCalendar
2. Daily market data collection & validation
3. Scanner signal generation
4. Position management & exit executions
5. Signal execution at next session open
6. Equity snapshots
7. Google Sheets synchronization (Sole Database)
8. Performance reporting (Daily & Weekly)
9. Real-time Telegram notification delivery
Includes APScheduler integration (Asia/Kolkata timezone) and Windows 10 Task Scheduler generation.
"""

import sys
import logging
from datetime import datetime, date
from typing import Dict, Any, Optional
import pytz
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from config.settings import CONFIG
from modules.google_sheets import GoogleSheetsStorage
from modules.market_calendar import NSEMarketCalendar
from modules.data_collector import MarketDataCollector
from modules.strategy import TrendBreakoutStrategy
from modules.paper_trader import PaperTradingEngine
from modules.reporting import PerformanceReporter
from modules.telegram_notifier import TelegramNotifier

logger = logging.getLogger("ATLAS.SCHEDULER")


class AtlasScheduler:
    """Coordinates daily pipeline workflows, Google Sheets persistence, and Telegram alerts."""

    def __init__(
        self,
        storage: Optional[GoogleSheetsStorage] = None,
        notifier: Optional[TelegramNotifier] = None,
        calendar: Optional[NSEMarketCalendar] = None
    ):
        self.storage = storage or GoogleSheetsStorage()
        self.calendar = calendar or NSEMarketCalendar()
        self.collector = MarketDataCollector(self.storage)
        self.strategy = TrendBreakoutStrategy(storage=self.storage)
        self.trader = PaperTradingEngine(storage=self.storage)
        self.reporter = PerformanceReporter(self.storage)
        self.notifier = notifier or TelegramNotifier()
        self.timezone = pytz.timezone(CONFIG.timezone)

    def run_daily_pipeline(self, target_date: Optional[str] = None) -> Dict[str, Any]:
        """
        Executes one complete end-to-end paper trading pipeline cycle:
        Holiday Check -> Collect Data -> Scan Universe -> Exit Positions -> Execute Entries -> Snapshot -> Telegram -> Verify.
        """
        run_date = target_date or datetime.now(self.timezone).strftime("%Y-%m-%d")
        logger.info("=======================================================")
        logger.info("STARTING ATLAS V2 DAILY PIPELINE FOR DATE: %s", run_date)
        logger.info("=======================================================")

        # Step 0: Check NSE Market Calendar (Holidays & Weekends)
        run_dt = datetime.strptime(run_date, "%Y-%m-%d").date()
        if not self.calendar.is_trading_day(run_dt):
            reason = self.calendar.get_holiday_reason(run_dt) or "Non-trading day"
            msg = f"NSE Market is closed on {run_date} ({reason}). Skipping trading pipeline."
            logger.info(msg)
            self.notifier.notify_no_trade_day(run_date, f"Market closed: {reason}")
            return {"date": run_date, "status": "MARKET_CLOSED", "reason": reason}

        # Idempotency check: Don't repeat if already successfully completed today
        if self.storage.has_execution_completed(run_date, "DAILY_PIPELINE"):
            msg = f"Daily paper trading pipeline for {run_date} has already COMPLETED today. Skipping duplicate execution."
            logger.info(msg)
            return {"date": run_date, "status": "ALREADY_COMPLETED", "message": msg}

        # Track execution lifecycle
        exec_id = self.storage.start_execution(run_date, "DAILY_PIPELINE")
        telegram_status = "PENDING"
        pipeline_summary = {"execution_id": exec_id, "date": run_date, "status": "IN_PROGRESS"}

        try:
            # Event 1: Notify scan started
            self.notifier.notify_scan_started(run_date)

            # Step 1: Collect / Update Market Data
            logger.info("Step 1: Updating daily market data...")
            data_res = self.collector.collect_all_data(period="1mo" if target_date else "3mo")
            pipeline_summary["data_collection"] = data_res

            if data_res.get("failed_tickers"):
                for fail_sym in data_res["failed_tickers"]:
                    self.notifier.notify_data_warning(fail_sym, "Download failed or insufficient candle data")

            # Step 2: Manage Open Positions (Evaluate Exits against today's candle)
            logger.info("Step 2: Evaluating open positions for exits...")
            exited_trades = self.trader.evaluate_and_exit_positions(current_date=run_date)
            pipeline_summary["exited_trades_count"] = len(exited_trades)

            # Notify exits
            for closed in exited_trades:
                self.notifier.notify_trade_exited(closed)

            # Step 3: Scan Universe for New Breakout Setups
            logger.info("Step 3: Scanning Nifty 50 universe for trend + breakout setups...")
            signals = self.strategy.scan_universe(date=run_date)
            buy_signals = [s for s in signals if s["signal"] == "BUY"]
            pipeline_summary["signals_scanned"] = len(signals)
            pipeline_summary["buy_signals_count"] = len(buy_signals)

            # Event 2: Notify scan completed
            self.notifier.notify_scan_completed(run_date, len(signals), len(buy_signals))

            if buy_signals:
                self.notifier.notify_buy_signals(buy_signals)
            else:
                self.notifier.notify_no_trade_day(run_date, "No stocks met strict 20D breakout + volume surge conditions")

            # Step 4: Process Signal Entries (Enter pending signals on today's Open)
            logger.info("Step 4: Checking pending signals to enter on today's Open...")
            signals_df = self.storage.get_latest_signals()
            entered_trades = []
            if not signals_df.empty:
                prior_signals = signals_df[(signals_df["Date"] < run_date) & (signals_df["Signal"] == "BUY")]
                if not prior_signals.empty:
                    prior_date = prior_signals["Date"].max()
                    entered_trades = self.trader.process_new_signals(
                        signal_date=prior_date,
                        next_session_date=run_date
                    )

            pipeline_summary["entered_trades_count"] = len(entered_trades)
            for new_trade in entered_trades:
                self.notifier.notify_trade_opened(new_trade)

            # Step 5: Record Daily Equity Snapshot & Sync Dashboard
            logger.info("Step 5: Updating portfolio equity snapshot in Google Sheets...")
            snapshot = self.trader.update_daily_equity_snapshot(date=run_date)
            pipeline_summary["equity_snapshot"] = snapshot

            # Step 6: Daily Reporting
            logger.info("Step 6: Generating performance report...")
            report_text = self.reporter.generate_daily_summary()
            print("\n" + report_text + "\n")

            # Step 7: Telegram EOD Portfolio Summary
            completed = self.storage.get_completed_trades()
            pnls = [t["net_pnl"] for t in completed]
            wins = [p for p in pnls if p > 0]
            losses = [p for p in pnls if p < 0]
            win_rate = (len(wins) / len(completed) * 100.0) if completed else 0.0
            profit_factor = (sum(wins) / abs(sum(losses))) if losses and sum(losses) != 0 else (99.0 if wins else 0.0)

            summary_payload = {
                "date": run_date,
                "starting_capital": snapshot["starting_capital"],
                "total_equity": snapshot["total_equity"],
                "available_cash": snapshot["available_cash"],
                "realized_pnl": snapshot["realized_pnl"],
                "unrealized_pnl": snapshot["unrealized_pnl"],
                "net_pnl": snapshot["net_pnl"],
                "return_pct": round((snapshot["net_pnl"] / snapshot["starting_capital"]) * 100.0, 2),
                "open_positions_count": snapshot["open_positions_count"],
                "win_rate": win_rate,
                "profit_factor": profit_factor,
                "drawdown": snapshot["drawdown"]
            }

            tg_sent = self.notifier.notify_daily_portfolio_summary(summary_payload)
            telegram_status = "SENT" if tg_sent else "SKIPPED_OR_FAILED"

            # Step 8: Complete and verify execution in Google Sheets
            exec_details = f"Entered: {len(entered_trades)}, Exited: {len(exited_trades)}, Equity: ₹{snapshot['total_equity']:.2f}"
            verified = self.storage.complete_execution(exec_id, details=exec_details, telegram_status=telegram_status)

            pipeline_summary["status"] = "COMPLETED" if verified else "COMPLETED_UNVERIFIED"
            self.storage.log_event("SCHEDULER", "PIPELINE_COMPLETE", "SUCCESS", f"Cycle completed for {run_date}")
            logger.info("DAILY PIPELINE COMPLETED AND VERIFIED FOR %s", run_date)

        except Exception as e:
            pipeline_summary["status"] = "FAILED"
            pipeline_summary["error"] = str(e)
            logger.error("FATAL: Pipeline execution failed on %s: %s", run_date, str(e), exc_info=True)
            self.storage.fail_execution(exec_id, str(e), telegram_status="FAILED")
            self.storage.log_event("SCHEDULER", "PIPELINE_FAIL", "ERROR", str(e))
            self.notifier.notify_system_error(str(e), module="PIPELINE")

        return pipeline_summary

    def run_weekly_reporting(self, as_of_date: Optional[str] = None) -> Dict[str, Any]:
        """Generates weekly performance summary and delivers Friday EOD Telegram report."""
        ref_date = as_of_date or datetime.now(self.timezone).strftime("%Y-%m-%d")
        logger.info("Generating weekly performance summary report for %s...", ref_date)
        report_text, summary = self.reporter.generate_weekly_summary(as_of_date=ref_date)
        print("\n" + report_text + "\n")
        self.notifier.notify_weekly_performance(summary)
        self.storage.log_event("SCHEDULER", "WEEKLY_REPORT", "SUCCESS", f"Weekly report generated as of {ref_date}")
        return summary

    def build_scheduler(self, blocking: bool = True, hour: int = 16, minute: int = 15):
        """Builds APScheduler instance configured for Mon-Fri daily run and Friday weekly report."""
        sched = BlockingScheduler(timezone=self.timezone) if blocking else BackgroundScheduler(timezone=self.timezone)

        daily_trigger = CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute, timezone=self.timezone)
        sched.add_job(
            self.run_daily_pipeline,
            trigger=daily_trigger,
            id="atlas_v2_daily_job",
            name="ATLAS V2 Daily Trading Pipeline",
            misfire_grace_time=3600
        )

        weekly_trigger = CronTrigger(day_of_week="fri", hour=16, minute=45, timezone=self.timezone)
        sched.add_job(
            self.run_weekly_reporting,
            trigger=weekly_trigger,
            id="atlas_v2_weekly_job",
            name="ATLAS V2 Weekly Performance Report",
            misfire_grace_time=3600
        )

        return sched

    def start_scheduler(self, hour: int = 16, minute: int = 15) -> None:
        """Starts blocking scheduler."""
        scheduler = self.build_scheduler(blocking=True, hour=hour, minute=minute)
        logger.info("APScheduler initialized: Scheduled Mon-Fri at %02d:%02d IST, Fri 16:45 IST.", hour, minute)
        print(f"[*] ATLAS V2 Scheduler Active: Mon-Fri {hour:02d}:{minute:02d} IST | Fri 16:45 IST Weekly.")
        print("[*] Press Ctrl+C to stop.")

        try:
            scheduler.start()
        except (KeyboardInterrupt, SystemExit):
            logger.info("Scheduler stopped by user.")

    @staticmethod
    def get_windows_task_command(hour: int = 16, minute: int = 15) -> str:
        """Generates Windows Task Scheduler command to automate execution on Windows 10."""
        python_exe = sys.executable
        main_py = str(CONFIG.base_dir / "main.py")
        time_str = f"{hour:02d}:{minute:02d}"

        cmd = (
            f'schtasks /create /tn "AtlasV2_DailyPaperTrading" '
            f'/tr "\"{python_exe}\" \"{main_py}\" --mode paper" '
            f'/sc weekly /d MON,TUE,WED,THU,FRI /st {time_str} /ru "%USERNAME%" /f'
        )
        return cmd
