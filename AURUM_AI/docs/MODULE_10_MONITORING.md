# Module 10 - Intelligence & Observability Centre

Module 10 answers two questions from AURUM's own records:

* **Engine A, Trading Intelligence:** how did the trades AURUM sent actually do? It covers performance, R multiples,
  equity and drawdown, attribution by strategy, instrument, session and more, the AI idea funnel, execution quality and
  the portfolio. BACKTEST, SIMULATION, DEMO and LIVE are always kept apart.
* **Engine B, Operations Intelligence:** is every module doing its job? It covers functional health of Modules 01 to 09
  and n8n, workflow and event reliability, an error index, alerts, incidents and availability against working targets.

Both engines share the ingestion layer (`aurum/monitoring/sources.py`), the calculation engine (`metrics.py`), the
database tables (migration `0020_monitoring.sql`), the API, the worker step and the reports.

## Safety: read-only towards trading

* Module 10 **reads** the tables of Modules 01 to 09 and the account mirror. It copies none of them and changes none of
  them. It writes only its own six tables (alerts, alert events, incidents, incident events, health history, reports).
  `tests/monitoring/test_m10_lifecycle_analytics.py::test_module10_reads_and_changes_nothing_in_other_modules` checks
  the row counts and versions of the trading tables and the mock broker's call log before and after a full pass.
* There is **no endpoint that places, changes or closes an order, approves a trade or changes a risk setting**
  (`test_m10_api.py::test_no_module10_endpoint_can_trade` lists every POST). Alerts report only: a drawdown or a
  daily-loss alert does not stop trading. Module 06 enforces limits, the Module 09 kill switch stops execution, and
  both stay where they were.
* **Analytics are not strategy optimisation.** No Module 10 result is fed back into Modules 03 to 06 automatically. A
  person reads the figures and decides.
* **No fabricated data.** Every figure comes from a stored record. A figure that cannot be computed honestly is `null`
  (N/A on the dashboard) with a reason. Below 30 completed trades the figures carry a small-sample note.

## Compatibility report: what Module 10 reads from each module

| Module | Read from | Used for |
| --- | --- | --- |
| 01 Market data / account mirror | `market_candles`, `market_ticks`, `data_collection_logs`, `account_snapshots`, `account_deals`, `trade_records`, `account_orders` | price freshness; equity, balance, margin; broker-confirmed closed trades and their net result; deposits and withdrawals; open positions and pending orders |
| 02 COT | `cot_reports`, `cot_ingestion_logs` | report age against the Friday release cycle |
| 03 / 04 Technical and market intelligence | their run tables (Module 03's are written by the worker's `analysis_snapshot` step) | last run, failures in 24 h |
| 05 AI analysis | `trade_ideas`, `trade_candidates`, `candidate_outcomes`, `candidate_ai_reviews`, `decision_runs`, `backtest_runs`, `backtest_trades` | idea funnel, grade, setup, market condition and model of each trade; simulated and backtest results; AI review quality and cost |
| 06 Risk | `risk_assessments`, and the decision Module 07 stored with each request | whether an idea was blocked; assessment errors in 24 h |
| 07 Human approval | `approval_requests`, outbox and notification records, `/approvals/health` data | the approved risk amount (the R basis), planned R:R, strategy and timeframe; who approved; queue health |
| 08 Orchestration | `orch_executions`, `orch_workflows`, `orch_events`, `orch_deliveries`, `orch_integrations`, `orch_audit_logs` (WF08-09 evaluations) | workflow reliability, event delivery, dead letters, the Module 08 integration check of every module, the latest watchdog verdict |
| 09 Execution | `execution_requests`, `execution_attempts`, `execution_transitions`, `execution_discrepancies` | which position each approval became; fill price, executed volume, slippage, latency, rejections, unknown outcomes, reconciliation |

The one change outside `aurum/monitoring/` that wires Module 10 in: Module 08's integration registry now checks Module 10
in-process at `/monitoring/health` (it was a placeholder `/health` before Module 10 existed), and the Module 08 worker
gained the `monitoring` step. The `monitoring:respond` permission was added for admins and traders. Nothing else in
Modules 01 to 09 changed.

