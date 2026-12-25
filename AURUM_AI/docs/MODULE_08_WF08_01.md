# WF08-01 — Market Monitoring Scheduler

Starts an analysis cycle for every configured instrument and timeframe **once its latest candle has closed**, and never
twice for the same candle. Built from *AURUM AI — Module 08: Complete n8n Automation Architecture* (section 3, WF08-01) on
top of the Module 08 core.

> WF08-01 only **requests** analysis. It reads no broker data, has no MT5 access and cannot place, approve or execute a
> trade. Every rule it branches on is decided by the AURUM backend; n8n only sequences the calls.

## How it runs

```
AURUM schedule (Module 08, cron in UTC, editable from the backend)
  └─▶ n8n webhook  aurum-wf08-01-market-monitoring   (executionId, attempt, environment, input)
        1  Accept + callback "started"
        2  Load automation configuration ........ GET  /orchestration/market-monitoring/config
        3  Check system health .................. GET  /orchestration/market-monitoring/preflight
        4  Essential services available? ........ no → callback "completed" (status: skipped, reasons)
        5  Get eligible symbols and timeframes .. GET  /orchestration/market-monitoring/eligible
        6  Split out / loop over instruments
        7  Check candle completion .............. GET  /orchestration/market-monitoring/candle-status
        8  Candle closed and settled? ........... no → record "not_ready"
        9  Check duplicate analysis ............. GET  /orchestration/market-monitoring/dispatch-status
       10  Already requested? ................... yes → record "duplicate"
       11  Request analysis ..................... POST /orchestration/webhooks/n8n/events  (ai.analysis.requested)
       12  Record the result .................... callback "completed" with every pair's outcome
           (continue to next instrument: every branch returns to the loop)
```

* **Trigger.** The document's "Schedule Trigger" is the Module 08 schedule, so the timing is stored, versioned and editable
  in AURUM (Orchestration page → Schedules, or `PUT /orchestration/schedules/{id}`), and every run is a tracked AURUM
  execution with retries and dead letters. Default: `1-59/5 * * * *` in UTC — one minute after every M5 close, which also
  covers every M15, H1, H4 and D1 close.
* **Candle-close rule.** A pair is ready only when Module 01 has stored a *closed* candle and `settle_seconds` (default
  60) have passed since it closed. Forming candles are never used. A ready candle older than `stale_factor` × its period
  is flagged `stale` (collection behind or market closed); because it was already requested, it is skipped as a duplicate.
* **Duplicate prevention, two layers.** Step 9 skips candles already requested; the request event also carries the
  idempotency key `wf08-01:<SYMBOL>:<TF>:<candle open UTC>`, which the event store accepts only once, so overlapping or
  retried runs still cannot request the same candle twice (a repeat returns `duplicate: true`).
* **What gets requested.** One `ai.analysis.requested` event per new candle (payload: symbol, timeframe, timeframes,
  candle_open, reason), published as `sourceModule: n8n`. It is consumed by WF08-02 once that is built (subscribe it to
  `ai.analysis.requested`). Set `request_event: technical.analysis.requested` to target Module 03 instead.
* **Failures.** A failed configuration, health or eligibility call ends the run with callback `failed`
  (`DEPENDENCY_UNAVAILABLE`, retryable) and AURUM retries with backoff. A failure on one pair is recorded and the loop
  continues; the run then completes with status `partial`.
* **Off switch.** `market_monitoring.enabled: false` (versioned config, `PUT /orchestration/config`) makes the next run
  stop at step 4 before checking or requesting anything. Pausing the workflow in the registry also stops new runs.

## Configuration (`config/orchestration.yaml` → `market_monitoring`, then versioned in the database)

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Backend off switch for WF08-01 |
| `symbols` | EURUSD, GBPUSD, XAUUSD, US30 | Instruments monitored |
| `timeframes` | D1, H4, H1, M15, M5 | Timeframes monitored |
| `settle_seconds` | 60 | Wait after a candle closes before using it |
| `stale_factor` | 3.0 | Flag a closed candle older than factor × period |
| `request_event` | `ai.analysis.requested` | Or `technical.analysis.requested` |
| `require_module_01_data` | `true` | Stop when Module 01 has stored no candles at all |

A run can be narrowed with input `{"symbols": [...], "timeframes": [...]}`; `{"dryRun": true}` checks everything and
reports what it *would* request without publishing.

## Install

1. Prerequisites: API running (`python -m aurum.api`), n8n running (`docker-compose.n8n.yml`), the Module 08 core test
   workflow verified end to end, and the two n8n credentials the core uses:
   *AURUM Module 08 - webhook token* (Header Auth `X-AURUM-Webhook-Token`) and *AURUM Module 08 - service token*
   (Header Auth `Authorization: Bearer <service token>`).
2. Import the workflow (it arrives inactive):
   ```powershell
   docker exec aurum-n8n n8n import:workflow --input=/workflows/aurum_wf08_01_market_monitoring.json
   ```
   Open it in n8n, check that both credentials are selected on the webhook and HTTP nodes, and toggle it **Active**.
