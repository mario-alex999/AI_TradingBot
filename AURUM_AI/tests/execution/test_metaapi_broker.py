"""Module 09 MetaApi adapter, against an httpx MockTransport that answers like MetaApi's REST API.

These tests prove how the adapter classifies every answer to the one trade POST. They do not prove that MetaApi or the
broker behave this way: the adapter has not yet been run against a real MetaApi demo account."""
from __future__ import annotations

import json
from decimal import Decimal
from urllib.parse import unquote

import httpx
import pytest

from aurum.execution.broker import (
    BrokerAmbiguous,
    BrokerRefused,
    BrokerUnavailable,
    MetaApiBroker,
    TradeInstruction,
)

TOKEN = "metaapi-secret-token-123"
ACCOUNT = "acc-1234567890"
PROV = "mt-provisioning-api-v1.agiliumtrade.agiliumtrade.ai"
CLIENT = "mt-client-api-v1.london.agiliumtrade.ai"


class FakeMetaApi:
    def __init__(self, trade=None, state="DEPLOYED", status="CONNECTED", account_type="ACCOUNT_TRADE_MODE_DEMO"):
        self.trade = trade or (lambda body: httpx.Response(200, json={
            "numericCode": 10009, "stringCode": "TRADE_RETCODE_DONE", "message": "Request completed",
            "orderId": "46870472", "positionId": "46870472"}))
        self.state, self.status, self.account_type = state, status, account_type
        self.posts: list[dict] = []
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("auth-token") != TOKEN:
            return httpx.Response(401, json={"message": "bad token"})
        host, path = request.url.host, unquote(request.url.path)
        if host == PROV:
            if path == "/users/current/servers/mt-client-api":
                return httpx.Response(200, json={"domain": "agiliumtrade.ai", "hostname": "mt-client-api-v1"})
            if path == f"/users/current/accounts/{ACCOUNT}":
                return httpx.Response(200, json={"_id": ACCOUNT, "state": self.state, "connectionStatus": self.status,
                                                 "region": "london"})
            return httpx.Response(404)
        assert host == CLIENT, host
        rest = path[len(f"/users/current/accounts/{ACCOUNT}"):]
        if request.method == "POST":
            assert rest == "/trade", rest
            body = json.loads(request.content)
            self.posts.append(body)
            return self.trade(body)
        if rest == "/account-information":
            return httpx.Response(200, json={"login": 12345678, "server": "Exness-MT5Trial", "broker": "Exness",
                                             "currency": "USD", "type": self.account_type, "leverage": 200,
                                             "balance": 10000, "equity": 10010, "freeMargin": 9900, "margin": 110,
                                             "marginLevel": 9100, "tradeAllowed": True, "investorMode": False,
                                             "marginMode": "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING"})
        if rest == "/positions":
            return httpx.Response(200, json=[
                {"id": "555", "symbol": "EURUSDm", "type": "POSITION_TYPE_BUY", "volume": 0.1, "openPrice": 1.1,
                 "currentPrice": 1.101, "stopLoss": 1.095, "takeProfit": 1.11, "unrealizedProfit": 10, "magic": 909090,
                 "clientId": "AU0123456789ABCDEF", "comment": "AURUM", "time": "2026-12-20T09:00:00.000Z"},
                {"symbol": "no id, skipped"}])
        if rest.startswith("/history-orders/time/"):
            return httpx.Response(200, json=[
                {"id": "777", "symbol": "EURUSDm", "state": "ORDER_STATE_EXPIRED", "clientId": "AU0123456789ABCDEF",
                 "doneTime": "2026-12-20T10:00:00.000Z"}, {"state": "no id, skipped"}])
        if rest == "/symbols/EURUSDm/specification":
            return httpx.Response(200, json={"symbol": "EURUSDm", "digits": 5, "point": 0.00001, "minVolume": 0.01,
                                             "maxVolume": 200, "volumeStep": 0.01, "stopsLevel": 10, "freezeLevel": 5,
                                             "tradeMode": "SYMBOL_TRADE_MODE_FULL", "contractSize": 100000,
                                             "allowedOrderTypes": ["SYMBOL_ORDER_MARKET", "SYMBOL_ORDER_LIMIT"],
                                             "allowedExpirationModes": ["SYMBOL_EXPIRATION_GTC",
                                                                        "SYMBOL_EXPIRATION_SPECIFIED"]})
        return httpx.Response(404, json={"message": "unknown"})


