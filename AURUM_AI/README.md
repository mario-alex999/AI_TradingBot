# AURUM AI — Module 01: Market Data Collection Engine

> **READ-ONLY.** This module never places, modifies or closes trades. The MetaTrader 5 package is
> wrapped in an allowlist proxy (`ReadOnlyMT5`) that blocks every trading function, and only
> **DEMO** accounts are accepted — real and contest accounts are rejected and disconnected.

## 1. What it does
Connects Python to a MetaTrader 5 terminal and, for each configured instrument and timeframe:

1. Verifies the terminal is running, connected, and logged in to a **demo** account.
2. Checks each symbol exists (selecting it in Market Watch if needed) and snapshots its specification
   (digits, point, contract size, tick size/value, volume min/max/step, spread, bid/ask, trade mode).
3. Stores the current tick (bid, ask, last, spread, UTC tick time).
4. Downloads up to 500 historical candles with `copy_rates_from_pos` (D1, H4, H1, M15, M5), converts broker
   server time to **UTC**, and excludes the still-forming candle (no look-ahead bias).
5. Saves an immutable **raw** snapshot (`data/raw/…`), validates the data, saves a **processed** snapshot
   (`data/processed/…`), and upserts it into PostgreSQL/TimescaleDB with its quality status.
6. Logs every run and every data-quality issue to the database; exports to CSV/Parquet on request.

Instruments: EURUSD, GBPUSD, XAUUSD, US30 (broker names configurable). If a symbol is missing at your
broker, it is reported and the rest are still collected.

When the MT5 PC is offline, the hosted API can keep prices updating from a cloud backup feed (Twelve Data). Broker
prices always replace backup prices, and Module 06 sends any trade sized on a backup price to review. See
[docs/BACKUP_PRICES.md](docs/BACKUP_PRICES.md).

### Data quality rules
| Check | Severity | What happens |
|---|---|---|
| High < max(O,C,L) or Low > min(O,C,H) | error | stored, `quality_status=invalid`, issue logged with the prices |
| Price ≤ 0, missing O/H/L/C | error | stored as `invalid`, issue logged |
| Missing timestamp | error | cannot be stored (no key); issue logged with raw MT5 values |
| Duplicate timestamp (identical / conflicting) | warning / error | first copy kept and flagged `duplicate`; all copies recorded in the issue |
| Timestamps out of order | warning | sorted; inversion count logged |
| Gap during weekend / daily break / holiday / early close | info | `market_closure_gap`. With `trading_day_start` (17:00 New York for all shipped instruments) a holiday runs from that time the day before, so the evening before Christmas or New Year's Day is a closure; `early_closes` lists days a market stops early (gold 13:45, US30 13:15 New York on 24 Dec 2026) |
| Short candle missing inside a `rollover_quiet` window (FX daily rollover, 17:00–17:30 New York) | info | `rollover_gap` (not an unexpected gap, so it does not block trade ideas) |
| Gap while the market should be open (outside rollover) | warning | `missing_candles` with first/last missing time |
| Open–previous-close jump > `GAP_RANGE_MULTIPLE` × median range | warning | `suspect` + `abnormal_gap` |
| Forming candle | info | excluded (default) or stored with `is_complete=false` |
| Stored complete candle changed by the broker | warning | `candle_revision` with old/new values, then updated |
| Symbol / data unavailable | error | `instrument_unavailable` / `no_data` |

Nothing is deleted silently. Exports and the `validated_candles` view exclude `invalid` and incomplete candles by default.

### Traceability
Every candle row keeps `broker_symbol`, the original `mt5_time` (server epoch seconds), `collection_run_id`,
`source` (`mt5`, also for the MetaApi backend, which reads the same broker server; or `twelvedata` for the backup feed), `ingested_at` and `updated_at`. Ticks keep `source` too. Each run's raw MT5 response is kept in
`data/raw/<YYYYMMDD>/<run_id>/<SYMBOL>_<TF>.parquet`.

## 2. Required software
* Windows 10/11 (the `MetaTrader5` Python package is Windows-only). **On a Mac or Linux, or with no PC at all:** set
  `MARKET_DATA_BACKEND=metaapi` and read the same MT5 demo account through MetaApi's cloud API. Every command below
  then works the same way, and the hosted API can collect by itself. See [docs/BROKER_METAAPI.md](docs/BROKER_METAAPI.md)
