"""
Unit tests for server health endpoints and weekly reporting.
Validates the HTTP /health probe and weekly summary calculations.
"""

import json
import socket
import threading
from http.server import HTTPServer
import urllib.request
import pytest

from server import AtlasHealthHandler
from health_check import check_health
from modules.reporting import PerformanceReporter


def get_free_port():
    """Finds an available TCP port for ephemeral test server."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('', 0))
        return s.getsockname()[1]


def test_server_health_handler_and_probe():
    port = get_free_port()
    server = HTTPServer(("127.0.0.1", port), AtlasHealthHandler)

    # Start test server thread
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    try:
        # 1. Test GET /health
        url = f"http://127.0.0.1:{port}/health"
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["status"] == "healthy"
            assert data["service"] == "atlas-v2"
            assert data["database"] == "Google Sheets (Sole Source of Truth)"

        # 2. Test GET / status page
        url_status = f"http://127.0.0.1:{port}/status"
        with urllib.request.urlopen(url_status, timeout=5) as resp:
            assert resp.status == 200
            content = resp.read().decode("utf-8")
            assert "ATLAS V2 Paper Trading Server" in content

        # 3. Test check_health function
        exit_code = check_health(port=port, timeout=5)
        assert exit_code == 0

    finally:
        server.shutdown()
        server.server_close()


def test_weekly_reporting_summary():
    class DummyStorage:
        def get_portfolio_state(self):
            return {
                "starting_capital": 10000.0,
                "available_cash": 9500.0,
                "total_equity": 10250.0,
                "realized_pnl": 250.0,
                "unrealized_pnl": 0.0,
                "open_positions": []
            }

        def get_completed_trades(self):
            return [
                {
                    "trade_id": "TRD_0001",
                    "symbol": "RELIANCE.NS",
                    "net_pnl": 300.0,
                    "exit_date": "2026-11-20"
                },
                {
                    "trade_id": "TRD_0002",
                    "symbol": "TCS.NS",
                    "net_pnl": -50.0,
                    "exit_date": "2026-11-19"
                }
            ]

        def get_market_data(self, sym):
            import pandas as pd
            return pd.DataFrame()

    reporter = PerformanceReporter(storage=DummyStorage())
    # Specify as_of_date as Friday 2026-11-20
    text, summary = reporter.generate_weekly_summary(as_of_date="2026-11-20")

    assert summary["weekly_trades_count"] == 2
    assert summary["weekly_realized_pnl"] == 250.0
    assert summary["weekly_win_rate"] == 50.0
    assert summary["best_trade"]["symbol"] == "RELIANCE.NS"
    assert "WEEKLY PERFORMANCE & RISK AUDIT" in text
