"""MetaApi backend: the MT5 DEMO account read through MetaApi's cloud REST API (macOS / Linux / hosted API).

MetaApi is replaced by an httpx MockTransport that answers like its REST API; the database is a temporary SQLite file.
Nothing here reaches the network."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest
from sqlalchemy import select

from aurum.account.db_models import AccountDeal, AccountOrder, AccountSnapshot, TradeRecord
from aurum.collectors.broker_feed import BrokerFeed, enabled
from aurum.collectors.candle_collector import collect_candles
from aurum.config import InstrumentConfig, Settings
from aurum.database.connection import engine_from_settings, init_database, session_scope
from aurum.database.models import MarketCandle, MarketTick
from aurum.gateways import open_gateway
from aurum.gateways.metaapi_gateway import MetaApiGateway, MetaApiHttp
from aurum.gateways.mt5_gateway import MT5ConnectionError, MT5Gateway, NonDemoAccountError, ReadOnlyViolation

TOKEN = "metaapi-secret-token-123"
ACCOUNT = "acc-1234567890"
NOW = datetime(2026, 12, 15, 14, 2, 30, tzinfo=timezone.utc)      # a Tuesday: every market open
TF_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
PKG = Path(__file__).resolve().parent.parent / "aurum"


def iso(t: datetime) -> str:
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class FakeMetaApi:
    """Answers the MetaApi provisioning, client and market-data REST paths the gateway reads."""

    def __init__(self, account_type="ACCOUNT_TRADE_MODE_DEMO", state="DEPLOYED", status="CONNECTED",
                 investor=True, history=1500, symbols=("EURUSDm", "XAUUSDm", "GBPUSDm", "US30m"),
                 quote_shift=timedelta(0), candle_shift=timedelta(0)):
        self.quote_shift, self.candle_shift = quote_shift, candle_shift
        self.requests: list[httpx.Request] = []
        self.account_type, self.state, self.status, self.investor = account_type, state, status, investor
        self.history, self.symbols = history, set(symbols)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("auth-token") != TOKEN:
            return httpx.Response(401, json={"message": "bad token"})
        host, path = request.url.host, unquote(request.url.path)
        if host == "mt-provisioning-api-v1.agiliumtrade.agiliumtrade.ai":
            if path == "/users/current/servers/mt-client-api":
                return httpx.Response(200, json={"domain": "agiliumtrade.ai", "hostname": "mt-client-api-v1"})
            if path == f"/users/current/accounts/{ACCOUNT}":
                return httpx.Response(200, json={"_id": ACCOUNT, "state": self.state, "connectionStatus": self.status,
                                                 "region": "london", "type": "cloud-g2", "login": "12345678",
                                                 "server": "Exness-MT5Trial"})
            return httpx.Response(404, json={"message": "nope"})
        base = f"/users/current/accounts/{ACCOUNT}"
        assert path.startswith(base), path
        rest = path[len(base):]
        if host == "mt-client-api-v1.london.agiliumtrade.ai":
            return self._client(rest, request)
        if host == "mt-market-data-client-api-v1.london.agiliumtrade.ai":
            return self._candles(rest, request)
        return httpx.Response(404)

    def _client(self, rest: str, request: httpx.Request) -> httpx.Response:
        if rest == "/account-information":
            return httpx.Response(200, json={
                "platform": "mt5", "broker": "Exness Technologies Ltd", "currency": "USD", "server": "Exness-MT5Trial",
                "balance": 10000.0, "equity": 10025.5, "margin": 100.0, "freeMargin": 9925.5, "leverage": 200,
                "marginLevel": 10025.5, "tradeAllowed": False, "investorMode": self.investor, "login": 12345678,
                "credit": 0, "name": "Demo", "type": self.account_type})
        if rest == "/server-time":
            return httpx.Response(200, json={"time": iso(NOW), "brokerTime": "2026-12-15 16:02:30.000"})
        m = re.fullmatch(r"/symbols/([^/]+)/(specification|current-price)", rest)
        if m:
            sym, what = m.groups()
            if sym not in self.symbols:
                return httpx.Response(404, json={"message": "Symbol not found"})
            gold = sym.startswith("XAU")
            if what == "specification":
                return httpx.Response(200, json={"symbol": sym, "digits": 3 if gold else 5, "point": 0.001 if gold else 0.00001,
                                                 "tickSize": 0.001 if gold else 0.00001, "contractSize": 100 if gold else 100000,
                                                 "minVolume": 0.01, "maxVolume": 200, "volumeStep": 0.01,
                                                 "tradeMode": "SYMBOL_TRADE_MODE_FULL", "baseCurrency": sym[:3],
                                                 "profitCurrency": "USD", "description": sym})
            bid = 2650.123 if gold else 1.10012
            return httpx.Response(200, json={"symbol": sym, "bid": bid, "ask": bid + (0.12 if gold else 0.00008),
                                             "profitTickValue": 1.0, "lossTickValue": 1.0,
                                             "time": iso(NOW - timedelta(seconds=2) + self.quote_shift),
                                             "brokerTime": "2026-12-15 16:02:28.000"})
        m = re.fullmatch(r"/history-deals/time/([^/]+)/([^/]+)", rest)
        if m:
            t0 = NOW - timedelta(days=2)
            return httpx.Response(200, json=[
                {"id": "1001", "type": "DEAL_TYPE_BALANCE", "time": iso(t0), "profit": 10000, "platform": "mt5"},
                {"id": "1002", "type": "DEAL_TYPE_BUY", "entryType": "DEAL_ENTRY_IN", "symbol": "XAUUSDm", "time": iso(t0 + timedelta(hours=1)),
                 "volume": 0.1, "price": 2600.0, "profit": 0, "commission": -0.5, "swap": 0, "positionId": "555", "orderId": "77",
                 "stopLoss": 2590.0, "takeProfit": 2630.0, "magic": 0, "platform": "mt5"},
                {"id": "1003", "type": "DEAL_TYPE_SELL", "entryType": "DEAL_ENTRY_OUT", "symbol": "XAUUSDm", "time": iso(t0 + timedelta(hours=3)),
                 "volume": 0.1, "price": 2625.0, "profit": 250.0, "commission": -0.5, "swap": -1.0, "positionId": "555",
                 "orderId": "78", "platform": "mt5"}])
        if rest == "/orders":
            return httpx.Response(200, json=[{"id": "9001", "type": "ORDER_TYPE_SELL_LIMIT", "state": "ORDER_STATE_PLACED",
                                              "symbol": "XAUUSDm", "openPrice": 2700.0, "volume": 0.2, "currentVolume": 0.2,
                                              "stopLoss": 2720.0, "takeProfit": 2650.0, "time": iso(NOW - timedelta(hours=1)),
                                              "expirationType": "ORDER_TIME_GTC", "platform": "mt5"}])
        if rest == "/positions":
            return httpx.Response(200, json=[{"id": "555", "type": "POSITION_TYPE_BUY", "symbol": "XAUUSDm", "volume": 0.1,
                                              "openPrice": 2600.0, "stopLoss": 2590.0, "takeProfit": 2650.0}])
        return httpx.Response(404, json={"message": "unknown"})

    def _candles(self, rest: str, request: httpx.Request) -> httpx.Response:
        m = re.fullmatch(r"/historical-market-data/symbols/([^/]+)/timeframes/([^/]+)/candles", rest)
        if not m or m.group(1) not in self.symbols:
            return httpx.Response(404, json={"message": "no data"})
        step = TF_SECONDS[m.group(2)]
        limit = int(request.url.params.get("limit", 1000))
        assert limit <= 1000
        start = request.url.params.get("startTime")
        newest_open = (int(NOW.timestamp()) // step * step) + int(self.candle_shift.total_seconds())  # the forming candle
        top = newest_open if start is None else int(datetime.fromisoformat(start.replace("Z", "+00:00")).timestamp()) // step * step
        oldest_allowed = newest_open - (self.history - 1) * step
        out = []
        t = top
        while len(out) < limit and t >= oldest_allowed:
            px = 1.1 + (t % 7200) / 1e6
            out.append({"symbol": m.group(1), "timeframe": m.group(2), "time": iso(datetime.fromtimestamp(t, timezone.utc)),
                        "open": px, "high": px + 0.0005, "low": px - 0.0005, "close": px + 0.0001, "tickVolume": 42,
                        "spread": 8, "volume": 0})
            t -= step
        return httpx.Response(200, json=out)


def settings_for(tmp_path, **over) -> Settings:
    base = dict(_env_file=None, database_url=f"sqlite:///{(tmp_path / 'm.db').as_posix()}", data_dir=tmp_path / "data",
                log_dir=tmp_path / "logs", market_data_backend="metaapi", metaapi_token=TOKEN, metaapi_account_id=ACCOUNT,
                enabled_instruments=["EURUSD", "XAUUSD"], enabled_timeframes=["H1", "M5"], historical_candle_count=50)
    base.update(over)
    return Settings(**base)


def gateway(tmp_path, fake: FakeMetaApi, **over) -> MetaApiGateway:
    return MetaApiGateway(settings_for(tmp_path, **over), transport=httpx.MockTransport(fake))


# --------------------------------------------------------------------------- connect / safety
def test_connects_to_a_demo_account(tmp_path):
    fake = FakeMetaApi()
    with gateway(tmp_path, fake) as gw:
        r = gw.report
        assert (r.login, r.server, r.trade_mode, r.currency, r.leverage) == (12345678, "Exness-MT5Trial", "DEMO", "USD", 200)
        assert "london" in r.terminal_name and gw.investor_mode is True
        assert gw.verify_clock([], now_utc=NOW).status == "ok"
        assert gw.verify_clock([], now_utc=NOW + timedelta(hours=2)).status == "mismatch"
    assert not gw.connected


@pytest.mark.parametrize("kind,name", [("ACCOUNT_TRADE_MODE_REAL", "REAL"), ("ACCOUNT_TRADE_MODE_CONTEST", "CONTEST")])
def test_non_demo_account_is_refused(tmp_path, kind, name):
    gw = gateway(tmp_path, FakeMetaApi(account_type=kind))
    with pytest.raises(NonDemoAccountError, match=name):
        gw.connect()
    assert not gw.connected


@pytest.mark.parametrize("over,match", [({"state": "UNDEPLOYED"}, "not DEPLOYED"),
                                        ({"status": "DISCONNECTED_FROM_BROKER"}, "DISCONNECTED_FROM_BROKER")])
def test_undeployed_or_disconnected_account_is_explained(tmp_path, over, match):
    with pytest.raises(MT5ConnectionError, match=match):
        gateway(tmp_path, FakeMetaApi(**over)).connect()


def test_investor_password_can_be_required(tmp_path):
    with pytest.raises(MT5ConnectionError, match="investor"):
        gateway(tmp_path, FakeMetaApi(investor=False), metaapi_require_investor=True).connect()
    with gateway(tmp_path, FakeMetaApi(investor=True), metaapi_require_investor=True) as gw:
        assert gw.connected


def test_bad_token_gives_a_clear_error_without_the_token(tmp_path):
    s = settings_for(tmp_path, metaapi_token="wrong-token-value")
    with pytest.raises(MT5ConnectionError, match="401") as err:
        MetaApiGateway(s, transport=httpx.MockTransport(FakeMetaApi())).connect()
    assert "wrong-token-value" not in str(err.value)


def test_missing_settings_are_reported(tmp_path):
    with pytest.raises(MT5ConnectionError, match="METAAPI_TOKEN"):
        MetaApiGateway(settings_for(tmp_path, metaapi_token=None))


def test_only_get_requests_on_read_paths_and_token_only_in_header(tmp_path):
    fake = FakeMetaApi()
    with gateway(tmp_path, fake) as gw:
        gw.symbol_spec("XAUUSDm"), gw.tick("XAUUSDm"), gw.copy_rates("XAUUSDm", "H1", 0, 5)
        gw.account_snapshot(), gw.deals(NOW - timedelta(days=5), NOW), gw.pending_orders(), gw.open_positions()
        with pytest.raises(ReadOnlyViolation):
            gw.api.read("/trade")
        with pytest.raises(ReadOnlyViolation):
            gw.api.read("/../deploy")
    assert fake.requests and {r.method for r in fake.requests} == {"GET"}
    assert all(TOKEN not in str(r.url) for r in fake.requests)


def test_http_client_has_no_way_to_send_anything_but_get():
    public = {n for n in dir(MetaApiHttp) if not n.startswith("__")}
    assert not any(re.search(r"post|put|patch|delete|deploy|trade", n, re.I) for n in public)
    src = (PKG / "gateways" / "metaapi_gateway.py").read_text(encoding="utf-8")
    assert not re.search(r"\.(post|put|patch|delete|request|send|stream)\(", src)


def test_open_gateway_follows_the_setting(tmp_path):
    assert isinstance(open_gateway(settings_for(tmp_path)), MetaApiGateway)
    s = settings_for(tmp_path, market_data_backend="mt5")
    try:
        gw = open_gateway(s)
    except Exception as exc:   # the MetaTrader5 package is Windows-only: the MT5 gateway says so
        assert "MetaTrader5" in str(exc) or "Windows" in str(exc)
    else:
        assert isinstance(gw, MT5Gateway)


# --------------------------------------------------------------------------- market data
def test_symbol_spec_and_tick_in_mt5_shapes(tmp_path):
    with gateway(tmp_path, FakeMetaApi()) as gw:
        spec = gw.symbol_spec("XAUUSDm")
        assert spec["point"] == 0.001 and spec["contract_size"] == 100 and spec["trade_mode"] == "FULL"
        assert spec["spread_points"] == pytest.approx(120.0) and spec["trading_available"] is True
        assert gw.symbol_spec("NOPE") is None
        t = gw.tick("XAUUSDm")
        assert t["bid"] == 2650.123 and t["spread_points"] == pytest.approx(120.0)
        assert t["ts_utc"] == NOW - timedelta(seconds=2) and t["mt5_time_msc"] == int((NOW - timedelta(seconds=2)).timestamp() * 1000)
        assert gw.tick("NOPE") is None


def test_copy_rates_pages_back_past_1000_and_returns_oldest_first(tmp_path):
    fake = FakeMetaApi(history=1500)
    with gateway(tmp_path, fake) as gw:
        rates = gw.copy_rates("EURUSDm", "M5", 0, 1200)
        assert len(rates) == 1200
        times = list(rates["time"])
        assert times == sorted(times) and len(set(times)) == 1200
        assert times[-1] == int(NOW.timestamp()) // 300 * 300                    # newest = the forming candle
        assert all(t2 - t1 == 300 for t1, t2 in zip(times, times[1:]))
        all_bars = gw.copy_rates("EURUSDm", "M5", 0, 5000)
        assert len(all_bars) == 1500                                            # stops when history runs out
        assert gw.copy_rates("NOPE", "M5", 0, 10) is None
    candle_calls = [r for r in fake.requests if "candles" in r.url.path]
    assert all(int(r.url.params["limit"]) <= 1000 for r in candle_calls)


def test_collector_drops_the_forming_candle_with_utc_times(tmp_path):
    inst = InstrumentConfig("EURUSD", "EURUSDm", "forex")
    with gateway(tmp_path, FakeMetaApi()) as gw:
        batch = collect_candles(gw, inst, "H1", 10, exclude_forming=True, now_utc=NOW)
    assert len(batch.candles) == 10 and batch.excluded_forming == 1
    assert batch.candles["ts_utc"].max() == datetime(2026, 12, 15, 13, 0, tzinfo=timezone.utc)


# --------------------------------------------------------------------------- account
def test_account_snapshot_deals_and_orders_in_mt5_field_names(tmp_path):
    with gateway(tmp_path, FakeMetaApi()) as gw:
        a = gw.account_snapshot()
        assert a["trade_mode"] == 0 and a["margin_free"] == 9925.5 and a["profit"] == 25.5 and a["login"] == 12345678
        deals = gw.deals(NOW - timedelta(days=5), NOW)
        assert [d["type"] for d in deals] == [2, 0, 1] and [d["entry"] for d in deals] == [None, 0, 1]
        assert deals[1]["position_id"] == 555 and deals[1]["sl"] == 2590.0
        orders = gw.pending_orders()
        assert orders[0]["type"] == 3 and orders[0]["ticket"] == 9001 and orders[0]["time_expiration"] == 0
        assert gw.open_positions() == [{"position_id": 555, "sl": 2590.0, "tp": 2650.0}]


# --------------------------------------------------------------------------- cloud feed (worker step)
def test_broker_feed_is_off_unless_metaapi_is_configured(tmp_path):
    assert enabled(settings_for(tmp_path))
    assert not enabled(settings_for(tmp_path, market_data_backend="mt5"))
    assert not enabled(settings_for(tmp_path, metaapi_token=None))
    assert not enabled(settings_for(tmp_path, metaapi_cloud_feed=False))
    s = settings_for(tmp_path, market_data_backend="mt5")
    eng = engine_from_settings(s)
    init_database(eng)
    assert BrokerFeed(eng, s).run()["outcome"] == "off"


def test_broker_feed_stores_prices_account_and_candles_without_files(tmp_path):
    s = settings_for(tmp_path)
    eng = engine_from_settings(s)
    init_database(eng)
    fake = FakeMetaApi()
    factory = lambda st: MetaApiGateway(st, transport=httpx.MockTransport(fake))   # noqa: E731
    feed = BrokerFeed(eng, s, gateway_factory=factory, clock=lambda: NOW)
    out = feed.run()
    assert out["outcome"] == "updated" and out["ticks"] == 2, out
    assert out["account"]["login"] == 12345678 and out["account"]["pending"] == 1
    assert out["candles"]["deferred"] == [] and all(v["status"] == "success" and v["stored"] > 0
                                                    for v in out["candles"]["collected"].values())
    with session_scope(eng) as ses:
        ticks = ses.execute(select(MarketTick)).scalars().all()
        assert {t.source for t in ticks} == {"mt5"} and len(ticks) == 2
        assert ses.execute(select(MarketCandle).where(MarketCandle.timeframe == "H1")).scalars().first() is not None
        snap = ses.execute(select(AccountSnapshot)).scalars().one()
        assert snap.trade_mode == "DEMO" and snap.equity == 10025.5
        assert len(ses.execute(select(AccountDeal)).scalars().all()) == 3
        trade = ses.execute(select(TradeRecord)).scalars().one()
        assert trade.status == "closed"
        assert ses.execute(select(AccountOrder)).scalars().one().order_type == "sell_limit"
    assert not (tmp_path / "data").exists()                       # no parquet snapshots on a read-only disk
    # the next minute: prices and account again, candles not due yet
    again = BrokerFeed(eng, s, gateway_factory=factory, clock=lambda: NOW + timedelta(minutes=1)).run()
    assert "candles" not in again and again["ticks"] == 2
    assert {r.method for r in fake.requests} == {"GET"}


def _pc_price(eng, seconds_ago: float, symbol: str = "EURUSD", run_id: str = "stream-pc") -> None:
    """A price stored by the Windows PC collector (stream-ticks), ``seconds_ago`` before NOW."""
    from aurum.database.repository import Repository
    repo = Repository(eng)
    iid = repo.instrument_id(symbol) or repo.upsert_instrument(symbol, symbol + "m", "forex", symbol)
    with session_scope(eng) as ses:
        ses.add(MarketTick(instrument_id=iid, ts_utc=NOW - timedelta(seconds=seconds_ago + 1), bid=1.1, ask=1.1001,
                           broker_symbol=symbol + "m", mt5_time_msc=0, source="mt5", collection_run_id=run_id,
                           ingested_at=NOW - timedelta(seconds=seconds_ago)))


def _feed(eng, s, fake, at=NOW):
    return BrokerFeed(eng, s, gateway_factory=lambda st: MetaApiGateway(st, transport=httpx.MockTransport(fake)),
                      clock=lambda: at)


def test_broker_feed_stands_by_while_the_pc_collector_is_running(tmp_path):
    s = settings_for(tmp_path)
    eng = engine_from_settings(s)
    init_database(eng)
    fake = FakeMetaApi()
    assert _feed(eng, s, fake).run()["outcome"] == "updated"       # PC quiet: the feed did prices, account, candles
    with session_scope(eng) as ses:
        assert all(t.collection_run_id.startswith("feed-") for t in ses.execute(select(MarketTick)).scalars())
    fake.requests.clear()
    _pc_price(eng, 30)                                             # the PC is back: it stored a price 30 s ago
    out = _feed(eng, s, fake).run()
    assert out["outcome"] == "standby" and out["pcLastPriceSecondsAgo"] == 30, out
    assert fake.requests == []                                     # candles fresh: MetaApi is not even contacted


def test_while_the_pc_mirrors_the_account_the_feed_still_reads_open_position_stops(tmp_path):
    """The PC's deals miss the stop of a position a limit order opened, and the PC cannot read open positions; Module 06
    then blocked every trade as unbounded risk (R041). The feed copies the broker's stop and target on the history
    cadence, and the PC's next deal sync keeps them."""
    from aurum.account.db_models import TradeRecord
    from aurum.account.recorder import AccountRecorder
    s = settings_for(tmp_path)
    eng = engine_from_settings(s)
    init_database(eng)
    entry = {"ticket": 7001, "order": 7000, "position_id": 555, "time": int(NOW.timestamp()) - 600, "type": 0, "entry": 0,
             "volume": 0.1, "price": 2600.0, "sl": 0.0, "tp": 0.0, "symbol": "XAUUSDm", "profit": 0.0,
             "commission": 0.0, "swap": 0.0, "fee": 0.0, "magic": 0, "comment": ""}
    rec = AccountRecorder(eng)
    rec.store_deals([entry], lambda x: datetime.fromtimestamp(x, timezone.utc), login=12345678)   # as the PC stores it
    _pc_price(eng, 30)
    fake = FakeMetaApi()
    out = _feed(eng, s, fake).run()
    assert out["standby"]["positionLevels"] == 1, out                           # no candles yet, so not plain standby
    assert {r.url.path.rsplit("/", 1)[-1] for r in fake.requests} >= {"positions"}
    with session_scope(eng) as ses:
        t = ses.execute(select(TradeRecord).where(TradeRecord.position_id == 555)).scalar_one()
        assert (t.stop_loss, t.take_profit) == (2590.0, 2650.0)
    rec.store_deals([entry], lambda x: datetime.fromtimestamp(x, timezone.utc), login=12345678)   # the PC syncs again
    with session_scope(eng) as ses:
        t = ses.execute(select(TradeRecord).where(TradeRecord.position_id == 555)).scalar_one()
        assert (t.stop_loss, t.take_profit) == (2590.0, 2650.0)                 # kept: its deals carry none
    out = _feed(eng, s, fake, at=NOW + timedelta(minutes=1)).run()
    assert "positionLevels" not in out and "positionLevels" not in out.get("standby", {})   # not due for 5 minutes


