"""The hosted worker keeps the deploy fork in step with upstream (aurum/orchestration/fork_sync.py)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
from pydantic import SecretStr

from aurum.orchestration import fork_sync
from aurum.orchestration.worker import Worker

TOKEN = "github_pat_test_value"


def settings(**kw):
    base = dict(fork_sync_token=SecretStr(TOKEN), fork_sync_repo="someone/AI_TradingBot",
                fork_sync_branch="claude/aurum-frontend-foundation", fork_sync_timeout_seconds=5)
    base.update(kw)
    return SimpleNamespace(**base)


def client_answering(status, body, seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=body)
    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


def test_off_without_token_or_repo():
    assert not fork_sync.enabled(settings(fork_sync_token=None))
    assert not fork_sync.enabled(settings(fork_sync_repo=None))
    assert not fork_sync.enabled(settings(fork_sync_repo=""))
    assert fork_sync.enabled(settings())


def test_calls_merge_upstream_for_the_deploy_branch():
    seen = []
    out = fork_sync.sync_fork(settings(), client_answering(200, {"merge_type": "fast-forward", "message": "ok"}, seen))
    assert out["status"] == "synced" and out["merge_type"] == "fast-forward"
    req = seen[0]
    assert req.method == "POST" and str(req.url) == "https://api.github.com/repos/someone/AI_TradingBot/merge-upstream"
    assert json.loads(req.content) == {"branch": "claude/aurum-frontend-foundation"}
    assert req.headers["Authorization"] == f"Bearer {TOKEN}"


def test_nothing_new_is_up_to_date():
    out = fork_sync.sync_fork(settings(), client_answering(200, {"merge_type": "none", "message": "up to date"}, []))
    assert out["status"] == "up_to_date"


def test_refusal_is_reported_with_a_hint_and_never_the_token(caplog):
    out = fork_sync.sync_fork(settings(), client_answering(403, {"message": "Resource not accessible"}, []))
    assert out["status"] == "failed" and out["http_status"] == 403 and "Workflows" in out["error"]
    assert TOKEN not in json.dumps(out) and TOKEN not in caplog.text


def test_network_error_is_a_failed_result_not_an_exception():
    def handler(request):
        raise httpx.ConnectTimeout("slow")
    out = fork_sync.sync_fork(settings(), lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    assert out == {"status": "failed", "error": "request failed: ConnectTimeout"}


def test_worker_runs_the_step_only_when_configured(h, monkeypatch):
    monkeypatch.setattr(fork_sync, "sync_fork", lambda st: {"status": "up_to_date"})
    assert "fork_sync" not in Worker(h.svc).tick()
    monkeypatch.setattr(h.svc.settings, "fork_sync_token", SecretStr(TOKEN), raising=False)
    monkeypatch.setattr(h.svc.settings, "fork_sync_repo", "someone/AI_TradingBot", raising=False)
    out = Worker(h.svc).tick()
    assert out["fork_sync"] == {"status": "up_to_date"} and "schedule" in out


def test_settings_read_the_environment(monkeypatch):
    from aurum.config import Settings
    monkeypatch.setenv("FORK_SYNC_TOKEN", TOKEN)
    monkeypatch.setenv("FORK_SYNC_REPO", "someone/AI_TradingBot")
    st = Settings(_env_file=None)
    assert fork_sync.enabled(st) and st.fork_sync_branch == "claude/aurum-frontend-foundation"
    monkeypatch.setenv("FORK_SYNC_TOKEN", "")
    assert not fork_sync.enabled(Settings(_env_file=None))
