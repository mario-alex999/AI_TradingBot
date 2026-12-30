# Module 05 strategies

Every strategy is a deterministic function of closed candles, in `aurum/decision/candidates/setups.py`. None is proven
profitable. Each is switched in `config/ai_engine.yaml`, and `ai strategies list` shows the current state.

| Requested strategy | Template | Family | Needs alignment | Enters on |
|---|---|---|---|---|
| Order Block Retest | `order_block_continuation` | continuation | Yes | A retest of an unmitigated block after a break |
| Fair Value Gap Retracement | `fair_value_gap_retracement` | continuation | Yes | A pullback into an open gap |
| Premium/Discount + OTE | `premium_discount_ote` | continuation | Yes | Price in the OTE zone on the right side of equilibrium |
| BOS Continuation | `bos_continuation` | continuation | Yes | A pullback after a recent break of structure |
| CHoCH Reversal | `choch_reversal` | reversal | No | A confirmed change of character |
| Liquidity Sweep Reversal | `liquidity_sweep_reversal` | reversal | No | Rejection after a sweep of a pool |
| (kept from the first specification) | `range_edge_rejection` | reversal | No | Rejection at a strong range edge |
| Session-Based | `session_breakout` | breakout | No | M15 break of the Asian range in London or New York |

**Families.** Every template belongs to one family (`FAMILIES` in `aurum/decision/config.py`), and its parameters must
match what the family means. The config is refused at load, and `PUT /ai/config` answers 422, when they do not:

| Family | `require_alignment` | In `selection.counter_trend_templates` | Each template sets its own |
|---|---|---|---|
| continuation | true | no | `max_break_age_candles` (default 40; `bos_continuation` 12) |
| reversal | false | yes | — |
| breakout | false | no | `max_break_age_candles`, `sessions` |

A session filter written for a family lists every template of that family: the GBPUSD Asian-session filter in
`config/ai_engine.yaml` covers all four continuation templates (`bos_continuation` was missing until 11 Dec 2026).
Until 11 Dec 2026 `fair_value_gap_retracement` and `premium_discount_ote` read `order_block_continuation`'s break age;
each now has its own, with the same default (40), so results do not change. Within the reversal family, both
`choch_reversal` and `liquidity_sweep_reversal` now enter on the most recently confirmed supporting zone (the sweep
template took the last gap in its list, even when an order block was newer). The benchmark below predates these two
changes.

Each gives direction, entry zone, stop, one or two targets, expiry, an invalidation sentence and its sources. Stops and
targets come from `candidates/levels.py`, using structure and ATR. They are never model output.

**Minimum stop distance (off by default).** With `levels.min_stop_atr` above 0, the structure stop (beyond the zone,
plus `levels.stop_buffer_atr` and the spread) is widened to at least that many ATR of the entry timeframe, and the target
must still give `gates.min_rr` from the wider stop. Off (0), because the benchmark below rejected it. Why it hurt,
matching the same 83 signals traded under both rules:

* Winners shrank: the targets stay at the same liquidity, so the average win fell from +4.55R to +2.61R.
* Losers were not saved: 47 of 52 losing trades still lost with a stop twice as far away. Price went through the level;
  it was not noise.
* It switched off a filter: "stop too close for the spread" had blocked 118 weak setups; with wider stops only 15 were
  blocked, and the extra trades lost −5.6R.

**Which candidates become signals** (`aurum/decision/selection.py`):

* *Counter-trend reversals need a strong grade* (before the gates). `choch_reversal`, `liquidity_sweep_reversal` and
  `range_edge_rejection` trading against every higher timeframe (D1 and H4) are kept only at the grades in
  `selection.counter_trend_min_grades` (default A, B).
* *One signal per idea* (after the gates, `one_per_idea`). Candidates in the same direction whose entry zones overlap,
  within `selection.overlap_atr` × ATR (default 0.5), are one idea; the strongest one that passed the gates is kept and
  the others are dropped with a reason. A later run does not republish an idea that a live signal already covers. The
  first version chose before the gates and lost the whole idea when the chosen copy then failed a gate.

