# Module 09 - MT5 trade execution (DEMO accounts only)

Module 09 is the only part of AURUM that places, modifies or closes an order at the broker. It takes the trades a person
approved in Module 07, checks every one again, and places it on an allowed **DEMO** MT5 account as a **limit order at the
approved entry**, with the approved stop-loss and take-profit attached. The one exception: when the price is already
*better* than the entry (below it for a buy, above it for a sell) by at least one spread and by at most
`EXECUTION_MARKET_ENTRY_FRACTION` (25%) of the entry-to-stop distance, the trade enters **at market** at that better
price, with the same approved volume. Live
(real-money) trading is disabled in code: an account that does not report itself as DEMO is refused before any order.

It ships **switched off** (`EXECUTION_MODE=off`). Nothing is sent until the owner turns it on.

> **Testing status.** Module 09 has been tested against a scripted mock broker and against a mock of MetaApi's REST API
> only. It has **not** yet placed an order on a real MetaApi demo account (dry runs ran against the live account on
> 2026-12-24). The first real demo order (US30 buy limit, 2026-12-24 17:20 UTC) was refused by MetaApi with
> `Validation failed` before it reached the broker; the most likely cause was the client id, which had no underscores
> (`AU…`), while MetaApi requires the `strategyId_positionId_orderId` shape. The client id is now `AU_<15 hex>_1`, the
> expiry time is sent with milliseconds like the SDK, and a refusal now records the `details` MetaApi gives (the
> parameter it rejected). That first fix made the client id 21 characters, one more than the `client_id` column holds, so from
> 2026-12-24 to 2026-12-28 every new hand-off failed to be stored (`value too long for type character varying(20)`) and
> nothing was checked or sent; it is now 20 characters and a test checks it against the column size. The limit-order request body follows the MetaApi SDK (`ORDER_TYPE_BUY_LIMIT` /
> `ORDER_TYPE_SELL_LIMIT` with `openPrice` and `expiration`, `ORDER_CANCEL` with `orderId`). Follow the demo validation
> procedure below before you rely on it.

## Where it sits

```
Module 05 idea → Module 06 risk (PASS) → Module 07 human approval → execution hand-off (queue)
                                                                        │
                                       Module 09 (worker step "execution", every tick)
                                         1. re-verify the Module 07 approval and payload hash
                                         2. re-validate the Module 06 assessment (fresh, unconsumed)
                                         3. check account, symbol, trade idea, quote, price, spread, stops, volume,
                                            margin, caps
                                         4. claim the request (one sender), consume the Module 06 assessment
                                         5. ONE broker call, never retried: a LIMIT order at the approved entry
                                         6. record the outcome, report it to Module 07, publish events
                                         7. watch the resting order: filled, or cancelled when no longer wanted
                                         8. reconcile anything uncertain against the account
```

n8n never talks to MT5 or to the broker. WF08-06 and WF08-07 only report what Module 07 and Module 09 recorded.

## Modes

| `EXECUTION_MODE` | What happens |
| --- | --- |
| `off` (default) | Nothing is picked up or sent. Approved trades wait in the Module 07 queue. Requests already sent are still reconciled. |
| `dry_run` | Every check runs against the live demo account, and a request that would be placed ends as `DRY_RUN_READY` (its history shows the limit order it would place). No order is sent. Only definite rejections are reported to Module 07. A limit order still resting from demo mode is cancelled. |
| `demo` | Requests that pass every check are placed on the allowed DEMO account as limit orders. |

In `off` and `dry_run`, resting limit orders left from demo mode are cancelled on the next pass.

There is no `live` mode.

## State machine

