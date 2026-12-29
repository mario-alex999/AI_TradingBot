# Broker connection through MetaApi (no Windows PC)

By default, AURUM reads the broker through the `MetaTrader5` Python package, which only runs on Windows next to an MT5
terminal. With `MARKET_DATA_BACKEND=metaapi`, AURUM reads **the same MT5 demo account** through
[MetaApi](https://metaapi.cloud). MetaApi runs the MT5 terminal in its cloud and offers it as an HTTPS API. With this
backend:

* the hosted API (Vercel) reads prices, candles and the account by itself, once a minute, so no PC needs to stay on;
* every Module 01 command (`check`, `diagnose`, `collect`, `stream-ticks`, `sync-account`, `specs`) runs on macOS or
  Linux as well as Windows;
* your broker, account and symbol names stay as they are (for example the Exness demo symbols `XAUUSDm` and `US30m`).

**It reads only, and only DEMO accounts.** The gateway can send nothing but GET requests, and only to a fixed list of
read paths. It never calls MetaApi's trade, deploy or undeploy endpoints. It refuses REAL and CONTEST accounts on every
connection. Connect the account to MetaApi with its **investor (read-only) password**, so the broker itself refuses
any trade. Set `METAAPI_REQUIRE_INVESTOR=true` to make AURUM refuse the connection when MetaApi cannot confirm that
password was used. The market-data gateway described here never places an order.

**Module 09 (execution, DEMO only) is the exception, and it is separate code** (`aurum/execution/broker.py`,
[MODULE_09_EXECUTION.md](MODULE_09_EXECUTION.md)). It ships switched off. To let it place demo orders, the MetaApi
account must use the demo account's **trading** password and the token must be allowed to trade; then leave
`METAAPI_REQUIRE_INVESTOR` unset (or `false`), because with the trading password MetaApi no longer reports investor
mode and the read-only feed would refuse the connection.

## Set up

1. Create an account at app.metaapi.cloud.
2. Under **Accounts**, add your MT5 demo account: its login, the **investor password**, and the server name shown in
   MT5 (for example `Exness-MT5Trial`). Choose a region (for example London or New York) and deploy the account. Wait
   until its status shows *Connected*.
3. Copy the account's **id** from the account page.
4. Under **API access**, create a token. A token limited to this one account and to read access is enough.
5. Set these values:
   * **On your Mac or Linux machine**, in `AURUM_AI/.env`:
     `MARKET_DATA_BACKEND=metaapi`, `METAAPI_TOKEN=...`, `METAAPI_ACCOUNT_ID=...`
   * **On the hosted API**, add the same three as environment variables of the `aurum-api` Vercel project. Mark
     `METAAPI_TOKEN` as *Sensitive*, then redeploy. The worker tick (Supabase pg_cron, once a minute) then runs the
     `broker_feed` step.
6. Check the connection: `python -m aurum.cli diagnose --no-db`. It lists the account, whether the investor password
   is in use, the server time, and every broker symbol from `config/instruments.yaml`.

## How it works

`aurum/gateways/metaapi_gateway.py` has the same methods as the MT5 gateway and returns the same shapes, so the
collector, the quote stream and the account mirror run unchanged. `aurum/gateways/__init__.py::open_gateway` picks
the gateway from `MARKET_DATA_BACKEND`.

| AURUM needs | MetaApi REST call |
| --- | --- |
| Account lookup (region, deployed, connected) | `GET mt-provisioning-api-v1/users/current/accounts/{id}` |
| DEMO check, balance, equity, margin | `GET mt-client-api-v1/.../account-information` |
| Symbol specification | `GET .../symbols/{symbol}/specification` |
| Bid / ask | `GET .../symbols/{symbol}/current-price` |
| Candles (1,000 per request, paged back) | `GET mt-market-data-client-api-v1/.../historical-market-data/symbols/{symbol}/timeframes/{tf}/candles` |
| Deal history | `GET .../history-deals/time/{from}/{to}` |
| Order history (Module 09: did a limit order fill, expire or get cancelled) | `GET .../history-orders/time/{from}/{to}` |
| Pending orders (listed; the read-only gateway never changes them) | `GET .../orders` |
| Open positions' current stop loss and take profit (copied onto the account mirror on each deal sync, and on the same cadence while the PC collector mirrors the account) | `GET .../positions` |
| Clock check | `GET .../server-time` |

* **Times:** MetaApi documents its times as UTC, so this backend needs no broker time zone, and `MT5_SERVER_TIMEZONE`
  does not apply to it. Rows it writes keep `mt5_time` as a UTC epoch. The MT5 package writes a broker-server epoch
  instead. On the first live run (Exness-MT5Trial10, 2026-12-16), quote times arrived one hour ahead of UTC. A quote,
  or the candle that is still forming, can never be in the future. So when either one is ahead of now by a whole or half
  hour, the gateway learns that offset (separately for quotes and for candles), takes it off every later time of that
  kind, and logs a warning. The worker result shows it as `timeOffsetSeconds`.
* **Source:** the rows are labelled `source = "mt5"`, because they are the broker's own prices from the same MT5
  server. That is why the Twelve Data backup feed ([BACKUP_PRICES.md](BACKUP_PRICES.md)) stays idle while MetaApi
  sends prices.
* **Cloud feed** (`aurum/collectors/broker_feed.py`, worker step `broker_feed`): on every tick it stores the latest
  bid/ask and a balance/equity snapshot. The deal history of the last `METAAPI_ACCOUNT_LOOKBACK_DAYS` and the pending
  orders are read at most every `METAAPI_HISTORY_SYNC_SECONDS` (default 300 s): reading them every minute made MetaApi
  answer 429 (rate limit) on 2026-12-25, and then the account update failed. A read that failed also waits the full
  interval. Each history read leaves an `account_history` row in `data_collection_logs` (`success`, or `skipped` with
  the error), which is how the next pass knows when the last one was. It then runs the normal collection of specs,
  candles and validation for each instrument that has a new complete M5 candle due. An instrument with no new M5
  candle for an hour is most likely closed (weekend, holiday, or between sessions); it is checked again only every
  `METAAPI_IDLE_CANDLE_CHECK_MINUTES` (default 15) instead of on every pass, so MetaApi is not asked for the same
  unchanged history once a minute. Instruments whose last candle collection failed go last; otherwise the ones whose stored
  candles are oldest go first. So one instrument that MetaApi is slow to answer cannot hold up the others pass after
  pass. Each candle request waits at most `METAAPI_CANDLE_TIMEOUT_SECONDS` and is retried up to
  `METAAPI_CANDLE_RETRIES` times on a new connection. MetaApi's market-data servers sometimes hang on one request and
  answer the next one in well under a second (seen live on 2026-12-17), so a short wait plus a retry gets the candles
  where one long wait does not. If every try times out, that instrument's other timeframes are left for the next pass. That collection writes no
  parquet snapshots, because the hosted API's disk is read-only. A worker tick on the hosted API may run for at most 60 s.
  To stay under that, the feed starts no new instrument after `METAAPI_FEED_BUDGET_SECONDS` and sends no request after
  `METAAPI_FEED_DEADLINE_SECONDS`. Instruments it skips are collected on the next ticks, which also spreads the first
  download of `HISTORICAL_CANDLE_COUNT` candles over a few ticks. A non-DEMO account stops the pass before anything is
  stored.
* **Standby while the PC runs** (`METAAPI_FEED_STANDBY_SECONDS`, default 180): the cloud feed is the stand-in for the
  Windows PC collector, so it stays out of the way while the PC works. If the PC (`stream-ticks` or `collect`) stored a
  price within that many seconds, the pass stores no prices and no account mirror, because the PC already writes both.
  It still contacts MetaApi when an instrument's candles are overdue (its newest complete M5 candle is 10 minutes old
  or more), which covers the PC's candle loop stopping while its price stream keeps going. Otherwise the pass ends at
  once with `outcome: standby` and makes no MetaApi request, so the worker tick stays short. Once the PC has stored no
  price for that long, the next pass does everything; when the PC comes back, the pass after that stands by again.
  The feed tells its own rows apart by their `feed-` run id. Both may write during one pass at the handover, which is
  safe: a price is keyed by instrument and time, so a second copy is ignored; a candle is upserted into its slot; and
  both read the same Exness demo account, so the values match. `0` turns standby off, and the feed then runs on every
  tick as before. On weekends the PC stores no new prices, so the feed takes over then; it stores nothing new either.
