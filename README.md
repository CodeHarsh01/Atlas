# ATLAS V2 – Automated Nifty 50 Swing Paper Trading System

**ATLAS V2** is a quantitative, automated **paper trading** system designed specifically for Indian equities (NSE Nifty 50 constituent stocks). It implements an end-to-end disciplined swing trading architecture featuring automated daily market data collection, multi-factor trend and breakout scanning, fractional-risk position sizing, realistic order execution simulation (accounting for gap-openings, intraday trigger order, slippage, and transaction costs), crash-safe SQLite persistence, an interactive Streamlit terminal, and Google Sheets synchronization.

> [!IMPORTANT]
> **Strictly Paper Trading Only:** This system operates entirely with simulated virtual capital. It never connects to a real broker, never places real exchange orders, never requests broker credentials, and never uses real money.

---

## 1. System Architecture & Strategy Logic

### Trading Strategy: Trend + Breakout (Long Only)
The bot trades only in the direction of the broader market trend, entering high-momentum breakouts with institutional volume expansion:

1. **Market Trend Filter:**
   - Benchmark: Nifty 50 Index (`^NSEI`).
   - Condition: Index closing price must be strictly above its 50-day EMA (`Close > EMA 50`). If the market is bearish or sideways below EMA 50, all new buy signals across all stocks are suppressed to protect virtual cash.
2. **Individual Stock Setup Criteria:**
   - **Trend Alignment:** Stock closing price must be above its 50-day EMA (`Close > EMA 50`), and `EMA 50 > EMA 200` (Golden trend regime).
   - **Momentum Filter:** 14-period Wilder's RSI must be between **50.0 and 70.0** (healthy positive momentum without being overbought).
   - **Multi-Week Breakout:** Closing price must break above the **highest high of the previous 20 trading sessions** (`Close > Max(High[T-20 : T-1])`). *Calculated strictly excluding the current day's high to eliminate look-ahead bias.*
   - **Volume Expansion:** Session volume must exceed **1.5× the 20-day average volume** (`Volume > 1.5 * SMA(Volume, 20)`).
   - **Data Validation:** All OHLCV values must pass sanity checks.
3. **Execution Rules (Zero Look-Ahead Bias):**
   - **Next-Session Open Entry:** Orders are NOT filled at the closing price of the signal date. They are executed at the **opening price of the next trading session**, with conservative slippage applied (`Open * (1 + 0.05%)`).
   - **Dynamic Stop-Loss:** Calculated at entry: `Stop Loss = Entry Price - (2 × ATR 14 from signal date)`.
   - **Profit Target (1:2 Risk-Reward):** `Target = Entry Price + (2 × (Entry Price - Stop Loss))`.
   - **Position Sizing:** Risks exactly 0.5% of total virtual equity per trade:
     $$\text{Target Risk} = \text{Equity} \times 0.5\%$$
     $$\text{Quantity} = \lfloor \frac{\text{Target Risk}}{\text{Entry Price} - \text{Stop Loss}} \rfloor$$
     Enforces: Maximum 3 concurrent open positions, maximum 2.0% cumulative portfolio risk, and available cash limits.
4. **Exit Logic:**
   - **Opening Gap Down:** If market opens below stop-loss, position exits at the open price.
   - **Opening Gap Up:** If market opens above target, position exits at the open price.
   - **Simultaneous Touch:** If both Stop-Loss and Target are touched during the same daily candle, the system conservatively assumes the **stop-loss was hit first**.
   - **Normal Trigger:** Intraday `Low <= Stop Loss` or `High >= Target`.
   - **Time-Based Exit:** If neither SL nor Target is hit within **15 trading sessions**, the position exits at market close.
   - **Transaction Cost Accounting:** Accounts for estimated Indian equity delivery charges (STT, exchange fees, SEBI charges, stamp duty) and slippage.

---

## 2. Directory Structure

```text
Atlas/
├── config/
│   ├── settings.py           # Centralized dataclass configuration & .env loader
│   └── nifty50_stocks.py     # Nifty 50 constituent tickers (.NS) & update tools
├── data/                     # Historical market data storage
├── database/
│   └── atlas_v2.db           # Authoritative SQLite single source of truth
├── logs/
│   └── atlas_v2.log          # Auditable event logging
├── modules/
│   ├── data_collector.py     # Batch OHLCV downloader with sanity validation
│   ├── indicators.py         # EMA, RSI, ATR, Volume SMA, rolling breakout
│   ├── strategy.py           # TrendBreakoutStrategy & scoring engine
│   ├── paper_trader.py       # Position sizing, execution, gap & exit logic
│   ├── backtester.py         # Event-driven backtester with In/Out sample split
│   ├── google_sheets.py      # Batch synchronization with Google Sheets API
│   ├── reporting.py          # Terminal & markdown report generators
│   └── scheduler.py          # APScheduler & Windows Task Scheduler generator
├── tests/
│   ├── test_indicators.py    # Unit tests for indicators & no lookahead
│   ├── test_strategy.py      # Unit tests for breakout conditions
│   ├── test_paper_trader.py  # Unit tests for sizing, gaps, simultaneous touch
│   └── test_backtester.py    # Unit tests for metric calculations
├── main.py                   # Unified CLI entry point
├── dashboard.py              # Interactive Streamlit financial terminal
├── requirements.txt          # Python dependencies
├── .env.example              # Environment variables template
├── .gitignore                # Git ignore rules
└── README.md                 # Complete documentation
```

