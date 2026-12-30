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
def test_demo_limit_order_end_to_end(x):
    aid = x.approved()
    out = x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.PLACED, out                                  # resting at the approved entry
    assert len(x.broker.sent) == 1
    ins = x.broker.sent[0]
    assert ins.action == "BUY_LIMIT" and ins.open_price == Decimal("1.10010") and ins.volume == Decimal("0.10")
    assert ins.stop_loss == Decimal("1.09810") and ins.take_profit == Decimal("1.10610") and ins.magic == MAGIC
    assert ins.client_id == client_id_for(row["execution_request_id"]) and ins.slippage_points is None
    assert ins.expires_at is not None and row["order_expires_at"] and row["order_type"] == "BUY_LIMIT"
    assert row["broker_order_id"] and row["position_id"] is None
    assert x.status07(aid) == "EXECUTION_SUBMITTED"
    x.svc.run_once()                                                        # price still away: it keeps resting
    assert x.only()["status"] == ST.PLACED and len(x.broker.sent) == 1
    x.reach_entry()
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.FILLED and Decimal(str(row["fill_price"])) == Decimal("1.10010")
    assert x.status07(aid) == "EXECUTED"
    assert row["position_id"] and Decimal(str(row["executed_volume"])) == Decimal("0.10")
    assert x.risk.consumed == [row["risk_assessment_id"]]                   # the assessment can never authorise again
    with x.h.svc.repo.read() as s:
        pos = s.get(ManagedPosition, row["position_id"])
        assert pos is not None and pos.source == "module09" and pos.approval_id == aid
    kinds = outbox(x)
    assert "execution.request.received" in kinds and "execution.submitted" in kinds and "execution.order.placed" in kinds
    assert "execution.order.filled" in kinds
    d = x.detail()
    assert [t["to_status"] for t in d["transitions"]] == [ST.RECEIVED, ST.SUBMITTING, ST.PLACED, ST.FILLED]
    assert d["attempt"]["outcome"] == "placed" and d["checks"]["risk"]["ok"] and d["checks"]["authorisation"]["ok"]
    assert d["checks"]["price"]["ok"] and "BUY LIMIT at 1.10010" in d["checks"]["price"]["detail"]
    # nothing is ever sent twice
    x.svc.run_once()
    x.svc.run_once()
    assert x.actions() == ["BUY_LIMIT"]                                      # never a market order


def test_mt5_done_for_a_limit_order_means_placed_not_filled(x):
    """MT5 (and MetaApi) answer TRADE_RETCODE_DONE when a pending order is accepted. That is not a fill."""
    aid = x.approved()
    x.broker.limit_done = True
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.PLACED and row["broker_order_id"] and row["position_id"] is None
    assert not row["position_open"] and x.status07(aid) == "EXECUTION_SUBMITTED"
    x.svc.run_once()                                                        # watched as a resting order
    assert x.only()["status"] == ST.PLACED and len(x.broker.sent) == 1
    x.reach_entry()
    x.svc.run_once()
    assert x.only()["status"] == ST.FILLED and x.status07(aid) == "EXECUTED"


def test_dry_run_checks_everything_and_sends_nothing(x):
    x.make(execution_mode="dry_run")
    aid = x.approved()
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.DRY_RUN_READY and row["mode"] == "dry_run"
    assert x.broker.sent == [] and x.risk.consumed == []
    assert x.status07(aid) == "EXECUTION_PENDING"                            # dry run reports nothing to Module 07
    assert "BUY_LIMIT" in str(x.detail()["transitions"][-1]["details"])     # what it would place
    # switching to demo later places it once, after checking again
    x.make(execution_mode="demo")
    x.svc.run_once()
    assert x.only()["status"] == ST.PLACED and x.actions() == ["BUY_LIMIT"]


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
def test_price_far_from_entry_rests_as_a_limit_order(x):
    aid = x.approved()
    x.broker.prices["EURUSD"] = (Decimal("1.10400"), Decimal("1.10410"))     # 40 pips above entry, stop is 20 pips
    x.svc.run_once()
    assert x.only()["status"] == ST.PLACED and x.actions() == ["BUY_LIMIT"]
    x.advance(hours=1)                                                       # waiting for price is not a timeout
    x.svc.run_once()
    assert x.only()["status"] == ST.PLACED and x.status07(aid) == "EXECUTION_SUBMITTED"


