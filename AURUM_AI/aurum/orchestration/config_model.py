"""Non-secret orchestration configuration: seeded from ``config/orchestration.yaml`` as version 1, then changed only through
``PUT /orchestration/config`` (a new, audited, append-only version with a reason). Secrets are never part of it: they stay
in the environment, and a key that looks like a credential is refused."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from aurum.orchestration.catalogue import find_sensitive
from aurum.orchestration.retry import RetryPolicy
from aurum.orchestration.scheduler import zone


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DispatchCfg(_M):
    max_parallel: int = Field(5, ge=1, le=50)          # starting point for the demo; raise only after load testing
    batch_size: int = Field(50, ge=1, le=500)
    lease_seconds: int = Field(120, ge=10, le=3600)


class TimeoutCfg(_M):
    default_execution_seconds: int = Field(300, ge=10, le=24 * 3600)
    n8n_request_seconds: float = Field(10, gt=0, le=120)
    module_request_seconds: float = Field(10, gt=0, le=120)


class CallbackCfg(_M):
    max_skew_seconds: int = Field(300, ge=30, le=3600)
    signature_required: bool = False                  # when true, unsigned callbacks are refused even with a valid token
    max_output_bytes: int = Field(65536, ge=1024, le=1_048_576)


class EventCfg(_M):
    delivery_max_attempts: int = Field(6, ge=1, le=20)
    retention_days: int = Field(30, ge=1, le=3650)
    bridge_sources: list[Literal["module_06", "module_07"]] = ["module_06", "module_07"]
    allowed_webhook_hosts: list[str] = ["localhost", "127.0.0.1", "host.docker.internal", "n8n", "aurum-n8n"]


class SchedulingCfg(_M):
    timezone: str = "Africa/Lagos"
    catch_up: Literal["latest", "skip"] = "latest"     # after downtime: run the most recent missed slot once, or none

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        zone(v)
        return v


class HealthCfg(_M):
    interval_seconds: int = Field(60, ge=15, le=3600)
    history_days: int = Field(7, ge=1, le=90)
    degraded_failure_rate: float = Field(0.5, gt=0, le=1)
    min_executions_for_rate: int = Field(4, ge=1, le=1000)
    event_lag_warn_seconds: int = Field(300, ge=10)


class AlertCfg(_M):
    dead_letter_warn: int = Field(1, ge=1)
    failure_rate_warn: float = Field(0.25, gt=0, le=1)


class ModuleCfg(_M):
    base_url: str | None = None
    timeout: float | None = Field(None, gt=0, le=120)
    enabled: bool = True


class MarketMonitoringCfg(_M):
    """WF08-01 Market Monitoring Scheduler. ``enabled`` is its backend-enforced off switch: when false the monitoring API
    tells the workflow to stop before it checks or requests anything (pausing the workflow in the registry also works)."""
    enabled: bool = True
    symbols: list[str] = ["EURUSD", "GBPUSD", "XAUUSD", "US30"]
    timeframes: list[Literal["D1", "H4", "H1", "M15", "M5"]] = ["D1", "H4", "H1", "M15", "M5"]
    settle_seconds: int = Field(60, ge=0, le=3600)         # wait after a candle closes so Module 01 has stored it
    stale_factor: float = Field(3.0, ge=1.0, le=100.0)     # a closed candle older than factor x period is reported stale
    request_event: Literal["ai.analysis.requested", "technical.analysis.requested"] = "ai.analysis.requested"
    require_module_01_data: bool = True                     # stop when Module 01 has stored no candles at all

    @field_validator("symbols")
    @classmethod
    def _symbols(cls, v: list[str]) -> list[str]:
        out = [str(x).strip().upper() for x in v if str(x).strip()]
        if not out or len(set(out)) != len(out):
            raise ValueError("market_monitoring.symbols must be a non-empty list without duplicates.")
        return out

    @field_validator("timeframes")
    @classmethod
    def _timeframes(cls, v: list[str]) -> list[str]:
        if not v or len(set(v)) != len(v):
            raise ValueError("market_monitoring.timeframes must be a non-empty list without duplicates.")
        return v


class MarketAnalysisCfg(_M):
    """WF08-02 Market Analysis Orchestrator. ``enabled`` is its backend-enforced off switch. The workflow never analyses
    anything itself: it asks this backend to run Module 05 for each symbol that has unanswered analysis requests."""
    enabled: bool = True
    ai_review: bool = True                                   # let Module 05 use its AI reviewer when one is configured
    coalesce: bool = True                                    # one WF08-02 run per WF08-01 run, not one per request event
    lookback_hours: int = Field(72, ge=1, le=720)            # how far back unanswered requests are still honoured
    max_symbols_per_run: int = Field(8, ge=1, le=50)
    required_timeframes: list[Literal["D1", "H4", "H1", "M15", "M5"]] = ["H1"]   # closed candles needed before analysing
    max_data_age_hours: float = Field(120, gt=0, le=2000)    # newest required candle older than this is reported stale
    block_when_stale: bool = False                           # true = do not analyse a symbol whose data is stale


class TradeOpportunityCfg(_M):
    """WF08-03 Trade Opportunity Processor. ``enabled`` is its backend-enforced off switch. The workflow never judges a
    trade: it hands each new Module 05 idea to Module 06, which alone makes the risk decision."""
    enabled: bool = True
    coalesce: bool = True                                    # one WF08-03 run per WF08-02 run, not one per analysis event
    max_ideas_per_run: int = Field(20, ge=1, le=200)


class ApprovalNotificationCfg(_M):
    """WF08-04 Human Approval Notification. ``enabled`` is its backend-enforced off switch. The workflow hands each idea
    that passed Module 06 to Module 07, which opens the approval request and notifies the reviewers."""
    enabled: bool = True
    coalesce: bool = True                                    # one WF08-04 run per WF08-03 run, not one per risk event
    max_ideas_per_run: int = Field(20, ge=1, le=200)


class ApprovalResponseCfg(_M):
    """WF08-05 Approval Response Handler. ``enabled`` is its backend-enforced off switch. The workflow verifies and
    records each Module 07 outcome (approved, rejected, expired, ...); it changes no approval."""
    enabled: bool = True
    max_responses_per_run: int = Field(20, ge=1, le=200)
    lookback_hours: int = Field(72, ge=1, le=24 * 90)        # outcomes older than this are not picked up by a sweep
    # Give Module 07's expiry pass a turn on every Module 08 worker tick. Only for hosts that run no Module 07 worker
    # (a serverless deployment); Module 07 still decides what expires.
    expire_overdue_requests: bool = False


class TradeHandoffCfg(_M):
    """WF08-06 Approved Trade Handoff. ``enabled`` is its backend-enforced off switch. The workflow verifies and records
    the execution requests Module 07 creates; it sends no order and creates no request."""
    enabled: bool = True
    max_handoffs_per_run: int = Field(20, ge=1, le=200)
    lookback_hours: int = Field(72, ge=1, le=24 * 90)


class TradeMonitoringCfg(_M):
    """WF08-07 Trade Monitoring Orchestrator. ``enabled`` is its backend-enforced off switch. The workflow records each
    change of a position Module 07 holds and notifies the dashboard; it takes no trade-management action."""
    enabled: bool = True
    max_trades_per_run: int = Field(50, ge=1, le=500)
    stale_after_seconds: int = Field(300, ge=30, le=86400)   # a position record older than this is reported as stale
    closed_lookback_hours: int = Field(72, ge=1, le=24 * 90) # how long a close may wait to be recorded
    notify_dashboard: bool = True                             # false = record only


class ErrorRecoveryCfg(_M):
    """WF08-08 Error Handling and Recovery. ``enabled`` is its backend-enforced off switch. The workflow records failed
    runs and escalates those that are not being retried; retries themselves stay with the core's retry policy."""
    enabled: bool = True
    max_errors_per_run: int = Field(20, ge=1, le=200)
    lookback_hours: int = Field(72, ge=1, le=24 * 90)
    notify_dashboard: bool = True                             # false = record only


