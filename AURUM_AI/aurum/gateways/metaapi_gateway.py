"""Read-only gateway to an MT5 DEMO account through MetaApi's cloud REST API (https://metaapi.cloud).

Why: the MetaTrader5 Python package only runs on Windows next to a terminal. MetaApi runs the terminal in its cloud, so
the same broker account can be read from macOS, Linux or the hosted API (Vercel) with plain HTTPS.

This class has the same public surface as :class:`aurum.gateways.mt5_gateway.MT5Gateway` (connect, report, clock,
symbol_spec, tick, copy_rates, account_snapshot, deals, pending_orders, verify_clock, shutdown), and returns data in
the same shapes, so the collector, the quote stream and the account mirror work unchanged.

SECURITY
* Read-only: the HTTP client below can only send GET requests, and only to an allowlist of read paths. MetaApi's
  trade, deploy and undeploy endpoints are POSTs and cannot be reached from here. Connect MetaApi with the account's
  investor (read-only) password so the broker itself refuses any trade; METAAPI_REQUIRE_INVESTOR=true enforces it.
* DEMO only: the account type is checked on every connect; a CONTEST or REAL account raises NonDemoAccountError.
* The token travels in the ``auth-token`` header only, never in a URL, a log line or an error message.

Times: MetaApi documents its ``time`` fields as UTC, so this gateway's broker clock is UTC and the ``time`` / ``time_msc``
values it returns are UTC epochs (the MT5 package returns broker-server epochs). MT5_SERVER_TIMEZONE is not used.
Guard: some broker servers have been seen to return quote times on the broker's clock (for example one hour ahead). A
quote or the newest candle can never be in the future, so when one is ahead of now by a whole or half hour, that offset is
learned (separately for quotes and for candles) and taken off every later time of that kind. ``time_offsets`` shows it.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import httpx
import numpy as np

from aurum.config import TIMEFRAME_SECONDS, Settings
from aurum.gateways.mt5_gateway import (ACCOUNT_TRADE_MODES, BrokerClock, ClockCheck, ConnectionReport,
                                        MT5ConnectionError, MT5Error, NonDemoAccountError, ReadOnlyViolation)

log = logging.getLogger(__name__)

# AURUM timeframe -> MetaApi timeframe
TIMEFRAMES = {"M1": "1m", "M5": "5m", "M15": "15m", "M30": "30m", "H1": "1h", "H4": "4h", "D1": "1d", "W1": "1w"}
MAX_CANDLES_PER_REQUEST = 1000
MAX_DEALS_PER_REQUEST = 1000
FUTURE_TOLERANCE = timedelta(minutes=2)       # more than this ahead of now = a clock offset, not network jitter
MAX_OFFSET = timedelta(hours=14)

# MetaApi enum strings -> the MT5 package's integer constants, so stored rows look the same whichever backend wrote them.
ACCOUNT_TYPES = {"ACCOUNT_TRADE_MODE_DEMO": 0, "ACCOUNT_TRADE_MODE_CONTEST": 1, "ACCOUNT_TRADE_MODE_REAL": 2}
DEAL_TYPES = {"DEAL_TYPE_BUY": 0, "DEAL_TYPE_SELL": 1, "DEAL_TYPE_BALANCE": 2, "DEAL_TYPE_CREDIT": 3,
              "DEAL_TYPE_CHARGE": 4, "DEAL_TYPE_CORRECTION": 5, "DEAL_TYPE_BONUS": 6, "DEAL_TYPE_COMMISSION": 7,
              "DEAL_TYPE_COMMISSION_DAILY": 8, "DEAL_TYPE_COMMISSION_MONTHLY": 9, "DEAL_TYPE_COMMISSION_AGENT_DAILY": 10,
              "DEAL_TYPE_COMMISSION_AGENT_MONTHLY": 11, "DEAL_TYPE_INTEREST": 12, "DEAL_TYPE_BUY_CANCELED": 13,
              "DEAL_TYPE_SELL_CANCELED": 14, "DEAL_DIVIDEND": 15, "DEAL_DIVIDEND_FRANKED": 16, "DEAL_TAX": 17}
DEAL_ENTRIES = {"DEAL_ENTRY_IN": 0, "DEAL_ENTRY_OUT": 1, "DEAL_ENTRY_INOUT": 2, "DEAL_ENTRY_OUT_BY": 3}
ORDER_TYPES = {"ORDER_TYPE_BUY": 0, "ORDER_TYPE_SELL": 1, "ORDER_TYPE_BUY_LIMIT": 2, "ORDER_TYPE_SELL_LIMIT": 3,
               "ORDER_TYPE_BUY_STOP": 4, "ORDER_TYPE_SELL_STOP": 5, "ORDER_TYPE_BUY_STOP_LIMIT": 6,
               "ORDER_TYPE_SELL_STOP_LIMIT": 7, "ORDER_TYPE_CLOSE_BY": 8}
SYMBOL_TRADE_MODES = {"SYMBOL_TRADE_MODE_DISABLED": "DISABLED", "SYMBOL_TRADE_MODE_LONGONLY": "LONGONLY",
                      "SYMBOL_TRADE_MODE_SHORTONLY": "SHORTONLY", "SYMBOL_TRADE_MODE_CLOSEONLY": "CLOSEONLY",
                      "SYMBOL_TRADE_MODE_FULL": "FULL"}

# The only paths this gateway may read (relative to the account). Anything else is refused before a request is made.
_READ_PATHS = [re.compile(p) for p in (
    r"^$", r"^/account-information$", r"^/orders$", r"^/positions$", r"^/server-time$",
    r"^/history-deals/time/[^/]+/[^/]+$", r"^/history-orders/time/[^/]+/[^/]+$", r"^/symbols/[^/]+/specification$",
    r"^/symbols/[^/]+/current-price$",
    r"^/historical-market-data/symbols/[^/]+/timeframes/[^/]+/candles$")]


def parse_time(value: Any) -> datetime | None:
    """MetaApi ISO time (``2026-12-15T02:43:46.123Z``) -> aware UTC datetime."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    t = datetime.fromisoformat(text)
    return t.astimezone(timezone.utc) if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _num(v: Any) -> float:
    try:
        return float(v) if v is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def _int_id(v: Any) -> int:
    try:
        return int(str(v)) if v not in (None, "") else 0
    except ValueError:
        return 0


