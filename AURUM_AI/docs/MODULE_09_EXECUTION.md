# Module 09 - MT5 trade execution (DEMO accounts only)

Module 09 is the only part of AURUM that places, modifies or closes an order at the broker. It takes the trades a person
approved in Module 07, checks every one again, and sends it to an allowed **DEMO** MT5 account. Live (real-money)
trading is disabled in code: an account that does not report itself as DEMO is refused before any order.

It ships **switched off** (`EXECUTION_MODE=off`). Nothing is sent until the owner turns it on.

> **Testing status.** Module 09 has been tested against a scripted mock broker and against a mock of MetaApi's REST API
> only. It has **not** yet been run against a real MetaApi demo account. Follow the demo validation procedure below
> before you rely on it.

## Where it sits

```
Module 05 idea → Module 06 risk (PASS) → Module 07 human approval → execution hand-off (queue)
                                                                        │
                                       Module 09 (worker step "execution", every tick)
                                         1. re-verify the Module 07 approval and payload hash
                                         2. re-validate the Module 06 assessment (fresh, unconsumed)
                                         3. check account, symbol, quote, price, spread, stops, volume, margin, caps
                                         4. claim the request (one sender), consume the Module 06 assessment
                                         5. ONE broker call, never retried
                                         6. record the outcome, report it to Module 07, publish events
                                         7. reconcile anything uncertain against the account
```

n8n never talks to MT5 or to the broker. WF08-06 and WF08-07 only report what Module 07 and Module 09 recorded.

## Modes

| `EXECUTION_MODE` | What happens |
| --- | --- |
| `off` (default) | Nothing is picked up or sent. Approved trades wait in the Module 07 queue. Requests already sent are still reconciled. |
| `dry_run` | Every check runs against the live demo account, and a request that would be sent ends as `DRY_RUN_READY`. No order is sent. Only definite rejections are reported to Module 07. |
| `demo` | Requests that pass every check are sent to the allowed DEMO account. |

There is no `live` mode.

## State machine

```
RECEIVED ──► WAITING ──► (expires after EXECUTION_MAX_WAIT_MINUTES) EXPIRED
   │            │
   │            └──► SUBMITTING
   ├──► DRY_RUN_READY (dry run only)
   ├──► REJECTED (a check failed for good)
   └──► SUBMITTING ──► FILLED | PARTIALLY_FILLED | ACCEPTED | MODIFIED | CLOSED | REJECTED
                  └──► UNKNOWN ──► (found at the broker) outcome
                              └──► (not found after EXECUTION_UNKNOWN_REVIEW_MINUTES) MANUAL_REVIEW ──► outcome | FAILED (a person decides)
```

Nothing returns to an open state after `SUBMITTING`. Every transition is stored in `execution_transitions`, which the
database keeps append-only (a trigger refuses updates and deletes).

## Checks before any order

All of these run on every pass; any failure is recorded on the request with its detail.

* **Authorisation** - Module 07 shows the approval as approved by a person, not rejected, with enough approvers, and the
  hand-off payload still matches its stored hash. Management requests must be approved too.
* **Kill switch** - no global, account or symbol kill switch applies (closures are still allowed).
* **Environment** - the broker reports a DEMO account; the login is in `EXECUTION_ALLOWED_LOGINS` and matches the
  approved account; the broker allows trading.
* **Module 06** - the assessment is PASS, active, unexpired and not yet consumed. It is consumed just before sending, so
  it cannot be reused.
* **Instrument** - the AURUM symbol maps to a broker symbol (`config/instruments.yaml`); no substitute is ever used; the
  symbol is fully tradable.
* **Quote** - the broker quote is younger than `EXECUTION_QUOTE_MAX_AGE_SECONDS` (older means the market is closed or the
  feed is stale: wait).
* **Price** - the market is within `EXECUTION_MAX_ENTRY_DEVIATION` of the stop distance from the approved entry, and the
  stop has not already been passed.
* **Spread** - no wider than `EXECUTION_MAX_SPREAD_FRACTION` of the stop distance (otherwise wait).
* **Stops** - stop loss and take profit respect the broker's stops level and freeze level.
* **Volume** - the approved size rounded **down** to the broker's volume step; never up; refused below the minimum.
* **Margin** - an estimate against free margin (the broker has the final word).
* **Daily cap** - at most `EXECUTION_MAX_ORDERS_PER_DAY` orders per UTC day (checked again under the lock).