---

## 3. Installation & Setup (Windows 10 / PowerShell)

### Step 1: Open Windows PowerShell
Navigate to the project root directory:
```powershell
cd c:\Users\user\Desktop\Atlas
```

### Step 2: Install Python Dependencies
Ensure Python 3.11+ is installed. Install all dependencies via `pip`:
```powershell
pip install -r requirements.txt
```

### Step 3: Configure Environment Variables
Create your local `.env` configuration file from the template:
```powershell
Copy-Item .env.example .env
```
Default parameters in `.env`:
```ini
STARTING_CAPITAL=10000.0
RISK_PER_TRADE_PCT=0.005
MAX_OPEN_POSITIONS=3
MAX_HOLDING_DAYS=15
ENABLE_GOOGLE_SHEETS_SYNC=False
```

---

## 4. Google Sheets Integration Guide

ATLAS V2 automatically maintains a synchronized trading spreadsheet named `ATLAS V2 - Trading Database`.

### Step-by-Step Setup:
1. **Open Google Cloud Console:** Visit [console.cloud.google.com](https://console.cloud.google.com/).
2. **Create a Project:** Click **New Project** and name it `Atlas-Trading-Bot`.
3. **Enable APIs:**
   - Go to **APIs & Services > Library**.
   - Search for **Google Sheets API** and click **Enable**.
   - Search for **Google Drive API** and click **Enable**.
4. **Create a Service Account:**
   - Go to **APIs & Services > Credentials > Create Credentials > Service Account**.
   - Give it a name (e.g., `atlas-bot-sync`) and click **Create and Continue**.
   - Skip role assignment (or select Editor) and click **Done**.
5. **Generate JSON Key File:**
   - Click on the newly created service account email.
   - Go to the **Keys** tab > **Add Key > Create new key > JSON**.
   - Download the JSON file and save it securely inside `config/credentials.json`.
6. **Share Google Spreadsheet:**
   - Create a Google Sheet titled `ATLAS V2 - Trading Database`.
   - Click **Share** and paste the service account email (e.g., `atlas-bot-sync@...gserviceaccount.com`).
   - Grant it **Editor** permissions.
7. **Update `.env`:**
   ```ini
   GOOGLE_SERVICE_ACCOUNT_FILE=config/credentials.json
   ENABLE_GOOGLE_SHEETS_SYNC=True
   ```

*Note: If you do not configure Google credentials, the entire bot remains 100% operational locally using SQLite as the authoritative source of truth.*

---

## 5. Operating Commands (CLI Reference)

Run each command from Windows PowerShell in the project directory:

### 1. Check System and Portfolio Status
Displays virtual equity, available cash, open positions, and local data coverage:
```powershell
python main.py --mode status
```

### 2. Collect Historical Market Data
Downloads daily OHLCV data for all Nifty 50 stocks + `^NSEI` with batch acceleration and validation:
```powershell
python main.py --mode collect --period 3y
```

### 3. Scan Nifty 50 Universe for Breakout Setups
Evaluates market filter and stock criteria, ranking valid opportunities:
```powershell
python main.py --mode scan
```

### 4. Execute Complete Paper Trading Cycle
Executes the full automated daily cycle (evaluates exits, scans setups, fills pending orders at next session Open, records equity snapshots, syncs with Google Sheets):
```powershell
python main.py --mode paper
```

### 5. Run Historical Backtesting
Runs backtest simulation across all 50 stocks over 2+ years of historical sessions, printing In-Sample and Out-of-Sample performance reports:
```powershell
python main.py --mode backtest
```

### 6. Synchronize with Google Sheets
Manually syncs trade logs, open positions, signals, equity curve, and audit logs to Google Sheets:
```powershell
python main.py --mode sync
```

### 7. Generate Daily Summary Report
Outputs a formatted performance summary table:
```powershell
python main.py --mode report
```

### 8. Run Automated Scheduler (Foreground)
Runs APScheduler listening for 16:15 IST (Monday to Friday, post NSE market close):
```powershell
python main.py --mode schedule
```

---

## 6. Launching the Interactive Streamlit Dashboard

To open the real-time financial trading terminal with charts, open position tracking, and scanner filters:

```powershell
streamlit run dashboard.py
```
This automatically launches your web browser at `http://localhost:8501`.

### Dashboard Features:
- **Live Virtual Capital & Cash Cards:** Real-time equity, realized P&L, unrealized P&L, win rate, and profit factor.
- **Active Open Positions Table:** Live prices, dynamic trailing unrealized returns, stop loss, and target levels.
- **Historical Completed Trades:** Filterable by stock symbol and trade outcome (Winners/Losers).
- **Interactive Equity Curve & Drawdown Chart:** Interactive Plotly charts showing equity trajectory.
- **Constituent Scanner Filter:** Review all 50 scanned stocks, RSI levels, breakout levels, and exact reasons for pass/fail.
- **Market Data Integrity Monitor:** View historical data coverage and date range health for all symbols.
- **System Audit Logs:** Transparent audit trail of all execution events.

---

## 7. Windows 10 Task Scheduler Automation (Hands-Off)

To run the paper trading bot automatically every weekday at 16:15 IST without needing to keep a terminal open:

1. Open **Windows PowerShell as Administrator**.
2. Run the automated task registration command:
   ```powershell
   schtasks /create /tn "AtlasV2_DailyPaperTrading" /tr "python c:\Users\user\Desktop\Atlas\main.py --mode paper" /sc weekly /d MON,TUE,WED,THU,FRI /st 16:15 /f
   ```
3. To verify the task was created:
   ```powershell
   schtasks /query /tn "AtlasV2_DailyPaperTrading"
   ```
4. To delete the scheduled task later if desired:
   ```powershell
   schtasks /delete /tn "AtlasV2_DailyPaperTrading" /f
   ```

---

## 8. Running the Unit Test Suite

The test suite thoroughly verifies zero lookahead bias, indicator mathematics, position sizing, gap-down execution, and simultaneous trigger resolution:

```powershell
pytest -v
```

All 22 unit tests pass:
- `test_indicators.py`: Validates EMA, RSI, ATR, and ensures previous 20-day high excludes the current candle's high.
- `test_strategy.py`: Validates market trend filter, RSI limits, breakout criteria, and volume surge.
- `test_paper_trader.py`: Validates fractional position sizing, cash constraints, gap-down open exits, and simultaneous touch resolution.
- `test_backtester.py`: Validates metric formulas, win rates, and profit factors.

---

## 9. Updating Nifty 50 Index Constituents

The National Stock Exchange of India (NSE) reviews and rebalances Nifty 50 constituents semi-annually (March and September).

When a constituent changes:
1. Open `config/nifty50_stocks.py`.
2. Update the `NIFTY_50_STOCKS` dictionary:
   ```python
   # Example: Adding a new constituent
   "NEWSTOCK.NS": {"symbol": "NEWSTOCK", "name": "Company Name Ltd.", "sector": "Sector Name"}
   ```
3. Run data collection to backfill historical data for the new stock:
   ```powershell
   python main.py --mode collect --period 3y
   ```

---

## 10. Database Backup & Disaster Recovery

The SQLite database (`database/atlas_v2.db`) is the authoritative source of truth. It is crash-safe and stores all transactions using SQLite Write-Ahead Logging (`WAL` mode).

### Backing Up the Database:
To back up the database:
```powershell
Copy-Item database/atlas_v2.db database/atlas_v2_backup.db
```

### Portfolio Recovery:
If your computer restarts or crashes during a run, simply start the bot again. The engine automatically recalculates cash balances and active positions directly from SQLite:
```powershell
python main.py --mode status
```

---

## 11. Troubleshooting & FAQ

| Issue | Cause | Solution |
| :--- | :--- | :--- |
| `TATAMOTORS.NS: Quote not found (404)` | Yahoo Finance corporate action or temporary symbol delisting | Expected behavior. ATLAS V2 logs the warning and continues downloading remaining stocks without crashing. |
| `Google Sheets Sync Skipped` | `ENABLE_GOOGLE_SHEETS_SYNC=False` or missing credentials | Set `ENABLE_GOOGLE_SHEETS_SYNC=True` and provide `GOOGLE_SERVICE_ACCOUNT_FILE` in `.env`. |
| `Zero quantity calculated` | Stop loss is too wide for ₹10,000 capital and 0.5% risk (₹50) | This is normal and protects your capital. The bot will wait for setups where the risk per share fits your capital. |
| `Market filter bearish` | Nifty 50 index is below its 50 EMA | The bot preserves 100% of capital in cash during downtrends. |
