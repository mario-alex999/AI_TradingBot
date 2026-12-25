"""Module 10 performance calculations. Pure functions: no database, no clock, no I/O.

Every formula is documented in docs/MODULE_10_METRICS.md. The rules that matter most:

* A trade is counted only when it is COMPLETED (closed). Open positions, unfilled limit orders, rejected or expired ideas
  are never trades here; callers pass closed trades only.
* Outcome classes. A trade is a WIN when its net result is above the breakeven band, a LOSS below it, otherwise
  BREAKEVEN. The band is ``BREAKEVEN_R`` x the trade's initial risk when that risk is known, else half a cent
  (``BREAKEVEN_CASH``). Breakeven trades stay in the completed-trade denominator (win rate = wins / completed) and are
  left out of the average win and the average loss. A breakeven trade ends a winning or losing streak.
* Nothing is divided by zero and nothing is estimated: an undefined figure is ``None`` (shown as N/A) with a reason.
* Ratios that need a sample (Sharpe, Sortino, Calmar) are ``None`` below their minimum sample.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable, Iterable

CALCULATION_VERSION = "m10-1.0"
BREAKEVEN_R = 0.05            # |net R| below this is breakeven
BREAKEVEN_CASH = 0.005        # without a known risk: a result that rounds to 0.00 is breakeven
MIN_SAMPLE = 30               # below this many completed trades the statistics are flagged as a small sample
MIN_RETURN_DAYS = 20          # Sharpe / Sortino need at least this many daily returns
MIN_CALMAR_DAYS = 60          # Calmar needs at least this many daily returns (about three months of trading days)
TRADING_DAYS = 252            # annualisation of daily returns

VALID, INCOMPLETE, ESTIMATED, REQUIRES_RECONCILIATION, INVALID = (
    "VALID", "INCOMPLETE", "ESTIMATED", "REQUIRES_RECONCILIATION", "INVALID")
_STATUS_RANK = {VALID: 0, ESTIMATED: 1, INCOMPLETE: 2, REQUIRES_RECONCILIATION: 3, INVALID: 4}


@dataclass(frozen=True)
class Trade:
    """One completed trade as Module 10 measures it. ``pnl`` is the broker-confirmed net result in account currency
    (profit + swap + commission + fee of every deal of the position); ``r`` is that result in units of the initial
    risk. Backtest and simulated outcomes carry ``r`` only (``pnl`` is None)."""
    trade_id: str
    symbol: str
    direction: str                       # BUY | SELL
    open_time: datetime
    close_time: datetime
    pnl: float | None
    r: float | None = None
    initial_risk: float | None = None    # account currency, from the approved risk basis
    planned_rr: float | None = None
    environment: str = "DEMO"            # BACKTEST | SIMULATION | DEMO | LIVE
    account: str | None = None           # masked login
    currency: str | None = None
    origin: str = "aurum"                # aurum (traced to an approval) | external (not traced) | backtest | simulation
    strategy: str | None = None
    setup: str | None = None
    timeframe: str | None = None
    grade: str | None = None
    market_condition: str | None = None
    model: str | None = None
    session: str | None = None
    volume: float | None = None
    slippage_points: float | None = None
    mfe_r: float | None = None
    mae_r: float | None = None
    issues: tuple[str, ...] = field(default=())

    @property
    def duration_hours(self) -> float:
        return max((self.close_time - self.open_time).total_seconds(), 0.0) / 3600.0


def counts(d: dict[str, Any], key: str = "name", value: str = "count") -> list[dict[str, Any]]:
    """{label: n} as [{key: label, value: n}], so labels such as PARTIALLY_FILLED survive the API's camelCase keys."""
    return [{key: k, value: v} for k, v in d.items()]


def _round(v: float | None, n: int = 2) -> float | None:
    return None if v is None or not math.isfinite(v) else round(v, n)


def outcome(t: Trade) -> str:
    """WIN | LOSS | BREAKEVEN (see the module docstring for the band)."""
    if t.pnl is not None:
        band = BREAKEVEN_R * t.initial_risk if t.initial_risk and t.initial_risk > 0 else BREAKEVEN_CASH
        value = t.pnl
    elif t.r is not None:
        band, value = BREAKEVEN_R, t.r
    else:
        return "BREAKEVEN"
    if value > band:
        return "WIN"
    if value < -band:
        return "LOSS"
    return "BREAKEVEN"


