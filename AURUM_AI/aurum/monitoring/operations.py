"""Module 10 Engine B: platform operations intelligence. Read-only.

Health is judged from what each module has actually stored and how recently, never from a process merely running or an
HTTP 200. Every component gets one of:

    HEALTHY      doing its job: recent successful work, no unresolved failure
    DEGRADED     working, but something needs attention (failures, slow, stale but recent, an upstream problem)
    UNAVAILABLE  not doing its job (no recent successful work while it should, or it cannot be read)
    UNKNOWN      nothing to judge it by yet (never ran, tables missing)
    MAINTENANCE  deliberately switched off (for example Module 09 with EXECUTION_MODE=off)

Module 08 keeps doing its own HTTP integration checks (``orch_integrations``) and WF08-09 its watchdog evaluations; Module
10 shows both next to its own functional checks instead of running a second set of HTTP probes.

A component whose critical dependency is UNAVAILABLE is reported DEGRADED at best ("upstream"), never HEALTHY.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable

from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine

from aurum.database.connection import session_scope
from aurum.monitoring.metrics import counts, percentile

HEALTHY, DEGRADED, UNAVAILABLE, UNKNOWN, MAINTENANCE = "HEALTHY", "DEGRADED", "UNAVAILABLE", "UNKNOWN", "MAINTENANCE"

COMPONENTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    # id, name, critical dependencies
    ("database", "Database", ()),
    ("module_01", "Module 01 - Market Data", ("database",)),
    ("module_02", "Module 02 - COT Intelligence", ("database",)),
    ("module_03", "Module 03 - Technical Analysis", ("database", "module_01")),
    ("module_04", "Module 04 - Market Intelligence", ("database",)),
    ("module_05", "Module 05 - AI Analysis and Decision", ("database", "module_01", "module_03")),
    ("module_06", "Module 06 - Risk Management", ("database",)),
    ("module_07", "Module 07 - Human Approval", ("database", "module_06")),
    ("module_08", "Module 08 - Workflow Orchestration", ("database",)),
    ("n8n", "n8n workflow engine", ()),
    ("module_09", "Module 09 - MT5 Execution", ("database", "module_06", "module_07")),
    ("learning", "Trade Learning Agent", ("database",)),
)
NAMES = {c: n for c, n, _ in COMPONENTS}
WF08_CORE = ("wf08-01-market-monitoring", "wf08-02-market-analysis", "wf08-03-risk-approval", "wf08-04-execution-handoff")

COT_HEALTHY_DAYS = 13     # Tuesday data is released on Friday: just before the next release the newest report is 10 days
COT_DEGRADED_DAYS = 20    # old; holiday delays add up to about three days. One missed release -> DEGRADED, two -> UNAVAILABLE.


def utc(t: datetime | None) -> datetime | None:
    if t is None:
        return None
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


DEFAULT_MARKET_HOLIDAYS = ("12-25", "01-01")   # FX brokers are closed on Christmas Day and New Year's Day


def market_holidays(settings: Any) -> tuple[str, ...]:
    """MONITORING_MARKET_HOLIDAYS: comma-separated MM-DD (every year) or YYYY-MM-DD (one year). Empty = the defaults."""
    raw = str(getattr(settings, "monitoring_market_holidays", "") or "").strip()
    if not raw:
        return DEFAULT_MARKET_HOLIDAYS
    return tuple(x.strip() for x in raw.split(",") if x.strip())


def is_holiday(now: datetime, holidays: Iterable[str]) -> bool:
    """A holiday closes the market like a weekend day: from 22:00 UTC the evening before to 22:00 UTC on the day (the FX
    trading day rolls over at 22:00 UTC, so Christmas Day is the session that starts on the 24th at 22:00)."""
    day = (now + timedelta(hours=2)).date()          # the FX trading day that is running at ``now``
    return any(h in (day.isoformat(), day.strftime("%m-%d")) for h in holidays)


def market_open(now: datetime, holidays: Iterable[str] = DEFAULT_MARKET_HOLIDAYS) -> bool:
    """Module 08's FX week (Sunday 22:00 to Friday 22:00 UTC) minus the market holidays."""
    from aurum.orchestration.health_watchdog import market_open as m
    return m(now) and not is_holiday(now, holidays)


DEFAULT_REOPEN_GRACE_MINUTES = 30
# Module 05 AI-review reasons that mean "no call was meant to be made", not a failure: the review is switched off
# (AI_REVIEW_ENABLED=false) or the idea's grade is below the review minimum. Every other reason still counts.
AI_REVIEW_NOT_A_FAULT = frozenset({"disabled", "below_min_grade"})


def market_opened_at(now: datetime, holidays: Iterable[str] = DEFAULT_MARKET_HOLIDAYS) -> datetime | None:
    """When the market last reopened (after a weekend or a holiday), or None while it is closed. Every opening is at
    22:00 UTC (the Sunday open and the end of a holiday), so the newest such 22:00 is the reopening."""
    if not market_open(now, holidays):
        return None
    t = now.astimezone(timezone.utc).replace(hour=22, minute=0, second=0, microsecond=0)
    if t > now:
        t -= timedelta(days=1)
    for _ in range(15):                     # a week plus a holiday is the longest run of opening checks needed
        if not market_open(t - timedelta(seconds=1), holidays):
            return t
        t -= timedelta(days=1)
    return None


