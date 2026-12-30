# Module 07: Human Approval and Trade Management Engine

Module 07 is where a person decides. Module 05 proposes a trade idea and Module 06 assesses its risk. Module 07 then
shows the evidence and asks an authorised person to **approve, reject or request changes**. Only an explicit human
approval, re-checked at handoff, becomes an execution request for Module 09.

> **Module 07 never places, modifies or closes an order, and never connects to MetaTrader 5.** An approval is an
> execution *request* that Module 09 must validate again with Module 06 before trading. Module 09
> ([../MODULE_09_EXECUTION.md](../MODULE_09_EXECUTION.md), DEMO only) reads its queue (`GET /api/v1/approvals/execution/queue`);
> while Module 09 is switched off (`EXECUTION_MODE=off`) approved requests wait there.

## What it does
- **Intake.** It takes trade ideas from Module 05: the worker pulls `trade_candidates`, a service can send
  `trade_idea.created` events, and a person can submit one manually. Ideas are validated, deduplicated and stored as
  immutable versions.
- **Evidence.** It builds an evidence snapshot covering the trade, technical, market, institutional, AI and risk
  sections, with a content hash. Missing data is shown as missing, never invented.
- **Risk.** It gets a Module 06 assessment through `RiskGateway`. `ERROR`, and a `BLOCK` with any non-limit rule, can never be approved. A `BLOCK` made only of limit rules can be
  overridden by a person after review, which turns those rules into warnings to acknowledge ([RISK_OVERRIDE.md](RISK_OVERRIDE.md)).
- **Review.** It runs the state machine with optimistic locking, expiry and optional multi-person approval. Approval
  runs **14 server-side checks**, including confirmation of the exact parameters and the evidence hash.
- **Handoff.** Final validation runs first: a fresh Module 06 check, market data age and the account. Then
  `trade.approved_for_execution` is published through the transactional outbox.
- **Trade management.** A person requests a change to an open position: move the stop or take-profit, breakeven,
  trailing stop, partial close, close, or emergency exit. A person approves it, and it goes to Module 09 the same way.
- **Notifications.** In-app notifications are always on. Email and the shared Telegram chat are sent when configured
  and are informational only. A person who links their own Telegram chat gets their account's trades there with
  Approve / Reject buttons, decided by Module 07 with every dashboard check ([TELEGRAM.md](TELEGRAM.md)).
- **Audit.** The audit log is hash-chained and append-only. Decisions, versions, snapshots and results are also
  append-only.

## Documents
| Document | Contents |
|---|---|
| [MODULE_07_ARCHITECTURE.md](MODULE_07_ARCHITECTURE.md) | Components, data flow, diagrams |
| [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) | Tables in migration 0009, keys, indexes, triggers |
| [API_DOCUMENTATION.md](API_DOCUMENTATION.md) | Every endpoint, permissions, request and response shapes, errors |
| [EVENT_CONTRACTS.md](EVENT_CONTRACTS.md) | Outbox envelope, outbound and inbound events, the Module 09 contract |
| [APPROVAL_STATE_MACHINE.md](APPROVAL_STATE_MACHINE.md) | States, transitions, guarantees, the 14 approval checks |
| [TRADE_MANAGEMENT_GUIDE.md](TRADE_MANAGEMENT_GUIDE.md) | Position actions, validation, emergency exit |
| [SECURITY_GUIDE.md](SECURITY_GUIDE.md) | Authentication, roles, CSRF, tokens, safety rules |
| [TELEGRAM.md](TELEGRAM.md) | Linking your own Telegram chat; Approve / Reject buttons; set-up and API |
| [TESTING_GUIDE.md](TESTING_GUIDE.md) | Test suites and how to run them |
| [DOCKER_SETUP.md](DOCKER_SETUP.md) | Worker and API containers, n8n |
| [ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md) | Every Module 07 setting |
| [MODULE_07_INTEGRATION_GUIDE.md](MODULE_07_INTEGRATION_GUIDE.md) | Modules 05, 06, 08 (n8n), 09, 10 |
| [TROUBLESHOOTING.md](TROUBLESHOOTING.md) | Common problems and fixes |
| [MODULE_07_DELIVERY_REPORT.md](MODULE_07_DELIVERY_REPORT.md) | Final delivery report (sections A–L) |

## Two administrators, each with their own trading account

Each administrator signs in with their own username, sees only their own MT5 DEMO account, and approves and trades only
on it.

**From any browser (Settings > Users).** Signed in as an administrator, open Settings > Users. Create the second
login there (role Administrator, their MT5 login in "Trading account(s)", a password of 12+ characters that you give
them yourself), then use "Change accounts" on your own login to limit it to your account. Do it in that order: limiting
yourself signs you out, and an administrator limited to one account can only manage logins on that account. Disable,
re-enable and resetting someone else's password stay on the command line. Anyone can change their own
username, display name or password in Settings > Security ("Username and password"); it needs the current password and
signs them out everywhere.

**Or on a PC that reaches the production database** (passwords are asked for at a hidden prompt):

```powershell
python -m aurum.cli users set-accounts admin --account 492093735          # the existing admin: only their account
python -m aurum.cli users create <second-admin> --role admin --account <their MT5 login>
python -m aurum.cli users list                                            # the Accounts column shows each one's account
```

Then, on the `aurum-api` Vercel project (Production), so the second account is mirrored and traded:

| Variable | Value |
|---|---|
| `METAAPI_EXTRA_ACCOUNT_IDS` | the second account's MetaApi account id (it needs the demo **trading** password in MetaApi) |
| `METAAPI_EXTRA_ACCOUNT_TOKENS` | only if that account is under the second admin's own MetaApi login: `<account id>=<their token>` (Sensitive) |
| `EXECUTION_ALLOWED_LOGINS` | `492093735,<their MT5 login>` |

From then on every trade idea opens one request per account (migration `0022_approval_per_account.sql`, applied
automatically). Module 06 assesses each on its own account, only people allowed on that account see and approve it, and
Module 09 sends it only to that account (see docs/MODULE_09_EXECUTION.md, "Several accounts"). Without the extra
account, everything stays one request per idea. `users set-accounts <name> --all` removes a person's limit.

## Quick start (Windows PowerShell, from `AURUM_AI`)
```powershell
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m aurum.cli init-db                               # applies migration 0009 and any earlier ones
python -m aurum.cli users create alice --role admin       # the password is prompted for, hidden
python -m aurum.api                                       # API on http://127.0.0.1:8000
python -m aurum.cli approvals worker                      # second terminal: expiry, handoff, outbox, notifications
cd ..\aurum-frontend; npm run dev                         # http://localhost:5173 -> Sign in -> Trade Approvals
```