```
RECEIVED ──► WAITING ──► (expires after EXECUTION_MAX_WAIT_MINUTES of the same problem) EXPIRED
   │            │          (a wait for the price to come back to the entry has no such limit: see below)
   │            └──► SUBMITTING
   ├──► DRY_RUN_READY (dry run only)
   ├──► REJECTED (a check failed for good, or a person cancelled it before it was sent)
   └──► SUBMITTING ──► PLACED (new trade: limit order resting at the broker)
                  │       ├──► FILLED | PARTIALLY_FILLED (the price reached the entry)
                  │       ├──► CANCELLED (see "Resting limit orders")
                  │       └──► MANUAL_REVIEW (the order vanished and nothing at the broker explains it)
                  ├──► FILLED | PARTIALLY_FILLED | MODIFIED | CLOSED | REJECTED
                  └──► UNKNOWN ──► (found at the broker) PLACED or outcome
                              └──► (not found after EXECUTION_UNKNOWN_REVIEW_MINUTES) MANUAL_REVIEW ──► outcome | CANCELLED | FAILED (a person decides)
```

`ACCEPTED` appears only on requests recorded before limit orders existed.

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
  symbol is fully tradable and accepts limit orders.
* **Trade idea** - the Module 07 trade idea behind the approval is still active and has not expired.
* **Quote** - the broker quote is younger than `EXECUTION_QUOTE_MAX_AGE_SECONDS` (older means the market is closed or the
  feed is stale: wait). Some broker servers report quote times on their own clock (on 2026-12-29 one Exness demo server
  was exactly 1 h ahead of UTC). A quote ahead of now by about a whole or half hour teaches the adapter that offset: it
  is taken off quote times (the `quote` check says so) and added to the expiry sent with a limit order, because the same
  server reads the expiry on its clock and refused a UTC one as already past (`TRADE_RETCODE_INVALID_EXPIRATION`).
* **Price** - the stop-loss and take-profit have not already been passed (otherwise rejected), and the price is on the
  side of the entry where a limit order can rest: a BUY LIMIT below the ask, a SELL LIMIT above the bid, at least the
  broker's stops level and at least one spread away (with less room the price can reach the entry while the order
  travels, and the broker refuses it with `TRADE_RETCODE_INVALID_PRICE`; the request waits instead). If the price is already through the entry, Module 09 enters **at market** when the price is
  better than the entry by at least one spread and by at most `EXECUTION_MARKET_ENTRY_FRACTION` of the entry-to-stop
  distance (and the stop-loss and take-profit are still clear of it); otherwise the request **waits for the price to come
  back**. A market entry keeps the approved volume, so the money at risk can only be smaller than approved (the stop is
  closer). It carries a slippage cap at the approved entry, but brokers on market execution (Exness) ignore it, so the
  one-spread margin is the protection; a fill worse than the entry raises a high-priority alert. This wait is not limited by `EXECUTION_MAX_WAIT_MINUTES`: it ends
  when the price returns, the trade idea expires, or Module 06 no longer validates the assessment (in practice Module 06
  assessments expire about 15 minutes after approval, so a trade whose price ran through the entry before it was placed
  is usually rejected rather than placed late).
* **Spread** - no wider than `EXECUTION_MAX_SPREAD_FRACTION` of the stop distance (otherwise wait).
* **Stops** - stop-loss and take-profit at least the broker's stops level from the entry.
* **Volume** - the approved size rounded **down** to the broker's volume step; never up; refused below the minimum.
* **Margin** - an estimate at the entry price against free margin (the broker has the final word).
* **Daily cap** - at most `EXECUTION_MAX_ORDERS_PER_DAY` orders per UTC day (checked again under the lock). A limit order
  counts when it is placed.

## Resting limit orders

Every new trade is a `BUY_LIMIT` or `SELL_LIMIT` at the approved entry, rounded to the symbol's digits, with the stop-loss
and take-profit attached. Module 06 checks the risk at the moment the order is placed and the assessment is consumed
then; the order carries exactly the approved entry, stop and volume, so the risk at the fill is the risk that was
assessed. The order's lifetime is the trade idea's expiry, capped at `EXECUTION_LIMIT_MAX_HOURS`. When the symbol allows
it (`SYMBOL_EXPIRATION_SPECIFIED`) the broker is given the same expiry, so the order also lapses if AURUM stops running;
otherwise the order is good-till-cancelled and AURUM cancels it on time.

