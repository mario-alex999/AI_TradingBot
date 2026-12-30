# Module 08 — Workflow Orchestration, Integration and Automation Control Plane (Core)

Module 08 is the control plane between AURUM and n8n. It registers and versions workflows, triggers them, follows each
execution through to a callback, routes events, retries safely, parks permanent failures in dead letters, runs schedules,
hands out coordination leases, checks the health of every integration and audits every change.

**It does not trade.** Module 06 owns risk decisions, Module 07 owns human approval, Module 09 owns execution. n8n is a
workflow runner: it can *request* work (e.g. `ai.analysis.requested`) but can never publish a risk, approval or
execution decision, and nothing in Module 08 turns AI output into a trade.

## What is in the core

| Area | Where |
| --- | --- |
| State machines (execution, workflow, version) | `aurum/orchestration/states.py` |
| Event catalogue and envelope validation | `aurum/orchestration/catalogue.py` |
| Database (22 `orch_*` tables), migration `0010` | `aurum/orchestration/db_models.py`, `sql/migrations/0010_orchestration.sql` |
| n8n adapter + controlled test adapter | `aurum/orchestration/engines.py` |
| Registry, executions, events, operations | `registry.py`, `executions.py`, `events.py`, `operations.py` |
| Module gateway (health of Modules 01–10) | `aurum/orchestration/gateway.py` |
| HMAC signing, secret status | `aurum/orchestration/security.py` |
| Worker loop | `aurum/orchestration/worker.py` — `python -m aurum.cli orchestration worker`; each pass starts with `execution` (Module 09: picks up approved trades, checks and sends them to the DEMO account, reconciles; does nothing new while `EXECUTION_MODE=off`, [MODULE_09_EXECUTION.md](MODULE_09_EXECUTION.md)); every 5 minutes it labels Module 05 signal outcomes (entry reached, target or stop hit) for the AI Signals page; with `TELEGRAM_SIGNALS_ENABLED` on, `signal_posts` then replies under each idea posted to the Telegram channel with those outcomes and posts the Sunday scorecard ([module08/SIGNAL_POSTS.md](module08/SIGNAL_POSTS.md)); `analysis_snapshot` stores Module 03's multi-timeframe analysis for each enabled instrument (every `ANALYSIS_SNAPSHOT_INTERVAL_SECONDS`, default 15 minutes, only while new candles arrive) and `strategy_evaluation` runs Module 05's backtest for one instrument per pass over its last `STRATEGY_EVALUATION_HOURS` (default 24) of stored history, each instrument once per `STRATEGY_EVALUATION_INTERVAL_HOURS` (default 24), never in the same pass as a snapshot; the hosted HTTP tick leaves it out (60-second limit) and an hourly timer calls `POST /orchestration/worker/strategy-evaluation` instead, served on Vercel by its own function `api/evaluate.py` with a 300-second limit (`aurum/orchestration/agent_runs.py`; these keep the Market Structure, ICT/SMC and Strategy Evaluation agents and Module 10's `module_03` health current); once a trading day is over (then hourly) it merges every MT5 account's closed trades into the bot's overall trade history ([ACCOUNT_API.md](ACCOUNT_API.md)); with `TWELVE_DATA_API_KEY` set it also runs the Module 01 cloud backup price feed ([BACKUP_PRICES.md](BACKUP_PRICES.md)); with `MARKET_DATA_BACKEND=metaapi` it first runs `broker_feed`, which reads the MT5 demo account through MetaApi (prices, account mirror with the deal history at most every `METAAPI_HISTORY_SYNC_SECONDS`, candles; a closed instrument's candles every `METAAPI_IDLE_CANDLE_CHECK_MINUTES`), read-only, and stands by while the Windows PC collector is storing prices (`METAAPI_FEED_STANDBY_SECONDS`) ([BROKER_METAAPI.md](BROKER_METAAPI.md)); with `FORK_SYNC_TOKEN` and `FORK_SYNC_REPO` set it ends each pass with `fork_sync`, which merges the deploy branch into the fork Vercel deploys from (GitHub only; `aurum-frontend/DEPLOY_VERCEL.md`) |
| REST API | `/api/v1/orchestration` — `aurum/api/routes/orchestration.py` |
| Dashboard | aurum-frontend → *Others → Workflow Orchestration* (8 tabs) |
| Harmless test workflow | `n8n/workflows/aurum_core_test_echo.json` |
| Docker | `docker-compose.orchestration.yml` (worker) |

