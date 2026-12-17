# Deploying the AURUM frontend to Vercel

Only the **frontend** (`aurum-frontend/`) runs on Vercel. The backend (FastAPI, PostgreSQL/TimescaleDB, the MT5 terminals
and the per-person terminal slots) needs Windows and MetaTrader 5, so it keeps running on the trading PC or a Windows
server. The Vercel site forwards `/api/v1/*` to it through `api/proxy.ts`, so the browser only ever talks to the Vercel
domain and the httpOnly sign-in cookie keeps working.

```
browser ──https──▶ your-app.vercel.app ──/api/v1/*──▶ api/proxy.ts (Edge) ──https──▶ AURUM backend (AURUM_BACKEND_URL)
                     └─ everything else: static React app (dist/)
```

## 1. Make the backend reachable over HTTPS

Vercel cannot reach `localhost`. Pick one:

* **Cloudflare Tunnel** (no open ports): `cloudflared tunnel --url http://localhost:8000` for a quick test URL, or a
  named tunnel with your own hostname for something permanent.
* A Windows VPS with a reverse proxy (Caddy / IIS / nginx) terminating HTTPS in front of `python -m aurum.api`.

Then in `AURUM_AI/.env` on the backend machine:

```
AUTH_COOKIE_SECURE=true        # the site is served over HTTPS
```

Check it: `https://<backend-host>/api/v1/health` should return `{"status":"ok", ...}`.

## 2. Import the project in Vercel

1. vercel.com → **Add New… → Project** → import `mario-alex999/AI_TradingBot`.
2. **Root Directory: `aurum-frontend`** (important — the repository also holds the backend).
3. Framework preset: **Vite** (read from `vercel.json`; build `npm run build`, output `dist`).
4. **Environment Variables**:

| Name | Value | Notes |
| --- | --- | --- |
| `AURUM_BACKEND_URL` | `https://<backend-host>` | Server-side only (used by the proxy). No `/api` suffix. |
| `VITE_API_BASE_URL` | `/api/v1` | Same-origin: goes through the proxy. |
| `VITE_ENABLE_MOCK_DATA` | `false` | `true` shows the labelled demo data instead of the backend. |
| `VITE_REALTIME_URL` | *(empty)* or `off` | Empty = backend quote stream through the proxy. |
| `AURUM_MT5_BACKEND_URL` | *(optional)* `https://<windows-mt5-pc>` | Where `/api/v1/mt5/*` (the per-person MT5 link) goes. Leave it unset, or set it to the same value as `AURUM_BACKEND_URL`, when no Windows MT5 PC is used (MetaApi cloud feed). Never point it at a *quick* tunnel (`*.trycloudflare.com`): that address dies with every `cloudflared` restart and the MT5 link then answers `502 BACKEND_UNREACHABLE`. |

Never put passwords, database URLs or API keys in `VITE_*` variables: they are compiled into the public JavaScript.

5. **Deploy.** Vercel builds the branch you choose; the repository's default branch is the production branch.

## 3. Check

* `https://<app>.vercel.app/api/v1/health` → backend health JSON (proves the proxy and `AURUM_BACKEND_URL`).
* Open the site and sign in. With MT5 terminal slots on a Windows PC the **Connect your MT5 account** pop-up appears;
  with the MetaApi cloud feed (no slots) it does not, because there is nothing to link.
* If `AURUM_BACKEND_URL` is missing the API answers `503 BACKEND_NOT_CONFIGURED`; if the backend is down, `502
  BACKEND_UNREACHABLE`. The demo workspace still works in both cases.

## Notes and limits

