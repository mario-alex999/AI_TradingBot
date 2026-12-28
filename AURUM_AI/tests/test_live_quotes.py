"""Live MetaApi quotes laid over stored quotes, and future-dated ticks kept out of "latest price".

Uses the stored fixture from test_market_api and a fake gateway; nothing reaches MetaApi.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from aurum.api.live_quotes import LiveQuotes, live_enabled, shared_live_quotes
from aurum.api.market_queries import MarketQueries
from aurum.config import Settings
from aurum.database.repository import Repository
from test_market_api import engine  # noqa: F401  (fixture)


class FakeGateway:
    def __init__(self, prices, fail=False, connect_fail=False):
        self.prices, self.fail, self.connect_fail = prices, fail, connect_fail
        self.calls: list[str] = []
        self.connects = 0
        self.closed = False

    def connect(self):
        self.connects += 1
        if self.connect_fail:
            raise RuntimeError("account undeployed")

    def shutdown(self):
        self.closed = True

    def tick(self, broker_symbol):
        self.calls.append(broker_symbol)
        if self.fail:
            raise RuntimeError("timeout")
        p = self.prices.get(broker_symbol)
        if p is None:
            return None
        return {"bid": p[0], "ask": p[1], "ts_utc": datetime.now(timezone.utc), "spread_points": 7.0}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _live(eng, settings, gw, clock=None):
    return LiveQuotes(settings, eng, gateway_factory=lambda: gw, clock=clock or Clock())


def test_future_dated_tick_is_not_the_latest_quote(engine):  # noqa: F811
    eng, _ = engine
    repo = Repository(eng)
    eur = repo.upsert_instrument("EURUSD", "EURUSDm", "forex", "Euro vs US Dollar")
    now = datetime.now(timezone.utc)
    repo.upsert_tick(eur, {"ts_utc": now + timedelta(hours=1), "bid": 9.9, "ask": 9.91, "spread_points": 1,
                           "broker_symbol": "EURUSDm", "mt5_time_msc": 3}, "feed-x")
    mq = MarketQueries(eng)
    q = {x["symbol"]: x for x in mq.quotes()}
    assert q["EURUSD"]["bid"] == pytest.approx(1.105)
    assert mq.latest_tick_time() < now + timedelta(minutes=2)


def test_live_price_replaces_the_stored_tick(engine):  # noqa: F811
    eng, settings = engine
    gw = FakeGateway({"EURUSDm": (1.2001, 1.2003), "XAUUSDm": (2700.0, 2700.4)})
    q = {x["symbol"]: x for x in MarketQueries(eng, live=_live(eng, settings, gw)).quotes()}
    assert q["EURUSD"]["bid"] == 1.2001 and q["EURUSD"]["ask"] == 1.2003
    assert q["XAUUSD"]["bid"] == 2700.0
    assert q["XAUUSD"]["status"] == "open"      # the stored gold tick was 3 h old; the live one is fresh
    assert q["EURUSD"]["spread"] == 7.0
    assert set(gw.calls) == {"EURUSDm", "XAUUSDm"}


def test_live_reads_are_rate_limited_and_shared(engine):  # noqa: F811
    eng, settings = engine
    gw, clock = FakeGateway({"EURUSDm": (1.2, 1.2002)}), Clock()
    live = _live(eng, settings, gw, clock)
    live.get()
    live.get()
    assert gw.calls.count("EURUSDm") == 1       # second call inside the interval uses the cache
    clock.t += live.interval
    live.get()
    assert gw.calls.count("EURUSDm") == 2
    assert gw.connects == 1                      # one connection, kept for later reads


def test_metaapi_failure_falls_back_to_stored_quotes(engine):  # noqa: F811
    eng, settings = engine
    clock = Clock()
    gw = FakeGateway({}, connect_fail=True)
    live = _live(eng, settings, gw, clock)
    q = {x["symbol"]: x for x in MarketQueries(eng, live=live).quotes()}
    assert q["EURUSD"]["bid"] == pytest.approx(1.105)
    clock.t += live.interval
    live.get()
    assert gw.connects == 1                      # waits before trying to connect again


def test_all_reads_failing_drops_the_connection(engine):  # noqa: F811
    eng, settings = engine
    gw = FakeGateway({}, fail=True)
    live = _live(eng, settings, gw)
    assert live.get() == {}
    assert gw.closed


def test_live_quotes_only_with_metaapi_backend(tmp_path):
    base = dict(_env_file=None, database_url=f"sqlite:///{(tmp_path / 'x.db').as_posix()}")
    assert not live_enabled(Settings(**base))
    assert not live_enabled(Settings(**base, market_data_backend="metaapi"))   # no token
    on = Settings(**base, market_data_backend="metaapi", metaapi_token="t" * 20, metaapi_account_id="abcdef123")
    assert live_enabled(on)
    assert not live_enabled(Settings(**base, market_data_backend="metaapi", metaapi_token="t" * 20,
                                     metaapi_account_id="abcdef123", metaapi_live_quotes=False))
    assert shared_live_quotes(Settings(**base), None) is None


class RateLimited(Exception):
    status = 429


def test_a_rate_limit_stops_the_pass_and_pauses_live_reads(engine):  # noqa: F811
    """Live quotes are optional: at MetaApi's first 429 they stand down so Module 09's checks get the allowance."""
    from aurum.gateways.metaapi_gateway import RateLimitPause
    eng, settings = engine
    gw, clock = FakeGateway({"EURUSDm": (1.2, 1.2002), "XAUUSDm": (2700.0, 2700.4)}), Clock()
    live = _live(eng, settings, gw, clock)
    live.get()
    reads = len(gw.calls)

    def limited(broker_symbol):
        gw.calls.append(broker_symbol)
        RateLimitPause.note(60)                  # what the gateway does on a 429
        raise RateLimited("MetaApi rate limit reached (429)")
    gw.tick = limited
    clock.t += live.interval
    assert live.get()["EURUSD"]["bid"] == 1.2    # the last live prices stay
    assert len(gw.calls) == reads + 1            # stopped at the first 429; the other symbol was not asked
    clock.t += live.interval
    live.get()
    assert len(gw.calls) == reads + 1            # paused: nothing is read until the pause ends
    assert not gw.closed                         # the connection is kept for after the pause
    RateLimitPause.clear()
    clock.t += live.interval
    live.get()
    assert len(gw.calls) == reads + 2


def test_live_quotes_default_to_one_read_every_five_seconds():
    assert Settings.model_fields["metaapi_live_quote_seconds"].default == 5