def test_broker_feed_fills_in_only_overdue_candles_while_the_pc_sends_prices(tmp_path):
    s = settings_for(tmp_path)
    eng = engine_from_settings(s)
    init_database(eng)
    _pc_price(eng, 20)                                             # PC prices flowing, but no candles stored at all
    fake = FakeMetaApi()
    out = _feed(eng, s, fake).run()
    assert out["outcome"] == "updated" and out["standby"] == {"pcLastPriceSecondsAgo": 20, "positionLevels": 0}, out
    assert out["ticks"] == 0 and "account" not in out              # prices and account left to the PC
    assert out["candles"]["collected"] and all(v["status"] == "success" for v in out["candles"]["collected"].values())
    with session_scope(eng) as ses:
        assert ses.execute(select(AccountSnapshot)).first() is None
        runs = {c.collection_run_id for c in ses.execute(select(MarketCandle)).scalars()}
        assert runs and all(r.startswith("feed-") and len(r) <= 36 for r in runs)
        ticks = ses.execute(select(MarketTick)).scalars().all()
        assert all(t.collection_run_id == "stream-pc" or t.collection_run_id.startswith("feed-") for t in ticks)


def test_broker_feed_takes_over_when_the_pc_goes_quiet_or_standby_is_off(tmp_path):
    s = settings_for(tmp_path)
    eng = engine_from_settings(s)
    init_database(eng)
    _pc_price(eng, 181)                                            # last PC price just over the 180 s standby window
    out = _feed(eng, s, FakeMetaApi()).run()
    assert out["outcome"] == "updated" and "standby" not in out and out["ticks"] == 2
    assert out["account"]["login"] == 12345678
    s0 = settings_for(tmp_path, metaapi_feed_standby_seconds=0)
    _pc_price(eng, 5, symbol="GBPUSD")
    out = _feed(eng, s0, FakeMetaApi(), at=NOW + timedelta(seconds=1)).run()
    assert "standby" not in out and "account" in out               # 0 = always run, even with the PC sending


