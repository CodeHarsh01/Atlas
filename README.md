# Reversal Swing Paper Trading Bot (LONG ONLY, DAILY Swing)

> **PAPER TRADING ONLY** — This bot simulates trades locally in SQLite and logs them to Google Sheets and Telegram. It **never** places real broker orders and contains **no broker order code**.
>
> **Data Notice:** Market data is fetched via `yfinance` (free tier), which may be delayed or occasionally incomplete. Always verify signals independently before making any real-world decisions.

---

## How It Works

1. **After Market Close (`16:00` IST, Mon–Fri, skipping NSE holidays):**
   - Fetches closed daily (`1d`) candles for all tickers in `symbols.txt` (default: Nifty 100 `.NS` stocks).
   - Manages existing `OPEN` paper trades first (checks SL hit, Target hit, and Trailing SL ratchet).
   - Scans for new `Reversal Swing` LONG signals on the closed daily candle and queues them in SQLite for next morning's open.
2. **Next Morning at Open (`09:20` IST, Mon–Fri, skipping NSE holidays):**
   - Fetches the morning open price for each queued signal.
   - Applies `gap_rules` (skips if gapped up/down beyond configured thresholds or if open <= initial SL).
   - Opens simulated paper trades, persists them to SQLite, appends rows to Google Sheets (`Trades`), and sends Telegram alerts.
3. **Restart Recovery:**
   - On startup, loads open trades and queued signals from SQLite and replays any missed closed daily candles in order so SL/target state remains accurate.

---

## Step-by-Step Setup

### 1. Create a Telegram Bot & Get Your Chat ID
1. Open Telegram and message **@BotFather**.
2. Send `/newbot`, choose a name and username, and copy the **Bot Token**.
3. Start a chat with your new bot (send it `/start`), then open `https://api.telegram.org/bot<YOUR_BOT_TOKEN>/getUpdates` in your browser to find your `"chat":{"id": ...}` number.

### 2. Create a Google Cloud Service Account & Share Your Sheet
1. Go to [Google Cloud Console](https://console.cloud.google.com/) and create/select a project.
2. Enable both the **Google Sheets API** and **Google Drive API**.
3. Go to **IAM & Admin → Service Accounts → Create Service Account**.
4. Create a **JSON key** for the service account and save it securely (e.g., `secrets/service_account.json`).
5. Create a new Google Sheet (e.g., `Reversal Swing Paper Trades`) and **Share** it with the service account's `client_email` (as **Editor**).
6. The bot will automatically create the `Trades`, `Summary`, and `Log` tabs on first write.

### 3. Install Dependencies & Configure
```bash
cd reversal_swing_bot
pip install -r requirements.txt
cp .env.example .env
```
Edit `.env` with your credentials (never commit `.env` or your JSON key):
```env
TELEGRAM_BOT_TOKEN=123456:ABC...
TELEGRAM_CHAT_ID=987654321
GOOGLE_SERVICE_ACCOUNT_FILE=secrets/service_account.json
GOOGLE_SHEET_NAME=Reversal Swing Paper Trades
```
Edit `config.yaml` and `symbols.txt` as needed.

### 4. Verify with Backtest, Then Run the Bot
Run unit tests:
```bash
pytest -v
```
Run the historical backtest (uses the exact same strategy module as the live bot):
```bash
python backtest.py
```
Run the continuous paper trading scheduler:
```bash
python main.py
```
Or run a single phase manually (useful for testing or external cron):
```bash
python main.py --once evening
python main.py --once morning
python main.py --once summary
```

---

## 5. Keeping It Running & Stopping Safely

### Stopping Safely
- Press `Ctrl+C` (or send `SIGTERM`). The bot catches the signal, finishes its current step, flushes pending Google Sheets updates, sends a `BOT STOPPED` Telegram message, and closes SQLite cleanly.

### Option A: `systemd` Service (Linux)
Create `/etc/systemd/system/reversal-swing-bot.service`:
```ini
[Unit]
Description=Reversal Swing Paper Trading Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/reversal_swing_bot
ExecStart=/opt/reversal_swing_bot/.venv/bin/python main.py
Restart=always
RestartSec=15
KillSignal=SIGTERM
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
```
Enable and start:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now reversal-swing-bot
sudo systemctl stop reversal-swing-bot   # Safe stop
```

### Option C: Deploy on Railway (Recommended for Cloud)
This repository includes `railway.toml`, `Dockerfile`, and `Procfile` (`worker: python -u main.py`), so Railway runs it as a background worker without needing an HTTP port.

1. Push `reversal_swing_bot/` to GitHub (`.gitignore` excludes `.env`, `data/`, `*.db`, and JSON keys).
2. In [Railway](https://railway.app/), create a **New Project → Deploy from GitHub repo** (set Root Directory to `reversal_swing_bot` if it's in a subfolder).
3. Add a **Railway Volume** mounted at `/data` so your SQLite database persists across redeploys.
4. Set these **Variables** in Railway:
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
   - `GOOGLE_SHEET_NAME`
   - `GOOGLE_SERVICE_ACCOUNT_JSON` (paste the entire contents of your `service_account.json` file, or its base64 string)
   - `DB_PATH=/data/paper_trades.db`
5. Deploy — Railway will build from `Dockerfile` and run `python -u main.py` with automatic restart on failure.

### Option B: Docker
```dockerfile
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
CMD ["python", "main.py"]
```
Run with `.env`, `secrets/`, and `data/` mounted:
```bash
docker build -t reversal-swing-bot .
docker run -d --name reversal-swing \
  --env-file .env \
  -v $(pwd)/data:/app/data \
  -v $(pwd)/secrets:/app/secrets:ro \
  reversal-swing-bot
docker stop reversal-swing   # Sends SIGTERM for clean shutdown
```
