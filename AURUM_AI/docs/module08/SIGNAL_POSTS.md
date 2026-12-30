# Trade-idea posts to a Telegram channel (with chart)

Every trade idea that WF08-04 sends to a person for approval can also be posted, once, to a Telegram channel. The post
is a chart image of the idea's timeframe with the position drawn the way TradingView's **Long Position / Short
Position** tool draws it, plus a caption with every parameter.

> **Read-only broadcast.** The post has no buttons and cannot approve, reject, place or change anything. Approval stays
> on the signed-in dashboard and in each person's own Telegram chat ([../module07/TELEGRAM.md](../module07/TELEGRAM.md)).
> Nothing here talks to MT5 or a broker. Code: `aurum/orchestration/signal_posts.py`.

## What is posted

* **Chart** (1280 × 720 PNG): the last 90 stored candles of the idea's timeframe, then the position box to the right of
  the last candle. Buy: green box from entry up to take profit, red box from entry down to stop loss. Sell: the
  reverse. A second target (`take_profit2`, when the idea has one) extends the green box in a lighter shade, tagged
  TP2. The entry zone (the order block, fair value gap or other zone the strategy entered from, named after the
  template) is shaded blue over the last 30 candles. Entry, SL, TP and TP2 are tagged on the box and on the price axis;
  the title shows symbol, timeframe, BUY/SELL, entry, SL, TP and risk-reward. If no candles are stored the box is drawn
  on its own.
* **Caption**: BUY/SELL and symbol, timeframe, strategy, entry, entry zone with its name, stop loss, take profit and
  take profit 2 each with the distance from entry in pips (FX 0.0001, JPY pairs 0.01, gold 0.1) or points (indices),
  risk-reward, setup grade and score, valid-until time (UTC), up to three supporting reasons, and "AURUM demo signal
  for information only, not financial advice". No review link: channel members are not reviewers. Telegram limits
  captions to 1,024 characters; a longer caption drops the reasons.

## Follow-up replies and the weekly scorecard

Each idea post is stored (table `signal_posts`, migration `0024_signal_posts.sql`). The worker step `signal_posts`
(each pass, only while `TELEGRAM_SIGNALS_ENABLED` is on) reads Module 05's outcome labels (`candidate_outcomes`, from
stored M5 candles every 5 minutes, spread included) and replies **under the idea's post**:

| Outcome | Reply |
|---|---|
| entry reached | 🎯 entry reached, with the time |
| take profit hit | ✅ take profit hit, exit price, R multiple |
| stop loss hit | ❌ stop loss hit, exit price, R multiple |
| expired after entry | ⌛ closed at expiry, exit price, R multiple |
| expired before entry | ⌛ expired, entry never reached, no trade |
| TP and SL in one candle | ⚠️ result unclear |

Each reply is sent once; a reply Telegram refuses is tried again on the next pass. These are hypothetical outcomes of
the posted levels, as on the AI Signals page; they are not the demo account's fills.

On **Sunday from 18:00 UTC** (before the FX market reopens) the step posts a **weekly scorecard** once: ideas posted in
the last 7 days, take profits, stop losses, expired without entry, still open, win rate of the decided ones, total R,
and the best idea. Test posts are not stored, so they get no replies and are not counted.

## Which ideas, and how often

Posting happens inside WF08-04's `notify`, right after Module 07 opens an idea's **first** approval request. So:

* each idea is posted **once**, however many accounts get a request for it or how often WF08-04 runs;
* only ideas that reached a person are posted, so every limit on which ideas reach approval (Module 06 screening,
  daily caps) applies to the channel too;
* a failed post is retried once, reported in the `notify` result under `signalPosts`, and never undoes the request.
  A post that still fails is not retried later.

## Setup

1. Create a Telegram channel (public or private).
2. Channel settings → Administrators → add the AURUM bot (the one whose token is `TELEGRAM_BOT_TOKEN`) with
   **Post messages**.
3. On the API (Vercel project `aurum-api`, Production) set:

   | Variable | Value |
   |---|---|
   | `TELEGRAM_SIGNALS_ENABLED` | `true` |
   | `TELEGRAM_SIGNALS_CHAT_ID` | `@channelname` for a public channel, or the numeric `-100…` id of a private one |

   `TELEGRAM_BOT_TOKEN` is already set for approvals. Redeploy so the variables take effect.
4. Check: `GET /api/v1/orchestration/signal-posts/status` shows `telegram.enabled` and `telegram.configured` true.
5. Test: dashboard *Settings → Notifications → Telegram channel posts → Send test post* (people with
   `orchestration:manage`), or `POST /api/v1/orchestration/signal-posts/test` with `{}` (newest idea) or
   `{"ideaId": "<id>"}`. The post's strategy is marked "TEST POST"; it opens no approval request and gets no replies.

A private channel's id: forward any channel post to a bot such as `@userinfobot`, which replies with the `-100…` id.

## WhatsApp group (built, not switched on)

The same post can go to a WhatsApp group through Green-API (green-api.com), which links a WhatsApp number the way
WhatsApp Web does. Meta's terms do not allow that, so **the linked number can be banned**; use a spare number. Meta's
official Groups API avoids the risk but needs a verified Official Business Account and allows 8 people per group, so it
is not built. A Telegram-to-WhatsApp bridge does not remove the risk either: bridges also log in as a linked device.

| Variable | Value |
|---|---|
| `WHATSAPP_ENABLED` | `true` to post |
| `WHATSAPP_API_URL`, `WHATSAPP_MEDIA_URL` | the instance's apiUrl and mediaUrl from console.green-api.com |
| `WHATSAPP_INSTANCE_ID`, `WHATSAPP_API_TOKEN` | the instance id and token (secret) |
| `WHATSAPP_GROUP_ID` | the group's `…@g.us` id; `GET /api/v1/orchestration/signal-posts/whatsapp-groups` (admin) lists the groups the linked number is in |

Dashboard: `aurum-frontend/src/components/settings/ChannelPostsPanel.tsx` (status and the test button; test in
`src/test/telegram.test.tsx`).

## API

| Route | Who | What |
|---|---|---|
| `GET /orchestration/signal-posts/status` | `orchestration:view` | which destinations are switched on and configured |
| `POST /orchestration/signal-posts/test` | signed-in person with `orchestration:manage` | posts one idea, marked TEST |
| `GET /orchestration/signal-posts/whatsapp-groups` | signed-in person with `orchestration:manage` | WhatsApp groups of the linked number |

## Tests

`tests/orchestration/test_signal_posts.py`: pips / points per instrument, the zone name and TP2 in the caption, the
zone band on the chart; an idea post is stored once and a test post not at all; follow-ups reply under the post once
for the entry and once for the result, and retry a refused reply; the scorecard goes out once, only on Sunday from
18:00 UTC, with the right counts; the worker step. Also: caption contents (Telegram HTML escaping, 1,024-character limit, WhatsApp
formatting); the chart's box colours above and below entry for a buy and a sell, and a chart with no candles; nothing is
sent while switched off or not configured; the Telegram `sendPhoto` request (chat, HTML caption, PNG); one retry; a
refusal is reported without the bot token; candle or chart failures fall back to a text post; the Green-API request and
group list; WF08-04 posts each idea once and a failed post leaves the request open; the test post opens no request.
