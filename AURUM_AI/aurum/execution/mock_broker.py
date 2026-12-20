"""A scripted MT5 DEMO broker for tests and development (EXECUTION_BROKER=mock). Never touches a network.

Behaviour is set with plain attributes, so a test can simulate each broker situation the spec lists: a fill, a partial
fill, a refusal with any MT5 return code (invalid volume, no money, market closed, requote, ...), a connection that is
down before sending, and a timeout *after* the order reached the broker (``ambiguous_after_fill=True``: the position
exists but the call raises BrokerAmbiguous, which is the case reconciliation must handle without a second order).
"""
from __future__ import annotations

import itertools
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from aurum.execution.broker import (
    AccountInfo,
    BrokerAmbiguous,
    BrokerDeal,
    BrokerOrder,
    BrokerPosition,
    BrokerRefused,
    BrokerUnavailable,
    Quote,
    SymbolInfo,
    TradeInstruction,
    TradeResult,
)

_ids = itertools.count(5_000_001)


class MockBroker:
    name = "mock"

    def __init__(self, clock: Callable[[], datetime] | None = None, login: str = "1001", environment: str = "DEMO"):
        self.clock = clock or (lambda: datetime.now(UTC))
        self.login, self.environment = login, environment
        self.investor_mode: bool | None = False
        self.trade_allowed: bool | None = True
        self.balance = self.equity = self.free_margin = Decimal(10000)
        self.leverage = 100
        self.down = False                       # every call raises BrokerUnavailable
        self.refuse: tuple[str, str] | None = None   # (stringCode, message) for the next send
        self.ambiguous = False                  # send raises BrokerAmbiguous, nothing happens at the broker
        self.ambiguous_after_fill = False       # send raises BrokerAmbiguous, but the order WAS executed
        self.partial_fraction: Decimal | None = None
        self.quote_age_seconds = 1
        self.prices: dict[str, tuple[Decimal, Decimal]] = {"EURUSD": (Decimal("1.10000"), Decimal("1.10010")),
                                                           "GBPUSD": (Decimal("1.27000"), Decimal("1.27012")),
                                                           "XAUUSD": (Decimal("2400.00"), Decimal("2400.30"))}
        self.specs: dict[str, SymbolInfo] = {
            "EURUSD": SymbolInfo("EURUSD", 5, Decimal("0.00001"), Decimal("0.00001"), Decimal("0.01"), Decimal(50),
                                 Decimal("0.01"), Decimal(100000), 10, 5, "FULL", "SYMBOL_TRADE_EXECUTION_MARKET"),
            "GBPUSD": SymbolInfo("GBPUSD", 5, Decimal("0.00001"), Decimal("0.00001"), Decimal("0.01"), Decimal(50),
                                 Decimal("0.01"), Decimal(100000), 10, 5, "FULL", "SYMBOL_TRADE_EXECUTION_MARKET"),
            "XAUUSD": SymbolInfo("XAUUSD", 2, Decimal("0.01"), Decimal("0.01"), Decimal("0.01"), Decimal(20),
                                 Decimal("0.01"), Decimal(100), 20, 10, "FULL", "SYMBOL_TRADE_EXECUTION_MARKET")}
        self.open: dict[str, BrokerPosition] = {}
        self.pending: list[BrokerOrder] = []
        self.history: list[BrokerDeal] = []
        self.sent: list[TradeInstruction] = []

    def _up(self) -> None:
        if self.down:
            raise BrokerUnavailable("Mock broker is down (test).")

    def connect(self) -> AccountInfo:
        self._up()
        return self.account()

    def account(self) -> AccountInfo:
        self._up()
        return AccountInfo(login=self.login, server="Mock-Demo", broker="Mock Broker", currency="USD",
                           environment=self.environment, leverage=self.leverage, balance=self.balance, equity=self.equity,
                           free_margin=self.free_margin, margin=Decimal(0), margin_level=None,
                           trade_allowed=self.trade_allowed, investor_mode=self.investor_mode, margin_mode="hedging")

    def symbol(self, broker_symbol: str) -> SymbolInfo | None:
        self._up()
        return self.specs.get(broker_symbol)

    def quote(self, broker_symbol: str) -> Quote | None:
        self._up()
        p = self.prices.get(broker_symbol)
        if p is None:
            return None
        from datetime import timedelta
        return Quote(p[0], p[1], self.clock() - timedelta(seconds=self.quote_age_seconds))

    def positions(self) -> list[BrokerPosition]:
        self._up()
        return list(self.open.values())

    def orders(self) -> list[BrokerOrder]:
        self._up()
        return list(self.pending)

    def deals(self, since: datetime, until: datetime) -> list[BrokerDeal]:
        self._up()
        return [d for d in self.history if since <= d.at <= until]

    def add_position(self, **kw: Any) -> BrokerPosition:
        defaults: dict[str, Any] = {"position_id": str(next(_ids)), "symbol": "EURUSD", "side": "BUY", "volume": Decimal("0.10"),
                                    "open_price": Decimal("1.10000"), "current_price": Decimal("1.10000"),
                                    "stop_loss": None, "take_profit": None, "profit": Decimal(0), "swap": Decimal(0),
                                    "commission": Decimal(0), "magic": None, "client_id": None, "comment": None,
                                    "opened_at": self.clock()}
        defaults.update(kw)
        p = BrokerPosition(**defaults)
        self.open[p.position_id] = p
        return p

    def send(self, ins: TradeInstruction) -> TradeResult:
        self._up()
        self.sent.append(ins)
        if self.ambiguous:
            raise BrokerAmbiguous("Mock timeout after sending (test).")
        if self.refuse:
            code, msg = self.refuse
            raise BrokerRefused(msg, code, None, {"stringCode": code, "message": msg})
        now = self.clock()
        oid = str(next(_ids))
        if ins.action in ("BUY", "SELL"):
            bid, ask = self.prices[ins.symbol]
            price = ask if ins.action == "BUY" else bid
            vol = ins.volume or Decimal(0)
            outcome = "done"
            if self.partial_fraction is not None:
                vol, outcome = (vol * self.partial_fraction).quantize(Decimal("0.01")), "partial"
            pid = str(next(_ids))
            self.open[pid] = BrokerPosition(pid, ins.symbol, ins.action, vol, price, price, ins.stop_loss, ins.take_profit,
                                            Decimal(0), Decimal(0), Decimal(0), ins.magic, ins.client_id, ins.comment, now)
            self.history.append(BrokerDeal(str(next(_ids)), oid, pid, ins.symbol, ins.action, "IN", vol, price, ins.client_id, now))
            result = TradeResult(outcome, "TRADE_RETCODE_DONE" if outcome == "done" else "TRADE_RETCODE_DONE_PARTIAL",
                                 "Request completed", oid, pid)
        else:
            p = self.open.get(ins.position_id or "")
            if p is None:
                raise BrokerRefused("Position not found", "TRADE_RETCODE_POSITION_CLOSED")
            if ins.action == "MODIFY":
                self.open[p.position_id] = BrokerPosition(**{**p.__dict__, "stop_loss": ins.stop_loss if ins.stop_loss is not None
                                                             else p.stop_loss, "take_profit": ins.take_profit
                                                             if ins.take_profit is not None else p.take_profit})
            elif ins.action == "CLOSE":
                del self.open[p.position_id]
                self.history.append(BrokerDeal(str(next(_ids)), oid, p.position_id, p.symbol, "SELL" if p.side == "BUY" else "BUY",
                                               "OUT", p.volume, p.current_price or p.open_price, ins.client_id, now))
            elif ins.action == "CLOSE_PARTIAL":
                self.open[p.position_id] = BrokerPosition(**{**p.__dict__, "volume": p.volume - (ins.volume or Decimal(0))})
            result = TradeResult("done", "TRADE_RETCODE_DONE", "Request completed", oid, p.position_id)
        if self.ambiguous_after_fill:
            raise BrokerAmbiguous("Mock timeout after the broker executed the order (test).")
        return result

    def close(self) -> None:
        pass
