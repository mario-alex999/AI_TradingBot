"""Module 09 execution engine against the real Module 07 service and database, a controlled Module 06 and the scripted
MockBroker. These are mock-broker tests: they prove the control logic, not a live MetaApi connection."""
from __future__ import annotations

import threading
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from aurum.approvals.db_models import (
    ExecutionHandoff,
    ManagedPosition,
    Notification,
    OutboxEvent,
)
from aurum.execution import states as ST
from aurum.execution.broker import SymbolInfo
from aurum.execution.service import MAGIC, ExecutionError, client_id_for, floor_to_step


def outbox(x, prefix="execution."):
    with x.h.svc.repo.read() as s:
        return [e.event_type for e in s.execute(select(OutboxEvent).where(OutboxEvent.source_module == "module_09")).scalars()
                if e.event_type.startswith(prefix)]


# ---- happy paths ---------------------------------------------------------------------------------------------------------
def test_demo_fill_end_to_end(x):
    aid = x.approved()
    out = x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.FILLED, out
    assert len(x.broker.sent) == 1
    ins = x.broker.sent[0]
    assert ins.action == "BUY" and ins.volume == Decimal("0.10") and ins.stop_loss == Decimal("1.09810")
    assert ins.take_profit == Decimal("1.10510") and ins.magic == MAGIC and ins.client_id == client_id_for(row["execution_request_id"])
    assert x.status07(aid) == "EXECUTED"
    assert row["position_id"] and Decimal(str(row["executed_volume"])) == Decimal("0.10")
    assert x.risk.consumed == [row["risk_assessment_id"]]                   # the assessment can never authorise again
    with x.h.svc.repo.read() as s:
        pos = s.get(ManagedPosition, row["position_id"])
        assert pos is not None and pos.source == "module09" and pos.approval_id == aid
    kinds = outbox(x)
    assert "execution.request.received" in kinds and "execution.submitted" in kinds and "execution.order.filled" in kinds
    d = x.detail()
    assert [t["to_status"] for t in d["transitions"]] == [ST.RECEIVED, ST.SUBMITTING, ST.FILLED]
    assert d["attempt"]["outcome"] == "done" and d["checks"]["risk"]["ok"] and d["checks"]["authorisation"]["ok"]
    # nothing is ever sent twice
    x.svc.run_once()
    x.svc.run_once()
    assert len(x.broker.sent) == 1


def test_dry_run_checks_everything_and_sends_nothing(x):
    x.make(execution_mode="dry_run")
    aid = x.approved()
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.DRY_RUN_READY and row["mode"] == "dry_run"
    assert x.broker.sent == [] and x.risk.consumed == []
    assert x.status07(aid) == "EXECUTION_PENDING"                            # dry run reports nothing to Module 07
    # switching to demo later sends it once, after checking again
    x.make(execution_mode="demo")
    x.svc.run_once()
    assert x.only()["status"] == ST.FILLED and len(x.broker.sent) == 1


def test_off_takes_nothing(x):
    x.make(execution_mode="off")
    x.approved()
    assert x.svc.run_once()["checked"] == 0
    assert x.svc.requests()["total"] == 0 and x.broker.sent == []


# ---- authority -----------------------------------------------------------------------------------------------------------
def test_non_demo_account_is_refused_and_alerted(x):
    x.broker.environment = "REAL"
    aid = x.approved()
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.REJECTED and "DEMO" in row["message"] and x.broker.sent == []
    assert x.status07(aid) == "EXECUTION_FAILED"
    with x.h.svc.repo.read() as s:
        assert s.execute(select(Notification).where(Notification.event_type == "execution.alert")).first()


def test_account_not_allow_listed_waits_then_expires(x):
    x.make(execution_allowed_logins="")
    aid = x.approved()
    x.svc.run_once()
    assert x.only()["status"] == ST.WAITING and "EXECUTION_ALLOWED_LOGINS" in x.only()["message"]
    x.advance(minutes=11)
    x.svc.run_once()
    assert x.only()["status"] == ST.EXPIRED and x.broker.sent == []
    assert x.status07(aid) == "EXECUTION_FAILED"


def test_wrong_account_is_rejected(x):
    x.broker.login = "2002"
    x.make(execution_allowed_logins="1001,2002")
    x.approved()
    x.svc.run_once()
    assert x.only()["status"] == ST.REJECTED and "approved for account 1001" in x.only()["message"]


def test_tampered_handoff_is_rejected(x):
    x.approved()
    with x.h.svc.repo.write() as s:
        h = s.execute(select(ExecutionHandoff)).scalar_one()
        h.payload = {**h.payload, "approved_volume": "5.00"}                 # bigger trade than approved
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.REJECTED and "hash" in row["message"] and x.broker.sent == []


