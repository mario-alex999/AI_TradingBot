"""GET /api/v1/agents/learning — the Trade Learning Agent's lineage (read-only)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from aurum.learning.runner import LINEAGE_ID, progress
from aurum.learning.store import open_store, to_dict


def build_router(state: Any) -> APIRouter:
    r = APIRouter()

    @r.get("/learning")
    def learning() -> dict[str, Any]:
        from aurum.api.app import camelize
        lineage = open_store(state.settings, state.engine).load(LINEAGE_ID)
        if lineage is None:
            return {"lineage": None, "progress": camelize(progress(None))}
        d = to_dict(lineage)
        # The UI needs the story, not the raw trade buffers.
        d.pop("window", None)
        d.pop("seen_tickets", None)
        for a in d["agents"]:
            a.pop("trial_matched", None)
        return {"lineage": camelize(d), "progress": camelize(progress(lineage))}

    return r