* MetaTrader 5 terminal from your broker, logged in to a **demo** account
* Python 3.11 or 3.12, 64-bit (must match the 64-bit terminal)
* PostgreSQL 14+ with TimescaleDB 2.x — easiest via Docker Desktop (`docker-compose.yml` included);
  plain PostgreSQL also works (see §8)
* Git (optional)

## 3–5. Install on Windows (PowerShell, from the `AURUM_AI` folder)
```powershell
py -3.11 -m venv .venv
```
```powershell
.\.venv\Scripts\Activate.ps1
```
```powershell
python -m pip install --upgrade pip
```
```powershell
pip install -r requirements.txt
```
If PowerShell blocks activation: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.
Optional: `pip install -e .` adds an `aurum` command (`aurum check` = `python -m aurum.cli check`).

## 6. Configure MetaTrader 5
1. Install MT5 from your broker and log in to a **demo** account (File → Open an Account → Demo).
2. **Allow algorithmic trading** (Tools → Options → Expert Advisors) is *not* needed for reading
   data and can stay off (this module never trades).
3. Copy the settings file and edit it:
   ```powershell
   Copy-Item .env.example .env
   ```
   ```powershell
   notepad .env
   ```
   * `MT5_TERMINAL_PATH` – e.g. `C:\Program Files\MetaTrader 5\terminal64.exe` (empty = use the running terminal).
   * `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER` – optional; leave empty to use the account already logged in.
   * `MT5_SERVER_TIMEZONE` – **important**: the broker server clock's time zone. MT5 returns times in server
     time. Most "GMT+2/GMT+3" brokers = `Europe/Athens`; UTC servers = `Etc/UTC`. Check: compare the time
     in Market Watch with UTC. `auto` estimates a fixed offset (no DST handling) while the market is open.
     **Daylight saving:** use an IANA zone (not a fixed offset) so summer/winter switches are applied per
     candle. As a safeguard, `check` and every `collect` run (including each `--loop` pass) compare the live
     broker clock with the configured zone *for today's date*; on a mismatch `check` fails and `collect`
     stops before storing anything, so shifted candles are never written.

## 7. Configure broker symbols
Edit `config/instruments.yaml`. Set `broker_symbol` to the exact name shown in your Market Watch
(e.g. `EURUSD.m`, `XAUUSD+`, `GOLD`, `US30.cash`, `DJ30`). Adjust `trading_hours` to your broker's
contract specification so market closures are not reported as data gaps. Hours are written in the
`timezone` given in that block (default `UTC`); the shipped file uses `America/New_York`, so the schedule
follows US daylight-saving changes automatically (FX closes 17:00 New York time all year, which is
21:00 UTC in summer and 22:00 UTC in winter). The shipped values match Exness (`EURUSDm`, … and
`MT5_SERVER_TIMEZONE=Etc/UTC`). Choose which instruments and
timeframes are collected with `ENABLED_INSTRUMENTS` and `ENABLED_TIMEFRAMES` in `.env`.

## 8. Configure PostgreSQL / TimescaleDB
**Option A – Docker (recommended).** Set `DB_PASSWORD` in `.env` (letters and digits only: Docker
Compose treats ` #` as a comment and `$` as a variable, so such passwords reach the container altered),
leave `DATABASE_URL` empty, then:
```powershell
docker compose --env-file .env up -d
```
The container restarts automatically with Docker Desktop (`restart: unless-stopped`); data lives in the
`aurum_pgdata` volume. `docker compose down` stops it and keeps the data; `down -v` **deletes** the data.
**Option B – existing PostgreSQL.** Install TimescaleDB for your PostgreSQL version (optional), then in `psql`:
```sql
CREATE ROLE aurum LOGIN PASSWORD 'your_password';
CREATE DATABASE aurum OWNER aurum;
```
**Plain PostgreSQL fallback:** if the TimescaleDB extension is not installed, `init-db` creates the same tables
as ordinary PostgreSQL tables (same keys, constraints, indexes and upserts). Differences: no automatic
time-partitioning (chunks), no TimescaleDB compression/retention policies or time_bucket functions — fine for
Module 01 volumes (≈10k candles/run). Install TimescaleDB later and re-run `init-db`; existing data is migrated
into hypertables (`migrate_data => TRUE`).

