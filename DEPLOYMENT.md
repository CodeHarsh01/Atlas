# ATLAS V2 — Automated Cloud Server Deployment Guide

ATLAS V2 is an automated, cloud-hosted **Daily EOD Paper Trading System** designed for the Indian equity market (Nifty 50 constituents on the National Stock Exchange of India).

---

## 1. System Architecture Overview

```
                      +-----------------------------+
                      |       NSE Market EOD        |
                      |   (yfinance daily data)     |
                      +--------------+--------------+
                                     |
                                     v
+------------------------------------+------------------------------------+
|                             ATLAS V2 DAEMON                            |
|                                                                         |
|  [NSEMarketCalendar]  --> Checks Trading Holidays & Weekends             |
|  [MarketDataCollector] --> Fetches & validates Nifty 50 OHLCV data       |
|  [TrendBreakoutStrategy] --> Evaluates 20D Breakouts, Volume & RSI      |
|  [PaperTradingEngine]  --> Evaluates Stop Losses, Targets & Sizing      |
|  [PerformanceReporter] --> Generates Daily & Weekly Audits              |
|  [HTTP Health Server]  --> Listens on :8080 (/health, /status)          |
+-------------------+---------------------------------+-------------------+
                    |                                 |
                    v                                 v
+------------------------------------+   +--------------------------------+
|       GOOGLE SHEETS DATABASE       |   |       TELEGRAM BOT API         |
|      (Sole Source of Truth)        |   |    (Real-time Audit Alerts)    |
| - Dashboard       - Trade Log      |   | - Daily Scans  - Buy Signals   |
| - Open Positions  - Daily Signals  |   | - Trades Open  - Trades Closed |
| - Market Data     - Equity Curve   |   | - Daily & Weekly Reports       |
| - System Logs     - Settings       |   | - System Errors & Recovery     |
| - Execution History                |   +--------------------------------+
+------------------------------------+
```

### Key Operating Rules:
- **Sole Source of Truth:** Google Sheets stores all persistent records (Dashboard, Trade Log, Open Positions, Daily Signals, Market Data, Equity Curve, System Logs, Settings, Execution History). **SQLite is completely eliminated.**
- **Strict Paper Trading:** Virtual capital: ₹10,000; Risk per trade: 0.5%; Max 3 open positions; Long-only swing trading. **Zero connection to real broker accounts and zero financial risk.**
- **Market Schedule:** Operates in `Asia/Kolkata` (IST) timezone. Automatically validates NSE trading holidays and weekends using `NSEMarketCalendar`.
  - **Daily EOD Run:** Monday – Friday at **16:15 IST** (post-market close).
  - **Weekly Performance Audit:** Friday at **16:45 IST**.

---

## 2. Prerequisites & Environment Variables

Copy `.env.example` to `.env` on your deployment host and configure the following parameters:

```bash
cp .env.example .env
```

### Required Configuration Fields:

| Variable | Description | Example |
| :--- | :--- | :--- |
| `PORT` | HTTP port for daemon `/health` probe | `8080` |
| `HOST` | HTTP binding interface | `0.0.0.0` |
| `TIMEZONE` | Execution timezone | `Asia/Kolkata` |
| `GOOGLE_SHEET_NAME` | Name of your Google Sheet workbook | `ATLAS V2 - Trading Database` |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | Relative path to Service Account JSON key | `config/credentials.json` |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Alternative: full JSON string for cloud PaaS | `{"type": "service_account", ...}` |
| `TELEGRAM_BOT_TOKEN` | Token obtained from [@BotFather](https://t.me/BotFather) | `123456789:ABCdefGHIjklMNOpqr...` |
| `TELEGRAM_CHAT_ID` | Telegram user or channel ID | `987654321` |
| `TELEGRAM_ENABLED` | Toggle notification delivery | `true` |
| `STARTING_CAPITAL` | Simulated paper capital | `10000.0` |
| `RISK_PER_TRADE_PCT` | Fraction risked per trade | `0.005` (0.5%) |
| `MAX_OPEN_POSITIONS` | Simultaneous position cap | `3` |

---

## 3. Google Sheets & Telegram Bot Setup

### Step A: Google Cloud Service Account
1. Visit the [Google Cloud Console](https://console.cloud.google.com/).
2. Create a project named `Atlas-Trading`.
3. Enable **Google Sheets API** and **Google Drive API** under *APIs & Services > Library*.
4. Navigate to *APIs & Services > Credentials* and click **Create Credentials > Service Account**.
5. Give the service account a name (e.g., `atlas-bot`), assign the **Editor** role, and click **Done**.
6. Select the newly created service account, go to the **Keys** tab, click **Add Key > Create new key > JSON**, and download the file.
7. Save this file to `config/credentials.json` on the server (or copy its raw content into `GOOGLE_SERVICE_ACCOUNT_JSON` for serverless environments).
8. **Important:** Open your Google Sheet in a browser and share it with the service account's client email (found in the JSON key file, e.g., `atlas-bot@atlas-trading.iam.gserviceaccount.com`) with **Editor** permissions.

### Step B: Telegram Bot Setup
1. Open Telegram and search for [@BotFather](https://t.me/BotFather).
2. Send `/newbot`, name your bot (e.g., `AtlasV2TradingBot`), and choose a username ending in `bot`.
3. Copy the HTTP API token into `TELEGRAM_BOT_TOKEN` in `.env`.
4. Start a chat with your new bot by clicking `/start`.
5. Obtain your personal Chat ID:
   - Message [@userinfobot](https://t.me/userinfobot) or visit `https://api.telegram.org/bot<YOUR_BOT_TOKEN>/getUpdates`.
   - Copy the `id` number into `TELEGRAM_CHAT_ID` in `.env`.
6. Test your configuration:
   ```bash
   python main.py --mode test-telegram
   ```

---

## 4. Deployment Methods

### Option 1: Docker & Docker Compose (Recommended for Any VPS)

The fastest and most isolated way to run ATLAS V2 on any Linux VPS (Ubuntu, Debian, AlmaLinux).

1. Clone repository to your server:
   ```bash
   git clone https://github.com/your-username/atlas-v2.git /opt/atlas-v2
   cd /opt/atlas-v2
   ```

2. Copy credentials and `.env`:
   ```bash
   cp /path/to/credentials.json config/credentials.json
   cp .env.example .env
   # Edit .env with your details
   nano .env
   ```

3. Build and start the container in detached mode:
   ```bash
   docker compose up -d --build
   ```

4. Verify status and logs:
   ```bash
   docker compose ps
   docker compose logs -f
   ```

5. Run container health check:
   ```bash
   python health_check.py
   ```

---

### Option 2: Cloud PaaS Deployment (Render / Railway)

ATLAS V2 is cloud-ready and does not require local disk persistence because Google Sheets serves as the sole database.

#### Deploying on Render:
1. Create a new **Web Service** on [Render](https://render.com) connected to your repository.
2. Select **Docker** environment.
3. In **Environment Variables**, add:
   - `PORT`: `8080`
   - `TZ`: `Asia/Kolkata`
   - `TELEGRAM_BOT_TOKEN`: `your-bot-token`
   - `TELEGRAM_CHAT_ID`: `your-chat-id`
   - `TELEGRAM_ENABLED`: `true`
   - `GOOGLE_SHEET_NAME`: `ATLAS V2 - Trading Database`
   - `GOOGLE_SERVICE_ACCOUNT_JSON`: `<paste the entire JSON file contents as a single line>`
4. Set Health Check Path: `/health`.
5. Deploy service. Render will automatically keep the daemon online.

#### Deploying on Railway:
1. Deploy from GitHub repo on [Railway.app](https://railway.app).
2. Set environment variables identical to Render above.
3. Railway automatically detects the `Dockerfile`, binds `$PORT`, and checks the health endpoint.

---

### Option 3: Linux systemd Service (Native VPS)

For deploying directly on an Ubuntu/Debian server without Docker:

1. Create a dedicated system user and clone:
   ```bash
   sudo useradd -r -s /bin/false atlas
   sudo mkdir -p /opt/atlas && sudo chown atlas:atlas /opt/atlas
   git clone https://github.com/your-username/atlas-v2.git /opt/atlas
   cd /opt/atlas
   ```

2. Create virtual environment and install dependencies:
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install --upgrade pip
   pip install -r requirements.txt
   ```

3. Create systemd unit file `/etc/systemd/system/atlas-v2.service`:
   ```ini
   [Unit]
   Description=ATLAS V2 Daily EOD Paper Trading Daemon
   After=network.target

   [Service]
   Type=simple
   User=atlas
   WorkingDirectory=/opt/atlas
   EnvironmentFile=/opt/atlas/.env
   ExecStart=/opt/atlas/venv/bin/python server.py
   Restart=always
   RestartSec=15
   StandardOutput=append:/opt/atlas/logs/server.log
   StandardError=append:/opt/atlas/logs/server.log

   [Install]
   WantedBy=multi-user.target
   ```

4. Enable and start the service:
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable atlas-v2
   sudo systemctl start atlas-v2
   ```

5. Check status:
   ```bash
   sudo systemctl status atlas-v2
   ```

---

## 5. Health Probes & Monitoring

ATLAS V2 exposes an HTTP server on port 8080 with the following endpoints:

### GET `/health`
Returns JSON status code 200 when operational:
```json
{
  "status": "healthy",
  "service": "atlas-v2",
  "version": "2.0.0",
  "timestamp": "2026-11-21T16:15:00+05:30",
  "uptime_seconds": 3840.2,
  "timezone": "Asia/Kolkata",
  "database": "Google Sheets (Sole Source of Truth)",
  "sheet_name": "ATLAS V2 - Trading Database",
  "scheduler_active": true,
  "open_positions_count": 2,
  "last_market_date": "2026-11-20",
  "paper_trading_only": true
}
```

### GET `/status`
Provides a responsive HTML dashboard displaying live server uptime, schedule, and Google Sheets status.

### CLI Health Probe:
```bash
python health_check.py
# Returns exit code 0 if healthy, exit code 1 if unhealthy
```

---

## 6. Manual Testing & Operations Commands

| Command | Purpose |
| :--- | :--- |
| `python main.py --mode health` | Tests health endpoint and prints status |
| `python main.py --mode paper` | Triggers immediate daily pipeline run |
| `python main.py --mode weekly` | Generates weekly audit and sends Telegram report |
| `python main.py --mode status` | Prints complete portfolio and market data health |
| `python main.py --mode scan` | Scans Nifty 50 stocks for breakout signals |
| `python main.py --mode test-telegram` | Verifies Telegram Bot API connectivity |
| `python main.py --mode sync` | Forces synchronization with Google Sheets |

---

## 7. Crash Recovery & Resilience

- **Zero Local DB State:** Since all trades, cash balances, equity snapshots, and execution logs reside directly in Google Sheets, restarting or redeploying the container never causes data loss.
- **Idempotent Execution:** `Execution History` tracks every run with unique IDs (`STARTED`, `COMPLETED`, `FAILED`). If the server restarts on the same day, duplicate trade entries are prevented.
- **Fault-Tolerant Telegram Alerts:** Network timeouts or Telegram API errors are retried with exponential backoff and never interrupt order simulation or data persistence.
