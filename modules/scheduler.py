"""
ATLAS V2 - Scheduling & Automation Module
Orchestrates the complete automated trading pipeline:
1. Daily market data collection
2. Scanner signal generation
3. Position management & exit executions
4. Signal execution at next session open
5. Equity snapshots
6. Google Sheets synchronization
7. Performance reporting
Includes APScheduler integration (Asia/Kolkata timezone) and Windows 10 Task Scheduler generation.
"""

import sys
import logging
from datetime import datetime
from typing import Dict, Any, Optional
import pytz
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from config.settings import CONFIG
from modules.database import DatabaseManager
from modules.data_collector import MarketDataCollector
from modules.strategy import TrendBreakoutStrategy
from modules.paper_trader import PaperTradingEngine
from modules.google_sheets import GoogleSheetsSync
from modules.reporting import PerformanceReporter

logger = logging.getLogger("ATLAS.SCHEDULER")


class AtlasScheduler:
    """Coordinates daily pipeline workflows and automated scheduling."""

    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager()
        self.collector = MarketDataCollector(self.db)
        self.strategy = TrendBreakoutStrategy(db_manager=self.db)
        self.trader = PaperTradingEngine(db_manager=self.db)
        self.gsheets = GoogleSheetsSync(db_manager=self.db)
        self.reporter = PerformanceReporter(self.db)
        self.timezone = pytz.timezone(CONFIG.timezone)

    def run_daily_pipeline(self, target_date: Optional[str] = None) -> Dict[str, Any]:
        """
        Executes one complete end-to-end paper trading pipeline cycle:
        Collect Data -> Scan Universe -> Exit Positions -> Execute Entries -> Snapshot -> Sync -> Report.
        """
        run_date = target_date or datetime.now(self.timezone).strftime("%Y-%m-%d")
        logger.info("=======================================================")
        logger.info("STARTING ATLAS V2 DAILY PIPELINE FOR DATE: %s", run_date)
        logger.info("=======================================================")

        pipeline_summary = {"date": run_date, "status": "IN_PROGRESS"}

        try:
            # 1. Collect / Update Market Data
            logger.info("Step 1: Updating daily market data...")
            data_res = self.collector.collect_all_data(period="1mo" if target_date else "3mo")
            pipeline_summary["data_collection"] = data_res

            # 2. Manage Open Positions (Evaluate Exits against today's candle)
            logger.info("Step 2: Evaluating open positions for exits...")
            exited_trades = self.trader.evaluate_and_exit_positions(current_date=run_date)
            pipeline_summary["exited_trades_count"] = len(exited_trades)

            # 3. Scan Universe for New Breakout Setups
            logger.info("Step 3: Scanning Nifty 50 universe for trend + breakout setups...")
            signals = self.strategy.scan_universe(date=run_date)
            buy_signals = [s for s in signals if s["signal"] == "BUY"]
            pipeline_summary["signals_scanned"] = len(signals)
            pipeline_summary["buy_signals_count"] = len(buy_signals)

            # 4. Process Signal Entries (if prior day generated signals ready to enter today)
            logger.info("Step 4: Checking pending signals to enter on today's Open...")
            # Check if there were BUY signals on prior trading session
            with self.db.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT DISTINCT date FROM signals WHERE date < ? AND signal = 'BUY' ORDER BY date DESC LIMIT 1",
                    (run_date,)
                )
                row = cursor.fetchone()
                prior_signal_date = row[0] if row else None

            entered_trades = []
            if prior_signal_date:
                entered_trades = self.trader.process_new_signals(
                    signal_date=prior_signal_date,
                    next_session_date=run_date
                )
            pipeline_summary["entered_trades_count"] = len(entered_trades)

            # 5. Record Daily Equity Snapshot
            logger.info("Step 5: Updating portfolio equity snapshot...")
            snapshot = self.trader.update_daily_equity_snapshot(date=run_date)
            pipeline_summary["equity_snapshot"] = snapshot

            # 6. Synchronize with Google Sheets
            logger.info("Step 6: Synchronizing records with Google Sheets...")
            sync_res = self.gsheets.sync_all()
            pipeline_summary["google_sheets_sync"] = sync_res

            # 7. Generate Daily Report
            logger.info("Step 7: Generating performance report...")
            report_text = self.reporter.generate_daily_summary()
            print("\n" + report_text + "\n")

            pipeline_summary["status"] = "SUCCESS"
            self.db.record_run(run_date, "DAILY_PIPELINE", "SUCCESS", f"Entered: {len(entered_trades)}, Exited: {len(exited_trades)}")
            self.db.log_event("SCHEDULER", "PIPELINE_COMPLETE", "SUCCESS", f"Cycle completed for {run_date}")
            logger.info("DAILY PIPELINE COMPLETED SUCCESSFULLY FOR %s", run_date)

        except Exception as e:
            pipeline_summary["status"] = "ERROR"
            pipeline_summary["error"] = str(e)
            logger.error("FATAL: Pipeline execution failed on %s: %s", run_date, str(e), exc_info=True)
            self.db.record_run(run_date, "DAILY_PIPELINE", "FAILED", str(e))
            self.db.log_event("SCHEDULER", "PIPELINE_FAIL", "ERROR", str(e))

        return pipeline_summary

    def start_scheduler(self, hour: int = 16, minute: int = 15) -> None:
        """
        Starts APScheduler blocking scheduler.
        Runs Monday through Friday at specified IST time (default 16:15 IST, post NSE close).
        """
        scheduler = BlockingScheduler(timezone=self.timezone)
        # Mon-Fri at 16:15 IST
        trigger = CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute, timezone=self.timezone)

        scheduler.add_job(
            self.run_daily_pipeline,
            trigger=trigger,
            id="atlas_v2_daily_job",
            name="ATLAS V2 Daily Trading Pipeline",
            misfire_grace_time=3600
        )

        logger.info("APScheduler initialized: Scheduled Mon-Fri at %02d:%02d IST.", hour, minute)
        print(f"[*] ATLAS V2 Scheduler Active: Running Monday-Friday at {hour:02d}:{minute:02d} IST.")
        print("[*] Press Ctrl+C to stop.")

        try:
            scheduler.start()
        except (KeyboardInterrupt, SystemExit):
            logger.info("Scheduler stopped by user.")

    @staticmethod
    def get_windows_task_command(hour: int = 16, minute: int = 15) -> str:
        """
        Generates Windows Task Scheduler schtasks command to automate execution on Windows 10.
        """
        python_exe = sys.executable
        main_py = str(CONFIG.base_dir / "main.py")
        time_str = f"{hour:02d}:{minute:02d}"

        cmd = (
            f'schtasks /create /tn "AtlasV2_DailyPaperTrading" '
            f'/tr "\"{python_exe}\" \"{main_py}\" --mode paper" '
            f'/sc weekly /d MON,TUE,WED,THU,FRI /st {time_str} /ru "%USERNAME%" /f'
        )
        return cmd
