"""Module 07 with the REAL Module 06 RiskService (in-process gateway, same database). Market and account inputs are
Module 06's MemoryRiskData simulation (MOCKED prices and account: no broker). This checks the actual contract: assessment
ids, decisions, validate/cancel, R047 duplicate handling and BLOCK propagation."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from aurum.approvals.gateways import InProcessRiskGateway
from aurum.approvals.policy import Policy
from aurum.approvals.service import ApprovalError, ApprovalService
from aurum.risk.account import EquityPoint
from aurum.risk.calendar import TradingCalendar
from aurum.risk.config import TradingDay
from aurum.risk.service import RiskService
from aurum.risk.simulation import MemoryRiskData


@pytest.fixture
def real(h):
    data = MemoryRiskData(now=h.clock())
    cal = TradingCalendar(TradingDay())
    d = cal.trading_date(cal.month(data.now).start) - timedelta(days=1)
    while d <= cal.trading_date(data.now):
        data.history.append(EquityPoint(cal.day_start(d), data.equity, data.balance))
        d += timedelta(days=1)
    risk = RiskService(h.engine, None, data=data, clock=h.clock)
    svc = ApprovalService(h.engine, h.settings, InProcessRiskGateway(lambda: risk), None, None, h.positions, clock=h.clock,
                          seed_policy=Policy())
    h.svc = svc
    return h, risk, data


def test_real_module06_pass_flow(real):
    h, risk, _ = real
    out = h.ingest(1)
    v = h.view(out["approval_id"])
    assert v["risk_decision"] in ("PASS", "REVIEW"), v
    assert v["risk_assessment_id"] and v["position_size"] and Decimal(str(v["position_size"])) > 0
    res = h.approve(out["approval_id"])
    assert res["status"] == "EXECUTION_PENDING", res
    # the intake assessment was released before the fresh handoff assessment (otherwise R047 would block it)
    first = risk.validate_assessment(v["risk_assessment_id"])
    assert first["valid"] is False
    handoff = risk.validate_assessment(h.view(out["approval_id"])["risk_assessment_id"])
    assert handoff["valid"] is True


def test_real_module06_lock_blocks_approval(real):
    h, risk, _ = real
    aid = h.ingest(2)["approval_id"]
    risk.create_lock({"scope": "global", "reason": "Integration test emergency stop"}, "test", "c-lock")
    with pytest.raises(ApprovalError) as e:
        h.approve(aid)
    assert any("lock" in d.lower() or "never be approved" in d for d in e.value.details)


def test_real_module06_revalidation_and_reject_free_reservation(real):
    h, risk, _ = real
    aid = h.ingest(3)["approval_id"]
    old = h.view(aid)["risk_assessment_id"]
    new = h.svc.revalidate_risk(aid, h.users["tom"])
    assert new["risk_assessment_id"] != old and new["risk_decision"] in ("PASS", "REVIEW")
    assert risk.validate_assessment(old)["valid"] is False
    h.svc.reject(aid, h.users["tom"], {"client_request_id": "r", "request_version": new["version"],
                                        "reason_code": "trader_discretion"})
    assert risk.validate_assessment(new["risk_assessment_id"])["valid"] is False


def test_real_module06_block_on_bad_stop(real):
    h, _, data = real
    data.equity = data.balance = Decimal("100")      # tiny account: minimum lot exceeds the risk budget
    aid = h.ingest(4, stop_loss="1.05000")["approval_id"]
    v = h.view(aid)
    assert v["risk_decision"] in ("BLOCK", "ERROR") and v["can_approve"] is False


def _screen(risk, n, stop="1.09830", key=None):
    """WF08-03's screening assessment of the idea, made before Module 07 sees it. Its parameters differ from Module 07's
    proposal (here: the stop), as they did live, so R047 treats the two as conflicting. ``key`` gives it another
    idempotency key (an assessment that is not a screening)."""
    proposal = {"symbol": "EURUSD", "direction": "BUY", "entry": "1.10010", "stop_loss": stop, "take_profit": "1.10510",
                "strategy": "trend_pullback", "timeframe": "H1", "trade_idea_id": f"idea-{n}", "source": "module_05"}
    a = risk.assess(proposal, "wf08-03", f"c-{n}", key or f"wf08-03:idea-{n}:screen-{stop}")
    assert a["decision"] in ("PASS", "REVIEW"), (a["decision"], [v["rule_id"] + " " + v["message"] for v in a["rule_violations"] + a.get("errors", [])])
    return a["assessment_id"]


def _lapse(risk, h, aid):
    """Ends the request's own assessment, as its 15-minute validity running out does (without stale market data)."""
    risk.set_assessment_state(h.view(aid)["risk_assessment_id"], "cancelled", "test", "lapsed", None)


