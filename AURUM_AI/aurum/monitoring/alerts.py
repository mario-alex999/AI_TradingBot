"""Module 10 alerting and incident management.

Alerts REPORT conditions; they never act on them. A drawdown alert is not a trading command: Module 06 enforces risk
limits, Module 09 alone talks to the broker, and nothing here places, changes or closes an order or changes a risk
setting.

Lifecycle of an alert (``monitoring_alerts``):

    condition seen -> OPEN --(person)--> ACKNOWLEDGED --(person or condition gone)--> RESOLVED
                       |  ^                                                              |
                       |  '---- seen again within the cooldown: the same alert reopens --'
                       '--(person)--> SUPPRESSED until a time (still updated, not notified)

* Deduplication: one alert per ``alert_key`` (rule + subject) that is not RESOLVED. A condition that persists only
  raises ``occurrences`` and ``last_seen_at``; it never creates a second alert.
* Flapping: a condition that comes back within ``cooldown_minutes`` of being resolved reopens the same alert.
* Escalation: an alert still OPEN (not acknowledged) after ``escalate_after_minutes`` moves up one severity, once.
* Notification: new alerts at or above ``notify_min_severity`` (and escalations) go to the configured channels through
  the existing Module 07 Telegram adapter. A failed send is recorded on the alert and never retried in a loop.
* Incidents: a CRITICAL alert opens an incident automatically (or joins the open incident of the same category).
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable

from sqlalchemy import select
from sqlalchemy.engine import Engine

from aurum.database.connection import session_scope
from aurum.monitoring.db_models import MonitoringAlert as Alert, MonitoringAlertEvent as AlertEvent
from aurum.monitoring.db_models import MonitoringIncident as Incident, MonitoringIncidentEvent as IncidentEvent
from aurum.monitoring.sources import utc

log = logging.getLogger(__name__)

SEVERITIES = ("INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL")
SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}
OPEN, ACKNOWLEDGED, RESOLVED, SUPPRESSED = "OPEN", "ACKNOWLEDGED", "RESOLVED", "SUPPRESSED"
INCIDENT_STATES = ("OPEN", "ACKNOWLEDGED", "INVESTIGATING", "MITIGATING", "RESOLVED", "CLOSED")
INCIDENT_NEXT = {"OPEN": ("ACKNOWLEDGED", "INVESTIGATING", "MITIGATING", "RESOLVED"),
                 "ACKNOWLEDGED": ("INVESTIGATING", "MITIGATING", "RESOLVED"),
                 "INVESTIGATING": ("MITIGATING", "RESOLVED"), "MITIGATING": ("INVESTIGATING", "RESOLVED"),
                 "RESOLVED": ("CLOSED", "INVESTIGATING"), "CLOSED": ()}
INCIDENT_CATEGORIES = ("market_data", "ai_provider", "risk_service", "approval_service", "workflow", "mt5_connection",
                       "broker_execution", "database", "event_delivery", "security", "trading", "other")
ROOT_CAUSES = ("configuration", "credentials", "provider_outage", "network", "code_defect", "data_quality",
               "capacity", "human_error", "broker", "unknown")

DEFAULT_THRESHOLDS: dict[str, Any] = {
    "cooldown_minutes": 30,
    "escalate_after_minutes": 60,
    "notify_min_severity": "HIGH",
    "drawdown_pct": 10.0,                 # current equity drawdown at or beyond this -> HIGH
    "loss_streak": 5,                     # current losing streak of at least this many trades -> MEDIUM
    "margin_level_pct": 200.0,            # below -> HIGH; below 100 % -> CRITICAL
    "slippage_points": 20.0,              # average adverse slippage of the last 10 fills above this -> MEDIUM
    "workflow_failure_rate": 0.5,         # a core WF08 workflow failing at least this share (3+ runs in 24 h) -> MEDIUM
}
COMPONENT_CATEGORY = {"database": "database", "module_01": "market_data", "module_02": "market_data",
                      "module_03": "market_data", "module_04": "market_data", "module_05": "ai_provider",
                      "module_06": "risk_service", "module_07": "approval_service", "module_08": "workflow",
                      "n8n": "workflow", "module_09": "broker_execution"}


class MonitoringError(ValueError):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


@dataclass(frozen=True)
class Finding:
    rule_id: str
    subject: str
    category: str               # trading | operations
    severity: str
    title: str
    detail: str
    module: str | None = None
    data: dict[str, Any] | None = None

    @property
    def key(self) -> str:
        return f"{self.rule_id}:{self.subject}"[:160]


def thresholds(settings: Any) -> dict[str, Any]:
    """Defaults, overridden by MONITORING_ALERT_THRESHOLDS (a JSON object) when set."""
    out = dict(DEFAULT_THRESHOLDS)
    raw = getattr(settings, "monitoring_alert_thresholds", None)
    if raw:
        try:
            extra = json.loads(raw) if isinstance(raw, str) else dict(raw)
            out.update({k: v for k, v in extra.items() if k in DEFAULT_THRESHOLDS})
        except (ValueError, TypeError):
            log.warning("MONITORING_ALERT_THRESHOLDS is not a JSON object; defaults are used.")
    return out


# --------------------------------------------------------------------------------------------------- rules
def operational_findings(health: dict[str, Any], workflows: dict[str, Any], th: dict[str, Any]) -> list[Finding]:
    out: list[Finding] = []
    for c in health.get("items", []):
        cid, st = c["component"], c["status"]
        if st == "UNAVAILABLE":
            sev = "CRITICAL" if cid in ("database", "module_09", "module_06") else "HIGH"
            out.append(Finding("component_unavailable", cid, "operations", sev, f"{c['name']} is unavailable", c["detail"], cid))
        elif st == "DEGRADED" and not c.get("upstream_unavailable"):
            out.append(Finding("component_degraded", cid, "operations", "LOW", f"{c['name']} is degraded", c["detail"], cid))
        if cid == "module_09" and c.get("unresolved"):
            out.append(Finding("execution_unresolved", "module_09", "operations", "CRITICAL",
                               "An execution outcome is unresolved",
                               f"{c['unresolved']} request(s) were sent (or may have been sent) and their outcome is not "
                               "known yet. Module 09 reconciles them and never resends; a person may need to settle one.",
                               cid, {"unresolved": c["unresolved"]}))
        if cid == "module_09" and (c.get("open_discrepancies") or {}).get("critical"):
            out.append(Finding("reconciliation_discrepancy", "module_09", "trading", "HIGH",
                               "Trade reconciliation found a discrepancy",
                               f"{c['open_discrepancies']['critical']} critical discrepancy(ies) between the broker account "
                               "and AURUM's records are open (Trade Execution > Reconciliation).", cid))
        if cid == "module_08" and c.get("dead_letters_open"):
            out.append(Finding("dead_letters", "module_08", "operations", "MEDIUM", "Unresolved dead-letter events",
                               f"{c['dead_letters_open']} workflow execution(s) or event deliveries gave up after their "
                               "retries and wait in Workflow Orchestration > Dead letters.", cid))
    for w in workflows.get("items", []):
        if w["core"] and w["executions"] >= 3 and (w["failure_rate"] or 0) >= th["workflow_failure_rate"]:
            out.append(Finding("workflow_failures", w["workflow_id"], "operations", "MEDIUM", f"{w['name']} is failing",
                               f"{w['failed']} of {w['executions']} runs failed in the period. Top error: "
                               f"{(w['errors'] or [{'error': 'n/a'}])[0]['error']}.", "module_08"))
    return out


def trading_findings(accounts: list[dict[str, Any]], perf: dict[str, Any] | None, exec_overview: dict[str, Any] | None,
                     positions: list[dict[str, Any]], th: dict[str, Any], daily_loss_limit_pct: float | None,
                     today: str | None = None) -> list[Finding]:
    out: list[Finding] = []
    for a in accounts:
        ml = a.get("margin_level")
        if ml is not None and a.get("margin"):
            if ml < 100:
                out.append(Finding("margin_level", a["account"], "trading", "CRITICAL", "Margin level below 100 %",
                                   f"Account {a['account']} margin level is {ml:.0f} %.", "module_01", {"margin_level": ml}))
            elif ml < th["margin_level_pct"]:
                out.append(Finding("margin_level", a["account"], "trading", "HIGH", "Margin level is low",
                                   f"Account {a['account']} margin level is {ml:.0f} % (alert below "
                                   f"{th['margin_level_pct']:.0f} %).", "module_01", {"margin_level": ml}))
    if perf:
        st = perf.get("statistics") or {}
        acct = perf.get("account") or "selection"
        dd = ((perf.get("equity") or {}).get("drawdown") or {}).get("current_drawdown_pct")
        if dd is not None and dd <= -abs(th["drawdown_pct"]):
            out.append(Finding("drawdown", str(acct), "trading", "HIGH", "Drawdown threshold breached",
                               f"Equity is {abs(dd):.2f} % below its peak (alert at {th['drawdown_pct']} %). Module 06 enforces "
                               "the risk limits; this alert only reports.", "module_10", {"current_drawdown_pct": dd}))
        streak = st.get("current_loss_streak") or 0
        if streak >= th["loss_streak"]:
            out.append(Finding("loss_streak", str(acct), "trading", "MEDIUM", "Unusual losing streak",
                               f"The last {streak} completed trades were losses.", "module_10", {"streak": streak}))
        today_key = today
        today = (perf.get("daily") or [])[-1:] or []
        eq = perf.get("equity") or {}
        if today and daily_loss_limit_pct and today[0].get("net_profit") is not None and eq.get("end_balance"):
            loss_pct = -today[0]["net_profit"] / eq["end_balance"] * 100
            if today[0]["period"] == today_key and loss_pct >= daily_loss_limit_pct:
                out.append(Finding("daily_loss", str(acct), "trading", "HIGH", "Daily loss limit reached",
                                   f"Realised loss today is {loss_pct:.2f} % of the balance (limit {daily_loss_limit_pct} %). "
                                   "Module 06 enforces the limit; this alert only reports.", "module_10"))
        for f in (perf.get("data_quality") or {}).get("findings", []):
            if f["code"] == "INCONSISTENT_PNL":
                out.append(Finding("data_integrity", f["ref"], "trading", "HIGH", "Inconsistent trade result", f["detail"],
                                   "module_10"))
    if exec_overview and exec_overview.get("available"):
        items = (exec_overview.get("slippage") or {}).get("items") or []
        last = [i["slippage_points"] for i in items[-10:]]
        if len(last) >= 3 and sum(last) / len(last) > th["slippage_points"]:
            out.append(Finding("slippage", "module_09", "trading", "MEDIUM", "Execution slippage above threshold",
                               f"Average adverse slippage of the last {len(last)} fills is {sum(last) / len(last):.1f} points "
                               f"(alert above {th['slippage_points']}).", "module_09"))
        sent, rej = exec_overview.get("sent_to_broker") or 0, exec_overview.get("broker_rejected") or 0
        if sent >= 3 and rej / sent >= 0.5:
            out.append(Finding("broker_rejections", "module_09", "trading", "HIGH", "Broker rejections increased",
                               f"The broker refused {rej} of {sent} orders in the period.", "module_09"))
    for p in positions:
        if p["origin"] == "external":
            out.append(Finding("unexpected_position", f"{p['account']}:{p['position_id']}", "trading", "LOW",
                               "Open position not sent by AURUM",
                               f"{p['symbol']} {p['side']} {p['volume']} on account {p['account']} was not opened by Module 09 "
                               "(opened by hand or by another tool).", "module_09"))
    return out


# --------------------------------------------------------------------------------------------------- the engine
class AlertEngine:
    def __init__(self, engine: Engine, settings: Any, clock: Callable[[], datetime] | None = None,
                 channels: dict[str, Any] | None = None):
        self.engine, self.settings = engine, settings
        self.now = clock or (lambda: datetime.now(timezone.utc))
        self._channels = channels
        self.th = thresholds(settings)

    def channels(self) -> dict[str, Any]:
        if self._channels is None:
            self._channels = {}
            if getattr(self.settings, "notify_telegram_enabled", False):
                from aurum.approvals.worker import TelegramChannel
                self._channels["telegram"] = TelegramChannel(self.settings)
        return self._channels

    # ---- evaluation -------------------------------------------------------------------------------------------------
    def apply(self, findings: Iterable[Finding], rules_evaluated: Iterable[str] | None = None) -> dict[str, Any]:
        """Bring the stored alerts in line with what was found. ``rules_evaluated`` limits auto-resolution to rules that
        were actually checked this pass (a rule whose data was unavailable must not resolve its alerts)."""
        now = utc(self.now())
        found = {f.key: f for f in findings}
        evaluated = set(rules_evaluated) if rules_evaluated is not None else {f.rule_id for f in found.values()}
        cooldown = timedelta(minutes=float(self.th["cooldown_minutes"]))
        created, repeated, resolved, reopened, notify = 0, 0, 0, 0, []
        with session_scope(self.engine) as s:
            active = {a.alert_key: a for a in s.execute(select(Alert).where(Alert.status != RESOLVED)).scalars()}
            for key, f in found.items():
                a = active.get(key)
                if a is not None:
                    a.occurrences += 1
                    a.last_seen_at, a.updated_at, a.detail = now, now, f.detail
                    a.data = f.data
                    if SEV_RANK[f.severity] > SEV_RANK[a.severity]:
                        self._event(s, a, "escalated", "monitoring", f"Severity {a.severity} -> {f.severity}.")
                        a.severity = f.severity
                        notify.append(a)
                    if a.status == SUPPRESSED and a.suppressed_until and utc(a.suppressed_until) <= now:
                        a.status, a.suppressed_until = OPEN, None
                        self._event(s, a, "unsuppressed", "monitoring", "Suppression ended; the condition persists.")
                    repeated += 1
                    continue
                recent = s.execute(select(Alert).where(Alert.alert_key == key, Alert.status == RESOLVED,
                                                       Alert.resolved_at >= now - cooldown)
                                   .order_by(Alert.resolved_at.desc()).limit(1)).scalar()
                if recent is not None:
                    recent.status, recent.resolved_at, recent.resolved_by, recent.resolution = OPEN, None, None, None
                    recent.occurrences += 1
                    recent.last_seen_at, recent.updated_at, recent.detail, recent.severity = now, now, f.detail, f.severity
                    self._event(s, recent, "reopened", "monitoring", "The condition returned within the cooldown.")
                    reopened += 1
                    continue
                a = Alert(alert_key=key, rule_id=f.rule_id, category=f.category, severity=f.severity, status=OPEN,
                          title=f.title[:200], detail=f.detail, module=f.module, subject=f.subject[:80], data=f.data,
                          occurrences=1, first_seen_at=now, last_seen_at=now, updated_at=now)
                s.add(a)
                s.flush()
                self._event(s, a, "created", "monitoring", None, {"severity": f.severity})
                created += 1
                if SEV_RANK[f.severity] >= SEV_RANK[self.th["notify_min_severity"]]:
                    notify.append(a)
                if f.severity == "CRITICAL":
                    self._auto_incident(s, a, now)
            for key, a in active.items():
                if key not in found and a.rule_id in evaluated:
                    a.status, a.resolved_at, a.resolved_by, a.updated_at = RESOLVED, now, "auto", now
                    a.resolution = "The condition is no longer present."
                    self._event(s, a, "resolved", "monitoring", a.resolution)
                    resolved += 1
            # escalation of alerts nobody has acknowledged
            esc_after = timedelta(minutes=float(self.th["escalate_after_minutes"]))
            for a in s.execute(select(Alert).where(Alert.status == OPEN, Alert.escalated_at.is_(None),
                                                   Alert.first_seen_at <= now - esc_after)).scalars():
                if a.severity in ("MEDIUM", "HIGH"):
                    old = a.severity
                    a.severity = SEVERITIES[SEV_RANK[a.severity] + 1]
                    a.escalated_at, a.updated_at = now, now
                    self._event(s, a, "escalated", "monitoring",
                                f"Not acknowledged for {int(esc_after.total_seconds() // 60)} min: {old} -> {a.severity}.")
                    notify.append(a)
            s.flush()
            to_send = [(a.id, a.severity, a.title, a.detail) for a in notify]
        sent = self._notify(to_send)
        return {"created": created, "repeated": repeated, "reopened": reopened, "resolved": resolved, **sent}

    def _notify(self, items: list[tuple[int, str, str, str]]) -> dict[str, int]:
        ok = failed = 0
        chans = self.channels()
        if not items or not chans:
            return {"notified": 0, "notify_failed": 0}
        for aid, sev, title, detail in items:
            for name, ch in chans.items():
                try:
                    ch.send(None, f"AURUM alert [{sev}] {title}", f"{detail}\n\nAlerts report only; they never trade.")
                    ok += 1
                    action, note = "notified", name
                except Exception as exc:  # noqa: BLE001 - recorded on the alert; the rule engine carries on
                    failed += 1
                    action, note = "notify_failed", f"{name}: {str(exc)[:200]}"
                with session_scope(self.engine) as s:
                    a = s.get(Alert, aid)
                    if a is not None:
                        if action == "notified":
                            a.notified_at = utc(self.now())
                        self._event(s, a, action, "monitoring", note)
        return {"notified": ok, "notify_failed": failed}

    def _event(self, s: Any, a: Alert, action: str, actor: str, note: str | None, details: dict[str, Any] | None = None) -> None:
        s.add(AlertEvent(alert_id=a.id, action=action, actor=actor, note=note, details=details, at=utc(self.now())))

    def _auto_incident(self, s: Any, a: Alert, now: datetime) -> None:
        category = "broker_execution" if a.rule_id in ("execution_unresolved",) else COMPONENT_CATEGORY.get(a.module or "", "trading"
                                                                                                           if a.category == "trading" else "other")
        inc = s.execute(select(Incident).where(Incident.category == category,
                                               Incident.status.not_in(("RESOLVED", "CLOSED")))).scalars().first()
        if inc is None:
            inc = Incident(incident_id=str(uuid.uuid4()), title=a.title[:200], category=category, severity=a.severity,
                           status="OPEN", modules=[a.module] if a.module else [], detected_by="auto", opened_at=now,
                           updated_at=now, summary=a.detail)
            s.add(inc)
            s.add(IncidentEvent(incident_id=inc.incident_id, kind="opened", to_status="OPEN", actor="monitoring",
                                note=f"Opened automatically from alert {a.title}.", at=now))
        elif a.module and a.module not in (inc.modules or []):
            inc.modules = [*(inc.modules or []), a.module]
        a.incident_id = inc.incident_id
        s.add(IncidentEvent(incident_id=inc.incident_id, kind="alert", actor="monitoring", note=f"Alert #{a.id}: {a.title}", at=now))

    # ---- people ----------------------------------------------------------------------------------------------------------
    def _alert(self, s: Any, alert_id: int) -> Alert:
        a = s.get(Alert, alert_id)
        if a is None:
            raise MonitoringError("ALERT_NOT_FOUND", f"No alert {alert_id}.", 404)
        return a

    def acknowledge(self, alert_id: int, who: str, note: str | None = None) -> dict[str, Any]:
        with session_scope(self.engine) as s:
            a = self._alert(s, alert_id)
            if a.status == RESOLVED:
                raise MonitoringError("ALERT_RESOLVED", "The alert is already resolved.", 409)
            now = utc(self.now())
            a.status, a.acknowledged_by, a.acknowledged_at, a.updated_at = ACKNOWLEDGED, who, now, now
            self._event(s, a, "acknowledged", who, note)
        return self.alert(alert_id)

    def assign(self, alert_id: int, who: str, to: str, note: str | None = None) -> dict[str, Any]:
        with session_scope(self.engine) as s:
            a = self._alert(s, alert_id)
            a.assigned_to, a.updated_at = to[:64], utc(self.now())
            self._event(s, a, "assigned", who, note or f"Assigned to {to}.")
        return self.alert(alert_id)

    def resolve(self, alert_id: int, who: str, note: str) -> dict[str, Any]:
        if not (note or "").strip():
            raise MonitoringError("NOTE_REQUIRED", "Say how the alert was resolved.")
        with session_scope(self.engine) as s:
            a = self._alert(s, alert_id)
            if a.status == RESOLVED:
                raise MonitoringError("ALERT_RESOLVED", "The alert is already resolved.", 409)
            now = utc(self.now())
            a.status, a.resolved_by, a.resolved_at, a.resolution, a.updated_at = RESOLVED, who, now, note.strip(), now
            self._event(s, a, "resolved", who, note.strip())
        return self.alert(alert_id)

    def suppress(self, alert_id: int, who: str, minutes: int, note: str | None = None) -> dict[str, Any]:
        if not 1 <= int(minutes) <= 7 * 24 * 60:
            raise MonitoringError("INVALID_DURATION", "minutes must be between 1 and 10080 (a week).")
        with session_scope(self.engine) as s:
            a = self._alert(s, alert_id)
            if a.status == RESOLVED:
                raise MonitoringError("ALERT_RESOLVED", "The alert is already resolved.", 409)
            now = utc(self.now())
            a.status, a.suppressed_until, a.updated_at = SUPPRESSED, now + timedelta(minutes=int(minutes)), now
            self._event(s, a, "suppressed", who, note or f"Suppressed for {minutes} min.")
        return self.alert(alert_id)

    # ---- reads -------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _view(a: Alert) -> dict[str, Any]:
        return {k: getattr(a, k) for k in ("id", "alert_key", "rule_id", "category", "severity", "status", "title", "detail",
                                           "module", "subject", "data", "occurrences", "first_seen_at", "last_seen_at",
                                           "acknowledged_by", "acknowledged_at", "assigned_to", "escalated_at", "resolved_by",
                                           "resolved_at", "resolution", "suppressed_until", "incident_id", "notified_at")}

    def alerts(self, status: list[str] | None = None, category: str | None = None, severity: str | None = None,
               since: datetime | None = None, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        with session_scope(self.engine) as s:
            q = select(Alert)
            if status:
                q = q.where(Alert.status.in_([x.upper() for x in status]))
            if category:
                q = q.where(Alert.category == category)
            if severity:
                q = q.where(Alert.severity == severity.upper())
            if since:
                q = q.where(Alert.last_seen_at >= since)
            rows = s.execute(q.order_by(Alert.last_seen_at.desc())).scalars().all()
            items = [self._view(a) for a in rows]
        items.sort(key=lambda a: (a["status"] == RESOLVED, -SEV_RANK[a["severity"]]))
        counts = {st: sum(1 for a in items if a["status"] == st) for st in (OPEN, ACKNOWLEDGED, SUPPRESSED, RESOLVED)}
        by_sev = {sv: sum(1 for a in items if a["severity"] == sv and a["status"] != RESOLVED) for sv in SEVERITIES}
        return {"total": len(items), "counts": counts, "active_by_severity": by_sev, "items": items[offset:offset + limit]}

    def alert(self, alert_id: int) -> dict[str, Any]:
        with session_scope(self.engine) as s:
            a = self._alert(s, alert_id)
            events = s.execute(select(AlertEvent).where(AlertEvent.alert_id == alert_id).order_by(AlertEvent.id)).scalars().all()
            return {**self._view(a), "events": [{"action": e.action, "actor": e.actor, "note": e.note, "at": e.at} for e in events]}

    # ---- incidents -------------------------------------------------------------------------------------------------------
    def create_incident(self, who: str, body: dict[str, Any]) -> dict[str, Any]:
        title = (body.get("title") or "").strip()
        cat = body.get("category") or "other"
        sev = (body.get("severity") or "MEDIUM").upper()
        if not title:
            raise MonitoringError("TITLE_REQUIRED", "An incident needs a title.")
        if cat not in INCIDENT_CATEGORIES:
            raise MonitoringError("INVALID_CATEGORY", f"category must be one of {', '.join(INCIDENT_CATEGORIES)}.")
        if sev not in SEVERITIES:
            raise MonitoringError("INVALID_SEVERITY", f"severity must be one of {', '.join(SEVERITIES)}.")
        now = utc(self.now())
        iid = str(uuid.uuid4())
        with session_scope(self.engine) as s:
            s.add(Incident(incident_id=iid, title=title[:200], category=cat, severity=sev, status="OPEN",
                           modules=[m for m in (body.get("modules") or []) if isinstance(m, str)][:12], owner=body.get("owner"),
                           detected_by=who, summary=body.get("summary"), opened_at=now, updated_at=now))
            s.add(IncidentEvent(incident_id=iid, kind="opened", to_status="OPEN", actor=who, note=body.get("summary"), at=now))
            for aid in body.get("alert_ids") or []:
                a = s.get(Alert, int(aid))
                if a is not None:
                    a.incident_id = iid
                    s.add(IncidentEvent(incident_id=iid, kind="alert", actor=who, note=f"Alert #{a.id}: {a.title}", at=now))
        return self.incident(iid)

    def update_incident(self, incident_id: str, who: str, body: dict[str, Any]) -> dict[str, Any]:
        now = utc(self.now())
        with session_scope(self.engine) as s:
            inc = s.get(Incident, incident_id)
            if inc is None:
                raise MonitoringError("INCIDENT_NOT_FOUND", f"No incident {incident_id}.", 404)
            to = (body.get("status") or "").upper() or None
            if to and to != inc.status:
                if to not in INCIDENT_NEXT.get(inc.status, ()):
                    raise MonitoringError("ILLEGAL_TRANSITION", f"An incident cannot move from {inc.status} to {to}.", 409)
                if to == "RESOLVED" and not (body.get("resolution_notes") or inc.resolution_notes):
                    raise MonitoringError("NOTE_REQUIRED", "Resolution notes are needed to resolve an incident.")
                s.add(IncidentEvent(incident_id=incident_id, kind="status", from_status=inc.status, to_status=to, actor=who,
                                    note=body.get("note"), at=now))
                inc.status = to
                if to == "ACKNOWLEDGED":
                    inc.acknowledged_at = now
                if to == "RESOLVED":
                    inc.resolved_at = now
                if to == "CLOSED":
                    inc.closed_at = now
            elif body.get("note"):
                s.add(IncidentEvent(incident_id=incident_id, kind="note", actor=who, note=str(body["note"])[:4000], at=now))
            if body.get("owner") is not None:
                inc.owner = str(body["owner"])[:64] or None
                s.add(IncidentEvent(incident_id=incident_id, kind="assigned", actor=who, note=f"Owner: {inc.owner}", at=now))
            if body.get("root_cause") is not None:
                if body["root_cause"] not in ROOT_CAUSES:
                    raise MonitoringError("INVALID_ROOT_CAUSE", f"root_cause must be one of {', '.join(ROOT_CAUSES)}.")
                inc.root_cause = body["root_cause"]
            if body.get("resolution_notes") is not None:
                inc.resolution_notes = str(body["resolution_notes"])[:8000]
            if body.get("severity") and body["severity"].upper() in SEVERITIES:
                inc.severity = body["severity"].upper()
            inc.updated_at = now
        return self.incident(incident_id)

    def incidents(self, status: list[str] | None = None, limit: int = 100) -> dict[str, Any]:
        with session_scope(self.engine) as s:
            q = select(Incident)
            if status:
                q = q.where(Incident.status.in_([x.upper() for x in status]))
            rows = s.execute(q.order_by(Incident.opened_at.desc()).limit(limit)).scalars().all()
            items = [self._incident_view(i) for i in rows]
        return {"items": items, "active": sum(1 for i in items if i["status"] not in ("RESOLVED", "CLOSED"))}

    @staticmethod
    def _incident_view(i: Incident) -> dict[str, Any]:
        v = {k: getattr(i, k) for k in ("incident_id", "title", "category", "severity", "status", "modules", "owner",
                                        "detected_by", "root_cause", "resolution_notes", "summary", "opened_at",
                                        "acknowledged_at", "resolved_at", "closed_at", "updated_at")}
        end = utc(i.resolved_at) or None
        v["duration_minutes"] = round((end - utc(i.opened_at)).total_seconds() / 60, 1) if end else None   # type: ignore[operator]
        return v

    def incident(self, incident_id: str) -> dict[str, Any]:
        with session_scope(self.engine) as s:
            inc = s.get(Incident, incident_id)
            if inc is None:
                raise MonitoringError("INCIDENT_NOT_FOUND", f"No incident {incident_id}.", 404)
            ev = s.execute(select(IncidentEvent).where(IncidentEvent.incident_id == incident_id)
                           .order_by(IncidentEvent.id)).scalars().all()
            alerts = s.execute(select(Alert).where(Alert.incident_id == incident_id)).scalars().all()
            view = self._incident_view(inc)
            view["timeline"] = [{"kind": e.kind, "from_status": e.from_status, "to_status": e.to_status, "actor": e.actor,
                                 "note": e.note, "at": e.at} for e in ev]
            view["alerts"] = [self._view(a) for a in alerts]
        view["report"] = self._post_incident_report(view)
        return view

    @staticmethod
    def _post_incident_report(v: dict[str, Any]) -> str:
        lines = [f"# Incident: {v['title']}", "",
                 f"- Category: {v['category']} | Severity: {v['severity']} | Status: {v['status']}",
                 f"- Opened: {v['opened_at']} by {v['detected_by']}" + (f" | Resolved: {v['resolved_at']}" if v["resolved_at"] else ""),
                 f"- Duration: {v['duration_minutes']} min" if v["duration_minutes"] is not None else "- Duration: ongoing",
                 f"- Affected modules: {', '.join(v['modules'] or []) or 'not recorded'}",
                 f"- Owner: {v['owner'] or 'unassigned'} | Root cause: {v['root_cause'] or 'not classified'}", "",
                 "## Summary", v["summary"] or "(none)", "", "## Timeline"]
        lines += [f"- {e['at']} {e['actor']}: {e['kind']}" + (f" {e['from_status']} -> {e['to_status']}" if e["to_status"] else "")
                  + (f" - {e['note']}" if e["note"] else "") for e in v["timeline"]]
        lines += ["", "## Related alerts"] + [f"- [{a['severity']}] {a['title']} ({a['status']})" for a in v["alerts"]]
        lines += ["", "## Resolution", v["resolution_notes"] or "(not resolved yet)"]
        return "\n".join(lines)
