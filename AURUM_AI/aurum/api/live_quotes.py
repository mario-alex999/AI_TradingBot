"""Live quotes for the dashboard when the broker is reached through MetaApi (MARKET_DATA_BACKEND=metaapi).

The hosted worker stores prices only on each worker tick (about every 2 minutes), so stored quotes alone look frozen.
``LiveQuotes`` reads the current bid/ask straight from MetaApi, at most once every
``METAAPI_LIVE_QUOTE_SECONDS`` per server instance, and ``MarketQueries.quotes`` lays them over the stored quotes.
The quote stream polls every second, so the dashboard follows the broker within a few seconds.

These reads are optional, and they share MetaApi's rate limit with Module 09's checks before an approved trade is placed.
So when MetaApi answers 429 (rate limit) to any read in this server process, live quotes stand down for the time MetaApi
asks (at least 30 s, at most 5 minutes) and the dashboard shows the stored quotes meanwhile. A pass also stops at its first
429 instead of asking for the remaining symbols.

Read-only like the rest of Module 01: it only calls the GET ``current-price`` path of the MetaApi gateway, writes
nothing to the database, and keeps nothing but the last prices in memory. Any MetaApi problem is logged and the
stored quotes are shown unchanged.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.engine import Engine

from aurum.database.connection import session_scope
from aurum.database.models import Instrument
from aurum.database.repository import Repository

log = logging.getLogger(__name__)

RETRY_CONNECT_SECONDS = 60.0     # after a failed connection, wait this long before trying again
REQUEST_TIMEOUT_SECONDS = 5.0    # a live read must never hold the quote stream for long


def live_enabled(settings: Any) -> bool:
    return (getattr(settings, "market_data_backend", "mt5") == "metaapi"
            and bool(getattr(settings, "metaapi_live_quotes", False))
            and getattr(settings, "metaapi_token", None) is not None
            and bool(getattr(settings, "metaapi_account_id", None)))


class LiveQuotes:
    """Thread-safe, rate-limited cache of the latest MetaApi bid/ask per canonical symbol."""

    def __init__(self, settings: Any, engine: Engine, gateway_factory: Callable[[], Any] | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.settings = settings
        self.engine = engine
        self.interval = float(getattr(settings, "metaapi_live_quote_seconds", 5.0))
        self._factory = gateway_factory or self._default_factory
        self._clock = clock
        self._lock = threading.Lock()
        self._gw: Any = None
        self._symbols: dict[str, str] = {}          # canonical -> broker symbol
        self._ticks: dict[str, dict[str, Any]] = {}
        self._fetched_at: float | None = None
        self._failed_at: float | None = None

    def _default_factory(self) -> Any:
        from aurum.gateways.metaapi_gateway import MetaApiGateway
        gw = MetaApiGateway(self.settings)
        gw.api.timeout = min(gw.api.timeout, REQUEST_TIMEOUT_SECONDS)
        return gw

    def _broker_symbols(self) -> dict[str, str]:
        specs = {s["symbol"]: s for s in Repository(self.engine).latest_specs()}
        out: dict[str, str] = {}
        with session_scope(self.engine) as s:
            for inst in s.execute(select(Instrument)).scalars():
                if inst.is_available is False:
                    continue
                broker = specs.get(inst.symbol, {}).get("broker_symbol") or inst.broker_symbol or inst.symbol
                out[inst.symbol] = broker
        return out

    def _connect(self, now: float) -> Any:
        if self._gw is not None:
            return self._gw
        if self._failed_at is not None and now - self._failed_at < RETRY_CONNECT_SECONDS:
            return None
        try:
            gw = self._factory()
            gw.connect()
            self._symbols = self._broker_symbols()
            self._gw, self._failed_at = gw, None
            return gw
        except Exception as exc:  # noqa: BLE001 - live prices are a bonus; stored quotes still show
            self._failed_at = now
            log.warning("Live MetaApi quotes unavailable: %s", exc)
            return None

    def _drop(self) -> None:
        if self._gw is not None:
            try:
                self._gw.shutdown()
            except Exception:  # noqa: BLE001
                pass
        self._gw = None

    def get(self) -> dict[str, dict[str, Any]]:
        """``{symbol: {"bid", "ask", "ts_utc", "spread_points"}}``, refreshed at most once per interval."""
        with self._lock:
            now = self._clock()
            if self._fetched_at is not None and now - self._fetched_at < self.interval:
                return dict(self._ticks)
            from aurum.gateways.metaapi_gateway import RateLimitPause
            if RateLimitPause.remaining() > 0:
                return dict(self._ticks)   # MetaApi is rate limiting: leave its allowance to Module 09
            self._fetched_at = now
            gw = self._connect(now)
            if gw is None:
                return dict(self._ticks)
            failures = 0
            for symbol, broker in self._symbols.items():
                try:
                    t = gw.tick(broker)
                except Exception as exc:  # noqa: BLE001
                    if getattr(exc, "status", None) == 429:
                        log.warning("Live MetaApi quotes paused for %.0f s: MetaApi rate limit (429)",
                                    RateLimitPause.remaining())
                        return dict(self._ticks)   # keep the connection; ask again once the pause ends
                    failures += 1
                    log.warning("Live MetaApi quote for %s failed: %s", symbol, exc)
                    continue
                if t and t.get("bid") is not None:
                    self._ticks[symbol] = {"bid": t["bid"], "ask": t.get("ask"), "ts_utc": t["ts_utc"],
                                           "spread_points": t.get("spread_points")}
            if self._symbols and failures == len(self._symbols):
                self._drop()           # reconnect on the next refresh (account redeployed, token changed, ...)
                self._failed_at = now
            return dict(self._ticks)


_shared: LiveQuotes | None = None
_shared_lock = threading.Lock()


def shared_live_quotes(settings: Any, engine: Engine) -> LiveQuotes | None:
    """One cache per server process, so every open dashboard shares the same MetaApi reads."""
    global _shared
    if not live_enabled(settings):
        return None
    with _shared_lock:
        if _shared is None or _shared.engine is not engine:
            _shared = LiveQuotes(settings, engine)
        return _shared


__all__ = ["LiveQuotes", "live_enabled", "shared_live_quotes"]
