"""POST /auth/me/login: a signed-in person renames their own login and/or sets a new password."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from m07_harness import PASSWORD

from aurum.api.app import create_app

NEW_PW = "another-horse-battery-7"
URL = "/api/v1/auth/me/login"


@pytest.fixture
def api(h):
    from aurum.config import Settings
    settings = Settings(_env_file=None, database_url="sqlite://", api_cors_origins=["http://localhost:5173"])
    app = create_app(settings=settings, engine=h.engine, auth_service=h.auth, approval_service=h.svc)
    return TestClient(app)


def login(api, user, pw=PASSWORD):
    r = api.post("/api/v1/auth/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return {"X-CSRF-Token": r.json()["csrfToken"]}


def test_rename_and_new_password_keeps_the_same_login(api, h):
    h.user("admin", "admin", ["492093735"])
    before = next(u for u in h.auth.list_users() if u["username"] == "admin")
    hdr = login(api, "admin")
    r = api.post(URL, headers=hdr, json={"currentPassword": PASSWORD, "username": "Mario", "displayName": "Mario",
                                         "newPassword": NEW_PW})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["signedOut"] is True and body["user"]["username"] == "mario" and body["user"]["displayName"] == "Mario"
    assert "password" not in r.text.lower().replace("newpassword", "")
    after = next(u for u in h.auth.list_users() if u["username"] == "mario")
    assert after["id"] == before["id"] and after["account_scope"] == ["492093735"] and after["role"] == "admin"
    assert "admin" not in {u["username"] for u in h.auth.list_users()}
    # the old session is gone; the old name and old password no longer work; the new ones do, case-insensitively
    assert api.get("/api/v1/auth/me").status_code == 401
    assert api.post("/api/v1/auth/login", json={"username": "admin", "password": NEW_PW}).status_code == 401
    assert api.post("/api/v1/auth/login", json={"username": "mario", "password": PASSWORD}).status_code == 401
    login(api, "Mario", NEW_PW)
    assert api.get("/api/v1/auth/me").json()["user"]["username"] == "mario"


def test_rename_only_display_name_follows(api, h):
    h.user("admin", "admin")
    hdr = login(api, "admin")
    r = api.post(URL, headers=hdr, json={"currentPassword": PASSWORD, "username": "Mario"})
    assert r.status_code == 200 and r.json()["user"]["displayName"] == "Mario"
    login(api, "mario")                          # same password still works


def test_password_only(api, h):
    hdr = login(api, "tom")
    r = api.post(URL, headers=hdr, json={"currentPassword": PASSWORD, "newPassword": NEW_PW})
    assert r.status_code == 200 and r.json()["user"]["username"] == "tom"
    login(api, "tom", NEW_PW)


def test_wrong_current_password_changes_nothing_and_counts_toward_lockout(api, h):
    hdr = login(api, "alice")
    r = api.post(URL, headers=hdr, json={"currentPassword": "not-it-at-all-1", "username": "mario", "newPassword": NEW_PW})
    assert r.status_code == 403 and r.json()["error"]["code"] == "WRONG_PASSWORD"
    assert "alice" in {u["username"] for u in h.auth.list_users()}
    assert api.get("/api/v1/auth/me").status_code == 200      # still signed in
    for _ in range(4):
        api.post(URL, headers=hdr, json={"currentPassword": "not-it-at-all-1", "newPassword": NEW_PW})
    r = api.post(URL, headers=hdr, json={"currentPassword": PASSWORD, "newPassword": NEW_PW})
    assert r.status_code in (423, 429)


def test_refuses_taken_name_bad_name_weak_password_and_no_change(api, h):
    hdr = login(api, "alice")
    cases = [({"username": "tom"}, 409, "USERNAME_TAKEN"),
             ({"username": "a b"}, 422, "INVALID_USERNAME"),
             ({"newPassword": "short"}, 422, "WEAK_PASSWORD"),
             ({}, 422, "NOTHING_TO_CHANGE")]
    for extra, status, code in cases:
        r = api.post(URL, headers=hdr, json={"currentPassword": PASSWORD, **extra})
        assert r.status_code == status and r.json()["error"]["code"] == code, r.text
    assert {"alice", "tom"} <= {u["username"] for u in h.auth.list_users()}


def test_current_password_must_not_contain_new_username(api, h):
    hdr = login(api, "alice")
    r = api.post(URL, headers=hdr, json={"currentPassword": PASSWORD, "username": "horse"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "WEAK_PASSWORD"


def test_needs_csrf_and_a_person(api, h):
    login(api, "alice")
    r = api.post(URL, json={"currentPassword": PASSWORD, "newPassword": NEW_PW})
    assert r.status_code == 403 and r.json()["error"]["code"] == "CSRF_FAILED"
    api.cookies.clear()
    token, _ = h.auth.create_service_token("svc-own", "test", ["users:manage"])
    r = api.post(URL, headers={"Authorization": f"Bearer {token}"}, json={"currentPassword": "x", "newPassword": NEW_PW})
    assert r.status_code == 403 and r.json()["error"]["code"] == "HUMAN_REQUIRED"
