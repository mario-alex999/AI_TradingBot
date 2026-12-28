"""Dashboard user management: /auth/users (administrators only; a limited administrator stays inside their accounts)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from m07_harness import PASSWORD

from aurum.api.app import create_app

NEW_PW = "another-horse-battery-7"


@pytest.fixture
def api(h):
    from aurum.config import Settings
    settings = Settings(_env_file=None, database_url="sqlite://", api_cors_origins=["http://localhost:5173"])
    app = create_app(settings=settings, engine=h.engine, auth_service=h.auth, approval_service=h.svc)
    return TestClient(app)


def login(api, user):
    r = api.post("/api/v1/auth/login", json={"username": user, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"X-CSRF-Token": r.json()["csrfToken"]}


def test_only_admins_manage_users(api, h):
    assert api.get("/api/v1/auth/users").status_code == 401
    hdr = login(api, "tom")
    assert api.get("/api/v1/auth/users").status_code == 403
    r = api.post("/api/v1/auth/users", json={"username": "eve", "password": NEW_PW, "role": "admin"}, headers=hdr)
    assert r.status_code == 403
    assert "eve" not in {u["username"] for u in h.auth.list_users()}


def test_service_token_cannot_manage_users(api, h):
    token, _ = h.auth.create_service_token("svc-users", "test", ["users:manage"])
    r = api.get("/api/v1/auth/users", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403


def test_admin_creates_login_with_account_and_limits_another(api, h):
    hdr = login(api, "alice")
    r = api.post("/api/v1/auth/users", headers=hdr, json={"username": "Clinton", "password": NEW_PW, "role": "admin",
                                                          "displayName": "Clinton", "accounts": ["486472520"]})
    assert r.status_code == 201, r.text
    u = r.json()["user"]
    assert u["username"] == "clinton" and u["accountScope"] == ["486472520"] and "password" not in r.text.lower()
    # the new login works, case-insensitively, and is limited to its account
    p = h.auth.login("CLINTON", NEW_PW).principal
    assert p.account_scope == ("486472520",) and p.may_access_account("486472520") and not p.may_access_account("492093735")
    r = api.post("/api/v1/auth/users/tom/accounts", headers=hdr, json={"accounts": ["492093735"]})
    assert r.status_code == 200 and r.json()["user"]["accountScope"] == ["492093735"] and not r.json()["signedOutYou"]
    listed = api.get("/api/v1/auth/users").json()
    assert {"alice", "clinton", "tom"} <= {u["username"] for u in listed["users"]}
    assert all("passwordHash" not in u for u in listed["users"])


def test_create_rejects_weak_password_taken_name_and_bad_account(api, h):
    hdr = login(api, "alice")
    weak = api.post("/api/v1/auth/users", headers=hdr, json={"username": "bob", "password": "short", "role": "trader"})
    assert weak.status_code == 422 and weak.json()["error"]["code"] == "WEAK_PASSWORD"
    taken = api.post("/api/v1/auth/users", headers=hdr, json={"username": "tom", "password": NEW_PW, "role": "trader"})
    assert taken.status_code == 409
    bad = api.post("/api/v1/auth/users", headers=hdr,
                   json={"username": "bob", "password": NEW_PW, "role": "trader", "accounts": ["12ab"]})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "INVALID_ACCOUNT"
    svc = api.post("/api/v1/auth/users", headers=hdr, json={"username": "bob", "password": NEW_PW, "role": "service"})
    assert svc.status_code in (400, 422)


def test_csrf_required(api, h):
    login(api, "alice")
    r = api.post("/api/v1/auth/users", json={"username": "bob", "password": NEW_PW, "role": "trader"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "CSRF_FAILED"


def test_limited_admin_stays_inside_own_accounts(api, h):
    h.user("nyx", "admin", ["492093735"])
    h.user("clinton", "admin", ["486472520"])
    hdr = login(api, "clinton")
    names = {u["username"] for u in api.get("/api/v1/auth/users").json()["users"]}
    assert names == {"clinton"}                  # cannot see the other admin or unlimited logins
    for body in ({"all": True}, {"accounts": ["486472520", "492093735"]}):
        r = api.post("/api/v1/auth/users/clinton/accounts", headers=hdr, json=body)
        assert r.status_code == 403 and r.json()["error"]["code"] == "ACCOUNT_FORBIDDEN"
    assert api.post("/api/v1/auth/users/nyx/accounts", headers=hdr, json={"accounts": ["486472520"]}).status_code == 404
    assert api.post("/api/v1/auth/users/alice/accounts", headers=hdr, json={"accounts": ["486472520"]}).status_code == 404
    for body in ({"username": "x1y", "password": NEW_PW, "role": "trader"},
                 {"username": "x1y", "password": NEW_PW, "role": "trader", "accounts": ["492093735"]}):
        assert api.post("/api/v1/auth/users", headers=hdr, json=body).status_code in (403, 422)
    ok = api.post("/api/v1/auth/users", headers=hdr,
                  json={"username": "helper", "password": NEW_PW, "role": "observer", "accounts": ["486472520"]})
    assert ok.status_code == 201
    scopes = {u["username"]: u["account_scope"] for u in h.auth.list_users()}
    assert scopes["nyx"] == ["492093735"] and scopes["clinton"] == ["486472520"] and scopes["alice"] is None


def test_changing_own_accounts_signs_you_out(api, h):
    hdr = login(api, "alice")
    r = api.post("/api/v1/auth/users/alice/accounts", headers=hdr, json={"accounts": ["492093735"]})
    assert r.status_code == 200 and r.json()["signedOutYou"] is True
    assert api.get("/api/v1/auth/me").status_code == 401
