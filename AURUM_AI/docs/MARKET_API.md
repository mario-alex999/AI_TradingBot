# Market-data API (Module 01 → frontend)

Read-only FastAPI endpoints under `/api/v1`, computed from what Module 01 has stored. Nothing here writes to the
database. The one exception to "stored only": with `MARKET_DATA_BACKEND=metaapi`, quotes and the quote stream also
read MetaApi's current price (GET only, at most once every `METAAPI_LIVE_QUOTE_SECONDS`, paused while MetaApi rate limits), see
[BROKER_METAAPI.md](BROKER_METAAPI.md). Stored ticks more than 2 min in the future are ignored everywhere.

| Endpoint | Returns |
| --- | --- |
| `GET /health` | Database state, `environment: "demo"`, `mt5` (connected when an MT5 tick was stored in the last 2 min; backup prices do not count; `market_closed` instead of `disconnected` when prices stopped because the market is closed: the weekend from Friday 22:00 to Sunday 22:00 UTC or a market holiday from `MONITORING_MARKET_HOLIDAYS`, the same calendar Module 10 uses; the dashboard shows "Market closed"), `collection` (connected / collecting / warning when runs are late / failed), `capabilities` |
| `GET /market/instruments` | Configured instruments with frontend asset classes (`metal` → commodities, `index` → indices) |
| `GET /market/quotes?symbols=` | Latest stored tick per instrument, or the live MetaApi price when that is newer; day range from today's M5 candles; change vs the previous completed D1 close; `status: open` while ticks are fresh (2 min for MT5, 20 min for backup prices); `source: mt5 \| backup` |
| `GET /market/backup-prices` | The cloud backup price feed (Twelve Data): set up or not, and per instrument whether its price comes from MT5 or the backup now, last fetch, outcome and error. Never shows the key. See [BACKUP_PRICES.md](BACKUP_PRICES.md) |
| `GET /market/candles?symbol=&timeframe=&limit=` | Valid candles, oldest first (invalid-quality rows are excluded) |
| `GET /market/specifications` | Latest specification snapshot per instrument (missing values stay `null`) |
| `GET /market/data-quality` | Candle counts, open quality issues by type, last run result and latency, per-timeframe freshness |
| `GET /market/collection-logs?page=&page_size=&search=&instrument=&timeframe=&status=` | Paginated candle-collection logs (`passed` / `warning` / `failed`) |
| `GET /market/export?format=csv\|parquet&symbol=&timeframe=` | Stored, validated candles as a file |
| `GET /market/stream/quotes?symbols=` | Server-Sent Events: `event: quote` with a quote whenever one changes, keep-alive every 15 s |
| `GET /agents/learning` | Trade Learning Agent lineage |

Account, trades, risk, performance, agent status and notifications: see `ACCOUNT_API.md`.

## Running the live stack (on the MT5 Windows machine)

```bash
python -m aurum.cli init-db          # once
python -m aurum.cli collect --loop   # candles, specs and validation every COLLECTION_INTERVAL_SECONDS
python -m aurum.cli stream-ticks     # live bid/ask every second + DEMO account mirror (separate terminal)
python -m aurum.api                  # the API on API_HOST:API_PORT (separate terminal)
```

Then in `aurum-frontend/.env.local` set `VITE_ENABLE_MOCK_DATA=false` (and `VITE_API_BASE_URL` if the
API is not on `http://localhost:8000/api/v1`), and run `npm run dev`. The frontend subscribes to
`/market/stream/quotes` automatically; set `VITE_REALTIME_URL=off` to disable streaming.

If the frontend runs on another origin, add it to `API_CORS_ORIGINS` (comma-separated), e.g.
`API_CORS_ORIGINS=http://localhost:5173,http://192.168.1.20:5173`.

## Known limits

- The day's high/low come from stored M5 candles plus the latest tick, so a spike between two stored
  ticks inside the still-forming candle can be missed until that candle is collected.
- "Start collection" stays disabled in the UI: collection runs in the Module 01 service on the MT5
  machine, not inside the API process.