def test_risk_no_longer_valid_is_rejected(x):
    x.approved()
    with x.h.svc.repo.read() as s:
        aid = s.execute(select(ExecutionHandoff)).scalar_one().payload["risk_assessment_id"]
    x.h.risk.invalid.add(aid)
    x.svc.run_once()
    assert x.only()["status"] == ST.REJECTED and "Module 06" in x.only()["message"] and x.broker.sent == []


def test_risk_service_down_waits_never_passes(x):
    x.approved()
    x.h.risk.unavailable = True
    x.svc.run_once()
    assert x.only()["status"] == ST.WAITING and x.broker.sent == []


def test_assessment_consume_refused_means_nothing_sent(x):
    x.approved()
    x.risk.refuse_consume = True
    x.svc.run_once()
    assert x.only()["status"] == ST.REJECTED and x.broker.sent == []


# ---- market and broker conditions ----------------------------------------------------------------------------------------
def test_price_away_from_entry_waits_then_fills(x):
    x.approved()
    x.broker.prices["EURUSD"] = (Decimal("1.10200"), Decimal("1.10210"))     # 20 pips above entry, stop is 20 pips
    x.svc.run_once()
    assert x.only()["status"] == ST.WAITING and "too far" in x.only()["message"]
    x.broker.prices["EURUSD"] = (Decimal("1.10010"), Decimal("1.10020"))
    x.svc.run_once()
    assert x.only()["status"] == ST.FILLED


def test_stop_already_passed_is_rejected(x):
    x.approved()
    x.broker.prices["EURUSD"] = (Decimal("1.09700"), Decimal("1.09710"))
    x.svc.run_once()
    assert x.only()["status"] == ST.REJECTED and "stop-loss" in x.only()["message"]


def test_stale_quote_waits(x):
    x.approved()
    x.broker.quote_age_seconds = 600
    x.svc.run_once()
    assert x.only()["status"] == ST.WAITING and "old" in x.only()["message"]


def test_volume_is_never_rounded_up(x):
    assert floor_to_step(Decimal("0.157"), Decimal("0.01")) == Decimal("0.15")
    spec = x.broker.specs["EURUSD"]
    x.broker.specs["EURUSD"] = SymbolInfo(**{**spec.__dict__, "min_volume": Decimal("0.50")})
    x.approved()
    x.svc.run_once()
    assert x.only()["status"] == ST.REJECTED and "below the broker minimum" in x.only()["message"] and x.broker.sent == []


def test_symbol_without_mapping_is_never_substituted(x):
    x.svc = x.svc.__class__(x.h.engine, x.settings, approvals=lambda: x.h.svc, risk=x.risk, broker_factory=lambda: x.broker,
                            symbol_map={}, clock=x.h.clock)
    x.approved()
    x.svc.run_once()
    assert x.only()["status"] == ST.REJECTED and "broker symbol" in x.only()["message"]


@pytest.mark.parametrize("code", ["TRADE_RETCODE_NO_MONEY", "TRADE_RETCODE_MARKET_CLOSED", "TRADE_RETCODE_INVALID_VOLUME",
                                  "TRADE_RETCODE_REQUOTE", "TRADE_RETCODE_TRADE_DISABLED"])
def test_broker_refusal_is_final_and_reported(x, code):
    x.broker.refuse = (code, "refused (test)")
    aid = x.approved()
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.REJECTED and code in row["message"]
    assert x.status07(aid) == "EXECUTION_FAILED"
    x.broker.refuse = None
    x.svc.run_once()
    assert len(x.broker.sent) == 1                                           # never retried


def test_partial_fill(x):
    x.broker.partial_fraction = Decimal("0.5")
    aid = x.approved()
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.PARTIALLY_FILLED and Decimal(str(row["executed_volume"])) == Decimal("0.05")
    assert x.status07(aid) == "EXECUTED"
    x.svc.run_once()
    assert len(x.broker.sent) == 1                                           # the rest is not sent automatically


def test_broker_down_before_sending_waits(x):
    x.approved()
    x.broker.down = True
    x.svc.run_once()
    assert x.only()["status"] == ST.WAITING
    x.broker.down = False
    x.svc.run_once()
    assert x.only()["status"] == ST.FILLED