class MetaApiError(MT5ConnectionError):
    """MetaApi refused or failed a request. The message never contains the token."""

    def __init__(self, message: str, status: int | None = None, timed_out: bool = False,
                 retry_after: float | None = None):
        super().__init__(message)
        self.status = status
        self.timed_out = timed_out
        self.retry_after = retry_after          # 429: seconds MetaApi asked us to wait before the next request

    @property
    def rate_limited(self) -> bool:
        return self.status == 429


RATE_LIMIT_MIN_PAUSE_SECONDS = 30.0
RATE_LIMIT_MAX_PAUSE_SECONDS = 300.0


def retry_after_seconds(resp: httpx.Response, now: datetime | None = None) -> float | None:
    """How long a 429 asks us to wait: MetaApi's ``metadata.recommendedRetryTime`` (UTC time), else ``Retry-After``."""
    now = now or datetime.now(timezone.utc)
    try:
        body = resp.json()
        when = parse_time(((body or {}).get("metadata") or {}).get("recommendedRetryTime")) if isinstance(body, dict) else None
        if when is not None:
            return max(0.0, (when - now).total_seconds())
    except (ValueError, AttributeError, TypeError):
        pass
    header = resp.headers.get("retry-after")
    try:
        return max(0.0, float(header)) if header else None
    except ValueError:
        return None


