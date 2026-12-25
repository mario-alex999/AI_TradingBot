"""Collection alerts that clear themselves (thread "Stop false price collection alerts").

* Module 01: a candle save whose database connection dropped is tried again on a new connection before it is logged as
  failed.
* Notifications and Module 10: a failed collection step that later succeeded shows as recovered.
* /health: prices that stopped because the market is closed read "market_closed", not "disconnected".
* Hosted MetaApi feed: deal history read at most every METAAPI_HISTORY_SYNC_SECONDS; a closed instrument's candles
  checked every METAAPI_IDLE_CANDLE_CHECK_MINUTES.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from aurum.collectors.broker_feed import BrokerFeed
from aurum.database.connection import engine_from_settings, init_database, make_engine, session_scope
from aurum.database.models import DataCollectionLog, MarketCandle, MarketTick
from aurum.database.repository import Repository
from aurum.gateways.metaapi_gateway import MetaApiGateway
from aurum.gateways.mt5_gateway import MT5Gateway
from aurum.services.market_data_service import MarketDataService, is_connection_drop
from module01_helpers import TUESDAY, FakeMT5, make_rates
from test_metaapi_gateway import NOW, FakeMetaApi, settings_for


def _drop() -> OperationalError:
    return OperationalError("INSERT INTO market_candles", {}, Exception(
        "consuming input failed: server closed the connection unexpectedly"))


class FlakyRepo(Repository):
    """Drops the database connection on the first ``drops`` candle saves."""

    def __init__(self, engine, drops: int = 1, error: Exception | None = None):
        super().__init__(engine)
        self.drops, self.error, self.calls = drops, error, 0

    def upsert_candles(self, *a, **kw):
        self.calls += 1
        if self.calls <= self.drops:
            raise self.error or _drop()
        return super().upsert_candles(*a, **kw)


def _service(settings, repo):
    gw = MT5Gateway(settings, FakeMT5(rates={("EURUSD", FakeMT5.TIMEFRAME_H1): make_rates(TUESDAY, 30, 3600)}))
    gw.connect()
    svc = MarketDataService(settings, gw, repo)
    svc.sleep = lambda s: None
    return svc


def _logs(engine):
    with session_scope(engine) as s:
        return s.execute(select(DataCollectionLog).where(DataCollectionLog.event == "candles")).scalars().all()


# ----------------------------------------------------------------------------------- Module 01 retry
def test_a_dropped_database_connection_is_retried_and_the_save_succeeds(settings, eurusd):
    engine = make_engine("sqlite:///:memory:")
    init_database(engine)
    repo = FlakyRepo(engine, drops=1)
    summary = _service(settings, repo).run([eurusd], ["H1"], now_utc=TUESDAY + timedelta(days=2))
    assert [(r.status, r.stored) for r in summary.series] == [("success", 30)]
    assert repo.calls == 2 and len(repo.load_candles("EURUSD", "H1")) == 30
    log = _logs(engine)[0]
    assert log.status == "success" and "saved after 1 database reconnect" in log.message
    assert "server closed the connection" in log.details["db_reconnects"][0]


def test_a_second_drop_fails_the_step_and_says_it_was_retried(settings, eurusd):
    engine = make_engine("sqlite:///:memory:")
    init_database(engine)
    repo = FlakyRepo(engine, drops=2)
    summary = _service(settings, repo).run([eurusd], ["H1"], now_utc=TUESDAY + timedelta(days=2))
    assert summary.series[0].status == "failed" and repo.calls == 2
    assert "after 1 retry(ies) on a new database connection" in _logs(engine)[0].message


def test_other_errors_are_not_retried(settings, eurusd):
    engine = make_engine("sqlite:///:memory:")
    init_database(engine)
    repo = FlakyRepo(engine, drops=1, error=ValueError("bad candle"))
    summary = _service(settings, repo).run([eurusd], ["H1"], now_utc=TUESDAY + timedelta(days=2))
    assert summary.series[0].status == "failed" and repo.calls == 1
    assert _logs(engine)[0].message == "ValueError: bad candle"


def test_retries_can_be_turned_off(settings, eurusd):
    engine = make_engine("sqlite:///:memory:")
    init_database(engine)
    repo = FlakyRepo(engine, drops=1)
    off = settings.model_copy(update={"collection_db_retries": 0})
    assert _service(off, repo).run([eurusd], ["H1"], now_utc=TUESDAY + timedelta(days=2)).series[0].status == "failed"
    assert repo.calls == 1


def test_connection_drop_detection():
    assert is_connection_drop(_drop())
    assert not is_connection_drop(ValueError("x"))


# ----------------------------------------------------------------------------------- recovered alerts
def _log(engine, at, status, symbol="XAUUSD", tf="H4", message=None, event="candles"):
    with session_scope(engine) as s:
        s.add(DataCollectionLog(run_id="r", event=event, status=status, symbol=symbol, timeframe=tf, started_at=at,
                                finished_at=at, message=message))


def _queries(engine, settings):
    from aurum.api.system_queries import SystemQueries
    return SystemQueries(engine, settings)


@pytest.fixture()
def db(tmp_path):
    s = settings_for(tmp_path, market_data_backend="mt5")
    eng = engine_from_settings(s)
    init_database(eng)
    return eng, s


def test_a_failure_the_next_collection_made_good_is_shown_as_recovered(db):
    eng, s = db
    _log(eng, NOW - timedelta(minutes=40), "failed", message="OperationalError: server closed the connection unexpectedly")
    _log(eng, NOW - timedelta(minutes=30), "success")
    _log(eng, NOW - timedelta(minutes=20), "failed", symbol="EURUSD", tf="H1", message="no data returned by MT5")
    items = {n["title"]: n for n in _queries(eng, s).notifications(now=NOW) if n["category"] == "collection_failure"}
    rec = items["Collection recovered for XAUUSD H4"]
    assert rec["severity"] == "info" and rec["read"] is True and "succeeded since" in rec["message"]
    still = items["Collection failed for EURUSD H1"]
    assert still["severity"] == "warning" and still["read"] is False


def test_recovered_and_failed_notifications_keep_the_same_id(db):
    eng, s = db
    _log(eng, NOW - timedelta(minutes=40), "failed")
    before = [n["id"] for n in _queries(eng, s).notifications(now=NOW) if n["category"] == "collection_failure"]
    _log(eng, NOW - timedelta(minutes=30), "success")
    after = [n["id"] for n in _queries(eng, s).notifications(now=NOW) if n["category"] == "collection_failure"]
    assert before == after and len(after) == 1          # a read mark set by a person carries over


def test_module_10_does_not_degrade_module_01_for_a_recovered_failure(db):
    from aurum.monitoring.operations import Operations
    eng, s = db
    repo = Repository(eng)
    iid = repo.upsert_instrument("XAUUSD", "XAUUSDm", "metal", "Gold")
    with session_scope(eng) as ses:
        ses.add(MarketCandle(instrument_id=iid, timeframe="M5", ts_utc=NOW - timedelta(minutes=5), open=1, high=1, low=1,
                             close=1, is_complete=True, quality_status="valid", broker_symbol="XAUUSDm", mt5_time=0,
                             source="mt5", collection_run_id="r", ingested_at=NOW, updated_at=NOW))
    _log(eng, NOW - timedelta(minutes=40), "failed")
    ops = Operations(eng, s, clock=lambda: NOW)
    assert ops._m01(NOW)["status"] == "DEGRADED"
    _log(eng, NOW - timedelta(minutes=30), "success")
    m01 = ops._m01(NOW)
    assert m01["status"] == "HEALTHY" and m01["failed_24h"] == 1 and m01["unrecovered_24h"] == 0
    assert "1 of them recovered since" in m01["detail"]


# ----------------------------------------------------------------------------------- market closed
def _tick(eng, at):
    repo = Repository(eng)
    iid = repo.instrument_id("EURUSD") or repo.upsert_instrument("EURUSD", "EURUSDm", "forex", "EURUSD")
    with session_scope(eng) as ses:
        ses.add(MarketTick(instrument_id=iid, ts_utc=at, bid=1.1, ask=1.1001, broker_symbol="EURUSDm", mt5_time_msc=0,
                           source="mt5", collection_run_id="stream-pc", ingested_at=at))


def test_stale_prices_on_a_market_holiday_read_market_closed(db):
    from aurum.api.market_queries import MarketQueries
    eng, s = db
    tuesday = datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc)
    christmas = datetime(2026, 12, 25, 11, 0, tzinfo=timezone.utc)
    _tick(eng, tuesday - timedelta(hours=1))
    mq = MarketQueries(eng)
    assert mq.feed_state(300, christmas, market_open=False)["mt5"] == "market_closed"
    assert mq.feed_state(300, christmas, market_open=True)["mt5"] == "disconnected"
    assert mq.feed_state(300, christmas)["mt5"] == "disconnected"          # caller did not say: unchanged
    # "MT5 quotes are not updating" on an open Tuesday, but not on the holiday
    assert [n for n in _queries(eng, s).notifications(now=tuesday) if n["category"] == "mt5_disconnection"]
    assert not [n for n in _queries(eng, s).notifications(now=christmas) if n["category"] == "mt5_disconnection"]


def test_health_endpoint_says_market_closed_on_a_holiday(tmp_path):
    from fastapi.testclient import TestClient
    from aurum.api.app import create_app
    from cot_helpers import cot_cfg
    today = (datetime.now(timezone.utc) + timedelta(hours=2)).date().isoformat()    # the FX trading day running now
    s = settings_for(tmp_path, market_data_backend="mt5", monitoring_market_holidays=today)
    eng = engine_from_settings(s)
    init_database(eng)
    _tick(eng, datetime.now(timezone.utc) - timedelta(hours=3))
    with TestClient(create_app(s, cot_cfg(), eng)) as c:
        assert c.get("/api/v1/health").json()["mt5"] == "market_closed"


# ----------------------------------------------------------------------------------- MetaApi read less often
def _history_reads(fake):
    return sum(1 for r in fake.requests if "/history-deals/" in r.url.path)


def test_deal_history_is_read_at_most_every_five_minutes(tmp_path):
    s = settings_for(tmp_path)
    eng = engine_from_settings(s)
    init_database(eng)
    fake = FakeMetaApi()
    feed = lambda at: BrokerFeed(eng, s, gateway_factory=lambda st: MetaApiGateway(st, transport=httpx.MockTransport(fake)),  # noqa: E731
                                 clock=lambda: at)
    first = feed(NOW).run()
    assert first["account"]["pending"] == 1 and _history_reads(fake) == 1
    nxt = feed(NOW + timedelta(minutes=1)).run()
    assert nxt["account"]["history"] == "not due" and nxt["account"]["equity"] == 10025.5   # balance still fresh
    assert _history_reads(fake) == 1
    feed(NOW + timedelta(minutes=5, seconds=1)).run()
    assert _history_reads(fake) == 2


def test_a_closed_instrument_is_checked_for_candles_every_15_minutes(tmp_path):
    s = settings_for(tmp_path)
    eng = engine_from_settings(s)
    init_database(eng)
    repo = Repository(eng)
    for sym in ("EURUSD", "XAUUSD"):
        iid = repo.upsert_instrument(sym, sym + "m", "forex", sym)
        last = NOW - (timedelta(hours=3) if sym == "XAUUSD" else timedelta(minutes=20))
        with session_scope(eng) as ses:
            ses.add(MarketCandle(instrument_id=iid, timeframe="M5", ts_utc=last, open=1, high=1, low=1, close=1,
                                 is_complete=True, quality_status="valid", broker_symbol=sym + "m", mt5_time=0, source="mt5",
                                 collection_run_id="r", ingested_at=last, updated_at=last))
    feed = BrokerFeed(eng, s, clock=lambda: NOW)
    inst = feed._instruments()
    assert {i.symbol for i in feed._candles_due(inst, NOW, False)} == {"EURUSD", "XAUUSD"}
    _log(eng, NOW - timedelta(minutes=5), "success", symbol="XAUUSD", tf="M5")      # gold checked 5 min ago, nothing new
    _log(eng, NOW - timedelta(minutes=5), "success", symbol="EURUSD", tf="M5")
    assert {i.symbol for i in feed._candles_due(inst, NOW, False)} == {"EURUSD"}    # EURUSD is not quiet: still every pass
    assert {i.symbol for i in feed._candles_due(inst, NOW + timedelta(minutes=11), False)} == {"EURUSD", "XAUUSD"}
    assert {i.symbol for i in feed._candles_due(inst, NOW, True)} == {"EURUSD", "XAUUSD"}   # forced: all