def streaks(outcomes: list[str]) -> dict[str, Any]:
    """Longest and current runs of WIN / LOSS, in close-time order. A breakeven ends a run."""
    longest = {"WIN": 0, "LOSS": 0}
    run_kind, run = None, 0
    for o in outcomes:
        if o == run_kind:
            run += 1
        else:
            run_kind, run = o, 1
        if o in longest:
            longest[o] = max(longest[o], run)
    current = {"kind": run_kind if run_kind in longest else None, "length": run if run_kind in longest else 0}
    return {"longest_win_streak": longest["WIN"], "longest_loss_streak": longest["LOSS"],
            "current_win_streak": current["length"] if current["kind"] == "WIN" else 0,
            "current_loss_streak": current["length"] if current["kind"] == "LOSS" else 0}


def data_status(trades: Iterable[Trade]) -> str:
    """The weakest status among the trades: a figure is only VALID if every trade behind it is."""
    worst = VALID
    for t in trades:
        for issue in t.issues:
            s = ISSUE_STATUS.get(issue, INCOMPLETE)
            if _STATUS_RANK[s] > _STATUS_RANK[worst]:
                worst = s
    return worst


# What each data quality issue does to the figures it touches.
ISSUE_STATUS = {
    "MISSING_INITIAL_RISK": INCOMPLETE,         # no R for this trade
    "NOT_TRACED_TO_APPROVAL": INCOMPLETE,       # a trade on the account AURUM did not send
    "PARTIAL_FILL_RISK_SCALED": ESTIMATED,      # initial risk scaled by the filled share of the approved volume
    "UNRESOLVED_EXECUTION": REQUIRES_RECONCILIATION,
    "OPEN_DISCREPANCY": REQUIRES_RECONCILIATION,
    "MISSING_CLOSE_PRICE": INCOMPLETE,
    "INCONSISTENT_PNL": INVALID,
}