# ---- uncertain outcomes --------------------------------------------------------------------------------------------------
def test_timeout_after_fill_is_reconciled_without_a_second_order(x):
    x.broker.ambiguous_after_fill = True
    aid = x.approved()
    x.svc.run_once()
    assert x.only()["status"] == ST.UNKNOWN
    x.broker.ambiguous_after_fill = False
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.FILLED and row["position_id"]
    assert len(x.broker.sent) == 1 and x.status07(aid) == "EXECUTED"
    assert "execution.outcome.unknown" in outbox(x) and "execution.reconciliation.completed" in outbox(x)


def test_unknown_outcome_goes_to_manual_review_and_a_person_settles_it(x):
    x.broker.ambiguous = True
    aid = x.approved()
    x.svc.run_once()
    assert x.only()["status"] == ST.UNKNOWN
    x.svc.run_once()
    assert x.only()["status"] == ST.UNKNOWN                                  # still looking, nothing re-sent
    x.advance(minutes=6)
    x.svc.run_once()
    assert x.only()["status"] == ST.MANUAL_REVIEW and len(x.broker.sent) == 1
    assert x.status07(aid) == "EXECUTION_SUBMITTED"                          # Module 07 is not told a guess
    rid = x.only()["execution_request_id"]
    with pytest.raises(ExecutionError):
        x.svc.resolve(x.h.users["alice"], rid, {"outcome": "FAILED"})        # a note is required
    x.svc.resolve(x.h.users["alice"], rid, {"outcome": "FAILED", "note": "Nothing on the account at 12:05."})
    assert x.only()["status"] == ST.FAILED and x.status07(aid) == "EXECUTION_FAILED"


def test_crash_mid_send_is_reconciled_not_resent(x):
    x.approved()
    x.make(execution_mode="dry_run")
    x.svc.run_once()
    rid = x.only()["execution_request_id"]
    from aurum.execution.db_models import ExecutionRequest
    with x.svc.write() as s:                                                 # simulate a worker that died after claiming
        s.execute(update(ExecutionRequest).where(ExecutionRequest.execution_request_id == rid)
                  .values(status=ST.SUBMITTING, submitted_at=x.h.clock(), mode="demo"))
    x.make(execution_mode="demo")
    x.svc.run_once()
    assert x.only()["status"] == ST.SUBMITTING and x.broker.sent == []       # too recent: someone may be sending
    x.advance(minutes=2)
    x.svc.run_once()
    assert x.only()["status"] == ST.UNKNOWN and x.broker.sent == []


def test_two_workers_send_once(x):
    x.approved()
    svc2 = x.make()
    errors: list[Exception] = []

    def go(svc):
        try:
            svc.run_once()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    threads = [threading.Thread(target=go, args=(s,)) for s in (x.svc, svc2, x.make())]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(x.broker.sent) == 1 and x.only()["status"] == ST.FILLED


def test_daily_cap_holds_further_orders(x):
    x.make(execution_max_orders_per_day=1)
    x.approved(1)
    x.svc.run_once()
    x.approved(2, symbol="GBPUSD", entry="1.27012", stop_loss="1.26812", take_profits=["1.27512"])
    x.svc.run_once()
    statuses = sorted(r["status"] for r in x.svc.requests()["items"])
    assert statuses == [ST.FILLED, ST.WAITING] and len(x.broker.sent) == 1


# ---- protection ----------------------------------------------------------------------------------------------------------
def test_kill_switch_holds_new_orders_and_reset_releases(x):
    p = x.svc.set_kill_switch(x.h.users["alice"], {"scope": "global", "reason": "NFP in 5 minutes"})
    assert p["kill_switch_active"] is True
    x.approved()
    x.svc.run_once()
    assert x.only()["status"] == ST.WAITING and "kill switch" in x.only()["message"] and x.broker.sent == []
    pid = p["active"][0]["id"]
    with pytest.raises(ExecutionError):
        x.svc.reset_kill_switch(x.h.users["alice"], pid, {})
    x.svc.reset_kill_switch(x.h.users["alice"], pid, {"reason": "News passed"})
    x.svc.run_once()
    assert x.only()["status"] == ST.FILLED
    assert "execution.kill_switch.activated" in outbox(x) and "execution.kill_switch.reset" in outbox(x)


def test_symbol_kill_switch_only_holds_that_symbol(x):
    x.svc.set_kill_switch(x.h.users["alice"], {"scope": "symbol", "target": "gbpusd", "reason": "test"})
    x.approved()
    x.svc.run_once()
    assert x.only()["status"] == ST.FILLED


