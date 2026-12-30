# Module 05 decision logic

`aurum/decision/recommendation.py::decide`, checked in this order:

1. **INSUFFICIENT_DATA** when `insufficient_after_missing` inputs are missing, or every candidate failed the data
   quality gate.
2. **NO_TRADE** when candidates exist and none passes (market gate, other gate, or AI rejection).
3. **WAIT** when no template found an entry.
4. **WAIT** when the best candidate needs alignment and the timeframes disagree, or it runs against the bias.
5. **WAIT** when its grade is outside `decision.min_grades` (default A, B).
6. **BUY_SETUP / SELL_SETUP** otherwise.
7. **STRONG_** only at the strong grade, with the bias, no gate warning, no conflict and no AI caution.

A high score alone never gives a setup, and an empty result is a valid outcome.

## Regime

`regime.py` gives one of BULLISH_TREND, BEARISH_TREND, RANGE, CONSOLIDATION, VOLATILITY_EXPANSION,
VOLATILITY_CONTRACTION, BREAKOUT, POTENTIAL_REVERSAL or UNCLEAR, with the evidence that supports and conflicts with it.

POTENTIAL_REVERSAL needs a confirmed CHoCH at most `regime.reversal_max_age_candles` old (default 8). Module 03's
`transitioning` state is not enough alone: it also fires when the swing sequence lags the bias, which on real data was
about 90% of sampled hours. That case keeps the trend label and is listed as conflicting evidence. The default of 8 is a
judgement, not a tested value.

## Bias

Each timeframe votes with its weight (D1 5, H4 4, H1 3, M15 2, M5 1). The overall bias is the leading side when it holds
at least `min_agreement` of the known weight (default 0.6), `mixed` when it does not, and `unknown` when too few
timeframes are usable. Timeframes do not need to be unanimous.

## Gates

`data_quality`, `event_risk`, `market_open`, `spread_volatility`, `risk_reward`, `structure_conflict`,
`timeframe_agreement`, `expected_value`, `account_risk`, `duplication`, `cot`. A failed gate blocks approval. Warnings stay visible on the
candidate.

`timeframe_agreement` is the top-down check before any signal (`gates.timeframe_agreement`, on by default). The external
structure of every timeframe from D1 down to the idea's own timeframe must point the idea's way: D1, H4 and H1 for an H1
idea, and M15 as well for an M15 idea. A ranging, unknown or opposing timeframe blocks it, and the gate's evidence lists
each timeframe's bias. Set `enabled: false` to switch it off, or change `timeframes`. It blocks most reversal setups,
which by nature trade against a higher timeframe.

`expected_value` is record-only (`gates.expected_value.mode: record`): it never blocks. It looks up the idea's kind (entry
timeframe and market condition, for example `M15/TRENDING`) in the labelled outcomes of earlier triggered ideas and
stores their average result in R with a 95% range, the win rate with its Wilson 95% range, and `would_block` (true when
the kind has at least `min_samples` trades, default 5, and averaged 0R or less). Whether it may block live ideas is the
owner's decision; until then, compare the ideas it would have kept and blocked:

```sql
select g.evidence->>'would_block' as would_block, count(*) as ideas, round(avg(o.r_multiple)::numeric, 2) as avg_r
from candidate_gate_results g join candidate_outcomes o using (candidate_uid)
where g.gate = 'expected_value' and o.filled and o.result <> 'open' group by 1;
```

`spread_volatility` fails when the stop is closer than `gates.min_stop_spread_multiple` spreads (default 6, before
30 Dec 2026 it was 3). In the replay of 168 filled ideas from 16 Nov to 30 Dec 2026, the 60 ideas with stops under six
spreads lost 52R of the 62R total once the spread was charged; the others were near break-even.

`data_quality` fails on an unexpected candle gap inside its lookback (`quality_lookback_candles`). A candle missing at the
FX daily rollover (`rollover_quiet` in `config/instruments.yaml`, 17:00–17:30 New York) is normal broker behaviour and
does not count. Nor do market holidays: with `trading_day_start: "17:00"` a holiday closes the market from 17:00 New York
the day before (the FX trading day), and `early_closes` covers markets that stop early, such as gold and US30 on
Christmas Eve. Holidays must be listed in `instruments.yaml` each year. A gap at any other time while the market is open
still fails the gate.

Before the gates, the selection rules in [STRATEGIES.md](STRATEGIES.md) keep one candidate per idea and drop weak
counter-trend reversals; the `duplication` gate then only meets other ideas in the same direction, and open positions.

## Human review

Candidates start as GENERATED and need a person. Approval means APPROVED_FOR_FURTHER_PROCESSING and places nothing.
A person's re-open outranks a cached AI rejection. A stop broken before review gives INVALIDATED.
