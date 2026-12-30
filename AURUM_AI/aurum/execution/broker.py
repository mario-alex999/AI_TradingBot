"""Module 09 broker adapters. The rest of Module 09 only sees :class:`BrokerAdapter` and the plain records below, so the
execution logic does not depend on MetaApi (or, later, a Windows MT5 agent).

Adapters:
- :class:`MetaApiBroker`: an MT5 DEMO account through MetaApi's cloud REST API, the same account and region the read-only
  feed uses (METAAPI_ACCOUNT_ID). Works from the hosted API, macOS and Linux.
- :class:`aurum.execution.mock_broker.MockBroker`: a scripted broker for tests and development. It never touches a
  network.

Error classes decide what Module 09 may do next, so they matter more than their messages:
- :class:`BrokerUnavailable`: nothing was sent (lookup, read or a refused connection). Safe to try again later.
- :class:`BrokerRefused`: the broker or MetaApi answered and did not take the order (a trade return code, or an HTTP 4xx
  before the order reached the terminal). Definite: no order exists.
- :class:`BrokerAmbiguous`: the order request may have reached the broker (timeout, dropped connection, HTTP 5xx). The
  outcome is unknown; Module 09 reconciles by client id and never sends again.

DEMO only: every adapter reports the account environment, and Module 09 refuses anything that is not DEMO.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol
from urllib.parse import quote as urlquote

import httpx

log = logging.getLogger(__name__)


class BrokerError(RuntimeError):
    pass


class BrokerUnavailable(BrokerError):
    """Nothing was sent. Try again on a later pass."""


class BrokerRefused(BrokerError):
    """Definitely not executed."""

    def __init__(self, message: str, code: str | None = None, numeric: int | None = None, body: Any = None):
        super().__init__(message)
        self.code, self.numeric, self.body = code, numeric, body


class BrokerAmbiguous(BrokerError):
    """The request may have reached the broker. Reconcile; never resend."""


@dataclass(frozen=True)
class AccountInfo:
    login: str
    server: str
    broker: str
    currency: str
    environment: str                 # DEMO | CONTEST | REAL | UNKNOWN
    leverage: int
    balance: Decimal
    equity: Decimal
    free_margin: Decimal
    margin: Decimal
    margin_level: Decimal | None
    trade_allowed: bool | None
    investor_mode: bool | None
    margin_mode: str                 # hedging | netting | unknown


@dataclass(frozen=True)
class SymbolInfo:
    broker_symbol: str
    digits: int
    point: Decimal
    tick_size: Decimal
    min_volume: Decimal
    max_volume: Decimal
    volume_step: Decimal
    contract_size: Decimal | None
    stops_level: int                 # points
    freeze_level: int                # points
    trade_mode: str                  # FULL | LONGONLY | SHORTONLY | CLOSEONLY | DISABLED
    execution_mode: str | None
    filling_modes: tuple[str, ...] = ()
    order_types: tuple[str, ...] = ()   # MARKET, LIMIT, STOP, ... when the broker reports them
    expiration_modes: tuple[str, ...] = ()   # GTC, DAY, SPECIFIED, SPECIFIED_DAY when the broker reports them


@dataclass(frozen=True)
class Quote:
    bid: Decimal
    ask: Decimal
    at: datetime


@dataclass(frozen=True)
class BrokerPosition:
    position_id: str
    symbol: str
    side: str                        # BUY | SELL
    volume: Decimal
    open_price: Decimal
    current_price: Decimal | None
    stop_loss: Decimal | None
    take_profit: Decimal | None
    profit: Decimal | None
    swap: Decimal | None
    commission: Decimal | None
    magic: int | None
    client_id: str | None
    comment: str | None
    opened_at: datetime | None


@dataclass(frozen=True)
class BrokerDeal:
    deal_id: str
    order_id: str | None
    position_id: str | None
    symbol: str
    side: str | None
    entry: str | None                # IN | OUT | INOUT | OUT_BY
    volume: Decimal
    price: Decimal
    client_id: str | None
    at: datetime


@dataclass(frozen=True)
class BrokerOrder:
    order_id: str
    symbol: str
    order_type: str
    volume: Decimal
    open_price: Decimal | None
    stop_loss: Decimal | None
    take_profit: Decimal | None
    client_id: str | None


@dataclass(frozen=True)
class BrokerHistoryOrder:
    """An order that is no longer pending (filled, cancelled, expired or rejected at the broker)."""
    order_id: str
    symbol: str
    state: str                       # FILLED | PARTIAL | CANCELED | EXPIRED | REJECTED | ...
    position_id: str | None
    client_id: str | None
    done_at: datetime | None


@dataclass(frozen=True)
class TradeInstruction:
    """One broker call. ``action``: BUY_LIMIT | SELL_LIMIT (new trades: a pending order at ``open_price``), CANCEL (a
    pending order, by ``order_id``), MODIFY, CLOSE, CLOSE_PARTIAL (positions). BUY | SELL (market) remain in the adapter
    for completeness but Module 09 never sends them for a new trade."""
    action: str
    symbol: str
    client_id: str
    comment: str
    magic: int
    volume: Decimal | None = None
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    position_id: str | None = None
    slippage_points: int | None = None
    open_price: Decimal | None = None
    expires_at: datetime | None = None   # pending order: the broker cancels it at this time (when the symbol allows it)
    order_id: str | None = None          # CANCEL

    def public(self) -> dict[str, Any]:
        return {k: (str(v) if isinstance(v, Decimal) else v.isoformat() if isinstance(v, datetime) else v)
                for k, v in self.__dict__.items()}


@dataclass(frozen=True)
class TradeResult:
    outcome: str                     # done | partial | placed
    code: str
    message: str
    order_id: str | None
    position_id: str | None
    raw: dict[str, Any] = field(default_factory=dict)


class BrokerAdapter(Protocol):
    name: str

    def connect(self) -> AccountInfo: ...
    def account(self) -> AccountInfo: ...
    def symbol(self, broker_symbol: str) -> SymbolInfo | None: ...
    def quote(self, broker_symbol: str) -> Quote | None: ...
    def positions(self) -> list[BrokerPosition]: ...
    def orders(self) -> list[BrokerOrder]: ...
    def deals(self, since: datetime, until: datetime) -> list[BrokerDeal]: ...
    def history_orders(self, since: datetime, until: datetime) -> list[BrokerHistoryOrder]: ...
    def send(self, instruction: TradeInstruction) -> TradeResult: ...
    def close(self) -> None: ...


# ---- MetaApi --------------------------------------------------------------------------------------------------------------
# MT5 trade return codes that mean the request was carried out (MetaApi passes the terminal's codes through).
_DONE = {"TRADE_RETCODE_DONE": "done", "TRADE_RETCODE_DONE_PARTIAL": "partial", "TRADE_RETCODE_PLACED": "placed",
         "ERR_NO_ERROR": "done"}
_ENV = {"ACCOUNT_TRADE_MODE_DEMO": "DEMO", "ACCOUNT_TRADE_MODE_CONTEST": "CONTEST", "ACCOUNT_TRADE_MODE_REAL": "REAL"}
_TRADE_MODES = {"SYMBOL_TRADE_MODE_DISABLED": "DISABLED", "SYMBOL_TRADE_MODE_LONGONLY": "LONGONLY",
                "SYMBOL_TRADE_MODE_SHORTONLY": "SHORTONLY", "SYMBOL_TRADE_MODE_CLOSEONLY": "CLOSEONLY",
                "SYMBOL_TRADE_MODE_FULL": "FULL"}
_ACTIONS = {"BUY": "ORDER_TYPE_BUY", "SELL": "ORDER_TYPE_SELL", "BUY_LIMIT": "ORDER_TYPE_BUY_LIMIT",
            "SELL_LIMIT": "ORDER_TYPE_SELL_LIMIT", "CANCEL": "ORDER_CANCEL", "MODIFY": "POSITION_MODIFY",
            "CLOSE": "POSITION_CLOSE_ID", "CLOSE_PARTIAL": "POSITION_PARTIAL"}
_NEW_ORDER = ("BUY", "SELL", "BUY_LIMIT", "SELL_LIMIT")


def _d(v: Any) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v))
    except Exception:  # noqa: BLE001
        return None


def _t(v: Any) -> datetime | None:
    if not v:
        return None
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _side(v: Any) -> str | None:
    s = str(v or "")
    if s.endswith("_BUY"):
        return "BUY"
    if s.endswith("_SELL"):
        return "SELL"
    return None


def _details(details: Any) -> str:
    """MetaApi's ValidationError names the refused parameters in `details`: keep them readable in the message."""
    if not details:
        return ""
    items = details if isinstance(details, list) else [details]
    parts = []
    for d in items[:5]:
        if isinstance(d, dict):
            name = d.get("parameter") or d.get("path") or d.get("field")
            text = d.get("message") or d.get("value") or ""
            parts.append(f"{name}: {text}" if name else str(text))
        else:
            parts.append(str(d))
    return "; ".join(p for p in parts if p)[:250]