### How a trade is traced

`trade_ideas.source_ref` → `trade_candidates.candidate_uid` (grade, template, market condition) → `approval_requests`
(risk amount, position size, R:R, strategy, timeframe) → `execution_requests` (approval id, account, position id, fill
and requested price, executed volume) → `trade_records` (the closed position, rebuilt from `account_deals`). A closed
position with no execution request is reported as **not sent by AURUM** (`NOT_TRACED_TO_APPROVAL`) and has no R.

## Data quality

Each trade carries issue codes. A selection's status is the worst of its trades':

| Status | Meaning | Caused by |
| --- | --- | --- |
| `VALID` | every trade fully traced and consistent | |
| `ESTIMATED` | a figure is derived, not measured | `PARTIAL_FILL_RISK_SCALED`: the initial risk is the approved risk scaled by the filled share |
| `INCOMPLETE` | something is missing; nothing is filled in | `NOT_TRACED_TO_APPROVAL`, `MISSING_INITIAL_RISK`, `MISSING_CLOSE_PRICE` |
| `REQUIRES_RECONCILIATION` | Module 09 still has a question about the trade | `OPEN_DISCREPANCY`, `UNRESOLVED_EXECUTION` |
| `INVALID` | the records contradict each other | `INCONSISTENT_PNL`: the stored result differs from the sum of the position's deals |

Metric definitions, sample sizes and formulas are in [MODULE_10_METRICS.md](MODULE_10_METRICS.md).

## Engine B: health checks

The `monitoring` worker step runs every `MONITORING_INTERVAL_SECONDS` (default 5 minutes) and judges each component
from what it stored, not from whether a process answers. Statuses: `HEALTHY`, `DEGRADED`, `UNAVAILABLE`, `UNKNOWN`
(no data to judge yet), `MAINTENANCE` (switched off on purpose).

| Component | Healthy when | Degraded | Unavailable |
| --- | --- | --- | --- |
| Database | answers `SELECT 1` within 2 s | slower | no answer |
| Module 01 | newest price or closed candle at most 15 min old while the market is open | older than 15 min, or a failed collection in 24 h that has not succeeded since (a failure the next collection made good is counted in the detail as "recovered since" and does not degrade) | nothing for over an hour while open |
| Module 02 | newest COT report at most 13 days old | 14 to 20 days (one release missing) or a failed run in 7 days | over 20 days |
| Modules 03, 04, 05 | a successful run within the expected interval (03: 6 h, 04: 12 h, 05: three decision-loop intervals, at least 1 h) and at most 20 % failures in 24 h | over 20 % failures, or idle past the interval while the market is open; Module 05 also when every AI review in 24 h failed (a review switched off with `AI_REVIEW_ENABLED=false`, reason `disabled`, or skipped because the grade is below the review minimum, `below_min_grade`, is not a failure) | no successful run for three intervals while the market is open |
| Module 06 | assessments succeed | over a fifth of assessments in 24 h ended in ERROR | |
| Module 07 | requests expire on time, notifications send | requests past their expiry still open, or a failed notification in 24 h | |
| Module 08 | workflow executions succeed | a failed execution in 24 h or an open dead letter | over half of the executions in 24 h failed |
| n8n | the Module 08 integration check of n8n passes | that check is degraded or over 2 h old | that check fails |
| Module 09 | mode `dry_run` or `demo`, nothing unresolved | an unresolved outcome or a critical discrepancy, or every broker call refused | |
| Trade Learning Agent | the worker's `learning` step looked for new closed trades within three intervals (at least 15 min); the detail says what it waits for (for example "2 of the 100 closed trades it needs") | the lineage terminated itself (a person resets it) | no learning pass for three intervals |

