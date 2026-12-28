"""Module 10 Engine B: functional module health, the alert lifecycle (dedup, cooldown, auto-resolve, escalation,
notification failures, automatic incidents) and incident management. Alerts only report; they never trade."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from aurum.database.connection import session_scope
from aurum.monitoring.alerts import AlertEngine, Finding, MonitoringError
from aurum.monitoring.operations import market_open, market_opened_at


def comp(health, cid):
    return [c for c in health["items"] if c["component"] == cid][0]


def tick(w, at):
    from aurum.database.models import Instrument, MarketTick
    with session_scope(w.engine) as s:
        inst = s.execute(select(Instrument).where(Instrument.symbol == "XAUUSD")).scalar()
        if inst is None:
            inst = Instrument(symbol="XAUUSD", broker_symbol="XAUUSD", asset_class="metal")
            s.add(inst)
            s.flush()
        s.add(MarketTick(instrument_id=inst.id, ts_utc=at, bid=2000.0, ask=2000.3, broker_symbol="XAUUSD",
                         mt5_time_msc=int(at.timestamp() * 1000)))


def f(rule="drawdown", subject="1001", sev="HIGH", detail="x"):
    return Finding(rule, subject, "trading", sev, f"{rule} alert", detail, "module_10")


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Boom:
    def send(self, *_a, **_k):
        raise RuntimeError("telegram is down")


class Box:
    def __init__(self):
        self.sent = []

    def send(self, _to, subject, body):
        self.sent.append((subject, body))


# ------------------------------------------------------------------------------------------------ module health
def test_market_hours():
    assert market_open(datetime(2026, 11, 4, 12, tzinfo=timezone.utc))          # Wednesday
    assert not market_open(datetime(2026, 11, 7, 12, tzinfo=timezone.utc))      # Saturday


def test_market_holidays_close_the_market_like_a_weekend():
    t = lambda d, h, m=0: datetime(2026, 12, d, h, m, tzinfo=timezone.utc)     # noqa: E731
    assert market_open(t(24, 21, 59))                                           # Christmas Eve session
    assert not market_open(t(24, 22, 0))                                        # Christmas Day session starts
    assert not market_open(t(25, 8, 24))                                        # the false alarm of 2026-12-25
    assert not market_open(t(25, 22, 0))                                        # Friday 22:00: the weekend follows
    assert not market_open(datetime(2027, 1, 1, 9, tzinfo=timezone.utc))       # New Year's Day
    assert market_open(t(25, 8), holidays=())                                   # holidays switched off
    thanksgiving = ("2026-11-26",)                                              # a one-year date, a Thursday
    assert not market_open(datetime(2026, 11, 26, 15, tzinfo=timezone.utc), holidays=thanksgiving)
    assert market_open(datetime(2026, 11, 26, 22, 0, tzinfo=timezone.utc), holidays=thanksgiving)   # reopens at 22:00


def test_no_stale_price_alarm_on_christmas_and_configurable(w):
    w.x.h.clock.t = datetime(2026, 12, 25, 8, 24, tzinfo=timezone.utc)
    tick(w, datetime(2026, 12, 24, 22, 15, tzinfo=timezone.utc))               # last price before the holiday close
    m = w.svc().ops.modules()
    assert comp(m, "module_01")["status"] == "HEALTHY" and m["market_open"] is False
    w.settings.monitoring_market_holidays = "01-01"                              # Christmas no longer a holiday
    assert comp(w.svc().ops.modules(), "module_01")["status"] == "UNAVAILABLE"


def test_stale_prices_matter_only_while_the_market_is_open(w):
    now = w.clock()
    tick(w, now - timedelta(minutes=3))
    assert comp(w.svc().ops.modules(), "module_01")["status"] == "HEALTHY"
    w.x.h.clock.advance(minutes=30)
    assert comp(w.svc().ops.modules(), "module_01")["status"] == "DEGRADED"
    w.x.h.clock.advance(hours=2)
    m = w.svc().ops.modules()
    assert comp(m, "module_01")["status"] == "UNAVAILABLE"
    assert "module_01" in comp(m, "module_03")["upstream_unavailable"] and m["overall"] == "UNAVAILABLE"
    w.x.h.clock.advance(days=3)                                                   # Saturday: closed, not judged
    assert comp(w.svc().ops.modules(), "module_01")["status"] == "HEALTHY"


def test_market_reopening_time():
    t = lambda d, h, m=0: datetime(2026, 12, d, h, m, tzinfo=timezone.utc)     # noqa: E731
    assert market_opened_at(t(27, 21, 59)) is None                              # Sunday before the open
    assert market_opened_at(t(27, 22, 0)) == t(27, 22)                        # the Sunday open after Christmas
    assert market_opened_at(t(30, 12)) == t(27, 22)                             # Wednesday: still the same week
    assert market_opened_at(t(21, 12)) == t(20, 22)                             # an ordinary Monday
    thanksgiving = ("2026-11-26",)
    reopen = datetime(2026, 11, 26, 22, tzinfo=timezone.utc)
    assert market_opened_at(datetime(2026, 11, 27, 9, tzinfo=timezone.utc), holidays=thanksgiving) == reopen


def test_no_false_alarm_when_the_market_reopens(w):
    """2026-12-27 22:00 UTC: modules 01, 03 and 05 became UNAVAILABLE seconds after the reopening because their last data
    was from before Christmas. Within the grace period nothing is judged; afterwards idleness counts from the reopening."""
    clock = w.x.h.clock
    tick(w, datetime(2026, 12, 24, 21, 55, tzinfo=timezone.utc))               # last price before the holiday close
    clock.t = datetime(2026, 12, 27, 22, 0, 9, tzinfo=timezone.utc)
    ops = w.svc().ops
    m = ops.modules()
    assert m["market_open"] is True
    assert comp(m, "module_01")["status"] == "HEALTHY" and "reopened 0 min ago" in comp(m, "module_01")["detail"]
    last = datetime(2026, 12, 25, 0, 5, tzinfo=timezone.utc)                    # Module 05's last run before the close
    judge = lambda: ops._judge_runs("module_05", "decision run", last, 0, 0, last, clock(), 1)   # noqa: E731
    assert judge()["status"] == "HEALTHY"
    assert not [x for x in m["items"] if x["status"] == "UNAVAILABLE"]
    clock.t = datetime(2026, 12, 27, 22, 40, tzinfo=timezone.utc)               # grace over, 40 min without prices
    assert comp(ops.modules(), "module_01")["status"] == "DEGRADED"
    assert judge()["status"] == "HEALTHY"                                       # 40 min idle is within 1 h
    clock.t = datetime(2026, 12, 27, 23, 1, tzinfo=timezone.utc)                # still nothing an hour after the open
    assert comp(ops.modules(), "module_01")["status"] == "UNAVAILABLE"          # a real outage is still reported
    assert judge()["status"] == "DEGRADED"
    clock.t = datetime(2026, 12, 28, 1, 1, tzinfo=timezone.utc)
    assert judge()["status"] == "UNAVAILABLE"
    tick(w, datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc))
    assert comp(ops.modules(), "module_01")["status"] == "HEALTHY"              # fresh data: back to normal judging


def _decision_run_with_reviews(w, at, reasons):
    import uuid

    from aurum.decision.db_models import CandidateAiReview, DecisionRun, TradeCandidate
    with session_scope(w.engine) as s:
        s.add(DecisionRun(run_uid=str(uuid.uuid4()), symbol="EURUSD", as_of=at, mode="live", engine_version="1",
                          config_fingerprint="f", status="no_setup", duration_ms=50, created_at=at))
        for reason in reasons:
            uid = str(uuid.uuid4())
            s.add(TradeCandidate(candidate_uid=uid, idempotent_key=uuid.uuid4().hex, symbol="EURUSD", timeframe="H1",
                                 template="fair_value_gap_retracement", direction="long", as_of=at, entry_low=1.1,
                                 entry_high=1.101, stop_loss=1.095, take_profit=1.11, risk_reward=2.0,
                                 deterministic_score=70.0, confidence=70.0, grade="B", status="active",
                                 expires_at=at + timedelta(hours=4), invalidation="x", market_condition="trend",
                                 first_seen_run="r1", last_seen_run="r1", input_hash="h"))
            s.flush()
            s.add(CandidateAiReview(candidate_uid=uid, input_hash="h", prompt_version="v1", status="unavailable",
                                    reason=reason, api_called=False, cost_microusd=0, created_at=at))


def test_switched_off_ai_review_is_not_a_module_05_fault(w):
    """2026-12-28: alert 12 called Module 05 DEGRADED because every AI review was "unavailable", but the review is
    switched off (reason disabled) or not needed (below_min_grade). Those are not faults; real review failures still are."""
    clock = w.x.h.clock
    clock.t = datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)                 # Monday, market open
    _decision_run_with_reviews(w, clock.t - timedelta(minutes=5), ["disabled", "disabled", "below_min_grade"])
    ops = w.svc().ops
    m05 = ops._m05(clock())
    assert m05["status"] == "HEALTHY", m05["detail"]
    assert "switched off" in m05["detail"] and m05["ai_review_failures_24h"] == {}
    assert m05["ai_reviews_24h"] == {"unavailable": 3}
    _decision_run_with_reviews(w, clock.t - timedelta(minutes=4), ["no_api_key", "provider_error"])   # switched on, failing
    m05 = ops._m05(clock())
    assert m05["status"] == "DEGRADED"
    assert m05["ai_review_failures_24h"] == {"no_api_key": 1, "provider_error": 1}
    assert "Every AI review in 24 h failed (no_api_key 1, provider_error 1" in m05["detail"]


def test_reopen_grace_is_configurable(w):
    tick(w, datetime(2026, 12, 24, 21, 55, tzinfo=timezone.utc))
    w.x.h.clock.t = datetime(2026, 12, 27, 22, 20, tzinfo=timezone.utc)
    assert comp(w.svc().ops.modules(), "module_01")["status"] == "HEALTHY"
    w.settings.monitoring_reopen_grace_minutes = 0                              # no grace: 20 min stale -> degraded
    assert comp(w.svc().ops.modules(), "module_01")["status"] == "DEGRADED"


def test_execution_switched_off_is_maintenance_and_unresolved_needs_a_person(w):
    w.settings.execution_mode = "off"
    assert comp(w.svc().ops.modules(), "module_09")["status"] == "MAINTENANCE"
    w.settings.execution_mode = "demo"
    w.x.approved()
    w.x.broker.ambiguous = True
    w.x.svc.run_once()
    c = comp(w.svc().ops.modules(), "module_09")
    assert c["status"] == "DEGRADED" and c["unresolved"] == 1


def test_a_failing_check_is_unknown_not_a_crash(w, monkeypatch):
    from aurum.monitoring.operations import Operations
    monkeypatch.setattr(Operations, "_m05", lambda self, now: 1 / 0)
    assert comp(w.svc().ops.modules(), "module_05")["status"] == "UNKNOWN"


def test_run_once_records_health_and_the_endpoint_health(w):
    svc = w.svc()
    before = svc.health()
    assert before["status"] == "degraded" and "not running" in before["detail"]  # migrated, but never run yet
    out = svc.run_once()
    assert out["recorded"] == 12 and "trading_rules" not in out
    assert svc.health()["status"] in ("ok", "degraded")
    assert not svc.due(300)
    w.x.h.clock.advance(minutes=6)
    assert svc.due(300)
    assert len(svc.health_history(hours=1, component="database")) == 1


# ------------------------------------------------------------------------------------------------ alerts
def test_dedup_auto_resolve_and_cooldown_reopen(w):
    clk = Clock(w.clock())
    e = AlertEngine(w.engine, w.settings, clock=clk, channels={})
    assert e.apply([f()])["created"] == 1
    assert e.apply([f()])["repeated"] == 1
    items = e.alerts()["items"]
    assert len(items) == 1 and items[0]["occurrences"] == 2
    assert e.apply([], rules_evaluated=["loss_streak"])["resolved"] == 0         # its rule was not checked: kept open
    assert e.apply([], rules_evaluated=["drawdown"])["resolved"] == 1
    clk.t += timedelta(minutes=10)
    assert e.apply([f()])["reopened"] == 1                                       # back within the 30 min cooldown
    assert len(e.alerts()["items"]) == 1
    e.apply([], rules_evaluated=["drawdown"])
    clk.t += timedelta(hours=2)
    assert e.apply([f()])["created"] == 1                                        # after the cooldown: a new alert
    assert len(e.alerts()["items"]) == 2


def test_unacknowledged_alerts_escalate_once_and_notify(w):
    clk, box = Clock(w.clock()), Box()
    e = AlertEngine(w.engine, w.settings, clock=clk, channels={"telegram": box})
    e.apply([f(sev="MEDIUM")])
    assert box.sent == []                                                        # MEDIUM is below notify_min_severity
    clk.t += timedelta(minutes=61)
    e.apply([f(sev="MEDIUM")])
    a = e.alerts()["items"][0]
    assert a["severity"] == "HIGH" and a["escalated_at"] and len(box.sent) == 1
    assert "never trade" in box.sent[0][1]
    clk.t += timedelta(minutes=120)
    e.apply([f(sev="MEDIUM")])
    assert e.alerts()["items"][0]["severity"] == "HIGH"                          # once only


def test_acknowledged_alerts_do_not_escalate(w):
    clk = Clock(w.clock())
    e = AlertEngine(w.engine, w.settings, clock=clk, channels={})
    e.apply([f(sev="MEDIUM")])
    aid = e.alerts()["items"][0]["id"]
    e.acknowledge(aid, "tom", "looking")
    clk.t += timedelta(hours=3)
    e.apply([f(sev="MEDIUM")])
    a = e.alert(aid)
    assert a["severity"] == "MEDIUM" and a["status"] == "ACKNOWLEDGED"
    assert [ev["action"] for ev in a["events"]][:2] == ["created", "acknowledged"]


def test_a_failed_notification_is_recorded_and_not_retried(w):
    e = AlertEngine(w.engine, w.settings, clock=Clock(w.clock()), channels={"telegram": Boom()})
    out = e.apply([f(sev="HIGH")])
    assert out["notify_failed"] == 1
    e.apply([f(sev="HIGH")])                                                     # repeat: no new send attempt
    ev = [x["action"] for x in e.alert(e.alerts()["items"][0]["id"])["events"]]
    assert ev.count("notify_failed") == 1 and "notified" not in ev


def test_critical_alert_opens_one_incident_and_people_manage_it(w):
    e = AlertEngine(w.engine, w.settings, clock=Clock(w.clock()), channels={})
    e.apply([Finding("component_unavailable", "database", "operations", "CRITICAL", "Database is unavailable", "x",
                     "database"),
             Finding("component_unavailable", "module_09", "operations", "CRITICAL", "Execution unavailable", "y",
                     "module_09")])
    incs = e.incidents()["items"]
    assert len(incs) == 2 and all(i["detected_by"] == "auto" for i in incs)
    inc = [i for i in incs if i["category"] == "database"][0]
    with pytest.raises(MonitoringError):
        e.update_incident(inc["incident_id"], "tom", {"status": "CLOSED"})                    # must resolve first
    with pytest.raises(MonitoringError):
        e.update_incident(inc["incident_id"], "tom", {"status": "RESOLVED"})                  # notes required
    e.update_incident(inc["incident_id"], "tom", {"status": "INVESTIGATING", "note": "checking Supabase"})
    e.update_incident(inc["incident_id"], "tom", {"status": "RESOLVED", "root_cause": "provider_outage",
                                                  "resolution_notes": "Supabase restarted"})
    done = e.update_incident(inc["incident_id"], "tom", {"status": "CLOSED"})
    assert done["status"] == "CLOSED" and "Supabase restarted" in w_report(e, inc)
    assert len(e.incident(inc["incident_id"])["alerts"]) == 1


def w_report(e, inc):
    return e.incident(inc["incident_id"])["report"]


def test_people_resolve_with_a_note_and_suppress(w):
    clk = Clock(w.clock())
    e = AlertEngine(w.engine, w.settings, clock=clk, channels={})
    e.apply([f(), f(subject="2002")])
    a, b = (i["id"] for i in e.alerts()["items"])
    with pytest.raises(MonitoringError):
        e.resolve(a, "tom", "  ")
    assert e.resolve(a, "tom", "deposit made")["status"] == "RESOLVED"
    assert e.suppress(b, "tom", 30)["status"] == "SUPPRESSED"
    clk.t += timedelta(minutes=31)
    e.apply([f(subject="2002")])
    assert e.alert(b)["status"] == "OPEN"


def test_trading_rules_from_real_account_data(w):
    w.snapshot(1000, 1000, margin=600.0, margin_level=150.0)
    for i in range(5):
        w.position(100 + i, -5.0, opened=w.clock() - timedelta(hours=10 - i), closed=w.clock() - timedelta(hours=9 - i))
    w.position(999, None, opened=w.clock() - timedelta(hours=1), closed=None)
    svc = w.svc()
    svc.run_once()
    rules = {a["rule_id"] for a in svc.alerts.alerts()["items"]}
    assert {"margin_level", "loss_streak", "unexpected_position"} <= rules
    assert "daily_loss" not in rules                                             # 25 of 1000 = 2.5 % < 3 % limit


def test_availability_needs_an_hour_of_observation_and_counts_outages(w):
    from aurum.monitoring.db_models import MonitoringHealthRecord as H
    now = w.clock()
    svc = w.svc()
    with session_scope(w.engine) as s:
        for minutes, st in ((0, "HEALTHY"), (60, "UNAVAILABLE"), (90, "HEALTHY")):
            s.add(H(component="module_01", status=st, detail="x", checked_at=now + timedelta(minutes=minutes)))
    w.x.h.clock.advance(minutes=10)
    assert [i for i in svc.ops.reliability()["items"] if i["component"] == "module_01"][0]["availability_pct"] is None
    w.x.h.clock.advance(minutes=110)                                              # 2 h observed, 30 min down
    r = [i for i in svc.ops.reliability()["items"] if i["component"] == "module_01"][0]
    assert r["availability_pct"] == 75.0 and r["outages"] == 1 and r["meets_target"] is False
    assert r["longest_outage_hours"] == 0.5