On every pass Module 09 looks at each resting order (`PLACED`):

| What it finds | What happens |
| --- | --- |
| A position with the order's client id | `FILLED` (or `PARTIALLY_FILLED`; the unfilled rest is cancelled). Module 07 is told `filled`; the position is tracked like any other. |
| A filling deal but no open position | `FILLED`, position already closed (stop or target hit between passes). |
| The trade idea expired or was withdrawn, or the order reached its expiry | Cancelled at the broker → `CANCELLED`. |
| A global, account or symbol kill switch (Stop execution) covers it | Cancelled at once, when the switch is turned on, not on the next pass. |
| Module 06 has an active lock covering it (global, this account, or this instrument; for example the daily loss limit) | Cancelled on the next pass: Module 06 would no longer allow the trade. If Module 06 cannot be asked, the order is left and its other conditions still apply. |
| The take-profit was reached before the entry filled | Cancelled: the setup has played out without this trade. |
| A person pressed **Cancel limit order** on the Trade Execution page | Cancelled, recorded with their name and reason. |
| `EXECUTION_MODE` is no longer `demo` | Cancelled. |
| The broker's order history shows it expired, cancelled or rejected | `CANCELLED`, nothing filled. |
| Nothing at all (not pending, no position, deal or history) | Looked for again; after `EXECUTION_UNKNOWN_REVIEW_MINUTES` → `MANUAL_REVIEW`. |

A cancel only ever reduces exposure, so a cancel that the broker refuses or does not answer is tried again on the next
pass (a refusal usually means the order just filled, which the next pass records). The order itself is never sent
again. A cancelled order is reported to Module 07 as `cancelled`: the approval ends as `EXECUTION_FAILED` with a
normal-priority "Limit order cancelled" notification rather than a failure alarm.

Trailing stops and changing a resting order's price are not supported.

**On the chart.** *Charts & Analysis* draws each trade's limit order setup for the selected instrument (signed in only):
the entry as a gold line labelled with where it stands (awaiting your approval, approved and not placed yet, waiting at
the broker, filled), and the stop-loss and take-profit as dotted lines. The "Limit orders" checkbox above the chart hides
them. The lines come from Module 07 and Module 09 records; nothing is computed in the browser.

## Duplicates and uncertain outcomes

* Each request has a deterministic broker `clientId` (`AU_` + 15 hex characters + `_1`, MetaApi's
  `strategyId_positionId_orderId` shape; 20 characters, the size of the `client_id` column, and 25 with the comment
  `AURUM`, within MetaApi's 26) and AURUM's magic
  number `909090`.
* MT5 answers `TRADE_RETCODE_DONE` (not `PLACED`) when it accepts a pending order, so for a limit order a `DONE`
  answer means `PLACED`; only a position carrying the order's `clientId` counts as a fill. (Until 2026-12-28 a `DONE`
  answer was recorded as `FILLED`, which hid the order from the resting-order watch and the chart.)
* When MetaApi refuses a request (for example `ValidationError`), the parameters it names in `details` are added to the
  request's message and kept on the attempt row, so the cause is visible on the dashboard.
* The request is claimed with a version-checked update under a database advisory lock, so two workers can never both
  send it. Exactly one broker attempt row may exist per request.
* The broker call is never retried. A timeout or server error after sending makes the request `UNKNOWN`: Module 09
  searches the account's positions, deals, pending orders and order history for its `clientId`. If found, the real
  outcome is recorded (a resting order becomes `PLACED`); if not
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

