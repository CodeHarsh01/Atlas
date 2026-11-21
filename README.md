# ATLAS V2 – Automated Nifty 50 Swing Paper Trading System

**ATLAS V2** is a quantitative, automated **paper trading** system designed specifically for Indian equities (NSE Nifty 50 constituent stocks).

In this architecture:
- **Google Sheets is the ONLY persistent database and single source of truth.** SQLite has been completely removed.
- **Telegram Bot API delivers real-time audit notifications** directly to your phone/desktop for all trading events.
- **Zero Real Money:** All trades are strictly virtual paper trades simulated with fractional-risk money management, conservative slippage, and Indian delivery transaction costs.

---

## 1. System Architecture & Strategy Logic

```
   ┌─────────────────────────────────────────────────────────────┐
   │             ATLAS V2 AUTOMATED TRADING PIPELINE             │
   └──────────────────────────────┬──────────────────────────────┘
                                  │
         1. Daily Market Data Collection (yfinance batch)
                                  │
         2. Broader Trend Filter (Nifty 50 Index > EMA 50)
                                  │
         3. Stock Universe Scan (20D Breakout + Vol > 1.5x)
                                  │
         4. Order Sizing (0.5% Risk of Virtual Equity)
                                  │
         5. Next-Session Open Execution (with Slippage & Costs)
                                  │
         6. Write & Verify to GOOGLE SHEETS (Sole Database)
            ├── Dashboard          ├── Market Data
            ├── Trade Log          ├── Equity Curve
            ├── Open Positions     ├── System Logs
            ├── Daily Signals      ├── Settings
            └──────────────────────┴── Execution History
                                  │
         7. Real-Time TELEGRAM Alerts (Official Bot API)
            └── 12 Automated Events: Scans, Fills, Exits, EOD Summary
```

### Strategy Criteria (Long Only):
1. **Market Trend Filter:** Nifty 50 index closing price must be strictly above its 50-day EMA (`^NSEI Close > EMA 50`). If bearish, zero trades are forced and cash remains 100% protected.
2. **Stock Trend Alignment:** Stock closing price above its 50-day EMA, and `EMA 50 > EMA 200` (Golden trend regime).
3. **Momentum Filter:** 14-period Wilder's RSI between **50.0 and 70.0** (healthy momentum without being overbought).
4. **Multi-Week Breakout:** Closing price breaks above the **highest high of the previous 20 trading sessions** (`Close > Max(High[T-20 : T-1])`). *Calculated strictly excluding the current day's high to eliminate look-ahead bias.*
5. **Volume Expansion:** Session volume > **1.5× 20-day average volume** (`Volume > 1.5 * SMA(Volume, 20)`).
6. **Execution Rules (Next Session Open):** Orders execute at the **opening price of the next trading session** with slippage (`Open * (1 + 0.05%)`).
7. **Stop-Loss & 1:2 Target:**
   $$\text{Stop Loss} = \text{Entry Price} - (2 \times \text{ATR}_{14})$$
   $$\text{Target} = \text{Entry Price} + (2 \times (\text{Entry Price} - \text{Stop Loss}))$$
8. **Position Sizing:** Risks strictly 0.5% of total virtual equity per trade. Enforces max 3 open positions, max 2.0% portfolio risk, and available cash limits.
9. **Exit Hierarchy:** Opening gap-down below stop-loss exits at Open; opening gap-up above target exits at Open; simultaneous touch of SL and Target assumes **Stop-Loss hit first** (conservative rule); maximum holding period of 15 trading days.

---

## 2. Google Sheets Single Source of Truth

SQLite has been removed. Google Sheets is the sole persistent database.