# ---- position management -------------------------------------------------------------------------------------------------
def _manage(x, pid, action, params=None, confirmation=None):
    r = x.h.svc.create_management_request(x.h.users["tom"], {"position_id": pid, "action": action, "params": params or {},
                                                             "reason": "test", "client_request_id": f"m-{action}"})
    x.h.svc.approve_management(r["request_id"], x.h.users["alice"], {"client_request_id": f"d-{action}",
                                                                      "request_version": r["version"],
                                                                      "confirmation": confirmation or {"action": action}})
    return r["request_id"]


def test_move_stop_loss_is_applied_at_the_broker(x):
    p = x.open_position(stop_loss=Decimal("1.09800"), take_profit=Decimal("1.10500"), current_price=Decimal("1.10200"))
    x.broker.prices["EURUSD"] = (Decimal("1.10200"), Decimal("1.10210"))
    req = _manage(x, p.position_id, "MOVE_STOP_LOSS", {"stop_loss": "1.10000"})
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.MODIFIED and row["kind"] == "management"
    assert x.broker.open[p.position_id].stop_loss == Decimal("1.10000")
    assert x.h.svc.management_request(req, x.h.users["tom"])["status"] == "EXECUTED"


def test_close_is_allowed_under_a_kill_switch(x):
    p = x.open_position(current_price=Decimal("1.10200"))
    x.svc.set_kill_switch(x.h.users["alice"], {"scope": "global", "reason": "stop everything"})
    _manage(x, p.position_id, "CLOSE")
    x.svc.run_once()
    assert x.only()["status"] == ST.CLOSED and p.position_id not in x.broker.open


def test_management_for_a_position_not_at_the_broker_is_rejected(x):
    p = x.open_position()
    _manage(x, p.position_id, "CLOSE")
    del x.broker.open[p.position_id]
    x.svc.run_once()
    assert x.only()["status"] == ST.REJECTED and "not open at the broker" in x.only()["message"]


def test_partial_close_rounds_down(x):
    p = x.open_position(volume=Decimal("0.30"), current_price=Decimal("1.10200"))
    _manage(x, p.position_id, "PARTIAL_CLOSE", {"volume": "0.157"})
    x.svc.run_once()
    assert x.only()["status"] == ST.MODIFIED and x.broker.sent[-1].volume == Decimal("0.15")


# ---- reconciliation of positions -----------------------------------------------------------------------------------------
def test_position_closed_at_broker_is_synced_and_recorded(x):
    x.approved()
    x.svc.run_once()
    row = x.only()
    pid = row["position_id"]
    del x.broker.open[pid]                                                   # stop-loss hit at the broker
    x.svc.run_once()
    assert x.only()["position_open"] is False
    with x.h.svc.repo.read() as s:
        assert s.get(ManagedPosition, pid).status == "CLOSED"
    kinds = [d["kind"] for d in x.svc.discrepancies()["items"]]
    assert "position_closed_at_broker" in kinds and len(x.broker.sent) == 1


def test_unrecorded_aurum_position_is_escalated_not_closed(x):
    x.approved()
    x.svc.run_once()
    stray = x.broker.add_position(magic=MAGIC, client_id="AUFFFFFFFFFFFFFFFF")
    x.svc.run_once()
    d = [d for d in x.svc.discrepancies()["items"] if d["kind"] == "unrecorded_aurum_position"]
    assert d and d[0]["severity"] == "critical" and stray.position_id in x.broker.open
    x.svc.run_once()
    assert len([d for d in x.svc.discrepancies()["items"] if d["kind"] == "unrecorded_aurum_position"]) == 1


def test_mirror_positions_still_show_next_to_module09_positions(x):
    other = x.open_position(position_id="7777")
    x.approved()
    x.svc.run_once()
    ids = {p["position_id"] for p in x.h.svc.positions()["positions"]}
    assert other.position_id in ids and x.only()["position_id"] in ids


# ---- state machine -------------------------------------------------------------------------------------------------------
def test_state_machine_never_goes_back_to_sending():
    for s in ST.IN_FLIGHT + ST.FINAL:
        for back in ST.OPEN:
            with pytest.raises(ST.IllegalTransition):
                ST.check(s, back)
    with pytest.raises(ST.IllegalTransition):
        ST.check(ST.UNKNOWN, ST.SUBMITTING)
    ST.check(ST.WAITING, ST.WAITING)
    ST.check(ST.UNKNOWN, ST.FILLED)


def test_health_and_protection_views(x):
    h = x.svc.health()
    assert h["status"] == "ok" and h["environment"] == "DEMO" and h["live_trading"] is False
    x.make(execution_allowed_logins="")
    assert x.svc.health()["status"] == "degraded"
    assert x.svc.protection()["policy"]["closures"].startswith("allowed")