* **Site times out in some countries.** A few ISPs (reported in Nigeria, among others) block or drop traffic to
  Vercel's addresses: the browser shows `ERR_TIMED_OUT` or "server stopped responding" while the site loads everywhere
  else. Confirm with a VPN or Cloudflare's 1.1.1.1 app. A custom domain pointed straight at Vercel may not help (it
  resolves to the same addresses). The fix used here is a free Cloudflare Worker mirror, `cloudflare/worker.js`:
  1. Sign up at dash.cloudflare.com (free plan; no card needed).
  2. **Workers & Pages → Create → Create Worker**, name it (e.g. `aurum`), **Deploy**.
  3. **Edit code**, replace everything with the contents of `cloudflare/worker.js`, **Deploy**.
  4. Open `https://aurum.<your-subdomain>.workers.dev` and sign in as usual.
  The Worker forwards every request (pages, assets and `/api/v1/*`) to the Vercel dashboard server-to-server, so visitors
  only connect to Cloudflare. Sign-in works because the session cookie has no `Domain` and belongs to whichever address
  served it. Set the Worker variable `UPSTREAM` to use another dashboard address. Nothing needs changing on Vercel.
  Tests: `cloudflare/worker.test.ts` (runs with `npm test`).
* Deep links (`/approvals/123`) work: every non-`/api/` path falls back to `index.html`.
* The backend's sign-in rate limit is per client address. Behind the proxy, requests arrive from Vercel's addresses, so
  many people signing in at the same moment can share one limit (10/min). Fine for a small team.
* Live streams (quotes, approval updates, orchestration events) end themselves after `SSE_MAX_SECONDS` on the API
  (default 25 s on Vercel, unlimited elsewhere) and the browser reconnects 20 s later, resuming from the last event it
  received. Before this, each stream ran into Vercel's 60 s limit: a timeout error and a full minute of function time for
  every open dashboard tab. The pages also poll, so a gap between connections only delays an update.
* The backend PC must stay on (and logged in, for the MT5 terminals) for the deployed site to show live data.

## Deploying from a fork

The hosted projects deploy from a fork of the repository (Vercel's GitHub app can only see the fork owner's account).
Merges land in the original repository, so the fork has to follow it. The hosted worker does this:

* The Module 08 worker step `fork_sync` (`AURUM_AI/aurum/orchestration/fork_sync.py`) asks GitHub to merge the deploy
  branch (`claude/aurum-frontend-foundation`) from the original into the fork on every worker pass. On the hosted API
  Supabase `pg_cron` runs a pass every 2 minutes, so a merge reaches the fork, and Vercel deploys it, within a few
  minutes. When nothing is new GitHub answers "up to date" and nothing happens. It runs only when both are set on the
  **aurum-api** Vercel project:
  * `FORK_SYNC_REPO` - the fork, e.g. `codyisangry/AI_TradingBot`;
  * `FORK_SYNC_TOKEN` - a fine-grained GitHub token (Sensitive). Create it once: GitHub -> Settings -> Developer
    settings -> Fine-grained tokens -> **Generate new token**. Repository access: only the fork. Repository permissions:
    **Contents: Read and write** and **Workflows: Read and write** (so merges that edit `.github/workflows` go through
    too). Pick a long expiry and renew it before it runs out; a dead token shows as `fork_sync` failed with
    "token invalid or expired" in the worker result and the `aurum-api` logs ("Fork sync refused").
  Optional: `FORK_SYNC_BRANCH` (default `claude/aurum-frontend-foundation`), `FORK_SYNC_TIMEOUT_SECONDS` (default 8).
* The worker code itself is deployed from the fork, so the merge that first adds or changes `fork_sync` needs one
  manual **Sync fork** on GitHub. After that no clicks are needed.
* Backup: `.github/workflows/sync-fork.yml` does the same from the fork's own Actions (enable Actions in the fork; it
  uses the fork secret `SYNC_TOKEN` with the same permissions, or GitHub's own token, which cannot change workflow files).
  GitHub runs its 10-minute schedule only a few times a day, so it is a fallback, not the main path. In the original
  repository it does nothing.
* GitHub turns scheduled workflows off after 60 days without activity in a public repository; the worker step is not
  affected.
