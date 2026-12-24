"""Module 10 - Intelligence & Observability Centre API. See docs/MODULE_10_MONITORING.md.

Read-only towards trading: no endpoint here places, changes or closes an order, approves a trade or changes a risk
setting. The only writes are Module 10's own records (alert actions, incidents, reports), by signed-in people.

Trading performance (Engine A), all ``approvals:view``; common filters ``since, until, environment
(BACKTEST|SIMULATION|DEMO|LIVE, default DEMO), account (login | all), instrument, direction, strategy, setup, timeframe,
session, grade, model, origin (aurum|external), backtestRun``:
GET  /analytics/overview | /analytics/performance | /analytics/equity-curve | /analytics/drawdown | /analytics/returns
GET  /analytics/trade-statistics | /analytics/r-multiples | /analytics/trades?limit=&offset=
GET  /analytics/attribution?by=instrument|timeframe|session|strategy|setup|direction|grade|model|market_condition|weekday|
     entry_hour|exit_hour|origin|account   (and the shortcuts /analytics/by-instrument, /by-session, /by-strategy, ...)
GET  /analytics/comparison                  the selection in every environment, in R
GET  /analytics/ai/overview                 trade idea funnel, conversion, AI review quality, grade and model results
GET  /analytics/execution/overview          Module 09 execution quality (?since=&until=&instrument=)
GET  /analytics/portfolio | /analytics/accounts | /analytics/open-positions

Platform operations (Engine B):
GET  /monitoring/health                     Module 10's own health (Module 08 registry; services allowed)
GET  /monitoring/overview | /monitoring/modules | /monitoring/health-history?hours=&component=
GET  /monitoring/workflows?since=&workflowId= | /monitoring/workflows/{id} | /monitoring/events?since=
GET  /monitoring/errors?since=&module=&severity=&search=&correlationId=   (orchestration:view)
GET  /monitoring/reliability?days=
GET  /monitoring/alerts?status=&category=&severity= | /monitoring/alerts/{id}
POST /monitoring/alerts/{id}/acknowledge | /assign {to} | /suppress {minutes} | /resolve {note}   (monitoring:respond)
GET  /monitoring/incidents?status= | /monitoring/incidents/{id}
POST /monitoring/incidents {title, category, severity, modules?, summary?, alertIds?}             (monitoring:respond)
POST /monitoring/incidents/{id} {status?, note?, owner?, rootCause?, resolutionNotes?}           (monitoring:respond)
POST /monitoring/run                        one monitoring pass now (orchestration:operate)

Reports:
GET  /reports?kind= | /reports/{id} | /reports/{id}/download?format=csv
POST /reports/generate {kind, since?, until?, environment?, account?}                            (monitoring:respond)
"""
from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from aurum.api.app import AppState, camelize
from aurum.api.routes.risk import snake
from aurum.api.security import require
from aurum.auth import roles as perm
from aurum.auth.service import Principal
from aurum.monitoring.alerts import MonitoringError
from aurum.monitoring.analytics import AnalyticsError, Filters
from aurum.monitoring.service import MonitoringService


def service_getter(state: AppState, service: Any = None) -> Callable[[], MonitoringService]:
    holder: dict[str, Any] = {"svc": service}

    def svc() -> MonitoringService:
        if holder["svc"] is None:
            holder["svc"] = MonitoringService(state.engine, state.settings)
        return holder["svc"]
    return svc


def _run(response: Response, fn: Callable[[], Any]) -> Any:
    cid = str(uuid.uuid4())
    response.headers["X-Correlation-ID"] = cid
    response.headers["Cache-Control"] = "no-store"
    try:
        return camelize(fn())
    except (MonitoringError, AnalyticsError) as exc:
        return JSONResponse(status_code=exc.status, headers={"X-Correlation-ID": cid}, content=camelize(
            {"error": {"code": exc.code, "message": exc.message, "correlation_id": cid}, "detail": exc.message}))