class RateLimitPause:
    """Process-wide note that MetaApi is rate limiting this token. Optional reads (the dashboard's live quotes) stand
    down until it ends, so the reads that matter (Module 09's checks) get MetaApi's remaining allowance."""

    _until = 0.0

    @classmethod
    def note(cls, seconds: float | None, clock: Any = time.monotonic) -> float:
        pause = min(max(seconds or 0.0, RATE_LIMIT_MIN_PAUSE_SECONDS), RATE_LIMIT_MAX_PAUSE_SECONDS)
        cls._until = max(cls._until, clock() + pause)
        return pause

    @classmethod
    def remaining(cls, clock: Any = time.monotonic) -> float:
        return max(0.0, cls._until - clock())

    @classmethod
    def clear(cls) -> None:
        cls._until = 0.0


class MetaApiHttp:
    """GET-only client for one MetaApi account. There is deliberately no method that sends anything else."""

    def __init__(self, token: str, account_id: str, domain: str, timeout: float,
                 transport: httpx.BaseTransport | None = None):
        if not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", account_id or ""):
            raise MT5ConnectionError("METAAPI_ACCOUNT_ID is not a MetaApi account id (copy it from app.metaapi.cloud).")
        self._token, self.account_id, self.domain = token, account_id, domain.strip().strip("/")
        self.timeout = timeout
        self.deadline: float | None = None     # time.monotonic() after which no request is started (hosted worker tick)
        self._transport = transport
        self._http = httpx.Client(timeout=timeout, transport=transport, headers={"auth-token": token},
                                  follow_redirects=False)
        self.client_url: str | None = None
        self.market_url: str | None = None

    def close(self) -> None:
        self._http.close()

    @property
    def provisioning_url(self) -> str:
        return f"https://mt-provisioning-api-v1.{self.domain}"

    def _send(self, url: str, params: dict[str, Any] | None, timeout: float, fresh: bool) -> httpx.Response:
        if not fresh:
            return self._http.get(url, params=params, timeout=timeout)
        # A retry goes out on a new connection: a request that hangs on one MetaApi server often answers at once on
        # another, and reusing the pooled connection would send it back to the same one.
        with httpx.Client(timeout=timeout, transport=self._transport, headers={"auth-token": self._token},
                          follow_redirects=False) as client:
            return client.get(url, params=params)

    def _get(self, url: str, params: dict[str, Any] | None = None, what: str = "request",
             timeout: float | None = None, retries: int = 0) -> Any:
        attempt = 0
        while True:
            limit = min(self.timeout, timeout) if timeout else self.timeout
            if self.deadline is not None:
                left = self.deadline - time.monotonic()
                if left < 1:
                    raise MetaApiError(f"Time budget used up before the {what}; it is read on the next run.")
                limit = min(limit, left)
            try:
                resp = self._send(url, params, limit, fresh=attempt > 0)
                break
            except httpx.TimeoutException as exc:
                if attempt < retries:
                    attempt += 1
                    log.info("MetaApi did not answer the %s in %.0f s; retrying (%d/%d)", what, limit, attempt, retries)
                    continue
                raise MetaApiError(f"MetaApi did not answer the {what} ({type(exc).__name__}"
                                   f"{f', {attempt + 1} tries' if attempt else ''}).", timed_out=True) from exc
            except httpx.HTTPError as exc:
                raise MetaApiError(f"MetaApi did not answer the {what} ({type(exc).__name__}).") from exc
        if resp.status_code == 401:
            raise MetaApiError("MetaApi rejected METAAPI_TOKEN (401). Create a new token at app.metaapi.cloud.", 401)
        if resp.status_code == 403:
            raise MetaApiError(f"MetaApi refused the {what} (403): the token has no access to this account.", 403)
        if resp.status_code == 404:
            raise MetaApiError(f"MetaApi found nothing for the {what} (404).", 404)
        if resp.status_code == 429:
            wait = retry_after_seconds(resp)
            RateLimitPause.note(wait)
            raise MetaApiError(f"MetaApi rate limit reached during the {what} (429). Read less often.", 429,
                               retry_after=wait)
        if resp.status_code >= 400:
            detail = ""
            try:
                body = resp.json()
                detail = str(body.get("message", ""))[:200] if isinstance(body, dict) else ""
            except ValueError:
                pass
            raise MetaApiError(f"MetaApi returned HTTP {resp.status_code} for the {what}. {detail}".strip(),
                               resp.status_code)
        try:
            return resp.json()
        except ValueError as exc:
            raise MetaApiError(f"MetaApi returned no JSON for the {what}.", resp.status_code) from exc

    # ---- discovery (provisioning API)
    def account(self) -> dict[str, Any]:
        body = self._get(f"{self.provisioning_url}/users/current/accounts/{self.account_id}", what="account lookup")
        return body if isinstance(body, dict) else {}

    def resolve_hosts(self, region: str) -> None:
        body = self._get(f"{self.provisioning_url}/users/current/servers/mt-client-api", what="server lookup")
        client_domain = (body or {}).get("domain") if isinstance(body, dict) else None
        if not client_domain or not re.fullmatch(r"[A-Za-z0-9.-]+", str(client_domain)):
            raise MetaApiError("MetaApi did not say which domain serves the account.")
        if not re.fullmatch(r"[A-Za-z0-9-]+", region or ""):
            raise MetaApiError(f"MetaApi region {region!r} is not valid.")
        self.client_url = f"https://mt-client-api-v1.{region}.{client_domain}"
        self.market_url = f"https://mt-market-data-client-api-v1.{region}.{client_domain}"

    # ---- account reads (client API)
    def read(self, path: str, params: dict[str, Any] | None = None, market: bool = False, what: str = "request",
             timeout: float | None = None, retries: int = 0) -> Any:
        if not any(p.match(path) for p in _READ_PATHS):
            raise ReadOnlyViolation(f"Refusing MetaApi path {path!r}: not on the read-only allowlist.")
        base = self.market_url if market else self.client_url
        if base is None:
            raise MT5ConnectionError("Not connected to MetaApi. Call connect() first.")
        return self._get(f"{base}/users/current/accounts/{self.account_id}{path}", params, what, timeout, retries)


