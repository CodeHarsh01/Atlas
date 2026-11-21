"""
ATLAS V2 - Main CLI Entry Point
Automated Nifty 50 Swing Paper Trading System.
Supports modular execution: collect, scan, backtest, paper, sync, report, status, and schedule.
"""

import sys
import argparse
import logging
from datetime import datetime
from config.settings import CONFIG
from modules.database import DatabaseManager
from modules.data_collector import MarketDataCollector
from modules.strategy import TrendBreakoutStrategy
from modules.paper_trader import PaperTradingEngine
from modules.backtester import HistoricalBacktester
from modules.google_sheets import GoogleSheetsSync
from modules.reporting import PerformanceReporter
from modules.scheduler import AtlasScheduler


def setup_logging():
    """Configures console and file loggers."""
    log_format = "%(asctime)s [%(levelname)s] [%(name)s]: %(message)s"
    logging.basicConfig(
        level=getattr(logging, CONFIG.log_level.upper(), logging.INFO),
        format=log_format,
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(str(CONFIG.log_file), encoding="utf-8")
        ]
    )


def handle_collect(args, db):
    collector = MarketDataCollector(db)
    print(f"\n[*] Collecting market data (Period: {args.period})...")
    res = collector.collect_all_data(period=args.period)
    print("\n[+] Data Collection Completed:")
    print(f"    - Status: {res['status']}")
    print(f"    - Saved Rows: {res['total_rows_saved']}")
    print(f"    - Success: {res['successful']}/{res['total_requested']}")
    print(f"    - Duration: {res['duration_seconds']}s")
    if res['failed_tickers']:
        print(f"    - Failed Tickers: {res['failed_tickers']}")


def handle_scan(args, db):
    strategy = TrendBreakoutStrategy(db_manager=db)
    target_date = args.date or None
    print(f"\n[*] Scanning Nifty 50 constituents for signals (Date: {target_date or 'latest available'})...")
    results = strategy.scan_universe(date=target_date)
    buy_signals = [s for s in results if s["signal"] == "BUY"]

    print(f"\n[+] Universe Scan Summary ({len(results)} stocks analyzed):")
    print(f"    - BUY Signals Generated: {len(buy_signals)}")
    if buy_signals:
        print("\n    Eligible Opportunities (Ranked):")
        for s in buy_signals:
            print(f"    * {s['symbol']} ({s['company']}): Close=₹{s['close']:.2f}, RSI={s['rsi']:.1f}, 20D High=₹{s['breakout_level']:.2f}, Score={s['ranking_score']:.2f}")
    else:
        print("    - No stocks meet all conditions. Zero trades forced; capital safely parked in cash.")


def handle_backtest(args, db):
    backtester = HistoricalBacktester(db_manager=db)
    print(f"\n[*] Running Historical Backtest (Dates: {args.start_date or 'auto'} to {args.end_date or 'auto'})...")
    report = backtester.run_simulation(start_date=args.start_date, end_date=args.end_date)
    om = report["overall_metrics"]
    im = report["in_sample_metrics"]
    osm = report["out_sample_metrics"]

    print("\n" + "=" * 76)
    print("                      ATLAS V2 - HISTORICAL BACKTEST REPORT                ")
    print("=" * 76)
    print(f" Testing Window     : {report['period_start']} to {report['period_end']} ({report['total_sessions']} sessions)")
    print(f" Out-of-Sample Date : From {report['split_date']} onwards")
    print(f" Starting Capital   : ₹{report['starting_capital']:,.2f}")
    print(f" Benchmark (^NSEI)  : {report['benchmark_return_pct']:+.2f}%")
    print("-" * 76)
    print(" [OVERALL PERFORMANCE]")
    print(f" Total Trades       : {om['total_trades']} | Win Rate: {om['win_rate']:.2f}% | Profit Factor: {om['profit_factor']:.2f}")
    print(f" Total Net Return   : {om['total_return_pct']:+.2f}% (Net P&L: ₹{om['net_pnl']:+,.2f})")
    print(f" Max Drawdown       : {om['max_drawdown_pct']:.2f}% | Market Exposure: {om['exposure_pct']:.1f}%")
    print(f" Avg Win / Avg Loss : ₹{om['avg_win']:+.2f} / ₹{om['avg_loss']:.2f} | Avg Holding: {om['avg_holding_days']:.1f} days")
    print("-" * 76)
    print(" [CHRONOLOGICAL TRAIN / TEST SPLIT]")
    print(f" In-Sample (Train)  : {im['total_trades']} trades | Return: {im['total_return_pct']:+.2f}% | Win Rate: {im['win_rate']:.1f}% | PF: {im['profit_factor']:.2f}")
    print(f" Out-of-Sample(Test): {osm['total_trades']} trades | Return: {osm['total_return_pct']:+.2f}% | Win Rate: {osm['win_rate']:.1f}% | PF: {osm['profit_factor']:.2f}")
    print("=" * 76)


def handle_paper(args, db):
    scheduler = AtlasScheduler(db)
    print(f"\n[*] Executing Paper Trading Cycle (Date: {args.date or 'today'})...")
    res = scheduler.run_daily_pipeline(target_date=args.date)
    print(f"\n[+] Paper Trading Cycle Complete: Status = {res.get('status')}")


def handle_sync(args, db):
    gsheets = GoogleSheetsSync(db_manager=db)
    print("\n[*] Synchronizing local records with Google Sheets...")
    res = gsheets.sync_all()
    print(f"\n[+] Sync Result: {res}")


def handle_report(args, db):
    reporter = PerformanceReporter(db)
    report_text = reporter.generate_daily_summary()
    print("\n" + report_text + "\n")


def handle_status(args, db):
    reporter = PerformanceReporter(db)
    collector = MarketDataCollector(db)
    report_text = reporter.generate_daily_summary()
    print("\n" + report_text)

    coverage = collector.get_data_coverage_stats()
    healthy = (coverage["Status"] == "HEALTHY").sum()
    print(f"\n[*] Local Market Data Coverage: {healthy}/{len(coverage)} stocks healthy.")
    latest_date = db.get_latest_market_date()
    print(f"[*] Last Market Data Date in DB: {latest_date or 'No data'}")
    print(f"[*] Authoritative SQLite DB: {CONFIG.db_path}\n")


def handle_schedule(args, db):
    scheduler = AtlasScheduler(db)
    print("\n[*] Starting ATLAS V2 automated scheduler...")
    scheduler.start_scheduler()


def main():
    setup_logging()
    db = DatabaseManager()

    parser = argparse.ArgumentParser(
        description="ATLAS V2 - Automated Nifty 50 Swing Paper Trading System",
        formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--mode",
        choices=["collect", "scan", "backtest", "paper", "sync", "report", "status", "schedule"],
        required=True,
        help="System execution mode"
    )
    parser.add_argument("--date", type=str, default=None, help="Target date in YYYY-MM-DD format")
    parser.add_argument("--period", type=str, default="3y", help="Historical data period (e.g. 1mo, 6mo, 1y, 2y, 3y)")
    parser.add_argument("--start-date", type=str, default=None, help="Simulation start date (YYYY-MM-DD)")
    parser.add_argument("--end-date", type=str, default=None, help="Simulation end date (YYYY-MM-DD)")

    args = parser.parse_args()

    mode_map = {
        "collect": handle_collect,
        "scan": handle_scan,
        "backtest": handle_backtest,
        "paper": handle_paper,
        "sync": handle_sync,
        "report": handle_report,
        "status": handle_status,
        "schedule": handle_schedule
    }

    handler = mode_map.get(args.mode)
    if handler:
        handler(args, db)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