def broker(fake: FakeMetaApi) -> MetaApiBroker:
    b = MetaApiBroker(TOKEN, ACCOUNT, transport=httpx.MockTransport(fake))
    b.connect()
    return b


def buy() -> TradeInstruction:
    return TradeInstruction(action="BUY", symbol="EURUSDm", client_id="AU0123456789ABCDEF", comment="AURUM", magic=909090,
                            volume=Decimal("0.10"), stop_loss=Decimal("1.09500"), take_profit=Decimal("1.11000"),
                            slippage_points=20)


def test_connect_reads_a_demo_account():
    fake = FakeMetaApi()
    acc = broker(fake).account()
    assert acc.environment == "DEMO" and acc.login == "12345678" and acc.margin_mode == "hedging"
    assert all(r.method == "GET" for r in fake.requests)          # connecting never writes


@pytest.mark.parametrize("state,status", [("UNDEPLOYED", "CONNECTED"), ("DEPLOYED", "DISCONNECTED")])
def test_connect_refuses_an_account_that_is_not_ready(state, status):
    with pytest.raises(BrokerUnavailable):
        broker(FakeMetaApi(state=state, status=status))


def test_send_posts_one_trade_and_reads_the_result():
    fake = FakeMetaApi()
    r = broker(fake).send(buy())
    assert r.code == "TRADE_RETCODE_DONE" and r.order_id == "46870472" and r.position_id == "46870472"
    assert len(fake.posts) == 1
    body = fake.posts[0]
    assert body["actionType"] == "ORDER_TYPE_BUY" and body["symbol"] == "EURUSDm" and body["volume"] == 0.1
    assert body["stopLoss"] == 1.095 and body["takeProfit"] == 1.11 and body["clientId"] == "AU0123456789ABCDEF"
    assert body["magic"] == 909090 and body["slippage"] == 20
    assert len(body["clientId"]) + len(body["comment"]) <= 26     # MetaApi's limit on clientId + comment


def test_modify_and_close_send_the_position_id():
    fake = FakeMetaApi()
    b = broker(fake)
    b.send(TradeInstruction(action="MODIFY", symbol="EURUSDm", client_id="AU1", comment="AURUM", magic=909090,
                            position_id="555", stop_loss=Decimal("1.1")))
    b.send(TradeInstruction(action="CLOSE", symbol="EURUSDm", client_id="AU2", comment="AURUM", magic=909090,
                            position_id="555"))
    assert [p["actionType"] for p in fake.posts] == ["POSITION_MODIFY", "POSITION_CLOSE_ID"]
    assert all(p["positionId"] == "555" and "symbol" not in p for p in fake.posts)


@pytest.mark.parametrize("response", [
    httpx.Response(200, json={"numericCode": 10006, "stringCode": "TRADE_RETCODE_REJECT", "message": "Request rejected"}),
    httpx.Response(200, json={"numericCode": 10019, "stringCode": "TRADE_RETCODE_NO_MONEY", "message": "No money"}),
    httpx.Response(400, json={"error": "ValidationError", "message": "volume is invalid"}),
])
def test_a_definite_refusal_raises_refused(response):
    fake = FakeMetaApi(trade=lambda body: response)
    with pytest.raises(BrokerRefused):
        broker(fake).send(buy())
    assert len(fake.posts) == 1                                     # never retried