**Quick start without PostgreSQL (development only):** `DATABASE_URL=sqlite:///data/aurum.db` in `.env`.

## 9. Initialise the database
```powershell
python -m aurum.cli init-db
```
Idempotent — safe to re-run. Equivalent: `python scripts/setup_database.py`. Migrations: see
`sql/migrations/README.md`.

## 10. Connection test
```powershell
python -m aurum.cli check
```
Shows account, server, broker, account type (must be DEMO), terminal build, broker clock, each symbol's
availability with bid/ask/spread, and database/TimescaleDB status. Exit code 0 = all checks passed.

## 11. Collect historical candles
```powershell
python -m aurum.cli collect
```
```powershell
python -m aurum.cli collect --symbol EURUSD
```
```powershell
python -m aurum.cli collect --symbol EURUSD --timeframe M15
```
* First run downloads `HISTORICAL_CANDLE_COUNT` (500) candles per series; later runs are **incremental**
  (only new candles plus a 5-candle overlap). `--full` re-downloads the full count.
* `--loop` repeats every `COLLECTION_INTERVAL_SECONDS` until Ctrl+C.
* When the database connection drops while a series is being saved (seen on the PC with a hosted database:
  `server closed the connection unexpectedly`), that series is tried again on a new connection after
  `COLLECTION_DB_RETRY_DELAY_SECONDS` (2 s), up to `COLLECTION_DB_RETRIES` times (1). Only if the retry fails too is
  the step logged as failed. A save that needed a retry is logged as success with "saved after 1 database reconnect".
  Candle writes are upserts, so a retry never stores a candle twice. `COLLECTION_DB_RETRIES=0` turns this off.
* `python -m aurum.cli specs` shows instrument specifications.

### Run continuously, including after a restart
```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1
```
Registers the **AURUM AI Collector** scheduled task: one minute after you sign in to Windows it starts
`scripts/run_collector.py` (hidden). The supervisor starts Docker Desktop + the database container if needed,
then keeps `collect --loop` running. MT5 is opened from `MT5_TERMINAL_PATH` and logs in with its saved
password; whenever MT5 is closed, logged out or disconnected (or the DB / broker-clock check fails) the
collector exits and is retried (30 s, doubling to 10 min) until things are healthy again.
* Pause: create an empty file `COLLECTOR_DISABLED` in the project folder; delete it to resume.
* Logs: `logs/supervisor.log` (start/stop/retry events), `logs/collector.out.txt` (collection tables).
* Remove autostart: `powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1 -Uninstall`.
* Needs a signed-in Windows session (MT5 runs on the desktop) and the PC awake - sleep pauses collection;
  missed candles are back-filled on the next run (incremental download with overlap).

## 12. Export
```powershell
python -m aurum.cli export
```
```powershell
python -m aurum.cli export --symbol XAUUSD --timeframe M15 --format csv
```
Writes `data/exports/<SYMBOL>/<TF>.csv` and `.parquet` with UTC timestamps (ISO-8601 `+00:00` in CSV).
Existing files are **not overwritten**: `--on-exists version` writes a timestamped copy, `--on-exists overwrite`
replaces explicitly. `--include-invalid` / `--include-incomplete` add flagged rows.

## 13. Automated tests
```powershell
python -m pytest
```
Tests mock MT5 (no terminal needed). Database tests run on SQLite; to also run them on PostgreSQL
(**drops and recreates the `public` schema of that database — use a dedicated test database**):
```powershell
$env:AURUM_TEST_DATABASE_URL="postgresql+psycopg://aurum:your_password@localhost:5432/aurum_test"; python -m pytest tests/test_database.py
```

