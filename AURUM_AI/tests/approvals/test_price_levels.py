"""Module 07 closes a request whose price already reached its stop-loss or take-profit before anyone approved it, and
shows the current price with its distance from the entry, stop and target on the approval screen.

The example behind this: a SELL LIMIT on EURUSD (entry 1.06970, stop 1.06996) whose bid was past the stop a minute after
the request opened. It stayed open, was approved seven minutes later, and only Module 09 refused it at the moment of sending.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from aurum.approvals.gateways import MarketPrices
from aurum.approvals.policy import Policy
from aurum.approvals.service import ApprovalError
from aurum.database.connection import session_scope
from aurum.database.models import Instrument, MarketTick
from m07_harness import H

# the harness idea: BUY EURUSD, entry 1.10010, stop-loss 1.09810, take-profit 1.10510


class FakePrices:
    """CONTROLLED price source: a current bid/ask and stored-tick crossings set by each test."""

    def __init__(self, h: H):
        self.h = h
        self.bid, self.ask = Decimal("1.10100"), Decimal("1.10110")
        self.age = timedelta(seconds=3)
        self.crossings: dict[tuple[str, bool], tuple[Decimal, datetime]] = {}
        self.fail = False
        self.calls: list[tuple] = []

    def current(self, symbol, now, max_age_seconds=None, prefer_live=False):
        self.calls.append(("current", symbol, prefer_live))
        if self.fail:
            raise RuntimeError("prices down (test)")
        if self.bid is None:
            return None
        return {"bid": self.bid, "ask": self.ask, "at": self.h.clock() - self.age, "source": "test"}

    def first_crossing(self, symbol, side, above, level, since, until):
        if self.fail:
            raise RuntimeError("prices down (test)")
        hit = self.crossings.get((side, above))
        if hit is None:
            return None
        price, at = hit
        ok = price >= level if above else price <= level
        return (price, at) if ok and since <= at <= until else None

    def pip_size(self, symbol):
        return Decimal("0.0001"), "pips"


@pytest.fixture
def p(h):
    h.svc.prices = FakePrices(h)
    return h.svc.prices


def test_open_request_closed_when_current_price_passes_the_stop(h, p):
    aid = h.ingest(1)["approval_id"]
    assessment = h.view(aid)["risk_assessment_id"]
    p.bid, p.ask = Decimal("1.09790"), Decimal("1.09800")         # ask at/below the BUY stop 1.09810
    out = h.svc.expire_due()
    assert out["price_closed"] == 1
    v = h.view(aid)
    assert v["status"] == "INVALIDATED"
    assert "stop-loss (1.09810" in v["status_reason"] and "nothing was sent" in v["status_reason"]
    assert assessment in h.risk.cancelled                              # Module 06 reservation freed
    notes = h.svc.notifications(h.users["alice"])
    assert any("reached its stop-loss" in n["title"] for n in notes)
    with pytest.raises(ApprovalError) as e:
        h.approve(aid)
    assert e.value.code == "NOT_PENDING"
    assert h.svc.expire_due()["price_closed"] == 0                     # repeatable: nothing left to close


def test_touch_in_stored_ticks_closes_even_if_price_came_back(h, p):
    aid = h.ingest(2)["approval_id"]
    h.clock.advance(minutes=1)
    p.crossings[("ask", False)] = (Decimal("1.09805"), h.clock() - timedelta(seconds=30))   # ask touched the stop
    h.clock.advance(minutes=5)                                       # price is back above the stop now
    assert h.svc.expire_due()["price_closed"] == 1
    v = h.view(aid)
    assert v["status"] == "INVALIDATED" and "ask 1.09805" in v["status_reason"]


def test_target_reached_before_the_entry_filled_closes_too(h, p):
    aid = h.ingest(3)["approval_id"]
    p.bid, p.ask = Decimal("1.10520"), Decimal("1.10530")         # ask beyond the take-profit 1.10510
    h.svc.close_dead_requests()
    v = h.view(aid)
    assert v["status"] == "INVALIDATED" and "take-profit" in v["status_reason"]


def test_closing_for_price_tells_module05_the_setup_played_out(h, p):
    # 28 Dec: a XAUUSD sell closed at its take-profit, but Module 05 kept reporting the finished setup for hours
    from aurum.approvals.db_models import TradeIdea
    from aurum.approvals.worker import Worker
    aid = h.ingest(11)["approval_id"]
    with h.svc.repo.write() as s:                    # pretend this idea came from Module 05
        i = s.get(TradeIdea, "idea-11")
        i.source, i.source_ref = "module05", "cand-11"
    p.bid, p.ask = Decimal("1.10520"), Decimal("1.10530")         # past the take-profit 1.10510
    assert h.svc.close_dead_requests()["closed"] == 1
    fb = h.svc.repo.events(0, 1000, event_type="module05.feedback")
    assert len(fb) == 1
    body = fb[0]["payload"]
    assert body["decision"] == "PLAYED_OUT" and body["reason_code"] == "take_profit" and "take-profit" in body["note"]
    applied = []
    w = Worker(h.svc, h.settings, ideas_feedback=lambda uid, d, actor, note: applied.append((uid, d, note)) or "applied",
               channels={}, http_post=lambda u, b: 200)
    w.module05_feedback()
    assert applied == [("cand-11", "PLAYED_OUT", body["note"])]
    assert h.svc.close_dead_requests()["closed"] == 0               # nothing new, no second event
    assert len(h.svc.repo.events(0, 1000, event_type="module05.feedback")) == 1


def test_module05_source_retires_a_played_out_candidate():
    from aurum.approvals.gateways import Module05Source
    calls = []
    svc = SimpleNamespace(retire=lambda uid, actor, note: calls.append((uid, actor, note)),
                          approve=None, reject=None)
    assert Module05Source(lambda: svc).feedback("c1", "PLAYED_OUT", "module07:system", "played out") == "applied"
    assert calls == [("c1", "module07:system", "played out")]
    assert Module05Source(lambda: svc).feedback("c1", "SOMETHING", "x", "y") == "not_applicable"


def test_sell_uses_the_bid_like_module09(h, p):
    aid = h.ingest(4, direction="SELL", entry="1.06970", stop_loss="1.06996", take_profits=["1.06633"])["approval_id"]
    p.bid, p.ask = Decimal("1.06990"), Decimal("1.07000")         # ask past the stop, bid not: Module 09 would still send
    assert h.svc.close_dead_requests()["closed"] == 0
    p.bid, p.ask = Decimal("1.06997"), Decimal("1.07007")         # the live example: bid 1.06997 past 1.06996
    assert h.svc.close_dead_requests()["closed"] == 1
    assert "bid 1.06997" in h.view(aid)["status_reason"]


def test_healthy_price_keeps_the_request_open_and_approvable(h, p):
    aid = h.ingest(5)["approval_id"]
    assert h.svc.expire_due()["price_closed"] == 0
    assert h.view(aid)["status"] == "PENDING"
    assert h.approve(aid)["status"] in ("APPROVED", "EXECUTION_PENDING")
    assert ("current", "EURUSD", True) in p.calls                    # the approval itself reads the freshest price


def test_approve_refuses_and_closes_a_dead_trade(h, p):
    aid = h.ingest(6)["approval_id"]
    p.bid, p.ask = Decimal("1.09700"), Decimal("1.09710")
    with pytest.raises(ApprovalError) as e:
        h.approve(aid)
    assert e.value.code == "PRICE_PASSED_LEVEL" and "stop-loss" in e.value.details[0]
    assert h.view(aid)["status"] == "INVALIDATED"
    assert not [x for x in h.svc.repo.events(0, 1000) if x["event_type"] == "trade.approved_for_execution"]


def test_policy_can_keep_the_request_open_but_approval_is_still_refused(tmp_path, m07_template_root):
    pol = Policy()
    pol.review.close_when_price_passes_levels = False
    h = H(tmp_path, m07_template_root, pol)
    h.svc.prices = p = FakePrices(h)
    aid = h.ingest(7)["approval_id"]
    p.bid, p.ask = Decimal("1.09700"), Decimal("1.09710")
    assert h.svc.expire_due()["price_closed"] == 0
    with pytest.raises(ApprovalError) as e:
        h.approve(aid)
    assert e.value.code == "APPROVAL_CHECKS_FAILED" and any("stop-loss" in d for d in e.value.details)
    assert h.view(aid)["status"] in ("PENDING", "UNDER_REVIEW")


def test_stale_or_missing_price_closes_nothing(h, p):
    aid = h.ingest(8)["approval_id"]
    p.bid, p.ask = Decimal("1.09700"), Decimal("1.09710")
    p.age = timedelta(minutes=10)                                    # too old to judge by
    assert h.svc.close_dead_requests()["closed"] == 0
    p.bid = None
    assert h.svc.close_dead_requests()["closed"] == 0
    p.fail = True
    assert h.svc.expire_due()["price_closed"] == 0                     # a price failure never stops expiry
    assert h.view(aid)["status"] == "PENDING"


def test_no_price_source_changes_nothing(h):
    aid = h.ingest(9)["approval_id"]
    assert h.svc.prices is None
    assert h.svc.expire_due()["price_closed"] == 0
    assert h.svc.price_view(aid, h.users["alice"])["state"] == "no_price"


def test_price_view_distances(h, p):
    aid = h.ingest(10)["approval_id"]
    p.bid, p.ask = Decimal("1.10100"), Decimal("1.10110")          # BUY: ask 1.10110, entry 1.10010
    v = h.svc.price_view(aid, h.users["alice"])
    assert v["price_side"] == "ask" and v["price"] == Decimal("1.10110") and v["fresh"] is True
    assert v["to_entry"] == Decimal("0.00100") and v["to_entry_pips"] == Decimal("10.0")
    assert v["to_stop_pips"] == Decimal("30.0") and v["to_target_pips"] == Decimal("40.0")
    assert v["state"] == "waiting_for_entry" and v["reached"] is None and v["age_seconds"] == 3
    p.bid, p.ask = Decimal("1.09990"), Decimal("1.10000")
    assert h.svc.price_view(aid, h.users["alice"])["state"] == "through_entry"
    p.bid, p.ask = Decimal("1.09790"), Decimal("1.09800")
    v = h.svc.price_view(aid, h.users["alice"])
    assert v["state"] == "stop_passed" and v["reached"]["level"] == "stop_loss" and v["to_stop"] < 0
    assert h.view(aid)["status"] == "PENDING"                         # viewing never changes the request
    p.age = timedelta(minutes=5)
    assert h.svc.price_view(aid, h.users["alice"])["state"] == "stale"


# ---- the real price source --------------------------------------------------------------------------------------------------
def _tick(s, iid, at, bid, ask):
    s.add(MarketTick(instrument_id=iid, ts_utc=at, bid=bid, ask=ask, broker_symbol="EURUSD", mt5_time_msc=int(at.timestamp() * 1000)))


def test_market_prices_first_crossing_and_newest_quote(h):
    t0 = datetime(2026, 12, 24, 13, 58, tzinfo=timezone.utc)
    with session_scope(h.engine) as s:
        inst = Instrument(symbol="EURUSD", broker_symbol="EURUSD", asset_class="forex")
        s.add(inst)
        s.flush()
        _tick(s, inst.id, t0 - timedelta(minutes=5), 1.07100, 1.07110)     # before the request: ignored
        _tick(s, inst.id, t0 + timedelta(minutes=1), 1.07014, 1.07024)
        _tick(s, inst.id, t0 + timedelta(minutes=2), 1.07022, 1.07032)
        _tick(s, inst.id, t0 + timedelta(minutes=3), 1.06950, 1.06960)
    stored_at = {"t": t0 + timedelta(minutes=3)}
    stored = lambda symbol, now: SimpleNamespace(bid=Decimal("1.06950"), ask=Decimal("1.06960"), at=stored_at["t"], source="module_01")
    live_tick = {"bid": 1.06980, "ask": 1.06990, "ts_utc": t0 + timedelta(minutes=4)}
    spec = lambda symbol: SimpleNamespace(digits=5, point=0.00001)
    mp = MarketPrices(h.engine, stored, lambda symbol: live_tick, spec)
    now = t0 + timedelta(minutes=4, seconds=5)
    hit = mp.first_crossing("EURUSD", "bid", True, Decimal("1.06996"), t0, now)
    assert hit == (Decimal("1.07014"), t0 + timedelta(minutes=1))
    assert mp.first_crossing("EURUSD", "bid", True, Decimal("1.08"), t0, now) is None
    assert mp.first_crossing("EURUSD", "bid", False, Decimal("1.06633"), t0, now) is None
    assert mp.first_crossing("GBPUSD", "bid", True, Decimal("1"), t0, now) is None
    # fresh stored quote, worker path: the live price is not even read
    q = mp.current("EURUSD", now, 120)
    assert q["source"] == "module_01"
    # approval screen / approve: the newer live price wins
    q = mp.current("EURUSD", now, 120, prefer_live=True)
    assert q["source"] == "broker_live" and q["bid"] == Decimal("1.0698")
    # a live price from the future is ignored
    live_tick["ts_utc"] = now + timedelta(hours=1)
    assert mp.current("EURUSD", now, 120, prefer_live=True)["source"] == "module_01"
    assert mp.pip_size("EURUSD") == (Decimal("0.00010"), "pips")
