# Reversal Swing Paper Bot

**Paper trading only. This project contains no broker integration and cannot place a real order.**

A single-process, always-on Python worker that simulates a LONG-only reversal-swing
strategy on NSE daily candles. It runs on Railway (or any Linux host), stores the
source of truth in SQLite, and mirrors results to Google Sheets and Telegram.

---

## 1. What it does

Every trading day (Asia/Kolkata, Mon–Fri):

| Time (IST) | Job | Purpose |
| --- | --- | --- |
| 15:00 | `CACHE` (Job 0) | Refresh daily history for every symbol, excluding today's partial candle. |
| 15:20 | `SCAN` (Job A) | Build a provisional daily candle from one batched 1-minute quote call, evaluate signals, open paper trades. Hard deadline: 90 s. |
| 15:55 | `FINALIZE` (Job B) | Manage open trades with the final candle, replay any missed days, mark today's entries `CONFIRMED` / `FLIPPED`. |
| Close + 60 min | Heartbeat | Telegram alert if no scheduled job ran that day. |

Early-close sessions shift Jobs A and B with the earlier close. Job 0 stays at
`cache_time` (15:00 by default), so on an early-close day it refreshes history
after the close.

### Strategy (exact rules)

A signal is evaluated on candle `i`:

1. **Uptrend:** `close > EMA(trend_ema)`. `trend_ema` comes from `config.yaml`
   (default `50`); it is never hardcoded.
2. **Support bar:** `low <= EMA50` **and** `close > EMA50`.
3. **Recent support:** a support bar exists in candles `i-1 .. i-5`, never on the
   current candle.
4. **Trigger:** `close > EMA20` **or** at least 60% of the candle range is above
   EMA20, where
   `pct_above = (high - max(low, EMA20)) / (high - low) * 100`.
5. **Bullish:** `close > open`.
6. **`close > EMA50`** (retained even though it duplicates rule 1 when
   `trend_ema == slow_ema`).

`LONG SIGNAL = 1 AND 3 AND 4 AND 5 AND 6`.

These filters are **not implemented and must stay false**: `require_50_above_100`,
`require_100_rising`, `use_adx`, `support_candle_can_trigger`. Enabling one raises a
config error.

### Paper entry and management

- Signal on day `D` → paper entry at `D`'s close (provisional quote) plus 0.05%
  worse slippage.
- `SL = EMA50 - 1.2 * ATR`; risk `= entry - SL`; target `= entry + 1.25 * R`.
- Management starts on `D+1`. The stop is always checked before the target.
- Gap through the stop → exit at the open, worse by 0.05% slippage.
- After the target is hit, the stop trails by `0.75 * R` from the candle high and
  applies from the next candle. It never moves down.
- A `FLIPPED` signal never creates or reverses a trade; it is an audit status only.

Position sizing: 1% of current equity risked per trade, capped at 20% of equity per
position and by available cash, with at most 5 open trades by default.

---

## 2. Project layout

```
Atlas/
├── main.py                 # Railway always-on scheduler
├── run_cache.py            # Job 0 manually
├── run_scan.py             # Job A manually
├── run_finalize.py         # Job B manually
├── check_feed.py           # inspect yfinance freshness
├── backtest.py             # historical replay using the same engine
├── config.yaml             # all editable settings
├── symbols.txt             # NIFTY 100 (.NS) watchlist
├── holidays.yaml           # NSE holidays / early closes
├── Procfile                # worker: python main.py
├── Dockerfile              # Python 3.11 image used by Railway
├── railway.toml            # Railway build/start configuration
├── .dockerignore           # keeps secrets/data out of the image
├── requirements.txt
├── .env.example
├── bot/
│   ├── config.py           # dataclasses + validation
│   ├── indicators.py       # EMA / ATR
│   ├── strategy.py         # pure signal rules
│   ├── paper_engine.py     # sizing, lifecycle, stats
│   ├── providers.py        # yfinance (read-only)
│   ├── market_hours.py     # holidays, closing times, job times
│   ├── storage.py          # SQLite repository + history cache
│   ├── sheets.py           # Google Sheets writer
│   ├── telegram_notifier.py
│   ├── jobs.py             # job logic + startup repair
│   └── runtime.py          # shared bootstrap/logging
└── tests/                  # pytest suite
```

At runtime the bot creates:

- `data/paper_trades.db` (or `DB_PATH`) — trades, signals, scan runs, job runs.
- `data/history/<SYMBOL>.csv` (or `CACHE_DIR`) — daily history cache.
- `data/bot.log` locally. On Railway, logs also go to stdout.

---

## 3. Requirements and install

Python **3.11+** (tested on 3.13).

```bash
cd Atlas
python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux/macOS:
source .venv/bin/activate

pip install -r requirements.txt
```

`.env` is optional locally and is never committed.

---

## 4. Configuration

All settings live in `config.yaml`:

| Key | Default | Meaning |
| --- | --- | --- |
| `symbols_file` | `symbols.txt` | Watchlist path, relative to `config.yaml`. |
| `timezone` | `Asia/Kolkata` | All schedules and quote timestamps. |
| `market_close` | `15:30` | Normal NSE close. |
| `pre_close_minutes` | `10` | Job A runs at close − 10 min. |
| `cache_time` | `15:00` | Job 0 time. |
| `finalize_delay_minutes` | `25` | Job B runs at close + 25 min. |
| `job_a_timeout_seconds` | `90` | Job A deadline. |
| `max_quote_age_seconds` | `90` | A quote older than this is stale. |
| `max_stale_symbols_pct` | `20` | Abort Job A if more than this % of quotes are stale. |
| `strategy.*` | see file | EMA lengths, support lookback, 60% trigger, ATR buffer, RR, trailing. |
| `paper.*` | see file | Capital, risk %, caps, slippage. |

`symbols.txt` holds one Yahoo Finance ticker per line, e.g. `RELIANCE.NS`. Lines
starting with `#` and blank lines are ignored.

### Holidays and early closes

`holidays.yaml`:

```yaml
holidays:
  2026-01-26:            # full-day holiday
  2026-11-09: "13:00"    # early-close trading day
  2026-12-25:
```

- **No value** (`null`) = full holiday, no jobs run.
- **`"HH:MM"` value** = trading day with an early close. Job times shift earlier.
- Weekends are non-trading automatically.
- **Update this file for every year and verify against the official NSE list.**
  The included dates are examples only.

---

## 5. Secrets and environment variables

Copy `.env.example` to `.env` for local use. On Railway, set the same values as
service variables. Secrets are never logged.

| Variable | Required | Description |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | optional | BotFather token. Telegram disabled if absent. |
| `TELEGRAM_CHAT_ID` | optional | Destination chat/channel id. |
| `GOOGLE_SHEET_NAME` | optional | Existing spreadsheet name or key. |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | optional | Service-account JSON string **or** path to a JSON file. |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | optional | Local JSON file alternative. |
| `DB_PATH` | Railway: yes | SQLite path. `main.py` defaults to `/data/bot.db` on Railway (falling back to `data/bot.db`). The manual scripts default to `data/paper_trades.db`. |
| `CACHE_DIR` | optional | History cache. Defaults to `<DB_PATH parent>/history`. |
| `LOG_LEVEL` | optional | `INFO` by default. Read by `main.py`. |

If Telegram or Sheets credentials are missing, that integration becomes a silent
no-op. Trading, SQLite, and the scheduler continue normally.

### Telegram setup

1. Message `@BotFather`, create a bot, copy the token.
2. Send your bot a message.
3. Get the chat id from
   `https://api.telegram.org/bot<TOKEN>/getUpdates`.
4. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
5. Run any job; you should receive a start/result message.

Telegram retries transient failures and never blocks a trade.

### Google Sheets setup

1. Create a Google Cloud project and enable the **Google Sheets API** and
   **Google Drive API**.
2. Create a **service account** and download its JSON key.
3. Create a spreadsheet and **share it as Editor** with the service account email
   (`...@....iam.gserviceaccount.com`).
4. Set `GOOGLE_SHEET_NAME` to the spreadsheet name (or key).
5. Provide credentials either way:
   - Railway: paste the whole JSON into `GOOGLE_SERVICE_ACCOUNT_JSON`.
   - Local: set `GOOGLE_SERVICE_ACCOUNT_FILE=secrets/service_account.json`, or put
     the path in `GOOGLE_SERVICE_ACCOUNT_JSON`.
6. The bot creates the tabs it needs on first write:
   `Trades`, `Signals`, `Scans`, `Summary`, `Log`.

Sheets writes are batched, retried, and failure-isolated: a Google outage cannot
roll back or block a paper trade.