def reopen_grace(settings: Any) -> timedelta:
    """MONITORING_REOPEN_GRACE_MINUTES: after a reopening, freshness and idleness are not judged for this long."""
    v = getattr(settings, "monitoring_reopen_grace_minutes", None)
    return timedelta(minutes=DEFAULT_REOPEN_GRACE_MINUTES if v is None else max(int(v), 0))


def _ago(at: datetime | None, now: datetime) -> str:
    if at is None:
        return "never"
    m = int((now - at).total_seconds() // 60)
    return f"{m} min ago" if m < 120 else f"{m // 60} h ago" if m < 2880 else f"{m // 1440} days ago"


def result(component: str, status: str, detail: str, last_success: datetime | None = None, **extra: Any) -> dict[str, Any]:
    return {"component": component, "name": NAMES.get(component, component), "status": status, "detail": detail,
            "last_success_at": last_success, **extra}


class Operations:
    def __init__(self, engine: Engine, settings: Any, clock: Callable[[], datetime] | None = None):
        self.engine, self.settings = engine, settings
        self.now = clock or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------------------------------------ module health
    def _open(self, now: datetime) -> bool:
        return market_open(now, market_holidays(self.settings))

    def _reopened(self, now: datetime) -> datetime | None:
        return market_opened_at(now, market_holidays(self.settings))

    def _since(self, last: datetime | None, now: datetime) -> tuple[datetime | None, str | None]:
        """The time idleness is counted from, and a note when the market reopened recently. Data from before a weekend
        or holiday is not "missing": the clock starts at the reopening. During the grace period after it, nothing
        is judged (the note says so); afterwards a module is idle only for the time since the reopening."""
        opened = self._reopened(now)
        if opened is None or (last is not None and last >= opened):
            return last, None
        grace = reopen_grace(self.settings)
        mins = int((now - opened).total_seconds() // 60)
        if now - opened < grace:
            return None, (f"The market reopened {mins} min ago; freshness is judged once the "
                          f"{int(grace.total_seconds() // 60)} min grace period after the reopening has passed. ")
        return opened, None

    def modules(self) -> dict[str, Any]:
        now = utc(self.now())
        checks = {"database": self._database, "module_01": self._m01, "module_02": self._m02, "module_03": self._m03,
                  "module_04": self._m04, "module_05": self._m05, "module_06": self._m06, "module_07": self._m07,
                  "module_08": self._m08, "n8n": self._n8n, "module_09": self._m09,
                  "learning": self._learning}
        out: dict[str, dict[str, Any]] = {}
        integrations = self._integrations()
        for cid, _, deps in COMPONENTS:
            try:
                r = checks[cid](now)                                    # type: ignore[arg-type]
            except Exception as exc:  # noqa: BLE001 - a failing check is a finding, not a crash
                r = result(cid, UNKNOWN, f"The check could not read its data ({type(exc).__name__}).")
            down = [d for d in deps if out.get(d, {}).get("status") == UNAVAILABLE]
            r["dependencies"] = list(deps)
            r["upstream_unavailable"] = down
            if down and r["status"] in (HEALTHY, UNKNOWN):
                r["status"] = DEGRADED
                r["detail"] += f" Upstream unavailable: {', '.join(NAMES[d] for d in down)}."
            if cid in integrations:
                r["module08_check"] = integrations[cid]
            out[cid] = r
        items = list(out.values())
        if all(i["status"] in (HEALTHY, MAINTENANCE) for i in items):
            overall = HEALTHY
        elif any(i["status"] == UNAVAILABLE for i in items):
            overall = UNAVAILABLE
        else:
            overall = DEGRADED
        counts = {s: sum(1 for i in items if i["status"] == s) for s in (HEALTHY, DEGRADED, UNAVAILABLE, UNKNOWN, MAINTENANCE)}
        return {"checked_at": now, "overall": overall, "counts": counts, "items": items,
                "market_open": self._open(now), "watchdog": self._watchdog()}

    def _integrations(self) -> dict[str, dict[str, Any]]:
        try:
            from aurum.orchestration.db_models import OrchIntegration as I
            with session_scope(self.engine) as s:
                return {r.integration_id: {"status": r.status, "detail": r.detail, "last_checked_at": utc(r.last_checked_at),
                                           "last_healthy_at": utc(r.last_healthy_at), "latency_ms": r.latency_ms,
                                           "consecutive_failures": r.consecutive_failures}
                        for r in s.execute(select(I)).scalars()}
        except Exception:  # noqa: BLE001
            return {}

    def _watchdog(self) -> dict[str, Any] | None:
        """The newest WF08-09 System Health Watchdog evaluation, as Module 08 recorded it."""
        try:
            from aurum.orchestration.db_models import OrchAuditLog as L
            from aurum.orchestration.health_watchdog import AUDIT_ENTITY, AUDIT_EVAL
            with session_scope(self.engine) as s:
                row = s.execute(select(L.at, L.details).where(L.action == AUDIT_EVAL, L.entity_type == AUDIT_ENTITY)
                                .order_by(L.seq.desc()).limit(1)).first()
            if row is None:
                return None
            d = row[1] or {}
            return {"at": utc(row[0]), "overall": d.get("overall"), "statuses": d.get("statuses"), "unhealthy": d.get("unhealthy")}
        except Exception:  # noqa: BLE001
            return None

    def _database(self, now: datetime) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            with session_scope(self.engine) as s:
                s.execute(text("SELECT 1"))
        except Exception as exc:  # noqa: BLE001
            return result("database", UNAVAILABLE, f"The database does not answer ({type(exc).__name__}).")
        ms = round((time.perf_counter() - t0) * 1000, 1)
        slow = ms > 2000
        return result("database", DEGRADED if slow else HEALTHY,
                      f"{self.engine.dialect.name} answered in {ms} ms" + (" (slow)." if slow else "."), now, latency_ms=ms)

    def _m01(self, now: datetime) -> dict[str, Any]:
        from aurum.database.models import DataCollectionLog as L, MarketCandle as C, MarketTick as T
        with session_scope(self.engine) as s:
            candle = utc(s.execute(select(func.max(C.ts_utc)).where(C.is_complete.is_(True))).scalar())
            tick = utc(s.execute(select(func.max(T.ts_utc)).where(T.ts_utc <= now + timedelta(minutes=5))).scalar())
            failures = s.execute(select(L).where(L.status == "failed", L.started_at >= now - timedelta(hours=24))
                                 .limit(500)).scalars().all()
            from aurum.monitoring.collection_recovery import latest_successes, unrecovered
            open_failures = unrecovered(failures, latest_successes(s, now - timedelta(hours=24))) if failures else []
            symbols = s.execute(select(func.count(func.distinct(C.instrument_id))).where(
                C.ts_utc >= now - timedelta(days=3))).scalar_one()
        failed, still = len(failures), len(open_failures)
        facts = (f"Newest closed candle {_ago(candle, now)}, newest price {_ago(tick, now)}; {symbols} instrument(s) with "
                 f"candles in the last 3 days; {failed} failed collection step(s) in 24 h"
                 + (f", {failed - still} of them recovered since." if failed else "."))
        extra = {"last_candle_at": candle, "last_tick_at": tick, "failed_24h": failed, "unrecovered_24h": still,
                 "instruments": int(symbols)}
        if candle is None and tick is None:
            return result("module_01", UNKNOWN, "No market data has been stored yet.", None, **extra)
        last = max(t for t in (candle, tick) if t)
        if not self._open(now):
            return result("module_01", HEALTHY, "The market is closed, so freshness is not judged. " + facts, last, **extra)
        since, grace_note = self._since(last, now)
        if grace_note:
            return result("module_01", HEALTHY, grace_note + facts, last, **extra)
        stale_min = (now - since).total_seconds() / 60
        if stale_min > 60:
            return result("module_01", UNAVAILABLE, "No price or candle stored for over an hour while the market is open. "
                          + facts, last, **extra)
        if stale_min > 15 or still:          # a failure the next collection made good does not degrade the module
            return result("module_01", DEGRADED, ("Prices are stale. " if stale_min > 15 else "") + facts, last, **extra)
        return result("module_01", HEALTHY, facts, last, **extra)

    def _m02(self, now: datetime) -> dict[str, Any]:
        from aurum.cot.models import CotIngestionLog as L, CotReport as R
        with session_scope(self.engine) as s:
            latest = s.execute(select(func.max(R.report_date))).scalar()
            last_ok = utc(s.execute(select(func.max(L.started_at)).where(L.status.in_(("success", "ok", "completed")))).scalar())
            failed = s.execute(select(func.count()).select_from(L).where(L.status == "failed",
                                                                         L.started_at >= now - timedelta(days=7))).scalar_one()
        if latest is None:
            return result("module_02", UNKNOWN, "No COT report has been ingested yet.", last_ok)
        age = (now.date() - latest).days
        facts = (f"Newest report is for {latest.isoformat()} ({age} days old; the CFTC publishes Tuesday positions on "
                 f"Friday, so up to {COT_HEALTHY_DAYS} days is normal); last successful ingestion {_ago(last_ok, now)}; "
                 f"{failed} failed run(s) in 7 days.")
        extra = {"latest_report_date": latest, "report_age_days": age, "failed_7d": int(failed)}
        if age > COT_DEGRADED_DAYS:
            return result("module_02", UNAVAILABLE, "At least two weekly releases are missing. " + facts, last_ok, **extra)
        if age > COT_HEALTHY_DAYS or failed:
            return result("module_02", DEGRADED, ("The latest weekly release is missing. " if age > COT_HEALTHY_DAYS else "")
                          + facts, last_ok, **extra)
        return result("module_02", HEALTHY, facts, last_ok, **extra)

    def _runs(self, model: Any, ok: tuple[str, ...], hours: int = 24) -> tuple[datetime | None, int, int, datetime | None]:
        with session_scope(self.engine) as s:
            last = utc(s.execute(select(func.max(model.generated_at))).scalar())
            last_ok = utc(s.execute(select(func.max(model.generated_at)).where(model.status.in_(ok))).scalar())
            since = self.now() - timedelta(hours=hours)
            total = s.execute(select(func.count()).select_from(model).where(model.generated_at >= since)).scalar_one()
            failed = s.execute(select(func.count()).select_from(model).where(
                model.generated_at >= since, model.status.in_(("failed", "error")))).scalar_one()
        return last, int(total), int(failed), last_ok

    def _judge_runs(self, cid: str, what: str, last: datetime | None, total: int, failed: int, last_ok: datetime | None,
                    now: datetime, max_idle_hours: float) -> dict[str, Any]:
        rate = failed / total if total else 0.0
        facts = f"Last {what} {_ago(last, now)}, last successful {_ago(last_ok, now)}; {total} in 24 h, {failed} failed."
        extra = {"runs_24h": total, "failed_24h": failed, "failure_rate": round(rate, 4) if total else None}
        if last is None:
            return result(cid, UNKNOWN, f"No {what} stored yet.", None, **extra)
        since, grace_note = self._since(last_ok or last, now) if self._open(now) else (last_ok or last, None)
        if grace_note:
            return result(cid, HEALTHY if rate <= 0.2 else DEGRADED, grace_note + facts, last_ok, **extra)
        idle = (now - since).total_seconds() / 3600                     # type: ignore[operator]
        if self._open(now) and idle > max_idle_hours * 3:
            return result(cid, UNAVAILABLE, f"No successful {what} for {idle:.0f} h while the market is open. " + facts,
                          last_ok, **extra)
        if rate > 0.2 or (self._open(now) and idle > max_idle_hours):
            return result(cid, DEGRADED, facts, last_ok, **extra)
        return result(cid, HEALTHY, facts, last_ok, **extra)

    def _m03(self, now: datetime) -> dict[str, Any]:
        from aurum.analysis.services.db_models import TaAnalysisRun as T
        return self._judge_runs("module_03", "analysis run", *self._runs(T, ("success", "ok", "completed", "partial")), now, 6)

    def _m04(self, now: datetime) -> dict[str, Any]:
        from aurum.market_intelligence.db_models import MiRun as M
        return self._judge_runs("module_04", "market-intelligence run", *self._runs(M, ("success", "ok", "completed", "partial")),
                                now, 12)

    def _m05(self, now: datetime) -> dict[str, Any]:
        from aurum.decision.db_models import CandidateAiReview as R, DecisionRun as D
        since = now - timedelta(hours=24)
        with session_scope(self.engine) as s:
            last = utc(s.execute(select(func.max(D.created_at))).scalar())
            last_ok = utc(s.execute(select(func.max(D.created_at)).where(D.status.in_(("ok", "no_setup")))).scalar())
            total = s.execute(select(func.count()).select_from(D).where(D.created_at >= since)).scalar_one()
            failed = s.execute(select(func.count()).select_from(D).where(D.created_at >= since, D.status == "failed")).scalar_one()
            lat = [v for v in s.execute(select(D.duration_ms).where(D.created_at >= since, D.duration_ms.is_not(None))).scalars()]
            by_reason = s.execute(select(R.status, R.reason, func.count()).where(R.created_at >= since)
                                  .group_by(R.status, R.reason)).all()
        reviews: dict[str, int] = {}
        failed_reviews: dict[str, int] = {}
        for status, reason, n in by_reason:
            reviews[status] = reviews.get(status, 0) + int(n)
            if status != "reviewed" and reason not in AI_REVIEW_NOT_A_FAULT:
                failed_reviews[reason or "unavailable"] = failed_reviews.get(reason or "unavailable", 0) + int(n)
        interval_h = max(getattr(self.settings, "decision_loop_interval_seconds", 300), 60) / 3600
        r = self._judge_runs("module_05", "decision run", last, int(total), int(failed), last_ok, now, max(interval_h * 3, 1))
        r["median_duration_ms"] = percentile([float(x) for x in lat], 50)
        r["ai_reviews_24h"] = reviews
        r["ai_review_failures_24h"] = failed_reviews
        # A review that was switched off, or skipped because the idea's grade is below the review minimum, is not a fault.
        if failed_reviews and not reviews.get("reviewed") and r["status"] == HEALTHY:
            r["status"] = DEGRADED
            r["detail"] += (" Every AI review in 24 h failed (" + ", ".join(f"{k} {v}" for k, v in sorted(failed_reviews.items()))
                            + "; the rule-based analysis still runs).")
        elif reviews and not reviews.get("reviewed") and not failed_reviews:
            r["detail"] += " AI review is switched off or not needed; the rule-based analysis runs without it."
        return r

    def _m06(self, now: datetime) -> dict[str, Any]:
        from aurum.risk.db_models import RiskAssessment as A, RiskLock as K
        since = now - timedelta(hours=24)
        with session_scope(self.engine) as s:
            last = utc(s.execute(select(func.max(A.created_at))).scalar())
            by = dict(s.execute(select(A.decision, func.count()).where(A.created_at >= since).group_by(A.decision)).all())
            locks = s.execute(select(func.count()).select_from(K).where(K.status == "active")).scalar_one()
        total = sum(by.values())
        errors = int(by.get("ERROR", 0))
        facts = (f"Last assessment {_ago(last, now)}; 24 h: {total} assessed (PASS {by.get('PASS', 0)}, REVIEW "
                 f"{by.get('REVIEW', 0)}, BLOCK {by.get('BLOCK', 0)}, ERROR {errors}); {locks} active trading lock(s).")
        extra = {"assessments_24h": total, "by_decision": {k: int(v) for k, v in by.items()}, "active_locks": int(locks),
                 "rejection_rate": round(by.get("BLOCK", 0) / total, 4) if total else None}
        if last is None:
            return result("module_06", UNKNOWN, "No risk assessment stored yet.", None, **extra)
        if total and errors / total > 0.2:
            return result("module_06", DEGRADED, "Over a fifth of assessments ended in ERROR. " + facts, last, **extra)
        return result("module_06", HEALTHY, facts, last, **extra)

    def _m07(self, now: datetime) -> dict[str, Any]:
        from aurum.approvals.db_models import ApprovalRequest as A, NotificationDelivery as N
        since = now - timedelta(hours=24)
        with session_scope(self.engine) as s:
            pending = s.execute(select(func.count()).select_from(A).where(A.status.in_(("PENDING", "UNDER_REVIEW")))).scalar_one()
            overdue = s.execute(select(func.count()).select_from(A).where(A.status.in_(("PENDING", "UNDER_REVIEW")),
                                                                          A.expires_at < now - timedelta(minutes=10))).scalar_one()
            by = dict(s.execute(select(A.status, func.count()).where(A.created_at >= since).group_by(A.status)).all())
            last = utc(s.execute(select(func.max(A.created_at))).scalar())
            failed = s.execute(select(func.count()).select_from(N).where(N.status.in_(("failed", "dead")),
                                                                         N.created_at >= since)).scalar_one()
            decided = s.execute(select(A.created_at, A.decided_at).where(A.decided_at.is_not(None), A.decided_at >= since)).all()
        mins = [(utc(d) - utc(c)).total_seconds() / 60 for c, d in decided]   # type: ignore[operator]
        facts = (f"{pending} waiting for a person ({overdue} past expiry and not yet expired); 24 h: "
                 f"{sum(by.values())} requests; {failed} notification(s) failed.")
        extra = {"pending": int(pending), "overdue": int(overdue), "by_status_24h": counts({k: int(v) for k, v in by.items()}, "status"),
                 "failed_notifications_24h": int(failed), "median_decision_minutes": percentile(mins, 50)}
        if overdue:
            return result("module_07", DEGRADED, "Expiry is not running: requests past their expiry are still open. " + facts,
                          last, **extra)
        if failed:
            return result("module_07", DEGRADED, facts, last, **extra)
        return result("module_07", HEALTHY, facts, last or now, **extra)

    def _m08(self, now: datetime) -> dict[str, Any]:
        from aurum.orchestration.db_models import OrchDeadLetter as DL, OrchExecution as E
        since = now - timedelta(hours=24)
        with session_scope(self.engine) as s:
            by = dict(s.execute(select(E.status, func.count()).where(E.created_at >= since).group_by(E.status)).all())
            dead = s.execute(select(func.count()).select_from(DL).where(DL.recovery_status == "open")).scalar_one()
            last_ok = utc(s.execute(select(func.max(E.finished_at)).where(E.status == "SUCCEEDED")).scalar())
        total = sum(by.values())
        failed = sum(int(v) for k, v in by.items() if k in ("FAILED", "TIMED_OUT", "DEAD_LETTERED"))
        facts = f"24 h: {total} workflow execution(s), {failed} failed; {dead} open dead letter(s); last success {_ago(last_ok, now)}."
        extra = {"executions_24h": total, "failed_24h": failed, "dead_letters_open": int(dead),
                 "by_status_24h": counts({k: int(v) for k, v in by.items()}, "status")}
        if total == 0 and last_ok is None:
            return result("module_08", UNKNOWN, "No workflow execution recorded yet.", None, **extra)
        if total and failed / total > 0.5:
            return result("module_08", UNAVAILABLE, "Most workflow executions failed in 24 h. " + facts, last_ok, **extra)
        if failed or dead:
            return result("module_08", DEGRADED, facts, last_ok, **extra)
        return result("module_08", HEALTHY, facts, last_ok, **extra)

    def _n8n(self, now: datetime) -> dict[str, Any]:
        i = self._integrations().get("n8n")
        if i is None or i["status"] == "UNKNOWN":
            return result("n8n", UNKNOWN, "Module 08 has not checked n8n yet.", None)
        st = {"HEALTHY": HEALTHY, "DEGRADED": DEGRADED, "UNAVAILABLE": UNAVAILABLE}.get(i["status"], UNKNOWN)
        stale = i["last_checked_at"] is not None and (now - i["last_checked_at"]) > timedelta(hours=2)
        detail = f"Module 08 check {_ago(i['last_checked_at'], now)}: {i['detail'] or i['status']}."
        if stale and st == HEALTHY:
            st, detail = DEGRADED, detail + " The check itself is over two hours old."
        return result("n8n", st, detail, i["last_healthy_at"], latency_ms=i["latency_ms"])

    def _m09(self, now: datetime) -> dict[str, Any]:
        from aurum.execution import states as ST
        from aurum.execution.db_models import ExecutionAttempt as XA, ExecutionDiscrepancy as D, ExecutionRequest as X
        mode = getattr(self.settings, "execution_mode", "off")
        since = now - timedelta(hours=24)
        with session_scope(self.engine) as s:
            unresolved = s.execute(select(func.count()).select_from(X).where(X.status.in_(ST.IN_FLIGHT))).scalar_one()
            resting = s.execute(select(func.count()).select_from(X).where(X.status == ST.PLACED)).scalar_one()
            disc = dict(s.execute(select(D.severity, func.count()).where(D.resolved.is_(False)).group_by(D.severity)).all())
            att = dict(s.execute(select(XA.outcome, func.count()).where(XA.started_at >= since).group_by(XA.outcome)).all())
            last = utc(s.execute(select(func.max(XA.started_at))).scalar())
        facts = (f"Mode {mode}; {resting} resting limit order(s); {unresolved} request(s) with an unresolved outcome; "
                 f"{sum(disc.values())} open discrepancy(ies); 24 h broker calls: "
                 + (", ".join(f"{k} {v}" for k, v in att.items()) or "none") + ".")
        extra = {"mode": mode, "unresolved": int(unresolved), "resting_orders": int(resting),
                 "open_discrepancies": {k: int(v) for k, v in disc.items()}, "attempts_24h": {k: int(v) for k, v in att.items()},
                 "last_broker_call_at": last}
        if unresolved or disc.get("critical"):
            return result("module_09", DEGRADED, "Needs a person: unresolved outcome or critical discrepancy. " + facts, last, **extra)
        if mode == "off":
            return result("module_09", MAINTENANCE, "Execution is switched off (EXECUTION_MODE=off). " + facts, last, **extra)
        if att.get("rejected") and not any(att.get(k) for k in ("placed", "done", "partial")):
            return result("module_09", DEGRADED, "Every broker call in 24 h was refused. " + facts, last, **extra)
        return result("module_09", HEALTHY, facts, last or now, **extra)

    def _learning(self, now: datetime) -> dict[str, Any]:
        """The Trade Learning Agent: is the worker still feeding it, and where is it in its cycle. It learns only from
        closed trades, so few trades is not a fault: it reports what it is waiting for."""
        from aurum.learning.runner import LINEAGE_ID, progress
        from aurum.learning.store import DbLineageStore
        if not getattr(self.settings, "learning_enabled", True):
            return result("learning", MAINTENANCE, "Switched off (LEARNING_ENABLED=false).")
        store = DbLineageStore(self.engine)
        if not store.ready():
            return result("learning", UNKNOWN, "Its table is missing: apply migration 0021_learning_lineage.")
        lin = store.load(LINEAGE_ID)
        checked = utc(store.checked_at(LINEAGE_ID))
        interval = int(getattr(self.settings, "learning_interval_seconds", 300))
        if lin is None:
            return result("learning", UNKNOWN, progress(None)["message"])
        p = progress(lin)
        extra = {"stage": p["stage"], "trades_observed": lin.trades_observed, "lineage_status": lin.status,
                 "generations": len(lin.agents), "checked_at": checked}
        facts = f"{p['message']} Last pass {_ago(checked, now)}; {lin.trades_observed} closed trade(s) observed."
        if checked is None or (now - checked) > timedelta(seconds=max(interval * 3, 900)):
            return result("learning", UNAVAILABLE, "The worker has stopped feeding it new trades. " + facts, checked, **extra)
        if lin.status == "terminated":
            return result("learning", DEGRADED, facts, checked, **extra)
        return result("learning", HEALTHY, facts, checked, **extra)

    # ------------------------------------------------------------------------------------------------ workflows
    def workflows(self, since: datetime | None = None, workflow_id: str | None = None) -> dict[str, Any]:
        """Per-workflow execution statistics from Module 08's own execution records (orch_executions)."""
        from aurum.orchestration.db_models import OrchExecution as E, OrchWorkflow as W
        now = utc(self.now())
        since = since or now - timedelta(days=7)
        with session_scope(self.engine) as s:
            wq = select(W)
            if workflow_id:
                wq = wq.where(W.workflow_id == workflow_id)
            wfs = s.execute(wq.order_by(W.workflow_id)).scalars().all()
            rows = s.execute(select(E.workflow_id, E.status, E.retry_count, E.started_at, E.finished_at, E.error_category,
                                    E.error_message, E.symbol).where(E.created_at >= since)).all()
            s.expunge_all()
        items = []
        for w in wfs:
            mine = [r for r in rows if r[0] == w.workflow_id]
            ok = [r for r in mine if r[1] == "SUCCEEDED"]
            bad = [r for r in mine if r[1] in ("FAILED", "TIMED_OUT", "DEAD_LETTERED")]
            dur = [(utc(r[4]) - utc(r[3])).total_seconds() for r in mine if r[3] and r[4]]   # type: ignore[operator]
            errors: dict[str, int] = {}
            for r in bad:
                k = (r[5] or "error") + (f": {r[6][:80]}" if r[6] else "")
                errors[k] = errors.get(k, 0) + 1
            items.append({"workflow_id": w.workflow_id, "name": w.name, "state": w.state, "health": w.health_status,
                          "health_detail": w.health_detail, "core": w.workflow_id in WF08_CORE, "placeholder": w.placeholder,
                          "executions": len(mine), "succeeded": len(ok), "failed": len(bad),
                          "running": sum(1 for r in mine if r[1] in ("QUEUED", "DISPATCHED", "RUNNING", "WAITING_CALLBACK", "RETRY_PENDING")),
                          "failure_rate": round(len(bad) / len(mine), 4) if mine else None,
                          "retries": sum(r[2] or 0 for r in mine),
                          "average_duration_seconds": round(sum(dur) / len(dur), 2) if dur else None,
                          "p95_duration_seconds": round(percentile(dur, 95), 2) if len(dur) >= 20 else None,  # type: ignore[arg-type]
                          "last_success_at": max((utc(r[4]) for r in ok if r[4]), default=None),
                          "last_execution_at": utc(w.last_execution_at),
                          "errors": sorted(({"error": k, "count": v} for k, v in errors.items()), key=lambda e: -e["count"])[:5]})
        return {"since": since, "items": items}

    # ------------------------------------------------------------------------------------------------ events
    def events(self, since: datetime | None = None) -> dict[str, Any]:
        """Event store observability from Module 08's records: volume, delivery status, retries, dead letters, age."""
        from aurum.orchestration.db_models import OrchDeadLetter as DL, OrchDelivery as D, OrchEvent as EV, OrchInbox as IN
        now = utc(self.now())
        since = since or now - timedelta(days=7)
        with session_scope(self.engine) as s:
            by_type = s.execute(select(EV.event_type, EV.status, func.count()).where(EV.published_at >= since)
                                .group_by(EV.event_type, EV.status)).all()
            lag = s.execute(select(EV.occurred_at, EV.published_at).where(EV.published_at >= since)
                            .order_by(EV.published_at.desc()).limit(2000)).all()
            deliveries = dict(s.execute(select(D.status, func.count()).group_by(D.status)).all())
            retried = s.execute(select(func.count()).select_from(D).where(D.attempts > 1)).scalar_one()
            oldest_pending = utc(s.execute(select(func.min(D.created_at)).where(D.status == "pending")).scalar())
            dead = dict(s.execute(select(DL.recovery_status, func.count()).group_by(DL.recovery_status)).all())
            try:
                duplicates = int(s.execute(select(func.coalesce(func.sum(IN.duplicates), 0))).scalar_one())
            except Exception:  # noqa: BLE001
                duplicates = None
        types: dict[str, dict[str, int]] = {}
        for t, st, n in by_type:
            types.setdefault(t, {})[st] = int(n)
        lags = [(utc(p) - utc(o)).total_seconds() for o, p in lag if o and p]   # type: ignore[operator]
        return {"since": since, "total": sum(sum(v.values()) for v in types.values()),
                "by_type": [{"event_type": k, "total": sum(v.values()), **v} for k, v in sorted(types.items())],
                "deliveries": {k: int(v) for k, v in deliveries.items()}, "retried_deliveries": int(retried),
                "dead_letters": {k: int(v) for k, v in dead.items()}, "duplicates_rejected": duplicates,
                "oldest_pending_delivery_at": oldest_pending,
                "publish_lag_seconds": {"median": percentile(lags, 50), "p95": percentile(lags, 95) if len(lags) >= 20 else None,
                                        "samples": len(lags)}}

    # ------------------------------------------------------------------------------------------------ errors and logs
    def errors(self, since: datetime | None = None, module: str | None = None, severity: str | None = None,
               search: str | None = None, correlation_id: str | None = None, limit: int = 200) -> dict[str, Any]:
        """Failures already recorded by the modules, indexed in one place (Module 10 keeps no copy of any log):
        workflow execution failures and dead letters (Module 08), broker refusals and discrepancies (Module 09), failed
        notifications (Module 07), failed data collection (Module 01), failed COT ingestion (Module 02). Grouped by message
        so a repeating failure shows once with its count."""
        now = utc(self.now())
        since = since or now - timedelta(days=7)
        rows: list[dict[str, Any]] = []
        add = rows.append

        def safe(fn: Callable[[], None]) -> None:
            try:
                fn()
            except Exception:  # noqa: BLE001 - that module's tables are missing
                pass

        def m08() -> None:
            from aurum.orchestration.db_models import OrchDeadLetter as DL, OrchExecution as E
            with session_scope(self.engine) as s:
                for e in s.execute(select(E).where(E.status.in_(("FAILED", "TIMED_OUT", "DEAD_LETTERED")),
                                                   E.created_at >= since).limit(1000)).scalars():
                    add({"at": utc(e.finished_at or e.status_changed_at), "module": "module_08", "service": e.workflow_id,
                         "severity": "ERROR", "code": e.error_category or e.status, "message": (e.error_message or e.status)[:300],
                         "correlation_id": e.correlation_id, "ref": f"execution {e.execution_id}"})
                for d in s.execute(select(DL).where(DL.failed_at >= since).limit(500)).scalars():
                    add({"at": utc(d.failed_at), "module": "module_08", "service": d.workflow_id or "event delivery",
                         "severity": "CRITICAL" if d.recovery_status == "open" else "WARNING", "code": d.error_category,
                         "message": d.reason[:300], "correlation_id": d.correlation_id, "ref": f"dead letter {d.id}"})

        def m09() -> None:
            from aurum.execution.db_models import ExecutionAttempt as XA, ExecutionDiscrepancy as D, ExecutionRequest as X
            with session_scope(self.engine) as s:
                for a, x in s.execute(select(XA, X).join(X, X.execution_request_id == XA.execution_request_id).where(
                        XA.outcome.in_(("rejected", "unknown")), XA.started_at >= since).limit(500)).all():
                    add({"at": utc(a.finished_at or a.started_at), "module": "module_09", "service": "broker",
                         "severity": "ERROR" if a.outcome == "rejected" else "CRITICAL", "code": a.outcome.upper(),
                         "message": (a.error or x.message or a.outcome)[:300], "correlation_id": x.correlation_id,
                         "ref": f"execution request {x.execution_request_id}"})
                for d in s.execute(select(D).where(D.last_seen_at >= since).limit(500)).scalars():
                    add({"at": utc(d.last_seen_at), "module": "module_09", "service": "reconciliation",
                         "severity": {"critical": "CRITICAL", "warning": "WARNING"}.get(d.severity, "INFO"), "code": d.kind,
                         "message": d.detail[:300], "correlation_id": None,
                         "ref": f"discrepancy {d.id}" + (" (resolved)" if d.resolved else "")})

        def m07() -> None:
            from aurum.approvals.db_models import NotificationDelivery as N
            with session_scope(self.engine) as s:
                for n in s.execute(select(N).where(N.status.in_(("failed", "dead")), N.created_at >= since).limit(300)).scalars():
                    add({"at": utc(n.created_at), "module": "module_07", "service": f"notification {n.channel}",
                         "severity": "WARNING", "code": n.status.upper(), "message": (n.last_error or "delivery failed")[:300],
                         "correlation_id": None, "ref": f"notification {n.notification_id}"})

        def m01() -> None:
            from aurum.database.models import DataCollectionLog as L
            with session_scope(self.engine) as s:
                for r in s.execute(select(L).where(L.status == "failed", L.started_at >= since).limit(300)).scalars():
                    add({"at": utc(r.started_at), "module": "module_01", "service": f"collection {r.symbol or ''} {r.timeframe or ''}".strip(),
                         "severity": "ERROR", "code": (r.event or "run").upper(), "message": (r.message or "failed")[:300],
                         "correlation_id": None, "ref": f"collection log {r.id}"})

        def m02() -> None:
            from aurum.cot.models import CotIngestionLog as C
            with session_scope(self.engine) as s:
                for r in s.execute(select(C).where(C.status == "failed", C.started_at >= since).limit(100)).scalars():
                    add({"at": utc(r.started_at), "module": "module_02", "service": f"COT {r.job_type}", "severity": "ERROR",
                         "code": "INGESTION_FAILED", "message": (r.error_message or "failed")[:300], "correlation_id": None,
                         "ref": f"job {r.job_id}"})

        for fn in (m08, m09, m07, m01, m02):
            safe(fn)
        if module:
            rows = [r for r in rows if r["module"] == module]
        if severity:
            rows = [r for r in rows if r["severity"] == severity.upper()]
        if correlation_id:
            rows = [r for r in rows if r["correlation_id"] == correlation_id]
        if search:
            q = search.lower()
            rows = [r for r in rows if q in (r["message"] or "").lower() or q in (r["code"] or "").lower()]
        rows.sort(key=lambda r: r["at"] or since, reverse=True)
        groups: dict[tuple[str, str, str], dict[str, Any]] = {}
        for r in rows:
            k = (r["module"], r["code"] or "", (r["message"] or "")[:120])
            g = groups.setdefault(k, {"module": r["module"], "code": r["code"], "message": r["message"], "severity": r["severity"],
                                      "count": 0, "first_at": r["at"], "last_at": r["at"]})
            g["count"] += 1
            g["first_at"] = min(g["first_at"], r["at"]) if r["at"] and g["first_at"] else g["first_at"] or r["at"]
        by_day: dict[str, int] = {}
        for r in rows:
            if r["at"]:
                d = r["at"].date().isoformat()
                by_day[d] = by_day.get(d, 0) + 1
        return {"since": since, "total": len(rows), "items": rows[:limit],
                "groups": sorted(groups.values(), key=lambda g: -g["count"])[:50],
                "repeated": [g for g in groups.values() if g["count"] >= 3],
                "trend": [{"day": k, "errors": v} for k, v in sorted(by_day.items())]}

    # ------------------------------------------------------------------------------------------------ reliability
    def reliability(self, days: int = 30) -> dict[str, Any]:
        """Availability per component over the period, from Module 10's own health history (monitoring_health_records):
        the share of observed time spent HEALTHY or MAINTENANCE. Time before the first record is not counted."""
        from aurum.monitoring.db_models import MonitoringHealthRecord as H
        now = utc(self.now())
        since = now - timedelta(days=days)
        targets = SLO_TARGETS
        with session_scope(self.engine) as s:
            rows = s.execute(select(H.component, H.status, H.checked_at).where(H.checked_at >= since)
                             .order_by(H.component, H.checked_at)).all()
        per: dict[str, list[tuple[str, datetime]]] = {}
        for c, st, at in rows:
            per.setdefault(c, []).append((st, utc(at)))                    # type: ignore[arg-type]
        items = []
        for cid, name, _ in COMPONENTS:
            seq = per.get(cid, [])
            if not seq:
                items.append({"component": cid, "name": name, "observed_hours": 0.0, "availability_pct": None,
                              "target_pct": targets.get(cid), "meets_target": None, "outages": 0,
                              "longest_outage_hours": 0.0, "error_budget_used_pct": None})
                continue
            up = total = 0.0
            outages, longest = 0, 0.0
            for (st, at), nxt in zip(seq, [*seq[1:], (None, now)]):
                span = (nxt[1] - at).total_seconds()
                total += span
                if st in (HEALTHY, MAINTENANCE):
                    up += span
                elif st == UNAVAILABLE:
                    longest = max(longest, span)
            for prev, cur in zip(seq, seq[1:]):
                if cur[0] == UNAVAILABLE and prev[0] != UNAVAILABLE:
                    outages += 1
            outages += 1 if seq[0][0] == UNAVAILABLE else 0
            avail = up / total * 100 if total >= MIN_OBSERVED_SECONDS else None   # under an hour says nothing
            target = targets.get(cid)
            budget = (100 - avail) / (100 - target) * 100 if avail is not None and target and target < 100 else None
            items.append({"component": cid, "name": name, "observed_hours": round(total / 3600, 1),
                          "availability_pct": round(avail, 3) if avail is not None else None, "target_pct": target,
                          "meets_target": avail >= target if avail is not None and target else None,
                          "outages": outages, "longest_outage_hours": round(longest / 3600, 2),
                          "error_budget_used_pct": round(budget, 1) if budget is not None else None})
        return {"since": since, "days": days, "items": items,
                "note": "Availability counts only time observed by Module 10's health records (written by the monitoring "
                        "worker step); it is N/A until a component has been observed for an hour. Targets are working objectives for a demo deployment, not promises."}


MIN_OBSERVED_SECONDS = 3600
# Working objectives for a single-person demo deployment on a hosted free tier (see docs/MODULE_10_MONITORING.md).
SLO_TARGETS = {"database": 99.5, "module_01": 95.0, "module_02": 95.0, "module_03": 95.0, "module_04": 95.0,
               "module_05": 95.0, "module_06": 99.0, "module_07": 99.0, "module_08": 95.0, "n8n": 95.0, "module_09": 99.0}