* **Live quotes on the dashboard** (`aurum/api/live_quotes.py`): the worker stores prices only once per tick, so
  stored quotes alone would move every couple of minutes. With this backend, `GET /api/v1/market/quotes` and the quote
  stream `/api/v1/market/stream/quotes` also read MetaApi's current price, at most once every
  `METAAPI_LIVE_QUOTE_SECONDS` per server instance, and show it when it is newer than the stored tick. The stream
  checks every second, so the dashboard follows the broker within a few seconds. These live reads use the same GET
  `current-price` path, write nothing to the database, and fall back to the stored quotes if MetaApi does not answer
  (a failed connection is retried after 60 s). `METAAPI_LIVE_QUOTES=false` turns them off.
* **Rate limit (429)**: MetaApi limits how many requests one token may send. The dashboard's live quotes were the
  biggest user (on 2026-12-28 about 1,460 of some 2,200 MetaApi reads an hour, at the former 2-second interval), and a
  429 during Module 09's checks once ended an approved trade's wait. Now the gateway reads MetaApi's
  `recommendedRetryTime` (or `Retry-After`) from every 429, and the server process that got it pauses its live quotes for
  that long (at least 30 s, at most 5 minutes). A live pass also stops at its first 429. The dashboard shows the stored
  quotes during the pause. Module 09's checks are never paused. They run first in each worker tick and simply try
  again on the next tick, and one failed read no longer uses up a request's `EXECUTION_MAX_WAIT_MINUTES` (see
  MODULE_09_EXECUTION.md).