def test_price_through_the_entry_waits_and_never_sends_a_market_order(x):
    x.approved()
    x.broker.prices["EURUSD"] = (Decimal("1.09900"), Decimal("1.09910"))     # below the BUY entry: no BUY LIMIT can rest
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.WAITING and "through the approved entry" in row["message"] and x.broker.sent == []
    x.advance(minutes=30)                                                    # longer than EXECUTION_MAX_WAIT_MINUTES
    x.svc.run_once()
    assert x.only()["status"] == ST.WAITING and x.broker.sent == []
    x.broker.prices["EURUSD"] = (Decimal("1.10005"), Decimal("1.10015"))     # back, but within the stop level of the entry
    x.svc.run_once()
    assert x.only()["status"] == ST.WAITING and x.broker.sent == []
    x.broker.prices["EURUSD"] = (Decimal("1.10050"), Decimal("1.10060"))     # back above: the limit order can rest
    x.svc.run_once()
    assert x.only()["status"] == ST.PLACED and x.actions() == ["BUY_LIMIT"]


def test_a_slightly_better_price_enters_at_market_with_the_approved_volume(x):
    """Entry 1.10010, stop 1.09810 (0.00200): a market entry is allowed from one spread to 25% (0.00050) better."""
    aid = x.approved()
    x.broker.prices["EURUSD"] = (Decimal("1.09980"), Decimal("1.09990"))     # ask 0.00020 below the BUY entry
    x.svc.run_once()
    row = x.only()
    assert x.actions() == ["BUY"] and row["status"] == ST.FILLED and row["order_type"] == "BUY"
    ins = x.broker.sent[0]
    assert ins.open_price is None and ins.expires_at is None and ins.volume == Decimal("0.10")
    assert ins.stop_loss == Decimal("1.09810") and ins.slippage_points == 20  # capped at the entry where honoured
    assert Decimal(str(row["fill_price"])) == Decimal("1.09990") and x.status07(aid) == "EXECUTED"
    assert "at market" in x.detail()["checks"]["price"]["detail"]


def test_market_entry_needs_one_spread_and_at_most_the_fraction_of_the_stop(x):
    x.approved()
    x.broker.prices["EURUSD"] = (Decimal("1.09990"), Decimal("1.10008"))     # only 0.00002 better, spread 0.00018
    x.svc.run_once()
    assert x.only()["status"] == ST.WAITING and x.broker.sent == []
    x.broker.prices["EURUSD"] = (Decimal("1.09940"), Decimal("1.09950"))     # 0.00060 better: beyond 25% of the stop
    x.svc.run_once()
    assert x.only()["status"] == ST.WAITING and x.broker.sent == [] and "market entry needs" in x.only()["message"]


def test_sell_enters_at_market_when_the_bid_is_slightly_above_the_entry(x):
    x.approved(symbol="EURUSD", direction="SELL", entry="1.10100", stop_loss="1.10300", take_profits=["1.09500"])
    x.broker.prices["EURUSD"] = (Decimal("1.10130"), Decimal("1.10140"))     # bid 0.00030 above the SELL entry
    x.svc.run_once()
    assert x.actions() == ["SELL"] and x.only()["status"] == ST.FILLED and x.broker.sent[0].slippage_points == 30


def test_market_entry_switched_off_keeps_waiting(x):
    x.make(execution_market_entry_fraction=0)
    x.approved()
    x.broker.prices["EURUSD"] = (Decimal("1.09980"), Decimal("1.09990"))
    x.svc.run_once()
    assert x.only()["status"] == ST.WAITING and x.broker.sent == []


def test_sell_limit_rests_above_the_bid(x):
    x.approved(symbol="EURUSD", direction="SELL", entry="1.10100", stop_loss="1.10300", take_profits=["1.09500"])
    x.svc.run_once()
    ins = x.broker.sent[0]
    assert x.only()["status"] == ST.PLACED and ins.action == "SELL_LIMIT" and ins.open_price == Decimal("1.10100")
    x.broker.prices["EURUSD"] = (Decimal("1.10100"), Decimal("1.10110"))
    x.svc.run_once()
    assert x.only()["status"] == ST.FILLED and Decimal(str(x.only()["fill_price"])) == Decimal("1.10100")


def test_symbol_without_limit_orders_is_rejected(x):
    spec = x.broker.specs["EURUSD"]
    x.broker.specs["EURUSD"] = SymbolInfo(**{**spec.__dict__, "order_types": ("MARKET",)})
    x.approved()
    x.svc.run_once()
    assert x.only()["status"] == ST.REJECTED and "limit orders" in x.only()["message"] and x.broker.sent == []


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