## 14. Common errors
| Message | Fix |
|---|---|
| `The term 'py' is not recognized` | Python isn't installed (or has no launcher). `winget install -e --id Python.Python.3.11`, or the python.org installer with **Add python.exe to PATH** ticked; then open a new PowerShell window |
| `Activate.ps1 cannot be loaded because running scripts is disabled` | `Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned`, then activate again; or skip activation and use `.\.venv\Scripts\python.exe` instead of `python` |
| `The term 'docker' is not recognized` | Docker Desktop isn't installed. Install it (restart, open it once), or use the SQLite quick start: `DATABASE_URL=sqlite:///data/aurum.db` in `.env`, then `init-db` |
| Database `connection timeout expired` on port 5432 | The database isn't running: start Docker Desktop, `docker compose --env-file .env up -d`, wait for `docker ps` to show `healthy` |
| `The 'MetaTrader5' package is not installed` | Run on Windows inside the venv: `pip install MetaTrader5` |
| `initialize() failed (-10003 …)` | Terminal not found: set `MT5_TERMINAL_PATH`, start MT5 once manually, use 64-bit Python |
| `initialize() failed (-6 …) Authorization failed` | Leave `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER` empty to use the account already logged in; otherwise fix them (trading password, server name exactly as in MT5). Also check the terminal is logged in and `MT5_TERMINAL_PATH` points to that same terminal |
| `terminal is running but not connected` | Check internet / broker server in the terminal's bottom-right status |
| `… is a REAL account … only connects to DEMO` | By design. Log in to a demo account |
| `broker symbol 'XAUUSD' not found` | Fix `broker_symbol` in `config/instruments.yaml` (look in Market Watch → Symbols) |
| Candle times look 2–3 hours off | Set `MT5_SERVER_TIMEZONE` correctly (e.g. `Europe/Athens`) |
| `Unknown MT5_SERVER_TIMEZONE` on Windows | `pip install tzdata` |
| Many `missing_candles` warnings on weekends/rollover | Adjust `trading_hours` in `instruments.yaml` (`daily_breaks`, `holidays`, `early_closes`, `trading_day_start`, or widen `rollover_quiet`) |
| `connection refused` / `password authentication failed` (DB) | Start PostgreSQL/Docker; check `DB_*` in `.env` |
| `Database schema not initialised` | `python -m aurum.cli init-db` |
| `Export exists - not overwritten` | Intended; use `--on-exists version` or `overwrite` |
| `copy_rates_from_pos returned no data` | Open the chart once in MT5 or increase "Max bars in chart" (Tools → Options → Charts) |

## Module 02 - COT Institutional Intelligence Engine
CFTC Commitments of Traders positioning (Legacy, TFF, Disaggregated) for EURUSD, GBPUSD, XAUUSD and US30:
ingestion with full source traceability, look-ahead-safe metrics, institutional intelligence reports, a
FastAPI backend and the COT dashboard in `aurum-frontend`. Read-only; no trading.
```powershell
python -m aurum.cli init-db
python -m aurum.cli cot backfill --years 4
python -m aurum.cli cot report --instrument EURUSD
python -m aurum.api                      # backend API on http://127.0.0.1:8000 (docs at /docs)
```
Documentation: [docs/MODULE_02_COT.md](docs/MODULE_02_COT.md) (overview, database, API, dashboard),
[docs/COT_METHODOLOGY.md](docs/COT_METHODOLOGY.md) (definitions, formulas, timing, limitations),
[docs/COT_OPERATIONS.md](docs/COT_OPERATIONS.md) (exact commands, scheduling, troubleshooting).

## Module 03 - Technical Analysis and SMC Engine
Deterministic, explainable price-action analysis on Module 01's stored candles: swings, internal/external
structure (HH/HL/LH/LL), BOS and CHoCH (close-confirmed), displacement, order blocks with mitigation states,
fair value gaps, balanced price ranges, liquidity pools with sweeps and breaks, inducement candidates,
premium/discount with Fibonacci levels, OTE, support/resistance zones, multi-timeframe confluence and an
explainable score, with optional COT context from Module 02. Non-repainting; analysis only - no MT5 connection,
no trading.
```powershell
python -m aurum.cli init-db
python -m aurum.cli analyze run --symbol EURUSD --timeframe H1
python -m aurum.cli analyze confluence --symbol EURUSD
```
API: `/api/v1/analysis/technical/{symbol}`, `/analysis/confluence/{symbol}`, `/analysis/market-structure`.
Documentation: [docs/MODULE_03_TECHNICAL_ANALYSIS.md](docs/MODULE_03_TECHNICAL_ANALYSIS.md) (definitions,
configuration, API, database, limitations). Settings: `config/analysis.yaml`.