class HealthWatchdogCfg(_M):
    """WF08-09 System Health Watchdog. ``enabled`` is its backend-enforced off switch. It reads and reports only."""
    enabled: bool = True
    market_data_stale_minutes: int = Field(30, ge=5, le=1440)   # newest stored candle older than this = stale
    account_stale_minutes: int = Field(60, ge=5, le=1440)       # newest account snapshot older than this = stale
    database_slow_ms: int = Field(2000, ge=50, le=60000)
    notify_dashboard: bool = True                               # false = record only


class InformationUpdatesCfg(_M):
    """WF08-10 News and COT Update Scheduler. ``enabled`` is its backend-enforced off switch. Each source is refreshed
    when due: COT after the CFTC publishes, the calendar more often while a high-importance event is near."""
    enabled: bool = True
    calendar_refresh_hours: int = Field(6, ge=1, le=72)
    calendar_event_refresh_minutes: int = Field(60, ge=15, le=720)  # while a high-importance event is near
    event_window_hours: int = Field(12, ge=1, le=72)
    calendar_stale_hours: int = Field(36, ge=6, le=240)         # last successful calendar download older = stale
    news_refresh_minutes: int = Field(60, ge=15, le=1440)
    news_stale_hours: int = Field(24, ge=2, le=240)
    macro_refresh_hours: int = Field(24, ge=6, le=168)
    macro_stale_hours: int = Field(72, ge=12, le=720)
    macro_budget_seconds: int = Field(30, ge=5, le=300)         # one call starts no new macro part after this
    macro_alert_unused_failures: bool = False                   # false = a bank/series no traded instrument uses is not alerted
    cot_retry_hours: int = Field(3, ge=1, le=48)                # CFTC not published yet / failed: try again after
    cot_backfill_years: float = Field(4, ge=1, le=10)           # history fetched the first time a report family runs
    retry_after_minutes: int = Field(30, ge=5, le=1440)
    notify_dashboard: bool = True                               # false = record only