def test_partial_fill_cancels_the_rest(x):
    aid = x.approved()
    x.svc.run_once()
    x.broker.fill_limits = False
    x.broker.fill_order(x.only()["broker_order_id"], Decimal("0.05"))
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.PARTIALLY_FILLED and Decimal(str(row["executed_volume"])) == Decimal("0.05")
    assert x.status07(aid) == "EXECUTED" and x.broker.pending == []          # the unfilled rest was cancelled
    x.svc.run_once()
    assert x.actions() == ["BUY_LIMIT", "CANCEL"]                            # the rest is never sent again


def test_broker_down_before_sending_waits(x):
    x.approved()
    x.broker.down = True
    x.svc.run_once()
    assert x.only()["status"] == ST.WAITING
    x.broker.down = False
    x.svc.run_once()
    assert x.only()["status"] == ST.PLACED


# ---- uncertain outcomes --------------------------------------------------------------------------------------------------
def test_timeout_after_placing_is_reconciled_without_a_second_order(x):
    x.broker.ambiguous_after_fill = True
    aid = x.approved()
    x.svc.run_once()
    assert x.only()["status"] == ST.UNKNOWN
    x.broker.ambiguous_after_fill = False
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.PLACED and row["broker_order_id"]             # found resting by its client id
    x.reach_entry()
    x.svc.run_once()
    assert x.only()["status"] == ST.FILLED and x.only()["position_id"]
    assert x.actions() == ["BUY_LIMIT"] and x.status07(aid) == "EXECUTED"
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
    assert not errors and x.actions() == ["BUY_LIMIT"] and x.only()["status"] == ST.PLACED


def test_daily_cap_holds_further_orders(x):
    x.make(execution_max_orders_per_day=1)
    x.approved(1)
    x.svc.run_once()
    x.approved(2, symbol="GBPUSD", entry="1.27012", stop_loss="1.26812", take_profits=["1.27612"])
    x.svc.run_once()
    statuses = sorted(r["status"] for r in x.svc.requests()["items"])
    assert statuses == [ST.PLACED, ST.WAITING] and len(x.broker.sent) == 1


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
    assert x.only()["status"] == ST.PLACED
    assert "execution.kill_switch.activated" in outbox(x) and "execution.kill_switch.reset" in outbox(x)


def test_symbol_kill_switch_only_holds_that_symbol(x):
    x.svc.set_kill_switch(x.h.users["alice"], {"scope": "symbol", "target": "gbpusd", "reason": "test"})
    x.approved()
    x.svc.run_once()
    assert x.only()["status"] == ST.PLACED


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
    row = x.place_and_fill()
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
    x.place_and_fill()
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


# ---- resting limit orders ------------------------------------------------------------------------------------------------
def _placed(x):
    aid = x.approved()
    x.svc.run_once()
    assert x.only()["status"] == ST.PLACED
    return aid


def test_order_expiry_follows_the_idea_and_is_sent_to_the_broker(x):
    _placed(x)
    ins = x.broker.sent[0]
    idea_expiry = x.h.clock() + __import__("datetime").timedelta(hours=2)    # the test idea is valid for 2 hours
    assert abs((ins.expires_at - idea_expiry).total_seconds()) <= 1
    assert x.only()["order_expires_at"].startswith(ins.expires_at.isoformat()[:16])


def test_order_lifetime_is_capped(x):
    x.make(execution_limit_max_hours=1)
    _placed(x)
    assert abs((x.broker.sent[0].expires_at - x.h.clock()).total_seconds() - 3600) <= 1


def test_good_till_cancelled_when_the_symbol_has_no_specified_expiry(x):
    spec = x.broker.specs["EURUSD"]
    x.broker.specs["EURUSD"] = SymbolInfo(**{**spec.__dict__, "expiration_modes": ("GTC",)})
    _placed(x)
    assert x.broker.sent[0].expires_at is None and x.only()["order_expires_at"]   # AURUM still cancels it in time


def test_idea_expiry_cancels_the_order(x):
    aid = _placed(x)
    x.advance(hours=2, minutes=1)
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.CANCELLED and x.broker.pending == [] and x.actions() == ["BUY_LIMIT", "CANCEL"]
    assert "expir" in row["message"] and x.status07(aid) == "EXECUTION_FAILED"
    with x.h.svc.repo.read() as s:
        n = s.execute(select(Notification).where(Notification.title.like("Limit order cancelled%"))).scalars().all()
        assert n and n[0].priority == "normal"                               # expected, not an alarm
    assert "execution.order.cancelled" in outbox(x)
    x.reach_entry()
    x.svc.run_once()
    assert x.only()["status"] == ST.CANCELLED and x.broker.open == {}        # nothing fills afterwards