Global, per account or per instrument (the dashboard's **Stop execution** button). It holds new orders and
modifications, and cancels AURUM's resting limit orders in its scope straight away. It **never** closes or changes an
open position, and closing a position stays possible while it is on. Turning it on or off needs a reason and is recorded with
the person's name; it publishes `execution.kill_switch.activated` / `reset` and sends an alert. Roles: admin and trader
(`execution:protect`). Service tokens can never use it.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `EXECUTION_MODE` | `off` | `off`, `dry_run` or `demo`. |
| `EXECUTION_ALLOWED_LOGINS` | empty | Comma-separated MT5 logins that may trade. Empty means no account may trade (health shows degraded in demo mode). |
| `EXECUTION_METAAPI_TOKEN` | blank | MetaApi token with trading rights. Blank uses `METAAPI_TOKEN`. Store it as a sensitive variable. |
| `METAAPI_ACCOUNT_ID` | - | The MetaApi account (shared with the read-only feed). |
| `METAAPI_EXTRA_ACCOUNT_IDS` | blank | More MetaApi accounts, comma-separated (e.g. a second administrator's own demo account). See "Several accounts". |
| `METAAPI_EXTRA_ACCOUNT_TOKENS` | blank | Secret. `accountId=token,...` for an extra account under another MetaApi login; used for both its mirror and its orders. Others use `METAAPI_TOKEN` / `EXECUTION_METAAPI_TOKEN`. |
| `EXECUTION_LIMIT_MAX_HOURS` | `24` | A limit order never rests longer than this, even when the trade idea is valid for longer. |
| `EXECUTION_MARKET_ENTRY_FRACTION` | `0.25` | When the price is already better than the entry by at least one spread and by at most this share of the entry-to-stop distance, enter at market instead of waiting. `0` = limit orders only. |
| `EXECUTION_MAX_WAIT_MINUTES` | `10` | A request held before placing (stale quote, kill switch, daily cap, broker down or rate limited) expires once that problem has lasted this long, counted from its first pass (shown as the `waiting` check), not from when the request arrived. Waiting for the price to come back to the entry is not limited by it. |
| `EXECUTION_MAX_ORDERS_PER_DAY` | `5` | Orders placed per UTC day. |
| `EXECUTION_QUOTE_MAX_AGE_SECONDS` | `30` | Older quotes mean wait. |
| `EXECUTION_MAX_SPREAD_FRACTION` | `0.3` | Spread limit as a share of the stop distance. |
| `EXECUTION_UNKNOWN_REVIEW_MINUTES` | `5` | Unknown outcome not found after this long goes to manual review. |
| `EXECUTION_BUDGET_SECONDS` | `15` | Per worker tick; later requests wait for the next tick. |
| `NOTIFY_TELEGRAM_ENABLED` | `false` | Turns the Telegram channel on (see below). |

### Several accounts (two administrators, each trading their own account)

With a second MT5 DEMO account in both `METAAPI_EXTRA_ACCOUNT_IDS` (its MetaApi account id) and
`EXECUTION_ALLOWED_LOGINS` (its MT5 login):

* Module 01's cloud feed mirrors it read-only every worker tick (balance, positions, history), on its own connection.
* Module 07 opens **one approval request per account** for every trade idea (migration 0022 allows one active request
  per idea *and* account). Each is assessed by Module 06 on that account's own balance and positions (R047 counts one
  live assessment per idea per account) and can be approved only by people whose account scope includes that account.
* Module 09 connects to every configured account each pass and sends a request **only through the connection whose
  login is the request's approved account**. If that account does not answer, the request waits (nothing goes to the
  other account); the usual checks still refuse a login mismatch. Positions are compared per account. The kill switch,
  the limit-order rules and `EXECUTION_MAX_ORDERS_PER_DAY` (counted over all accounts) apply as before.
* With one account (no extra ids) everything works exactly as before: one request per idea, one connection.

Each extra MetaApi account needs the demo **trading** password, like the main one. An extra account under another
person's MetaApi login also needs its token in `METAAPI_EXTRA_ACCOUNT_TOKENS` (with trading permission).

