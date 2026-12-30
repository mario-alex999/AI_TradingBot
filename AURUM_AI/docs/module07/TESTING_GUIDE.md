# Module 07 testing guide

## Backend (pytest)
From `AURUM_AI`:
```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/approvals                 # Module 07 only (about 1 minute)
.\.venv\Scripts\python.exe -m pytest -q tests/approvals tests/risk      # Module 07 + Module 06 (about 2 minutes)
.\.venv\Scripts\python.exe -m pytest -q                                 # everything (long: about 10+ minutes)
```

Tests use SQLite templates, so they need no database server, network, MT5 or real money. The test harness
(`tests/approvals/m07_harness.py`) provides:
- `H`: a service, auth and database built on a fresh template.
- `Clock`: controllable time.
- `FakeRisk`: a scripted Module 06 with PASS, REVIEW, BLOCK, ERROR and unavailable modes.
- `StaticPositions` and `FakeExecution`: a **labelled test adapter** standing in for Module 09.
- Users alice (admin), tom (trader), rita (reviewer) and olly (observer).

| File | Tests | Covers |
|---|---:|---|
| `test_state_machine.py` | 246 | Every (from, to) pair for approvals and management. Terminal states. Unknown statuses |
| `test_approval_rules.py` | 27 | The 14 approval checks, BLOCK never approvable, confirmation mismatch, stale evidence or version, multi-person, idempotent retries, forward-only execution results, account scope, two administrators each limited to their own account, `users set-accounts` |
| `test_users_api.py` | 7 | Dashboard user management: admins only (trader 403, service token 403), CSRF, create a login limited to its account (case-insensitive sign-in), limit another login, weak password / taken name / bad account / service role refused, a limited administrator sees and changes only logins inside their accounts and can never grant other or all accounts, changing your own accounts signs you out |
| `test_own_login_api.py` | 7 | Changing your own login: rename + new password keeps the same id, role and account limit, old name and old password stop working, old session ends, new name works case-insensitively; rename only (display name follows); password only; wrong current password changes nothing and counts toward lockout; taken / invalid name, weak password, nothing to change refused; current password must not contain the new username; CSRF and a person required |
| `test_telegram.py` | 14 | Per-person Telegram: link code (webhook set once, private chats only, one use, expiry, a foreign webhook never replaced), a linked person gets their own account's trades with buttons while unlinked people share one message, two-press approve recorded as `method=telegram`, changed trade not approved, Module 07 refusals (stale quote), reject with a reason, presses from other Telegram users / chats / accounts decide nothing, no buttons without the secret, REVIEW warnings acknowledged, unlink, webhook secret / sign-in / CSRF / service token over HTTP, a late tap approved after a fresh Module 06 check, the near-entry reminder with buttons |
| `test_early_approval.py` | 14 | `until_idea_expiry` keeps a request open until the idea expires (the default keeps the timeframe window; `max_minutes` and the high-volatility cap still apply; it still expires with the idea); `auto_revalidate_on_approve` redoes a stale assessment at approval and approves, but refuses a changed size, a new BLOCK or an unacknowledged new warning, does not redo a fresh one, and without the switch a stale one is refused; one "Price near entry" reminder at 0.5 x the stop distance, none when switched off or already approved; the dashboard's camelCase policy survives the PUT round trip (Settings > Approval timing, `aurum-frontend/src/test/telegram.test.tsx`) |
| `test_risk_override.py` | 7 | A limit-only BLOCK is shown as overridable and notified; override then approve (the overridden rule must be acknowledged; revalidation and hand-off carry the override); a block outside the limit rules cannot be overridden; the exact rule list and the current version are required; observers and service tokens are refused; the `allow_risk_override` switch off restores the old rule |
| `test_idea_intake_limits.py` | 11 | Policy `intake`: seed values (5 a day, score above 60, 1:3, 50% room to the stop), a score of exactly 60 or a 2.99R idea is never sent, an idea whose price leaves less than half the stop distance (BUY ask, SELL bid) or is past the stop is held back and sent once price moves away, no fresh price or 0 = not held back, five a day with the highest scores first (one audit per reason, a new day frees the limit, 0 = no limit), approval refused below 1:3 whatever the risk decision |
| `test_intake.py` | 16 | Payload validation, Decimal conversion, SL/TP sides, duplicates, versions, Module 05 normalisation |
| `test_management_worker_failures.py` | 20 | Management actions and validation, emergency phrase, stop widening, worker ticks, outbox retry and dead letter, email and Telegram retries, `NOTIFY_TELEGRAM_ENABLED` turning Telegram on with one message per alert, `not_configured`, Module 06 outage at handoff |
| `test_api_security.py` | 14 | Sign-in required, wrong password and lockout, httpOnly cookie and CSRF, idle timeout, logout, observer cannot decide, service token cannot approve even with the scope, structured BLOCK error, camelCase read-only detail, Module 09 contract endpoints and inbound events, management and dashboard endpoints, notifications merge, decision rate limit (429), SSE stream delivers camelCase outbox events |
| `test_e2e_scenarios.py` | 13 | The 10 end-to-end scenarios of the specification (S1–S10), plus a fresh live broker price covering a paused stored feed, old, future or missing live prices still blocking, and a failing live source falling back to the stored quote |
| `test_live_quote_wiring.py` | 3 | The live broker price (time, and bid/ask for the price check) is used only with MetaApi configured, read from the shared quote cache |
| `test_price_levels.py` | 13 | A request whose price reached its stop-loss or take-profit is closed on the expiry pass (current price or a stored tick since the request opened) and refused and closed at approve (`PRICE_PASSED_LEVEL`); the close sends one `PLAYED_OUT` feedback to Module 05, which the worker applies by retiring the candidate; BUY judged on the ask and SELL on the bid like Module 09; healthy, stale, missing or failing prices close nothing; the policy switch keeps the request open but still refuses approval; the approval-screen price view and its distances; `MarketPrices` on a real database |
| `test_integration_module06.py` | 9 | **Real Module 06 `RiskService`**: PASS flow, lock blocks approval, revalidation frees the reservation, BLOCK on a bad stop, WF08-03 screenings released before Module 07's own assessments (with and without `supersedes`, and at a later revalidation), a live assessment that is not a screening still blocks (R047), R047 counts one live assessment per idea per account |
| `test_migration.py` | 4 | The SQL matches the models. Migration 0022 (one active request per idea and account). Trigger pairs match `states.py`. Additive only. **PostgreSQL** state-machine and append-only enforcement (needs `AURUM_TEST_DATABASE_URL`) |
| `test_n8n_workflows.py` | 3 | Shipped n8n workflows are inactive, read-only and free of secrets |
| `test_smoke.py` | 1 | Import and wiring |
| **Total** | **363** | |

