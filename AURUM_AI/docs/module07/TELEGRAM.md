# Module 07: your own Telegram chat, with Approve and Reject buttons

Each AURUM login can link its own Telegram chat. That person's trade signals and trades waiting for their approval
then go to their chat (not the shared one), with **Approve** and **Reject** buttons. A press there is a decision by that
person, checked by Module 07 exactly like a decision in the dashboard.

Code: `aurum/approvals/telegram.py`, routes `aurum/api/routes/telegram.py`, tables `telegram_links` and
`telegram_link_codes` (migration `0023_telegram_links.sql`), dashboard panel *Settings > Notifications > Telegram*.

## Who gets what

* Recipients are chosen by Module 07 as before: everyone who may use the request's trading account. A login limited to
  account 486472520 receives only that account's requests; a login limited to 492093735 never sees them.
* A person with a linked chat gets their own message in that chat. Everyone without a link keeps the shared chat
  (`TELEGRAM_CHAT_ID`), which still gets one message per notification. Module 10 alerts still go to the shared chat only.
* New approval requests, "Price near entry" reminders and "expiring soon" reminders show the full trade: direction, symbol, strategy and timeframe,
  account, entry, stop-loss, take-profit, size, risk amount and %, R:R, Module 06 decision and warnings, AI confidence,
  expiry, and a link to the full evidence in the dashboard. Other notifications (approved, rejected, expired, sent to
  execution, invalidated) arrive as plain messages.

## Buttons

| Press | What happens |
|---|---|
| ✅ Approve | Marks the request as under review and shows the exact values with **Confirm approve** and **Back**. Nothing is approved yet |
| ✅ Confirm approve | Module 07 `approve` with `method = telegram`, confirming exactly the values shown. If the request changed since (new risk check, new version, different size or warnings), nothing is approved and the new values are shown with a new Confirm button |
| ❌ Reject | Shows the policy's rejection reasons (all but `other`, which needs a written comment) |
| a reason | Module 07 `reject` with that reason, `method = telegram` |

* **Only the linked person.** A press counts only when Telegram reports it from the linked Telegram user, in the linked
  private chat, for an active AURUM login with approval permission that may use the request's account. Anyone else
  gets "not linked" and nothing changes.
* **Every check still applies.** Module 06 must still validate the assessment, the quote must be fresh, no risk lock,
  the idea still valid and at the same version, the account allowed, one decision per person. A refusal is shown in the
  chat with Module 07's reasons. Confirming also acknowledges the Module 06 warnings listed in the confirm message. If
  the policy requires a comment to approve (`require_comment_on_approve`), approve in the dashboard instead.
* **Evidence.** The message shows the trade and risk summary, not the full evidence pages; the decision is recorded
  against the request's current evidence snapshot, as in the dashboard. Open the evidence link before approving
  whenever the summary is not enough.
* **After approval** Module 07 runs its final validation and hands the trade to Module 09, which still checks the
  account is an allowed DEMO account, `EXECUTION_MODE` and a fresh Module 06 check at the moment of sending. Telegram
  never places, modifies or closes an order and never talks to MT5 or the broker.
* Repeated or late presses decide nothing ("already decided"). Presses are limited to 10 a minute per person.

## Set up (once, by whoever manages the Vercel project)

1. The existing `TELEGRAM_BOT_TOKEN` (and `NOTIFY_TELEGRAM_ENABLED=true`) are reused; nothing changes for the shared chat.
2. On Vercel project **aurum-api** add `TELEGRAM_WEBHOOK_SECRET` (Sensitive): a long random string, letters, digits,
   `_` and `-` only. Redeploy. Without it there are no buttons, and the webhook refuses every update.
3. The webhook address defaults to `AURUM_INTERNAL_BASE_URL` + `/telegram/webhook`
   (here `https://aurum-api-tan.vercel.app/api/v1/telegram/webhook`); set `TELEGRAM_WEBHOOK_URL` to override.
   AURUM registers it with Telegram itself the first time someone makes a link code, and never replaces a different
   webhook that is already set on the bot (it says so instead).

Once the webhook is set, `https://api.telegram.org/bot<token>/getUpdates` no longer works for that bot (Telegram allows
one or the other). Find a chat id another way, or remove the webhook first.

## Link a chat (each person, from their own login)

1. Sign in to AURUM, open **Settings > Notifications**, and press **Link Telegram**.
2. Press **Open the bot in Telegram**, then **Start** (or send `/start <code>` to the bot in a private chat). The code
   works once and for 10 minutes (`TELEGRAM_LINK_CODE_MINUTES`).
3. The bot answers "Linked to AURUM login ...". From the next notification on, that person's messages go there.

To stop: **Unlink** in the same panel, or send `/unlink` to the bot. Linking another chat replaces the old one; a
Telegram account can be linked to one AURUM login at a time. Group chats are never linked or answered.

## API

| Method | Path | Who | |
|---|---|---|---|
| GET | `/api/v1/telegram/link` | signed-in person | `{linked, telegramName, linkedAt, available, buttons, canDecide, botUsername, accountScope}` |
| POST | `/api/v1/telegram/link` | signed-in person (CSRF) | `{code, expiresAt, botUsername, link}`. 503 `TELEGRAM_NOT_CONFIGURED` / `TELEGRAM_WEBHOOK_UNAVAILABLE`, 429 after 5 a minute |
| POST | `/api/v1/telegram/unlink` | signed-in person (CSRF) | `{linked: false}` |
| POST | `/api/v1/telegram/webhook` | Telegram | 401 without `X-Telegram-Bot-Api-Secret-Token` = `TELEGRAM_WEBHOOK_SECRET`; otherwise always `{ok: true}` |

Service tokens cannot link a chat. Linking and unlinking are recorded in Module 07's audit log (`telegram.linked`,
`telegram.unlinked`); decisions are recorded as usual with `method = telegram`.

## Tests

`tests/approvals/test_telegram.py` (Telegram faked, Module 07 real): link code sets the webhook once and links only
from a private chat, one use only, expiry, a foreign webhook is never replaced; a linked person gets their own
account's trades with buttons while unlinked people share one message and another account's admin gets nothing;
approve takes two presses and is recorded as a Telegram decision; a changed trade is not approved; stale market data is
refused by Module 07; reject with a reason; presses from another Telegram user, another chat or another account's admin
decide nothing; no buttons without the webhook secret; REVIEW warnings shown and acknowledged; unlink from Telegram and
from the dashboard; webhook secret, sign-in, CSRF and service-token rules over HTTP; a tap 40 minutes late approves
after a fresh Module 06 check (`auto_revalidate_on_approve`); the "Price near entry" reminder comes with buttons. A
request Module 06 blocked has no Approve button in Telegram; for a limit-only block the message says to open it in
AURUM, review the risk and override it there ([RISK_OVERRIDE.md](RISK_OVERRIDE.md)); after that override Telegram shows
the overridden rules as warnings and can approve. Dashboard:
`aurum-frontend/src/test/telegram.test.tsx`.
