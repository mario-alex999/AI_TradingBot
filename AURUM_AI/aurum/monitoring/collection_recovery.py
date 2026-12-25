"""Module 10: has a failed Module 01 collection step recovered since?

A collection step (``data_collection_logs``: a run, or the candles, prices or specification of one instrument and
timeframe) that failed once is *recovered* when the same step succeeded later, for example the next collection after
the PC collector lost its database connection for a moment. The failure stays in the log as a record; this only lets
the notifications and the Module 01 health check tell a past, recovered failure from one that is still going on.

Read-only over Module 01's table.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

from sqlalchemy import func, select

OK_STATUSES = ("success", "partial")


def _utc(t: datetime | None) -> datetime | None:
    if t is None:
        return None
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


def step_key(event: str | None, symbol: str | None, timeframe: str | None) -> tuple[str, str, str]:
    return (event or "", (symbol or "").upper(), (timeframe or "").upper())


def latest_successes(session: Any, since: datetime | None = None) -> dict[tuple[str, str, str], datetime]:
    """The newest successful time of every collection step (event, symbol, timeframe), optionally since a time."""
    from aurum.database.models import DataCollectionLog as L
    q = (select(L.event, L.symbol, L.timeframe, func.max(L.started_at))
         .where(L.status.in_(OK_STATUSES)).group_by(L.event, L.symbol, L.timeframe))
    if since is not None:
        q = q.where(L.started_at >= since)
    return {step_key(e, s, t): _utc(at) for e, s, t, at in session.execute(q)}


def recovered_at(event: str | None, symbol: str | None, timeframe: str | None, failed_at: datetime,
                 successes: dict[tuple[str, str, str], datetime]) -> datetime | None:
    """When the same step last succeeded after ``failed_at``; None while it has not recovered."""
    ok = successes.get(step_key(event, symbol, timeframe))
    return ok if ok is not None and ok > _utc(failed_at) else None


def symbol_recovered_at(symbol: str | None, timeframe: str | None, since: datetime,
                        successes: dict[tuple[str, str, str], datetime]) -> datetime | None:
    """For a data-quality finding about an instrument (and timeframe, if it names one): the newest successful candle
    collection of it after ``since``. Without a timeframe, any of the instrument's timeframes counts."""
    sym, tf = (symbol or "").upper(), (timeframe or "").upper()
    if not sym:
        return None
    times = [at for (e, s, t), at in successes.items() if e == "candles" and s == sym and (not tf or t == tf)]
    best = max(times) if times else None
    return best if best is not None and best > _utc(since) else None


def unrecovered(rows: Iterable[Any], successes: dict[tuple[str, str, str], datetime]) -> list[Any]:
    """The failed log rows whose step has not succeeded since."""
    return [r for r in rows if recovered_at(r.event, r.symbol, r.timeframe, r.started_at, successes) is None]