Module 09 shows `MAINTENANCE` while `EXECUTION_MODE=off`, the Trade Learning Agent while `LEARNING_ENABLED=false`, and `UNKNOWN` before migration 0021 or its first pass. Few closed trades is not a fault: the agent stays `HEALTHY` while it collects them. Outside market hours price freshness and run idleness are not
judged. The market is closed from Friday 22:00 to Sunday 22:00 UTC and on market holidays: by default Christmas Day and
New Year's Day, each closed from 22:00 UTC the evening before to 22:00 UTC on the day (the FX trading-day rollover).
`MONITORING_MARKET_HOLIDAYS` replaces the list. When the market reopens (Sunday 22:00 UTC, or 22:00 UTC at the end of
a holiday) nothing is judged stale for `MONITORING_REOPEN_GRACE_MINUTES` (default 30): the detail says "The market
reopened N min ago". Afterwards idleness counts from the reopening, not from the last data before the close, so a
real outage is still reported: with no prices at all Module 01 is degraded 30 min after the reopening and unavailable
(a HIGH alert, sent to Telegram) after 60 min; Module 05 is degraded after 1 h and unavailable after 3 h; Module 03
after 6 h and 18 h; Module 04 after 12 h and 36 h. A component's own data from after the reopening is judged normally.
A component whose dependency is unavailable is shown as degraded "upstream unavailable",
and its own alert is not raised. Overall is `HEALTHY` when every component is healthy or in maintenance, `UNAVAILABLE`
when any is unavailable, else `DEGRADED`. Each pass stores one health record per component (kept 30 days), which the
reliability view turns into availability. Availability is N/A until a component has been observed for one hour.

## Alerts

| Rule | Severity | Condition |
| --- | --- | --- |
| `component_unavailable` | CRITICAL for the database, Module 06 and Module 09; HIGH otherwise | a component is unavailable |
| `component_degraded` | LOW | a component is degraded (not because of an upstream outage) |
| `execution_unresolved` | CRITICAL | Module 09 has a request whose outcome is unknown |
| `reconciliation_discrepancy` | HIGH | an open critical Module 09 discrepancy |
| `dead_letters` | MEDIUM | unresolved Module 08 dead letters |
| `workflow_failures` | MEDIUM | a core WF08 workflow failed at least 50 % of 3+ runs in 24 h |
| `margin_level` | HIGH below 200 %, CRITICAL below 100 % | from the newest account snapshot |
| `drawdown` | HIGH | current equity drawdown at or beyond 10 % |
| `loss_streak` | MEDIUM | 5 losing trades in a row |
| `daily_loss` | HIGH | today's realised loss reaches `RISK_MAX_DAILY_LOSS_PCT` of the balance (report timezone day) |
| `data_integrity` | HIGH | a trade's stored result disagrees with its deals |
| `slippage` | MEDIUM | average adverse slippage of the last 10 fills above 20 points |
| `broker_rejections` | HIGH | the broker refused at least half of 3+ orders in 7 days |
| `unexpected_position` | LOW | an open position that AURUM did not send |

Lifecycle: one alert per `alert_key` (rule and subject) that is not resolved, so a persistent condition only raises the
occurrence count. A condition that returns within the cooldown (30 min) reopens the same alert. An alert resolves itself
when its rule was evaluated and the condition is gone; a rule whose data could not be read neither raises nor resolves.
An alert nobody acknowledged moves up one severity after 60 minutes, once (MEDIUM and HIGH only). New alerts at or
above HIGH, and escalations, are sent through the existing Module 07 Telegram adapter when `NOTIFY_TELEGRAM_ENABLED` is
on. A failed send is recorded on the alert and not retried. People can acknowledge, assign, suppress (no notifications
until a time) and resolve (a note is required) an alert.

Thresholds can be changed with `MONITORING_ALERT_THRESHOLDS`, a JSON object with any of: `cooldown_minutes`,
`escalate_after_minutes`, `notify_min_severity`, `drawdown_pct`, `loss_streak`, `margin_level_pct`, `slippage_points`,
`workflow_failure_rate`.

## Incidents

A CRITICAL alert opens an incident automatically, or joins the open incident of the same category. People can also
open one. States: `OPEN → ACKNOWLEDGED → INVESTIGATING ⇄ MITIGATING → RESOLVED → CLOSED` (a resolved incident can go
back to investigating). Resolving needs resolution notes; a root cause can be recorded from a fixed list. Each incident
has a timeline and a generated post-incident report.

