# Module 10 metric definitions

Every figure on the Trading Intelligence pages and in the reports, how it is calculated, and when it is N/A. The code is
`aurum/monitoring/metrics.py` (pure functions, calculation version `m10-1.0`, returned with every result as
`calculationVersion`). General rules:

* **Only completed trades count.** A trade is a position that was opened and closed on the broker. Open positions,
  resting or cancelled limit orders, refused or expired requests and ideas that were never approved are not trades;
  they appear in the funnel, the portfolio or execution quality instead.
* **The result is the broker's.** `pnl` is the net result in account currency: profit plus swap, commission and fees of
  every deal of the position, as Module 01 mirrored it from the account.
* **One environment at a time.** DEMO and LIVE come from the account mirror (an account's trade mode decides which);
  SIMULATION is Module 05's price-path outcomes; BACKTEST is Module 05's backtest trades. They are never added together.
* **One currency at a time.** Cash figures are left out when the selection mixes currencies; R figures still show.
* **Nothing is divided by zero or guessed.** An undefined figure is `null` (N/A) with a reason.
* **Small samples are flagged.** Below 30 completed trades every result carries a small-sample note.

## R multiple

`R = pnl / initial risk`. The initial risk is the `risk_amount` a person approved in Module 07 (Module 06's risk basis
for the approved size). When only part of the approved volume filled, the initial risk is scaled by
`executed volume / approved volume` and the trade is marked `PARTIAL_FILL_RISK_SCALED` (ESTIMATED). A trade AURUM did
not send has no R. Backtest and simulated outcomes carry R only.

## Outcome classes

* WIN: `R > 0.05`, or without a known risk `pnl > 0.005`.
* LOSS: `R < -0.05`, or `pnl < -0.005`.
* BREAKEVEN: in between. Breakeven trades count in the number of completed trades (so in the win-rate denominator),
  are left out of the average win and loss, and end a winning or losing streak.

## Trade statistics

| Figure | Formula |
| --- | --- |
| Win rate, loss rate, breakeven rate | wins, losses, breakevens / completed trades × 100 |
| Gross profit / gross loss | sum of `pnl` of winning / losing trades |
| Net profit | sum of `pnl` of all completed trades |
| Average win / average loss | gross profit / wins; abs(gross loss) / losses |
| Largest win / largest loss | max / min `pnl` |
| Profit factor | gross profit / abs(gross loss). N/A without a losing trade (not infinity) |
| Expectancy (cash) | win rate × average win − loss rate × average loss (rates as decimals) |
| Average return per trade | net profit / completed trades |
| R coverage | trades with a known R / completed trades × 100 |
| Net R | sum of R |
| Expectancy (R), average R | sum of R / trades with R |
| Realised R:R | average winning R / abs(average losing R); N/A without both |
| Planned R:R | average of the approved R:R |
| Holding time | close − open, hours: average and median |
| Streaks | longest and current runs of WIN or LOSS, in close-time order |

## Equity, drawdown and returns

From the broker-confirmed account snapshots of **one** account (never summed across accounts).

| Figure | Formula |
| --- | --- |
| Drawdown(t) | (equity(t) − running peak) / running peak × 100, so zero or negative |
| Max drawdown | the lowest drawdown in the period, in percent and in currency |
| Current drawdown | drawdown of the newest snapshot, and how long it has lasted |
| Drawdown episodes | from leaving a peak until regaining it; longest duration and average recovery time (trough to new peak) |
| Balance drawdown | the same on the balance (realised only) |
| Net change excluding cash flows | end equity − start equity − deposits + withdrawals |
| Return on starting equity | net change excluding cash flows / start equity × 100 |
| Recovery factor | net change excluding cash flows / abs(max drawdown in currency) |
| Daily return | (equity at day end − cash flows that day) / previous day-end equity − 1, in the report timezone |
| Volatility | standard deviation of daily returns × √252 |
| Sharpe | mean daily return / standard deviation × √252, risk-free rate 0. N/A below 20 daily returns |
| Sortino | mean daily return / downside deviation × √252. N/A below 20 daily returns |
| Calmar | annualised compounded return / abs(max drawdown %). N/A below 60 daily returns |

Deposits and withdrawals are the account deals that are not trade deals (balance, credit and similar operations). Snapshots older than a week are
kept hourly by Module 01, so the largest gap between snapshots is reported with the curve.

## Attribution

Each group (strategy, instrument, session, timeframe, direction, grade, setup, market condition, AI model, weekday,
entry hour, exit hour, origin, account) gets the same statistics computed on its own trades, plus the maximum
drawdown of its cumulative R and its average slippage. A trade without that classification goes to **Unclassified**;
nothing is inferred. Each group says whether it has 30 trades. Differences between small groups are usually noise.

## Idea funnel (AI intelligence)

Every Module 05 idea in the period is placed in exactly one stage: no approval request, risk blocked, awaiting
approval, rejected by a person, expired before a decision, cancelled or invalidated, approved but not sent, execution
refused, limit order resting, limit order cancelled, outcome unresolved, position open, completed. Conversion rates name
their denominators:

| Rate | Numerator / denominator |
| --- | --- |
| Risk pass rate | ideas Module 06 did not block / ideas that reached Module 06 |
| Idea to approval | ideas a person approved / ideas that passed Module 06 and were decided |
| Approval to execution | approved ideas whose limit order filled / approved ideas |
| Execution to completion | positions closed / positions opened |
| Limit fill rate | orders filled / orders sent whose outcome is known |

Results by grade are shown twice: broker results (completed trades) and simulated outcomes (every idea's price path).
Confidence calibration is not shown: Module 05's confidence is a 0 to 100 score, not a probability.

## Execution quality

From Module 09's records: success rate = filled / sent to the broker; rejection rate = refused by the broker / sent;
latency = the broker call as Module 09 timed it (average, median, and the 95th percentile from 20 calls); time to fill
= sent to filled; slippage = fill price against the approved limit price, in points, positive when it went against the
trade. Requests refused before sending (risk, price, account or spread checks) are counted apart from broker refusals.