### The 9 Required Worksheets:
1. **Dashboard:** High-level executive KPI cards (Starting capital, current equity, available cash, realized P&L, unrealized P&L, net P&L, return %, active open positions, completed trades, win rate, profit factor).
2. **Trade Log:** Complete historical auditable record of all opened and closed paper trades.
3. **Open Positions:** Real-time active positions with live mark-to-market prices, dynamic stop loss, target, and unrealized returns.
4. **Daily Signals:** Daily universe scan results with indicator snapshots (EMA50, EMA200, RSI, ATR, Volume, 20D High, Rank Score, and exact reason for signal).
5. **Market Data:** Reference log of collected daily session data.
6. **Equity Curve:** Daily historical equity snapshots and drawdown tracking.
7. **System Logs:** Auditable log of all pipeline events, errors, and warnings.
8. **Settings:** Authoritative system configuration parameters synced directly with `.env`.
9. **Execution History:** Unique Execution IDs, run dates, modes, lifecycle status (`STARTED`, `COMPLETED`, `FAILED`), and Telegram delivery status.

### Reliability & Idempotency Features:
- **Write Verification:** Important trade writes are verified by reading back the saved records from Google Sheets before confirmation.
- **Idempotency:** Checks `Execution History` so daily runs cannot duplicate trades or deduct capital twice.
- **Crash Recovery:** If your machine restarts, portfolio balances and active positions are reconstructed directly from the `Trade Log` and `Open Positions` sheets.
- **Batching & Quota Handling:** API calls use batch operations and exponential backoff retry logic to respect Google API rate limits.

---

## 3. Telegram Notification Integration

ATLAS V2 integrates with the official Telegram Bot API to send instant trading alerts directly to your personal chat or channel.

### 12 Automated Notification Events:
1. **Daily Scan Started:** Alert with date and target universe.
2. **Daily Scan Completed:** Number of stocks scanned and buy signals found.
3. **Buy Signals Detected:** Breakdown of eligible stocks, prices, RSI, and rank scores.
4. **Paper Trade Opened:** Symbol, quantity, entry price, stop-loss, target, and risk amount.
5. **Trade Exited:** Exit price, reason (SL, Target, Gap-down, Max Days), gross P&L, transaction costs, and net P&L.
6. **Daily Portfolio Summary:** EOD summary of total equity, available cash, realized/unrealized P&L, open positions, win rate, and drawdown.
7. **No-Trade Day Alert:** Notification when market filter is bearish or breakout conditions are not met (capital preserved).
8. **Market Data Warning:** Alert on symbol download errors or stale data feeds.
9. **Google Sheets API Alert:** Alert if Google Sheets encounters an error or timeout.
10. **System Exception Alert:** Immediate notification if an unexpected exception occurs.
11. **Crash Recovery Complete:** Notification when portfolio state is successfully recovered after a restart.
12. **Backtest Completion Summary:** Overall metrics, win rate, profit factor, drawdown, and benchmark return.

---

## 4. Setting Up Telegram & Google Sheets

### A. Telegram Bot Setup (Takes 2 Minutes)
1. Open Telegram and search for `@BotFather`.
2. Send `/newbot` and follow the prompts to choose a bot name and username (e.g., `MyAtlasTradingBot`).
3. Copy the **HTTP API Bot Token** provided by BotFather (e.g., `123456789:ABCDefGhIJKlmNoPQRstuVWXyz`).
4. Search for `@userinfobot` on Telegram and start it to find your numeric **Id** (e.g., `987654321`).
5. Open your bot in Telegram and click **Start** (or send any message to it) so it has permission to message you.
6. Add these to your `.env` file:
   ```ini
   TELEGRAM_BOT_TOKEN=123456789:ABCDefGhIJKlmNoPQRstuVWXyz
   TELEGRAM_CHAT_ID=987654321
   TELEGRAM_ENABLED=true
   ```
7. Verify by sending a test alert:
   ```powershell
   python main.py --mode test-telegram
   ```

