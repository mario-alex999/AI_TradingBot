# Approving a trade Module 06 blocked on a limit (risk override)

Since 29 Dec 2026 a person can approve a trade idea that Module 06 blocked, **after reviewing the block**, as long as
every block is a *limit* block. Before, a Module 06 `BLOCK` could never be approved and WF08-04 did not even send the
idea to a person.

## What can and cannot be overridden

Overridable (Module 06 `rules.OVERRIDABLE`):

| Rule | Limit |
|---|---|
| R016 | Minimum reward-to-risk |
| R017 | Requested risk per trade above the maximum |
| R018 | The broker's minimum lot risks more than the per-trade budget (only reason `MIN_VOLUME_EXCEEDS_BUDGET`). Overriding it trades the minimum lot |
| R036 | Trades per day |
| R040 | Open positions |
| R041 | Total open risk (only `TOTAL_OPEN_RISK`; never when an open position has no usable stop) |
| R042, R043, R044 | Risk per symbol, per asset class, correlated exposure |
| R052 | Spread |
| R053 | High-impact news window |
| R054 | Volatility regime |
| R055 | Session or weekday restriction |

Overriding R016 never lets a trade below the approval policy's floor through: `intake.min_risk_reward` (1:3 since
30 Dec 2026) is a separate Module 07 approval check on the request's own prices, which no override changes
(APPROVAL_STATE_MACHINE.md, "Which ideas become requests").

Never overridable: account, specification and money-at-risk data (R001-R003), trade validity and broker stop rules
(R010-R014), an invalid requested volume (R019), the loss limits and losing streak (R030-R033, R035, which lock the
account), margin (R037), a duplicate idea (R047), market closed (R050), a stale quote (R051), an active risk lock
(R060), and any `ERROR`. If any of these is among the blocks, the request cannot be approved, as before. A loss-limit
lock is released separately (Risk > Locks).

## How it works

1. WF08-03 screens the idea. If Module 06 blocks it only on overridable rules, its stored result says
   `module_07.override_possible: true`, and WF08-04 hands it to Module 07 like a passed idea
   (`risk.assessment.blocked` is now one of WF08-04's trigger events; an existing install gets that subscription when
   the API starts, `OrchestrationService._extend_subscriptions`).
2. Module 07 opens the request with its own Module 06 check. It is `BLOCK`; the notification (dashboard, Telegram)
   says the blocks are limits that can be reviewed and overridden in AURUM.
3. On the request page the red banner lists every block and whether it can be overridden. **Review and override…**
   opens a dialog where the person ticks each block (optional note), then **Override and check again** calls
   `POST /approvals/{id}/override-risk` with `{rules, requestVersion, comment}`.
4. Module 07 checks: the switch is on, the caller is a signed-in person with `approvals:decide` and access to the account,
   the request is open, its version is the one the person saw, every block is overridable and the named rules are exactly
   the current blocks. It then asks Module 06 for a fresh assessment with `overrides = {rules, by: <username>}`. Module 06
   records each overridden failure as a **WARNING** ("Overridden by ... after review: ..."), so the decision becomes
   `REVIEW`. Nothing is approved by this step; the audit trail gets `risk.overridden`.
5. A bigger size can break more limits: overriding R018 uses the broker minimum lot, which can then exceed total open
   risk, symbol or correlated limits. Those come back as new blocks (still `BLOCK`), shown the same way, and can be
   overridden in a second round. The earlier override is kept.
6. The person approves as usual: the overridden rules are warnings that must be acknowledged, and the confirmed values
   (size, maximum loss) are the reassessed ones. Telegram shows the overridden warnings and can approve after step 4.
7. Every later Module 06 check of the request (revalidation, the check at approval, the hand-off check) carries the same
   override. A block that was not overridden stops the request at hand-off as before. Module 09 validates the same
   assessment (now `REVIEW`) before sending, unchanged.

`overrides` is a separate argument of `RiskService.assess`; the HTTP `/risk/assess` body can never set it.

## Switch

Module 07 policy `review.allow_risk_override` (default `true`, `config/approvals.yaml`). Settings > Notifications >
Approval timing > "Let me approve limit-blocked trades after review". With it off, blocked ideas are not sent to a
person and a `BLOCK` can never be approved, as before.

## Tests

`tests/risk/test_overrides.py` (real Module 06 engine: which rules are overridable, R018 at the minimum lot, blocks
outside the set stay, the body cannot carry an override), `tests/approvals/test_risk_override.py` (the Module 07 flow,
checks and switch), `tests/orchestration/test_wf08_04.py::test_a_limit_only_block_goes_to_a_person_to_review_while_overrides_are_allowed`,
and `aurum-frontend/src/test/approvals.test.tsx` (banner, dialog, request body).