## Reports

Kinds: daily, weekly, monthly, quarterly, annual, custom, strategy, instrument, session, model, execution, account,
risk, system_health, workflow_reliability and incident. A report covers the last complete period in the report
timezone (`MONITORING_REPORT_TIMEZONE`, default Africa/Lagos) and is **frozen**: its content is stored when it is
generated, so a later correction never changes a past report silently. The daily report is written automatically by
the first monitoring pass after midnight. Download is CSV (opens in Excel). PDF and native Excel files are not built.

## API

All endpoints need a signed-in user or the service token. POSTs need the CSRF token. Reads need `view`; alert, incident
and report actions need `monitoring:respond` (admins and traders, people only); `/monitoring/events` and
`/monitoring/errors` need `orchestration:view`; `/monitoring/run` needs `orchestration:operate`. A user limited to some
accounts sees only those (`account=all` and other logins return 403).

| Method | Path | What |
| --- | --- | --- |
| GET | `/api/v1/analytics/overview` | headline cards, equity curve, drawdown, cumulative R, monthly results |
| GET | `/api/v1/analytics/performance` | every trade statistic, distributions, periods, equity block, data quality |
| GET | `/api/v1/analytics/equity-curve`, `/drawdown`, `/returns`, `/trade-statistics`, `/r-multiples` | parts of the above |
| GET | `/api/v1/analytics/trades` | completed trades with their trace and issues |
| GET | `/api/v1/analytics/attribution?by=` and `/by-strategy`, `/by-instrument`, `/by-session`, ... | grouped results; `by` is one of instrument, timeframe, session, strategy, setup, direction, grade, model, market_condition, weekday, entry_hour, exit_hour, origin, account |
| GET | `/api/v1/analytics/comparison` | BACKTEST, SIMULATION, DEMO and LIVE side by side |
| GET | `/api/v1/analytics/ai/overview` | idea funnel, conversion with denominators, AI review quality, results by grade |
| GET | `/api/v1/analytics/execution/overview` | execution quality |
| GET | `/api/v1/analytics/portfolio`, `/accounts`, `/open-positions` | accounts, open positions, pending orders, exposure, approved risk still open |
| GET | `/api/v1/monitoring/health` | Module 10's own health (used by the Module 08 registry) |
| GET | `/api/v1/monitoring/overview`, `/modules`, `/health-history` | Engine B |
| GET | `/api/v1/monitoring/workflows`, `/workflows/{id}`, `/events`, `/errors`, `/reliability` | Engine B |
| GET / POST | `/api/v1/monitoring/alerts`, `/alerts/{id}`, `/alerts/{id}/acknowledge`, `/assign`, `/suppress`, `/resolve` | alerts |
| GET / POST | `/api/v1/monitoring/incidents`, `/incidents/{id}` | incidents |
| POST | `/api/v1/monitoring/run` | one monitoring pass now, exactly as the worker runs it |
| GET / POST | `/api/v1/reports`, `/reports/generate`, `/reports/{id}`, `/reports/{id}/download?format=csv` | reports |

Analytics filters: `environment` (DEMO by default; LIVE, SIMULATION, BACKTEST), `since`, `until` (default the last 90
days), `account` (a login, `all`, or empty for the most recently mirrored account of that environment), `instrument`,
`direction`, `strategy`, `setup`, `timeframe`, `session`, `grade`, `model`, `origin`, `backtest_run`. Amounts in
different currencies are never added together.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `MONITORING_ENABLED` | true | runs the `monitoring` worker step |
| `MONITORING_INTERVAL_SECONDS` | 300 | time between passes (60 to 3600), measured from the last stored health record |
| `MONITORING_REPORT_TIMEZONE` | Africa/Lagos | day boundaries for daily figures and reports |
| `MONITORING_ALERT_THRESHOLDS` | none | JSON object overriding the alert thresholds above |
| `MONITORING_MARKET_HOLIDAYS` | `12-25,01-01` | days the market is closed besides weekends: `MM-DD` every year or `YYYY-MM-DD` once, comma-separated; replaces the default list |
| `MONITORING_REOPEN_GRACE_MINUTES` | 30 | minutes after the market reopens (weekend or holiday) during which freshness and idleness are not judged (0 to 720; 0 = off); afterwards they count from the reopening |
| `NOTIFY_TELEGRAM_ENABLED`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | (Module 07) | alert notifications reuse the approval alert channel |
| `RISK_MAX_DAILY_LOSS_PCT` | (Module 06) | the daily-loss alert threshold |