Market orders only. Pending orders and trailing stops are not supported and are rejected with a clear reason.

## Duplicates and uncertain outcomes

* Each request has a deterministic broker `clientId` (`AU` + 16 hex characters) and AURUM's magic number `909090`.
* The request is claimed with a version-checked update under a database advisory lock, so two workers can never both
  send it. Exactly one broker attempt row may exist per request.
* The broker call is never retried. A timeout or server error after sending makes the request `UNKNOWN`: Module 09
  searches the account's positions, deals and orders for its `clientId`. If found, the real outcome is recorded; if not
  found within `EXECUTION_UNKNOWN_REVIEW_MINUTES`, it becomes `MANUAL_REVIEW` and an alert goes out. An admin checks the
  account and settles it from the dashboard. A worker that dies mid-send is caught the same way after 60 seconds.

## Reconciliation and discrepancies

In demo mode each pass also compares the account with AURUM's records and reports, never trades:

| Kind | Severity | Meaning |
| --- | --- | --- |
| `position_closed_at_broker` | info | A Module 09 position is no longer open (stop, target or a manual close). Module 07 is told. |
| `stop_loss_mismatch` | warning | The broker stop differs from the recorded one. |
| `stop_loss_missing` | critical | An AURUM position has no stop at the broker. |
| `volume_mismatch` | warning | The open volume differs from the recorded one. |
| `unrecorded_aurum_position` | critical | A position with AURUM's magic number that Module 09 has no record of. It is never closed automatically. |

## Kill switch

Global, per account or per instrument. It holds new orders and modifications. It **never** closes or changes an open
position, and closing a position stays possible while it is on. Turning it on or off needs a reason and is recorded with
the person's name; it publishes `execution.kill_switch.activated` / `reset` and sends an alert. Roles: admin and trader
(`execution:protect`). Service tokens can never use it.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `EXECUTION_MODE` | `off` | `off`, `dry_run` or `demo`. |
| `EXECUTION_ALLOWED_LOGINS` | empty | Comma-separated MT5 logins that may trade. Empty means no account may trade (health shows degraded in demo mode). |
| `EXECUTION_METAAPI_TOKEN` | blank | MetaApi token with trading rights. Blank uses `METAAPI_TOKEN`. Store it as a sensitive variable. |
| `METAAPI_ACCOUNT_ID` | - | The MetaApi account (shared with the read-only feed). |
| `EXECUTION_MAX_ENTRY_DEVIATION` | `0.25` | Share of the stop distance the price may be away from entry. |
| `EXECUTION_MAX_WAIT_MINUTES` | `10` | A request still waiting after this long expires. |
| `EXECUTION_MAX_ORDERS_PER_DAY` | `5` | Orders per UTC day. |
| `EXECUTION_SLIPPAGE_POINTS` | `20` | Slippage allowed on market orders. |
| `EXECUTION_QUOTE_MAX_AGE_SECONDS` | `30` | Older quotes mean wait. |
| `EXECUTION_MAX_SPREAD_FRACTION` | `0.3` | Spread limit as a share of the stop distance. |
| `EXECUTION_UNKNOWN_REVIEW_MINUTES` | `5` | Unknown outcome not found after this long goes to manual review. |
| `EXECUTION_BUDGET_SECONDS` | `15` | Per worker tick; later requests wait for the next tick. |
| `NOTIFY_TELEGRAM_ENABLED` | `false` | Turns the Telegram channel on (see below). |

### MetaApi needs the trading password

The read-only feed (Module 01) uses the account's **investor** password, which the broker refuses for orders. For demo
execution, open the account in the MetaApi dashboard and change its password to the demo account's **trading (master)**
password, and use a MetaApi token that is allowed to trade. The dashboard's Trade Execution page warns when the
connection is still in investor mode.

## Approval alerts on your phone (Telegram)

No broker (Exness included) lets an outside app push approval requests into the broker's own app, so AURUM alerts you
through Telegram. Telegram messages only inform: you approve in the AURUM dashboard.

1. In Telegram, open **@BotFather**, send `/newbot`, and follow the steps. Copy the bot token it gives you.
2. Send any message to your new bot, then open `https://api.telegram.org/bot<token>/getUpdates` in a browser and copy
   the `chat.id` number from the answer.
3. In Vercel → project **aurum-api** → Settings → Environment Variables, add `TELEGRAM_BOT_TOKEN` (mark it sensitive),
   `TELEGRAM_CHAT_ID` and `NOTIFY_TELEGRAM_ENABLED=true`, then redeploy.