## What is deliberately NOT built

**n8n never executes a trade.** Module 09 (trade execution, DEMO accounts only, [MODULE_09_EXECUTION.md](MODULE_09_EXECUTION.md))
is the only part of AURUM that sends orders, and it runs inside the backend as the worker's first step (`execution`),
not in n8n. It ships switched off (`EXECUTION_MODE=off`). WF08-06 verifies and records the execution request Module 07
creates and reports whether Module 09 has picked it up (see [MODULE_08_WF08_06.md](MODULE_08_WF08_06.md)); WF08-07
watches the positions Module 07 holds, from Module 09's reports merged with the read-only account mirror; WF08-09
reports Module 09 as not deployed while it is switched off and checks `/execution/health` once it is on. No workflow
has an MT5 or broker node. The worker's `broker_feed` step (MetaApi) only reads: it sends GET requests to an allowlist of
read paths. Module 10 (Intelligence & Observability Centre, [MODULE_10_MONITORING.md](MODULE_10_MONITORING.md)) runs inside
the backend as the worker's `monitoring` step, not in n8n, and only reads; no new n8n workflow was added for it. The
Module 08 integration registry checks it in-process at `/monitoring/health`. The worker's `analysis_snapshot` and
`strategy_evaluation` steps also run in the backend, not in n8n, and only call Module 03 and Module 05 as they are; no
workflow was added for them. Long backtests (weeks of history) are not run by the hosted worker: each replayed hour costs
several seconds on the hosted API, so even the 300-second strategy-evaluation function covers about a day. Run them with
`python -m aurum.cli decide backtest`.
Which ideas reach a person (at most 5 a day, score above 60, at least 1:3, price not already next to the stop-loss) is not an n8n step either: Module 07 applies
its approval policy `intake` before it opens a request, and WF08-04 reports a filtered idea as skipped
([module07/APPROVAL_STATE_MACHINE.md](module07/APPROVAL_STATE_MACHINE.md)).
The Trade Learning Agent
([TRADE_LEARNING_AGENT.md](TRADE_LEARNING_AGENT.md)) also runs inside the backend, as the worker's `learning` step
(every 5 minutes, reads closed trades only); no n8n workflow was added for it. Trade-idea posts to a Telegram channel
(chart with the position box, [module08/SIGNAL_POSTS.md](module08/SIGNAL_POSTS.md)) happen inside WF08-04's `notify`
step, and the replies under them (entry reached, TP / SL hit, expired) and the Sunday scorecard come from the worker's
`signal_posts` step; they are read-only and no n8n workflow was added for them. Posting to a WhatsApp group is built but not switched
on (the Green-API route can get the number banned), and Meta's official WhatsApp Groups API is not built. All ten Module 08 workflows, WF08-01 to WF08-10, are built (see the
table below).

## Built workflows