## Module 05 - AI Analysis and Decision Engine

Turns the stored outputs of Modules 01-04 into explained trade candidates for a person to approve or reject. **It cannot
place a trade.** Approval writes a record and nothing else.

```
python -m aurum.cli init-db
python -m aurum.cli decide check
python -m aurum.cli decide run --symbol EURUSD --no-ai
python -m aurum.cli decide list
python -m aurum.cli ai bias --symbol EURUSD
```

Start with [docs/MODULE_05_AI_ENGINE.md](docs/MODULE_05_AI_ENGINE.md).

## Module 06 - Advanced Risk Management Engine

Decides whether a proposed trade fits the account's limits and how large it may be: **PASS, REVIEW, BLOCK or ERROR**,
explained rule by rule. It covers position size from the broker specification (floored, never rounded up), loss limits,
drawdown, losing streaks, portfolio and correlated exposure, market filters, and persistent locks with a kill switch.
**It cannot place, modify or close a trade.**

```
python -m aurum.cli init-db
python -m aurum.cli risk health
python -m aurum.cli risk status
python -m aurum.cli risk size -s EURUSD -d BUY --entry 1.1001 --sl 1.0981 --tp 1.1051
python -m aurum.cli risk assess -s EURUSD -d BUY --entry 1.1001 --sl 1.0981 --tp 1.1051
python -m aurum.cli risk simulate
```

Start with [docs/MODULE_06_README.md](docs/MODULE_06_README.md). n8n in Docker: [docs/N8N_SETUP.md](docs/N8N_SETUP.md).

## Module 07 - Human Approval and Trade Management Engine

Every trade idea needs an explicit, signed-in person to approve it, after Module 06 and 14 server-side checks.
**APPROVE** creates an execution *request* for Module 09, which re-checks it and places it on the DEMO account as a limit
order at the approved entry (at market only when the price is already slightly better than the entry).
Module 07 never places, modifies or closes a trade and never connects to MT5. A Module 06 BLOCK can never be approved as it stands; a person can override a block made only of limit rules after
reviewing it (docs/module07/RISK_OVERRIDE.md).

```
python -m aurum.cli init-db
python -m aurum.cli users create alice --role admin     # password prompted, hidden
python -m aurum.cli approvals status
python -m aurum.cli approvals worker                    # expiry, handoff, outbox, notifications
```

Start with [docs/module07/README.md](docs/module07/README.md).

## Module 04 - Market Intelligence Engine

Trading sessions and kill zones, session levels and liquidity, the economic calendar (official central-bank and
statistics-agency schedules, plus a paid provider if configured), central-bank rates, macro indicators, official news,
volatility and market conditions. Official sources only; unavailable data is shown as unavailable, never filled in.
Read-only: no trading endpoints.

```
python -m aurum.cli init-db
python -m aurum.cli intelligence check
python -m aurum.cli intelligence calendar-update
python -m aurum.cli intelligence analyze --symbol EURUSD
```

Start with [docs/MODULE_04_MARKET_INTELLIGENCE.md](docs/MODULE_04_MARKET_INTELLIGENCE.md). On the hosted set-up, WF08-10
(Module 08) refreshes the calendar, news and macro data on schedule.

## Module 08 - Workflow Orchestration (n8n control plane)

Registers, versions, triggers and follows the n8n workflows, routes events, retries safely, runs schedules and audits
every change. Ten workflows (WF08-01 to WF08-10) sequence the pipeline from market data to human approval, monitor
positions and the platform, and keep the COT, calendar, news and macro data current. **n8n only sequences calls; the
modules decide.** No workflow places, approves or executes a trade, and n8n never connects to MT5.

```
python -m aurum.cli orchestration status
python -m aurum.cli orchestration health
python -m aurum.cli orchestration worker        # or the per-minute tick endpoint on a serverless host
python -m aurum.cli orchestration setup-wf08-01 --n8n-workflow-id <id>     # one setup command per workflow
```