def test_screening_assessment_is_released_before_module07_assesses(real):
    """Live bug (17 Nov 2026): WF08-04 released WF08-03's assessment only after Module 07 had assessed, so R047 blocked
    every approval request as a duplicate of its own screening. Passing it as ``supersedes`` releases it first."""
    h, risk, _ = real
    from aurum.approvals.service import SYSTEM
    from m07_harness import idea
    screening = _screen(risk, 51)
    out = h.svc.ingest(idea(51, h.clock), source="event", who=SYSTEM, supersedes=screening)
    v = h.view(out["approval_id"])
    assert v["risk_decision"] in ("PASS", "REVIEW"), v
    assert risk.validate_assessment(screening)["valid"] is False           # risk reserved once, by the request


def test_a_screening_is_released_even_without_supersedes(real):
    """The worker's own Module 05 sync opens requests without ``supersedes``: Module 07 still releases the screening."""
    h, risk, _ = real
    from aurum.approvals.service import SYSTEM
    from m07_harness import idea
    screening = _screen(risk, 52)
    v = h.view(h.svc.ingest(idea(52, h.clock), source="event", who=SYSTEM)["approval_id"])
    assert v["risk_decision"] in ("PASS", "REVIEW"), v
    assert risk.validate_assessment(screening)["valid"] is False


def test_a_routine_recheck_no_longer_blocks_revalidation(real):
    """Live bug (22 Dec 2026, GBPUSD approval 6de165cd): Module 05 re-checked the idea while its request was open, WF08-03
    screened it again, and the screening (never taken forward) was still live at the revalidation 8 minutes later, so R047
    counted it as a second trade and Module 06 blocked the request. Module 07 now releases it before assessing."""
    h, risk, _ = real
    from aurum.approvals.service import SYSTEM
    from m07_harness import idea
    aid = h.svc.ingest(idea(53, h.clock), source="event", who=SYSTEM)["approval_id"]
    _lapse(risk, h, aid)                           # the request's own assessment had expired (15 min), as it had live
    recheck = _screen(risk, 53, stop="1.09820")
    new = h.svc.revalidate_risk(aid, h.users["tom"])
    assert new["risk_decision"] in ("PASS", "REVIEW"), new
    assert risk.validate_assessment(recheck)["valid"] is False
    assert h.approve(aid)["status"] == "EXECUTION_PENDING"


def test_a_real_duplicate_still_blocks(real):
    """Only WF08-03 screenings are released. Another live assessment of the same idea (not a screening) is still a second
    trade, and R047 still blocks the request's revalidation."""
    h, risk, _ = real
    from aurum.approvals.service import SYSTEM
    from m07_harness import idea
    aid = h.svc.ingest(idea(54, h.clock), source="event", who=SYSTEM)["approval_id"]
    _lapse(risk, h, aid)
    other = _screen(risk, 54, key="cli:idea-54:second-trade")
    new = h.svc.revalidate_risk(aid, h.users["tom"])
    assert new["risk_decision"] == "BLOCK", new
    assert risk.validate_assessment(other)["valid"] is True
    assert risk.release_idea_assessments("idea-54", "wf08-03:", "test", "x", None) == []


def test_r047_counts_one_live_assessment_per_idea_per_account(h):
    """A second administrator's account gets its own request (and assessment) for the same idea: R047 must not count
    the first account's assessment as a duplicate, but still blocks a second live one on the same account."""
    import copy
    import dataclasses

    class TwoAccounts(MemoryRiskData):
        login = 12345

        def account_snapshot(self):
            s = super().account_snapshot()
            return None if s is None else dataclasses.replace(s, login=self.login)

        def with_account(self, login):
            twin = copy.copy(self)
            twin.login = int(login)
            return twin

    data = TwoAccounts(now=h.clock())
    cal = TradingCalendar(TradingDay())
    d = cal.trading_date(cal.month(data.now).start) - timedelta(days=1)
    while d <= cal.trading_date(data.now):
        data.history.append(EquityPoint(cal.day_start(d), data.equity, data.balance))
        d += timedelta(days=1)
    risk = RiskService(h.engine, None, data=data, clock=h.clock)
    first = _screen(risk, 61)                                                   # account 12345
    p = {"symbol": "EURUSD", "direction": "BUY", "entry": "1.10010", "stop_loss": "1.09810", "take_profit": "1.10510",
         "strategy": "trend_pullback", "timeframe": "H1", "trade_idea_id": "idea-61", "source": "module_07"}
    other = risk.assess({**p, "account_login": "22222"}, "module_07", "c", "idea-61:v1:22222")
    assert "R047" not in [v["rule_id"] for v in other["rule_violations"]], other["rule_violations"]
    assert other["account_login"] == "22222"
    same = risk.assess({**p, "account_login": "12345"}, "module_07", "c", "idea-61:v1:12345")
    assert "R047" in [v["rule_id"] for v in same["rule_violations"]]
    assert risk.validate_assessment(first)["valid"] is True
