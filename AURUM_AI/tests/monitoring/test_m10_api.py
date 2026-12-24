"""Module 10 HTTP API: sign-in, roles, account scope, CSV download, and that no Module 10 endpoint can trade."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from m07_harness import PASSWORD

from aurum.api.app import create_app
from aurum.monitoring.alerts import AlertEngine, Finding


@pytest.fixture
def api(w):
    from aurum.config import Settings
    settings = Settings(_env_file=None, database_url="sqlite://", api_cors_origins=["http://localhost:5173"])
    app = create_app(settings=settings, engine=w.engine, auth_service=w.x.h.auth, approval_service=w.x.h.svc,
                     execution_service=w.x.svc, monitoring_service=w.svc())
    return TestClient(app)


def login(api, user="tom"):
    r = api.post("/api/v1/auth/login", json={"username": user, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"X-CSRF-Token": r.json()["csrfToken"]}


READS = ("/api/v1/analytics/overview", "/api/v1/analytics/performance", "/api/v1/analytics/trades",
         "/api/v1/analytics/by-strategy", "/api/v1/analytics/ai/overview", "/api/v1/analytics/execution/overview",
         "/api/v1/analytics/portfolio", "/api/v1/monitoring/overview", "/api/v1/monitoring/modules",
         "/api/v1/monitoring/alerts", "/api/v1/monitoring/incidents", "/api/v1/monitoring/reliability",
         "/api/v1/reports")


def test_reads_need_sign_in_and_work_once_signed_in(api, w):
    for p in READS:
        assert api.get(p).status_code == 401, p
    w.snapshot(1000, 1000)
    w.traded(12.0)
    login(api, "olly")                                                            # an observer can read
    for p in READS:
        assert api.get(p).status_code == 200, p
    perf = api.get("/api/v1/analytics/performance").json()
    assert perf["statistics"]["completedTrades"] == 1 and perf["environment"] == "DEMO"
    stages = api.get("/api/v1/analytics/ai/overview").json()["funnel"]["stages"]
    assert {"stage": "COMPLETED", "ideas": 1} in [{"stage": s["stage"], "ideas": s["ideas"]} for s in stages]


def test_module10_health_for_the_module08_registry(api):
    assert api.get("/api/v1/monitoring/health").status_code == 401          # Module 08 calls it with its service token
    login(api, "olly")
    h = api.get("/api/v1/monitoring/health")
    assert h.status_code == 200 and h.json()["module"] == "module_10" and h.json()["readOnlyOnTrading"] is True


def test_no_module10_endpoint_can_trade(api):
    paths = {p: m for p, m in api.app.openapi()["paths"].items()
             if p.startswith(("/api/v1/analytics", "/api/v1/monitoring", "/api/v1/reports"))}
    posts = {p for p, m in paths.items() if "post" in m}
    assert posts == {"/api/v1/monitoring/alerts/{alert_id}/acknowledge", "/api/v1/monitoring/alerts/{alert_id}/assign",
                     "/api/v1/monitoring/alerts/{alert_id}/suppress", "/api/v1/monitoring/alerts/{alert_id}/resolve",
                     "/api/v1/monitoring/incidents", "/api/v1/monitoring/incidents/{incident_id}",
                     "/api/v1/monitoring/run", "/api/v1/reports/generate"}
    assert not any(m in paths[p] for p in paths for m in ("put", "patch", "delete"))
    assert not any(word in p for p in paths for word in ("order", "submit", "place", "execute", "close", "approve"))


def test_observers_cannot_respond_to_alerts_and_posts_need_csrf(api, w):
    AlertEngine(w.engine, w.settings, clock=w.clock, channels={}).apply(
        [Finding("drawdown", "1001", "trading", "HIGH", "Drawdown", "x", "module_10")])
    aid = AlertEngine(w.engine, w.settings, clock=w.clock).alerts()["items"][0]["id"]
    h = login(api, "olly")
    assert api.post(f"/api/v1/monitoring/alerts/{aid}/acknowledge", json={}, headers=h).status_code == 403
    login(api, "tom")
    assert api.post(f"/api/v1/monitoring/alerts/{aid}/acknowledge", json={}).status_code in (401, 403)   # no CSRF token
    h = login(api, "tom")
    r = api.post(f"/api/v1/monitoring/alerts/{aid}/acknowledge", json={"note": "seen"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "ACKNOWLEDGED" and r.json()["acknowledgedBy"] == "tom"
    r = api.post(f"/api/v1/monitoring/alerts/{aid}/resolve", json={}, headers=h)
    assert r.status_code == 400 and r.json()["error"]["code"] == "NOTE_REQUIRED"


def test_account_scope_is_enforced(api, w):
    w.snapshot(1000, 1000, login=1001)
    w.snapshot(500, 500, login=2002)
    w.x.h.user("sam", "trader", ["2002"])
    login(api, "sam")
    assert api.get("/api/v1/analytics/performance?account=1001").status_code == 403
    assert api.get("/api/v1/analytics/performance?account=all").status_code == 403
    r = api.get("/api/v1/analytics/performance")
    assert r.status_code == 200 and r.json()["account"].endswith("002")


def test_report_generation_and_csv_download(api, w):
    w.snapshot(1000, 1000)
    w.traded(8.0)
    h = login(api)
    r = api.post("/api/v1/reports/generate", json={"kind": "custom"}, headers=h)
    assert r.status_code == 200, r.text
    rid = r.json()["reportId"]
    assert api.get(f"/api/v1/reports/{rid}").json()["kind"] == "custom"
    d = api.get(f"/api/v1/reports/{rid}/download?format=csv")
    assert d.status_code == 200 and d.headers["content-type"].startswith("text/csv") and d.text.startswith("AURUM AI report")
    assert api.get(f"/api/v1/reports/{rid}/download?format=pdf").status_code == 400


def test_bad_filters_are_clear_errors(api):
    login(api)
    r = api.get("/api/v1/analytics/performance?environment=PAPER")
    assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_ENVIRONMENT"
    assert api.get("/api/v1/analytics/attribution?by=colour").status_code == 400


def test_the_module08_worker_runs_monitoring_and_checks_module10_in_process(w):
    from aurum.orchestration import worker as W
    assert "monitoring" in (W.__doc__ or "") and hasattr(W.Worker, "_monitoring")
    from aurum.orchestration.gateway import DEFAULT_MODULES
    assert ("module_10", "Module 10 - Monitoring and Analytics", "/monitoring/health", True) in DEFAULT_MODULES
    from aurum.orchestration.service import OrchestrationService
    w.settings.aurum_internal_base_url = "https://api.example.test/api/v1"
    ep = OrchestrationService._endpoints(type("S", (), {"settings": w.settings, "config": lambda self: None})(),
                                         __import__("aurum.orchestration.config_model", fromlist=["x"]).OrchestrationConfig())
    assert ep["module_10"].base_url == "https://api.example.test/api/v1"
