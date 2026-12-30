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
  reverse. Entry, SL and TP are tagged on the box and on the price axis; the title shows symbol, timeframe, BUY/SELL,
  entry, SL, TP and risk-reward. If no candles are stored the box is drawn on its own.
* **Caption**: BUY/SELL and symbol, timeframe, strategy, entry, entry zone, stop loss, take profit, risk-reward, setup
  grade and score, valid-until time (UTC), up to three supporting reasons, and "AURUM demo signal for information only,
  not financial advice". No review link: channel members are not reviewers. Telegram limits captions to 1,024
  characters; a longer caption drops the reasons.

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
5. Test (signed in as an admin): `POST /api/v1/orchestration/signal-posts/test` with `{}` posts the newest idea, its
   strategy marked "TEST POST", or `{"ideaId": "<id>"}` for a specific one. It opens no approval request.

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

## API

| Route | Who | What |
|---|---|---|
| `GET /orchestration/signal-posts/status` | `orchestration:view` | which destinations are switched on and configured |
| `POST /orchestration/signal-posts/test` | signed-in person with `orchestration:manage` | posts one idea, marked TEST |
| `GET /orchestration/signal-posts/whatsapp-groups` | signed-in person with `orchestration:manage` | WhatsApp groups of the linked number |

## Tests

`tests/orchestration/test_signal_posts.py`: caption contents (Telegram HTML escaping, 1,024-character limit, WhatsApp
formatting); the chart's box colours above and below entry for a buy and a sell, and a chart with no candles; nothing is
sent while switched off or not configured; the Telegram `sendPhoto` request (chat, HTML caption, PNG); one retry; a
refusal is reported without the bot token; candle or chart failures fall back to a text post; the Green-API request and
group list; WF08-04 posts each idea once and a failed post leaves the request open; the test post opens no request.
