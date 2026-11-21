"""
ATLAS V2 - Cloud Daemon Server
Provides a headless background service with:
1. Lightweight HTTP server for health checks (/health)
2. Automated APScheduler in Asia/Kolkata timezone (Daily EOD 16:15 IST, Weekly Friday 16:45 IST)
3. Google Sheets as sole persistent storage
4. Telegram notifications on server startup, recovery, and daily cycles
5. Graceful SIGTERM/SIGINT shutdown handling
"""

import os
import sys
import time
import json
import signal
import logging
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime
from typing import Optional
import pytz

from config.settings import CONFIG
from modules.google_sheets import GoogleSheetsStorage
from modules.scheduler import AtlasScheduler
from modules.telegram_notifier import TelegramNotifier

logger = logging.getLogger("ATLAS.SERVER")

START_TIME = time.time()
SCHEDULER_INSTANCE: Optional[AtlasScheduler] = None
APS_SCHEDULER = None


class AtlasHealthHandler(BaseHTTPRequestHandler):
    """Handles health check and status probes for containerized cloud deployments."""

    def do_GET(self):
        if self.path in ("/health", "/healthz"):
            self.handle_health()
        elif self.path in ("/", "/status"):
            self.handle_status()
        else:
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": "Not Found"}).encode("utf-8"))

    def handle_health(self):
        """Returns JSON health diagnostics for container monitoring."""
        try:
            uptime = time.time() - START_TIME
            tz = pytz.timezone(CONFIG.timezone)
            now_str = datetime.now(tz).isoformat()

            # Inspect storage connectivity safely
            storage = SCHEDULER_INSTANCE.storage if SCHEDULER_INSTANCE else GoogleSheetsStorage()
            open_pos = storage.get_open_positions()

            last_exec_date = storage.get_latest_market_date()

            health_payload = {
                "status": "healthy",
                "service": "atlas-v2",
                "version": "2.0.0",
                "timestamp": now_str,
                "uptime_seconds": round(uptime, 1),
                "timezone": CONFIG.timezone,
                "database": "Google Sheets (Sole Source of Truth)",
                "sheet_name": CONFIG.google_sheet_name,
                "scheduler_active": APS_SCHEDULER.running if APS_SCHEDULER else False,
                "open_positions_count": len(open_pos),
                "last_market_date": last_exec_date or "None",
                "paper_trading_only": True
            }

            resp_bytes = json.dumps(health_payload, indent=2).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp_bytes)))
            self.end_headers()
            self.wfile.write(resp_bytes)

        except Exception as e:
            logger.error("Error generating health response: %s", e)
            err_payload = json.dumps({"status": "unhealthy", "error": str(e)}).encode("utf-8")
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(err_payload)

    def handle_status(self):
        """Returns overview page for browser or dashboard inspection."""
        uptime = time.time() - START_TIME
        html_content = f"""<!DOCTYPE html>
<html>
<head>
    <title>ATLAS V2 - Cloud Paper Trading System</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #0f172a; color: #f8fafc; padding: 2rem; margin: 0; }}
        .card {{ background: #1e293b; border-radius: 8px; padding: 2rem; max-width: 650px; margin: 0 auto; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.5); }}
        h1 {{ color: #38bdf8; margin-top: 0; }}
        .badge {{ background: #059669; color: white; padding: 4px 10px; border-radius: 9999px; font-weight: bold; font-size: 0.85rem; display: inline-block; }}
        .row {{ display: flex; justify-content: space-between; padding: 8px 0; border-bottom: 1px solid #334155; }}
        .label {{ color: #94a3b8; }}
        .val {{ font-weight: 500; font-family: monospace; }}
        a {{ color: #38bdf8; text-decoration: none; }}
    </style>
</head>
<body>
    <div class="card">
        <h1>ATLAS V2 Paper Trading Server</h1>
        <div style="margin-bottom: 1.5rem;"><span class="badge">SYSTEM ONLINE</span></div>
        <div class="row"><span class="label">Architecture</span><span class="val">Google Sheets Sole Source of Truth</span></div>
        <div class="row"><span class="label">Google Sheet</span><span class="val">{CONFIG.google_sheet_name}</span></div>
        <div class="row"><span class="label">Trading Mode</span><span class="val">STRICT PAPER TRADING (Long-Only)</span></div>
        <div class="row"><span class="label">Schedule</span><span class="val">Mon-Fri 16:15 IST | Fri 16:45 IST</span></div>
        <div class="row"><span class="label">Timezone</span><span class="val">{CONFIG.timezone}</span></div>
        <div class="row"><span class="label">Uptime</span><span class="val">{uptime:.1f} seconds</span></div>
        <div class="row"><span class="label">Health API</span><span class="val"><a href="/health">/health</a></span></div>
    </div>
</body>
</html>"""
        resp_bytes = html_content.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(resp_bytes)))
        self.end_headers()
        self.wfile.write(resp_bytes)

    def log_message(self, format, *args):
        # Mute standard access log spam; only log errors or health fails
        if args and str(args[1]) != "200":
            logger.warning("%s - %s", self.address_string(), format % args)


def run_server(port: Optional[int] = None):
    """Initializes and runs the ATLAS V2 cloud daemon."""
    global SCHEDULER_INSTANCE, APS_SCHEDULER

    server_port = port or int(os.environ.get("PORT", "8080"))
    server_host = os.environ.get("HOST", "0.0.0.0")

    storage = GoogleSheetsStorage()
    notifier = TelegramNotifier()
    SCHEDULER_INSTANCE = AtlasScheduler(storage=storage, notifier=notifier)

    # Initialize APScheduler in background thread
    APS_SCHEDULER = SCHEDULER_INSTANCE.build_scheduler(blocking=False, hour=16, minute=15)
    APS_SCHEDULER.start()
    logger.info("APScheduler background service started successfully.")

    # Initialize HTTP server for health checking
    httpd = HTTPServer((server_host, server_port), AtlasHealthHandler)
    logger.info("HTTP Health Server listening on %s:%d", server_host, server_port)

    # Deliver startup notification
    notifier.notify_server_started({
        "host": server_host,
        "port": server_port,
        "timezone": CONFIG.timezone,
        "sheet_name": CONFIG.google_sheet_name
    })

    # Graceful shutdown handler
    def shutdown_handler(signum, frame):
        logger.info("Termination signal received (%s). Initiating graceful shutdown...", signum)
        if APS_SCHEDULER and APS_SCHEDULER.running:
            APS_SCHEDULER.shutdown(wait=False)
        httpd.shutdown()
        logger.info("ATLAS V2 Server shutdown complete.")
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown_handler)
    signal.signal(signal.SIGTERM, shutdown_handler)

    print(f"\n=======================================================")
    print(f"[*] ATLAS V2 Cloud Server Active")
    print(f"[*] Health Probe : http://{server_host}:{server_port}/health")
    print(f"[*] Schedule     : Mon-Fri 16:15 IST | Fri 16:45 IST")
    print(f"[*] Timezone     : {CONFIG.timezone}")
    print(f"[*] Persistent DB: Google Sheets ('{CONFIG.google_sheet_name}')")
    print(f"=======================================================\n")

    try:
        httpd.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    run_server()