def trade_statistics(trades: list[Trade]) -> dict[str, Any]:
    """The core trade metrics of ``trades`` (completed trades). See docs/MODULE_10_METRICS.md for every formula."""
    trades = sorted(trades, key=lambda t: t.close_time)
    n = len(trades)
    if n == 0:
        return {"completed_trades": 0, "data_status": VALID, "sample": sample_note(0),
                "reason": "No completed trades in the selection."}
    outs = [outcome(t) for t in trades]
    cash = [t.pnl for t in trades if t.pnl is not None]
    has_cash = len(cash) == n
    wins = [t for t, o in zip(trades, outs) if o == "WIN"]
    losses = [t for t, o in zip(trades, outs) if o == "LOSS"]
    be = n - len(wins) - len(losses)
    out: dict[str, Any] = {"completed_trades": n, "winning_trades": len(wins), "losing_trades": len(losses),
                           "breakeven_trades": be, "win_rate": _round(len(wins) / n * 100),
                           "loss_rate": _round(len(losses) / n * 100), "breakeven_rate": _round(be / n * 100)}
    if has_cash:
        gp = sum(t.pnl for t in wins)            # type: ignore[misc]
        gl = sum(t.pnl for t in losses)          # type: ignore[misc]  (negative)
        net = sum(cash)
        avg_win = gp / len(wins) if wins else None
        avg_loss = -gl / len(losses) if losses else None
        wr, lr = len(wins) / n, len(losses) / n
        out.update({
            "gross_profit": _round(gp), "gross_loss": _round(gl), "net_profit": _round(net),
            "average_win": _round(avg_win), "average_loss": _round(avg_loss),
            "largest_win": _round(max((t.pnl for t in wins), default=None)),      # type: ignore[type-var]
            "largest_loss": _round(min((t.pnl for t in losses), default=None)),   # type: ignore[type-var]
            # Gross profit / |gross loss|: undefined (None) without a losing trade, rather than infinity.
            "profit_factor": _round(gp / -gl) if gl < 0 else None,
            "profit_factor_note": None if gl < 0 else ("No losing trade: profit factor is undefined." if gp > 0 else
                                                       "No profit and no loss: profit factor is undefined."),
            # (win rate x average win) - (loss rate x average loss), rates as decimals; a missing average counts 0.
            "expectancy": _round(wr * (avg_win or 0.0) - lr * (avg_loss or 0.0)),
            "average_return_per_trade": _round(net / n),
        })
    else:
        out["cash_note"] = "These outcomes carry results in R only (backtest or simulation): no account-currency figures."
    rs = [t.r for t in trades if t.r is not None]
    out.update({"r_coverage": _round(len(rs) / n * 100), "trades_with_r": len(rs)})
    if rs:
        win_r = [t.r for t, o in zip(trades, outs) if o == "WIN" and t.r is not None]
        loss_r = [t.r for t, o in zip(trades, outs) if o == "LOSS" and t.r is not None]
        out.update({"net_r": _round(sum(rs)), "expectancy_r": _round(sum(rs) / len(rs), 3),
                    "average_r": _round(sum(rs) / len(rs), 3),
                    # realised reward-to-risk: average winning R over the average |losing R|
                    "realised_rr": _round((sum(win_r) / len(win_r)) / (-sum(loss_r) / len(loss_r)))
                    if win_r and loss_r and sum(loss_r) < 0 else None,
                    "r_std": _round(_std(rs), 3)})
    else:
        out.update({"net_r": None, "expectancy_r": None, "average_r": None, "realised_rr": None,
                    "r_note": "No trade has a known initial risk, so no R figure can be calculated."})
    planned = [t.planned_rr for t in trades if t.planned_rr is not None]
    out["average_planned_rr"] = _round(sum(planned) / len(planned)) if planned else None
    durations = [t.duration_hours for t in trades]
    out["average_duration_hours"] = _round(sum(durations) / n)
    out["median_duration_hours"] = _round(percentile(durations, 50))
    mfe = [t.mfe_r for t in trades if t.mfe_r is not None]
    mae = [t.mae_r for t in trades if t.mae_r is not None]
    out["average_mfe_r"] = _round(sum(mfe) / len(mfe), 3) if mfe else None
    out["average_mae_r"] = _round(sum(mae) / len(mae), 3) if mae else None
    out.update(streaks(outs))
    out["data_status"] = data_status(trades)
    out["sample"] = sample_note(n)
    return out


def sample_note(n: int) -> dict[str, Any]:
    return {"size": n, "minimum": MIN_SAMPLE, "sufficient": n >= MIN_SAMPLE,
            "note": None if n >= MIN_SAMPLE else f"{n} completed trade(s): below {MIN_SAMPLE}, these figures say little "
                                                   "about future results."}


def _std(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    m = sum(values) / len(values)
    return math.sqrt(sum((v - m) ** 2 for v in values) / (len(values) - 1))


def percentile(values: list[float], q: float) -> float | None:
    """Linear-interpolation percentile (the same as numpy's default)."""
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * q / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] if lo == hi else s[lo] + (s[hi] - s[lo]) * (k - lo)