4. Alerts go out on the next delivery run (the WF08-05 notification workflow or the worker). You get one message per
   alert: new approval requests, a kill switch turned on, a non-DEMO account refused, unknown outcomes and account discrepancies.

## API (`/api/v1/execution`)

| Method | Path | Who |
| --- | --- | --- |
| GET | `/health` | signed in or service token (`approvals:view`) |
| GET | `/overview` | health, protection, statistics and the live account in one call |
| GET | `/account` | live account, open positions, pending orders (login masked) |
| GET | `/requests` | `?status=&symbol=&kind=&since=&until=&limit=&offset=` |
| GET | `/requests/{id}` | one request with its checks, state history and broker attempt |
| POST | `/requests/{id}/resolve` | `{outcome, note, positionId?, executedVolume?, fillPrice?}` - admin, human only |
| GET | `/discrepancies` | `?includeResolved=` |
| POST | `/discrepancies/{id}/resolve` | `{note}` - admin, human only |
| GET | `/protection` | kill switches, allowed logins, limits, policy |
| POST | `/protection/kill-switch` | `{scope, target?, reason}` - admin or trader, human only |
| POST | `/protection/kill-switch/{id}/reset` | `{reason}` - admin or trader, human only |
| GET | `/statistics` | `?since=` |
| POST | `/run` | one pass now, exactly as the worker runs it - `orchestration:operate`, human only |

There is deliberately no endpoint that submits an order.

## Events (Module 08 outbox, source `module_09`)

`execution.request.received`, `execution.order.accepted`, `execution.order.rejected`, `execution.order.partially_filled`,
`execution.order.filled`, `execution.position.opened`, `execution.position.modified`, `execution.position.closed`,
`execution.outcome.unknown`, `execution.reconciliation.required`, `execution.reconciliation.completed`,
`execution.kill_switch.activated`, `execution.kill_switch.reset`. Results also go to Module 07 through
`/approvals/execution/results` (`submitted`, `filled`, `partial`, `accepted`, `rejected`, `failed`).

## Database (migration `0018_trade_execution.sql`)

`execution_requests` (one row per Module 07 hand-off, environment always `DEMO`), `execution_transitions` (append-only),
`execution_attempts` (one broker call per request), `execution_discrepancies`, `execution_protection`.

## Command line

```
python -m aurum.cli execution status      # mode, health and kill switches
python -m aurum.cli execution run         # one pass, exactly as the worker runs it
python -m aurum.cli execution requests    # recent requests
python -m aurum.cli execution account     # live demo account (login masked)
```

## Demo validation procedure

1. Set the MetaApi account to the demo **trading** password (above) and set `EXECUTION_ALLOWED_LOGINS` to that login.
2. Set `EXECUTION_MODE=dry_run`, redeploy, approve one small trade, and check the Trade Execution page: the request
   should reach `DRY_RUN_READY` with every check green, and nothing should appear in the broker app.
3. Switch to `EXECUTION_MODE=demo`, approve one minimum-size trade and confirm in the broker app that one position with
   the comment `AURUM` opened at the approved stop and target.
4. Turn the kill switch on, approve another trade and confirm it waits. Reset it.
5. Close the position from Trade Approvals (position management) and confirm it closes once.

## Security

* Tokens and passwords are read from environment variables only, never logged and never returned by the API.
* Account logins are masked on the dashboard (last three digits).
* Every action is recorded with the signed-in person's name; human-only actions refuse service tokens.
* The append-only transition log and the single attempt row per request make every order traceable.

## Limitations

* Market orders only; no pending orders, no trailing stop.
* The margin check is an estimate.
* MetaApi is the only real adapter; a native Windows MT5 terminal adapter is not built.
* Tested with mocks only (see the testing status above).
* `metaapi.cloud` is not reachable from Claude's cloud sessions, so the first live check has to run on the hosted API or
  your own machine.

## Tests

`tests/execution/test_module09_execution.py` (engine, state machine, checks, duplicates, concurrency, unknown outcomes,
kill switch, management, reconciliation), `tests/execution/test_metaapi_broker.py` (MetaApi adapter against a mocked
REST API), `tests/execution/test_execution_api.py` (sign-in, roles, human-only controls, no order endpoint), and
`aurum-frontend/src/test/execution.test.tsx` (dashboard).
