"""The bot's overall trade history across several MT5 accounts.

Each mirrored account keeps its own history (``trade_records``, keyed by ``login``). This module combines them:

* **Live combined view** - :meth:`BotHistory.live_history` reads the closed trades of every account the caller may see
  straight from the mirror and tags each row with its account. Always current.
* **End-of-day merge** - :meth:`BotHistory.merge_day` copies every account's trades closed during one finished trading
  day into ``bot_trade_history`` (each row keeps its account and the account's currency) and stores per-account day
  totals in ``bot_history_days``. ``bot_history_merges`` marks the day as done, also when it had no trades. Re-merging
  a day replaces that day's rows, so a trade that was synced late is picked up the next time the day is merged.

A trading day runs from midnight to midnight in ``HISTORY_DAY_TIMEZONE`` (default UTC). Totals are never summed across
currencies: the combined figures are given per deposit currency.

Read-only towards MT5: everything here works on rows already stored by the account mirror.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import delete, func, select
from sqlalchemy.engine import Engine

from aurum.account.db_models import AccountSnapshot, BotHistoryDay, BotHistoryMerge, BotTradeHistory, TradeRecord
from aurum.database.connection import session_scope

log = logging.getLogger(__name__)

#: Finished days that every scheduled merge re-checks, so trades synced after their day was merged are included.
RECHECK_DAYS = 3
#: The scheduled merge runs at most this often (it also runs as soon as yesterday has not been merged yet).
MERGE_INTERVAL_SECONDS = 3600


def _iso(t: datetime | None) -> str | None:
    if t is None:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _utc(t: datetime) -> datetime:
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


def day_zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "Etc/UTC")
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Unknown HISTORY_DAY_TIMEZONE '{name}'. Use an IANA name such as 'Etc/UTC' or "
                         "'Europe/Athens'.") from exc


def _totals(rows: Iterable[tuple[float, ...]]) -> dict[str, Any]:
    pnls = [float(p or 0.0) for (p,) in rows]
    return {"trades": len(pnls), "wins": sum(1 for p in pnls if p > 0), "losses": sum(1 for p in pnls if p < 0),
            "pnl": round(sum(pnls), 2)}


def combine(accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per-account totals -> combined totals, one entry per deposit currency (amounts in different currencies are
    never added together)."""
    by_ccy: dict[str, dict[str, Any]] = {}
    for a in accounts:
        c = by_ccy.setdefault(a.get("currency") or "", {"currency": a.get("currency"), "accounts": [], "trades": 0,
                                                        "wins": 0, "losses": 0, "pnl": 0.0})
        c["accounts"].append(a["login"])
        for k in ("trades", "wins", "losses"):
            c[k] += a[k]
        c["pnl"] = round(c["pnl"] + a["pnl"], 2)
    return sorted(by_ccy.values(), key=lambda c: c["currency"] or "")