def test_broker_feed_refuses_a_real_account_and_stores_nothing(tmp_path):
    s = settings_for(tmp_path)
    eng = engine_from_settings(s)
    init_database(eng)
    fake = FakeMetaApi(account_type="ACCOUNT_TRADE_MODE_REAL")
    out = BrokerFeed(eng, s, gateway_factory=lambda st: MetaApiGateway(st, transport=httpx.MockTransport(fake)),
                     clock=lambda: NOW).run()
    assert out["outcome"] == "failed" and "REAL" in out["error"]
    with session_scope(eng) as ses:
        assert ses.execute(select(MarketTick)).first() is None
        assert ses.execute(select(AccountSnapshot)).first() is None


def test_worker_runs_the_broker_feed_step_first_when_configured(tmp_path, monkeypatch):
    from aurum.orchestration.worker import Worker

    class Svc:
        settings = settings_for(tmp_path)
        repo = type("R", (), {"engine": None})()

        def ensure_ready(self):
            pass

        def config(self):
            from types import SimpleNamespace
            return SimpleNamespace(approval_responses=SimpleNamespace(expire_overdue_requests=False),
                                   health=SimpleNamespace(interval_seconds=10**9))

        bridge_sources = deliver_due = run_due_schedules = dispatch_due = sweep_timeouts = lambda self: {}

    w = Worker(Svc())
    order = []
    monkeypatch.setattr(w, "_broker_feed", lambda: order.append("broker_feed") or {"outcome": "updated"})
    monkeypatch.setattr(w, "_outcomes_due", lambda: False)
    monkeypatch.setattr(w, "_history_merge_due", lambda: False)
    monkeypatch.setattr(w, "_health_due", lambda interval: False)
    monkeypatch.setattr(w, "_execution", lambda: order.append("execution") or {"checked": 0})
    out = w.tick()
    # Module 09 goes first (an approved trade never waits behind the feeds); the broker feed leads the feeds
    assert list(out)[:2] == ["execution", "broker_feed"] and order == ["execution", "broker_feed"]


