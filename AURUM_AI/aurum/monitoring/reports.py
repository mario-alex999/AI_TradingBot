"""Module 10 reporting: a report freezes the figures of a period at the moment it is generated (``monitoring_reports``),
so a later correction in a source record does not silently change a report someone already read; generate it again to
see the corrected figures. Export: CSV (opens in Excel). Native .xlsx and PDF are not built: the
project has no spreadsheet or PDF library and the hosted API bundle is kept small (see docs/MODULE_10_MONITORING.md).

Every report states its period, timezone, environment, account, its data status and that its figures are REALISED
(closed trades) unless a section says otherwise.
"""
from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime, time, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from sqlalchemy import select

from aurum.database.connection import session_scope
from aurum.monitoring.analytics import Analytics, Filters
from aurum.monitoring.alerts import MonitoringError
from aurum.monitoring.db_models import MonitoringReport
from aurum.monitoring.metrics import CALCULATION_VERSION
from aurum.monitoring.sources import utc

KINDS = ("daily", "weekly", "monthly", "quarterly", "annual", "custom", "strategy", "instrument", "session", "model",
         "execution", "account", "risk", "system_health", "workflow_reliability", "incident")
PERIODIC = {"daily", "weekly", "monthly", "quarterly", "annual"}


def period_bounds(kind: str, ref: datetime, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """The last COMPLETE period before ``ref`` in the reporting timezone, as UTC bounds [start, end)."""
    local = ref.astimezone(tz).date()
    if kind == "daily":
        start = local - timedelta(days=1)
        end = local
    elif kind == "weekly":
        end = local - timedelta(days=local.weekday())
        start = end - timedelta(days=7)
    elif kind == "monthly":
        end = local.replace(day=1)
        start = (end - timedelta(days=1)).replace(day=1)
    elif kind == "quarterly":
        q = (local.month - 1) // 3
        end = local.replace(month=q * 3 + 1, day=1)
        prev = end - timedelta(days=1)
        start = prev.replace(month=((prev.month - 1) // 3) * 3 + 1, day=1)
    elif kind == "annual":
        end = local.replace(month=1, day=1)
        start = end.replace(year=end.year - 1)
    else:
        raise MonitoringError("INVALID_KIND", f"{kind} has no fixed period; give since and until.")
    def to_utc(d: Any) -> datetime:
        return datetime.combine(d, time(0), tz).astimezone(timezone.utc)
    return to_utc(start), to_utc(end)


class Reports:
    def __init__(self, analytics: Analytics, operations: Any, alerts: Any, execution: Any,
                 clock: Callable[[], datetime] | None = None):
        self.a, self.ops, self.alerts, self.exe = analytics, operations, alerts, execution
        self.engine = analytics.engine
        self.now = clock or (lambda: datetime.now(timezone.utc))

    def generate(self, who: str, body: dict[str, Any], scheduled: bool = False) -> dict[str, Any]:
        kind = (body.get("kind") or "daily").lower()
        if kind not in KINDS:
            raise MonitoringError("INVALID_KIND", f"kind must be one of {', '.join(KINDS)}.")
        tz = self.a.tz
        if body.get("since") or body.get("until") or kind not in PERIODIC:
            since = _dt(body.get("since")) or utc(self.now()) - timedelta(days=30)
            until = _dt(body.get("until")) or utc(self.now())
        else:
            since, until = period_bounds(kind, utc(self.now()), tz)       # type: ignore[arg-type]
        if until <= since:
            raise MonitoringError("INVALID_RANGE", "until must be after since.")
        env = (body.get("environment") or "DEMO").upper()
        f = Filters(since=since, until=until - timedelta(microseconds=1), environment=env, account=body.get("account"),
                    instrument=body.get("instrument"), strategy=body.get("strategy"))
        perf = self.a.performance(f)
        st = perf["statistics"]
        content: dict[str, Any] = {
            "basis": "Realised results of completed (closed) trades; open positions are listed separately as unrealised.",
            "period": {"start": since, "end": until, "timezone": str(tz)}, "environment": env, "account": perf["account"],
            "summary": {k: st.get(k) for k in ("completed_trades", "win_rate", "net_profit", "net_r", "profit_factor",
                                               "expectancy", "expectancy_r", "average_r", "largest_win", "largest_loss",
                                               "longest_loss_streak")},
            "max_drawdown_pct": ((perf.get("equity") or {}).get("drawdown") or {}).get("max_drawdown_pct"),
            "average_risk": _avg_risk(self.a, f),
            "sample": st["sample"], "data_quality": perf["data_quality"], "notes": perf["notes"],
            "monthly": perf["monthly"], "daily": perf["daily"],
        }
        if kind in ("strategy", "custom", "monthly", "quarterly", "annual", "weekly"):
            content["by_strategy"] = self.a.attribution(f, "strategy")["items"]
        if kind in ("instrument", "custom", "monthly", "quarterly", "annual", "weekly", "daily"):
            content["by_instrument"] = self.a.attribution(f, "instrument")["items"]
        if kind in ("session", "custom", "monthly", "quarterly", "annual"):
            content["by_session"] = self.a.attribution(f, "session")["items"]
        if kind in ("model", "custom"):
            content["by_model"] = self.a.attribution(f, "model")["items"]
        if kind in ("execution", "custom", "monthly", "weekly", "daily"):
            content["execution"] = {k: v for k, v in self.exe.overview(since, until).items() if k != "slippage"}
        if kind in ("account", "risk", "custom", "monthly"):
            content["portfolio"] = self.a.portfolio()
            content["equity"] = {k: v for k, v in (perf.get("equity") or {}).items() if k not in ("curve", "drawdown_series")}
        if kind in ("system_health", "workflow_reliability", "custom", "weekly", "monthly"):
            content["reliability"] = self.ops.reliability(max(1, (until - since).days))
            content["workflows"] = self.ops.workflows(since)["items"]
        if kind in ("incident", "system_health", "custom", "weekly", "monthly", "daily"):
            content["incidents"] = [i for i in self.alerts.incidents()["items"]
                                    if utc(i["opened_at"]) >= since and utc(i["opened_at"]) < until]      # type: ignore[operator]
            content["alerts"] = self.alerts.alerts(since=since, limit=200)["counts"]
        local = since.astimezone(tz)
        title = body.get("title") or f"{kind.replace('_', ' ').title()} report {local.date().isoformat()}" + (
            f" to {(until - timedelta(seconds=1)).astimezone(tz).date().isoformat()}" if kind not in ("daily",) else "")
        rid = str(uuid.uuid4())
        with session_scope(self.engine) as s:
            s.add(MonitoringReport(report_id=rid, kind=kind, title=title[:200], period_start=since, period_end=until,
                                   environment=env, account=perf["account"] if isinstance(perf["account"], str) else None,
                                   timezone=str(tz), data_status=perf["data_quality"]["status"],
                                   calculation_version=CALCULATION_VERSION, content=_jsonable(content), generated_by=who,
                                   generated_at=utc(self.now()), scheduled=scheduled))
        return self.get(rid)

    def scheduled_daily(self) -> dict[str, Any] | None:
        """Once a day: the previous day's report, if it does not exist yet (the worker calls this)."""
        since, until = period_bounds("daily", utc(self.now()), self.a.tz)    # type: ignore[arg-type]
        with session_scope(self.engine) as s:
            done = s.execute(select(MonitoringReport.report_id).where(MonitoringReport.kind == "daily",
                                                                      MonitoringReport.scheduled.is_(True),
                                                                      MonitoringReport.period_start == since)).first()
        if done:
            return None
        return self.generate("monitoring", {"kind": "daily"}, scheduled=True)

    def list(self, limit: int = 50, offset: int = 0, kind: str | None = None) -> dict[str, Any]:
        with session_scope(self.engine) as s:
            q = select(MonitoringReport)
            if kind:
                q = q.where(MonitoringReport.kind == kind)
            rows = s.execute(q.order_by(MonitoringReport.generated_at.desc()).limit(limit).offset(offset)).scalars().all()
            return {"items": [_head(r) for r in rows]}

    def get(self, rid: str) -> dict[str, Any]:
        with session_scope(self.engine) as s:
            r = s.get(MonitoringReport, rid)
            if r is None:
                raise MonitoringError("REPORT_NOT_FOUND", f"No report {rid}.", 404)
            return {**_head(r), "content": r.content}

    def csv(self, rid: str) -> str:
        rep = self.get(rid)
        c = rep["content"]
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["AURUM AI report", rep["title"]])
        for k in ("kind", "period_start", "period_end", "timezone", "environment", "account", "data_status",
                  "calculation_version", "generated_at"):
            w.writerow([k, rep[k]])
        w.writerow(["basis", c.get("basis")])
        w.writerow([])
        w.writerow(["metric", "value"])
        for k, v in (c.get("summary") or {}).items():
            w.writerow([k, "N/A" if v is None else v])
        w.writerow(["max_drawdown_pct", "N/A" if c.get("max_drawdown_pct") is None else c["max_drawdown_pct"]])
        for section in ("by_strategy", "by_instrument", "by_session", "by_model", "monthly", "daily"):
            rows = c.get(section) or []
            if rows:
                w.writerow([])
                w.writerow([section])
                cols = list(rows[0].keys())
                w.writerow(cols)
                for r in rows:
                    w.writerow(["N/A" if r.get(k) is None else r.get(k) for k in cols])
        return buf.getvalue()


def _avg_risk(a: Analytics, f: Filters) -> float | None:
    ts, _, _ = a.trades(f)
    risks = [t.initial_risk for t in ts if t.initial_risk]
    return round(sum(risks) / len(risks), 2) if risks else None


def _head(r: MonitoringReport) -> dict[str, Any]:
    return {"report_id": r.report_id, "kind": r.kind, "title": r.title, "period_start": utc(r.period_start),
            "period_end": utc(r.period_end), "environment": r.environment, "account": r.account, "timezone": r.timezone,
            "data_status": r.data_status, "calculation_version": r.calculation_version, "generated_by": r.generated_by,
            "generated_at": utc(r.generated_at), "scheduled": r.scheduled}


def _dt(v: Any) -> datetime | None:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return utc(v)
    try:
        return utc(datetime.fromisoformat(str(v).replace("Z", "+00:00")))
    except ValueError:
        raise MonitoringError("INVALID_DATE", f"{v!r} is not an ISO date-time.") from None


def _jsonable(o: Any) -> Any:
    from datetime import date
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, datetime):
        return utc(o).isoformat()     # type: ignore[union-attr]
    if isinstance(o, date):
        return o.isoformat()
    if isinstance(o, float) and o != o:
        return None
    try:
        from decimal import Decimal
        if isinstance(o, Decimal):
            return float(o)
    except ImportError:  # pragma: no cover
        pass
    return o
