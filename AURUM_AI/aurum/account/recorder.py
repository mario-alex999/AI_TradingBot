"""Turns MT5 account_info / history_deals_get output into stored rows. Read-only towards MT5.

Raw deals are stored once (keyed by account login + deal ticket); every position touched by a sync is then rebuilt from ALL of its
stored deals, so overlapping windows, partial closes and netting reversals never double-count. Open positions come
from the deal history. Pending orders (not in the deal history until they fill) are listed with ``orders_get``, which
only reads; nothing here can place, change or cancel an order.

Every row carries the MT5 login it came from, so several people's linked accounts never mix: a recorder built with
``login=`` only reads and writes that account; without it, each sync uses the login the terminal reports.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import delete, func, select
from sqlalchemy.engine import Engine

from aurum.account.db_models import AccountDeal, AccountOrder, AccountSnapshot, TradeRecord
from aurum.account.deals import build_positions, deal_time, num
from aurum.database.connection import session_scope
from aurum.database.models import Instrument

log = logging.getLogger(__name__)

TRADE_MODES = {0: "DEMO", 1: "CONTEST", 2: "REAL"}
# MT5 ORDER_TYPE_*: 0/1 are market orders (only seen for an instant while they fill), 8 is a close-by request.
ORDER_TYPES = {2: "buy_limit", 3: "sell_limit", 4: "buy_stop", 5: "sell_stop", 6: "buy_stop_limit", 7: "sell_stop_limit"}
RAW_SNAPSHOT_DAYS = 7  # older snapshots are thinned to the last one of each UTC hour


def _utc_from_seconds(sec: float) -> datetime:
    return datetime.fromtimestamp(sec, tz=timezone.utc)


def snapshot_from_account(acc: dict[str, Any], at: datetime) -> dict[str, Any]:
    level = acc.get("margin_level")
    return {"captured_at": at, "login": int(acc.get("login") or 0), "server": acc.get("server"),
            "currency": str(acc.get("currency") or ""),
            "trade_mode": TRADE_MODES.get(acc.get("trade_mode"), str(acc.get("trade_mode"))),
            "leverage": int(acc.get("leverage") or 0) or None, "balance": num(acc.get("balance")),
            "equity": num(acc.get("equity")), "margin": num(acc.get("margin")), "margin_free": num(acc.get("margin_free")),
            "margin_level": num(level) if level and num(acc.get("margin")) > 0 else None, "profit": num(acc.get("profit"))}


def _deal_row(d: dict[str, Any], to_utc: Callable[[float], datetime]) -> dict[str, Any]:
    return {"ticket": int(d["ticket"]), "position_id": int(d.get("position_id") or 0) or None, "ts_utc": deal_time(d, to_utc),
            "type": int(d.get("type") or 0), "entry": d.get("entry"), "symbol": d.get("symbol") or None,
            "volume": num(d.get("volume")), "price": num(d.get("price")), "profit": num(d.get("profit")),
            "swap": num(d.get("swap")), "commission": num(d.get("commission")), "fee": num(d.get("fee")),
            "sl": num(d.get("sl")) or None, "tp": num(d.get("tp")) or None, "magic": int(d.get("magic") or 0) or None,
            "comment": (d.get("comment") or None)}


def _as_deal(r: AccountDeal) -> dict[str, Any]:
    """A stored row back in MT5 deal form (times already UTC)."""
    return {"ticket": r.ticket, "position_id": r.position_id, "time_msc": r.ts_utc.timestamp() * 1000, "type": r.type,
            "entry": r.entry, "symbol": r.symbol, "volume": r.volume, "price": r.price, "profit": r.profit, "swap": r.swap,
            "commission": r.commission, "fee": r.fee, "sl": r.sl, "tp": r.tp, "magic": r.magic, "comment": r.comment}


class AccountRecorder:
    def __init__(self, engine: Engine, login: int | None = None):
        self.engine = engine
        self.login = int(login) if login is not None else None

    def _login(self, login: int | None) -> int | None:
        return int(login) if login is not None else self.login

    def canonical_map(self) -> dict[str, str]:
        with session_scope(self.engine) as s:
            return {b: c for c, b in s.execute(select(Instrument.symbol, Instrument.broker_symbol)).all()}

    def record_snapshot(self, account: dict[str, Any], at: datetime | None = None) -> dict[str, Any]:
        row = snapshot_from_account(account, at or datetime.now(timezone.utc))
        if row["trade_mode"] != "DEMO":  # Module 01 refuses non-demo accounts; never mirror one either.
            raise ValueError(f"Refusing to record a {row['trade_mode']} account; AURUM mirrors DEMO accounts only.")
        if self.login is not None and row["login"] != self.login:
            raise ValueError(f"The terminal reports account {row['login']}, not the linked account {self.login}.")
        with session_scope(self.engine) as s:
            s.add(AccountSnapshot(**row))
        return row

    def store_deals(self, deals: list[dict[str, Any]], to_utc: Callable[[float], datetime],
                    login: int | None = None) -> dict[str, int]:
        acct = self._login(login) or 0               # 0 = rows mirrored before accounts were told apart
        rows = [{**_deal_row(d, to_utc), "login": acct} for d in deals if d.get("ticket")]
        touched = {r["position_id"] for r in rows if r["position_id"] and r["type"] in (0, 1)}
        with session_scope(self.engine) as s:
            for r in rows:
                s.merge(AccountDeal(**r))
            s.flush()
            legs: list[dict[str, Any]] = []
            if touched:
                stored = s.execute(select(AccountDeal).where(AccountDeal.login == acct,
                                                             AccountDeal.position_id.in_(touched))).scalars().all()
                legs = build_positions([_as_deal(r) for r in stored], _utc_from_seconds, self.canonical_map())
                # An open position's stop and target read from the broker's open positions (store_position_levels) are
                # kept when its deals carry none, so the next deal sync does not wipe them again.
                kept = {r.id: (r.stop_loss, r.take_profit) for r in s.execute(select(TradeRecord).where(
                    TradeRecord.login == acct, TradeRecord.position_id.in_(touched), TradeRecord.status == "open")).scalars()}
                for leg in legs:
                    old = kept.get(str(leg.get("id")))
                    if leg.get("status") == "open" and old:
                        if leg.get("stop_loss") is None:
                            leg["stop_loss"] = old[0]
                        if leg.get("take_profit") is None:
                            leg["take_profit"] = old[1]
                s.execute(delete(TradeRecord).where(TradeRecord.login == acct, TradeRecord.position_id.in_(touched)))
                s.add_all(TradeRecord(**leg, login=acct) for leg in legs)
        return {"deals": len(rows), "positions": len(legs), "open": sum(p["status"] == "open" for p in legs),
                "cash_flows": sum(r["type"] not in (0, 1, 13, 14) for r in rows)}

    def store_orders(self, orders: list[dict[str, Any]], to_utc: Callable[[float], datetime],
                     login: int | None = None, now: datetime | None = None) -> int:
        """Replace the account's pending orders with ``orders`` (the full current list from ``orders_get``), so a filled,
        cancelled or expired order disappears. Returns how many are pending."""
        acct = self._login(login)
        if acct is None:
            raise ValueError("Pending orders need the account login.")
        now = now or datetime.now(timezone.utc)
        canon = self.canonical_map()
        rows = []
        for o in orders:
            kind = ORDER_TYPES.get(int(o.get("type") or 0))
            if not o.get("ticket") or kind is None:
                continue
            msc = o.get("time_setup_msc")
            placed = to_utc(msc / 1000.0) if msc else to_utc(float(o.get("time_setup") or 0))
            exp = int(o.get("time_expiration") or 0)
            broker = str(o.get("symbol") or "")
            rows.append(AccountOrder(
                login=acct, ticket=int(o["ticket"]), symbol=canon.get(broker, broker), broker_symbol=broker,
                order_type=kind, side=kind.split("_")[0], volume=num(o.get("volume_current") or o.get("volume_initial")),
                price=num(o.get("price_open")), stop_loss=num(o.get("sl")) or None, take_profit=num(o.get("tp")) or None,
                placed_at=placed, expires_at=to_utc(float(exp)) if exp else None, magic=int(o.get("magic") or 0) or None,
                comment=o.get("comment") or None, synced_at=now))
        with session_scope(self.engine) as s:
            s.execute(delete(AccountOrder).where(AccountOrder.login == acct))
            s.add_all(rows)
        return len(rows)

    def sync_orders(self, gateway: Any, login: int | None = None, now: datetime | None = None) -> int | None:
        """Mirror the pending orders (read-only ``orders_get``). None when the gateway cannot list orders."""
        if not hasattr(gateway, "pending_orders"):
            return None
        return self.store_orders(gateway.pending_orders(), gateway.clock.to_utc, login, now)

    def sync_window_start(self, now: datetime, lookback_days: int, login: int | None = None) -> datetime:
        """Read back to the newest stored deal (minus a day) when that is older than the lookback, so a long pause
        never leaves a close unseen."""
        acct = self._login(login)
        q = select(func.max(AccountDeal.ts_utc))
        if acct is not None:
            q = q.where(AccountDeal.login == acct)
        with session_scope(self.engine) as s:
            latest = s.execute(q).scalar()
        start = now - timedelta(days=lookback_days)
        return min(start, latest - timedelta(days=1)) if latest else start

    def sync_deals(self, gateway: Any, lookback_days: int = 30, now: datetime | None = None,
                   login: int | None = None) -> dict[str, int]:
        now = now or datetime.now(timezone.utc)
        start = self.sync_window_start(now, lookback_days, login)
        out = self.store_deals(gateway.deals(start, now + timedelta(days=1)), gateway.clock.to_utc, login)
        if hasattr(gateway, "open_positions"):
            try:
                out["levels"] = self.store_position_levels(gateway.open_positions(), login)
            except Exception as exc:  # noqa: BLE001 - the deal values stay; Module 06 then sees what the deals said
                log.warning("Open position levels not read", extra={"error": f"{type(exc).__name__}: {exc}"[:200]})
        return out

    def store_position_levels(self, positions: list[dict[str, Any]], login: int | None = None) -> int:
        """Sets each open position's stop-loss and take-profit to what the broker holds now. The entry deal does not
        always carry them (a filled limit order's deal from MetaApi has none), which made Module 06 see an open position
        without a stop and block every new trade as unbounded risk (R041). A level the broker reports as 0 is stored as
        none: then the position really has no stop. Positions the broker does not list are left as they are."""
        acct = self._login(login) or 0
        by_id = {int(p["position_id"]): p for p in positions if p.get("position_id")}
        if not by_id:
            return 0
        n = 0
        with session_scope(self.engine) as s:
            rows = s.execute(select(TradeRecord).where(TradeRecord.login == acct, TradeRecord.status == "open",
                                                       TradeRecord.position_id.in_(list(by_id)))).scalars().all()
            for r in rows:
                p = by_id[int(r.position_id)]
                r.stop_loss, r.take_profit = num(p.get("sl")) or None, num(p.get("tp")) or None
                n += 1
            # Module 09's own record of each position gets the broker's levels too. The PC collector (older code)
            # rebuilds the mirror from deals every minute and drops the stop again; Module 06 then falls back to this.
            try:
                from decimal import Decimal
                from aurum.approvals.db_models import ManagedPosition as M
                now = datetime.now(timezone.utc)
                for m in s.execute(select(M).where(M.account_login == str(acct),
                                                   M.position_id.in_([str(k) for k in by_id]))).scalars():
                    p = by_id[int(m.position_id)]
                    sl, tp = num(p.get("sl")) or None, num(p.get("tp")) or None
                    m.stop_loss = Decimal(str(sl)) if sl else None
                    m.take_profit = Decimal(str(tp)) if tp else None
                    m.source_updated_at = now
            except Exception:  # noqa: BLE001 - Module 07/09 tables may not exist in a bare account database
                log.debug("Managed positions not updated with broker levels", exc_info=True)
        return n

    def compact(self, now: datetime | None = None, raw_days: int = RAW_SNAPSHOT_DAYS) -> int:
        """Keep every snapshot of the last ``raw_days``; older ones are thinned to the last snapshot of each UTC hour.
        Bounds the table at ~24 rows/day of history (a 10 s cadence would otherwise add ~8,600 rows/day)."""
        cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=raw_days)
        with session_scope(self.engine) as s:
            rows = s.execute(select(AccountSnapshot.id, AccountSnapshot.captured_at, AccountSnapshot.login)
                             .where(AccountSnapshot.captured_at < cutoff).order_by(AccountSnapshot.captured_at)).all()
            keep: dict[tuple[int, datetime], int] = {}
            for id_, at, login in rows:                       # per account: one account never thins another away
                keep[(login, at.replace(minute=0, second=0, microsecond=0))] = id_
            kept = set(keep.values())
            drop = [id_ for id_, _, _ in rows if id_ not in kept]
            for i in range(0, len(drop), 500):
                s.execute(delete(AccountSnapshot).where(AccountSnapshot.id.in_(drop[i:i + 500])))
        return len(drop)

    def sync(self, gateway: Any, lookback_days: int = 90, now: datetime | None = None,
             history: bool = True) -> dict[str, Any]:
        """One read-only pass: an account snapshot plus the deal history since the last sync (at least ``lookback_days``)
        and the pending orders. ``history=False`` takes the snapshot only (the hosted feed reads the history less often,
        so the broker's API limits are not reached)."""
        now = now or datetime.now(timezone.utc)
        snap = self.record_snapshot(gateway.account_snapshot(), now)
        counts: dict[str, Any] = {}
        if history:
            counts = self.sync_deals(gateway, lookback_days, now, login=snap["login"])
            pending = self.sync_orders(gateway, login=snap["login"], now=now)
            if pending is not None:
                counts["pending"] = pending
        else:
            counts["history"] = "not due"
        self.compact(now)
        log.info("Account synced", extra={"equity": snap["equity"], **counts})
        return {"login": snap["login"], "equity": snap["equity"], "currency": snap["currency"], **counts}