class OrchestrationConfig(_M):
    retry: dict[str, Any] = Field(default_factory=dict)
    dispatch: DispatchCfg = DispatchCfg()
    timeouts: TimeoutCfg = TimeoutCfg()
    callbacks: CallbackCfg = CallbackCfg()
    events: EventCfg = EventCfg()
    scheduling: SchedulingCfg = SchedulingCfg()
    health: HealthCfg = HealthCfg()
    alerts: AlertCfg = AlertCfg()
    modules: dict[str, ModuleCfg] = Field(default_factory=dict)
    market_monitoring: MarketMonitoringCfg = MarketMonitoringCfg()
    market_analysis: MarketAnalysisCfg = MarketAnalysisCfg()
    trade_opportunities: TradeOpportunityCfg = TradeOpportunityCfg()
    approval_notifications: ApprovalNotificationCfg = ApprovalNotificationCfg()
    approval_responses: ApprovalResponseCfg = ApprovalResponseCfg()
    trade_handoff: TradeHandoffCfg = TradeHandoffCfg()
    trade_monitoring: TradeMonitoringCfg = TradeMonitoringCfg()
    error_recovery: ErrorRecoveryCfg = ErrorRecoveryCfg()
    health_watchdog: HealthWatchdogCfg = HealthWatchdogCfg()
    information_updates: InformationUpdatesCfg = InformationUpdatesCfg()

    @field_validator("retry")
    @classmethod
    def _retry(cls, v: dict[str, Any]) -> dict[str, Any]:
        return RetryPolicy.from_dict(v).as_dict()

    @field_validator("modules")
    @classmethod
    def _modules(cls, v: dict[str, ModuleCfg]) -> dict[str, ModuleCfg]:
        allowed = {f"module_{i:02d}" for i in range(1, 11)}
        bad = set(v) - allowed
        if bad:
            raise ValueError(f"Unknown modules {sorted(bad)}; use module_01 ... module_10.")
        return v

    def retry_policy(self) -> RetryPolicy:
        return RetryPolicy.from_dict(self.retry)

    def dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def parse_config(data: dict[str, Any]) -> OrchestrationConfig:
    leak = find_sensitive(data, "config")
    if leak:
        raise ValueError(f"Secrets are not part of the orchestration configuration ({leak}); set them in the environment.")
    return OrchestrationConfig.model_validate(data)


def load_file(path: Path) -> OrchestrationConfig:
    if not path.exists():
        return OrchestrationConfig()
    return parse_config(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