def test_kill_switch_cancels_resting_orders_at_once(x):
    _placed(x)
    x.svc.set_kill_switch(x.h.users["alice"], {"scope": "global", "reason": "Stop execution"})
    row = x.only()                                                           # no worker pass needed
    assert row["status"] == ST.CANCELLED and "kill switch" in row["message"] and x.broker.pending == []


def test_symbol_kill_switch_cancels_only_that_symbol(x):
    _placed(x)
    x.svc.set_kill_switch(x.h.users["alice"], {"scope": "symbol", "target": "GBPUSD", "reason": "test"})
    assert x.only()["status"] == ST.PLACED and len(x.broker.pending) == 1


def test_module06_lock_after_approval_cancels_the_resting_order(x):
    _placed(x)
    x.h.risk.locks = [{"scope": "account", "scope_value": "1001", "reason": "Daily loss limit reached (test)"}]
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.CANCELLED and "Module 06 locked" in row["message"] and x.broker.pending == []


def test_module06_lock_on_another_account_or_symbol_leaves_the_order(x):
    _placed(x)
    x.h.risk.locks = [{"scope": "account", "scope_value": "2002", "reason": "other account"},
                      {"scope": "instrument", "scope_value": "GBPUSD", "reason": "other symbol"}]
    x.svc.run_once()
    assert x.only()["status"] == ST.PLACED and len(x.broker.pending) == 1


def test_module06_unreachable_leaves_the_resting_order(x):
    _placed(x)
    x.h.risk.unavailable = True
    x.svc.run_once()
    assert x.only()["status"] == ST.PLACED and len(x.broker.pending) == 1


def test_take_profit_reached_first_cancels(x):
    _placed(x)
    x.broker.prices["EURUSD"] = (Decimal("1.10620"), Decimal("1.10630"))
    x.svc.run_once()
    assert x.only()["status"] == ST.CANCELLED and "take-profit" in x.only()["message"]


def test_leaving_demo_mode_cancels_resting_orders(x):
    _placed(x)
    x.make(execution_mode="dry_run")
    x.svc.run_once()
    assert x.only()["status"] == ST.CANCELLED and x.broker.pending == []


def test_switched_off_still_cancels_resting_orders(x):
    _placed(x)
    x.make(execution_mode="off")
    x.svc.run_once()
    assert x.only()["status"] == ST.CANCELLED and x.broker.pending == []


def test_person_cancels_one_order(x):
    aid = _placed(x)
    rid = x.only()["execution_request_id"]
    with pytest.raises(ExecutionError):
        x.svc.cancel_request(x.h.users["tom"], rid, {})                     # a reason is required
    d = x.svc.cancel_request(x.h.users["tom"], rid, {"reason": "Not convinced any more"})
    assert d["status"] == ST.CANCELLED and d["cancel_requested_by"] == "tom" and x.status07(aid) == "EXECUTION_FAILED"
    with pytest.raises(ExecutionError):
        x.svc.cancel_request(x.h.users["tom"], rid, {"reason": "again"})    # already final


def test_cancel_refused_because_it_just_filled_settles_as_filled(x):
    _placed(x)
    x.broker.refuse_cancel = ("TRADE_RETCODE_INVALID_ORDER", "Order not found (test)")
    x.svc.cancel_request(x.h.users["tom"], x.only()["execution_request_id"], {"reason": "test"})
    assert x.only()["status"] == ST.PLACED                                   # not confirmed: still watched
    x.broker.refuse_cancel = None
    x.reach_entry()                                                          # it filled meanwhile
    x.svc.run_once()
    assert x.only()["status"] == ST.FILLED and x.actions() == ["BUY_LIMIT", "CANCEL"]


def test_cancel_without_an_answer_is_tried_again(x):
    _placed(x)
    x.broker.ambiguous_cancel = True
    x.svc.cancel_request(x.h.users["tom"], x.only()["execution_request_id"], {"reason": "test"})
    assert x.only()["status"] == ST.PLACED
    x.broker.ambiguous_cancel = False
    x.svc.run_once()
    assert x.only()["status"] == ST.CANCELLED and x.actions() == ["BUY_LIMIT", "CANCEL", "CANCEL"]
    assert "BUY_LIMIT" not in x.actions()[1:]                                # the order itself is never resent


