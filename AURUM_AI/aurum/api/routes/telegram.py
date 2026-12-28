"""/api/v1/telegram - a person's own Telegram chat for trade approvals (docs/module07/TELEGRAM.md).

GET  /telegram/link      the signed-in person's link status, and whether buttons are available on this server
POST /telegram/link      a one-time code and t.me link to send to the bot (also points the bot's webhook at this API)
POST /telegram/unlink    remove the signed-in person's link
POST /telegram/webhook   Telegram's updates. Refused (401) without X-Telegram-Bot-Api-Secret-Token = TELEGRAM_WEBHOOK_SECRET

A button press is accepted only from the Telegram user linked to an AURUM login, in that linked chat, and is decided by
Module 07's own approve / reject with every check the dashboard applies. Nothing here places or changes an order.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Body, Depends, Request, Response
from fastapi.responses import JSONResponse

from aurum.api.app import AppState, camelize
from aurum.api.routes.risk import RateLimiter
from aurum.api.security import require
from aurum.approvals.telegram import TelegramError, TelegramService
from aurum.auth import roles as perm
from aurum.auth.service import Principal

log = logging.getLogger("aurum.telegram")


def service_getter(state: AppState, approvals: Callable[[], Any]) -> Callable[[], TelegramService]:
    holder: dict[str, TelegramService] = {}

    def svc() -> TelegramService:
        if "s" not in holder:
            holder["s"] = TelegramService(approvals(), state.settings)
        return holder["s"]
    return svc


def _err(exc: TelegramError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"error": {"code": exc.code, "message": exc.message},
                                                         "detail": exc.message})


def build_router(state: AppState, svc: Callable[[], TelegramService]) -> APIRouter:
    r = APIRouter()
    Person = Depends(require(perm.VIEW, human=True))
    code_limiter = RateLimiter(5)

    def get(request: Request) -> TelegramService:
        return getattr(request.app.state, "telegram_service", svc)()

    @r.get("/link")
    def status(request: Request, response: Response, who: Principal = Person) -> Any:
        response.headers["Cache-Control"] = "no-store"
        return camelize(get(request).status(who))

    @r.post("/link")
    def link(request: Request, response: Response, who: Principal = Person) -> Any:
        response.headers["Cache-Control"] = "no-store"
        if not code_limiter.allow(who.id):
            return _err(TelegramError(429, "RATE_LIMITED", "Too many link codes in a minute; wait a minute."))
        try:
            return camelize(get(request).create_code(who))
        except TelegramError as exc:
            return _err(exc)

    @r.post("/unlink")
    def unlink(request: Request, who: Principal = Person) -> Any:
        return camelize(get(request).unlink(who))

    @r.post("/webhook")
    def webhook(request: Request, update: dict[str, Any] = Body(default={})) -> Any:
        s = get(request)
        if not s.secret_ok(request.headers.get("X-Telegram-Bot-Api-Secret-Token")):
            return JSONResponse(status_code=401, content={"error": {"code": "INVALID_SECRET", "message": "Not accepted."}})
        out = s.handle(update if isinstance(update, dict) else {})
        log.info("telegram update %s", out.get("action") or ("ignored" if not out.get("handled") else "handled"))
        return {"ok": True}

    return r
