"""/api/v1/auth - sign-in for people.

POST /auth/login     {username, password} -> sets the httpOnly session cookie; returns the user and a CSRF token
POST /auth/logout    ends the session (CSRF required)
GET  /auth/me        the signed-in user, their permissions and a fresh CSRF token
GET  /auth/status    whether any user exists (the sign-in page explains how to create the first administrator)
POST /auth/me/login  any signed-in person: rename their own login and/or set a new password
                     {currentPassword, username?, displayName?, newPassword?}; ends all their sessions
GET  /auth/users                     administrators: the people they may manage (never a password or its hash)
POST /auth/users                     administrators: create a login {username, password, role, displayName, accounts}
POST /auth/users/{username}/accounts administrators: limit a login to accounts {accounts: [...]} or {all: true}

User management needs ``users:manage`` and a signed-in person. An administrator limited to some accounts manages only
logins limited to those same accounts, and can never grant an account outside their own limit (or "every account").

Sign-in attempts are rate limited per client address, and accounts lock after repeated failures.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, Depends, Request, Response
from fastapi.responses import JSONResponse

from aurum.api.app import AppState, camelize
from aurum.api.routes.risk import RateLimiter
from aurum.api.security import (
    SESSION_COOKIE,
    auth_error_response,
    auth_service,
    authenticate,
    require,
)
from aurum.auth import roles as perm
from aurum.auth.passwords import csrf_for
from aurum.auth.service import AuthError, Principal

log = logging.getLogger("aurum.auth")


def _within(who: Principal, scope: list[str] | tuple[str, ...] | None) -> bool:
    """Whether ``who`` may manage a login limited to ``scope`` (``None`` = every account)."""
    if who.account_scope is None:
        return True
    return scope is not None and set(scope) <= set(who.account_scope)


def _accounts_in(body: dict[str, Any]) -> list[str] | None:
    raw = body.get("accounts")
    if raw is None or raw == []:
        return None
    if not isinstance(raw, list):
        raise AuthError(422, "INVALID_ACCOUNT", "accounts must be a list of MT5 account numbers.")
    out = sorted({str(a).strip() for a in raw if str(a).strip()})
    if not out or not all(a.isdigit() for a in out):
        raise AuthError(422, "INVALID_ACCOUNT", "Account logins are MT5 account numbers (digits only).")
    return out


def _end_mt5_link(request: Request, session_id: str) -> None:
    """Signing out also logs the person's MT5 terminal slot out (the connector would notice anyway within seconds)."""
    getter = getattr(request.app.state, "mt5link_service", None)
    if getter is None:
        return
    try:
        getter().disconnect_session(session_id, "signed_out")
    except Exception:  # noqa: BLE001 - mt5_connections may not exist before migration 0011; sign-out must still work
        pass