* **Approval freshness check** (Module 07): when the stored quote is older than the approval policy's
  `market_data_max_age_seconds` (120 s), the approval and handoff checks use the time of this live price instead if it
  is newer. The 120 s limit is unchanged and applies to the live price too; a price more than 2 minutes in the future
  is ignored. `METAAPI_LIVE_QUOTES=false` turns this off as well.
* **Wrong-clock ticks:** a stored tick more than 2 minutes in the future (for example from a broker time zone leaking
  through) is never shown as the latest price and does not count for the feed status, so it cannot hide newer ticks.
* **On a Mac:** the commands are the same as on Windows, for example `python -m aurum.cli collect --loop` and
  `python -m aurum.cli stream-ticks --interval 5`. The Windows supervisor `scripts/run_collector.py` is not needed.
  Use a quote interval of a few seconds, because each quote is one HTTPS request. When the hosted API already runs the
  cloud feed, you don't need to run anything on the Mac.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `MARKET_DATA_BACKEND` | `mt5` | `mt5`: the MetaTrader5 package (Windows). `metaapi`: MetaApi's cloud API |
| `METAAPI_TOKEN` | none | MetaApi API token. Secret: it is sent in a header only and masked in logs |
| `METAAPI_ACCOUNT_ID` | none | The MetaApi account id, not the MT5 login |
| `METAAPI_EXTRA_ACCOUNT_IDS` | blank | More MetaApi account ids, comma-separated (e.g. a second administrator's own demo account). The feed mirrors each one's account read-only on every pass, on its own connection, even while the PC collector runs; prices and candles come from the main account only. One failing does not stop the others |
| `METAAPI_EXTRA_ACCOUNT_TOKENS` | blank | Secret. `accountId=token,...` for an extra account under another MetaApi login; that account is read (and, in Module 09, traded) with its own token |
| `METAAPI_REGION` | the account's own | Override only if MetaApi does not report a region |
| `METAAPI_DOMAIN` | `agiliumtrade.agiliumtrade.ai` | MetaApi provisioning domain |
| `METAAPI_TIMEOUT_SECONDS` | 20 | Per request |
| `METAAPI_REQUIRE_INVESTOR` | false | Refuse to connect unless MetaApi confirms the investor (read-only) password |
| `METAAPI_CLOUD_FEED` | true | Hosted API: run the `broker_feed` worker step |
| `METAAPI_FEED_STANDBY_SECONDS` | 180 | Hosted API: while the PC collector stored a price within this many seconds, the feed stores no prices or account mirror and fetches only overdue candles; `0` = always run |
| `METAAPI_ACCOUNT_LOOKBACK_DAYS` | 30 | Deal history window read on each history read |
| `METAAPI_HISTORY_SYNC_SECONDS` | 300 | Hosted API: read the deal history and pending orders at most this often (the balance/equity snapshot is taken on every pass); `0` = every pass |
| `METAAPI_IDLE_CANDLE_CHECK_MINUTES` | 15 | Hosted API: an instrument whose newest M5 candle is over an hour old is checked for candles only this often; `0` = every pass |
| `METAAPI_FEED_BUDGET_SECONDS` | 25 | Hosted API: no new instrument's candles are started after this many seconds of a pass |
| `METAAPI_FEED_DEADLINE_SECONDS` | 40 | Hosted API: no MetaApi request is sent after this many seconds, so the 60 s tick (with the worker's other steps) finishes |
| `METAAPI_CANDLE_TIMEOUT_SECONDS` | 4 | Hosted API: the longest one try of a candle request may take (a normal answer takes well under 1 s) |
| `METAAPI_CANDLE_RETRIES` | 2 | Hosted API: extra tries, each on a new connection, after a candle request times out; then the instrument's other timeframes wait for the next pass |
| `METAAPI_LIVE_QUOTES` | true | Quotes, the quote stream and the Module 07 market-data freshness check read MetaApi's current price as well as the stored ticks |
| `METAAPI_LIVE_QUOTE_SECONDS` | 5 | At most one live price read (one request per instrument) per this many seconds per server instance, shared by every dashboard it serves; paused while MetaApi answers 429 |

## Cost and limits

MetaApi charges for running the cloud terminal, by account and by hour, so each extra account adds its own cost (to
whichever MetaApi login it is under). Its pricing page lists a free allowance for
testing. Check the current terms at metaapi.cloud before you leave the feed running. The per-person MT5 link
(`/api/v1/mt5`, [MT5_ACCOUNT_LINK.md](MT5_ACCOUNT_LINK.md)) still uses terminal slots on a Windows PC and is not
covered by this backend.

## Tests

`tests/test_metaapi_gateway.py` replaces MetaApi with an httpx `MockTransport`. The tests cover:

* the DEMO, REAL and CONTEST checks, undeployed and disconnected accounts, the investor-password option and a bad token;
* that only GET requests are made, only to allowlisted paths, with the token never in a URL;
* the mapping of specifications, ticks, candles (paging past 1,000) and the account, deals, orders and open positions'
  stop and target into the MT5 shapes, including the account mirror built from them (`tests/test_account_api.py` checks
  that the broker's stop and target replace a missing one on an open position, and a failed read changes nothing);
* the cloud feed end to end on SQLite (no files written, candles only when due, a REAL account stores nothing), and
  that the worker runs it first;
* quote and candle times that arrive an hour ahead are corrected, and correct times are left alone;
* the time budget: instruments past the budget wait for the next tick, and no request is sent after the deadline;
* a hung candle request is retried on a new connection, a limited number of times; when every try times out, that
  instrument's other timeframes are skipped, and an instrument whose last collection failed goes after the others, so
  it cannot block them;
* while the PC collector mirrors the account, the open positions' stop and target are still read on the history
  cadence, and the PC's next deal sync keeps them;
* extra accounts: each mirrored on its own connection with its own token when one is given, one failing not stopping
  the others, and the settings helpers;
* `diagnose` for this backend.

`tests/test_live_quotes.py` covers the live dashboard quotes with a fake gateway: the live price replaces an older
stored tick, reads are rate-limited and share one connection, a MetaApi failure falls back to stored quotes, live
quotes are on only with this backend, a future-dated stored tick is never the latest quote, a rate limit stops the
pass and pauses live reads until MetaApi's retry time (keeping the connection and the last prices), and the 5-second
default. `tests/test_metaapi_gateway.py` also checks that a 429 carries MetaApi's retry time and starts the pause (30 s
when MetaApi gives none).

These tests do not reach MetaApi itself. The REST paths follow MetaApi's documentation. They were confirmed live on
2026-12-16: every read path answered 200 for an Exness MT5 demo through the London region. To check your own account,
run `python -m aurum.cli diagnose --no-db`.
