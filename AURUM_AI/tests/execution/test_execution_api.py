"""Module 09 HTTP API: sign-in, roles, human-only controls, and the absence of any endpoint that places an order."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from m07_harness import PASSWORD

from aurum.api.app import create_app


@pytest.fixture
def api(x):
    from aurum.config import Settings
    settings = Settings(_env_file=None, database_url="sqlite://", api_cors_origins=["http://localhost:5173"])
    app = create_app(settings=settings, engine=x.h.engine, auth_service=x.h.auth, approval_service=x.h.svc,
                     execution_service=x.svc)
    return TestClient(app)


def login(api, user="tom"):
    r = api.post("/api/v1/auth/login", json={"username": user, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"X-CSRF-Token": r.json()["csrfToken"]}


def test_reads_need_sign_in(api):
    for path in ("/api/v1/execution/requests", "/api/v1/execution/overview", "/api/v1/execution/protection"):
        assert api.get(path).status_code == 401


def test_there_is_no_endpoint_that_places_an_order(api):
    spec = {p: m for p, m in api.app.openapi()["paths"].items() if p.startswith("/api/v1/execution")}
    paths = set(spec)
    posts = {p for p, m in spec.items() if "post" in m}
    assert posts == {"/api/v1/execution/requests/{rid}/resolve", "/api/v1/execution/requests/{rid}/cancel",
                     "/api/v1/execution/discrepancies/{did}/resolve",
                     "/api/v1/execution/protection/kill-switch", "/api/v1/execution/protection/kill-switch/{pid}/reset",
                     "/api/v1/execution/run"}
    assert not any(w in p for p in paths for w in ("submit", "order", "place", "execute"))


def test_overview_and_health_shape(api, x):
    login(api)
    x.approved()
    x.svc.run_once()
    o = api.get("/api/v1/execution/overview").json()
    assert o["health"]["mode"] == "demo" and o["health"]["environment"] == "DEMO"
    assert o["statistics"]["byStatus"]["PLACED"] == 1 and o["protection"]["active"] == []
    assert o["account"]["account"].endswith("001") and o["account"]["account"] != "1001"   # the login is masked
    rows = api.get("/api/v1/execution/requests").json()["items"]
    assert len(rows) == 1 and rows[0]["status"] == "PLACED" and rows[0]["orderType"] == "BUY_LIMIT"
    assert rows[0]["orderExpiresAt"]
    d = api.get(f"/api/v1/execution/requests/{rows[0]['executionRequestId']}").json()
    assert [t["toStatus"] for t in d["transitions"]][-1] == "PLACED" and d["attempt"]["outcome"] == "placed"
    assert o["protection"]["policy"]["entryOrders"].startswith("every new trade is a LIMIT order")


def test_trader_cancels_a_resting_limit_order(api, x):
    aid = x.approved()
    x.svc.run_once()
    rid = x.only()["execution_request_id"]
    olly = login(api, "olly")
    assert api.post(f"/api/v1/execution/requests/{rid}/cancel", json={"reason": "x"}, headers=olly).status_code == 403
    csrf = login(api, "tom")
    assert api.post(f"/api/v1/execution/requests/{rid}/cancel", json={"reason": ""}, headers=csrf).status_code in (400, 422)
    r = api.post(f"/api/v1/execution/requests/{rid}/cancel", json={"reason": "changed my mind"}, headers=csrf)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "CANCELLED" and x.broker.pending == [] and x.status07(aid) == "EXECUTION_FAILED"


def test_observer_cannot_use_the_kill_switch(api):
    csrf = login(api, "olly")
    r = api.post("/api/v1/execution/protection/kill-switch", json={"scope": "global", "reason": "test"}, headers=csrf)
    assert r.status_code == 403


def test_trader_sets_and_resets_the_kill_switch(api, x):
    csrf = login(api, "tom")
    r = api.post("/api/v1/execution/protection/kill-switch", json={"scope": "global", "reason": "news spike"}, headers=csrf)
    assert r.status_code == 200, r.text
    pid = api.get("/api/v1/execution/protection").json()["active"][0]["id"]
    assert api.post(f"/api/v1/execution/protection/kill-switch/{pid}/reset", json={"reason": ""}, headers=csrf).status_code in (400, 422)
    assert api.post(f"/api/v1/execution/protection/kill-switch/{pid}/reset", json={"reason": "calm"},
                    headers=csrf).status_code == 200
    assert api.get("/api/v1/execution/protection").json()["active"] == []


def test_kill_switch_needs_csrf(api):
    login(api, "tom")
    assert api.post("/api/v1/execution/protection/kill-switch", json={"scope": "global", "reason": "x"}).status_code == 403


def test_service_token_cannot_use_human_controls(api, x):
    token, _ = x.h.auth.create_service_token("n8n-x", "test", ["approvals:view", "execution:protect", "execution:resolve",
                                                               "orchestration:operate"])
    auth = {"Authorization": f"Bearer {token}"}
    assert api.get("/api/v1/execution/health", headers=auth).status_code == 200
    assert api.post("/api/v1/execution/protection/kill-switch", json={"scope": "global", "reason": "x"},
                    headers=auth).status_code == 403
    assert api.post("/api/v1/execution/run", headers=auth).status_code == 403


def test_only_admin_resolves_an_unknown_outcome(api, x):
    x.broker.ambiguous = True
    rid = x.approved()
    x.svc.run_once()
    x.broker.ambiguous = False
    csrf = login(api, "tom")
    r = api.post(f"/api/v1/execution/requests/{rid}/resolve", json={"outcome": "REJECTED", "note": "checked"}, headers=csrf)
    assert r.status_code == 403


# ---- two administrators, each limited to their own trading account ---------------------------------------------------
def two_admins(x):
    x.h.auth.create_user("ann", PASSWORD, "admin", account_scope=["1001"])       # the execution account
    x.h.auth.create_user("bea", PASSWORD, "admin", account_scope=["2002"])       # another person's account


def test_each_admin_sees_only_their_own_accounts_execution(api, x):
    two_admins(x)
    x.approved()
    x.svc.run_once()
    rid = x.only()["execution_request_id"]
    assert x.only()["account_login"] == "1001"
    login(api, "ann")
    assert len(api.get("/api/v1/execution/requests").json()["items"]) == 1
    assert api.get(f"/api/v1/execution/requests/{rid}").status_code == 200
    assert api.get("/api/v1/execution/account").json()["account"].endswith("001")
    csrf = login(api, "bea")
    assert api.get("/api/v1/execution/requests").json()["items"] == []
    assert api.get(f"/api/v1/execution/requests/{rid}").status_code == 404
    assert api.post(f"/api/v1/execution/requests/{rid}/cancel", json={"reason": "x"}, headers=csrf).status_code == 404
    acct = api.get("/api/v1/execution/account").json()
    assert acct["hidden"] is True and "account" not in acct and "balance" not in acct
    assert api.get("/api/v1/execution/overview").json()["account"]["hidden"] is True
    assert x.only()["status"] == "PLACED"                                         # bea changed nothing


def test_a_scoped_admin_only_stops_their_own_account(api, x):
    two_admins(x)
    csrf = login(api, "bea")
    ks = "/api/v1/execution/protection/kill-switch"
    assert api.post(ks, json={"scope": "global", "reason": "x"}, headers=csrf).status_code == 403
    assert api.post(ks, json={"scope": "symbol", "target": "EURUSD", "reason": "x"}, headers=csrf).status_code == 403
    assert api.post(ks, json={"scope": "account", "target": "1001", "reason": "x"}, headers=csrf).status_code == 403
    r = api.post(ks, json={"scope": "account", "target": "2002", "reason": "my account"}, headers=csrf)
    assert r.status_code == 200, r.text
    own = r.json()["active"][0]["id"]
    ann = login(api, "ann")
    r = api.post(ks, json={"scope": "account", "target": "1001", "reason": "mine"}, headers=ann)
    theirs = next(p["id"] for p in r.json()["active"] if p["target"] == "1001")
    assert api.post(f"{ks}/{own}/reset", json={"reason": "x"}, headers=ann).status_code == 403
    csrf = login(api, "bea")
    assert api.post(f"{ks}/{theirs}/reset", json={"reason": "x"}, headers=csrf).status_code == 403
    assert api.post(f"{ks}/{own}/reset", json={"reason": "done"}, headers=csrf).status_code == 200


def test_an_unscoped_admin_still_sees_everything(api, x):
    two_admins(x)
    x.approved()
    x.svc.run_once()
    csrf = login(api, "tom")
    assert len(api.get("/api/v1/execution/requests").json()["items"]) == 1
    r = api.post("/api/v1/execution/protection/kill-switch", json={"scope": "global", "reason": "x"}, headers=csrf)
    assert r.status_code == 200