CLOCK_TOLERANCE = timedelta(minutes=2)     # a quote this far ahead of now is still just clock drift
MAX_CLOCK_OFFSET = timedelta(hours=14)


class MetaApiBroker:
    """MT5 DEMO account through MetaApi. Reads with GET; the only call that can change the account is :meth:`send`, one
    POST to ``/trade`` that is never retried. The token goes in the ``auth-token`` header only and is never logged."""

    name = "metaapi"

    def __init__(self, token: str, account_id: str, domain: str = "agiliumtrade.agiliumtrade.ai", region: str | None = None,
                 timeout: float = 20.0, trade_timeout: float = 30.0, transport: httpx.BaseTransport | None = None):
        from aurum.gateways.metaapi_gateway import MetaApiHttp
        try:
            self.http = MetaApiHttp(token, account_id, domain, timeout, transport)
        except Exception as exc:
            raise BrokerUnavailable(str(exc)) from exc
        self._token, self.region, self.trade_timeout = token, region, trade_timeout
        self._transport = transport
        self._connected = False
        # Some broker servers report quote times on the broker's own clock (seen on 2026-12-29: one Exness demo server's
        # prices were exactly 1 h ahead of UTC). The same server then reads an order's expiry on that clock, so an expiry
        # sent in UTC lands an hour early and is refused (TRADE_RETCODE_INVALID_EXPIRATION). Learnt from each quote: a
        # time ahead of now by about a whole or half hour is taken off quote times and added to the expiry sent.
        self.clock_offset = timedelta(0)

    @classmethod
    def from_settings(cls, settings: Any) -> MetaApiBroker:
        tok = getattr(settings, "execution_metaapi_token", None) or getattr(settings, "metaapi_token", None)
        if tok is None or not tok.get_secret_value() or not getattr(settings, "metaapi_account_id", None):
            raise BrokerUnavailable("Execution needs METAAPI_ACCOUNT_ID and a MetaApi token (EXECUTION_METAAPI_TOKEN or "
                                    "METAAPI_TOKEN).")
        return cls(tok.get_secret_value(), settings.metaapi_account_id.strip(), settings.metaapi_domain,
                   settings.metaapi_region, settings.metaapi_timeout_seconds)

    def _read(self, path: str, params: dict[str, Any] | None = None, what: str = "request") -> Any:
        from aurum.gateways.metaapi_gateway import MetaApiError
        try:
            return self.http.read(path, params, what=what)
        except MetaApiError as exc:
            if exc.status == 404:
                return None
            raise BrokerUnavailable(str(exc)) from exc

    def connect(self) -> AccountInfo:
        from aurum.gateways.metaapi_gateway import MetaApiError
        try:
            acc = self.http.account()
            state, status = str(acc.get("state", "")).upper(), str(acc.get("connectionStatus", "")).upper()
            if state and state != "DEPLOYED":
                raise BrokerUnavailable(f"The MetaApi account is {state}, not DEPLOYED (AURUM never deploys accounts).")
            if status and status != "CONNECTED":
                raise BrokerUnavailable(f"The MetaApi account is {status} to the broker.")
            region = (self.region or str(acc.get("region") or "")).strip()
            if not region:
                raise BrokerUnavailable("MetaApi did not report the account's region; set METAAPI_REGION.")
            self.http.resolve_hosts(region)
        except MetaApiError as exc:
            raise BrokerUnavailable(str(exc)) from exc
        self._connected = True
        return self.account()

    def account(self) -> AccountInfo:
        a = self._read("/account-information", what="account information")
        if not isinstance(a, dict):
            raise BrokerUnavailable("MetaApi returned no account information.")
        mode = str(a.get("marginMode") or "")
        return AccountInfo(
            login=str(a.get("login") or ""), server=str(a.get("server") or ""), broker=str(a.get("broker") or ""),
            currency=str(a.get("currency") or ""), environment=_ENV.get(str(a.get("type") or ""), "UNKNOWN"),
            leverage=int(_d(a.get("leverage")) or 0), balance=_d(a.get("balance")) or Decimal(0),
            equity=_d(a.get("equity")) or Decimal(0), free_margin=_d(a.get("freeMargin")) or Decimal(0),
            margin=_d(a.get("margin")) or Decimal(0), margin_level=_d(a.get("marginLevel")),
            trade_allowed=a.get("tradeAllowed"), investor_mode=a.get("investorMode"),
            margin_mode="hedging" if "HEDGING" in mode else "netting" if "NETTING" in mode else "unknown")

    def symbol(self, broker_symbol: str) -> SymbolInfo | None:
        s = self._read(f"/symbols/{urlquote(broker_symbol, safe='')}/specification", what=f"{broker_symbol} specification")
        if not isinstance(s, dict) or not s:
            return None
        point = _d(s.get("point")) or (Decimal(1).scaleb(-int(s.get("digits") or 0)))
        return SymbolInfo(
            broker_symbol=broker_symbol, digits=int(s.get("digits") or 0), point=point,
            tick_size=_d(s.get("tickSize")) or point, min_volume=_d(s.get("minVolume")) or Decimal("0.01"),
            max_volume=_d(s.get("maxVolume")) or Decimal(100), volume_step=_d(s.get("volumeStep")) or Decimal("0.01"),
            contract_size=_d(s.get("contractSize")), stops_level=int(_d(s.get("stopsLevel")) or 0),
            freeze_level=int(_d(s.get("freezeLevel")) or 0),
            trade_mode=_TRADE_MODES.get(str(s.get("tradeMode") or "SYMBOL_TRADE_MODE_FULL"), str(s.get("tradeMode"))),
            execution_mode=s.get("executionMode"), filling_modes=tuple(s.get("fillingModes") or ()),
            order_types=tuple(str(x).replace("SYMBOL_ORDER_", "") for x in s.get("allowedOrderTypes") or ()),
            expiration_modes=tuple(str(x).replace("SYMBOL_EXPIRATION_", "") for x in s.get("allowedExpirationModes") or ()))

    def quote(self, broker_symbol: str) -> Quote | None:
        p = self._read(f"/symbols/{urlquote(broker_symbol, safe='')}/current-price", {"keepSubscription": "true"},
                       what=f"{broker_symbol} price")
        if not isinstance(p, dict) or p.get("bid") is None:
            return None
        now = datetime.now(UTC)
        at = _t(p.get("time")) or now
        self._learn_offset(at, now)
        return Quote(bid=_d(p["bid"]), ask=_d(p.get("ask") or p["bid"]), at=at - self.clock_offset)

    def _learn_offset(self, at: datetime, now: datetime) -> None:
        ahead = at - self.clock_offset - now
        if ahead <= CLOCK_TOLERANCE:
            return
        step = timedelta(minutes=30)
        extra = step * round(ahead / step)
        if extra >= step and self.clock_offset + extra <= MAX_CLOCK_OFFSET:
            self.clock_offset += extra

    def positions(self) -> list[BrokerPosition]:
        rows = self._read("/positions", what="open positions") or []
        out = []
        for p in rows if isinstance(rows, list) else []:
            if not p.get("id"):
                continue
            out.append(BrokerPosition(
                position_id=str(p["id"]), symbol=str(p.get("symbol") or ""), side=_side(p.get("type")) or "",
                volume=_d(p.get("volume")) or Decimal(0), open_price=_d(p.get("openPrice")) or Decimal(0),
                current_price=_d(p.get("currentPrice")), stop_loss=_d(p.get("stopLoss")), take_profit=_d(p.get("takeProfit")),
                profit=_d(p.get("unrealizedProfit") if p.get("unrealizedProfit") is not None else p.get("profit")),
                swap=_d(p.get("swap")), commission=_d(p.get("commission")),
                magic=int(p["magic"]) if p.get("magic") not in (None, "") else None, client_id=p.get("clientId"),
                comment=p.get("comment"), opened_at=_t(p.get("time"))))
        return out

    def orders(self) -> list[BrokerOrder]:
        rows = self._read("/orders", what="pending orders") or []
        return [BrokerOrder(order_id=str(o["id"]), symbol=str(o.get("symbol") or ""), order_type=str(o.get("type") or ""),
                            volume=_d(o.get("currentVolume") or o.get("volume")) or Decimal(0), open_price=_d(o.get("openPrice")),
                            stop_loss=_d(o.get("stopLoss")), take_profit=_d(o.get("takeProfit")), client_id=o.get("clientId"))
                for o in (rows if isinstance(rows, list) else []) if o.get("id")]

    def deals(self, since: datetime, until: datetime) -> list[BrokerDeal]:
        from aurum.gateways.metaapi_gateway import _iso
        body = self._read(f"/history-deals/time/{_iso(since)}/{_iso(until)}", {"limit": 1000}, what="deal history") or []
        rows = body.get("deals", []) if isinstance(body, dict) else body
        out = []
        for d in rows if isinstance(rows, list) else []:
            at = _t(d.get("time"))
            if not d.get("id") or at is None:
                continue
            entry = str(d.get("entryType") or "").replace("DEAL_ENTRY_", "") or None
            out.append(BrokerDeal(deal_id=str(d["id"]), order_id=str(d.get("orderId") or "") or None,
                                  position_id=str(d.get("positionId") or "") or None, symbol=str(d.get("symbol") or ""),
                                  side=_side(d.get("type")), entry=entry, volume=_d(d.get("volume")) or Decimal(0),
                                  price=_d(d.get("price")) or Decimal(0), client_id=d.get("clientId"), at=at))
        return out

    def history_orders(self, since: datetime, until: datetime) -> list[BrokerHistoryOrder]:
        from aurum.gateways.metaapi_gateway import _iso
        body = self._read(f"/history-orders/time/{_iso(since)}/{_iso(until)}", {"limit": 1000}, what="order history") or []
        rows = body.get("historyOrders", []) if isinstance(body, dict) else body
        return [BrokerHistoryOrder(order_id=str(o["id"]), symbol=str(o.get("symbol") or ""),
                                   state=str(o.get("state") or "").replace("ORDER_STATE_", ""),
                                   position_id=str(o.get("positionId") or "") or None, client_id=o.get("clientId"),
                                   done_at=_t(o.get("doneTime")))
                for o in (rows if isinstance(rows, list) else []) if o.get("id")]

    def send(self, instruction: TradeInstruction) -> TradeResult:
        """A call that changes the account. Never retried: a timeout or 5xx raises BrokerAmbiguous. (Module 09 may send a
        CANCEL again on a later pass: cancelling a pending order can only reduce exposure.)"""
        if not self._connected or self.http.client_url is None:
            raise BrokerUnavailable("Not connected to MetaApi.")
        if instruction.action == "CANCEL":
            if not instruction.order_id:
                raise BrokerRefused("A cancel needs the broker order id.", "NO_ORDER_ID")
            body: dict[str, Any] = {"actionType": "ORDER_CANCEL", "orderId": instruction.order_id}
        else:
            body = {"actionType": _ACTIONS[instruction.action], "clientId": instruction.client_id,
                    "comment": instruction.comment, "magic": instruction.magic}
        if instruction.action in _NEW_ORDER:
            body["symbol"] = instruction.symbol
        if instruction.action in ("BUY_LIMIT", "SELL_LIMIT"):
            if instruction.open_price is None:
                raise BrokerRefused("A limit order needs its price.", "NO_OPEN_PRICE")
            body["openPrice"] = float(instruction.open_price)
            if instruction.expires_at is not None:
                body["expiration"] = {"type": "ORDER_TIME_SPECIFIED",
                                      "time": (instruction.expires_at + self.clock_offset).astimezone(UTC)
                                      .isoformat(timespec="milliseconds")
                                      .replace("+00:00", "Z")}
        if instruction.volume is not None:
            body["volume"] = float(instruction.volume)
        if instruction.stop_loss is not None:
            body["stopLoss"] = float(instruction.stop_loss)
        if instruction.take_profit is not None:
            body["takeProfit"] = float(instruction.take_profit)
        if instruction.position_id:
            body["positionId"] = instruction.position_id
        if instruction.slippage_points is not None and instruction.action in ("BUY", "SELL"):
            body["slippage"] = instruction.slippage_points
        url = f"{self.http.client_url}/users/current/accounts/{self.http.account_id}/trade"
        try:
            with httpx.Client(timeout=self.trade_timeout, transport=self._transport, follow_redirects=False,
                              headers={"auth-token": self._token}) as client:
                resp = client.post(url, json=body)
        except httpx.ConnectError as exc:
            raise BrokerUnavailable(f"Could not connect to MetaApi to send the order ({type(exc).__name__}).") from exc
        except httpx.HTTPError as exc:          # timeout or dropped connection after the request may have left
            raise BrokerAmbiguous(f"No answer from MetaApi after sending the order ({type(exc).__name__}).") from exc
        try:
            data = resp.json()
        except ValueError:
            data = {}
        data = data if isinstance(data, dict) else {}
        code = str(data.get("stringCode") or data.get("error") or "")
        if resp.status_code >= 500:
            raise BrokerAmbiguous(f"MetaApi returned HTTP {resp.status_code} for the order; outcome unknown.")
        if resp.status_code in (401, 403):
            raise BrokerUnavailable(f"MetaApi refused the token for trading (HTTP {resp.status_code}). Nothing was sent.")
        if resp.status_code >= 400 or code not in _DONE:
            details = _details(data.get("details"))
            message = str(data.get("message") or f"HTTP {resp.status_code}")
            raise BrokerRefused((message + (f": {details}" if details else ""))[:400] or "refused", code or None,
                                data.get("numericCode"),
                                {k: data.get(k) for k in ("numericCode", "stringCode", "error", "message", "details")})
        return TradeResult(outcome=_DONE[code], code=code, message=str(data.get("message") or "")[:300],
                           order_id=str(data.get("orderId") or "") or None, position_id=str(data.get("positionId") or "") or None,
                           raw={k: data.get(k) for k in ("numericCode", "stringCode", "message", "orderId", "positionId")})

    def close(self) -> None:
        self.http.close()