**Benchmark, 10–20 Nov 2026** (`decide benchmark`, 4 markets, stored candles; see
[HISTORICAL_EVALUATION.md](HISTORICAL_EVALUATION.md)):

| Profile | Trades | Win rate | Net R base / high / stress costs | Profit factor | Worst drawdown | Beats baseline |
|---|---|---|---|---|---|---|
| baseline (frozen) | 117 | 34% | +57.9 / +40.3 / +16.9 | 1.67 | 8.3R | — |
| **current** | 81 | 43% | **+77.4 / +65.3 / +49.1** | **2.51** | **5.6R** | **yes** |
| no_choch | 73 | 45% | +64.6 / +54.3 / +40.3 | 2.49 | 4.5R | yes |
| min_stop_1atr | 112 | 34% | +20.6 / +5.0 / −16.2 | 1.25 | 8.3R | no |
| choch_only (diagnostic) | 74 | 20% | −8.7 / −20.6 / −36.2 | 0.87 | 25.9R | — |

What it shows: trades against both D1 and H4 lost −22.1R in the baseline (39 trades, 13% won); with the trend they made
+65.5R (72 trades, 44% won). CHoCH lost only against the trend (−24.9R on 36 trades); with the trend it made +15.2R, so it
stays enabled. Recommended A/B setups made +29.5R on 14 trades (71% won) in both baseline and current. The New York
session lost in every profile (about −10R on 10–12 trades), and the period was mostly a bearish trend.

Ten days, one market phase, about 80–120 trades: these are leads, not proof. A high profit factor on few trades is not
an edge, and backtests that look good can fail live. Retest on months of history (see *More history* in
HISTORICAL_EVALUATION.md) before trusting or extending any of it.


## Changes of 30 Dec 2026: timeframe agreement and stops of at least 6 spreads

**Evidence.** All 168 ideas whose entry was reached between 16 Nov and 30 Dec 2026 were replayed on stored M5 candles
for up to 8 hours, with the spread charged, the fill candle never counted as a win, and a candle touching both stop and
target counted as a loss:

| Group | Ideas | Win rate at 1:3 | Net R per idea at 1:3 | Total |
|---|---|---|---|---|
| All | 168 | 15% | −0.37 | −61.6R |
| Stop under 6 spreads | 60 | 10% | −0.87 | −52.1R |
| Stop at least 6 spreads | 108 | 19% | −0.09 | −9.5R |
| Against both D1 and H4 | 14 | 0% | −1.09 | −15.3R |
| With both D1 and H4 | 114 | 16% | −0.39 | −44.5R |

* `gates.min_stop_spread_multiple` went from 3 to 6. Tight stops were where the losses were; widening stops instead had
  already been tested (`min_stop_1atr` above) and did worse.
* `gates.timeframe_agreement` was added on request of the owner: no idea unless D1 down to its own timeframe agree. The
  data supports blocking ideas against D1 and H4 (all 14 lost), but agreement of D1 and H4 alone did not make ideas
  profitable; H1 and M15 agreement could not be measured from stored ideas. Its benchmark is still to be run
  (`decide benchmark --profiles current,no_timeframe_agreement,stop_3_spread`).
* `outcomes.charge_spread` makes the labelled results include the spread.

Thirteen trading days, one bearish phase, and only 3 closed real trades: leads, not proof.

## Maths rules tested on 30 Dec 2026

Both rules were learned from the 31 ideas before 17 Dec 2026 (stops of at least 6 spreads, spread charged, 1:3) and
checked on the 81 later ones:

| Rule | Later ideas kept | Net R per idea, kept | Net R per idea, removed | Result |
|---|---|---|---|---|
| Expected value of the kind (timeframe + market condition) above 0 | 34 | +0.29 | −0.27 | Added record-only as gate `expected_value` |
| Stop at least 0.5 × the average candle range | 61 | −0.02 | −0.05 | Not added: no real difference |

Each kind was learned from about 6 ideas, so the expected-value rule records what it would do and does not block yet.
Win rates now carry a Wilson 95% range on the AI Signals page and the Monitoring overview: the best group so far, 28% of
58 ideas at 1:3, could truly be anywhere from 18% to 40%, around the 27% break-even.
