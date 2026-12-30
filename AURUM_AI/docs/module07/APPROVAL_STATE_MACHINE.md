# Approval state machine

The source of truth is `aurum/approvals/states.py`. Every status change goes through `ApprovalService._move`, which
checks the transition, bumps `version` with a conditional update, writes the audit row and emits the event. PostgreSQL
enforces the same transitions with the trigger `trg_approval_transition` on `approval_requests`, which also requires
`version` to increase by exactly one on every status change.

```mermaid
stateDiagram-v2
  [*] --> PENDING
  PENDING --> UNDER_REVIEW: a person opens it
  PENDING --> APPROVED
  UNDER_REVIEW --> APPROVED: 14 checks pass and enough approvers
  PENDING --> REJECTED
  UNDER_REVIEW --> REJECTED
  PENDING --> MODIFICATION_REQUESTED
  UNDER_REVIEW --> MODIFICATION_REQUESTED: new version, new request
  PENDING --> EXPIRED
  UNDER_REVIEW --> EXPIRED: deadline passed
  PENDING --> CANCELLED
  UNDER_REVIEW --> CANCELLED
  PENDING --> INVALIDATED
  UNDER_REVIEW --> INVALIDATED: idea withdrawn, superseded, or price reached SL/TP
  APPROVED --> EXECUTION_PENDING: final validation passed
  APPROVED --> INVALIDATED: final validation failed
  APPROVED --> CANCELLED: before handoff
  EXECUTION_PENDING --> EXECUTION_SUBMITTED
  EXECUTION_PENDING --> EXECUTION_FAILED
  EXECUTION_SUBMITTED --> EXECUTED
  EXECUTION_SUBMITTED --> EXECUTION_FAILED
  REJECTED --> [*]
  EXPIRED --> [*]
  CANCELLED --> [*]
  INVALIDATED --> [*]
  MODIFICATION_REQUESTED --> [*]
  EXECUTED --> [*]
  EXECUTION_FAILED --> [*]
```

| Status | Meaning | Who moves it |
|---|---|---|
| `PENDING` | Created, waiting for a person | intake |
| `UNDER_REVIEW` | A person with decide permission opened it | `POST /{id}/review` (the UI calls it on open) |
| `APPROVED` | Final human approval recorded | `POST /{id}/approve` |
| `REJECTED` | Rejected with a reason code | `POST /{id}/reject` |
| `MODIFICATION_REQUESTED` | Changes asked for. Parameter changes open a new request for a new idea version | `POST /{id}/request-modification` |
| `EXPIRED` | Not decided before `expires_at` | worker, or the approve call itself |
| `CANCELLED` | Cancelled by a person, or the source withdrew the idea | `POST /{id}/cancel`, Module 05 sync |
| `INVALIDATED` | No longer valid (superseded, or final validation failed) | service, worker |
| `EXECUTION_PENDING` | Handed to Module 09 | handoff |
| `EXECUTION_SUBMITTED`, `EXECUTED`, `EXECUTION_FAILED` | Module 09 reports | `POST /execution/results` |

## Guarantees (tested in `tests/approvals/test_state_machine.py`)
- Nothing returns to `PENDING`, and `APPROVED` never returns to `PENDING` or `UNDER_REVIEW`.
- `REJECTED`, `EXPIRED`, `CANCELLED`, `INVALIDATED` and `MODIFICATION_REQUESTED` are terminal. They can never become
  `APPROVED` or be executed.
- Only `PENDING` and `UNDER_REVIEW` can expire, so expiry never undoes an approval.
- Only `APPROVED` can be handed to execution.
- An unknown status is never a legal move (`IllegalTransition`).
- Opening a request only moves it to `UNDER_REVIEW`. Nothing approves automatically.

## The 14 approval checks
If any check fails, `approve` responds `409 APPROVAL_CHECKS_FAILED` and lists **every** failed check in `error.details`.
The refusal is audited as `approve.refused`.

1. The caller is a signed-in person with `approvals:decide`. A service token never qualifies (`403`).
2. The request is `PENDING` or `UNDER_REVIEW` (`409 NOT_PENDING`).
3. The request has not expired. If it has, it is moved to `EXPIRED` and refused (`409 EXPIRED`).
4. `requestVersion` equals the current version (`409 STALE_VERSION`), for example after a risk revalidation.
5. The trade idea is still valid at its source (not cancelled or expired).
6. The idea has no newer version.
7. An evidence snapshot exists, policy-required sections are not missing, and `evidenceHash` equals the snapshot the
   person viewed.
8. The Module 06 decision is not `BLOCK` or `ERROR`. `ERROR`, and a `BLOCK` with any rule outside Module 06
   `OVERRIDABLE`, can never be approved. A `BLOCK` made only of limit rules can be overridden by a person first
   (`POST /approvals/{id}/override-risk`, policy `review.allow_risk_override`): Module 06 reassesses with those rules as
   warnings (`REVIEW`), which then pass this check and must be acknowledged (9). See [RISK_OVERRIDE.md](RISK_OVERRIDE.md).