def _scoped(who: Principal, account: str | None) -> str | None:
    """A person limited to some accounts sees only those: 'all' and other logins are refused."""
    if who.account_scope is None:
        return account
    if account in (None, ""):
        if not who.account_scope:
            raise AnalyticsError("ACCOUNT_FORBIDDEN", "Your user is not allowed any trading account.", 403)
        return who.account_scope[0]
    if account == "all" or account not in who.account_scope:
        raise AnalyticsError("ACCOUNT_FORBIDDEN", "Your user may not view that account.", 403)
    return account


def build_routers(state: AppState, svc: Callable[[], MonitoringService]) -> tuple[APIRouter, APIRouter, APIRouter]:
    analytics, monitoring, reports = APIRouter(), APIRouter(), APIRouter()
    View = Depends(require(perm.VIEW))
    OpsView = Depends(require(perm.ORCH_VIEW))
    Respond = Depends(require(perm.MONITORING_RESPOND, human=True))
    Operate = Depends(require(perm.ORCH_OPERATE, human=True))

    def filters(since: datetime | None = None, until: datetime | None = None, environment: str = "DEMO",
                account: str | None = None, instrument: str | None = None, direction: str | None = None,
                strategy: str | None = None, setup: str | None = None, timeframe: str | None = None,
                session: str | None = None, grade: str | None = None, model: str | None = None,
                origin: str | None = None, backtest_run: str | None = Query(None, alias="backtestRun")) -> dict[str, Any]:
        return dict(since=since, until=until, environment=environment, account=account, instrument=instrument,
                    direction=direction, strategy=strategy, setup=setup, timeframe=timeframe, session=session, grade=grade,
                    model=model, origin=origin, backtest_run=backtest_run)
    F = Depends(filters)

    def mk(who: Principal, f: dict[str, Any]) -> Filters:
        return Filters(**{**f, "account": _scoped(who, f["account"])})

    # ---------------------------------------------------------------------------------------------- Engine A
    @analytics.get("/overview")
    def overview(response: Response, who: Principal = View, f: dict = F) -> Any:
        return _run(response, lambda: svc().analytics.overview(mk(who, f)))

    @analytics.get("/performance")
    def performance(response: Response, who: Principal = View, f: dict = F) -> Any:
        return _run(response, lambda: svc().analytics.performance(mk(who, f)))

    def _perf_part(keys: tuple[str, ...]) -> Callable[..., Any]:
        def handler(response: Response, who: Principal = View, f: dict = F) -> Any:
            def go() -> dict[str, Any]:
                p = svc().analytics.performance(mk(who, f))
                return {"environment": p["environment"], "account": p["account"], "filters": p["filters"],
                        **{k: p.get(k) for k in keys}}
            return _run(response, go)
        return handler

    analytics.add_api_route("/equity-curve", _perf_part(("equity", "realised_curve")), methods=["GET"])
    analytics.add_api_route("/drawdown", _perf_part(("equity",)), methods=["GET"])
    analytics.add_api_route("/returns", _perf_part(("equity", "monthly", "weekly", "daily")), methods=["GET"])
    analytics.add_api_route("/trade-statistics", _perf_part(("statistics", "win_loss", "durations", "data_quality")),
                            methods=["GET"])
    analytics.add_api_route("/r-multiples", _perf_part(("cumulative_r", "r_distribution", "statistics")), methods=["GET"])

    @analytics.get("/trades")
    def trades(response: Response, who: Principal = View, f: dict = F, limit: int = Query(100, ge=1, le=500),
               offset: int = Query(0, ge=0)) -> Any:
        return _run(response, lambda: svc().analytics.trade_list(mk(who, f), limit, offset))

    @analytics.get("/attribution")
    def attribution(response: Response, by: str = Query(...), who: Principal = View, f: dict = F) -> Any:
        return _run(response, lambda: svc().analytics.attribution(mk(who, f), by))

    def _by(dim: str) -> Callable[..., Any]:
        def handler(response: Response, who: Principal = View, f: dict = F) -> Any:
            return _run(response, lambda: svc().analytics.attribution(mk(who, f), dim))
        return handler

    for dim in ("instrument", "timeframe", "session", "strategy", "setup", "model", "market_condition", "grade", "direction"):
        analytics.add_api_route(f"/by-{dim.replace('_', '-')}", _by(dim), methods=["GET"])

    @analytics.get("/comparison")
    def comparison(response: Response, who: Principal = View, f: dict = F) -> Any:
        return _run(response, lambda: svc().analytics.comparison(mk(who, f)))

    @analytics.get("/ai/overview")
    def ai(response: Response, who: Principal = View, f: dict = F) -> Any:
        return _run(response, lambda: svc().analytics.ai(mk(who, f)))

    @analytics.get("/execution/overview")
    def execution(response: Response, who: Principal = View, since: datetime | None = None, until: datetime | None = None,
                  instrument: str | None = None) -> Any:
        return _run(response, lambda: svc().execution.overview(since, until, instrument))

    def _logins(who: Principal) -> set[str] | None:
        return None if who.account_scope is None else set(who.account_scope)

    @analytics.get("/portfolio")
    def portfolio(response: Response, who: Principal = View) -> Any:
        return _run(response, lambda: svc().analytics.portfolio(_logins(who)))

    @analytics.get("/accounts")
    def accounts(response: Response, who: Principal = View) -> Any:
        return _run(response, lambda: {"items": svc().analytics.portfolio(_logins(who))["accounts"]})

    @analytics.get("/open-positions")
    def open_positions(response: Response, who: Principal = View) -> Any:
        return _run(response, lambda: {"items": svc().analytics.portfolio(_logins(who))["open_positions"]})

    # ---------------------------------------------------------------------------------------------- Engine B
    @monitoring.get("/health")
    def health(response: Response, who: Principal = View) -> Any:
        return _run(response, lambda: svc().health())

    @monitoring.get("/overview")
    def mon_overview(response: Response, who: Principal = View) -> Any:
        return _run(response, lambda: svc().monitoring_overview())

    @monitoring.get("/modules")
    def modules(response: Response, who: Principal = View) -> Any:
        return _run(response, lambda: svc().ops.modules())

    @monitoring.get("/health-history")
    def history(response: Response, who: Principal = View, hours: int = Query(48, ge=1, le=720),
                component: str | None = None) -> Any:
        return _run(response, lambda: {"items": svc().health_history(hours, component)})

    @monitoring.get("/workflows")
    def workflows(response: Response, who: Principal = View, since: datetime | None = None,
                  workflow_id: str | None = Query(None, alias="workflowId")) -> Any:
        return _run(response, lambda: svc().ops.workflows(since, workflow_id))

    @monitoring.get("/workflows/{workflow_id}")
    def workflow(workflow_id: str, response: Response, who: Principal = View, since: datetime | None = None) -> Any:
        def go() -> Any:
            items = svc().ops.workflows(since, workflow_id)["items"]
            if not items:
                raise MonitoringError("WORKFLOW_NOT_FOUND", f"No workflow {workflow_id}.", 404)
            return items[0]
        return _run(response, go)

    @monitoring.get("/events")
    def events(response: Response, who: Principal = OpsView, since: datetime | None = None) -> Any:
        return _run(response, lambda: svc().ops.events(since))

    @monitoring.get("/errors")
    def errors(response: Response, who: Principal = OpsView, since: datetime | None = None, module: str | None = None,
               severity: str | None = None, search: str | None = Query(None, max_length=120),
               correlation_id: str | None = Query(None, alias="correlationId"),
               limit: int = Query(200, ge=1, le=1000)) -> Any:
        return _run(response, lambda: svc().ops.errors(since, module, severity, search, correlation_id, limit))

    @monitoring.get("/reliability")
    def reliability(response: Response, who: Principal = View, days: int = Query(30, ge=1, le=90)) -> Any:
        return _run(response, lambda: svc().ops.reliability(days))

    @monitoring.get("/alerts")
    def alerts(response: Response, who: Principal = View, status: list[str] | None = Query(None),
               category: str | None = None, severity: str | None = None, since: datetime | None = None,
               limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)) -> Any:
        return _run(response, lambda: svc().alerts.alerts(status, category, severity, since, limit, offset))

    @monitoring.get("/alerts/{alert_id}")
    def alert(alert_id: int, response: Response, who: Principal = View) -> Any:
        return _run(response, lambda: svc().alerts.alert(alert_id))

    @monitoring.post("/alerts/{alert_id}/acknowledge")
    def ack(alert_id: int, response: Response, body: dict[str, Any] = Body(default={}), who: Principal = Respond) -> Any:
        return _run(response, lambda: svc().alerts.acknowledge(alert_id, who.username, (body or {}).get("note")))

    @monitoring.post("/alerts/{alert_id}/assign")
    def assign(alert_id: int, response: Response, body: dict[str, Any] = Body(...), who: Principal = Respond) -> Any:
        return _run(response, lambda: svc().alerts.assign(alert_id, who.username, str(body.get("to") or who.username),
                                                          body.get("note")))

    @monitoring.post("/alerts/{alert_id}/suppress")
    def suppress(alert_id: int, response: Response, body: dict[str, Any] = Body(...), who: Principal = Respond) -> Any:
        return _run(response, lambda: svc().alerts.suppress(alert_id, who.username, int(body.get("minutes") or 60),
                                                            body.get("note")))

    @monitoring.post("/alerts/{alert_id}/resolve")
    def resolve(alert_id: int, response: Response, body: dict[str, Any] = Body(...), who: Principal = Respond) -> Any:
        return _run(response, lambda: svc().alerts.resolve(alert_id, who.username, str(body.get("note") or "")))

    @monitoring.get("/incidents")
    def incidents(response: Response, who: Principal = View, status: list[str] | None = Query(None)) -> Any:
        return _run(response, lambda: svc().alerts.incidents(status))

    @monitoring.post("/incidents")
    def create_incident(response: Response, body: dict[str, Any] = Body(...), who: Principal = Respond) -> Any:
        return _run(response, lambda: svc().alerts.create_incident(who.username, snake(body)))

    @monitoring.get("/incidents/{incident_id}")
    def incident(incident_id: str, response: Response, who: Principal = View) -> Any:
        return _run(response, lambda: svc().alerts.incident(incident_id))

    @monitoring.post("/incidents/{incident_id}")
    def update_incident(incident_id: str, response: Response, body: dict[str, Any] = Body(...),
                        who: Principal = Respond) -> Any:
        return _run(response, lambda: svc().alerts.update_incident(incident_id, who.username, snake(body)))

    @monitoring.post("/run")
    def run_now(response: Response, who: Principal = Operate) -> Any:
        return _run(response, lambda: svc().run_once())

    # ---------------------------------------------------------------------------------------------- reports
    @reports.get("")
    def list_reports(response: Response, who: Principal = View, kind: str | None = None,
                     limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> Any:
        return _run(response, lambda: svc().reports.list(limit, offset, kind))

    @reports.post("/generate")
    def generate(response: Response, body: dict[str, Any] = Body(...), who: Principal = Respond) -> Any:
        def go() -> Any:
            b = snake(body)
            b["account"] = _scoped(who, b.get("account"))
            return svc().reports.generate(who.username, b)
        return _run(response, go)

    @reports.get("/{report_id}")
    def get_report(report_id: str, response: Response, who: Principal = View) -> Any:
        return _run(response, lambda: svc().reports.get(report_id))

    @reports.get("/{report_id}/download")
    def download(report_id: str, response: Response, who: Principal = View, format: str = "csv") -> Any:  # noqa: A002
        if format != "csv":
            return JSONResponse(status_code=400, content={"error": {"code": "UNSUPPORTED_FORMAT",
                                                                    "message": "Only format=csv is available."},
                                                          "detail": "Only format=csv is available."})
        try:
            text = svc().reports.csv(report_id)
        except MonitoringError as exc:
            return JSONResponse(status_code=exc.status, content={"error": {"code": exc.code, "message": exc.message},
                                                                 "detail": exc.message})
        return PlainTextResponse(text, media_type="text/csv", headers={
            "Content-Disposition": f'attachment; filename="aurum-report-{report_id[:8]}.csv"', "Cache-Control": "no-store"})

    return analytics, monitoring, reports
