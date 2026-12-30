"""Module 08 background worker. One loop; each step is independent (a failing step is logged, the others still run).

Each tick (default every 10 s):
1. bridge   - copy new Module 06 / Module 07 outbox events into the event store (read-only on their tables);
2. deliver  - deliver due events to subscriptions (trigger workflows or POST signed webhooks), with retries;
3. schedule - fire due schedule slots (each slot once, enforced by a unique row);
4. dispatch - send queued and retry-pending executions to n8n within the concurrency limit;
5. timeouts - reconcile or time out executions that passed their deadline;
6. health   - integration checks and workflow health, every ``health.interval_seconds`` (measured from the last stored
              check, so it holds for a fresh worker per tick too).

Step ``signal_outcomes`` (every 5 minutes): Module 05's outcome labelling - whether each AI signal reached its entry
and then its target or stop, from stored M5 candles. Hypothetical results for the AI Signals page; nothing is traded.

Step ``signal_posts`` (each pass, only with TELEGRAM_SIGNALS_ENABLED): replies under each idea posted to the Telegram
channel once Module 05's outcome labels say its entry was reached or it ended (TP, SL, expiry), and the weekly scorecard
on Sunday from 18:00 UTC (aurum/orchestration/signal_posts.py). Read-only broadcast; nothing is approved or traded.

Step ``history_merge`` (hourly, and as soon as yesterday is not merged yet): the end-of-day merge of every MT5
account's closed trades into the bot's overall trade history (aurum/account/history.py). It re-merges the last three
finished days so trades synced late are included. Reads stored rows only; MT5 is never contacted.

Step ``learning`` (every LEARNING_INTERVAL_SECONDS, default 5 minutes, measured from the lineage's last pass; off with
LEARNING_ENABLED=false or before migration 0021): the Trade Learning Agent (aurum/learning/runner.py) reads the account
mirror's closed trades, advances its learn -> trial -> replicate/terminate cycle and stores the lineage in
``learning_lineages``. It reads trades only and never places, modifies or closes one.

Optional step ``backup_prices``: the cloud backup price feed (aurum/collectors/backup_prices.py), only when
TWELVE_DATA_API_KEY is set. It fetches nothing while the MT5 PC is sending prices.

Optional step ``broker_feed``: the cloud broker feed (aurum/collectors/broker_feed.py), only when
MARKET_DATA_BACKEND=metaapi with METAAPI_TOKEN and METAAPI_ACCOUNT_ID set. It reads the MT5 DEMO account through MetaApi
(prices, account mirror, candles every COLLECTION_INTERVAL_SECONDS), so no Windows PC is needed. Read-only.

Step ``execution`` (first, every tick): Module 09 (aurum/execution/service.py). Takes Module 07's execution hand-offs,
checks each again and, only when EXECUTION_MODE=demo, sends it to the allow-listed DEMO account; reconciles uncertain
outcomes and synchronises the positions it opened. With EXECUTION_MODE=off it only reconciles orders already in flight.

Step ``analysis_snapshot`` (when due, default every 15 minutes per instrument while candles arrive; off with
ANALYSIS_SNAPSHOT_ENABLED=false): stores Module 03's multi-timeframe analysis for each enabled instrument, so the Market
Structure and ICT/SMC agents and Module 10's module_03 health have runs to report. Step ``strategy_evaluation`` (one
instrument per pass, each once per STRATEGY_EVALUATION_INTERVAL_HOURS, default 24; off with
STRATEGY_EVALUATION_ENABLED=false): Module 05's backtest of that instrument over its last STRATEGY_EVALUATION_HOURS
(default 24) of stored history, for the Strategy Evaluation agent. It runs in a resident worker's pass (never in the
same pass as a snapshot) but not in the hosted HTTP tick, whose 60-second limit it would pass: there an hourly timer calls
``POST /orchestration/worker/strategy-evaluation``, served by its own function with a 300-second limit. Both live in
aurum/orchestration/agent_runs.py, read stored candles only and place nothing.

Step ``monitoring`` (every MONITORING_INTERVAL_SECONDS, default 5 minutes, measured from the last stored health record;
off with MONITORING_ENABLED=false): Module 10 (aurum/monitoring/service.py). Judges each module's health from what it
stored, records the health history, evaluates the alert rules and writes the previous day's report once. It writes only
Module 10's own tables and never touches an order, an approval or a risk setting.

Optional step ``fork_sync`` (every tick, after the other steps but health): merges upstream's deploy branch into the fork that Vercel deploys
from (aurum/orchestration/fork_sync.py), only when FORK_SYNC_TOKEN and FORK_SYNC_REPO are set. GitHub only.

Optional step 0, ``approval_expiry``: Module 07's own expiry pass, only when ``approval_responses.expire_overdue_requests``
is on (hosts that run no Module 07 worker).

Recovery after a restart needs no special step: queued work is picked up by its status and due time; an execution that
was claimed but whose dispatch result was never recorded reaches its deadline and is reconciled or timed out - never
silently re-sent unless the workflow deduplicates by execution id.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from aurum.orchestration.service import OrchestrationService

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, service: OrchestrationService, strategy_evaluation: bool = True):
        """``strategy_evaluation=False``: leave the strategy backtest to its own call (the hosted tick, which has a
        60-second limit, does; ``POST /orchestration/worker/strategy-evaluation`` runs it with a 300-second limit)."""
        self.svc = service
        self.strategy_evaluation = strategy_evaluation
        self._last_health = 0.0

    def tick(self, *, force_health: bool = False) -> dict[str, Any]:
        self.svc.ensure_ready()
        out: dict[str, Any] = {}
        steps = [("bridge", self.svc.bridge_sources), ("deliver", self.svc.deliver_due),
                 ("schedule", self.svc.run_due_schedules), ("dispatch", self.svc.dispatch_due),
                 ("timeouts", self.svc.sweep_timeouts)]
        if self.svc.config().approval_responses.expire_overdue_requests:
            steps.insert(0, ("approval_expiry", self._approval_expiry))      # before the bridge, so its events go out now
        if self._outcomes_due():
            steps.append(("signal_outcomes", self._signal_outcomes))        # what each AI signal did in the market
        if getattr(self.svc.settings, "telegram_signals_enabled", False):
            steps.append(("signal_posts", self._signal_posts))              # after outcomes: replies under channel posts
        if self._history_merge_due():
            steps.append(("history_merge", self._history_merge))           # each account's day -> the bot's history
        st = self.svc.settings
        if getattr(st, "learning_enabled", True) and self._learning_due():
            steps.append(("learning", self._learning))                      # after history_merge, before Module 10
        if getattr(st, "backup_prices_enabled", False) and getattr(st, "twelve_data_api_key", None) is not None:
            steps.insert(0, ("backup_prices", self._backup_prices))         # before schedules, so WF08-01 sees the candles
        from aurum.collectors.broker_feed import enabled as broker_feed_enabled
        if broker_feed_enabled(st):
            steps.insert(0, ("broker_feed", self._broker_feed))             # first: fresh broker prices idle the backup feed
        # Module 09 first: an approved trade should not wait behind the feeds. It returns at once when there is nothing
        # to check, send or reconcile, and stops starting new requests after EXECUTION_BUDGET_SECONDS.
        steps.insert(0, ("execution", self._execution))
        agents = self._agent_runs()
        snapshot = getattr(st, "analysis_snapshot_enabled", False) and self._due(lambda: bool(agents.analysis_due()))
        if snapshot:
            steps.append(("analysis_snapshot", agents.analysis_snapshot))  # after the feeds: it reads their candles
        if (self.strategy_evaluation and not snapshot and getattr(st, "strategy_evaluation_enabled", False)
                and self._due(lambda: bool(agents.evaluation_due()))):
            steps.append(("strategy_evaluation", agents.strategy_evaluation))  # never in the same pass as a snapshot
        if getattr(st, "monitoring_enabled", False) and self._monitoring_due():
            steps.append(("monitoring", self._monitoring))                  # after the feeds: it reads what they stored
        from aurum.orchestration.fork_sync import enabled as fork_sync_enabled
        if fork_sync_enabled(st):
            steps.append(("fork_sync", self._fork_sync))                    # after the feeds: GitHub only
        if force_health or self._health_due(self.svc.config().health.interval_seconds):
            steps += [("health", self.svc.check_all), ("workflow_health", self.svc.evaluate_workflow_health)]
            self._last_health = time.monotonic()
        for name, fn in steps:
            try:
                out[name] = fn()
            except Exception as exc:  # noqa: BLE001 - one failing step must not stop the others
                log.exception("Module 08 worker step failed", extra={"step": name})
                out[name] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
        return out

    OUTCOME_INTERVAL_SECONDS = 300

    def _outcomes_due(self) -> bool:
        """Every 5 minutes, measured from the last stored outcome (works with a fresh worker per tick too)."""
        try:
            from sqlalchemy import func, select

            from aurum.decision.db_models import CandidateOutcome
            from aurum.orchestration.repository import utc
            with self.svc.repo.read() as s:
                last = s.execute(select(func.max(CandidateOutcome.updated_at))).scalar()
            return last is None or (utc(self.svc.now()) - utc(last)).total_seconds() >= self.OUTCOME_INTERVAL_SECONDS - 5
        except Exception:  # noqa: BLE001 - Module 05 tables missing: nothing to label
            return False

    def _signal_outcomes(self) -> dict[str, Any]:
        """Module 05's own outcome labelling: for each signal not yet resolved, did price reach the entry, then the
        target or the stop? Hypothetical (AURUM places no trades); read from stored M5 candles."""
        from aurum.decision.service import DecisionService
        return DecisionService(self.svc.settings, self.svc.repo.engine).update_outcomes()

    def _signal_posts(self) -> dict[str, Any]:
        """Replies under each idea posted to the Telegram channel (entry reached, TP / SL hit, expired) from Module 05's
        outcome labels, and the Sunday scorecard (docs/module08/SIGNAL_POSTS.md). Read-only on every module."""
        from aurum.orchestration.signal_posts import SignalFollowups
        return SignalFollowups(self.svc.settings, self.svc.repo.engine).run()

    def _history(self) -> Any:
        from aurum.account.history import BotHistory
        return BotHistory(self.svc.repo.engine, self.svc.settings)

    def _history_merge_due(self) -> bool:
        try:
            return self._history().merge_due(self.svc.now())
        except Exception:  # noqa: BLE001 - tables not migrated yet or a bad HISTORY_DAY_TIMEZONE: the step reports it
            log.warning("History merge check failed", exc_info=True)
            return False

    def _history_merge(self) -> dict[str, Any]:
        return self._history().merge_recent(self.svc.now())

    def _learning_runner(self) -> Any:
        from aurum.learning.runner import LearningRunner
        return LearningRunner(self.svc.repo.engine, self.svc.settings, clock=self.svc.now)

    def _learning_due(self) -> bool:
        try:
            return self._learning_runner().due()
        except Exception:  # noqa: BLE001 - table not migrated yet: nothing to run
            return False

    def _learning(self) -> dict[str, Any]:
        return self._learning_runner().run_once()

    def _backup_prices(self) -> dict[str, Any]:
        from aurum.collectors.backup_prices import feed_from_settings
        return feed_from_settings(self.svc.repo.engine, self.svc.settings).run()

    def _broker_feed(self) -> dict[str, Any]:
        from aurum.collectors.broker_feed import feed_from_settings
        return feed_from_settings(self.svc.repo.engine, self.svc.settings).run()

    def _execution(self) -> dict[str, Any]:
        from aurum.execution.service import ExecutionService
        return ExecutionService(self.svc.repo.engine, self.svc.settings).run_once()

    def _agent_runs(self) -> Any:
        from aurum.orchestration.agent_runs import AgentRuns
        return AgentRuns(getattr(self.svc.repo, "engine", None), self.svc.settings, clock=lambda: self.svc.now())

    @staticmethod
    def _due(check: Any) -> bool:
        try:
            return check()
        except Exception:  # noqa: BLE001 - module tables missing or not configured: the step is not due
            log.warning("Worker step due-check failed", exc_info=True)
            return False

    def _monitoring_service(self) -> Any:
        from aurum.monitoring.service import MonitoringService
        return MonitoringService(self.svc.repo.engine, self.svc.settings, clock=self.svc.now)

    def _monitoring_due(self) -> bool:
        try:
            return self._monitoring_service().due(int(getattr(self.svc.settings, "monitoring_interval_seconds", 300)))
        except Exception:  # noqa: BLE001 - Module 10 tables not migrated yet
            return False

    def _monitoring(self) -> dict[str, Any]:
        return self._monitoring_service().run_once()

    def _fork_sync(self) -> dict[str, Any]:
        from aurum.orchestration.fork_sync import sync_fork
        return sync_fork(self.svc.settings)

    def _approval_expiry(self) -> dict[str, Any]:
        from aurum.orchestration.approval_responses import ApprovalResponseHandler
        return ApprovalResponseHandler(self.svc).expire_overdue()

    def _health_due(self, interval: float) -> bool:
        """Due when the last stored integration check is older than the interval. Read from the database, not from this
        object, so a host that starts a fresh worker for every tick (a serverless function) still keeps the interval."""
        if self._last_health and time.monotonic() - self._last_health < interval:
            return False
        try:
            from sqlalchemy import func, select

            from aurum.orchestration.db_models import OrchHealthCheck
            from aurum.orchestration.repository import utc
            with self.svc.repo.read() as s:
                last = s.execute(select(func.max(OrchHealthCheck.checked_at))).scalar()
            return last is None or (utc(self.svc.now()) - utc(last)).total_seconds() >= interval - 5
        except Exception:  # noqa: BLE001 - when in doubt, check
            return True

    def run_forever(self, interval: float, stop: Any = None) -> None:
        log.info("Module 08 worker started", extra={"interval": interval, "environment": self.svc.env})
        while stop is None or not stop.is_set():
            started = time.monotonic()
            result = self.tick()
            busy = {k: v for k, v in result.items() if v and v != {"claimed": 0}}
            log.info("Module 08 worker tick", extra={"result": busy})
            time.sleep(max(0.5, interval - (time.monotonic() - started)))