# ---------------------------------------------------------------------------------------------------------- drawdown
def drawdown(points: list[tuple[datetime, float]]) -> dict[str, Any]:
    """Peak-to-trough analysis of a value series (equity or balance), in time order.

    drawdown(t) = (value(t) - running peak) / running peak x 100, negative or zero. An episode starts when the value
    drops below its peak and ends when it regains that peak (recovery). Durations are in hours."""
    if len(points) < 2:
        return {"points": len(points), "max_drawdown_pct": None, "max_drawdown_abs": None, "current_drawdown_pct": None,
                "reason": "At least two values are needed."}
    pts = sorted(points, key=lambda p: p[0])
    peak_v, peak_t = pts[0][1], pts[0][0]
    episodes: list[dict[str, Any]] = []
    ep: dict[str, Any] | None = None
    series: list[dict[str, Any]] = []
    for t, v in pts:
        if v >= peak_v:
            if ep is not None:
                ep["recovered_at"] = t
                episodes.append(ep)
                ep = None
            peak_v, peak_t = v, t
            series.append({"time": t, "drawdown_pct": 0.0})
            continue
        pct = (v - peak_v) / peak_v * 100 if peak_v > 0 else None
        if ep is None:
            ep = {"peak_at": peak_t, "peak": peak_v, "trough_at": t, "trough": v, "recovered_at": None}
        if v < ep["trough"]:
            ep["trough"], ep["trough_at"] = v, t
        series.append({"time": t, "drawdown_pct": _round(pct, 4)})
    if ep is not None:
        episodes.append(ep)
    last_t, last_v = pts[-1]
    for e in episodes:
        e["depth_pct"] = (e["trough"] - e["peak"]) / e["peak"] * 100 if e["peak"] > 0 else None
        e["depth_abs"] = e["trough"] - e["peak"]
        e["duration_hours"] = ((e["recovered_at"] or last_t) - e["peak_at"]).total_seconds() / 3600
        e["recovery_hours"] = ((e["recovered_at"] - e["trough_at"]).total_seconds() / 3600) if e["recovered_at"] else None
    worst = min(episodes, key=lambda e: e["depth_pct"] if e["depth_pct"] is not None else 0.0, default=None)
    current = episodes[-1] if episodes and episodes[-1]["recovered_at"] is None else None
    depths = [e["depth_pct"] for e in episodes if e["depth_pct"] is not None]
    recoveries = [e["recovery_hours"] for e in episodes if e["recovery_hours"] is not None]
    return {
        "points": len(pts),
        "max_drawdown_pct": _round(worst["depth_pct"]) if worst else 0.0,
        "max_drawdown_abs": _round(worst["depth_abs"]) if worst else 0.0,
        "max_drawdown_peak_at": worst["peak_at"] if worst else None,
        "max_drawdown_trough_at": worst["trough_at"] if worst else None,
        "max_drawdown_recovered_at": worst["recovered_at"] if worst else None,
        "current_drawdown_pct": _round((last_v - peak_v) / peak_v * 100) if peak_v > 0 else None,
        "current_drawdown_abs": _round(last_v - peak_v),
        "current_drawdown_hours": _round(current["duration_hours"], 1) if current else 0.0,
        "average_drawdown_pct": _round(sum(depths) / len(depths)) if depths else 0.0,
        "longest_drawdown_hours": _round(max((e["duration_hours"] for e in episodes), default=0.0), 1),
        "average_recovery_hours": _round(sum(recoveries) / len(recoveries), 1) if recoveries else None,
        "episodes": len(episodes),
        "series": series,
    }


# ---------------------------------------------------------------------------------------------------------- returns
def daily_returns(values_by_day: dict[date, float]) -> list[tuple[date, float]]:
    """Simple returns between consecutive day-end values: r_d = V_d / V_(d-1) - 1. Days with a non-positive base are
    skipped (an unfunded account has no return)."""
    days = sorted(values_by_day)
    out = []
    for a, b in zip(days, days[1:]):
        base = values_by_day[a]
        if base > 0:
            out.append((b, values_by_day[b] / base - 1))
    return out