Start with [docs/MODULE_08_README.md](docs/MODULE_08_README.md).

## Module 09 - MT5 Trade Execution (DEMO accounts only)

The only part of AURUM that places, modifies or closes an order. It takes trades a person approved in Module 07,
re-verifies the approval and a fresh Module 06 assessment, checks the account, symbol, price, spread, stops, volume and
margin, then places **one limit order at the approved entry** (stop-loss and take-profit attached; at market only when the price is already up to 25% of the stop distance better than the entry)
on an allowed **DEMO** account (MetaApi). It fills only if the price reaches the entry, and Module 09 cancels it when the
trade idea expires, the take-profit is reached first, or someone presses Stop execution. Uncertain outcomes are
reconciled against the account and never re-sent. A kill switch holds new orders and cancels waiting limit orders without
touching open positions. Live trading is disabled in
code, and the module **ships switched off** (`EXECUTION_MODE=off`; `dry_run` runs every check without sending).
n8n never talks to MT5 or the broker. Tested with a mock broker and a mocked MetaApi only.

```
python -m aurum.cli execution status
python -m aurum.cli execution run          # one pass, exactly as the worker runs it
```

Start with [docs/MODULE_09_EXECUTION.md](docs/MODULE_09_EXECUTION.md). Dashboard: *Trading → Trade Execution*.

## Module 10 - Intelligence & Observability Centre

Reads the records of Modules 01 to 09 and the account mirror and reports two things. **Trading Intelligence:**
broker-confirmed results of the trades AURUM sent, traced back to the approval (R multiples from the approved risk,
equity and drawdown, attribution by strategy, instrument, session and more, the AI idea funnel, execution quality,
portfolio), with BACKTEST, SIMULATION, DEMO and LIVE always kept apart, data-quality statuses and N/A instead of
invented figures. **Operations Intelligence:** functional health of every module and n8n, workflow reliability, an
error index, alerts (deduplicated, escalated, sent to Telegram) and incidents, availability, and frozen reports. It
runs as the worker's `monitoring` step (every 5 minutes) and never places, changes or closes an order or changes a
risk setting.

Start with [docs/MODULE_10_MONITORING.md](docs/MODULE_10_MONITORING.md) and [docs/MODULE_10_METRICS.md](docs/MODULE_10_METRICS.md).
Dashboard: *Intelligence Centre → Trading Intelligence, System Health, Reports*.

## Project layout
```
aurum/  config.py · logging_config.py · cli.py
        analysis/                        Module 03: market_structure · smart_money · support_resistance ·
                                         multi_timeframe · scoring · models · services · cli
        cot/                             Module 02: client · parsers · release timing · validation ·
                                         calculations · positioning · divergence · intelligence · exports · cli
        api/                             FastAPI backend (python -m aurum.api) · routes/cot.py ·
                                         routes/technical_analysis.py · jobs
        gateways/mt5_gateway.py          read-only MT5 access, demo enforcement, broker clock
        collectors/                      candles · ticks · instrument specs · backup_prices (Twelve Data, MT5 offline)
        services/                        market_data_service (orchestration) · validation_service
        database/                        connection · models (SQLAlchemy) · repository (upserts)
        market_intelligence/             Module 04: sessions · levels · liquidity · economic_calendar · macro ·
                                         news · volatility · conditions · service · cli
        risk/                            Module 06: calculator · account · portfolio · rules · engine ·
                                         repository · service · simulation · cli (never places trades)
        approvals/                       Module 07: human approval, trade-management requests, notifications
        execution/                       Module 09: state machine · checks · broker adapters (MetaApi, mock) · reconciliation
        monitoring/                      Module 10: sources · metrics · analytics · operations · alerts · reports (read-only)
        orchestration/                   Module 08: registry · executions · events · worker · one module per
                                         WF08 workflow (n8n files in n8n/workflows/)
        exporters/market_data_exporter.py
sql/schema.sql  sql/migrations/   config/instruments.yaml · cot.yaml · analysis.yaml · risk.yaml   scripts/setup_database.py
data/raw · data/processed · data/exports   logs/aurum.log (JSON lines)   tests/
```
Security: secrets live only in `.env` (git-ignored), are `SecretStr` in code, and a log filter masks them.
