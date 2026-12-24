"""Module 10 data ingestion and Engine A on the real Module 07 / Module 09 records: lifecycle tracing, broker-confirmed
results, R from the approved risk, environments kept apart, data quality, and that nothing in another module changes."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select

from aurum.database.connection import session_scope
from aurum.monitoring.analytics import Filters

DAY = timedelta(days=1)


def stages(ai):
    return {s["stage"]: s["ideas"] for s in ai["funnel"]["stages"]}


def test_a_traced_trade_uses_the_broker_result_and_the_approved_risk(w):
    w.snapshot(1000, 1000)
    req = w.traded(30.0)
    risk = w.risk_amount(req["approval_id"])
    p = w.svc().analytics.performance(Filters())
    st = p["statistics"]
    assert st["completed_trades"] == 1 and st["net_profit"] == 30.0
    assert st["net_r"] == round(30.0 / risk, 2) and st["data_status"] == "VALID"
    t = w.svc().analytics.trade_list(Filters())["items"][0]
    assert t["origin"] == "aurum" and t["strategy"] == "trend_pullback" and t["timeframe"] == "H1" and t["account"] == "•001"


def test_ideas_that_never_became_trades_are_never_counted_as_trades(w):
    w.snapshot(1000, 1000)
    w.traded(-20.0, n=1)
    aid = w.x.h.ingest(2)["approval_id"]                          # waiting for a person
    v = w.x.h.view(aid)
    rej = w.x.h.ingest(3)["approval_id"]
    w.x.h.svc.reject(rej, w.x.h.users["tom"], {"client_request_id": "r", "request_version": w.x.h.view(rej)["version"],
                                               "reason_code": "trader_discretion"})
    w.x.approved(n=4)                                              # approved; its limit order rests, never fills
    w.x.svc.run_once()
    w.x.h.risk.decision = "BLOCK"
    w.x.h.ingest(5)
    svc = w.svc()
    assert svc.analytics.performance(Filters())["statistics"]["completed_trades"] == 1
    ai = svc.analytics.ai(Filters())
    s = stages(ai)
    assert s["COMPLETED"] == 1 and s["AWAITING_APPROVAL"] == 1 and s["REJECTED_BY_PERSON"] == 1
    assert s["ORDER_RESTING"] == 1 and s["RISK_BLOCKED"] == 1 and ai["funnel"]["ideas"] == 5
    c = ai["funnel"]["conversion"]
    assert c["approval_to_execution_rate"] == 50.0 and c["execution_to_completion_rate"] == 100.0
    assert v["risk_assessment_id"]                                # each hop keeps its own identifier
    row = [r for r in ai["recent"] if r["stage"] == "COMPLETED"][0]
    assert row["approval_id"] and row["execution_request_id"] and row["position_id"] and row["risk_assessment_id"]
    assert row["approval_id"] != row["execution_request_id"] or row["execution_request_id"]


def test_an_open_position_is_not_a_completed_trade(w):
    w.snapshot(1000, 1000)
    aid = w.x.approved()
    w.x.place_and_fill()
    pid = int(w.x.only()["position_id"])
    w.position(pid, None, opened=w.clock() - timedelta(hours=1), closed=None)
    svc = w.svc()
    assert svc.analytics.performance(Filters())["statistics"]["completed_trades"] == 0
    assert stages(svc.analytics.ai(Filters()))["POSITION_OPEN"] == 1
    pos = svc.analytics.portfolio()["open_positions"]
    assert len(pos) == 1 and pos[0]["origin"] == "aurum"
    assert svc.analytics.portfolio()["aggregate_open_risk"]["total"] == w.risk_amount(aid)


def test_a_trade_aurum_did_not_send_has_no_r_and_is_flagged(w):
    w.snapshot(1000, 1000)
    w.position(777, 15.0, opened=w.clock() - timedelta(hours=5), closed=w.clock() - timedelta(hours=4))
    p = w.svc().analytics.performance(Filters())
    assert p["statistics"]["net_r"] is None and p["statistics"]["net_profit"] == 15.0
    assert p["data_quality"]["status"] == "INCOMPLETE"
    assert {i["code"] for i in p["data_quality"]["issues"]} == {"NOT_TRACED_TO_APPROVAL", "MISSING_INITIAL_RISK"}
    only_aurum = w.svc().analytics.performance(Filters(origin="aurum"))
    assert only_aurum["statistics"]["completed_trades"] == 0


def test_a_partial_fill_scales_the_initial_risk_and_is_an_estimate(w):
    w.snapshot(1000, 1000)
    from aurum.execution.db_models import ExecutionRequest
    req = w.traded(10.0)
    risk = w.risk_amount(req["approval_id"])
    with session_scope(w.engine) as s:
        x = s.get(ExecutionRequest, req["execution_request_id"])
        x.executed_volume = x.executed_volume / 2
    t = w.svc().analytics.trade_list(Filters())["items"][0]
    assert t["initial_risk"] == risk / 2 and t["r"] == 10.0 / (risk / 2) and "PARTIAL_FILL_RISK_SCALED" in t["issues"]
    assert w.svc().analytics.performance(Filters())["statistics"]["data_status"] == "ESTIMATED"


def test_a_stored_result_that_disagrees_with_its_deals_is_invalid(w):
    w.snapshot(1000, 1000)
    w.position(901, 50.0, opened=w.clock() - timedelta(hours=3), closed=w.clock() - timedelta(hours=2), with_deals=False)
    w.deal(901, 0.0, w.clock() - timedelta(hours=3), kind=0, entry=0)
    w.deal(901, 45.0, w.clock() - timedelta(hours=2))
    p = w.svc().analytics.performance(Filters())
    assert p["data_quality"]["status"] == "INVALID" and p["data_quality"]["findings"][0]["code"] == "INCONSISTENT_PNL"


def test_demo_and_live_are_never_mixed_and_currencies_never_added(w):
    w.snapshot(1000, 1000, login=1001)
    w.snapshot(5000, 5000, login=2002, mode="REAL")
    w.snapshot(800, 800, login=3003, currency="EUR")
    w.position(11, 10.0, opened=w.clock() - 3 * DAY, closed=w.clock() - 2 * DAY, login=1001)
    w.position(22, 99.0, opened=w.clock() - 3 * DAY, closed=w.clock() - 2 * DAY, login=2002)
    w.position(33, 7.0, opened=w.clock() - 3 * DAY, closed=w.clock() - 2 * DAY, login=3003)
    a = w.svc().analytics
    demo = a.performance(Filters(environment="DEMO", account="all"))
    live = a.performance(Filters(environment="LIVE", account="all"))
    assert demo["statistics"]["completed_trades"] == 2 and live["statistics"]["completed_trades"] == 1
    assert "net_profit" not in demo["statistics"] and any("not added across currencies" in n for n in demo["notes"])
    assert live["statistics"]["net_profit"] == 99.0
    one = a.performance(Filters(environment="DEMO", account="1001"))
    assert one["statistics"]["net_profit"] == 10.0


def test_equity_curve_drawdown_and_cash_flows_from_snapshots(w):
    now = w.clock()
    for d, eq in ((5, 1000.0), (4, 1100.0), (3, 990.0), (2, 1600.0), (1, 1650.0)):
        w.snapshot(eq, eq, at=now - d * DAY)
    w.cash(500.0, now - 2 * DAY - timedelta(hours=1))               # a deposit, not performance
    e = w.svc().analytics.performance(Filters())["equity"]
    assert e["points"] == 5 and e["deposits_withdrawals"] == 500.0
    assert e["net_change_excluding_cash_flows"] == 150.0               # 1650 - 1000 - 500
    assert e["drawdown"]["max_drawdown_pct"] == -10.0                   # 1100 -> 990
    assert e["returns"]["observations"] == 4 and e["returns"]["sharpe"] is None


def test_attribution_by_session_weekday_and_unknown_grade(w):
    w.snapshot(1000, 1000)
    w.traded(12.0, hours_ago=30, n=1)
    w.traded(-6.0, hours_ago=3, n=2)
    a = w.svc().analytics
    grades = a.attribution(Filters(), "grade")["items"]
    assert [g["name"] for g in grades] == ["Unclassified"]             # Module 05 supplied no grade: not invented
    weekday = {r["name"] for r in a.attribution(Filters(), "weekday")["items"]}
    assert weekday <= {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"}
    assert {r["name"] for r in a.attribution(Filters(), "direction")["items"]} == {"BUY"}
    import pytest
    from aurum.monitoring.analytics import AnalyticsError
    with pytest.raises(AnalyticsError):
        a.attribution(Filters(), "colour")


def test_backtest_and_simulation_are_separate_environments(w):
    w.snapshot(1000, 1000)
    from aurum.decision.db_models import BacktestRun, BacktestTrade
    now = w.clock()
    with session_scope(w.engine) as s:
        s.add(BacktestRun(run_uid="bt1", config_fingerprint="x", symbols=["EURUSD"], period_start=now - 30 * DAY,
                          period_end=now, metrics={}))
        s.flush()
        for i, (res, r) in enumerate((("tp", 2.0), ("sl", -1.0), ("ambiguous", 0.0))):
            s.add(BacktestTrade(run_uid="bt1", symbol="EURUSD", template="ob_retest", timeframe="H1", direction="long",
                                as_of=now - (10 - i) * DAY, session="london", confidence=60, result=res, r_multiple=r,
                                resolved_at=now - (9 - i) * DAY))
    w.traded(10.0)
    a = w.svc().analytics
    bt = a.performance(Filters(environment="BACKTEST"))["statistics"]
    assert bt["completed_trades"] == 2 and bt["net_r"] == 1.0 and "net_profit" not in bt      # ambiguous left out
    cmp = {c["environment"]: c for c in a.comparison(Filters())["items"]}
    assert cmp["BACKTEST"]["trades"] == 2 and cmp["DEMO"]["trades"] == 1 and cmp["LIVE"]["trades"] == 0


def test_module10_reads_and_changes_nothing_in_other_modules(w):
    from aurum.account.db_models import TradeRecord
    from aurum.approvals.db_models import ApprovalRequest, TradeIdea
    from aurum.execution.db_models import ExecutionAttempt, ExecutionRequest
    w.traded(5.0)
    w.snapshot(1000, 1000)
    tables = (TradeRecord, ApprovalRequest, TradeIdea, ExecutionRequest, ExecutionAttempt)

    def snap():
        with session_scope(w.engine) as s:
            return {t.__tablename__: s.execute(select(func.count()).select_from(t)).scalar_one() for t in tables}, \
                [(r.execution_request_id, r.status, r.version) for r in s.execute(select(ExecutionRequest)).scalars()]
    before = snap()
    broker_calls = len(w.x.broker.sent)
    svc = w.svc()
    svc.run_once()
    svc.analytics.performance(Filters())
    svc.analytics.ai(Filters())
    svc.execution.overview()
    svc.reports.generate("tom", {"kind": "custom"})
    assert snap() == before and len(w.x.broker.sent) == broker_calls