| Workflow | n8n file | Install | Guide |
| --- | --- | --- | --- |
| WF08-01 Market Monitoring Scheduler | `n8n/workflows/aurum_wf08_01_market_monitoring.json` (Docker), `aurum_wf08_01_market_monitoring.cloud.json` (n8n Cloud) | `python -m aurum.cli orchestration setup-wf08-01 --n8n-workflow-id <id>` | [MODULE_08_WF08_01.md](MODULE_08_WF08_01.md) |
| WF08-02 Market Analysis Orchestrator | `n8n/workflows/aurum_wf08_02_market_analysis.json` | `python -m aurum.cli orchestration setup-wf08-02 --n8n-workflow-id <id>` | [MODULE_08_WF08_02.md](MODULE_08_WF08_02.md) |
| WF08-03 Trade Opportunity Processor | `n8n/workflows/aurum_wf08_03_trade_opportunity.json` | `python -m aurum.cli orchestration setup-wf08-03 --n8n-workflow-id <id>` | [MODULE_08_WF08_03.md](MODULE_08_WF08_03.md) |
| WF08-04 Human Approval Notification (also posts each idea to the Telegram channel when set up) | `n8n/workflows/aurum_wf08_04_approval_notification.json` | `python -m aurum.cli orchestration setup-wf08-04 --n8n-workflow-id <id>` | [MODULE_08_WF08_04.md](MODULE_08_WF08_04.md), [module08/SIGNAL_POSTS.md](module08/SIGNAL_POSTS.md) |
| WF08-05 Approval Response Handler | `n8n/workflows/aurum_wf08_05_approval_response.json` | `python -m aurum.cli orchestration setup-wf08-05 --n8n-workflow-id <id>` | [MODULE_08_WF08_05.md](MODULE_08_WF08_05.md) |
| WF08-06 Approved Trade Handoff | `n8n/workflows/aurum_wf08_06_trade_handoff.json` | `python -m aurum.cli orchestration setup-wf08-06 --n8n-workflow-id <id>` | [MODULE_08_WF08_06.md](MODULE_08_WF08_06.md) |
| WF08-07 Trade Monitoring Orchestrator | `n8n/workflows/aurum_wf08_07_trade_monitoring.json` | `python -m aurum.cli orchestration setup-wf08-07 --n8n-workflow-id <id>` | [MODULE_08_WF08_07.md](MODULE_08_WF08_07.md) |
| WF08-08 Error Handling and Recovery | `n8n/workflows/aurum_wf08_08_error_recovery.json` | `python -m aurum.cli orchestration setup-wf08-08 --n8n-workflow-id <id>` | [MODULE_08_WF08_08.md](MODULE_08_WF08_08.md) |
| WF08-09 System Health Watchdog | `n8n/workflows/aurum_wf08_09_health_watchdog.json` | `python -m aurum.cli orchestration setup-wf08-09 --n8n-workflow-id <id>` | [MODULE_08_WF08_09.md](MODULE_08_WF08_09.md) |
| WF08-10 News and COT Update Scheduler | `n8n/workflows/aurum_wf08_10_news_cot_updates.json` | `python -m aurum.cli orchestration setup-wf08-10 --n8n-workflow-id <id>` | [MODULE_08_WF08_10.md](MODULE_08_WF08_10.md) |

## Quick start

```bash
python -m aurum.cli init-db                       # adds the orch_* tables (existing tables untouched)
python -m aurum.cli orchestration status          # seeds config v1, integrations, test + reserved workflows
python -m aurum.cli orchestration health          # real checks of n8n, DB, event store, Modules 01-10
python -m aurum.cli orchestration worker          # or: docker compose -f docker-compose.orchestration.yml up -d --build
```

Then verify the n8n connection end to end with the harmless test workflow before installing WF08-01: import
`n8n/workflows/aurum_core_test_echo.json` (local n8n in Docker: [N8N_SETUP.md](N8N_SETUP.md)), activate it, and run
`python -m aurum.cli orchestration test-run`. For n8n Cloud and the fully hosted set-up (Vercel + Supabase + n8n Cloud)
see the *Install* section of [MODULE_08_WF08_01.md](MODULE_08_WF08_01.md); its *Moving to another n8n Cloud account*
part lists the steps to re-import all ten workflows on a new instance.

## Documents

* [Architecture](MODULE_08_ARCHITECTURE.md): principles, components and the data flow of an event-driven run.
* One guide per workflow, [WF08-01](MODULE_08_WF08_01.md) to [WF08-10](MODULE_08_WF08_10.md) (table above): how it
  runs, its configuration section, install steps, tests and what was verified on the hosted demo.
* [n8n in Docker](N8N_SETUP.md): running n8n locally and re-importing the workflow files.

Reference material that lives in the code rather than in separate documents:

| Topic | Where |
| --- | --- |
| Configuration (every section, with comments) | `config/orchestration.yaml`; validated by `aurum/orchestration/config_model.py`; versioned in the database and edited from the dashboard |
| Secrets and environment variables | `.env.example` (Module 08 block); values are never shown, only their fingerprints |
| REST API | `/api/v1/orchestration/...` in `aurum/api/routes/orchestration.py`; interactive reference at `/docs` on the API |
| Event catalogue | `aurum/orchestration/catalogue.py` |
| Execution, workflow and version states | `aurum/orchestration/states.py` |
| Database tables | `sql/migrations/0010_orchestration.sql`, `aurum/orchestration/db_models.py` |
| Webhook security (tokens, HMAC signatures) | `aurum/orchestration/security.py` |
| Permissions | `aurum/auth/roles.py` (`orchestration:*`) |
| Tests | `tests/orchestration/` (one file per workflow, plus `test_workflow_files.py` for the n8n files) |