---

## 6. Running locally

Run from the repository root. Each script is a single short job, not a
loop. Reruns are idempotent for the same date.

```bash
python run_cache.py       # Job 0
python run_scan.py        # Job A
python run_finalize.py    # Job B
python check_feed.py      # live quote freshness
python check_feed.py --symbols RELIANCE.NS,TCS.NS
```

The manual scripts use the current Asia/Kolkata time, so run them during the
expected window if you want the same behaviour as production. SQLite is the source
of truth and is shared with `main.py` when `DB_PATH` points at the same file.

### Backtest

The backtester reuses the exact live strategy and paper engine:

```bash
python backtest.py                       # full configured watchlist
python backtest.py --bars 250            # last 250 daily candles per symbol
python backtest.py --start 2025-01-01 --end 2026-06-30
python backtest.py --symbols RELIANCE.NS,TCS.NS
python backtest.py --no-compounding
python backtest.py --csv trades.csv
```

It downloads ~2 years of daily history via yfinance. Results are research output,
not a promise of live performance.

### Tests

```bash
cd Atlas
python -m pytest -q
```

The suite covers indicators and every strategy rule, sizing, stop-before-target
ordering, gaps, trailing, config rejection of disabled filters, SQLite/cache,
Sheets/Telegram failure handling, stale-quote abort, early close, non-trading days,
Job A/B idempotency, missed-day replay, startup repair, and the backtester.

---

## 7. Railway cron mode (Free plan, single daily run)

`railway.toml` and `Dockerfile` run `python -u run_daily.py` with `restartPolicyType = "NEVER"`.
(`main.py` and `Procfile` remain unchanged for always-on hosts such as a local VM.)

### Cron Schedule & Variables
- **Railway Cron Schedule (UTC):** `25 9 * * 1-5` (starts ~14:55 IST, Mon–Fri)
- **Volume:** Mount a Railway Volume at `/data`
- **Required / Recommended Variables:**
  - `DB_PATH=/data/bot.db`
  - `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
  - `GOOGLE_SHEET_NAME`, `GOOGLE_SERVICE_ACCOUNT_JSON`
  - If the `/data` volume is not writable, set **`RAILWAY_RUN_UID=0`** in Railway Variables.

### Storage Test Procedure
Before going live, run `check_storage.py` twice in Railway (or via `railway run`):
1. First run logs and sends Telegram: `Storage test: run #1`
2. Second run (after a redeploy/restart) must report: `Storage test: run #2`
If it resets to `#1`, the `/data` volume is not mounted properly.

### Staging Test with Time Overrides
To test the full `run_daily.py` flow outside market hours, temporarily set in Railway Variables (or `.env`):
```env
JOB0_TIME=19:00
JOBA_TIME=19:02
JOBB_TIME=19:04
FORCE_TRADING_DAY=true
```
Remove these overrides before live trading. `run_daily.py` logs a clear `WARNING` whenever any override is active.

### First-Week Checklist
- Confirm `Storage test: run #2` passes across a redeploy.
- Confirm Telegram receives `Daily run started`, `SCAN REPORT`, and `CLOSE REPORT` after 15:55 IST.
- Confirm Google Sheets (`Trades`, `Signals`, `Scans`, `Summary`, `Log`) updates after Job A and Job B.
- Confirm Friday's Job B sends the weekly `bot.db` backup document to Telegram (or run `python run_finalize.py --export-db`).
- Run `python backtest.py --years 5 --risk-sweep 0.5,1,1.5,2,3` to inspect risk/drawdown sensitivity.

---

## 7b. Always-on worker (VM / local)

The root `Procfile` starts **one always-on worker**:

```
worker: python main.py
```

APScheduler runs in-process, so **do not use external cron and do not run more
than one replica** when using `main.py`.

### Steps

1. Push this repository to GitHub.
2. In Railway, **New Project → Deploy from GitHub**.
3. Make sure the service **Root Directory** is the repository root (not a
   subdirectory).
4. Add a **Volume** mounted at `/data`.
5. Add the environment variables from section 5. At minimum set `DB_PATH=/data/bot.db`.
6. Set the service to **1 replica**.
7. Deploy. Railway builds the root `Dockerfile` and starts `main.py`.
8. Check **Deploy Logs** for:
   - `Starting paper bot; DB=/data/bot.db ...`
   - `BOT STARTED (PAPER ONLY)` in Telegram with the next scheduled runs.