def test_order_expired_at_the_broker_is_recorded(x):
    _placed(x)
    x.broker.expire_order(x.only()["broker_order_id"])
    x.svc.run_once()
    assert x.only()["status"] == ST.CANCELLED and "expired at the broker" in x.only()["message"]


def test_filled_and_closed_between_passes_is_recorded_as_filled(x):
    _placed(x)
    x.reach_entry()
    x.broker.trigger()
    x.broker.open.clear()                                                    # stop-loss hit before AURUM looked
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.FILLED and row["position_open"] is False


def test_order_that_vanishes_goes_to_manual_review(x):
    _placed(x)
    x.broker.pending.clear()                                                 # gone, no trace anywhere
    x.svc.run_once()
    assert x.only()["status"] == ST.PLACED                                   # history may lag: look again
    x.advance(minutes=6)
    x.svc.run_once()
    assert x.only()["status"] == ST.MANUAL_REVIEW and x.actions() == ["BUY_LIMIT"]
    rid = x.only()["execution_request_id"]
    x.svc.resolve(x.h.users["alice"], rid, {"outcome": "CANCELLED", "note": "Deleted by hand in MT5."})
    assert x.only()["status"] == ST.CANCELLED


def test_resting_order_state_machine():
    for back in ST.OPEN + (ST.SUBMITTING,):
        with pytest.raises(ST.IllegalTransition):
            ST.check(ST.PLACED, back)
    ST.check(ST.SUBMITTING, ST.PLACED)
    ST.check(ST.UNKNOWN, ST.PLACED)
    ST.check(ST.PLACED, ST.FILLED)
    ST.check(ST.PLACED, ST.CANCELLED)
    assert ST.MODULE07_STATUS[ST.PLACED] == "submitted" and ST.MODULE07_STATUS[ST.CANCELLED] == "cancelled"


def test_one_broker_error_after_a_long_price_wait_does_not_expire_the_request(x):
    """The 10-minute limit counts from the start of the current broker/quote problem, not from when the request
    arrived: a trade that waited 30 minutes for its price must survive one MetaApi rate limit (429) when it comes back."""
    aid = x.approved()
    x.broker.prices["EURUSD"] = (Decimal("1.09900"), Decimal("1.09910"))     # through the entry: waits for the price
    x.svc.run_once()
    x.advance(minutes=30)
    x.svc.run_once()
    assert x.only()["status"] == ST.WAITING
    x.broker.prices["EURUSD"] = (Decimal("1.10050"), Decimal("1.10060"))     # the price is back ...
    x.broker.down = True                                                     # ... but MetaApi refuses one read
    x.svc.run_once()
    row = x.detail()
    assert row["status"] == ST.WAITING and x.broker.sent == []
    assert row["checks"]["waiting"]["ok"] is False and "expires after" in row["checks"]["waiting"]["detail"]
    x.broker.down = False
    x.svc.run_once()
    assert x.only()["status"] == ST.PLACED and x.actions() == ["BUY_LIMIT"]
    assert x.status07(aid) != "EXECUTION_FAILED"


def test_a_broker_problem_that_lasts_past_the_limit_still_expires(x):
    x.approved()
    x.broker.prices["EURUSD"] = (Decimal("1.09900"), Decimal("1.09910"))
    x.svc.run_once()
    x.advance(minutes=30)
    x.broker.down = True
    x.svc.run_once()
    x.advance(minutes=5)
    x.svc.run_once()
    assert x.only()["status"] == ST.WAITING                                  # 5 minutes into the problem
    x.advance(minutes=6)
    x.svc.run_once()
    assert x.only()["status"] == ST.EXPIRED and x.broker.sent == []          # 11 minutes: expired as before


def test_a_limit_order_needs_one_spread_of_room_before_it_is_sent(x):
    """2026-12-28: a BUY LIMIT sent with 0.5 points of room was refused (TRADE_RETCODE_INVALID_PRICE): the price reached
    the entry while the order travelled. With less than one spread of room the request waits instead."""
    x.approved()                                                             # BUY entry 1.10010
    x.broker.prices["EURUSD"] = (Decimal("1.10007"), Decimal("1.10017"))     # ask 0.7 pip above: spread is 1 pip
    x.svc.run_once()
    row = x.only()
    assert row["status"] == ST.WAITING and x.broker.sent == []
    x.broker.prices["EURUSD"] = (Decimal("1.10050"), Decimal("1.10060"))
    x.svc.run_once()
    assert x.only()["status"] == ST.PLACED and x.actions() == ["BUY_LIMIT"]
