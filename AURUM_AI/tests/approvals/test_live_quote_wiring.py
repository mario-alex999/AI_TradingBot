"""Module 07 reads the live broker price time through the shared MetaApi quote cache, only when MetaApi is configured."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from pydantic import SecretStr

import aurum.api.live_quotes as lq
from aurum.approvals.wiring import live_quote_time


def _settings(**over):
    base = dict(market_data_backend="metaapi", metaapi_live_quotes=True, metaapi_token=SecretStr("t"),
                metaapi_account_id="acc", metaapi_live_quote_seconds=2.0)
    base.update(over)
    return SimpleNamespace(**base)


def test_no_live_source_without_metaapi():
    assert live_quote_time(_settings(market_data_backend="mt5"), object()) is None
    assert live_quote_time(_settings(metaapi_live_quotes=False), object()) is None
    assert live_quote_time(_settings(metaapi_token=None), object()) is None


def test_reads_symbol_time_from_shared_cache(monkeypatch):
    at = datetime(2026, 12, 24, 13, 31, tzinfo=timezone.utc)

    class Cache:
        def get(self):
            return {"EURUSD": {"bid": 1.1, "ask": 1.1001, "ts_utc": at}}
    monkeypatch.setattr(lq, "shared_live_quotes", lambda settings, engine: Cache())
    get = live_quote_time(_settings(), object())
    assert get("EURUSD") == at
    assert get("GBPUSD") is None


def test_live_tick_reads_bid_ask_from_shared_cache(monkeypatch):
    from aurum.approvals.wiring import live_tick
    at = datetime(2026, 12, 24, 13, 31, tzinfo=timezone.utc)

    class Cache:
        def get(self):
            return {"EURUSD": {"bid": 1.1, "ask": 1.1001, "ts_utc": at}}
    monkeypatch.setattr(lq, "shared_live_quotes", lambda settings, engine: Cache())
    assert live_tick(_settings(market_data_backend="mt5"), object()) is None
    get = live_tick(_settings(), object())
    assert get("EURUSD")["ask"] == 1.1001
    assert get("GBPUSD") is None
