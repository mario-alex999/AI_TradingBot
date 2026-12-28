"""Test world for Module 09: the real Module 07 service and database (from the Module 07 harness), a controlled Module 06
(FakeRisk plus a consume record), and the scripted MockBroker. Nothing touches a network or a real broker."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from m07_harness import H

from aurum.execution.mock_broker import MockBroker
from aurum.execution.service import ExecutionService


class Risk09:
    """Module 06 as Module 09 sees it: validate + consume, backed by the Module 07 harness's FakeRisk."""

    def __init__(self, fake: Any):
        self.fake = fake
        self.consumed: list[str] = []
        self.refuse_consume = False

    def validate(self, assessment_id: str) -> dict[str, Any]:
        out = self.fake.validate(assessment_id)
        if assessment_id in self.consumed:
            return {**out, "valid": False, "reasons": ["Assessment is consumed; it cannot be reused."]}
        return {**out, "final_volume": self.fake.volume, "expires_at": "later"}

    def consume(self, assessment_id: str, reason: str, correlation_id: Any) -> None:
        if self.refuse_consume:
            raise RuntimeError("ASSESSMENT_NOT_VALID")
        self.consumed.append(assessment_id)

    def active_locks(self, symbol: Any, account_login: Any) -> list[dict[str, Any]]:
        if self.fake.unavailable:
            raise RuntimeError("Module 06 is unavailable (test)")
        return [lk for lk in self.fake.locks if lk.get("scope") == "global"
                or (lk.get("scope") == "account" and str(lk.get("scope_value")) == str(account_login))
                or (lk.get("scope") == "instrument" and lk.get("scope_value") == symbol)]


def settings(**over: Any) -> SimpleNamespace:
    base = dict(execution_mode="demo", execution_allowed_logins="1001", execution_limit_max_hours=24,
                execution_market_entry_fraction=0.25,
                execution_max_wait_minutes=10, execution_max_orders_per_day=5,
                execution_quote_max_age_seconds=30, execution_max_spread_fraction=0.3, execution_unknown_review_minutes=5,
                execution_budget_seconds=15)
    base.update(over)
    return SimpleNamespace(**base)


class X:
    def __init__(self, tmp_path: Path, root: Path):
        self.h = H(tmp_path, root)
        self.broker = MockBroker(clock=self.h.clock)
        # the test ideas buy at 1.10010 (EURUSD) / 1.27012 (GBPUSD): the market starts 5 pips above, so the BUY LIMIT
        # rests until reach_entry() brings the price down to it
        self.broker.prices["EURUSD"] = (Decimal("1.10050"), Decimal("1.10060"))
        self.broker.prices["GBPUSD"] = (Decimal("1.27050"), Decimal("1.27062"))
        self.risk = Risk09(self.h.risk)
        self.settings = settings()
        self.svc = self.make()

    def make(self, **over: Any) -> ExecutionService:
        if over:
            for k, v in over.items():
                setattr(self.settings, k, v)
        return ExecutionService(self.h.engine, self.settings, approvals=lambda: self.h.svc, risk=self.risk,
                                broker_factory=lambda: self.broker,
                                symbol_map={"EURUSD": "EURUSD", "GBPUSD": "GBPUSD", "XAUUSD": "XAUUSD"}, clock=self.h.clock)

    def approved(self, n: int = 1, **idea: Any) -> str:
        aid = self.h.ingest(n, **idea)["approval_id"]
        assert self.h.approve(aid)["status"] == "EXECUTION_PENDING"
        return aid

    def status07(self, aid: str) -> str:
        return self.h.view(aid)["status"]

    def only(self) -> dict[str, Any]:
        items = self.svc.requests()["items"]
        assert len(items) == 1, items
        return items[0]

    def detail(self) -> dict[str, Any]:
        return self.svc.request_detail(self.only()["execution_request_id"])

    def reach_entry(self, symbol: str = "EURUSD") -> None:
        """The price comes down to the test idea's entry: a resting BUY LIMIT there fills on the next broker read."""
        self.broker.prices[symbol] = {"EURUSD": (Decimal("1.10000"), Decimal("1.10010")),
                                      "GBPUSD": (Decimal("1.27000"), Decimal("1.27012"))}[symbol]

    def place_and_fill(self) -> dict[str, Any]:
        self.svc.run_once()
        assert self.only()["status"] == "PLACED", self.only()
        self.reach_entry()
        self.svc.run_once()
        return self.only()

    def actions(self) -> list[str]:
        return [i.action for i in self.broker.sent]

    def advance(self, **kw: Any) -> None:
        self.h.clock.advance(**kw)

    def open_position(self, **kw: Any) -> Any:
        p = self.broker.add_position(**kw)
        row = {"position_id": p.position_id, "account_login": "1001", "symbol": p.symbol, "side": p.side,
               "volume": p.volume, "entry_price": p.open_price, "current_price": p.current_price, "stop_loss": p.stop_loss,
               "take_profit": p.take_profit, "unrealized_pnl": Decimal(0), "realized_pnl": None, "status": "OPEN",
               "opened_at": self.h.clock() - timedelta(hours=1)}
        self.h.positions.rows = [row]
        return p
