"""A person overrides a Module 06 limit-only BLOCK after reviewing it (review.allow_risk_override). Module 06 is MOCKED
(FakeRisk mirrors rules.apply_overrides); the real-engine side is in tests/risk/test_overrides.py."""
from __future__ import annotations

import pytest

from aurum.approvals.policy import Policy
from aurum.approvals.service import ApprovalError
from m07_harness import H, FakeExecution

MIN_LOT = {"rule_id": "R018", "name": "Minimum lot within budget", "reason_code": "MIN_VOLUME_EXCEEDS_BUDGET",
           "message": "The broker minimum 0.01 lots would risk 1.40% of equity", "overridable": True}
STALE = {"rule_id": "R051", "name": "Quote freshness", "reason_code": "QUOTE_STALE", "message": "Quote is 30 min old",
         "overridable": False}


def blocked(h, *violations):
    h.risk.decision = "BLOCK"
    h.risk.violations = list(violations)
    return h.ingest(1)["approval_id"]


def override(h, aid, rules, who="tom", version=None):
    v = version if version is not None else h.view(aid)["version"]
    return h.svc.override_risk(aid, h.users[who], {"rules": rules, "request_version": v, "comment": "Reviewed"})


def test_limit_block_is_shown_as_overridable_and_notified(h):
    aid = blocked(h, MIN_LOT)
    d = h.svc.detail(aid, h.users["tom"])
    assert d["override_possible"] is True
    assert d["risk_blocks"][0]["rule_id"] == "R018" and d["risk_blocks"][0]["overridable"] is True
    n = next(n for n in h.svc.notifications(h.users["tom"]) if n["event_type"] == "risk.blocked")
    assert "override" in n["title"] and "approve anyway" in n["message"]
    with pytest.raises(ApprovalError) as e:
        h.approve(aid)
    assert any("override them first" in x for x in e.value.details)


def test_override_then_approve_and_hand_off_with_the_override(h):
    aid = blocked(h, MIN_LOT)
    out = override(h, aid, ["R018"])
    assert out["risk_decision"] == "REVIEW" and out["risk_overridden"] == ["R018"]
    assert h.risk.overrides_seen[-1] == {"rules": ["R018"], "by": "tom"}
    with pytest.raises(ApprovalError):                         # the overridden rule must still be acknowledged
        h.approve(aid, acknowledged_warnings=[])
    assert h.approve(aid)["status"] == "EXECUTION_PENDING"
    assert h.risk.overrides_seen[-1] == {"rules": ["R018"], "by": "tom"}   # the hand-off reassessment carries it
    assert len(FakeExecution(h).take()) == 1


def test_revalidation_keeps_the_override(h):
    aid = blocked(h, MIN_LOT)
    override(h, aid, ["R018"])
    assert h.svc.revalidate_risk(aid, h.users["tom"])["risk_decision"] == "REVIEW"
    assert h.risk.overrides_seen[-1]["rules"] == ["R018"]


def test_a_block_outside_the_limit_rules_cannot_be_overridden(h):
    aid = blocked(h, MIN_LOT, STALE)
    assert h.svc.detail(aid, h.users["tom"])["override_possible"] is False
    with pytest.raises(ApprovalError) as e:
        override(h, aid, ["R018", "R051"])
    assert e.value.code == "NOT_OVERRIDABLE"
    with pytest.raises(ApprovalError) as e:
        h.approve(aid)
    assert any("never be approved" in x for x in e.value.details)


def test_the_person_must_name_exactly_the_blocks_seen_on_the_current_version(h):
    aid = blocked(h, MIN_LOT)
    with pytest.raises(ApprovalError) as e:
        override(h, aid, [])
    assert e.value.code == "OVERRIDE_RULES_MISMATCH"
    with pytest.raises(ApprovalError) as e:
        override(h, aid, ["R018"], version=99)
    assert e.value.code == "VERSION_CHANGED"
    assert h.view(aid)["risk_decision"] == "BLOCK"


def test_only_people_who_can_approve_may_override(h):
    aid = blocked(h, MIN_LOT)
    with pytest.raises(ApprovalError) as e:
        override(h, aid, ["R018"], who="olly")                  # observer
    assert e.value.code == "FORBIDDEN"
    svc = h.service_principal(["approvals:view", "approvals:decide"])
    with pytest.raises(ApprovalError) as e:
        h.svc.override_risk(aid, svc, {"rules": ["R018"], "request_version": h.view(aid)["version"]})
    assert e.value.code == "FORBIDDEN"


def test_switch_off_restores_the_old_rule(tmp_path, m07_template_root):
    p = Policy()
    p.review.allow_risk_override = False
    h = H(tmp_path, m07_template_root, policy=p)
    aid = blocked(h, MIN_LOT)
    assert h.svc.detail(aid, h.users["tom"])["override_possible"] is False
    with pytest.raises(ApprovalError) as e:
        override(h, aid, ["R018"])
    assert e.value.code == "OVERRIDE_DISABLED"
    n = next(n for n in h.svc.notifications(h.users["tom"]) if n["event_type"] == "risk.blocked")
    assert "cannot be approved" in n["title"]