def test_diagnose_metaapi_reports_each_step(tmp_path):
    from aurum.diagnostics import OK, diagnose_metaapi
    inst = [InstrumentConfig("XAUUSD", "XAUUSDm", "metal"), InstrumentConfig("US30", "US30x", "index")]
    steps = diagnose_metaapi(settings_for(tmp_path), inst, transport=httpx.MockTransport(FakeMetaApi()))
    by = {s.name: s for s in steps}
    assert by["connect"].status == OK and by["read-only password"].status == OK
    assert by["symbol XAUUSDm"].status == OK and by["symbol US30x"].status == "failed"
    assert all(TOKEN not in s.detail for s in steps)


def test_quote_and_candle_times_on_the_broker_clock_are_corrected(tmp_path):
    """Seen live: quotes one hour ahead of UTC. A quote or the forming candle can't be in the future."""
    fake = FakeMetaApi(quote_shift=timedelta(hours=1), candle_shift=timedelta(hours=1))
    gw = gateway(tmp_path, fake)
    gw._now = lambda: NOW
    with gw:
        t = gw.tick("EURUSDm")
        assert t["ts_utc"] == NOW - timedelta(seconds=2)
        assert gw.time_offsets["quotes"] == timedelta(hours=1)
        rates = gw.copy_rates("EURUSDm", "M5", 0, 20)
        assert rates["time"][-1] == int(NOW.timestamp()) // 300 * 300
        assert gw.time_offsets["candles"] == timedelta(hours=1)
        assert gw.tick("EURUSDm")["ts_utc"] == NOW - timedelta(seconds=2)       # learned once, applied after