def return_statistics(returns: list[float], max_drawdown_pct: float | None = None) -> dict[str, Any]:
    """Sharpe, Sortino, volatility and Calmar from DAILY returns (risk-free rate 0, annualised with sqrt(252) and
    252 trading days). Below ``MIN_RETURN_DAYS`` returns nothing is annualised: a Sharpe ratio from a few irregular trades
    is not meaningful."""
    n = len(returns)
    out: dict[str, Any] = {"observations": n, "frequency": "daily", "annualisation": f"sqrt({TRADING_DAYS})",
                           "minimum_observations": MIN_RETURN_DAYS}
    if n < 2:
        return {**out, "sharpe": None, "sortino": None, "volatility_pct": None, "calmar": None,
                "reason": f"{n} daily return(s): not enough to measure variability."}
    mean, sd = sum(returns) / n, _std(returns) or 0.0
    out["mean_daily_return_pct"] = _round(mean * 100, 4)
    out["daily_std_pct"] = _round(sd * 100, 4)
    out["volatility_pct"] = _round(sd * math.sqrt(TRADING_DAYS) * 100)
    if n < MIN_RETURN_DAYS:
        return {**out, "sharpe": None, "sortino": None, "calmar": None,
                "reason": f"{n} daily returns: Sharpe and Sortino need at least {MIN_RETURN_DAYS}."}
    downside = math.sqrt(sum(min(r, 0.0) ** 2 for r in returns) / n)
    out["sharpe"] = _round(mean / sd * math.sqrt(TRADING_DAYS)) if sd > 0 else None
    out["sortino"] = _round(mean / downside * math.sqrt(TRADING_DAYS)) if downside > 0 else None
    if n >= MIN_CALMAR_DAYS and max_drawdown_pct:
        compounded = math.prod(1 + r for r in returns)
        annual = compounded ** (TRADING_DAYS / n) - 1
        out["annualised_return_pct"] = _round(annual * 100)
        out["calmar"] = _round(annual * 100 / abs(max_drawdown_pct))
    else:
        out["calmar"] = None
    return out


# ---------------------------------------------------------------------------------------------------------- grouping
def group_statistics(trades: list[Trade], key: Callable[[Trade], str | None], label: str = "group") -> list[dict[str, Any]]:
    """Core statistics per bucket. A missing classification is 'Unclassified', never guessed."""
    buckets: dict[str, list[Trade]] = defaultdict(list)
    for t in trades:
        buckets[key(t) or "Unclassified"].append(t)
    rows = []
    for name, ts in buckets.items():
        st = trade_statistics(ts)
        eq = _cum_drawdown(ts)
        rows.append({label: name, "trades": st["completed_trades"], "win_rate": st.get("win_rate"),
                     "net_profit": st.get("net_profit"), "net_r": st.get("net_r"), "profit_factor": st.get("profit_factor"),
                     "expectancy": st.get("expectancy"), "expectancy_r": st.get("expectancy_r"),
                     "average_r": st.get("average_r"), "average_duration_hours": st.get("average_duration_hours"),
                     "max_drawdown_r": eq, "average_slippage_points": _avg([t.slippage_points for t in ts]),
                     "data_status": st["data_status"], "sample_sufficient": st["sample"]["sufficient"]})
    return sorted(rows, key=lambda r: (-(r["trades"] or 0), str(r[label])))


def _avg(values: list[float | None]) -> float | None:
    v = [x for x in values if x is not None]
    return _round(sum(v) / len(v), 2) if v else None


def _cum_drawdown(trades: list[Trade]) -> float | None:
    """Largest fall of the cumulative-R curve (in R) within a bucket; None without R."""
    rs = [t.r for t in sorted(trades, key=lambda t: t.close_time) if t.r is not None]
    if not rs:
        return None
    level = peak = worst = 0.0
    for r in rs:
        level += r
        peak = max(peak, level)
        worst = min(worst, level - peak)
    return _round(worst, 3)


def cumulative_r(trades: list[Trade]) -> list[dict[str, Any]]:
    level, out = 0.0, []
    for t in sorted(trades, key=lambda t: t.close_time):
        if t.r is None:
            continue
        level += t.r
        out.append({"time": t.close_time, "cumulative_r": _round(level, 3), "trade_id": t.trade_id})
    return out


def realised_curve(trades: list[Trade], start: float = 0.0) -> list[dict[str, Any]]:
    level, out = start, []
    for t in sorted(trades, key=lambda t: t.close_time):
        if t.pnl is None:
            continue
        level += t.pnl
        out.append({"time": t.close_time, "value": _round(level), "trade_id": t.trade_id})
    return out


def r_distribution(trades: list[Trade], width: float = 0.5) -> list[dict[str, Any]]:
    """Histogram of net R in buckets of ``width`` (e.g. -1.0 .. -0.5)."""
    counts: dict[float, int] = defaultdict(int)
    for t in trades:
        if t.r is not None:
            counts[math.floor(t.r / width) * width] += 1
    return [{"from_r": _round(k, 2), "to_r": _round(k + width, 2), "trades": v} for k, v in sorted(counts.items())]
