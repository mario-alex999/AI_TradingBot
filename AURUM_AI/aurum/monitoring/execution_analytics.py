"""Module 10 execution analytics: what Module 09 did with each request, read from its own records
(``execution_requests``, ``execution_attempts``, ``execution_transitions``, ``execution_discrepancies``). Read-only.

Every new trade is a LIMIT order at the approved entry, so:

* slippage = fill price - the approved limit price, signed so that a positive number is ADVERSE (paid more on a BUY,
  received less on a SELL). A buy limit can only fill at or below its price, so slippage on limit orders is normally zero
  or negative (price improvement); a positive value means the broker filled worse than the order allowed.
* broker latency = the time of the one broker call that placed the order (``execution_attempts.latency_ms``), measured by
  Module 09 around the call: it is network + broker time, not AURUM's own processing.
* time to fill = from the order being placed to the fill being seen; it is market waiting time, not latency.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.engine import Engine

from aurum.database.connection import session_scope
from aurum.monitoring.metrics import counts, percentile
from aurum.monitoring.sources import Sources, utc

MIN_P95 = 20


class ExecutionAnalytics:
    def __init__(self, engine: Engine, clock: Callable[[], datetime] | None = None):
        self.engine = engine
        self.now = clock or (lambda: datetime.now(timezone.utc))

    def overview(self, since: datetime | None = None, until: datetime | None = None, symbol: str | None = None) -> dict[str, Any]:
        from aurum.execution.db_models import (ExecutionAttempt as XA, ExecutionDiscrepancy as D, ExecutionRequest as X,
                                               ExecutionTransition as TR)
        since = utc(since) or utc(self.now()) - timedelta(days=30)
        try:
            with session_scope(self.engine) as s:
                q = select(X).where(X.kind == "trade", X.first_seen_at >= since)
                if until:
                    q = q.where(X.first_seen_at <= until)
                if symbol:
                    q = q.where(X.symbol == symbol.upper())
                reqs = s.execute(q).scalars().all()
                ids = [r.execution_request_id for r in reqs]
                atts = {a.execution_request_id: a for a in s.execute(select(XA).where(XA.execution_request_id.in_(ids))).scalars()} if ids else {}
                placed_at: dict[str, datetime] = {}
                if ids:
                    for rid, at in s.execute(select(TR.execution_request_id, TR.at).where(
                            TR.execution_request_id.in_(ids), TR.to_status == "PLACED")).all():
                        placed_at[rid] = utc(at)                               # type: ignore[assignment]
                disc = s.execute(select(D).where(D.resolved.is_(False))).scalars().all()
                s.expunge_all()
        except Exception as exc:  # noqa: BLE001 - Module 09 not migrated
            return {"available": False, "reason": f"Module 09 records could not be read ({type(exc).__name__})."}
        points = Sources(self.engine)._points()
        by_status: dict[str, int] = defaultdict(int)
        for r in reqs:
            by_status[r.status] += 1
        sent = [r for r in reqs if r.execution_request_id in atts]
        broker_rejected = [r for r in sent if atts[r.execution_request_id].outcome == "rejected"]
        filled = [r for r in reqs if r.status in ("FILLED", "PARTIALLY_FILLED")]
        pre_send_rejected = [r for r in reqs if r.status in ("REJECTED", "EXPIRED") and r.execution_request_id not in atts]
        lat = [float(a.latency_ms) for a in atts.values() if a.latency_ms is not None]
        fill_wait = [((utc(r.completed_at) - placed_at[r.execution_request_id]).total_seconds() / 60)   # type: ignore[operator]
                     for r in filled if r.completed_at and r.execution_request_id in placed_at]
        slips = []
        for r in filled:
            pt = points.get(r.symbol or "")
            if r.fill_price is None or r.requested_price is None or not pt:
                continue
            diff = float(r.fill_price) - float(r.requested_price)
            adverse = diff if (r.action or "").upper().startswith("BUY") else -diff
            slips.append({"execution_request_id": r.execution_request_id, "symbol": r.symbol, "action": r.action,
                          "requested_price": float(r.requested_price), "fill_price": float(r.fill_price),
                          "slippage_price": round(adverse, 8), "slippage_points": round(adverse / pt, 1)})
        sp = [x["slippage_points"] for x in slips]
        fails_by: dict[str, dict[str, int]] = {"symbol": defaultdict(int), "order_type": defaultdict(int), "code": defaultdict(int)}
        for r in broker_rejected + pre_send_rejected:
            fails_by["symbol"][r.symbol or "?"] += 1
            fails_by["order_type"][r.order_type or "?"] += 1
            a = atts.get(r.execution_request_id)
            code = None
            if a is not None and isinstance(a.response, dict):
                code = (a.response.get("refused") or {}).get("code") if isinstance(a.response.get("refused"), dict) else None
                code = code or a.response.get("retcode") or a.response.get("code")
            fails_by["code"][str(code or (a.error[:60] if a is not None and a.error else "checks (not sent)"))] += 1
        n_sent = len(sent)

        def pct(a: int, b: int) -> float | None:
            return round(a / b * 100, 2) if b else None
        return {
            "available": True, "since": since, "requests": len(reqs), "by_status": counts(dict(by_status), "status"),
            "sent_to_broker": n_sent, "placed_or_filled": sum(1 for r in sent if atts[r.execution_request_id].outcome in
                                                             ("placed", "done", "partial", "sent")),
            "filled": by_status.get("FILLED", 0), "partially_filled": by_status.get("PARTIALLY_FILLED", 0),
            "cancelled": by_status.get("CANCELLED", 0), "expired": by_status.get("EXPIRED", 0),
            "broker_rejected": len(broker_rejected), "rejected_before_sending": len(pre_send_rejected),
            "unknown_outcomes": by_status.get("UNKNOWN", 0) + by_status.get("SUBMITTING", 0),
            "manual_review": by_status.get("MANUAL_REVIEW", 0), "resting": by_status.get("PLACED", 0),
            "execution_success_rate": pct(len(filled), n_sent), "broker_rejection_rate": pct(len(broker_rejected), n_sent),
            "latency_ms": {"samples": len(lat), "average": round(sum(lat) / len(lat), 1) if lat else None,
                           "median": percentile(lat, 50), "p95": percentile(lat, 95) if len(lat) >= MIN_P95 else None,
                           "note": None if len(lat) >= MIN_P95 else f"95th percentile needs at least {MIN_P95} broker calls.",
                           "measures": "the broker call only (network + broker), timed by Module 09"},
            "time_to_fill_minutes": {"samples": len(fill_wait), "median": percentile(fill_wait, 50),
                                     "max": max(fill_wait) if fill_wait else None},
            "slippage": {"samples": len(slips), "average_points": round(sum(sp) / len(sp), 2) if sp else None,
                         "max_adverse_points": max(sp) if sp else None, "items": slips[-50:],
                         "reference": "the approved limit price (orders are limit orders at the approved entry)"},
            "failures": {k: counts(dict(v)) for k, v in fails_by.items()},
            "reconciliation": {"open_discrepancies": len(disc),
                               "by_kind": counts({k: sum(1 for d in disc if d.kind == k) for k in {d.kind for d in disc}}),
                               "critical": sum(1 for d in disc if d.severity == "critical")},
        }
