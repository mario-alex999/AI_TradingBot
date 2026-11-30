"""Event streams end themselves on serverless hosting instead of running into the platform's time limit."""
from __future__ import annotations

import asyncio

from aurum.api import sse


class FakeRequest:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}


def test_limit_defaults_to_serverless_only(monkeypatch):
    monkeypatch.delenv("SSE_MAX_SECONDS", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    assert sse.max_seconds() == 0.0
    monkeypatch.setenv("VERCEL", "1")
    assert sse.max_seconds() == sse.SERVERLESS_DEFAULT_SECONDS
    monkeypatch.setenv("SSE_MAX_SECONDS", "0")
    assert sse.max_seconds() == 0.0                       # explicit 0: no limit, even on Vercel
    monkeypatch.setenv("SSE_MAX_SECONDS", "40")
    assert sse.max_seconds() == 40.0
    monkeypatch.setenv("SSE_MAX_SECONDS", "nonsense")
    assert sse.max_seconds() == 0.0


def test_window_expires_and_sets_the_reconnect_delay():
    t = {"now": 100.0}
    w = sse.Window(limit=25, clock=lambda: t["now"])
    assert not w.expired() and w.retry_line == f"retry: {sse.SERVERLESS_RETRY_MS}\n\n"
    t["now"] = 125.0
    assert w.expired()
    unlimited = sse.Window(limit=0, clock=lambda: t["now"])
    t["now"] = 10_000.0
    assert not unlimited.expired() and unlimited.retry_line == f"retry: {sse.RETRY_MS}\n\n"


def test_resume_point_from_query_or_last_event_id():
    assert sse.resume_after(FakeRequest(), 7) == 7
    assert sse.resume_after(FakeRequest({"Last-Event-ID": "42"}), None) == 42
    assert sse.resume_after(FakeRequest({"Last-Event-ID": "x"}), None) is None
    assert sse.resume_after(FakeRequest(), None) is None


def test_quote_stream_ends_when_the_window_expires(monkeypatch):
    import aurum.api.routes.market as market_routes

    monkeypatch.setattr(market_routes, "STREAM_POLL_SECONDS", 0.0)

    class Quotes:
        def quotes(self, wanted):
            return []

    t = {"n": 0}

    def clock() -> float:
        t["n"] += 1
        return float(t["n"])

    async def connected() -> bool:
        return False                                      # the client never leaves: only the window can end the stream

    async def collect() -> list[str]:
        window = sse.Window(limit=3, clock=clock)
        return [c async for c in market_routes.quote_events(Quotes(), connected, None, window)]

    frames = asyncio.run(asyncio.wait_for(collect(), timeout=5))
    assert frames[0] == f"retry: {sse.SERVERLESS_RETRY_MS}\n\n"
