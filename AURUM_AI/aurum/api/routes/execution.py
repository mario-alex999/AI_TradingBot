"""Module 09 - trade execution API (DEMO accounts only). See docs/MODULE_09_EXECUTION.md.

There is deliberately no endpoint that places an order. Orders (limit orders at the approved entry) come only from
Module 07's execution hand-offs, processed by the worker step ``execution`` after every check. People can watch, stop,
cancel a resting order and settle; nobody can submit through here.

GET  /execution/health                         status for Module 08's registry (approvals:view)
GET  /execution/overview                       health, protection, statistics and the live account in one call
GET  /execution/account                        live account, open positions and pending orders (read-only broker calls)
GET  /execution/requests                       ?status=&symbol=&kind=&since=&until=&limit=&offset=
GET  /execution/requests/{id}                  one request with its state history and broker attempt
POST /execution/requests/{id}/resolve          settle an unknown outcome after checking the account (execution:resolve)
POST /execution/requests/{id}/cancel           {reason} cancel a resting limit order or a request not yet sent
                                               (execution:protect; only ever reduces exposure)
GET  /execution/discrepancies                  ?includeResolved=
POST /execution/discrepancies/{id}/resolve     (execution:resolve)
GET  /execution/protection
POST /execution/protection/kill-switch         {scope, target?, reason}  (execution:protect)
POST /execution/protection/kill-switch/{id}/reset  {reason}           (execution:protect)
GET  /execution/statistics                     ?since=
POST /execution/run                            one pass now, exactly as the worker runs it (orchestration:operate)

A person limited to some trading accounts (users.account_scope, e.g. two administrators with their own accounts) sees
only those accounts' requests, discrepancies and live account here, may act only on them, and may set or reset only an
``account`` kill switch for one of their own accounts (a global or symbol switch would stop the other person's trading).
"""
from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Response
from fastapi.responses import JSONResponse

from aurum.api.app import AppState, camelize
from aurum.api.routes.risk import snake
from aurum.api.security import require
from aurum.auth import roles as perm
from aurum.auth.service import Principal
from aurum.execution.service import ExecutionError, ExecutionService


def service_getter(state: AppState, service: Any = None, approvals: Callable[[], Any] | None = None
                   ) -> Callable[[], ExecutionService]:
    holder: dict[str, Any] = {"svc": service}

    def svc() -> ExecutionService:
        if holder["svc"] is None:
            holder["svc"] = ExecutionService(state.engine, state.settings, approvals=approvals)
        return holder["svc"]
    return svc


