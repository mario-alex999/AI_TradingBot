"""Module 10 service: the one object the API and the Module 08 worker use.

``run_once`` is the background pass (worker step ``monitoring``): component health -> health history -> alert rules ->
the scheduled daily report. It reads every other module's records and writes only Module 10's own tables. It never
places, modifies or closes an order, never approves anything and never changes a risk setting.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import delete, func, select
from sqlalchemy.engine import Engine

from aurum.database.connection import session_scope
from aurum.monitoring.alerts import AlertEngine, operational_findings, trading_findings
from aurum.monitoring.analytics import Analytics, Filters
from aurum.monitoring.db_models import MonitoringHealthRecord as H
from aurum.monitoring.execution_analytics import ExecutionAnalytics
from aurum.monitoring.operations import Operations
from aurum.monitoring.reports import Reports
from aurum.monitoring.sources import utc

log = logging.getLogger(__name__)
VERSION = "1.0.0"
HEALTH_RETENTION = timedelta(days=30)
OPERATIONAL_RULES = ("component_unavailable", "component_degraded", "execution_unresolved", "reconciliation_discrepancy",
                     "dead_letters", "workflow_failures")
TRADING_RULES = ("margin_level", "drawdown", "loss_streak", "daily_loss", "data_integrity", "slippage", "broker_rejections",
                 "unexpected_position")


class MonitoringService:
    def __init__(self, engine: Engine, settings: Any, clock: Callable[[], datetime] | None = None,
                 channels: dict[str, Any] | None = None):
        self.engine, self.settings = engine, settings
        self.now = clock or (lambda: datetime.now(timezone.utc))
        self.analytics = Analytics(engine, settings, self.now)
        self.ops = Operations(engine, settings, self.now)
        self.execution = ExecutionAnalytics(engine, self.now)
        self.alerts = AlertEngine(engine, settings, self.now, channels)
        self.reports = Reports(self.analytics, self.ops, self.alerts, self.execution, self.now)

    def ready(self) -> bool:
        try:
            with session_scope(self.engine) as s:
                s.execute(select(func.count()).select_from(H))
            return True
        except Exception:  # noqa: BLE001 - migration 0020 not applied yet
            return False

    # ------------------------------------------------------------------------------------------- health (Module 08 registry)
    def health(self) -> dict[str, Any]:
        """Module 10's own health, for Module 08's integration registry and WF08-09."""
        ready = self.ready()
        last = None
        if ready:
            with session_scope(self.engine) as s:
                last = utc(s.execute(select(func.max(H.checked_at))).scalar())
        stale = last is None or utc(self.now()) - last > timedelta(minutes=30)
        status = "not_ready" if not ready else ("degraded" if stale else "ok")
        return {"module": "module_10", "status": status, "version": VERSION, "checked_at": utc(self.now()),
                "last_monitoring_pass_at": last, "read_only_on_trading": True,
                "detail": ("Migration 0020_monitoring is not applied." if not ready else
                           "No monitoring pass in 30 minutes: the Module 08 worker step 'monitoring' is not running."
                           if stale else "Monitoring passes are running.")}

    # ------------------------------------------------------------------------------------------- overview
    def monitoring_overview(self) -> dict[str, Any]:
        h = self.ops.modules()
        al = self.alerts.alerts(status=["OPEN", "ACKNOWLEDGED", "SUPPRESSED"], limit=10)
        inc = self.alerts.incidents(status=["OPEN", "ACKNOWLEDGED", "INVESTIGATING", "MITIGATING"], limit=10)
        wf = self.ops.workflows(utc(self.now()) - timedelta(hours=24))
        core = [w for w in wf["items"] if w["core"]]
        items = {i["component"]: i for i in h["items"]}
        return {"health": h, "alerts": al, "incidents": inc,
                "cards": {"overall": h["overall"], "healthy": h["counts"]["HEALTHY"], "degraded": h["counts"]["DEGRADED"],
                          "unavailable": h["counts"]["UNAVAILABLE"], "unknown": h["counts"]["UNKNOWN"],
                          "maintenance": h["counts"]["MAINTENANCE"], "active_alerts": al["total"],
                          "active_incidents": inc["active"],
                          "mt5": items.get("module_01", {}).get("status"), "execution": items.get("module_09", {}).get("status"),
                          "n8n": items.get("n8n", {}).get("status"),
                          "workflows_failing": sum(1 for w in core if (w["failure_rate"] or 0) > 0)},
                "timeline": self.health_history(hours=48)}

    def health_history(self, hours: int = 48, component: str | None = None) -> list[dict[str, Any]]:
        since = utc(self.now()) - timedelta(hours=hours)
        try:
            with session_scope(self.engine) as s:
                q = select(H.component, H.status, H.checked_at, H.detail).where(H.checked_at >= since)
                if component:
                    q = q.where(H.component == component)
                return [{"component": c, "status": st, "at": utc(at), "detail": d}
                        for c, st, at, d in s.execute(q.order_by(H.checked_at)).all()]
        except Exception:  # noqa: BLE001
            return []

    # ------------------------------------------------------------------------------------------- the background pass
    def due(self, interval_seconds: int) -> bool:
        try:
            with session_scope(self.engine) as s:
                last = utc(s.execute(select(func.max(H.checked_at))).scalar())
        except Exception:  # noqa: BLE001
            return False
        return last is None or (utc(self.now()) - last).total_seconds() >= interval_seconds - 5

    def run_once(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        health = self.ops.modules()
        out["health"] = health["overall"]
        out["recorded"] = self._record(health)
        wf = self.ops.workflows(utc(self.now()) - timedelta(hours=24))
        findings = operational_findings(health, wf, self.alerts.th)
        evaluated = list(OPERATIONAL_RULES)
        try:
            accounts = self.analytics.src.accounts()
            perf = self.analytics.performance(Filters(since=utc(self.now()) - timedelta(days=30)))
            ex = self.execution.overview(utc(self.now()) - timedelta(days=7))
            positions = self.analytics.src.open_positions()
            today = utc(self.now()).astimezone(self.analytics.tz).date().isoformat()   # type: ignore[union-attr]
            findings += trading_findings(accounts, perf, ex, positions, self.alerts.th,
                                         getattr(self.settings, "risk_max_daily_loss_pct", None), today)
            evaluated += list(TRADING_RULES)
        except Exception:  # noqa: BLE001 - trading data unreadable: its alerts are neither raised nor resolved
            log.warning("Module 10 trading alert rules skipped", exc_info=True)
            out["trading_rules"] = "skipped"
        out["alerts"] = self.alerts.apply(findings, evaluated)
        try:
            rep = self.reports.scheduled_daily()
            out["daily_report"] = rep["report_id"] if rep else "exists"
        except Exception as exc:  # noqa: BLE001
            log.warning("Module 10 daily report failed", exc_info=True)
            out["daily_report"] = f"failed: {type(exc).__name__}"
        return out

    def _record(self, health: dict[str, Any]) -> int:
        """One health record per component per pass (the pass runs every MONITORING_INTERVAL_SECONDS). History older
        than HEALTH_RETENTION is pruned about once an hour."""
        now = utc(self.now())
        with session_scope(self.engine) as s:
            for i in health["items"]:
                ls = i.get("last_success_at")
                s.add(H(component=i["component"], status=i["status"], detail=(i["detail"] or "")[:2000],
                        latency_ms=i.get("latency_ms"), last_success_at=utc(ls) if isinstance(ls, datetime) else None,
                        checked_at=now))
            if now.minute < 6:                                                 # about hourly
                s.execute(delete(H).where(H.checked_at < now - HEALTH_RETENTION))
        return len(health["items"])