9. Confirm the Google Sheet fills after the next job.

### Restart and failure behaviour

On every start the worker:

1. Loads the SQLite database.
2. Runs a repair pass that replays completed daily candles for open trades. It is
   safe to run repeatedly because `last_managed_date` advances.
3. Schedules the next 8 days of jobs.
4. Sends the "Bot started" Telegram message with upcoming runs.

Misfire handling:

- **Job A (`SCAN`):** 120 s grace. If it is later than that, it is recorded as
  `MISSED`, no entry is taken, and an alert is sent. It is never run on startup
  outside its window.
- **Job 0 / Job B:** 30 min grace.
- Jobs use `coalesce=True` and `max_instances=1`.
- SIGTERM lets the current job finish or abort safely, closes SQLite, and exits.

A daily heartbeat alerts you if no scheduled job ran by close + 60 min.

---

## 8. Outputs

### SQLite

Tables: `trades`, `signals`, and `runs`. SQLite is written before any Telegram
or Sheets call, so a notification failure never loses a trade.

If `DB_PATH` already contains a database from an older incompatible version, the
bot renames it to `<name>.legacy-<timestamp>.db` and creates a fresh database.
The old file is preserved, and a warning is written to the logs.

Each trade stores the audit snapshot: EMA20/50/100, ATR, signal close, quote time
and quote staleness.

### Google Sheets tabs

- **Trades** — one row per paper trade, upserted by `Trade ID`.
- **Signals** — every signal candidate, with entry decision, reason, indicator
  snapshot, staleness, and final `CONFIRMED` / `FLIPPED` status.
- **Scans** — one row per `(Date, Job)`.
- **Summary** — count/win-rate/equity/drawdown metrics.
- **Log** — job start/finish/error events.

---

## 9. Assumptions and limitations

- **Paper only.** No broker, no order router, no real fills. All PnL is simulated.
- **Data quality:** yfinance is free, can be delayed by minutes, occasionally
  returns empty batches, and is not an exchange-grade feed. Job A aborts if too
  many quotes are stale, but it cannot detect every bad print. Verify the feed with
  `check_feed.py` and against TradingView before trusting results.
- **Provisional candle:** built from one batched 1-minute request. It approximates
  the day's OHLC from the bars returned; it is not the official closing auction.
- **Entry timing:** entries use the provisional close plus 0.05% slippage. There is
  no same-day management; a trade opened on `D` is first managed on `D+1`.
- **Gap fills:** a gap through the stop exits at the open, worse by 0.05%. A gap
  through the target is not assumed to fill at the target; the engine only marks
  the target when the high reaches it and then trails from the next candle.
- **Costs:** only fixed 0.05% slippage. Brokerage, STT, exchange charges, GST,
  stamp duty, taxes, liquidity, and market impact are ignored.
- **Corporate actions:** history is downloaded with `auto_adjust=False`; splits and
  dividends are not separately modelled.
- **Holidays:** `holidays.yaml` is manual. A wrong or missing date can cause a
  missed or spurious session.
- **Universe:** NSE tickers with the `.NS` suffix. Symbols with poor Yahoo coverage
  will be skipped or repeatedly stale.
- **Single instance:** the in-process scheduler must run as exactly one Railway
  replica. The SQLite database and the volume are not designed for concurrent
  writers.
- **Rule 6:** with the default `trend_ema: 50`, rule 6 duplicates rule 1. It is
  kept intentionally because it is part of the specified strategy.
- **Filter flags:** `require_50_above_100`, `require_100_rising`, `use_adx`, and
  `support_candle_can_trigger` are validated as false and are not implemented.
- **History requirement:** EMAs need warm-up bars. Newly listed symbols or very
  short histories will not produce signals until enough candles exist.

---

## 10. Safety checklist before running

- [ ] `config.yaml` matches your intended strategy parameters.
- [ ] `symbols.txt` contains only symbols you intend to paper trade.
- [ ] `holidays.yaml` is current for the year.
- [ ] `DB_PATH` points at persistent storage (`/data/bot.db` on Railway).
- [ ] Google Sheet is shared with the service account.
- [ ] Telegram test message arrives.
- [ ] Railway service has **1 replica** and a mounted volume.
- [ ] You understand this project **never places real orders**.
