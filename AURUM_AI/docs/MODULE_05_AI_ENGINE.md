# Module 05 - AI Analysis and Decision Engine

Module 05 turns the stored outputs of Modules 01-04 into explained trade candidates for a person to approve or reject.
**It cannot place, change or close a trade.** Approval writes a record and nothing else. Use it on DEMO accounts only.

## Assessment of the existing architecture

Modules 01-04 already expose what this module needs through public services, so it adds an adapter layer and does not
change them. Module 03 and Module 04 are point-in-time (`as_of`), Module 02 honours CFTC publication dates, and
`ReadOnlyMT5` keeps the gateway read-only. The account mirror and Learning Agent are read when they have data and
reported as missing when they do not.

## What it does

1. Builds one `DecisionContext` per symbol from Modules 01-04 as of a given time.
2. Assesses the regime and the weighted bias across D1, H4, H1, M15 and M5.
3. Runs eight strategy templates. Each gives a candidate or a stated reason it found nothing. One candidate is kept per
   idea, weak counter-trend reversals are dropped, and an optional minimum stop distance is available (off by default,
   see the backtest in [STRATEGIES](STRATEGIES.md)). Stops and targets are
   placed on the instrument's price grid (multiples of its tick size), because the broker accepts no other price and
   Module 06 blocks any other price (R013). A stop is rounded away from the entry, so it stays beyond the level it
   protects. A target is rounded toward the entry, so the reward is never overstated. Risk-reward is calculated from
   the rounded prices. The first target is the nearest level giving at least `gates.min_rr` (3.0 since 30 Dec 2026, so
   every published setup is at least 1:3 after spread; it was 2.0).
4. Scores evidence deterministically (grades A-F) and runs hard gates.
5. Optionally asks an AI reviewer. It can lower a candidate or reject it, and it can never raise or create one.
6. Saves a final decision and publishes candidates for human review.
7. Labels outcomes from later candles, and replays history for evaluation. See *Signal outcomes* below.

Decisions: `STRONG_BUY_SETUP`, `BUY_SETUP`, `STRONG_SELL_SETUP`, `SELL_SETUP`, `WAIT`, `NO_TRADE`, `INSUFFICIENT_DATA`.
A "setup" decision is a research label for review. It is not an instruction to trade.

Confidence measures how far the evidence agrees. It is not a probability of success.

## Signal outcomes

After a signal is published, its outcome is labelled from stored M5 candles (`aurum/decision/outcomes.py`). The entry is
a limit at the middle of the entry zone, the price the risk-reward is quoted from. The hosted Module 08 worker runs the
labelling every 5 minutes (step `signal_outcomes`); elsewhere run `python -m aurum.cli decide outcomes-update`.

Results are charged the spread (`outcomes.charge_spread`, on by default): a triggered idea's R is reduced by the median
spread of the candles before it, divided by its risk, so a stop-out costs a little more than 1R and a target pays a little
less than planned. Stored candles are bid prices, so without this every result looked better than a real trade.
The AI Signals page shows each win rate with its Wilson 95% range ("likely 18–40%"), because with few ideas the true
rate can be far from the one observed. Outcomes labelled before 30 Dec 2026 were stored before this change and are not charged; only ideas still open are
relabelled.

The same worker keeps a rolling strategy evaluation (step `strategy_evaluation`, `aurum/orchestration/agent_runs.py`):
one instrument per pass, the one evaluated longest ago, backtested with this module's `backtest` over its last
`STRATEGY_EVALUATION_HOURS` (default 24) of stored history ending at its newest candle; every instrument once per
`STRATEGY_EVALUATION_INTERVAL_HOURS` (default 24). It is stored like any backtest and is what the Strategy Evaluation
agent reports. Each replayed hour rebuilds the full context (several seconds on the hosted API), so the hosted 60-second
tick leaves it out: an hourly timer calls `POST /api/v1/orchestration/worker/strategy-evaluation`, a 300-second function
(see [MODULE_08_WF08_01.md](MODULE_08_WF08_01.md)). Run longer backtests with
`python -m aurum.cli decide backtest --from ... --to ...`.

| State | Meaning |
|---|---|
| `pending` | Not checked yet |
| `waiting` | Price has not reached the entry |
| `running` | Price reached the entry (triggered); neither target nor stop hit yet |
| `take_profit` | Triggered, then the target was hit |
| `stop_loss` | Triggered, then the stop was hit |
| `ambiguous` | Target and stop in the same candle, or the target in the fill candle: counted as a loss (−1R) |
| `closed_at_limit` | Triggered; neither level hit within `outcomes.max_hold_candles` (96 M5 candles); closed at that candle's close |
| `not_triggered` | Expired before price reached the entry |

Each outcome stores when the entry was reached (`filled_at`), the exit price and time, the result in R, and the best and
worst move against the entry (in R). `GET /analysis/signals` and the dossier return it as `outcome`, with `entryPrice`.
The AI Signals page shows it on every card, sums up the results with a win rate (by default only recommended setups:
grade A or B, not rejected by a gate or the AI reviewer; each idea counted once; a switch shows all candidates), filters by result, and draws the trigger
and the exit on the chart, where the position boxes end at the exit. Every outcome is **hypothetical**: AURUM places no
trades, and labels are labels, not fills.

## How two specifications were combined

| Topic | Choice |
|---|---|
| Package | `aurum/decision/`, because the safety scan and the first specification both name it |
| Config | `config/ai_engine.yaml` |
| API | `/analysis/signals`, `/decision/*`, `/backtests/*` and `/ai/*` are thin layers over one `DecisionService` |
| CLI | `decide` for the workflow, `ai` for analysis. Both call the same service |
| Status | Stored: new, under_review, approved, rejected, expired (also when Module 07 reports the setup played out: the price reached its stop-loss or take-profit before approval, `DecisionService.retire`; an expired candidate is never revived by a later scan of the same zone). `reviewStatus` maps them to GENERATED, PENDING_REVIEW, APPROVED_FOR_FURTHER_PROCESSING, REJECTED, EXPIRED, INVALIDATED |
| Tables | Nine tables, not twenty: see [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) |
| AI provider | Claude by default, with OpenAI and local servers off until chosen. The rule-based explanation always works and never counts as a review |
| Retries | Default 0, because a timed-out call may already have been billed |

See also: [ARCHITECTURE](ARCHITECTURE.md), [STRATEGIES](STRATEGIES.md), [EVIDENCE_SCORING](EVIDENCE_SCORING.md),
[DECISION_LOGIC](DECISION_LOGIC.md), [HISTORICAL_EVALUATION](HISTORICAL_EVALUATION.md), [SECURITY](SECURITY.md),
[LIMITATIONS](LIMITATIONS.md).
