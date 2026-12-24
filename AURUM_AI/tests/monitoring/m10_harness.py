"""Test world for Module 10: the Module 09 world (real Module 07 service and database, a controlled Module 06, the scripted
MockBroker) plus helpers that write what the account mirror would store (snapshots, deals, rebuilt positions).
Module 10 itself only reads these rows."""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from m09_harness import X

from aurum.account.db_models import AccountDeal, AccountSnapshot, TradeRecord
from aurum.database.connection import session_scope
from aurum.monitoring.service import MonitoringService

LOGIN = 1001


class W:
    def __init__(self, tmp_path: Path, root: Path):
        self.x = X(tmp_path, root)
        self.engine = self.x.h.engine
        self.clock = self.x.h.clock
        self.settings = self.x.settings
        self.settings.monitoring_report_timezone = "Africa/Lagos"
        self.settings.risk_max_daily_loss_pct = 3.0
        self.sent: list[tuple[str, str]] = []
        self._ticket = 5000

    def svc(self, **channels: Any) -> MonitoringService:
        return MonitoringService(self.engine, self.settings, clock=self.clock, channels=channels or {})

    # ---- account mirror rows --------------------------------------------------------------------------------------------
    def snapshot(self, balance: float, equity: float, at: datetime | None = None, mode: str = "DEMO", login: int = LOGIN,
                 margin: float | None = None, margin_level: float | None = None, currency: str = "USD") -> None:
        with session_scope(self.engine) as s:
            s.add(AccountSnapshot(captured_at=at or self.clock(), login=login, server="Demo", currency=currency,
                                  trade_mode=mode, leverage=100, balance=balance, equity=equity, margin=margin,
                                  margin_free=None, margin_level=margin_level, profit=equity - balance))

    def deal(self, position_id: int, pnl: float, at: datetime, login: int = LOGIN, kind: int = 1, entry: int = 1,
             commission: float = 0.0) -> None:
        self._ticket += 1
        with session_scope(self.engine) as s:
            s.add(AccountDeal(login=login, ticket=self._ticket, position_id=position_id, ts_utc=at, type=kind, entry=entry,
                              symbol="EURUSD", volume=0.1, price=1.1, profit=pnl, swap=0.0, commission=commission, fee=0.0))

    def cash(self, amount: float, at: datetime, login: int = LOGIN) -> None:
        self._ticket += 1
        with session_scope(self.engine) as s:
            s.add(AccountDeal(login=login, ticket=self._ticket, position_id=None, ts_utc=at, type=2, entry=None,
                              symbol=None, volume=None, price=None, profit=amount, swap=0.0, commission=0.0, fee=0.0))

    def position(self, position_id: int, pnl: float | None, *, opened: datetime, closed: datetime | None,
                 side: str = "buy", symbol: str = "EURUSD", login: int = LOGIN, with_deals: bool = True) -> None:
        with session_scope(self.engine) as s:
            s.add(TradeRecord(login=login, id=str(position_id), position_id=position_id, symbol=symbol, broker_symbol=symbol,
                              side=side, status="closed" if closed else "open", volume=0.1, open_time=opened,
                              open_price=1.1, close_time=closed, close_price=1.1 if closed else None, stop_loss=1.09,
                              take_profit=1.12, pnl=pnl or 0.0, strategy=None, magic=None))
        if with_deals and closed is not None and pnl is not None:
            self.deal(position_id, 0.0, opened, login, kind=0, entry=0)
            self.deal(position_id, pnl, closed, login)

    def traded(self, pnl: float, *, hours_ago: float = 2, n: int = 1, held_hours: float = 1.0) -> dict[str, Any]:
        """A full AURUM trade: idea -> approval -> limit order filled by Module 09 -> position closed with ``pnl``."""
        aid = self.x.approved(n=n)
        mine = lambda: [r for r in self.x.svc.requests()["items"] if r["approval_id"] == aid][0]   # noqa: E731
        self.x.svc.run_once()
        assert mine()["status"] == "PLACED", mine()
        self.x.reach_entry()
        self.x.svc.run_once()
        req = mine()
        assert req["status"] == "FILLED", req
        pid = int(req["position_id"])
        close = self.clock() - timedelta(hours=hours_ago)
        self.position(pid, pnl, opened=close - timedelta(hours=held_hours), closed=close)
        self.away_from_entry()
        return req

    def away_from_entry(self) -> None:
        """Back to the starting quote, above the test idea's BUY LIMIT entry, so the next order rests instead of waiting."""
        self.x.broker.prices["EURUSD"] = (Decimal("1.10050"), Decimal("1.10060"))

    def risk_amount(self, approval_id: str) -> float | None:
        from aurum.approvals.db_models import ApprovalRequest
        with session_scope(self.engine) as s:
            a = s.get(ApprovalRequest, approval_id)
            return float(a.risk_amount) if a and a.risk_amount is not None else None
