"""Early approval: a setup is usually found well before price reaches its entry, so the request can stay open until the
setup itself expires, a late approval reruns the Module 06 check at that moment instead of being refused, and the
reviewers are reminded once when the price comes near the entry.

The example behind this: a GBPUSD SELL on H1 whose request closed after 60 minutes unanswered, while price reached the
entry an hour later and the setup was still valid for another six hours.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from m07_harness import H
from test_price_levels import FakePrices

from aurum.approvals.policy import Policy
from aurum.approvals.service import ApprovalError

# the harness idea: BUY EURUSD H1, entry 1.10010, stop-loss 1.09810 (distance 0.00200), idea expires after 2 hours


def _policy(**review) -> Policy:
    p = Policy()
    p.expiry.until_idea_expiry = True
    p.review.auto_revalidate_on_approve = True
    p.review.near_entry_alert_fraction = Decimal("0.5")
    for k, v in review.items():
        setattr(p.review, k, v)
    return p


@pytest.fixture
def e(tmp_path, m07_template_root):
    world = H(tmp_path, m07_template_root, policy=_policy())
    world.svc.prices = FakePrices(world)
    yield world
    world.engine.dispose()


# ---- how long a request stays open ------------------------------------------------------------------------------------------
def test_request_stays_open_until_the_idea_expires(e):
    from datetime import datetime
    v = e.view(e.ingest(1)["approval_id"])
    assert datetime.fromisoformat(str(v["expires_at"])) - e.clock() == timedelta(hours=2)   # not the 60-minute H1 window
    assert "open until the setup expires" in v["status_reason"]


def test_default_policy_keeps_the_timeframe_window(h):
    from datetime import datetime
    v = h.view(h.ingest(1)["approval_id"])
    assert datetime.fromisoformat(str(v["expires_at"])) - h.clock() == timedelta(minutes=60)


def test_max_minutes_still_caps_the_request():
    p = _policy()
    p.expiry.max_minutes = 30
    from datetime import UTC, datetime
    now = datetime(2026, 12, 28, 4, 0, tzinfo=UTC)
    end, why = p.expires_at(now, "H1", "GBPUSD", "s", now + timedelta(hours=8))
    assert end == now + timedelta(minutes=30) and "at most 30 min" in why
    p.expiry.high_volatility_minutes = 10
    end, _ = p.expires_at(now, "H1", "GBPUSD", "s", now + timedelta(hours=8), high_volatility=True)
    assert end == now + timedelta(minutes=10)


def test_still_expires_when_the_idea_does(e):
    aid = e.ingest(1)["approval_id"]
    e.clock.advance(hours=2, seconds=1)
    e.svc.expire_due()
    assert e.view(aid)["status"] == "EXPIRED"


# ---- a late approval --------------------------------------------------------------------------------------------------------
def test_late_approval_reruns_module06_and_goes_through(e):
    aid = e.ingest(1)["approval_id"]
    body = e.approve_body(aid)                      # what the person saw when the request arrived
    before = e.view(aid)["risk_assessment_id"]
    e.clock.advance(minutes=90)                     # far beyond risk_max_age_seconds (300 s)
    out = e.svc.approve(aid, e.users["tom"], body)
    assert out["status"] in ("APPROVED", "EXECUTION_PENDING")
    after = e.view(aid)
    assert after["risk_assessment_id"] != before and before in e.risk.cancelled
    assert e.risk.calls.count("assess") >= 2


def test_late_approval_refused_when_the_size_changed(e):
    aid = e.ingest(1)["approval_id"]
    body = e.approve_body(aid)
    e.clock.advance(minutes=30)
    e.risk.volume = "0.05"                          # Module 06 now allows less
    with pytest.raises(ApprovalError) as err:
        e.svc.approve(aid, e.users["tom"], body)
    assert err.value.code == "APPROVAL_CHECKS_FAILED"
    assert any("do not match" in p for p in err.value.details)
    v = e.view(aid)
    assert v["status"] in ("PENDING", "UNDER_REVIEW") and Decimal(str(v["position_size"])) == Decimal("0.05")


def test_late_approval_refused_when_module06_now_blocks(e):
    aid = e.ingest(1)["approval_id"]
    body = e.approve_body(aid)
    e.clock.advance(minutes=30)
    e.risk.decision = "BLOCK"
    with pytest.raises(ApprovalError) as err:
        e.svc.approve(aid, e.users["tom"], body)
    assert err.value.code == "APPROVAL_CHECKS_FAILED"
    assert e.view(aid)["risk_decision"] == "BLOCK"


def test_late_approval_needs_new_warnings_acknowledged(e):
    aid = e.ingest(1)["approval_id"]
    body = e.approve_body(aid)
    e.clock.advance(minutes=30)
    e.risk.decision = "REVIEW"
    e.risk.warnings = [{"rule_id": "R050", "name": "News", "message": "High-impact news soon (test)."}]
    with pytest.raises(ApprovalError) as err:
        e.svc.approve(aid, e.users["tom"], body)
    assert any("Acknowledge" in p for p in err.value.details)


def test_fresh_assessment_is_not_redone(e):
    aid = e.ingest(1)["approval_id"]
    e.clock.advance(seconds=60)
    e.approve(aid)
    assert e.risk.calls.count("assess") == 2        # intake + handoff only: no extra revalidation


def test_without_the_switch_a_late_approval_is_refused(tmp_path, m07_template_root):
    p = _policy(auto_revalidate_on_approve=False)
    world = H(tmp_path, m07_template_root, policy=p)
    try:
        aid = world.ingest(1)["approval_id"]
        body = world.approve_body(aid)
        world.clock.advance(minutes=10)
        with pytest.raises(ApprovalError) as err:
            world.svc.approve(aid, world.users["tom"], body)
        assert any("older than 300 s" in x for x in err.value.details)
    finally:
        world.engine.dispose()


# ---- near-entry reminder ----------------------------------------------------------------------------------------------------
def _near(e):
    return [n for n in e.svc.notifications(e.users["alice"]) if n["title"].startswith("Price near entry")]


def test_reminder_once_when_price_nears_the_entry(e):
    aid = e.ingest(1)["approval_id"]
    e.svc.prices.bid, e.svc.prices.ask = Decimal("1.10190"), Decimal("1.10200")   # 0.00190 above: 0.95 x stop distance
    assert e.svc.expire_due()["near_entry"] == 0 and not _near(e)
    e.svc.prices.bid, e.svc.prices.ask = Decimal("1.10100"), Decimal("1.10110")   # 0.00100 above: 0.5 x
    assert e.svc.expire_due()["near_entry"] == 1
    assert e.svc.expire_due()["near_entry"] == 0                                  # once per request
    notes = _near(e)
    assert len(notes) == 1 and "1.10110" in notes[0]["message"]
    assert e.view(aid)["status"] == "PENDING"                                     # notification only


def test_no_reminder_when_switched_off_or_decided(tmp_path, m07_template_root):
    world = H(tmp_path, m07_template_root, policy=_policy(near_entry_alert_fraction=Decimal(0)))
    world.svc.prices = FakePrices(world)
    try:
        world.ingest(1)
        world.svc.prices.bid, world.svc.prices.ask = Decimal("1.10000"), Decimal("1.10010")
        assert world.svc.expire_due()["near_entry"] == 0
    finally:
        world.engine.dispose()


def test_reminder_skips_approved_requests(e):
    aid = e.ingest(1)["approval_id"]
    e.approve(aid)
    e.svc.prices.bid, e.svc.prices.ask = Decimal("1.10000"), Decimal("1.10010")
    assert e.svc.expire_due()["near_entry"] == 0


def test_dashboard_round_trip_of_the_policy_keeps_every_value():
    """Settings > Approval timing sends the camelCase policy it read back through PUT /approvals/policy."""
    import json

    from aurum.api.app import camelize
    from aurum.api.routes.risk import snake
    p = Policy()
    p.expiry.by_symbol = {"XAUUSD": 30}
    shown = json.loads(json.dumps(camelize(p.dump())))
    shown["expiry"]["untilIdeaExpiry"] = True
    shown["review"]["autoRevalidateOnApprove"] = True
    shown["review"]["nearEntryAlertFraction"] = "0.5"
    back = Policy.model_validate(snake(shown))
    assert back.expiry.until_idea_expiry and back.review.auto_revalidate_on_approve
    assert back.review.near_entry_alert_fraction == Decimal("0.5")
    assert back.expiry.by_symbol == {"XAUUSD": 30} and back.expiry.by_timeframe == p.expiry.by_timeframe
    assert back.notifications.channels == p.notifications.channels and back.management == p.management