def test_correct_times_are_left_alone(tmp_path):
    gw = gateway(tmp_path, FakeMetaApi())
    gw._now = lambda: NOW
    with gw:
        gw.tick("EURUSDm"), gw.copy_rates("EURUSDm", "H1", 0, 5)
        assert gw.time_offsets == {"quotes": timedelta(0), "candles": timedelta(0)}


def test_broker_feed_stops_starting_instruments_when_the_budget_is_spent(tmp_path):
    s = settings_for(tmp_path, metaapi_feed_budget_seconds=5)
    eng = engine_from_settings(s)
    init_database(eng)
    fake = FakeMetaApi()
    clock = iter([0.0, 1.0, 6.0, 6.0, 6.0, 6.0])          # start; before EURUSD (1 s); before XAUUSD (6 s, over budget)
    feed = BrokerFeed(eng, s, gateway_factory=lambda st: MetaApiGateway(st, transport=httpx.MockTransport(fake)),
                      clock=lambda: NOW, timer=lambda: next(clock))
    out = feed.run()
    assert len(out["candles"]["collected"]) == 1 and len(out["candles"]["deferred"]) == 1
    nxt = BrokerFeed(eng, s, gateway_factory=lambda st: MetaApiGateway(st, transport=httpx.MockTransport(fake)),
                     clock=lambda: NOW, timer=lambda: 0.0).run()
    assert list(nxt["candles"]["collected"]) == out["candles"]["deferred"]   # the deferred one goes next