class BotHistory:
    """Combined history of several accounts. ``logins`` limits every read to those accounts (None = all accounts)."""

    def __init__(self, engine: Engine, settings: Any, logins: Iterable[int] | None = None):
        self.engine = engine
        self.settings = settings
        self.logins = None if logins is None else {int(x) for x in logins}
        self.zone_name = getattr(settings, "history_day_timezone", None) or "Etc/UTC"
        self.zone = day_zone(self.zone_name)

    # ------------------------------------------------------------------ helpers
    def _visible(self, login: int) -> bool:
        return self.logins is None or int(login) in self.logins

    def currencies(self) -> dict[int, str | None]:
        """Each account's deposit currency, from its latest snapshot."""
        with session_scope(self.engine) as s:
            latest = (select(AccountSnapshot.login, func.max(AccountSnapshot.captured_at).label("at"))
                      .group_by(AccountSnapshot.login).subquery())
            rows = s.execute(select(AccountSnapshot.login, AccountSnapshot.currency)
                             .join(latest, (AccountSnapshot.login == latest.c.login)
                                   & (AccountSnapshot.captured_at == latest.c.at))).all()
        return {int(login): (ccy or None) for login, ccy in rows}

    def window(self, day: date) -> tuple[datetime, datetime]:
        """[start, end) of a trading day, in UTC."""
        start = datetime.combine(day, time(0), tzinfo=self.zone)
        end = datetime.combine(day + timedelta(days=1), time(0), tzinfo=self.zone)
        return start.astimezone(timezone.utc), end.astimezone(timezone.utc)

    def today(self, now: datetime | None = None) -> date:
        return _utc(now or datetime.now(timezone.utc)).astimezone(self.zone).date()

    # ------------------------------------------------------------------ live combined view
    def live_history(self, limit: int = 500) -> list[dict[str, Any]]:
        """Closed trades of every visible account, newest first, each tagged with ``account`` and ``currency``."""
        ccy = self.currencies()
        with session_scope(self.engine) as s:
            q = select(TradeRecord).where(TradeRecord.status == "closed", TradeRecord.login != 0)
            if self.logins is not None:
                q = q.where(TradeRecord.login.in_(self.logins or {-1}))
            rows = list(s.execute(q.order_by(TradeRecord.close_time.desc()).limit(limit)).scalars().all())
            s.expunge_all()
        return [{"ticket": r.id, "account": str(r.login), "currency": ccy.get(int(r.login)), "instrument": r.symbol,
                 "side": r.side, "volume": r.volume, "entryPrice": r.open_price, "stopLoss": r.stop_loss,
                 "takeProfit": r.take_profit, "currentPrice": None, "floatingPnl": None, "openedAt": _iso(r.open_time),
                 "closedAt": _iso(r.close_time), "closePrice": r.close_price,
                 "realisedPnl": None if r.pnl is None else round(r.pnl, 2), "kind": "closed"} for r in rows]

    # ------------------------------------------------------------------ end-of-day merge
    def merge_day(self, day: date, now: datetime | None = None) -> dict[str, Any]:
        """Merge every account's trades closed on ``day`` into the bot's history (replacing that day's rows).
        Always covers all accounts, whatever ``logins`` says: the merged history is the bot's, not a person's."""
        now = _utc(now or datetime.now(timezone.utc))
        start, end = self.window(day)
        ccy = self.currencies()
        with session_scope(self.engine) as s:
            trades = list(s.execute(select(TradeRecord).where(
                TradeRecord.status == "closed", TradeRecord.login != 0, TradeRecord.close_time >= start,
                TradeRecord.close_time < end).order_by(TradeRecord.close_time)).scalars().all())
            s.execute(delete(BotTradeHistory).where(BotTradeHistory.trading_day == day))
            s.execute(delete(BotHistoryDay).where(BotHistoryDay.trading_day == day))
            s.execute(delete(BotHistoryMerge).where(BotHistoryMerge.trading_day == day))
            s.flush()
            per_login: dict[int, list[float]] = defaultdict(list)
            for t in trades:
                # A trade id is unique per account; a row merged under another day (close time corrected by a later
                # sync) moves to this day.
                s.execute(delete(BotTradeHistory).where(BotTradeHistory.login == t.login, BotTradeHistory.trade_id == t.id))
                s.add(BotTradeHistory(login=t.login, trade_id=t.id, trading_day=day, symbol=t.symbol, side=t.side,
                                      volume=t.volume, open_time=t.open_time, open_price=t.open_price,
                                      close_time=t.close_time, close_price=t.close_price, stop_loss=t.stop_loss,
                                      take_profit=t.take_profit, pnl=t.pnl or 0.0, currency=ccy.get(int(t.login)),
                                      strategy=t.strategy, merged_at=now))
                per_login[int(t.login)].append(t.pnl or 0.0)
            for login, pnls in per_login.items():
                tot = _totals((p,) for p in pnls)
                s.add(BotHistoryDay(trading_day=day, login=login, currency=ccy.get(login), merged_at=now, **tot))
            s.add(BotHistoryMerge(trading_day=day, timezone=self.zone_name, accounts=len(per_login), trades=len(trades),
                                  merged_at=now))
        log.info("Trade history merged", extra={"day": day.isoformat(), "accounts": len(per_login), "trades": len(trades)})
        return {"day": day.isoformat(), "accounts": len(per_login), "trades": len(trades)}

    def merge_recent(self, now: datetime | None = None, days: int = RECHECK_DAYS) -> dict[str, Any]:
        """Merge the last ``days`` finished trading days (yesterday first). Today is never merged: it is not over."""
        today = self.today(now)
        done = [self.merge_day(today - timedelta(days=i), now) for i in range(1, days + 1)]
        return {"timezone": self.zone_name, "merged": done}

    def merge_due(self, now: datetime | None = None) -> bool:
        """Due when yesterday has not been merged yet, or the last merge is older than MERGE_INTERVAL_SECONDS."""
        now = _utc(now or datetime.now(timezone.utc))
        yesterday = self.today(now) - timedelta(days=1)
        with session_scope(self.engine) as s:
            if s.get(BotHistoryMerge, yesterday) is None:
                return True
            last = s.execute(select(func.max(BotHistoryMerge.merged_at))).scalar()
        return last is None or (now - _utc(last)).total_seconds() >= MERGE_INTERVAL_SECONDS - 5

    # ------------------------------------------------------------------ merged reads
    def daily(self, date_from: date | None = None, date_to: date | None = None, limit: int = 60) -> dict[str, Any]:
        """Merged days, newest first: each visible account's totals and the combined totals per currency."""
        with session_scope(self.engine) as s:
            q = select(BotHistoryMerge)
            if date_from:
                q = q.where(BotHistoryMerge.trading_day >= date_from)
            if date_to:
                q = q.where(BotHistoryMerge.trading_day <= date_to)
            merges = list(s.execute(q.order_by(BotHistoryMerge.trading_day.desc()).limit(limit)).scalars().all())
            days = [m.trading_day for m in merges]
            per_day: dict[date, list[dict[str, Any]]] = defaultdict(list)
            if days:
                for r in s.execute(select(BotHistoryDay).where(BotHistoryDay.trading_day.in_(days))
                                   .order_by(BotHistoryDay.login)).scalars().all():
                    if self._visible(r.login):
                        per_day[r.trading_day].append({"login": str(r.login), "currency": r.currency, "trades": r.trades,
                                                       "wins": r.wins, "losses": r.losses, "pnl": round(r.pnl, 2)})
            out = [{"day": m.trading_day.isoformat(), "mergedAt": _iso(m.merged_at), "accounts": per_day[m.trading_day],
                    "combined": combine(per_day[m.trading_day])} for m in merges]
        return {"timezone": self.zone_name, "days": out}

    def merged_trades(self, date_from: date | None = None, date_to: date | None = None,
                      login: int | None = None, limit: int = 1000) -> list[dict[str, Any]]:
        """Trades of the merged history (visible accounts only), newest first, each tagged with its account."""
        with session_scope(self.engine) as s:
            q = select(BotTradeHistory)
            if self.logins is not None:
                q = q.where(BotTradeHistory.login.in_(self.logins or {-1}))
            if login is not None:
                q = q.where(BotTradeHistory.login == login)
            if date_from:
                q = q.where(BotTradeHistory.trading_day >= date_from)
            if date_to:
                q = q.where(BotTradeHistory.trading_day <= date_to)
            rows = list(s.execute(q.order_by(BotTradeHistory.close_time.desc()).limit(limit)).scalars().all())
            s.expunge_all()
        return [{"ticket": r.trade_id, "account": str(r.login), "currency": r.currency, "day": r.trading_day.isoformat(),
                 "instrument": r.symbol, "side": r.side, "volume": r.volume, "entryPrice": r.open_price,
                 "stopLoss": r.stop_loss, "takeProfit": r.take_profit, "openedAt": _iso(r.open_time),
                 "closedAt": _iso(r.close_time), "closePrice": r.close_price, "realisedPnl": round(r.pnl, 2),
                 "strategy": r.strategy, "kind": "closed"} for r in rows]
