"""Keeps the deploy fork in step with this repository, from the hosted worker.

The hosted projects (aurum-api, aurum-ai) deploy from a fork, because Vercel's GitHub app can only see the fork owner's
account. A merge here reaches the live site only once the fork has it. GitHub's own schedule for the fork's
``sync-fork.yml`` runs only a few times a day, so the Module 08 worker does it instead: each tick (about every two minutes
on the hosted API) it asks GitHub to merge the deploy branch from upstream into the fork (``POST /repos/{fork}/merge-upstream``).
When there is nothing new GitHub answers "already up to date" and nothing happens; when there is, the fork moves and
Vercel deploys it.

Runs only when FORK_SYNC_TOKEN and FORK_SYNC_REPO are set. The token is a fine-grained GitHub token for the fork with
"Contents: Read and write" and "Workflows: Read and write" (so merges that edit .github/workflows go through too). It is
a secret: never logged or returned. This touches only GitHub; it has nothing to do with MT5, trades or the database.
"""
from __future__ import annotations

import logging
from typing import Any, Callable

import httpx

log = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"


def enabled(settings: Any) -> bool:
    return getattr(settings, "fork_sync_token", None) is not None and bool(getattr(settings, "fork_sync_repo", None))


def sync_fork(settings: Any, client_factory: Callable[[], httpx.Client] | None = None) -> dict[str, Any]:
    """One merge-upstream call. Returns {"status": "synced"|"up_to_date", ...} or {"status": "failed", "error": ...}."""
    repo = settings.fork_sync_repo.strip().strip("/")
    branch = settings.fork_sync_branch
    headers = {"Authorization": f"Bearer {settings.fork_sync_token.get_secret_value()}",
               "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "aurum-fork-sync"}
    make = client_factory or (lambda: httpx.Client(timeout=settings.fork_sync_timeout_seconds))
    try:
        with make() as client:
            r = client.post(f"{GITHUB_API}/repos/{repo}/merge-upstream", headers=headers, json={"branch": branch})
    except httpx.HTTPError as exc:
        log.warning("Fork sync request failed", extra={"repo": repo, "error": type(exc).__name__})
        return {"status": "failed", "error": f"request failed: {type(exc).__name__}"}
    if r.status_code == 200:
        body = r.json()
        merge_type = body.get("merge_type", "")
        status = "up_to_date" if merge_type == "none" else "synced"
        if status == "synced":
            log.info("Fork synced from upstream", extra={"repo": repo, "merge_type": merge_type})
        return {"status": status, "merge_type": merge_type, "message": str(body.get("message", ""))[:200]}
    try:
        detail = str(r.json().get("message", ""))[:200]
    except ValueError:
        detail = r.text[:200]
    hint = {401: "token invalid or expired", 403: "token lacks Contents/Workflows write on the fork",
            404: "fork or branch not found, or token has no access to it",
            409: "fork has its own commits that conflict; sync it by hand on GitHub",
            422: "merge refused (often a workflow change without Workflows permission)"}.get(r.status_code, "")
    log.warning("Fork sync refused", extra={"repo": repo, "status_code": r.status_code, "detail": detail})
    return {"status": "failed", "http_status": r.status_code, "error": "; ".join(x for x in (hint, detail) if x)}
