"""Builds ApprovalService with the real module adapters. Shared by the API and the CLI so both behave the same."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from aurum.approvals.gateways import AccountMirrorPositions, InProcessRiskGateway, MarketPrices, Module04Evidence, Module05Source
from aurum.approvals.service import ApprovalService


def lazy(factory: Callable[[], Any]) -> Callable[[], Any]:
    holder: dict[str, Any] = {}

    def get() -> Any:
        if "v" not in holder:
            holder["v"] = factory()
        return holder["v"]
    return get


def build_service(engine: Any, settings: Any, risk: Callable[[], Any] | None = None, decision: Callable[[], Any] | None = None,
                  intelligence: Callable[[], Any] | None = None) -> ApprovalService:
    if intelligence is None:
        def _intel() -> Any:
            from aurum.market_intelligence.service import MarketIntelligenceService
            return MarketIntelligenceService(settings, engine)
        intelligence = lazy(_intel)
    if risk is None:
        def _risk() -> Any:
            from aurum.risk.service import RiskService
            return RiskService(engine, settings, intelligence_service=intelligence())
        risk = lazy(_risk)
    if decision is None:
        def _decision() -> Any:
            from aurum.decision.service import DecisionService
            return DecisionService(settings, engine, intelligence=intelligence())
        decision = lazy(_decision)

    def quote(symbol: str, now: datetime) -> Any:
        return risk().data.quote(symbol, now)

    return ApprovalService(engine, settings, InProcessRiskGateway(risk), Module05Source(decision), Module04Evidence(intelligence),
                           AccountMirrorPositions(engine, quote), live_quote=live_quote_time(settings, engine),
                           prices=MarketPrices(engine, quote, live_tick(settings, engine), lambda symbol: risk().data.spec(symbol)))


def live_tick(settings: Any, engine: Any) -> Callable[[str], dict[str, Any] | None] | None:
    """With MARKET_DATA_BACKEND=metaapi (and METAAPI_LIVE_QUOTES on), the live broker bid/ask for a symbol
    (``{"bid", "ask", "ts_utc", ...}``) from the shared, rate-limited MetaApi cache; None otherwise."""
    from aurum.api.live_quotes import live_enabled, shared_live_quotes
    if not live_enabled(settings):
        return None

    def get(symbol: str) -> dict[str, Any] | None:
        live = shared_live_quotes(settings, engine)
        return live.get().get(symbol) if live is not None else None
    return get


def live_quote_time(settings: Any, engine: Any) -> Callable[[str], datetime | None] | None:
    """With MARKET_DATA_BACKEND=metaapi (and METAAPI_LIVE_QUOTES on), the time of the live broker price for a symbol,
    read through the shared, rate-limited MetaApi cache the dashboard quotes use (read-only GET current-price).
    None otherwise, so the approval freshness check uses the stored quotes only."""
    from aurum.api.live_quotes import live_enabled, shared_live_quotes
    if not live_enabled(settings):
        return None

    def get(symbol: str) -> datetime | None:
        live = shared_live_quotes(settings, engine)
        tick = live.get().get(symbol) if live is not None else None
        return tick.get("ts_utc") if tick else None
    return get
