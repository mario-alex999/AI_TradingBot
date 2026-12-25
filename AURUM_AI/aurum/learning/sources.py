"""Where closed trades come from: the MT5 account's deal history, or a CSV export."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .models import Trade


def deals_to_trades(deals: list[dict[str, Any]], to_utc: Callable[[float], datetime]) -> list[Trade]:
    """Closed trades rebuilt from raw MT5 deals (see :func:`aurum.account.deals.build_positions`).

    Each closed position leg is one trade; net P/L adds the profit, swap, commission and fee of its deals.
    Open legs and balance/credit deals are ignored.
    """
    from aurum.account.deals import build_positions
    return sorted((Trade(ticket=p["id"], symbol=p["broker_symbol"], side=p["side"], volume=p["volume"],
                         open_time=p["open_time"], close_time=p["close_time"], open_price=p["open_price"],
                         close_price=p["close_price"], pnl=p["pnl"], strategy=p["strategy"])
                   for p in build_positions(deals, to_utc) if p["status"] == "closed"), key=lambda t: t.close_time)


REQUIRED = ("ticket", "symbol", "side", "open_time", "close_time", "pnl")


def _parse_time(v: str) -> datetime:
    """ISO 8601 (``2026-03-02T09:15:00Z`` or ``2026-03-02 09:15``); naive times are taken as UTC."""
    text = v.strip().replace("Z", "+00:00")
    if "T" not in text and " " in text:
        text = text.replace(" ", "T", 1)
    dt = datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def load_csv(path: str | Path) -> list[Trade]:
    """Load closed trades from a CSV with columns: ticket, symbol, side (buy/sell), open_time, close_time,
    pnl, and optionally volume, open_price, close_price, strategy. Times are ISO 8601; naive times are UTC."""
    trades: list[Trade] = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{path}: missing column(s) {', '.join(missing)}. Required: {', '.join(REQUIRED)}.")
        for i, row in enumerate(reader, start=2):
            try:
                side = row["side"].strip().lower()
                if side not in ("buy", "sell"):
                    raise ValueError(f"side must be buy or sell, got {row['side']!r}")
                trades.append(Trade(
                    ticket=row["ticket"].strip(),
                    symbol=row["symbol"].strip().upper(),
                    side=side,
                    volume=float(row.get("volume") or 0),
                    open_time=_parse_time(row["open_time"]),
                    close_time=_parse_time(row["close_time"]),
                    open_price=float(row.get("open_price") or 0),
                    close_price=float(row.get("close_price") or 0),
                    pnl=float(row["pnl"]),
                    strategy=(row.get("strategy") or "").strip() or None,
                ))
            except (ValueError, KeyError) as exc:
                raise ValueError(f"{path}, line {i}: {exc}") from exc
    return trades


def closed_trades_from_mirror(engine: Any, since: datetime | None = None) -> list[Trade]:
    """Closed trades from the account mirror (``trade_records``), which the PC collector or the cloud broker feed keeps
    up to date. Every linked account counts; the ticket is ``<login>:<trade id>`` because position ids are only unique
    within one broker account. ``since`` filters on the close time."""
    from sqlalchemy import select

    from aurum.account.db_models import TradeRecord
    from aurum.database.connection import session_scope

    q = select(TradeRecord).where(TradeRecord.status == "closed", TradeRecord.close_time.is_not(None))
    if since is not None:
        q = q.where(TradeRecord.close_time >= since)
    with session_scope(engine) as s:
        rows = s.execute(q.order_by(TradeRecord.close_time, TradeRecord.id)).scalars().all()
        return [Trade(ticket=f"{r.login}:{r.id}", symbol=r.symbol, side=r.side, volume=r.volume or 0.0,
                      open_time=r.open_time, close_time=r.close_time, open_price=r.open_price or 0.0,
                      close_price=r.close_price or 0.0, pnl=r.pnl or 0.0, strategy=r.strategy)
                for r in rows if r.side in ("buy", "sell")]


def drop_legacy_seen(trades: list[Trade], seen: Any) -> list[Trade]:
    """Lineages started before tickets carried the account (``<login>:<id>``) stored the bare id. Skip a trade whose bare
    id such a lineage has already seen, so carrying a lineage over never counts a trade twice."""
    legacy = {t for t in seen if ":" not in str(t)}
    if not legacy:
        return trades
    return [t for t in trades if t.ticket.split(":", 1)[-1] not in legacy]