def test_a_validation_error_keeps_the_parameters_metaapi_names():
    fake = FakeMetaApi(trade=lambda body: httpx.Response(400, json={
        "id": "8101", "error": "ValidationError", "message": "Validation failed (8101)",
        "details": [{"parameter": "clientId", "message": "must follow strategyId_positionId_orderId format"}]}))
    with pytest.raises(BrokerRefused) as exc:
        broker(fake).send(buy())
    assert "clientId: must follow strategyId_positionId_orderId format" in str(exc.value)
    assert exc.value.code == "ValidationError" and exc.value.body["details"][0]["parameter"] == "clientId"


def test_client_id_has_metaapis_shape_and_fits_with_the_comment():
    from aurum.execution.db_models import ExecutionRequest
    from aurum.execution.service import COMMENT, client_id_for
    cid = client_id_for("4a62b3ac-930b-465d-8aff-99d8bbae02af")
    assert cid == "AU_4A62B3AC930B465_1"
    assert len(cid.split("_")) == 3 and all(part.isalnum() for part in cid.split("_"))
    assert len(cid) + len(COMMENT) <= 26
    assert len(cid) <= ExecutionRequest.__table__.c.client_id.type.length      # the column it is stored in


@pytest.mark.parametrize("response", [httpx.Response(500, json={}), httpx.Response(504, text="gateway timeout")])
def test_a_server_error_after_sending_is_ambiguous(response):
    fake = FakeMetaApi(trade=lambda body: response)
    with pytest.raises(BrokerAmbiguous):
        broker(fake).send(buy())
    assert len(fake.posts) == 1


def test_a_timeout_after_sending_is_ambiguous_and_not_retried():
    def slow(body):
        raise httpx.ReadTimeout("timed out")
    fake = FakeMetaApi(trade=slow)
    with pytest.raises(BrokerAmbiguous):
        broker(fake).send(buy())
    assert len(fake.posts) == 1


def test_a_connect_error_means_nothing_was_sent():
    def down(body):
        raise httpx.ConnectError("refused")
    with pytest.raises(BrokerUnavailable):
        broker(FakeMetaApi(trade=down)).send(buy())


def test_a_token_without_trade_rights_is_unavailable():
    with pytest.raises(BrokerUnavailable):
        broker(FakeMetaApi(trade=lambda body: httpx.Response(403, json={"message": "forbidden"}))).send(buy())


def test_send_before_connect_is_refused_locally():
    fake = FakeMetaApi()
    with pytest.raises(BrokerUnavailable):
        MetaApiBroker(TOKEN, ACCOUNT, transport=httpx.MockTransport(fake)).send(buy())
    assert fake.posts == []


def test_positions_and_symbol_are_parsed():
    b = broker(FakeMetaApi())
    (p,) = b.positions()
    assert p.position_id == "555" and p.side == "BUY" and p.volume == Decimal("0.1") and p.magic == 909090
    assert p.client_id == "AU0123456789ABCDEF" and p.stop_loss == Decimal("1.095")
    s = b.symbol("EURUSDm")
    assert s.digits == 5 and s.stops_level == 10 and s.volume_step == Decimal("0.01")
    assert "LIMIT" in s.order_types and s.expiration_modes == ("GTC", "SPECIFIED")
    assert b.symbol("NOPE") is None


def test_the_token_never_appears_in_errors():
    try:
        broker(FakeMetaApi(trade=lambda body: httpx.Response(500, text=TOKEN))).send(buy())
    except BrokerAmbiguous as exc:
        assert TOKEN not in str(exc)