Concurrency is tested with real threads racing on the same request against one database:
- two people approving at once (`test_s5_…`): exactly one decision, and one `trade.approved_for_execution` event;
- an approval racing the expiry job (`test_concurrent_approve_and_expiry`): the request ends `EXPIRED` and nothing is
  handed off.

Other conflicting pairs (reject against approve, revalidate against approve) go through the same conditional update
(`_move`) and the same database lock. They are not raced with threads. A stale `requestVersion` is tested directly
(`STALE_VERSION`).

### PostgreSQL-only tests
They need a **throwaway** database, because they insert rows that deliberately break the audit chain:
```powershell
docker exec aurum-timescaledb psql -U aurum -d aurum -c "CREATE DATABASE aurum_m07_scratch"
$env:AURUM_TEST_DATABASE_URL = "postgresql+psycopg://aurum:<password>@localhost:5432/aurum_m07_scratch"
.\.venv\Scripts\python.exe -m pytest -q tests/approvals/test_migration.py tests/risk/test_safety.py -k postgres
Remove-Item Env:AURUM_TEST_DATABASE_URL
docker exec aurum-timescaledb psql -U aurum -d aurum -c "DROP DATABASE aurum_m07_scratch"
```
**Never point `AURUM_TEST_DATABASE_URL` at the real `aurum` database.**

## Frontend (vitest)
From `aurum-frontend`:
```powershell
npx tsc -b --noEmit              # type check
npx eslint src --max-warnings=0  # lint
npx vitest run                   # all tests
npx vitest run src/test/approvals.test.tsx
```
`src/test/approvals.test.tsx` has 13 tests:
- server sign-in (and that the password is not kept in the browser);
- the wrong-password message;
- the demo fallback when the backend is down;
- demo users see "Sign in with a backend account";
- the pending list for a server session;
- Approve stays disabled until the evidence is loaded, warnings are acknowledged and the confirmation is ticked, and
  the exact values are sent;
- every failed server check is shown;
- BLOCK can never be approved as it stands; only a limit-only BLOCK can be overridden by a person, then approved
  (`test_risk_override.py`, `tests/risk/test_overrides.py`);
- the **Live price** card shows the price with its distance to the entry, stop-loss and take-profit;
- Approve is disabled, with the reason, once the price reached the stop-loss;
- reject needs a reason (and a comment for "other");
- observers get no decision controls;
- evidence values are shown without padding, with their unit.

## Known gaps in automated coverage
- Line coverage is not measured: no coverage tool is installed in the project environment, and it could not be
  installed offline.
- Module 09 itself is tested in `tests/execution/` against the real Module 07 service with a mock broker and a mocked
  MetaApi REST API. No test reaches a real broker account.

## Manual end-to-end check
See the manual testing guide in [MODULE_07_DELIVERY_REPORT.md](MODULE_07_DELIVERY_REPORT.md#j-manual-testing-guide).