def test_request_deadline_stops_new_requests(tmp_path):
    import time as _time
    with gateway(tmp_path, FakeMetaApi()) as gw:
        gw.api.deadline = _time.monotonic() - 1
        with pytest.raises(MT5ConnectionError, match="Time budget"):
            gw.account_snapshot()


class SlowCandles(FakeMetaApi):
    """Times out every candle request for the given broker symbols."""

    def __init__(self, slow=("EURUSDm",), **kw):
        super().__init__(**kw)
        self.slow = set(slow)

    def _candles(self, rest, request):
        if any(f"/symbols/{s}/" in rest for s in self.slow):
            raise httpx.ReadTimeout("slow", request=request)
        return super()._candles(rest, request)


def test_candle_timeout_skips_the_rest_of_that_symbol(tmp_path):
    fake = SlowCandles()
    with gateway(tmp_path, fake) as gw:
        with pytest.raises(MT5ConnectionError) as first:
            gw.copy_rates("EURUSDm", "H1", 0, 5)
        assert first.value.timed_out and "EURUSDm" in gw.slow_symbols
        sent = len(fake.requests)
        with pytest.raises(MT5ConnectionError, match="Skipped the EURUSDm M5 candles"):
            gw.copy_rates("EURUSDm", "M5", 0, 5)
        assert len(fake.requests) == sent                 # no second request for the slow symbol
        assert gw.copy_rates("XAUUSDm", "H1", 0, 5) is not None


