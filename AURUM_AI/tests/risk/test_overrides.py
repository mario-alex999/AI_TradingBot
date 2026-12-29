"""Human overrides of Module 06 limit blocks (rules.OVERRIDABLE). Only Module 07 passes ``overrides``, for a person who
reviewed the block; the proposal body can never carry one. Inputs are MOCKED (MemoryRiskData)."""
from __future__ import annotations

from datetime import timedelta

from risk_helpers import EURUSD_BUY, NOW, Harness, ids

from aurum.risk.calculator import Quote
from aurum.risk.money import D
from aurum.risk.rules import NOT_DISABLEABLE, OVERRIDABLE, RULES_BY_ID

US30_WIDE = {"symbol": "US30", "direction": "BUY", "entry": "44000.0", "stop_loss": "41000.0", "take_profit": "50000.0"}


def small(tmp_path):
    return Harness(tmp_path, balance=D(1000), equity=D(1000))


def test_overridable_set_is_limits_only():
    never = {"R001", "R002", "R003", "R010", "R011", "R012", "R013", "R014", "R019", "R030", "R031", "R032", "R033",
             "R035", "R037", "R047", "R050", "R051", "R060"}
    assert not never & set(OVERRIDABLE)
    assert all(rid in RULES_BY_ID and RULES_BY_ID[rid].severity == "HARD_BLOCK" for rid in OVERRIDABLE)
    assert OVERRIDABLE["R041"] == frozenset({"TOTAL_OPEN_RISK"})          # never an unbounded open risk
    assert "R060" in NOT_DISABLEABLE


def test_min_lot_block_is_marked_overridable(tmp_path):
    r = small(tmp_path).assess(US30_WIDE)
    assert r["decision"] == "BLOCK" and ids(r, "rule_violations") == ["R018"]
    assert r["rule_violations"][0]["overridable"] is True
    assert r["module_07"]["override_possible"] is True and r["module_07"]["overridable_blocks"] == ["R018"]
    assert r["final_volume"] is None


def test_override_of_min_lot_trades_the_minimum_lot_as_review(tmp_path):
    h = small(tmp_path)
    r = h.svc.assess(dict(US30_WIDE), "module_07", None, "ov-1", overrides={"rules": ["R018"], "by": "nyx"})
    # trading the minimum lot shows the real size, which breaks more limits: each is shown, and each is overridable
    assert r["decision"] == "BLOCK" and "R018" in ids(r, "warnings")
    more = ids(r, "rule_violations")
    assert more and r["module_07"]["override_possible"] is True and set(more) <= set(r["module_07"]["overridable_blocks"])
    h.svc.set_assessment_state(r["assessment_id"], "cancelled", "test", "replaced", None)
    r = h.svc.assess(dict(US30_WIDE), "module_07", None, "ov-1b", overrides={"rules": ["R018", *more], "by": "nyx"})
    assert r["decision"] == "REVIEW", r["rule_violations"]
    w = next(x for x in r["warnings"] if x["rule_id"] == "R018")
    assert w["overridden"] is True and w["evidence"]["overridden_by"] == "nyx" and "Overridden by nyx" in w["message"]
    assert D(r["final_volume"]) > 0 and D(r["risk_pct"]) > D("0.5")        # the real, larger risk is shown
    assert r["overrides"]["by"] == "nyx" and r["overrides"]["applied"] == sorted(["R018", *more])


def test_override_never_covers_a_hard_block_outside_the_set(h):
    h.data.quotes["EURUSD"] = Quote(D("1.10000"), D("1.10012"), NOW - timedelta(minutes=30), "test")
    r = h.svc.assess(dict(EURUSD_BUY), "module_07", None, "ov-2", overrides={"rules": ["R051"], "by": "nyx"})
    assert r["decision"] == "BLOCK" and "R051" in ids(r, "rule_violations")
    assert r["rule_violations"][0]["overridable"] is False and r["module_07"]["override_possible"] is False


def test_override_of_one_rule_leaves_other_blocks(h):
    r = h.svc.assess({**EURUSD_BUY, "risk_pct": "5"}, "module_07", None, "ov-3", overrides={"rules": ["R016"], "by": "nyx"})
    assert r["decision"] == "BLOCK" and "R017" in ids(r, "rule_violations")
    r = h.svc.assess({**EURUSD_BUY, "risk_pct": "5"}, "module_07", None, "ov-4", overrides={"rules": ["R017"], "by": "nyx"})
    assert r["decision"] == "REVIEW" and "R017" in ids(r, "warnings")


def test_override_needs_a_person_and_never_comes_from_the_body(tmp_path):
    h = small(tmp_path)
    r = h.svc.assess(dict(US30_WIDE), "module_07", None, "ov-5", overrides={"rules": ["R018"], "by": ""})
    assert r["decision"] == "BLOCK"
    r = h.assess({**US30_WIDE, "overrides": {"rules": ["R018"], "by": "x"}}, key="ov-6")
    assert r["decision"] == "BLOCK"