9. For a `REVIEW` decision, policy allows approving it and every warning's `ruleId` is in `acknowledgedWarnings`.
10. The Module 06 assessment is still valid (`validate`) and younger than `review.risk_max_age_seconds`. The latest quote
    is younger than `review.market_data_max_age_seconds`. With `MARKET_DATA_BACKEND=metaapi`, when the stored quote is
    older than that, the time of the live broker price (MetaApi `current-price`, read-only) counts if it is newer, so a
    short pause in the price feed does not block an approval. The same limit applies to the live price; one more than
    2 minutes in the future is ignored. The handoff check uses the same rule.
    With `review.auto_revalidate_on_approve: true`, an assessment older than `risk_max_age_seconds` is not a refusal:
    Module 07 asks Module 06 for a fresh assessment at the moment the person approves (from the dashboard or Telegram)
    and then runs every check here against it. The person's confirmed values are carried over only from the version they
    saw, so a changed size or maximum risk fails check 11, a new warning must be acknowledged (9), and `BLOCK`/`ERROR`
    can never be approved (8). Nothing is approved in those cases and the new values are shown.
11. The `confirmation` matches the current symbol, direction, entry, stop-loss, take-profit, position size and maximum
    risk exactly. Numbers are compared as decimals.
12. The person has not already decided on this request (`409 ALREADY_DECIDED`). With multi-person policy, the request
    becomes `APPROVED` only when `approvalsRequired` different people have approved it.
13. The person may act on the trading account, and policy allows the account (`handoff.allowed_accounts`).
14. No Module 06 lock is active, and the locks can be read.

Policy extras: `review.require_comment_on_approve`, and `review.reviewers_see_assigned_only` (reviewers act only on
requests assigned to them).