def test_broker_feed_puts_a_failing_instrument_last(tmp_path):
    s = settings_for(tmp_path)
    eng = engine_from_settings(s)
    init_database(eng)
    fake = SlowCandles(slow=("EURUSDm",))

    def feed():
        return BrokerFeed(eng, s, gateway_factory=lambda st: MetaApiGateway(st, transport=httpx.MockTransport(fake)),
                          clock=lambda: NOW, timer=lambda: 0.0)

    first = feed()
    assert [i.symbol for i in first._candles_due(first._instruments(), NOW, False)] == ["EURUSD", "XAUUSD"]
    out = first.run()
    assert out["candles"]["collected"]["XAUUSD"]["stored"] > 0          # the slow one did not block gold
    again = feed()
    assert [i.symbol for i in again._candles_due(again._instruments(), NOW, True)] == ["XAUUSD", "EURUSD"]


class HangsOnce(FakeMetaApi):
    """The first ``hangs`` candle requests time out; later ones answer (MetaApi's flaky market-data servers)."""

    def __init__(self, hangs=1, **kw):
        super().__init__(**kw)
        self.hangs = hangs

    def _candles(self, rest, request):
        if self.hangs > 0:
            self.hangs -= 1
            raise httpx.ReadTimeout("hang", request=request)
        return super()._candles(rest, request)