def build_router(state: AppState, login_rate_per_minute: int = 10) -> APIRouter:
    r = APIRouter()
    limiter = RateLimiter(login_rate_per_minute)
    secure = bool(state.settings.auth_cookie_secure)

    def set_cookie(response: Response, token: str, max_age: int) -> None:
        response.set_cookie(SESSION_COOKIE, token, max_age=max_age, httponly=True, secure=secure, samesite="lax", path="/")

    @r.post("/login")
    def login(request: Request, response: Response, body: dict[str, Any] = Body(...)) -> Any:
        client = request.client.host if request.client else "unknown"
        if not limiter.allow(client):
            return JSONResponse(status_code=429, headers={"Retry-After": "60"},
                                content={"error": {"code": "RATE_LIMITED", "message": "Too many sign-in attempts; wait a minute."},
                                         "detail": "Too many sign-in attempts; wait a minute."})
        try:
            issued = auth_service(request).login(str(body.get("username", "")), str(body.get("password", "")),
                                                 client, request.headers.get("User-Agent"))
        except AuthError as exc:
            return auth_error_response(exc)
        svc = auth_service(request)
        set_cookie(response, issued.token, int(svc.absolute.total_seconds()))
        response.headers["Cache-Control"] = "no-store"
        return camelize({"user": issued.principal.public(), "csrf_token": issued.csrf, "expires_at": issued.expires_at,
                         "idle_timeout_minutes": int(svc.idle.total_seconds() // 60)})

    @r.post("/logout")
    def logout(request: Request, response: Response) -> Any:
        try:
            p = authenticate(request)
        except AuthError:
            p = None
        if p is not None and p.session_id:
            auth_service(request).logout(p.session_id)
            _end_mt5_link(request, p.session_id)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"signedOut": True}

    @r.get("/me")
    def me(request: Request, response: Response) -> Any:
        try:
            p = authenticate(request)
        except AuthError as exc:
            return auth_error_response(exc)
        response.headers["Cache-Control"] = "no-store"
        out: dict[str, Any] = {"user": p.public()}
        if p.session_id:
            out["csrf_token"] = csrf_for(request.cookies.get(SESSION_COOKIE, ""))
        return camelize(out)

    @r.get("/status")
    def status(request: Request) -> Any:
        try:
            has_users = auth_service(request).has_users()
        except Exception:  # noqa: BLE001 - table missing before init-db
            return {"ready": False, "hasUsers": False, "message": "Run `python -m aurum.cli init-db` first."}
        return {"ready": True, "hasUsers": has_users,
                "message": None if has_users else "No users yet. Create the first administrator with "
                                                  "`python -m aurum.cli users create <username> --role admin`."}

    own_limiter = RateLimiter(5)

    @r.post("/me/login")
    def change_own_login(request: Request, response: Response, body: dict[str, Any] = Body(...)) -> Any:
        """Your own login: a new username, display name and/or password. The current password is always required; the
        login keeps its id (role, accounts, approvals, Telegram link). All your sessions end, so you sign in again."""
        try:
            who = authenticate(request)
            if not who.is_human:
                raise AuthError(403, "HUMAN_REQUIRED", "This action needs a signed-in person; services cannot perform it.")
            if not own_limiter.allow(who.id):
                raise AuthError(429, "RATE_LIMITED", "Too many attempts in a minute; wait a minute.")
            u = auth_service(request).change_own_login(
                who.id, str(body.get("currentPassword", "")),
                username=str(body.get("username") or "") or None,
                display_name=str(body.get("displayName") or "") or None,
                new_password=str(body.get("newPassword") or "") or None)
        except AuthError as exc:
            return auth_error_response(exc)
        if who.session_id:
            _end_mt5_link(request, who.session_id)
        response.delete_cookie(SESSION_COOKIE, path="/")
        response.headers["Cache-Control"] = "no-store"
        return camelize({"user": dict(u, manageable=True), "signed_out": True})

    # ---- user management (administrators, from the dashboard) ---------------------------------------------------------
    Manage = Depends(require(perm.USERS, human=True))
    create_limiter = RateLimiter(10)

    @r.get("/users")
    def users(request: Request, response: Response, who: Principal = Manage) -> Any:
        response.headers["Cache-Control"] = "no-store"
        rows = [u for u in auth_service(request).list_users() if _within(who, u["account_scope"]) or u["id"] == who.id]
        return camelize({"users": [dict(u, manageable=_within(who, u["account_scope"])) for u in rows],
                         "you": {"username": who.username,
                                 "account_scope": list(who.account_scope) if who.account_scope is not None else None}})

    @r.post("/users", status_code=201)
    def create(request: Request, body: dict[str, Any] = Body(...), who: Principal = Manage) -> Any:
        if not create_limiter.allow(who.id):
            raise AuthError(429, "RATE_LIMITED", "Too many new logins in a minute; wait a minute.")
        accounts = _accounts_in(body)
        if accounts is None and who.account_scope is not None:
            raise AuthError(422, "ACCOUNT_REQUIRED", "Choose the trading account(s) this login may use.")
        if not _within(who, accounts):
            raise AuthError(403, "ACCOUNT_FORBIDDEN", "You can only give a login accounts that you can use yourself.")
        u = auth_service(request).create_user(str(body.get("username", "")), str(body.get("password", "")),
                                              str(body.get("role", "")), body.get("displayName") or None,
                                              body.get("email") or None, accounts)
        log.info("user %s (%s) created by %s, accounts %s", u["username"], u["role"], who.username, accounts or "all")
        return camelize({"user": dict(u, manageable=True)})

    @r.post("/users/{username}/accounts")
    def set_accounts(request: Request, username: str, body: dict[str, Any] = Body(...), who: Principal = Manage) -> Any:
        svc = auth_service(request)
        target = next((u for u in svc.list_users() if u["username"] == username.strip().lower()), None)
        if target is None or not (_within(who, target["account_scope"]) or target["id"] == who.id):
            raise AuthError(404, "USER_NOT_FOUND", "No such user.")
        if body.get("all") is True:
            accounts = None
        else:
            accounts = _accounts_in(body)
            if accounts is None:
                raise AuthError(422, "INVALID_ACCOUNT", "Give one or more account numbers, or all: true.")
        if not _within(who, target["account_scope"]) or not _within(who, accounts):
            raise AuthError(403, "ACCOUNT_FORBIDDEN", "You can only give a login accounts that you can use yourself.")
        u = svc.set_account_scope(target["username"], accounts)
        log.info("user %s accounts set to %s by %s", u["username"], accounts or "all", who.username)
        return camelize({"user": dict(u, manageable=_within(who, u["account_scope"])),
                         "signedOut": True, "signedOutYou": u["id"] == who.id})

    return r