## Trades that died before approval (price reached the stop-loss or take-profit)
A limit order whose price already reached its stop-loss or take-profit is no longer a valid trade, even if it was never
filled. Module 07 does not leave such a request open to be approved:
- **On every expiry pass** (`expire_due`, so the Module 07 worker and the hosted Module 08 tick's `approval_expiry`
  step), `close_dead_requests` checks each open request. It moves the request to `INVALIDATED` with the reason (which
  level, the price, its side and time), cancels its Module 06 assessment, and sends a high-priority
  "Closed: … reached its stop-loss before approval" notification. `expire_due` reports the count as `price_closed`.
  It also tells Module 05 the setup has played out (`module05.feedback`, decision `PLAYED_OUT`, once per idea however
  many accounts' requests close). The worker's next feedback step moves the Module 05 candidate to `expired`
  (`DecisionService.retire`), so later scans stop reporting the finished setup as a live idea and a new setup in the
  same zone can be found. Before this, the candidate stayed active until its own expiry: on 2026-12-28 a XAUUSD sell
  closed at its take-profit at 08:58 UTC and Module 05 kept reporting it as a `SELL_SETUP` for hours, while no new
  request could open because a request opens only once per idea version.
- **At approval**, the same check runs with the freshest price (live from the broker when MetaApi is configured). A
  dead request is closed the same way and the call answers `409 PRICE_PASSED_LEVEL` with the reason in `details`.

The check, like Module 09's own check at sending, uses the **ask for a BUY and the bid for a SELL**: a BUY is dead once the
ask is at or below the stop-loss or at or above the take-profit; a SELL once the bid is at or above the stop-loss or at
or below the take-profit. It looks at:
1. the current price: the stored quote, or the live broker price when that is newer (`MarketPrices.current`). A price
   older than `review.market_data_max_age_seconds` is not used, and a live price more than 2 minutes in the future is
   ignored;
2. every stored tick (`market_ticks`) since the request opened (`MarketPrices.first_crossing`), so a touch between two
   checks still counts even if the price came back.

If prices cannot be read, nothing is closed; the other approval checks and Module 09's check at sending still apply.
`review.close_when_price_passes_levels: false` keeps such requests open, but approving them is still refused (the reason
is listed with the other failed checks).

The approval screen shows the same price: `GET /approvals/{id}/price` (bid, ask, the side the order uses, age, source,
and the distance to the entry, stop-loss and take-profit in pips for forex or points otherwise). The dashboard polls it
every 3 seconds while the request is open and disables **Approve** with the reason once a level is reached.

## Which ideas become requests (policy `intake`)
Since 30 Dec 2026 a Module 05 idea becomes an approval request only when all of these hold (`ApprovalService._filter_candidate`,
checked by the worker's Module 05 sync and by WF08-04 before anything is stored or sent):

| Setting | Seed and code default | Meaning |
|---|---|---|
| `intake.min_score` | 60 | The idea's Module 05 final score (0-100, an evidence score, not a probability of profit) must be **strictly above** it |
| `intake.min_risk_reward` | 3 | Reward-to-risk to the first target at least 1:3 (0 = off) |
| `intake.min_stop_room_fraction` | 0.5 | When the idea arrives, the current price (ask for a BUY, bid for a SELL) must still be at least half the stop distance (entry zone mid-point to stop-loss) away from the stop-loss (0 = off). An idea already past its entry and next to the stop, or past the stop, is held back (`TOO_CLOSE_TO_STOP`). Without a fresh price (`review.market_data_max_age_seconds`) it is not held back |
| `intake.max_ideas_per_day` | 5 | New ideas a day across all symbols (0 = no limit). An idea sent to several accounts counts once |
| `intake.day_timezone` | UTC | Where that day starts |

A filtered idea is not stored, nobody is notified, and the reason is audited once per reason
(`idea.filtered_at_intake`). It is checked again later, so an idea whose score rises, or that is still live on the next
day, or whose price moves back away from the stop, can still pass. When several ideas qualify at the same time the worker takes the highest scores first. Change the
values in **Settings > Notifications > Which trade ideas reach you** (a new audited policy version).

Why `min_stop_room_fraction` (30 Dec 2026): a SELL XAUUSD request opened at 14:22 UTC with the bid already above its
stop-loss and was closed six minutes later, so the person got a notification with nothing left to approve. Replay of
all 321 Module 05 ideas from 15 Nov to 30 Dec 2026 (price at detection from the last complete M5 candle, average spread
added to the ask, 8 h forward, stop and target in the same candle counted as the stop): of the 25 ideas with less than
half the stop distance left, 18 reached the stop first (16 within the hour) and 1 the target. Module 07 closes a
request as soon as the price reaches its stop, so those 18 could never have been approved. (Module 05's outcome tracker,
which ignores that and waits for price to return to the entry, filled 11 of the 25 at +0.88R on average after spread,
but -0.56R for the 5 with 25-50% left; those later fills are not trades AURUM could have taken.) The 273 ideas whose
price had not reached the entry yet are unaffected. Small sample; the value can be changed in Settings.

`intake.min_risk_reward` is also approval check 9b: a request whose own entry, stop-loss and take-profit give less than
that reward-to-risk is refused at approval. It is a Module 07 policy check, not a Module 06 rule, so neither a risk
override nor a changed version (Request changes) can approve a trade below it. Module 05 itself only publishes setups
with at least 3R after spread (`gates.min_rr: 3.0` in `config/ai_engine.yaml`, which also picks targets at 3R or
further).

## Expiry
`Policy.expiry_window()` takes the shortest of the timeframe default (M5 5, M15 15, H1 60, H4 240, D1 1440 minutes), the
symbol override, the strategy override and the high-volatility override. The result is clamped to
`[min_minutes, max_minutes]`. If the idea has its own earlier expiry, that wins. The worker expires due requests and
sends an "expiring soon" notification `expiring_soon_minutes` before the deadline.

With `expiry.until_idea_expiry: true` (set in `config/approvals.yaml`; on a running system an administrator turns it
on in **Settings > Notifications > Approval timing**, which saves a new audited policy version) the
timeframe windows are not used: the request stays open until the trade idea itself expires (Module 05's
`expiry_candles`, about 2 hours for an M15 setup and 8 hours for an H1 setup), capped at `max_minutes` and at
`high_volatility_minutes` when that applies. A setup is usually found well before price reaches its entry, so this leaves
time to approve while away from the device. After approval Module 09 places the limit order at once and it rests at the
broker until the entry fills or it is cancelled (docs/MODULE_09_EXECUTION.md, "Resting limit orders"); the request
still closes early when the price reaches the stop-loss or take-profit first.

`review.near_entry_alert_fraction` (0.5 in the seed; 0 = off): while a request is open, the reviewers get one
"Price near entry" reminder (high priority; with Approve/Reject buttons in a linked Telegram chat) when the price comes
within that fraction of the stop distance of the entry (ask for a BUY, bid for a SELL). It changes no request.

## Rejection and modification
- **Reject** needs a `reasonCode` from `review.rejection_reasons`. `other` also needs a comment. The rejection is written
  back to Module 05 (`module05.feedback`).
- **Request modification** takes `kinds`, for example `change_entry` or `request_additional_analysis`. Parameter
  changes (`changes.entry`, `stopLoss`, `takeProfit`, `positionSize`) create a new idea version with a fresh Module 06
  assessment and evidence, and a new request linked by `parentApprovalId`. The original request stays as it was.

## Management requests
```mermaid
stateDiagram-v2
  [*] --> PENDING
  PENDING --> APPROVED
  PENDING --> REJECTED
  PENDING --> EXPIRED
  PENDING --> CANCELLED: superseded by an emergency exit
  PENDING --> INVALIDATED
  APPROVED --> EXECUTION_PENDING
  APPROVED --> INVALIDATED
  EXECUTION_PENDING --> EXECUTION_SUBMITTED
  EXECUTION_PENDING --> EXECUTION_FAILED
  EXECUTION_SUBMITTED --> EXECUTED
  EXECUTION_SUBMITTED --> EXECUTION_FAILED
```
See [TRADE_MANAGEMENT_GUIDE.md](TRADE_MANAGEMENT_GUIDE.md).