def test_a_hung_candle_request_is_retried(tmp_path):
    fake = HangsOnce(hangs=2)
    with gateway(tmp_path, fake) as gw:
        gw.candle_timeout, gw.candle_retries = 1, 2
        rates = gw.copy_rates("EURUSDm", "H1", 0, 5)
        assert rates is not None and len(rates) == 5
        assert not gw.slow_symbols


def test_retries_are_limited(tmp_path):
    fake = HangsOnce(hangs=3)
    with gateway(tmp_path, fake) as gw:
        gw.candle_timeout, gw.candle_retries = 1, 1
        with pytest.raises(MT5ConnectionError, match="2 tries"):
            gw.copy_rates("EURUSDm", "H1", 0, 5)
        assert "EURUSDm" in gw.slow_symbols


def test_broker_feed_mirrors_a_second_administrators_account_with_its_own_token(tmp_path):
    """METAAPI_EXTRA_ACCOUNT_IDS: each extra account is mirrored (read-only) on its own connection, with its own token
    from METAAPI_EXTRA_ACCOUNT_TOKENS when it belongs to another MetaApi login; one failing does not stop the rest."""
    s = settings_for(tmp_path, metaapi_extra_account_ids="second-1111, broken-2222",
                     metaapi_extra_account_tokens="second-1111=their-own-token")
    eng = engine_from_settings(s)
    init_database(eng)
    fake = FakeMetaApi()
    seen: list[tuple[str, str]] = []

    def factory(st):
        seen.append((st.metaapi_account_id, st.metaapi_token.get_secret_value()))
        if st.metaapi_account_id == "broken-2222":
            raise MT5ConnectionError("account not found (test)")
        same = st.model_copy(update={"metaapi_account_id": ACCOUNT, "metaapi_token": s.metaapi_token})  # the fake knows one
        return MetaApiGateway(same, transport=httpx.MockTransport(fake))
    out = BrokerFeed(eng, s, gateway_factory=factory, clock=lambda: NOW).run()
    assert out["outcome"] == "updated", out
    assert seen == [(ACCOUNT, TOKEN), ("second-1111", "their-own-token"), ("broken-2222", TOKEN)]
    assert out["extraAccounts"]["…1111"]["login"] == 12345678
    assert out["extraAccounts"]["…2222"]["error"].startswith("MT5ConnectionError")
    assert {r.method for r in fake.requests} == {"GET"}
    assert "their-own-token" not in str(out)


def test_extra_account_settings_helpers():
    from aurum.config import metaapi_extra_account_ids, settings_for_metaapi_account
    s = Settings(_env_file=None, metaapi_account_id="main", metaapi_token="T", metaapi_extra_account_ids="b, main,c;b",
                 metaapi_extra_account_tokens="b=TB")
    assert metaapi_extra_account_ids(s) == ["b", "c"]
    b, c = settings_for_metaapi_account(s, "b"), settings_for_metaapi_account(s, "c")
    assert b.metaapi_account_id == "b" and b.metaapi_token.get_secret_value() == "TB"
    assert b.execution_metaapi_token.get_secret_value() == "TB"           # its orders use its own token too
    assert c.metaapi_token.get_secret_value() == "T" and c.execution_metaapi_token is None
    assert s.metaapi_account_id == "main" and "TB" not in repr(s)
    assert metaapi_extra_account_ids(Settings(_env_file=None)) == []


def test_a_429_reports_metaapis_retry_time_and_pauses_optional_reads(tmp_path):
    from aurum.gateways.metaapi_gateway import MetaApiError, RateLimitPause
    fake = FakeMetaApi()
    retry_at = datetime.now(timezone.utc) + timedelta(seconds=90)

    def limited(request):
        if request.url.path.endswith("/current-price"):
            fake.requests.append(request)
            return httpx.Response(429, json={"error": "TooManyRequestsError", "message": "rate limit",
                                             "metadata": {"recommendedRetryTime": retry_at.isoformat()}})
        return fake(request)
    with MetaApiGateway(settings_for(tmp_path), transport=httpx.MockTransport(limited)) as gw:
        with pytest.raises(MetaApiError) as err:
            gw.tick("XAUUSDm")
    assert err.value.status == 429 and err.value.rate_limited and 80 < err.value.retry_after <= 90
    assert 80 < RateLimitPause.remaining() <= 90


def test_a_429_without_a_retry_time_pauses_at_least_30_seconds(tmp_path):
    from aurum.gateways.metaapi_gateway import MetaApiError, RateLimitPause
    fake = FakeMetaApi()

    def limited(request):
        return httpx.Response(429, json={}) if request.url.path.endswith("/current-price") else fake(request)
    with MetaApiGateway(settings_for(tmp_path), transport=httpx.MockTransport(limited)) as gw:
        with pytest.raises(MetaApiError):
            gw.tick("XAUUSDm")
    assert 25 < RateLimitPause.remaining() <= 30
