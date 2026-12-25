"""Runs the Trade Learning Agent from the database: the worker step ``learning`` and ``learn run`` (default source).

Each pass reads the closed trades of the account mirror (``trade_records``) since the last trade the lineage saw (minus a
day, for trades that synced late; tickets already seen are skipped), advances the cycle and stores the lineage in
``learning_lineages``. It reads trades and writes only its own row: it never places, modifies or closes a trade.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .engine import Lineage, TradeLearningAgent
from .models import LearningConfig, describe

LINEAGE_ID = "L1"


def _utc(t: datetime | None) -> datetime | None:
    if t is None:
        return None
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


def progress(lin: Lineage | None) -> dict[str, Any]:
    """What the agent is doing right now and what it is waiting for, in plain words (API, Agents page, Module 10)."""
    if lin is None:
        return {"stage": "not_started", "message": "Not started yet: the worker starts it on its next learning pass."}
    cfg = lin.config
    agent = lin.active_agent
    if agent is None:
        last = lin.agents[-1] if lin.agents else None
        if last is not None and last.status == "terminated":
            return {"stage": "terminated", "message": f"{last.id} terminated itself after {last.failed_trials} failed trials "
                    "in a row. Reset the lineage to start a new generation 1."}
        if last is not None and last.status == "capped":
            return {"stage": "capped", "message": f"Generation limit ({cfg.max_generations}) reached; the lineage is complete."}
        return {"stage": "idle", "message": "No active agent."}
    if agent.status == "trialling":
        return {"stage": "trialling", "message": f"{agent.id} is trialling '{describe(agent.pattern or ())}': "
                f"{len(agent.trial_matched)} of {cfg.trial_trades} matching trades so far "
                f"({agent.trial_seen} closed since it was found).",
                "matched": len(agent.trial_matched), "needed": cfg.trial_trades, "seen": agent.trial_seen}
    have = len(lin.window)
    if have < cfg.discovery_window:
        return {"stage": "collecting", "message": f"{agent.id} is collecting closed trades: {have} of the "
                f"{cfg.discovery_window} it needs before it looks for a pattern.", "have": have, "needed": cfg.discovery_window}
    return {"stage": "searching", "message": f"{agent.id} is searching the last {have} trades; none meets the bar yet "
            f"(≥{cfg.min_pattern_trades} trades, profit factor ≥{cfg.min_profit_factor}, positive average).",
            "have": have, "needed": cfg.discovery_window}


class LearningRunner:
    def __init__(self, engine: Any, settings: Any, clock: Callable[[], datetime] | None = None):
        from .store import DbLineageStore
        self.engine, self.settings = engine, settings
        self.store = DbLineageStore(engine)
        self.now = clock or (lambda: datetime.now(timezone.utc))

    def ready(self) -> bool:
        return self.store.ready()

    def due(self, interval_seconds: int | None = None) -> bool:
        """Due when the last pass (stored ``checked_at``) is older than the interval, so a fresh worker per tick (a
        serverless function) keeps the interval too."""
        if not self.ready():
            return False
        interval = interval_seconds or int(getattr(self.settings, "learning_interval_seconds", 300))
        last = _utc(self.store.checked_at(LINEAGE_ID))
        return last is None or (_utc(self.now()) - last).total_seconds() >= interval - 5

    def run_once(self, config: LearningConfig | None = None) -> dict[str, Any]:
        from .sources import closed_trades_from_mirror, drop_legacy_seen
        from .store import open_store
        now = _utc(self.now())
        open_store(self.settings, self.engine)          # carries a file-only lineage over on first use
        lineage = self.store.load(LINEAGE_ID)
        created = lineage is None
        agent = TradeLearningAgent.start(config or LearningConfig(), lineage_id=LINEAGE_ID, at=now) if created \
            else TradeLearningAgent(lineage)
        lin = agent.lineage
        since = _utc(lin.last_close_time) - timedelta(days=1) if lin.last_close_time else None
        trades = drop_legacy_seen(closed_trades_from_mirror(self.engine, since), lin.seen_tickets)
        before = lin.trades_observed
        events = agent.observe(trades)
        if created or events or lin.trades_observed != before:
            self.store.save(lin, checked_at=now)
        else:
            self.store.touch(LINEAGE_ID, now)
        return {"lineage": lin.id, "status": lin.status, "new_trades": lin.trades_observed - before,
                "trades_observed": lin.trades_observed, "events": [e.kind for e in events],
                "progress": progress(lin)["message"], "created": created}
