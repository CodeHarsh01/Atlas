"""
Unit Tests for Telegram Notification Module.
Validates message formatting, HTML escaping, network failure resilience,
retry backoff, and duplicate notification suppression.
"""

import pytest
from unittest.mock import patch, MagicMock
import requests

from config.settings import TradingConfig
from modules.telegram_notifier import TelegramNotifier


@pytest.fixture
def mock_config():
    return TradingConfig(
        telegram_bot_token="123456789:ABCDefGhIJKlmNoPQRstuVWXyz",
        telegram_chat_id="987654321",
        telegram_enabled=True
    )


@pytest.fixture
def notifier(mock_config):
    return TelegramNotifier(config=mock_config)


def test_telegram_is_configured(notifier):
    assert notifier.is_configured is True
    assert notifier.enabled is True


def test_telegram_token_sanitization(notifier):
    raw_url = f"https://api.telegram.org/bot{notifier.token}/sendMessage"
    sanitized = notifier._sanitize_log_url(raw_url)
    assert notifier.token not in sanitized
    assert "BOT_TOKEN_PROTECTED" in sanitized


@patch("requests.post")
def test_send_message_success(mock_post, notifier):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = '{"ok": true}'
    mock_post.return_value = mock_resp

    success = notifier.send_message("<b>Test Notification</b>")
    assert success is True
    assert mock_post.called
    call_args, call_kwargs = mock_post.call_args
    assert call_kwargs["json"]["chat_id"] == "987654321"
    assert call_kwargs["json"]["text"] == "<b>Test Notification</b>"


@patch("requests.post")
def test_duplicate_notification_suppression(mock_post, notifier):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_post.return_value = mock_resp

    # First send should hit requests.post
    assert notifier.send_message("Unique Alert 123") is True
    assert mock_post.call_count == 1

    # Immediate second identical send should be suppressed
    assert notifier.send_message("Unique Alert 123") is True
    assert mock_post.call_count == 1  # Not called again


@patch("requests.post")
def test_failed_requests_and_retries(mock_post, notifier):
    # Simulate network timeout
    mock_post.side_effect = requests.exceptions.Timeout("Connection timed out")

    # Should retry 3 times and return False WITHOUT raising an uncaught exception
    success = notifier.send_message("Test Timeout Alert", retries=3)
    assert success is False
    assert mock_post.call_count == 3


def test_html_escaping_in_trade_notifications(notifier):
    # Stock symbol or company with special HTML characters (e.g., M&M.NS, <Test>)
    trade = {
        "symbol": "M&M.NS",
        "company": "Mahindra & Mahindra <Automotive>",
        "entry_price": 2800.0,
        "quantity": 3,
        "stop_loss": 2700.0,
        "target": 3000.0,
        "entry_date": "2026-11-21"
    }
    with patch.object(notifier, "send_message", return_value=True) as mock_send:
        notifier.notify_trade_opened(trade)
        assert mock_send.called
        msg = mock_send.call_args[0][0]
        # Should be properly escaped
        assert "M&amp;M.NS" in msg
        assert "&lt;Automotive&gt;" in msg


def test_daily_portfolio_summary_formatting(notifier):
    summary = {
        "date": "2026-11-21",
        "starting_capital": 10000.0,
        "total_equity": 10450.0,
        "available_cash": 8000.0,
        "realized_pnl": 350.0,
        "unrealized_pnl": 100.0,
        "net_pnl": 450.0,
        "return_pct": 4.5,
        "open_positions_count": 1,
        "win_rate": 66.7,
        "profit_factor": 2.5,
        "drawdown": 1.2
    }
    with patch.object(notifier, "send_message", return_value=True) as mock_send:
        notifier.notify_daily_portfolio_summary(summary)
        assert mock_send.called
        msg = mock_send.call_args[0][0]
        assert "₹10,450.00" in msg
        assert "+4.50%" in msg
        assert "Google Sheets" in msg