def build_router(state: AppState, svc: Callable[[], ExecutionService]) -> APIRouter:
    r = APIRouter()
    View = Depends(require(perm.VIEW))
    Protect = Depends(require(perm.EXECUTION_PROTECT, human=True))
    Resolve = Depends(require(perm.EXECUTION_RESOLVE, human=True))
    Operate = Depends(require(perm.ORCH_OPERATE, human=True))

    def scope_of(who: Principal) -> list[str] | None:
        return list(who.account_scope) if who.account_scope is not None else None

    def own_request(who: Principal, rid: str) -> None:
        if who.account_scope is None:
            return
        if not who.may_access_account(svc().request_detail(rid).get("account_login")):
            raise ExecutionError(404, "NOT_FOUND", "Execution request not found.")     # do not reveal other accounts

    def own_discrepancy(who: Principal, did: int) -> None:
        if who.account_scope is None:
            return
        from aurum.execution.db_models import ExecutionDiscrepancy
        with svc().read() as s:
            d = s.get(ExecutionDiscrepancy, int(did))
            login = d.account_login if d is not None else None
        if d is None or not who.may_access_account(login):
            raise ExecutionError(404, "NOT_FOUND", "Discrepancy not found.")

    def own_switch(who: Principal, scope: str | None, target: str | None) -> None:
        if who.account_scope is None:
            return
        if (scope or "global").lower() != "account" or not target or not who.may_access_account(target):
            raise ExecutionError(403, "ACCOUNT_FORBIDDEN", "You are limited to your own trading accounts, so you may only "
                                                           "set or reset an account kill switch for one of them.")

    def reset_target(who: Principal, pid: int) -> None:
        if who.account_scope is None:
            return
        p = next((x for x in svc().protection()["active"] if int(x["id"]) == int(pid)), None)
        if p is None:
            raise ExecutionError(404, "NOT_FOUND", "No active kill switch with that id.")
        own_switch(who, p.get("scope"), p.get("target"))

    def run(response: Response, fn: Callable[[], Any]) -> Any:
        cid = str(uuid.uuid4())
        response.headers["X-Correlation-ID"] = cid
        response.headers["Cache-Control"] = "no-store"
        try:
            return camelize(fn())
        except ExecutionError as exc:
            return JSONResponse(status_code=exc.status, headers={"X-Correlation-ID": cid}, content=camelize(
                {"error": {"code": exc.code, "message": exc.message, "details": exc.details, "correlation_id": cid},
                 "detail": exc.message}))

    @r.get("/health")
    def health(response: Response, who: Principal = View) -> Any:
        return run(response, lambda: svc().health())

    @r.get("/overview")
    def overview(response: Response, who: Principal = View) -> Any:
        s = svc()
        return run(response, lambda: {"health": s.health(), "protection": s.protection(), "statistics": s.statistics(),
                                      "account": s.account_overview(who)})

    @r.get("/account")
    def account(response: Response, who: Principal = View) -> Any:
        return run(response, lambda: svc().account_overview(who))

    @r.get("/requests")
    def requests(response: Response, who: Principal = View, status: list[str] | None = Query(None),
                 symbol: str | None = None, kind: str | None = None, since: datetime | None = None,
                 until: datetime | None = None, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)) -> Any:
        return run(response, lambda: svc().requests(status, symbol, kind, since, until, limit, offset, scope_of(who)))

    @r.get("/requests/{rid}")
    def request_detail(rid: str, response: Response, who: Principal = View) -> Any:
        return run(response, lambda: (own_request(who, rid), svc().request_detail(rid))[1])

    @r.post("/requests/{rid}/resolve")
    def resolve(rid: str, response: Response, body: dict[str, Any] = Body(...), who: Principal = Resolve) -> Any:
        return run(response, lambda: (own_request(who, rid), svc().resolve(who, rid, snake(body)))[1])

    @r.post("/requests/{rid}/cancel")
    def cancel(rid: str, response: Response, body: dict[str, Any] = Body(...), who: Principal = Protect) -> Any:
        return run(response, lambda: (own_request(who, rid), svc().cancel_request(who, rid, snake(body)))[1])

    @r.get("/discrepancies")
    def discrepancies(response: Response, who: Principal = View,
                      include_resolved: bool = Query(False, alias="includeResolved")) -> Any:
        return run(response, lambda: svc().discrepancies(include_resolved, accounts=scope_of(who)))

    @r.post("/discrepancies/{did}/resolve")
    def resolve_discrepancy(did: int, response: Response, body: dict[str, Any] = Body(...), who: Principal = Resolve) -> Any:
        return run(response, lambda: (own_discrepancy(who, did), svc().resolve_discrepancy(who, did, snake(body)))[1])

    @r.get("/protection")
    def protection(response: Response, who: Principal = View) -> Any:
        return run(response, lambda: svc().protection())

    @r.post("/protection/kill-switch")
    def kill_switch(response: Response, body: dict[str, Any] = Body(...), who: Principal = Protect) -> Any:
        return run(response, lambda: (own_switch(who, body.get("scope"), (str(body.get("target") or "").strip() or None)),
                                      svc().set_kill_switch(who, snake(body)))[1])

    @r.post("/protection/kill-switch/{pid}/reset")
    def reset(pid: int, response: Response, body: dict[str, Any] = Body(...), who: Principal = Protect) -> Any:
        return run(response, lambda: (reset_target(who, pid), svc().reset_kill_switch(who, pid, snake(body)))[1])

    @r.get("/statistics")
    def statistics(response: Response, who: Principal = View, since: datetime | None = None) -> Any:
        return run(response, lambda: svc().statistics(since))

    @r.post("/run")
    def run_now(response: Response, who: Principal = Operate) -> Any:
        return run(response, lambda: svc().run_once())

    return r