def test_limit_order_body_has_price_stops_and_expiry():
    from datetime import UTC, datetime
    fake = FakeMetaApi()
    broker(fake).send(TradeInstruction(action="SELL_LIMIT", symbol="EURUSDm", client_id="AU0123456789ABCDEF", comment="AURUM",
                                       magic=909090, volume=Decimal("0.10"), stop_loss=Decimal("1.10500"),
                                       take_profit=Decimal("1.09000"), open_price=Decimal("1.10200"),
                                       expires_at=datetime(2026, 12, 24, 22, 22, tzinfo=UTC)))
    (body,) = fake.posts
    assert body["actionType"] == "ORDER_TYPE_SELL_LIMIT" and body["openPrice"] == 1.102 and body["symbol"] == "EURUSDm"
    assert body["stopLoss"] == 1.105 and body["takeProfit"] == 1.09 and "slippage" not in body
    assert body["expiration"] == {"type": "ORDER_TIME_SPECIFIED", "time": "2026-12-24T22:22:00.000Z"}


def test_cancel_sends_only_the_order_id():
    fake = FakeMetaApi()
    broker(fake).send(TradeInstruction(action="CANCEL", symbol="EURUSDm", client_id="AU1", comment="AURUM", magic=909090,
                                       order_id="777"))
    assert fake.posts == [{"actionType": "ORDER_CANCEL", "orderId": "777"}]


def test_history_orders_are_parsed():
    from datetime import UTC, datetime
    (h,) = broker(FakeMetaApi()).history_orders(datetime(2026, 12, 20, tzinfo=UTC), datetime(2026, 12, 21, tzinfo=UTC))
    assert h.order_id == "777" and h.state == "EXPIRED" and h.client_id == "AU0123456789ABCDEF"


def test_a_broker_clock_ahead_of_utc_is_learnt_from_the_quote_and_added_to_the_expiry():
    """2026-12-29: on one Exness demo server prices came 1 h ahead of UTC and an expiry sent in UTC was refused
    (TRADE_RETCODE_INVALID_EXPIRATION). The quote time is corrected and the expiry is sent on the broker's clock."""
    from datetime import UTC, datetime, timedelta
    fake = FakeMetaApi()
    inner = fake.__call__
    ahead = datetime.now(UTC) + timedelta(hours=1, seconds=-2)

    def answer(request):
        if unquote(request.url.path).endswith("/symbols/XAUUSDm/current-price"):
            return httpx.Response(200, json={"symbol": "XAUUSDm", "bid": 3616.181, "ask": 3616.381,
                                             "time": ahead.isoformat().replace("+00:00", "Z")})
        return inner(request)
    b = MetaApiBroker(TOKEN, ACCOUNT, transport=httpx.MockTransport(answer))
    b.connect()
    q = b.quote("XAUUSDm")
    assert b.clock_offset == timedelta(hours=1)
    assert abs((datetime.now(UTC) - q.at).total_seconds() - 2) < 5          # about 2 s old, not 1 h in the future
    b.send(TradeInstruction(action="SELL_LIMIT", symbol="XAUUSDm", client_id="AU_BC4653A6D2DD4F7_1", comment="AURUM",
                            magic=909090, volume=Decimal("0.02"), stop_loss=Decimal("3625.302"),
                            take_profit=Decimal("3589.916"), open_price=Decimal("3621.962"),
                            expires_at=datetime(2026, 12, 29, 5, 4, 55, tzinfo=UTC)))
    assert fake.posts[0]["expiration"] == {"type": "ORDER_TIME_SPECIFIED", "time": "2026-12-29T06:04:55.000Z"}


def test_a_quote_on_utc_leaves_the_expiry_unchanged():
    from datetime import UTC, datetime, timedelta
    fake = FakeMetaApi()
    inner = fake.__call__

    def answer(request):
        if unquote(request.url.path).endswith("/current-price"):
            t = (datetime.now(UTC) - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
            return httpx.Response(200, json={"bid": 1.1, "ask": 1.1001, "time": t})
        return inner(request)
    b = MetaApiBroker(TOKEN, ACCOUNT, transport=httpx.MockTransport(answer))
    b.connect()
    b.quote("EURUSDm")
    assert b.clock_offset == timedelta(0)