## Database (migration `0020_monitoring.sql`)

| Table | Holds |
| --- | --- |
| `monitoring_alerts` | one row per alert; a partial unique index allows one unresolved alert per `alert_key` |
| `monitoring_alert_events` | every change to an alert (created, escalated, notified, notify_failed, acknowledged, ...) |
| `monitoring_incidents` | incidents |
| `monitoring_incident_events` | incident timeline |
| `monitoring_health_records` | one row per component per pass, kept 30 days |
| `monitoring_reports` | frozen report content |

The migration is applied on the next serverless cold start like the others, and is safe to run more than once.

## Dashboard

Sidebar group **Intelligence Centre**:

* **Trading Intelligence** (`/insights`): Overview, Performance, Strategy & instrument (attribution and environment
  comparison), Trades, AI intelligence, Execution quality, Portfolio. One environment is always selected.
* **System Health** (`/system-health`): Module health, Alerts, Incidents, Workflows & errors, Reliability. "Check now"
  for operators.
* **Reports** (`/reports`): list, generate, view and download CSV.

The demo workspace shows a sign-in notice: there is no demo data in Module 10.

## Tests

`tests/monitoring/` (54 tests): the metric formulas; tracing on the real Module 07 service and Module 09 engine with
the scripted mock broker (completed, open, resting, rejected, waiting, blocked ideas; partial fill; inconsistent
result; untraced trade; DEMO and LIVE apart; currencies never added; deposits excluded from returns; backtest and
simulation separate; nothing in other modules changes); health checks (stale prices while open, at weekends and on market holidays, the reopening time and grace period
after a weekend or holiday with a real outage still reported, execution
switched off, an AI review switched off is not a Module 05 fault while failing reviews are, unresolved outcome, a crashing check); the alert lifecycle (deduplication, auto-resolve only for
evaluated rules, cooldown reopen, escalation once, a failed notification recorded once, CRITICAL opens an incident,
incident transitions); availability; and the API (sign-in, observer cannot act, CSRF, account scope, CSV, no trading
endpoint, Module 08 checks Module 10 in-process). Frontend: `src/test/monitoring.test.tsx`.

Migration 0020 was also checked on PostgreSQL 16: the full schema and all migrations apply from empty and re-run
cleanly, a monitoring pass runs, and the database refuses a second unresolved alert with the same key.

## Limitations

* **No broker-confirmed fill exists yet.** As of 2026-12-24 no limit order has reached the demo account (the first
  send was refused by MetaApi), so DEMO results are empty until the first approved trade fills and closes. The
  calculations are tested against Module 09's mock broker only.
* **Calibration is not available.** Module 05 gives a 0 to 100 confidence score, not a probability, so no calibration
  curve is drawn. Results by confidence bucket use simulated outcomes only.
* **MFE and MAE** are not computed: the account mirror has no intra-trade price path per position.
* **Equity curve resolution** follows the account snapshots, which are kept hourly after a week, so short dips can be
  missed; the gap is reported with the curve.
* **PDF and native Excel export** are not built (CSV opens in Excel). There is no CLI for Module 10; use the API or the
  worker.
* **Market holidays** are a fixed list (Christmas Day and New Year's Day by default), not a broker calendar. Early
  closes and other exchange holidays (for example US30 on US holidays) are not modelled unless added to
  `MONITORING_MARKET_HOLIDAYS`.
* **WF08-09** (the n8n watchdog) does not list Module 10 among its services; Module 08's integration registry checks it.
* Availability targets are working objectives for a single-person demo deployment, not promises.