class MetaApiGateway:
    """Read-only, DEMO-only access to one MT5 account through MetaApi. Use as a context manager."""

    backend = "metaapi"

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        if settings.metaapi_token is None or not settings.metaapi_account_id:
            raise MT5ConnectionError("MARKET_DATA_BACKEND=metaapi needs METAAPI_TOKEN and METAAPI_ACCOUNT_ID.")
        self.api = MetaApiHttp(settings.metaapi_token.get_secret_value(), settings.metaapi_account_id.strip(),
                               settings.metaapi_domain, settings.metaapi_timeout_seconds, transport)
        self.connected = False
        self.clock: BrokerClock | None = None
        self.report: ConnectionReport | None = None
        self.investor_mode: bool | None = None
        self._points: dict[str, float] = {}
        self.time_offsets: dict[str, timedelta] = {"quotes": timedelta(0), "candles": timedelta(0)}
        self._now = lambda: datetime.now(timezone.utc)
        # Hosted feed: a shorter per-request timeout for candle reads, and the symbols whose candle read timed out in
        # this pass. Their remaining timeframes are skipped, so one slow symbol cannot use up the whole worker tick.
        self.candle_timeout: float | None = None
        self.candle_retries = 0
        self.slow_symbols: set[str] = set()

    def _learn_offset(self, kind: str, newest: datetime, now: datetime, period: timedelta = timedelta(0)) -> None:
        """``newest`` (a quote time, or the newest candle's open) cannot be later than now. If it is, by about a whole or
        half hour, that is the broker clock leaking through: remember the offset so it is taken off every later time."""
        ahead = newest - self.time_offsets[kind] - now
        if ahead <= FUTURE_TOLERANCE:
            return
        step = timedelta(minutes=30)
        extra = step * round(ahead / step)
        if extra < step or self.time_offsets[kind] + extra > MAX_OFFSET:
            return
        self.time_offsets[kind] += extra
        log.warning("MetaApi %s times are %s ahead of UTC; correcting them", kind, self.time_offsets[kind])

    # ---- lifecycle
    def __enter__(self) -> "MetaApiGateway":
        self.connect()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.shutdown()

    def connect(self) -> ConnectionReport:
        """Find the account, check it is deployed and connected to the broker, and that it is a DEMO account."""
        try:
            acc = self.api.account()
            state, status = str(acc.get("state", "")).upper(), str(acc.get("connectionStatus", "")).upper()
            if state and state != "DEPLOYED":
                raise MT5ConnectionError(f"The MetaApi account is {state}, not DEPLOYED. Deploy it at app.metaapi.cloud "
                                         f"(AURUM never deploys or undeploys accounts).")
            if status and status != "CONNECTED":
                raise MT5ConnectionError(f"The MetaApi account is {status} to the broker. Check the login, password "
                                         f"and server at app.metaapi.cloud.")
            region = (self.settings.metaapi_region or str(acc.get("region") or "")).strip()
            if not region:
                raise MT5ConnectionError("MetaApi did not report the account's region. Set METAAPI_REGION "
                                         "(for example new-york or london).")
            self.api.resolve_hosts(region)
            info = self.api.read("/account-information", what="account information")
            if not isinstance(info, dict):
                raise MetaApiError("MetaApi returned no account information.")
            mode = str(info.get("type") or "")
            mode_name = ACCOUNT_TRADE_MODES.get(ACCOUNT_TYPES.get(mode, -1), f"UNKNOWN({mode or 'missing'})")
            if mode != "ACCOUNT_TRADE_MODE_DEMO":
                raise NonDemoAccountError(f"Account {info.get('login')} on {info.get('server')} is a {mode_name} "
                                          f"account. AURUM Module 01 only connects to DEMO accounts - disconnecting.")
            self.investor_mode = info.get("investorMode")
            if self.settings.metaapi_require_investor and self.investor_mode is not True:
                raise MT5ConnectionError("METAAPI_REQUIRE_INVESTOR is on, but MetaApi did not confirm an investor "
                                         "(read-only) password. Reconnect the account in MetaApi with the investor password.")
            self.clock = BrokerClock("Etc/UTC")
            self.connected = True
            self.report = ConnectionReport(
                login=_int_id(info.get("login") or acc.get("login")), server=str(info.get("server") or acc.get("server") or ""),
                company=str(info.get("broker") or ""), currency=str(info.get("currency") or ""),
                leverage=int(_num(info.get("leverage"))), trade_mode=mode_name,
                terminal_name=f"MetaApi cloud ({acc.get('type') or 'cloud'}, {region})", terminal_build=None,
                terminal_path="", terminal_connected=True, broker_clock="UTC (MetaApi)")
            log.info("Connected to MT5 demo account through MetaApi",
                     extra={"login": self.report.login, "server": self.report.server, "region": region,
                            "investor_mode": self.investor_mode})
            return self.report
        except Exception:
            self.shutdown()
            raise

    def shutdown(self) -> None:
        """Close the HTTP client (MetaApi's cloud terminal keeps running; AURUM never undeploys it)."""
        self.connected = False
        self.api.close()

    def _require(self) -> BrokerClock:
        if not self.connected or self.clock is None:
            raise MT5ConnectionError("Not connected to MetaApi. Call connect() first.")
        return self.clock

    def verify_clock(self, instruments: list[Any], now_utc: datetime | None = None, **_: Any) -> ClockCheck:
        """MetaApi reports UTC times, so there is no broker time zone to get wrong. Checks the server is reachable."""
        self._require()
        try:
            body = self.api.read("/server-time", what="server time")
            server = parse_time(body.get("time") if isinstance(body, dict) else None)
        except MT5Error as exc:
            return ClockCheck("unknown", f"MetaApi server time not read ({exc}) - clock not verified")
        if server is None:
            return ClockCheck("unknown", "MetaApi returned no server time - clock not verified")
        now = now_utc or datetime.now(timezone.utc)
        drift = abs((server - now).total_seconds())
        if drift > 900:
            return ClockCheck("mismatch", f"MetaApi server time is {drift / 60:.0f} min away from this machine's "
                                          f"clock. Fix the system clock before collecting.")
        return ClockCheck("ok", "MetaApi returns UTC times (no broker time zone needed)")

    # ---- symbols
    def _price(self, broker_symbol: str) -> dict[str, Any] | None:
        try:
            body = self.api.read(f"/symbols/{quote(broker_symbol, safe='')}/current-price",
                                 {"keepSubscription": "true"}, what=f"{broker_symbol} price")
        except MetaApiError as exc:
            if exc.status == 404:
                return None
            raise
        return body if isinstance(body, dict) and body.get("bid") is not None else None

    def ensure_symbol(self, broker_symbol: str) -> dict[str, Any] | None:
        self._require()
        try:
            spec = self.api.read(f"/symbols/{quote(broker_symbol, safe='')}/specification",
                                 what=f"{broker_symbol} specification")
        except MetaApiError as exc:
            if exc.status == 404:
                log.warning("Symbol not available at broker", extra={"broker_symbol": broker_symbol})
                return None
            raise
        if not isinstance(spec, dict) or not spec:
            return None
        if spec.get("point"):
            self._points[broker_symbol] = float(spec["point"])
        return spec

    def symbol_spec(self, broker_symbol: str) -> dict[str, Any] | None:
        """Instrument specification in the same dict shape as MT5Gateway.symbol_spec (None if unavailable)."""
        spec = self.ensure_symbol(broker_symbol)
        if spec is None:
            return None
        price = self._price(broker_symbol) or {}
        point = _num(spec.get("point")) or None
        bid, ask = price.get("bid"), price.get("ask")
        spread = round((float(ask) - float(bid)) / point, 1) if point and bid is not None and ask is not None else None
        mode = SYMBOL_TRADE_MODES.get(str(spec.get("tradeMode") or "SYMBOL_TRADE_MODE_FULL"), str(spec.get("tradeMode")))
        return {
            "broker_symbol": broker_symbol, "digits": spec.get("digits"), "point": point,
            "contract_size": spec.get("contractSize"), "tick_size": spec.get("tickSize"),
            "tick_value": price.get("profitTickValue"), "volume_min": spec.get("minVolume"),
            "volume_max": spec.get("maxVolume"), "volume_step": spec.get("volumeStep"), "spread_points": spread,
            "bid": bid, "ask": ask, "trade_mode": mode, "trading_available": mode != "DISABLED",
            "currency_base": spec.get("baseCurrency"), "currency_profit": spec.get("profitCurrency"),
            "description": spec.get("description"), "path": spec.get("path"),
            "raw": {k: (v if isinstance(v, (int, float, str, bool)) or v is None else str(v)) for k, v in spec.items()},
        }

    def tick(self, broker_symbol: str) -> dict[str, Any] | None:
        """Latest bid/ask with UTC timestamp, same shape as MT5Gateway.tick. None if unavailable."""
        self._require()
        price = self._price(broker_symbol)
        if price is None:
            log.warning("No tick available", extra={"broker_symbol": broker_symbol})
            return None
        now = self._now()
        at = parse_time(price.get("time")) or now
        self._learn_offset("quotes", at, now)
        at = at - self.time_offsets["quotes"]
        point = self._points.get(broker_symbol)
        if point is None:
            spec = self.ensure_symbol(broker_symbol)
            point = _num(spec.get("point")) if spec else None
        bid, ask = float(price["bid"]), float(price.get("ask") or price["bid"])
        return {"broker_symbol": broker_symbol, "ts_utc": at, "mt5_time_msc": int(at.timestamp() * 1000),
                "bid": bid, "ask": ask, "last": None, "volume": 0.0,
                "spread_points": (ask - bid) / point if point else None}

    # ---- candles
    def copy_rates(self, broker_symbol: str, timeframe: str, start_pos: int, count: int) -> np.ndarray | None:
        """The newest ``count`` candles (after skipping ``start_pos``) as an MT5-style structured array, oldest first.
        ``time`` is a UTC epoch in seconds; ``spread`` and ``real_volume`` come from MetaApi when it has them."""
        self._require()
        if timeframe not in TIMEFRAME_SECONDS:
            raise ValueError(f"Unsupported timeframe {timeframe}")
        tf = TIMEFRAMES[timeframe]
        if broker_symbol in self.slow_symbols:
            raise MetaApiError(f"Skipped the {broker_symbol} {timeframe} candles: MetaApi did not answer an earlier "
                               f"{broker_symbol} candle request in this pass; they are read on the next run.")
        want = max(0, int(start_pos)) + max(0, int(count))
        bars: dict[int, dict[str, Any]] = {}
        start: datetime | None = None
        path = f"/historical-market-data/symbols/{quote(broker_symbol, safe='')}/timeframes/{tf}/candles"
        while len(bars) < want:
            params: dict[str, Any] = {"limit": min(MAX_CANDLES_PER_REQUEST, want - len(bars))}
            if start is not None:
                params["startTime"] = _iso(start)
            try:
                page = self.api.read(path, params, market=True, what=f"{broker_symbol} {timeframe} candles",
                                     timeout=self.candle_timeout, retries=self.candle_retries)
            except MetaApiError as exc:
                if exc.timed_out:
                    self.slow_symbols.add(broker_symbol)
                if exc.status == 404 and not bars:
                    log.warning("No candles available", extra={"broker_symbol": broker_symbol, "timeframe": timeframe})
                    return None
                raise
            added = 0
            oldest: datetime | None = None
            for c in page if isinstance(page, list) else []:
                try:
                    t = parse_time(c["time"])
                    o, h, lo, cl = (float(c[k]) for k in ("open", "high", "low", "close"))
                except (KeyError, TypeError, ValueError):
                    continue                     # a malformed candle is skipped, never guessed
                sec = int(t.timestamp())
                oldest = t if oldest is None or t < oldest else oldest
                if sec not in bars:
                    added += 1
                bars[sec] = {"time": sec, "open": o, "high": h, "low": lo, "close": cl,
                             "tick_volume": int(_num(c.get("tickVolume"))), "spread": int(_num(c.get("spread"))),
                             "real_volume": int(_num(c.get("volume")))}
            if not added or oldest is None:
                break                            # no older history
            start = oldest - timedelta(seconds=1)
        if not bars:
            return None
        newest = datetime.fromtimestamp(max(bars), timezone.utc)
        self._learn_offset("candles", newest, self._now())
        shift = int(self.time_offsets["candles"].total_seconds())
        if shift:
            bars = {k - shift: {**b, "time": b["time"] - shift} for k, b in bars.items()}
        ordered = [bars[k] for k in sorted(bars)]
        if start_pos:
            ordered = ordered[:-start_pos] if start_pos < len(ordered) else []
        ordered = ordered[-count:] if count else []
        dtype = [("time", "<i8"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"), ("close", "<f8"),
                 ("tick_volume", "<u8"), ("spread", "<i4"), ("real_volume", "<u8")]
        return np.array([tuple(b[n] for n, _ in dtype) for b in ordered], dtype=dtype)

    # ---- account (read-only)
    def account_snapshot(self) -> dict[str, Any]:
        """Current account information in the MT5 ``account_info()`` field names."""
        self._require()
        a = self.api.read("/account-information", what="account information")
        if not isinstance(a, dict):
            raise MetaApiError("MetaApi returned no account information.")
        mode = ACCOUNT_TYPES.get(str(a.get("type") or ""), -1)
        if mode != 0:
            raise NonDemoAccountError("The MetaApi account is no longer a DEMO account - disconnecting.")
        balance, equity, credit = _num(a.get("balance")), _num(a.get("equity")), _num(a.get("credit"))
        return {"login": _int_id(a.get("login")), "server": a.get("server"), "company": a.get("broker"),
                "name": a.get("name"), "currency": a.get("currency"), "leverage": int(_num(a.get("leverage"))),
                "trade_mode": mode, "balance": balance, "equity": equity, "credit": credit,
                "margin": _num(a.get("margin")), "margin_free": _num(a.get("freeMargin")),
                "margin_level": a.get("marginLevel"), "profit": round(equity - balance - credit, 2),
                "trade_allowed": a.get("tradeAllowed"), "investor_mode": a.get("investorMode")}

    def deals(self, from_utc: datetime, to_utc: datetime) -> list[dict[str, Any]]:
        """Deal history between two UTC instants, in the MT5 ``history_deals_get`` field names (times are UTC)."""
        self._require()
        out: list[dict[str, Any]] = []
        offset = 0
        while True:
            body = self.api.read(f"/history-deals/time/{_iso(from_utc)}/{_iso(to_utc)}",
                                 {"offset": offset, "limit": MAX_DEALS_PER_REQUEST}, what="deal history")
            page = body.get("deals", []) if isinstance(body, dict) else (body if isinstance(body, list) else [])
            for d in page:
                at = parse_time(d.get("time"))
                if at is None or not d.get("id"):
                    continue
                out.append({
                    "ticket": _int_id(d.get("id")), "order": _int_id(d.get("orderId")),
                    "position_id": _int_id(d.get("positionId")), "time": int(at.timestamp()),
                    "time_msc": int(at.timestamp() * 1000), "type": DEAL_TYPES.get(str(d.get("type")), -1),
                    "entry": DEAL_ENTRIES.get(str(d.get("entryType")), None), "symbol": d.get("symbol") or "",
                    "volume": _num(d.get("volume")), "price": _num(d.get("price")), "profit": _num(d.get("profit")),
                    "swap": _num(d.get("swap")), "commission": _num(d.get("commission")), "fee": 0.0,
                    "sl": _num(d.get("stopLoss")), "tp": _num(d.get("takeProfit")), "magic": int(_num(d.get("magic"))),
                    "comment": d.get("comment") or d.get("brokerComment") or "", "reason": d.get("reason")})
            if len(page) < MAX_DEALS_PER_REQUEST:
                return out
            offset += len(page)

    def open_positions(self) -> list[dict[str, Any]]:
        """The stop-loss and take-profit of each open position as the broker holds them now (read-only GET /positions).
        Deal history does not always carry them (MetaApi leaves them out of a filled limit order's entry deal)."""
        self._require()
        body = self.api.read("/positions", what="open positions")
        return [{"position_id": _int_id(p.get("id")), "sl": _num(p.get("stopLoss")), "tp": _num(p.get("takeProfit"))}
                for p in (body if isinstance(body, list) else []) if p.get("id")]

    def pending_orders(self) -> list[dict[str, Any]]:
        """Pending orders in the MT5 ``orders_get`` field names. Read-only: nothing here can place or cancel one."""
        self._require()
        body = self.api.read("/orders", what="pending orders")
        out = []
        for o in body if isinstance(body, list) else []:
            placed = parse_time(o.get("time"))
            exp = parse_time(o.get("expirationTime")) if o.get("expirationType") not in (None, "ORDER_TIME_GTC") else None
            out.append({
                "ticket": _int_id(o.get("id")), "type": ORDER_TYPES.get(str(o.get("type")), -1),
                "symbol": o.get("symbol") or "", "volume_initial": _num(o.get("volume")),
                "volume_current": _num(o.get("currentVolume") or o.get("volume")), "price_open": _num(o.get("openPrice")),
                "sl": _num(o.get("stopLoss")), "tp": _num(o.get("takeProfit")),
                "time_setup": int(placed.timestamp()) if placed else 0,
                "time_setup_msc": int(placed.timestamp() * 1000) if placed else 0,
                "time_expiration": int(exp.timestamp()) if exp else 0, "magic": int(_num(o.get("magic"))),
                "comment": o.get("comment") or ""})
        return out

    def closed_trades(self, from_utc: datetime, to_utc: datetime) -> list[Any]:
        from aurum.learning.sources import deals_to_trades
        clock = self._require()
        return deals_to_trades(self.deals(from_utc, to_utc), clock.to_utc)