### B. Google Cloud Service Account Setup
1. Visit [Google Cloud Console](https://console.cloud.google.com/).
2. Create a project named `Atlas-Trading-System`.
3. Enable **Google Sheets API** and **Google Drive API** in **APIs & Services > Library**.
4. Go to **Credentials > Create Credentials > Service Account** and create an account.
5. In the Service Account, go to the **Keys** tab, click **Add Key > Create new key > JSON**, and save the file to `config/credentials.json`.
6. Create a new Google Spreadsheet titled `ATLAS V2 - Trading Database`.
7. Share the spreadsheet with the service account email address as **Editor**.
8. In `.env`:
   ```ini
   GOOGLE_SERVICE_ACCOUNT_FILE=config/credentials.json
   GOOGLE_SHEET_NAME=ATLAS V2 - Trading Database
   ENABLE_GOOGLE_SHEETS_SYNC=True
   ```

---

## 5. Operating Commands (CLI Reference)

All commands run directly in Windows PowerShell from `c:\Users\user\Desktop\Atlas`:

```powershell
# 1. Test Telegram Notification Connection
python main.py --mode test-telegram

# 2. View Current Bot, Google Sheets & Portfolio Status
python main.py --mode status

# 3. Scan Nifty 50 Constituents for Breakout Setups
python main.py --mode scan

# 4. Run One Complete Daily Paper Trading Cycle
python main.py --mode paper

# 5. Run Historical Backtesting (2+ Years)
python main.py --mode backtest

# 6. Cloud Server & Automated Daemon Deployment
python main.py --mode server        # Starts headless HTTP health server & background APScheduler
python main.py --mode health        # Validates HTTP health endpoint (/health)
python main.py --mode weekly        # Generates weekly performance audit and Telegram report

# 7. Foreground Automated Scheduler (Mon-Fri 16:15 IST)
python main.py --mode schedule

# 8. Launch the Web Trading Terminal
streamlit run dashboard.py
```

---

## 6. Automated Cloud Deployment (Docker, PaaS, VPS)

ATLAS V2 is packaged for 24/7 cloud server operation.

### Running via Docker Compose:
```bash
docker compose up -d --build
```
The container:
- Sets the system timezone to `Asia/Kolkata`
- Exposes port 8080 with `/health` and `/status` endpoints
- Automatically runs daily EOD paper trading at 16:15 IST (Mon-Fri) and weekly audits on Friday at 16:45 IST
- Integrates continuous container health checks using `health_check.py`

### Testing Container Health:
```bash
python health_check.py
# Or via curl:
curl http://localhost:8080/health
```

For complete cloud deployment guides on Render, Railway, Linux VPS systemd, and AWS, see **[DEPLOYMENT.md](file:///c:/Users/user/Desktop/Atlas/DEPLOYMENT.md)**.

---

## 7. Modular Broker Interface

ATLAS V2 features a decoupled broker abstraction layer in `modules/broker_interface.py`:
- `BaseBroker`: Abstract interface defining `connect()`, `place_order()`, `get_positions()`, `get_account_balance()`, `close_position()`.
- `PaperBroker`: Concrete simulated broker executing orders purely against virtual capital and persisting state in Google Sheets.
- Prepared for future live broker integrations without altering the core strategy engine or risk manager.

---

## 8. NSE Market Calendar & Holiday Handling

The `NSEMarketCalendar` module (`modules/market_calendar.py`):
- Embeds official gazetted NSE trading holidays for 2024 through 2027.
- Automatically skips execution on weekends and market holidays.
- Notifies via Telegram that the market is closed and preserves capital.

---

## 9. Running the Test Suite

Run the full pytest suite:

```powershell
pytest -v
```

All 32 unit tests validate:
- Zero look-ahead bias in indicator math.
- Google Sheets schema initialization across all 9 tabs.
- Batch write and read-back verification.
- Idempotent execution tracking and recovery.
- Position sizing and capital constraints.
- Gap-down, gap-up, and simultaneous touch resolution.
- Telegram HTML escaping, token masking, retries, and duplicate suppression.

---

## 8. Troubleshooting & FAQ

| Issue | Cause | Solution |
| :--- | :--- | :--- |
| `Telegram test failed: Bot Token or Chat ID is missing` | `.env` has blank `TELEGRAM_BOT_TOKEN` | Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env`. |
| `Telegram returned HTTP 403 Forbidden` | User hasn't clicked "Start" in the bot | Open your bot in Telegram and click **Start** so it can message you. |
| `Google Sheets credentials warning` | Missing `config/credentials.json` | Download service account JSON key from Google Cloud Console and set path in `.env`. |
| `Execution already completed today` | Idempotency guard active | The bot has already safely run for today's session. To test again, specify `--date YYYY-MM-DD`. |
| `SQLite files in directory?` | SQLite completely removed | No SQLite database is used. Google Sheets is the single persistent store. |
