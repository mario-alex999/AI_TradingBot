"""Two administrators, each with their own MT5 DEMO account: every trade idea opens one approval request per account,
each person approves only their own, and Module 09 sends an order only through its own account's connection."""
from __future__ import annotations

from decimal import Decimal

import pytest
from m07_harness import idea

from aurum.execution.mock_broker import MockBroker
from aurum.execution.service import ExecutionService


@pytest.fixture
def two(x):
    """Account 1001 (the main one, admin ann) and 2002 (a second administrator, bea, with her own MetaApi account)."""
    x.h.settings.execution_allowed_logins = "1001,2002"
    x.settings.execution_allowed_logins = "1001,2002"
    x.h.risk.mirrored = {"2002"}
    x.h.user("ann", "admin", account_scope=["1001"])
    x.h.user("bea", "admin", account_scope=["2002"])
    x.second = MockBroker(clock=x.h.clock, login="2002")
    x.second.prices.update(x.broker.prices)
    x.svc = ExecutionService(x.h.engine, x.settings, approvals=lambda: x.h.svc, risk=x.risk,
                             broker_factory=lambda: x.broker, extra_broker_factories=[lambda: x.second],
                             symbol_map={"EURUSD": "EURUSD", "GBPUSD": "GBPUSD", "XAUUSD": "XAUUSD"}, clock=x.h.clock)
    return x


def requests_by_account(x, idea_id="idea-1"):
    return {r["account_login"]: r for r in x.h.svc.idea(idea_id, x.h.users["alice"])["approval_requests"]}


def test_each_account_gets_its_own_request_and_assessment(two):
    out = two.h.ingest(1)
    assert [a["account_login"] for a in out["account_requests"]] == ["2002"]
    reqs = requests_by_account(two)
    assert set(reqs) == {"1001", "2002"} and all(r["status"] == "PENDING" for r in reqs.values())
    accounts = [a["proposal"].get("account_login") for a in two.h.risk.assessments.values()]
    assert accounts.count("2002") == 1                     # Module 06 assessed the second one on account 2002


def test_each_admin_sees_and_approves_only_their_own(two):
    two.h.ingest(1)
    reqs = requests_by_account(two)
    ann, bea = two.h.users["ann"], two.h.users["bea"]
    assert [r["account_login"] for r in two.h.svc.list_requests(bea)["items"]] == ["2002"]
    assert [r["account_login"] for r in two.h.svc.list_requests(ann)["items"]] == ["1001"]
    with pytest.raises(Exception):
        two.h.svc.approve(reqs["1001"]["approval_id"], bea, two.h.approve_body(reqs["1001"]["approval_id"]))
    assert two.h.approve(reqs["2002"]["approval_id"], "bea")["status"] == "EXECUTION_PENDING"
    assert requests_by_account(two)["1001"]["status"] == "PENDING"      # ann's request is untouched


def test_an_approved_order_goes_only_to_its_own_account(two):
    two.h.ingest(1)
    reqs = requests_by_account(two)
    two.h.approve(reqs["2002"]["approval_id"], "bea")
    two.svc.run_once()
    assert two.broker.sent == [] and [i.action for i in two.second.sent] == ["BUY_LIMIT"]
    row = two.only()
    assert row["account_login"] == "2002" and row["status"] == "PLACED"
    two.h.approve(reqs["1001"]["approval_id"], "ann")
    two.svc.run_once()
    assert [i.action for i in two.broker.sent] == ["BUY_LIMIT"] and len(two.second.sent) == 1


def test_a_disconnected_account_waits_and_nothing_goes_elsewhere(two):
    two.h.ingest(1)
    two.h.approve(requests_by_account(two)["2002"]["approval_id"], "bea")
    two.second.down = True
    out = two.svc.run_once()
    assert two.broker.sent == [] and two.second.sent == []
    rid = two.only()["execution_request_id"]
    assert "account 2002 is not connected" in str(two.detail()), (out, two.detail())
    assert two.only()["status"] not in ("PLACED", "REJECTED", "FAILED")
    two.second.down = False
    two.svc.run_once()
    assert [i.action for i in two.second.sent] == ["BUY_LIMIT"] and two.broker.sent == []


def test_positions_are_compared_per_account(two):
    two.h.ingest(1)
    two.h.approve(requests_by_account(two)["2002"]["approval_id"], "bea")
    two.svc.run_once()
    two.second.prices["EURUSD"] = (Decimal("1.10000"), Decimal("1.10010"))
    two.svc.run_once()
    assert two.only()["status"] == "FILLED" and two.only()["position_open"] is True
    out = two.svc.run_once()                               # account 1001 has no such position: must not close it
    assert two.only()["position_open"] is True
    assert set(out["positions_by_account"]) == {"…001", "…002"}


def test_an_idea_update_replaces_every_accounts_request(two):
    from aurum.approvals.service import SYSTEM
    two.h.ingest(1)
    first = {v["approval_id"] for v in requests_by_account(two).values()}
    two.h.svc.ingest(idea(1, two.h.clock, entry="1.10020", analysis_version="v2"), source="event", who=SYSTEM, update=True)
    reqs = two.h.svc.idea("idea-1", two.h.users["alice"])["approval_requests"]
    assert {r["status"] for r in reqs if r["approval_id"] in first} == {"INVALIDATED"}
    assert {r["account_login"] for r in reqs if r["status"] == "PENDING"} == {"1001", "2002"}


def test_one_account_set_up_is_unchanged(x):
    """No second account in EXECUTION_ALLOWED_LOGINS: one request per idea, as before."""
    out = x.h.ingest(1)
    assert "account_requests" not in out
    assert len(x.h.svc.idea("idea-1", x.h.users["alice"])["approval_requests"]) == 1


def test_each_admin_sees_their_own_live_execution_account(two):
    ann, bea = two.h.users["ann"], two.h.users["bea"]
    assert two.svc.account_overview(bea)["account"].endswith("002")
    assert two.svc.account_overview(ann)["account"].endswith("001")
    assert two.svc.account_overview()["account"].endswith("001")           # unscoped: the main account
    two.second.down = True
    v = two.svc.account_overview(bea)
    assert v["connected"] is False and "balance" not in v