### MetaApi needs the trading password

The read-only feed (Module 01) uses the account's **investor** password, which the broker refuses for orders. For demo
execution, open the account in the MetaApi dashboard and change its password to the demo account's **trading (master)**
password, and use a MetaApi token that is allowed to trade. The dashboard's Trade Execution page warns when the
connection is still in investor mode.

## Approval alerts on your phone (Telegram)

No broker (Exness included) lets an outside app push approval requests into the broker's own app, so AURUM alerts you
through Telegram. Messages to the shared chat only inform: you approve in the AURUM dashboard. Each person can also link
their own chat (Settings > Notifications > Link Telegram) and approve or reject their own account's trades there with
buttons, checked by Module 07 like a dashboard decision ([module07/TELEGRAM.md](module07/TELEGRAM.md)).

1. In Telegram, open **@BotFather**, send `/newbot`, and follow the steps. Copy the bot token it gives you.
2. Send any message to your new bot, then open `https://api.telegram.org/bot<token>/getUpdates` in a browser and copy
   the `chat.id` number from the answer. (This stops working once the buttons' webhook is set; see module07/TELEGRAM.md.)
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
| POST | `/requests/{id}/cancel` | `{reason}` - cancel a resting limit order (or a request not yet sent); admin or trader, human only. It only ever reduces exposure |
| GET | `/discrepancies` | `?includeResolved=` |
| POST | `/discrepancies/{id}/resolve` | `{note}` - admin, human only |
| GET | `/protection` | kill switches, allowed logins, limits, policy |
| POST | `/protection/kill-switch` | `{scope, target?, reason}` - admin or trader, human only |
| POST | `/protection/kill-switch/{id}/reset` | `{reason}` - admin or trader, human only |
| GET | `/statistics` | `?since=` |
| POST | `/run` | one pass now, exactly as the worker runs it - `orchestration:operate`, human only |

There is deliberately no endpoint that submits or places an order.

**People limited to some accounts** (`users.account_scope`, set with `users set-accounts` or in the dashboard under
Settings > Users; e.g. two administrators with their own accounts): they see
only their accounts' requests and discrepancies (and those with no account), get `404` for another account's request,
and see `{"connected": false, "hidden": true}` (shown as not connected) instead of the live execution account when it is not theirs. They may
set or reset only an `account` kill switch for one of their own logins (`403 ACCOUNT_FORBIDDEN` otherwise). People with
no scope are unaffected.

## Events (Module 08 outbox, source `module_09`)

`execution.request.received`, `execution.submitted`, `execution.order.placed`, `execution.order.cancelled`,
`execution.order.rejected`, `execution.order.partially_filled`, `execution.order.filled`, `execution.position.opened`, `execution.position.modified`, `execution.position.closed`,
`execution.outcome.unknown`, `execution.reconciliation.required`, `execution.reconciliation.completed`,
`execution.kill_switch.activated`, `execution.kill_switch.reset`. Results also go to Module 07 through
`/approvals/execution/results` (`submitted` when sent and while the limit order rests, `filled`, `partial`, `cancelled`,
`rejected`, `failed`). `execution.order.accepted` appears only for requests recorded before limit orders existed.

## Database (migrations `0018_trade_execution.sql`, `0019_execution_limit_orders.sql`; Module 07's `0022_approval_per_account.sql` for several accounts)

`execution_requests` (one row per Module 07 hand-off, environment always `DEMO`; 0019 adds `order_expires_at`,
`cancel_reason`, `cancel_requested_at`, `cancel_requested_by` and `order_missing_since` for resting limit orders),
`execution_transitions` (append-only; also records each cancel attempt), `execution_attempts` (the one call that placed
the order), `execution_discrepancies`, `execution_protection`. The hosted API applies pending migrations on its next cold
start.

## Command line

```
python -m aurum.cli execution status      # mode, health and kill switches
python -m aurum.cli execution run         # one pass, exactly as the worker runs it
python -m aurum.cli execution requests    # recent requests
python -m aurum.cli execution account     # live demo account (login masked)
```

## Demo validation procedure

1. Set the MetaApi account to the demo **trading** password (above) and set `EXECUTION_ALLOWED_LOGINS` to that login.
2. Set `EXECUTION_MODE=dry_run`, redeploy, approve one small trade whose entry the price has not reached yet, and check
   the Trade Execution page: the request should reach `DRY_RUN_READY` with every check green (the price check names the
   limit order it would place), and nothing should appear in the broker app.
3. Switch to `EXECUTION_MODE=demo`, approve one minimum-size trade and confirm in the broker app that one **pending**
   limit order with the comment `AURUM` sits at the approved entry with the approved stop and target, and that the
   request shows **Limit order waiting**.
4. Press **Cancel limit order** on it (or turn the kill switch on) and confirm the pending order disappears from the
   broker app and the request shows **Cancelled**. Reset the kill switch.
5. Approve another trade whose entry is close to the price, let it fill, and confirm one position opened at the entry.
   Close it from Trade Approvals (position management) and confirm it closes once.

## Security

* Tokens and passwords are read from environment variables only, never logged and never returned by the API.
* Account logins are masked on the dashboard (last three digits).
* Every action is recorded with the signed-in person's name; human-only actions refuse service tokens.
* The append-only transition log and the single attempt row per request make every order traceable.

## Limitations

* New trades are limit orders, or market orders only for a slightly better price (see Checks); no stop orders, no trailing stop, and a resting order's price cannot be
  changed (cancel it and approve a new trade).
* A resting order is not re-checked by Module 06 after it is placed; exposure from other trades approved meanwhile is
  assessed by Module 06 for those trades.
* The margin check is an estimate.
* With several accounts, `EXECUTION_MAX_ORDERS_PER_DAY` is one cap shared by all accounts, and the Trade Execution page
  of an unscoped person shows the main account only.
* MetaApi is the only real adapter; a native Windows MT5 terminal adapter is not built.
* Tested with mocks only (see the testing status above).
* `metaapi.cloud` is not reachable from Claude's cloud sessions, so the first live check has to run on the hosted API or
  your own machine.

## Tests

`tests/execution/test_module09_execution.py` (engine, state machine, checks, limit orders: placing at the entry, waiting
when the price is through it, a market entry only when the price is slightly better (one spread to 25% of the stop), expiry, kill switch, a Module 06 lock after approval (only one covering this account or symbol; left alone when Module 06 is unreachable), take-profit first, cancel by a
person, partial fills, refused and unanswered cancels, orders expired or vanished at the broker; duplicates, concurrency,
unknown outcomes, management, reconciliation), `tests/execution/test_metaapi_broker.py` (MetaApi adapter against a mocked
REST API, including the limit-order, cancel and order-history calls, the client id shape and the `details` of a
validation refusal), `tests/execution/test_execution_api.py` (sign-in,
roles, human-only controls, cancel endpoint, no order endpoint, two administrators each limited to their own account), `tests/execution/test_two_accounts.py` (one
request per account, each admin approves only their own, an order goes only to its own account's connection, a
disconnected account waits, positions compared per account, an idea update replaces every account's request, one-account
set-up unchanged), the wait limit (one broker error after a 30-minute price wait does not expire the request; a broker
problem lasting past the limit still does), the one-spread room before a limit order is sent,
`tests/execution/test_metaapi_broker.py` also checks a broker clock ahead of UTC (quote corrected, expiry sent on the
broker's clock), `aurum-frontend/src/test/execution.test.tsx` (dashboard,
waiting order and Cancel limit order) and `aurum-frontend/src/test/approvals.test.tsx` (the approval dialog says it is a
limit order).
