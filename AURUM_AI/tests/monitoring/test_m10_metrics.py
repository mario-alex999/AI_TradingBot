"""Module 10 calculation engine: every formula against hand-worked numbers, and every edge case that must give N/A
instead of an invented value."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from aurum.monitoring import metrics as M

T0 = datetime(2026, 11, 2, 8, tzinfo=timezone.utc)


def tr(pnl=None, r=None, risk=None, i=0, hours=1.0, **kw):
    opened = T0 + timedelta(hours=i * 2)
    return M.Trade(trade_id=f"t{i}", symbol=kw.pop("symbol", "EURUSD"), direction=kw.pop("direction", "BUY"),
                   open_time=opened, close_time=opened + timedelta(hours=hours), pnl=pnl, r=r, initial_risk=risk, **kw)


def seq(pnls, risk=100.0):
    return [tr(p, p / risk if risk else None, risk, i) for i, p in enumerate(pnls)]


def test_zero_trades_is_not_an_invented_result():
    st = M.trade_statistics([])
    assert st["completed_trades"] == 0 and "win_rate" not in st and st["sample"]["sufficient"] is False


def test_core_formulas_on_a_worked_example():
    # wins 200, 100 ; losses -100, -50 ; breakeven +2 (inside 0.05 R of a 100 risk)
    st = M.trade_statistics(seq([200, -100, 100, 2, -50]))
    assert (st["winning_trades"], st["losing_trades"], st["breakeven_trades"]) == (2, 2, 1)
    assert st["win_rate"] == 40.0 and st["loss_rate"] == 40.0 and st["breakeven_rate"] == 20.0   # BE stays in the denominator
    assert st["gross_profit"] == 300 and st["gross_loss"] == -150 and st["net_profit"] == 152
    assert st["average_win"] == 150 and st["average_loss"] == 75                                 # BE left out of both
    assert st["profit_factor"] == 2.0
    assert st["expectancy"] == pytest.approx(0.4 * 150 - 0.4 * 75)                              # = 30
    assert st["net_r"] == 1.52 and st["expectancy_r"] == pytest.approx(0.304)
    assert st["largest_win"] == 200 and st["largest_loss"] == -100
    assert st["realised_rr"] == 2.0                                                              # 1.5 R / 0.75 R


def test_profit_factor_is_undefined_without_losses_and_without_profit():
    assert M.trade_statistics(seq([50, 80]))["profit_factor"] is None
    st = M.trade_statistics(seq([-50, -80]))
    assert st["profit_factor"] == 0.0 and st["average_win"] is None and st["win_rate"] == 0.0
    be = M.trade_statistics(seq([0.0, 1.0, -1.0]))
    assert be["breakeven_trades"] == 3 and be["profit_factor"] is None and be["expectancy"] == 0.0


def test_breakeven_band_without_known_risk_is_half_a_cent():
    assert M.outcome(tr(0.004)) == "BREAKEVEN" and M.outcome(tr(0.01)) == "WIN" and M.outcome(tr(-0.01)) == "LOSS"


def test_r_examples_from_the_specification():
    # risk 100: +200 -> +2R ; -100 -> -1R ; -50 -> -0.5R
    st = M.trade_statistics(seq([200, -100, -50]))
    assert st["net_r"] == 0.5 and st["average_r"] == pytest.approx(0.1667, abs=1e-3)


def test_missing_initial_risk_gives_no_r_and_marks_the_figures_incomplete():
    ts = [tr(50, None, None, 0, issues=("MISSING_INITIAL_RISK",)), tr(-20, -0.2, 100, 1)]
    st = M.trade_statistics(ts)
    assert st["trades_with_r"] == 1 and st["r_coverage"] == 50.0 and st["data_status"] == "INCOMPLETE"
    none = M.trade_statistics([tr(50, None, None, 0, issues=("MISSING_INITIAL_RISK",))])
    assert none["net_r"] is None and "r_note" in none


def test_streaks_and_breakeven_ending_a_streak():
    s = M.streaks(["WIN", "WIN", "LOSS", "LOSS", "LOSS", "BREAKEVEN", "LOSS"])
    assert s["longest_win_streak"] == 2 and s["longest_loss_streak"] == 3 and s["current_loss_streak"] == 1
    assert M.streaks(["LOSS", "WIN", "WIN"])["current_win_streak"] == 2


def test_durations_and_r_only_sources():
    ts = [tr(None, 1.5, None, 0, hours=2), tr(None, -1.0, None, 1, hours=4)]
    st = M.trade_statistics(ts)
    assert "net_profit" not in st and st["net_r"] == 0.5 and st["average_duration_hours"] == 3.0


def test_drawdown_from_peak_with_recovery():
    t = [T0 + timedelta(hours=h) for h in range(6)]
    dd = M.drawdown(list(zip(t, [100.0, 120.0, 90.0, 110.0, 125.0, 115.0])))
    assert dd["max_drawdown_pct"] == -25.0 and dd["max_drawdown_abs"] == -30.0        # 120 -> 90
    assert dd["max_drawdown_recovered_at"] == t[4] and dd["episodes"] == 2
    assert dd["current_drawdown_pct"] == pytest.approx(-8.0)                           # 125 -> 115
    assert dd["longest_drawdown_hours"] == 3.0                                         # 120 at t1 regained at t4


def test_drawdown_needs_two_points_and_a_rising_series_has_none():
    assert M.drawdown([(T0, 1.0)])["max_drawdown_pct"] is None
    up = M.drawdown([(T0 + timedelta(hours=i), 100.0 + i) for i in range(5)])
    assert up["max_drawdown_pct"] == 0.0 and up["episodes"] == 0


def test_sharpe_and_sortino_need_twenty_daily_returns():
    few = M.return_statistics([0.01, -0.005, 0.002])
    assert few["sharpe"] is None and few["sortino"] is None and "20" in few["reason"]
    rets = [0.01, -0.005] * 15
    st = M.return_statistics(rets)
    mean = sum(rets) / len(rets)
    sd = (sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)) ** 0.5
    assert st["sharpe"] == pytest.approx(round(mean / sd * 252 ** 0.5, 2))
    assert st["sortino"] is not None and st["calmar"] is None                          # Calmar needs 60 days


def test_daily_returns_skip_an_unfunded_base():
    from datetime import date
    out = M.daily_returns({date(2026, 1, 1): 0.0, date(2026, 1, 2): 100.0, date(2026, 1, 3): 110.0})
    assert out == [(date(2026, 1, 3), pytest.approx(0.1))]


def test_grouping_keeps_unclassified_and_never_guesses():
    ts = [tr(10, 0.1, 100, 0, grade="A"), tr(-10, -0.1, 100, 1, grade=None), tr(30, 0.3, 100, 2, grade="A")]
    rows = {r["name"]: r for r in M.group_statistics(ts, lambda t: t.grade, "name")}
    assert rows["A"]["trades"] == 2 and rows["Unclassified"]["trades"] == 1 and rows["A"]["sample_sufficient"] is False


def test_percentile_and_distribution():
    assert M.percentile([1, 2, 3, 4], 50) == 2.5 and M.percentile([], 95) is None
    dist = {(d["from_r"], d["trades"]) for d in M.r_distribution(seq([200, -100, -50, 20]))}
    assert dist == {(2.0, 1), (-1.0, 1), (-0.5, 1), (0.0, 1)}


def test_status_is_the_weakest_of_the_trades():
    assert M.data_status([tr(1, issues=("PARTIAL_FILL_RISK_SCALED",))]) == "ESTIMATED"
    assert M.data_status([tr(1, issues=("OPEN_DISCREPANCY",)), tr(1)]) == "REQUIRES_RECONCILIATION"
    assert M.data_status([tr(1, issues=("INCONSISTENT_PNL",))]) == "INVALID"


def test_large_history_is_fast():
    import time
    ts = [tr((i % 7) - 3.0, ((i % 7) - 3.0) / 10, 10.0, i) for i in range(20_000)]
    t = time.perf_counter()
    st = M.trade_statistics(ts)
    M.group_statistics(ts, lambda x: x.symbol)
    assert st["completed_trades"] == 20_000 and time.perf_counter() - t < 5
