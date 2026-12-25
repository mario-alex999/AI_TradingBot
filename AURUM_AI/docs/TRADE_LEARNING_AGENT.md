# Trade Learning Agent

Watches every closed trade, identifies what works, re-tests it on new trades, replicates when it
holds up, and terminates itself after three failed trials in a row.

**Read-only.** The agent reads trade history and writes its own notes. It cannot place, modify or
close trades: it only reads the account mirror (and, on a PC, MT5 deal history through the read-only
proxy). "Repeating the process" means re-testing a pattern on the trades that close next (forward
testing), not trading it.

## The cycle

| Step | What happens | Default rule (`LearningConfig`) |
| --- | --- | --- |
| Monitor | Every closed trade is read and tagged: symbol, side, session (DST-aware), weekday, strategy (MT5 comment or magic number), holding time | `features` |
| Identify what works | In the most recent trades, find the pattern (1-2 conditions) with the strongest positive edge, ranked by the t-statistic of its average result | window `discovery_window=100`, ≥ `min_pattern_trades=20`, profit factor ≥ `min_profit_factor=1.3`, average > 0 |
| Trial | Judge the pattern on its next matching trades that closed **after** it was found (a trade that syncs late but closed earlier is never a trial trade) | `trial_trades=10`; passes when net > 0 and PF ≥ `trial_min_profit_factor=1.2`; inconclusive after `trial_max_wait=300` closed trades |
| Pass → replicate | The agent retires and creates **one** child (generation + 1) that repeats the whole cycle on the newest trades | stops at `max_generations=20` |
| Fail → retry → terminate | The failed pattern is never re-tried; the agent looks for another. After 3 failed trials in a row it terminates itself, and the lineage ends | `max_failed_trials=3` |

One agent is active per lineage at any time, so replication never fans out.

## Where it runs

The backend worker runs it: step `learning` of the Module 08 worker (`aurum/learning/runner.py`), every
`LEARNING_INTERVAL_SECONDS` (default 300, measured from the last pass stored in the database, so it
also holds on Vercel, where each cron tick starts a fresh worker). Each pass:

1. reads the closed trades of every linked account from the account mirror (`trade_records`, kept up
   to date by the PC collector or the cloud broker feed), from a day before the last trade it saw;
2. skips tickets it has already seen (tickets are `<login>:<trade id>`, because position ids are only
   unique within one account);
3. advances the cycle and stores the lineage in `learning_lineages` (migration
   `0021_learning_lineage.sql`).

Nothing has to be started by hand. The first pass creates generation 1. Until 100 trades have closed
the agent is "collecting" and says how many it has, so a quiet demo account is not a fault.

| Setting | Default | Meaning |
| --- | --- | --- |
| `LEARNING_ENABLED` | `true` | `false` stops the worker step (Module 10 shows MAINTENANCE) |
| `LEARNING_INTERVAL_SECONDS` | `300` | time between passes (60 to 3600) |

Who reads the lineage: the Agents page (`GET /api/v1/agents/learning`, which also returns `progress`,
a plain-words line about what the agent waits for), the agent status list (`/system/agents`),
Module 05 scoring (the `learning` evidence component uses finished trials) and Module 10 (component
`learning` on System Health).

Before migration 0021 is applied everything falls back to the JSON file `data/learning/L1.json`. A
lineage that so far lived only in that file is copied into the database the first time the database
store is used, and trades it already saw are not counted again.

## Running it by hand (PC)

```bash
python -m aurum.cli learn run                   # one pass over the stored account mirror (same as the worker)
python -m aurum.cli learn run --mt5 --loop      # read MT5 deal history directly (demo account), every 5 min
python -m aurum.cli learn run --csv trades.csv  # or a CSV export
python -m aurum.cli learn status                # generations, patterns, trials, recent events
python -m aurum.cli learn status --json
python -m aurum.cli learn reset --yes           # delete the lineage; next pass starts generation 1
```

The CLI uses the same store as the worker (the database when migration 0021 is applied). CSV columns:
`ticket, symbol, side, open_time, close_time, pnl`, with optional `volume, open_price, close_price,
strategy`. Times are ISO 8601; times without a zone are read as UTC.

## Tests

`tests/test_learning.py`: discovery, forward trials, replication, termination, persistence (file and
database), the late-trade rule, the worker step, learning from the account mirror without double
counting, carrying a file lineage over, Module 05 reading trials from the database and the Module 10
component. Frontend: `aurum-frontend/src/test/learning.test.tsx`.

## Reading the results honestly

A pattern that passes one forward trial of 10 trades is a lead, not proof: 10 trades is a small
sample. Treat replication as "keep watching this", and never as a reason to trade bigger. Any future
use of a pattern for trading goes through the AI Signals approval flow, with backend risk checks and
a human decision.
