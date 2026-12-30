"""Policy ``intake``: at most N new Module 05 ideas a day, a final score strictly above the minimum, and a reward-to-risk
of at least 1:3 (also checked at approval, so a changed version or a risk override cannot approve a trade below it)."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from aurum.approvals import intake
from aurum.approvals.policy import IntakePolicy, Policy


def cand(n, clock, *, confidence=70.0, rr=3.2, symbol="EURUSD"):
    now = clock()
    return {"candidate_uid": f"c-{n}", "symbol": symbol, "direction": "BUY", "entry_low": 1.1000, "entry_high": 1.1002,
            "stop_loss": 1.0980, "take_profit": round(1.1001 + rr * 0.0021, 5), "risk_reward": rr, "confidence": confidence,
            "grade": "B", "timeframe": "H1", "template": "order_block_continuation", "as_of": now.isoformat(),
            "expires_at": (now + timedelta(hours=4)).isoformat(), "input_hash": "0" * 32, "status": "new"}


class Ideas:
    def __init__(self, rows):
        self.rows = rows

    def active_candidates(self):
        return list(self.rows)

    def candidate(self, uid):
        return next((r for r in self.rows if r["candidate_uid"] == uid), None)

    def evidence(self, uid): return []
    def ai_review(self, uid): return None
    def gates(self, uid): return []
    def feedback(self, *a): return "applied"


def test_shipped_seed_has_the_limits_nyx_asked_for():
    from aurum.approvals.policy import load_seed
    from aurum.approvals.service import _default_seed_path
    p = load_seed(_default_seed_path()).intake
    assert (p.max_ideas_per_day, p.min_score, p.min_risk_reward) == (5, Decimal(60), Decimal(3))
    assert IntakePolicy() == p.model_copy(update={"day_timezone": "UTC"})      # code defaults match the seed
    with pytest.raises(ValueError):
        IntakePolicy(day_timezone="Mars/Olympus")


def test_score_must_be_strictly_above_the_minimum(h):
    h.svc.ideas = Ideas([cand(1, h.clock, confidence=60.0), cand(2, h.clock, confidence=60.1, symbol="GBPUSD")])
    out = h.svc.sync_module05()
    assert out["ingested"] == 1 and out["filtered"] == 1
    with pytest.raises(intake.IdeaFiltered) as e:
        h.svc.ingest_candidate(cand(1, h.clock, confidence=60.0))
    assert e.value.code == "SCORE_TOO_LOW"


def test_reward_to_risk_below_one_to_three_is_never_sent(h):
    h.svc.ideas = Ideas([cand(1, h.clock, rr=2.99), cand(2, h.clock, rr=3.0, symbol="GBPUSD")])
    assert h.svc.sync_module05()["ingested"] == 1
    with pytest.raises(intake.IdeaFiltered) as e:
        h.svc.ingest_candidate(cand(1, h.clock, rr=2.99))
    assert e.value.code == "RR_BELOW_MINIMUM"


def test_five_a_day_best_first_and_one_idea_counts_once(h):
    rows = [cand(i, h.clock, confidence=61.0 + i) for i in range(7)]
    h.svc.ideas = Ideas(rows)
    out = h.svc.sync_module05()
    assert out["ingested"] == 5 and out["filtered"] == 2
    assert h.svc.ideas_taken_today() == 5
    from aurum.approvals.db_models import TradeIdea
    with h.svc.repo.read() as s:
        taken = {i.idea_id for i in s.query(TradeIdea).all()}
    assert taken == {f"c-{i}" for i in range(2, 7)}             # the two lowest scores waited
    # the filter is audited once per reason, not on every worker tick
    h.svc.sync_module05()
    rows_audit = [a for a in h.svc.audit_log(h.users["alice"], limit=500)["items"] if a["action"] == "idea.filtered_at_intake"]
    assert len(rows_audit) == 2
    # a new day frees the limit for ideas that are still live
    h.clock.advance(hours=24)
    for r in rows:
        r["expires_at"] = (h.clock() + timedelta(hours=4)).isoformat()
    assert h.svc.sync_module05()["ingested"] == 2


def test_limit_off_when_zero(tmp_path, m07_template_root):
    from m07_harness import H
    world = H(tmp_path, m07_template_root, policy=Policy(intake=IntakePolicy(max_ideas_per_day=0)))
    world.svc.ideas = Ideas([cand(i, world.clock) for i in range(8)])
    assert world.svc.sync_module05()["ingested"] == 8
    world.engine.dispose()


def test_approval_refused_below_one_to_three_whatever_the_risk_decision(h):
    # an idea that reached Module 07 another way (or a changed version) with a 2.5R target
    aid = h.ingest(1, take_profits=["1.10510"])["approval_id"]
    from aurum.approvals.service import ApprovalError
    with pytest.raises(ApprovalError) as e:
        h.svc.approve(aid, h.users["alice"], h.approve_body(aid))
    assert any("below the minimum 1:3" in d for d in e.value.details)
    aid3 = h.ingest(2)["approval_id"]                            # 3.0R passes
    assert h.svc.approve(aid3, h.users["alice"], h.approve_body(aid3))["status"] in ("APPROVED", "EXECUTION_PENDING")


class Quote:
    """CONTROLLED current price for the room-to-stop filter."""

    def __init__(self, h, bid, ask, age_seconds=3):
        self.h, self.bid, self.ask, self.age = h, Decimal(bid), Decimal(ask), timedelta(seconds=age_seconds)

    def current(self, symbol, now, max_age_seconds=None, prefer_live=False):
        return {"bid": self.bid, "ask": self.ask, "at": self.h.clock() - self.age, "source": "test"}


# cand(): BUY, entry zone mid-point 1.1001, stop 1.0980 -> stop distance 0.0021; half of it left = ask 1.09915


def test_idea_with_price_already_next_to_the_stop_is_not_sent(h):
    assert IntakePolicy().min_stop_room_fraction == Decimal("0.5")
    h.svc.prices = Quote(h, "1.09870", "1.09880")                 # ask 0.0008 above the stop: 38% of the distance left
    h.svc.ideas = Ideas([cand(1, h.clock)])
    out = h.svc.sync_module05()
    assert out["ingested"] == 0 and out["filtered"] == 1
    with pytest.raises(intake.IdeaFiltered) as e:
        h.svc.ingest_candidate(cand(1, h.clock))
    assert e.value.code == "TOO_CLOSE_TO_STOP" and "38%" in e.value.message and "minimum 50%" in e.value.message
    # the idea is not dropped: once the price moves back away from the stop it is sent on a later tick
    h.svc.prices = Quote(h, "1.09990", "1.10000")
    assert h.svc.sync_module05()["ingested"] == 1


def test_idea_with_price_already_past_the_stop_is_not_sent(h):
    h.svc.prices = Quote(h, "1.09770", "1.09780")
    with pytest.raises(intake.IdeaFiltered) as e:
        h.svc.ingest_candidate(cand(1, h.clock))
    assert e.value.code == "TOO_CLOSE_TO_STOP" and "already past the stop-loss" in e.value.message


def test_sell_uses_the_bid_and_enough_room_passes(h):
    sell = cand(1, h.clock) | {"direction": "short", "entry_low": 1.1000, "entry_high": 1.1002, "stop_loss": 1.1022,
                               "take_profit": 1.0938}
    h.svc.ideas = Ideas([sell])
    h.svc.prices = Quote(h, "1.10120", "1.10200")                 # bid leaves 0.0010/0.0021 = 48%; the ask is irrelevant
    with pytest.raises(intake.IdeaFiltered):
        h.svc.ingest_candidate(sell)
    h.svc.prices = Quote(h, "1.10100", "1.10300")                 # bid leaves 57%
    assert h.svc.ingest_candidate(sell)["approval_id"]


def test_no_fresh_price_or_switched_off_does_not_hold_the_idea_back(h, tmp_path, m07_template_root):
    h.svc.ideas = Ideas([cand(1, h.clock)])
    h.svc.prices = Quote(h, "1.09870", "1.09880", age_seconds=3600)   # stale
    assert h.svc.ingest_candidate(cand(1, h.clock))["approval_id"]
    from m07_harness import H
    (tmp_path / "off").mkdir()
    world = H(tmp_path / "off", m07_template_root, policy=Policy(intake=IntakePolicy(min_stop_room_fraction=0)))
    world.svc.ideas = Ideas([cand(1, world.clock)])
    world.svc.prices = Quote(world, "1.09870", "1.09880")
    assert world.svc.ingest_candidate(cand(1, world.clock))["approval_id"]
    world.engine.dispose()