3. Link, version, validate, activate and schedule it in AURUM (safe to re-run):
   ```powershell
   python -m aurum.cli orchestration setup-wf08-01 --n8n-workflow-id <id from the n8n workflow URL>
   ```
4. Dry run once from the Orchestration page (trigger WF08-01 with input `{"dryRun": true}`) and check the execution's
   output lists every pair with `ready` or a reason.

### n8n Cloud

The JSON file above targets self-hosted n8n in Docker (`host.docker.internal`). n8n Cloud cannot reach your machine, so
the Cloud build is a separate file, `n8n/workflows/aurum_wf08_01_market_monitoring.cloud.json`. Import it, fill in its
*AURUM settings* node (`aurumApi` and the two `REPLACE_WITH_...` token placeholders) and activate it. It differs from the
Docker build in three ways:

* **API address.** The address lives in one node, *AURUM settings* (`aurumApi`). Set it to a public HTTPS URL of the
  AURUM API ending in `/api/v1/orchestration`, for example a reverse proxy or tunnel. Every request in the workflow goes
  only to this address.
* **Tokens.** Either n8n credentials (*Header Auth* `X-AURUM-Webhook-Token` on the webhook, *Custom Auth*
  `{"Authorization": "Bearer <service token>"}` on the 13 HTTP nodes), or, as deployed, both tokens in the *AURUM
  settings* node (`webhookToken`, `serviceToken`): the *Webhook token valid?* node answers 401 to any trigger without
  the right `X-AURUM-Webhook-Token`, and every HTTP node sends `Authorization: Bearer <serviceToken>`. Tokens in the
  settings node are readable by anyone who can open the workflow; move them to credentials when the instance is shared.
* **AURUM calls the Cloud webhook.** Set `n8n_webhook_base_url` (or `N8N_WEBHOOK_BASE_URL`) to
  `https://<your-instance>.app.n8n.cloud/webhook`. Then run step 3 with the Cloud workflow id, which is the last part of
  the workflow URL.

### Fully hosted (Vercel + Supabase + n8n Cloud)

The deployed demo runs without a resident Module 08 worker:

* **API**: Vercel project `aurum-api` (`AURUM_AI/api/index.py`), database on Supabase.
* **Worker pass over HTTP**: `POST /api/v1/orchestration/worker/tick` runs one worker pass (bridge, deliver, schedules,
  dispatch, time-outs, health when due, Module 05 signal outcomes every 5 minutes, Module 03 analysis snapshots when due (`aurum/orchestration/agent_runs.py`, see [MODULE_08_README.md](MODULE_08_README.md)); with `TWELVE_DATA_API_KEY` set, first the cloud backup price feed, which fetches
  only while the MT5 PC sends no prices: [BACKUP_PRICES.md](BACKUP_PRICES.md); with `FORK_SYNC_TOKEN` and `FORK_SYNC_REPO` set, last the `fork_sync` step, which merges this repository's deploy branch into the fork Vercel deploys from: `aurum-frontend/DEPLOY_VERCEL.md`). It accepts only service tokens with the `orchestration:tick` scope.
* **Timer**: Supabase `pg_cron` job `aurum-worker-tick` calls that endpoint every 2 minutes (`*/2 * * * *`) through `pg_net`. Its token is
  read from the Supabase vault (`aurum_tick_token`) at run time. Overlapping passes are safe (claims, leases and unique
  schedule slots).
* **Strategy evaluation timer**: the tick leaves out the Module 05 strategy evaluation (one instrument's backtest over
  its last `STRATEGY_EVALUATION_HOURS` of stored history), which takes longer than the tick's 60-second limit. A third
  `pg_cron` job, `aurum-strategy-evaluation` (`23 * * * *`, hourly), calls
  `POST /api/v1/orchestration/worker/strategy-evaluation` with the same vault token. `vercel.json` routes that path to
  its own function, `api/evaluate.py` (the same app, `maxDuration` 300). When no instrument is due it returns at once.
  Create it with
  `select cron.schedule('aurum-strategy-evaluation', '23 * * * *', $$ SELECT net.http_post(url := 'https://<api host>/api/v1/orchestration/worker/strategy-evaluation', headers := jsonb_build_object('Content-Type', 'application/json', 'Authorization', 'Bearer ' || (SELECT decrypted_secret FROM vault.decrypted_secrets WHERE name = 'aurum_tick_token')), body := '{}'::jsonb, timeout_milliseconds := 300000); $$);`
  and remove it with `select cron.unschedule('aurum-strategy-evaluation');`.
* **Keep-warm call**: a second `pg_cron` job, `aurum-keep-connection-warm` (`1-59/2 * * * *`), sends
  `GET /api/v1/health` on the odd minutes. Without it, about every second tick failed in `net._http_response` with
  "Error in the HTTP2 framing layer" and never reached the API: `pg_net` reused an HTTP/2 connection that Vercel had
  already closed during the 2-minute gap (two failures never came in a row). With a request every minute the connection
  stays open, and every tick has succeeded since 2026-12-24 16:57 UTC. The tick schedule itself is unchanged, so passes
  do not overlap any more than before. Create it with
  `select cron.schedule('aurum-keep-connection-warm', '1-59/2 * * * *', $$ SELECT net.http_get(url := 'https://<api host>/api/v1/health', timeout_milliseconds := 20000); $$);`
  and remove it with `select cron.unschedule('aurum-keep-connection-warm');`.
* **Service tokens**: `n8n-wf08-01` (`orchestration:view`, `orchestration:callback`) for the workflow, and
  `supabase-cron-tick` (`orchestration:tick`) for the timer. Rotate with `python -m aurum.cli users token-revoke <name>`
  and `token-create`, then update the n8n settings node or the vault secret.
* **Schedule**: `1-59/15 * * * 1-5` UTC (every 15 minutes on weekdays), chosen to stay inside a small n8n Cloud
  execution quota: about 2,100 runs a month. `1-59/5 * * * *` (the document's cadence) is about 8,900 a month. Change it
  on the Orchestration page or with `PUT /orchestration/schedules/{id}`.

### Moving to another n8n Cloud account

All ten WF08 workflows are plain files in `n8n/workflows/`, so a new n8n account is a re-import, not a rebuild:

1. **Import** `aurum_wf08_01_market_monitoring.cloud.json` and `aurum_wf08_02_...` to `aurum_wf08_10_...` (n8n: *Import
   from file*, or the n8n MCP server). In each *AURUM settings* node, replace `REPLACE_WITH_AURUM_SERVICE_TOKEN` and
   `REPLACE_WITH_AURUM_WEBHOOK_TOKEN` with the service token and `N8N_WEBHOOK_AUTH_TOKEN`; `aurumApi` already points at
   the hosted API. No n8n credentials are needed. Publish (activate) each workflow.
2. **Point AURUM at the new instance**: on the Vercel project `aurum-api`, set `N8N_BASE_URL` to
   `https://<instance>.app.n8n.cloud` and `N8N_WEBHOOK_BASE_URL` to `https://<instance>.app.n8n.cloud/webhook`, then
   redeploy. The webhook paths are fixed in the files, so dispatches reach the new workflows straight away.
3. **Re-link the workflow ids**. The new id is the last part of each workflow's URL in n8n. The Orchestration page can
   pause and resume a workflow but has no field for its n8n id, so use one of these:
   * `python -m aurum.cli orchestration setup-wf08-XX --n8n-workflow-id <id>` on a machine with the database settings.
     It pauses the workflow, sets the id and activates it again, skipping any step that is already done.
   * The API, as a signed-in administrator (`ORCH_MANAGE`): `POST /api/v1/orchestration/workflows/{workflow_id}/state`
     with `{"state": "PAUSED", "reason": "..."}`, then `PUT /api/v1/orchestration/workflows/{workflow_id}` with
     `{"n8nWorkflowId": "<id>"}`, then the same `state` call with `"ACTIVE"`. Session cookies also need the
     `X-CSRF-Token` header (from `GET /api/v1/auth/me`). An `ACTIVE` or `DEGRADED` workflow refuses a new id with 409
     `WORKFLOW_ACTIVE`.

   The registry keys are not all named after their WF08 number: the n8n *WF08-03 Trade Opportunity Processor* is
   `wf08-03-risk-approval`, and *WF08-06 Approved Trade Handoff* is `wf08-04-execution-handoff`. Dispatch does not need
   the ids, but WF08-08 uses them to name the AURUM workflow when n8n reports a crash, and the dashboard links to n8n
   with them. A workflow shown as `DEGRADED` stays so until its recent runs succeed: a new id does not clear it.
4. **Check**: send a dry run to `https://<instance>.app.n8n.cloud/webhook/aurum-wf08-09-health-watchdog` with the
   `X-AURUM-Webhook-Token` header (it answers `{"accepted": true}`; a wrong token gets 401), then watch the next
   scheduled WF08-01 run reach `COMPLETED` on the Orchestration page.

Runs that were dispatched to the old instance after it stopped answering end as `DEAD_LETTERED`; nothing is retried
against the new one.

A new instance numbers its executions from 1 again, so its callback ids (`<n8n execution id>-completed`) repeat ids the
old instance sent. AURUM stores each callback id together with its AURUM execution id, so a repeated id from a different
run is applied normally; only an exact replay for the same execution is recognised as a duplicate. (Before 30 Nov 2026
the id was stored alone: after the move, completed runs were taken for duplicates and ended as `TIMED_OUT`.)

## Tests

`tests/orchestration/test_wf08_01.py` (no n8n or MT5 needed): configuration defaults, preflight and the off switch,
eligible pairs and filters, closed-and-settled candle rule (forming candle ignored), stale and missing data, both
duplicate-prevention layers, n8n cannot publish decision events, installation from placeholder to ACTIVE with a schedule
one minute after M5 closes (idempotent), input contract enforcement, the HTTP routes with a service token, and static
checks of the workflow file (only AURUM URLs, only the callback and events endpoints are written to, every document step
present, every branch returns to the loop).

Not tested here: a live n8n instance (the import, credentials and execution are verified with step 4 above).
