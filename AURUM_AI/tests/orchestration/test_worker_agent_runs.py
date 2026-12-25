"""The Module 08 worker keeps the analysis agents' stored results current: Module 03's multi-timeframe analysis
(Market Structure and ICT/SMC agents, Module 10's module_03 health) and Module 05's strategy evaluation (backtest).
Both read stored candles only; nothing is traded."""
from __future__ import annotations

import dataclasses
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from pydantic import SecretStr

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "analysis"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_multi_timeframe import _m15, _resample, _store  # noqa: E402

from aurum.analysis.config import AnalysisConfig  # noqa: E402
from aurum.analysis.services.analysis_service import TechnicalAnalysisService  # noqa: E402
from aurum.api.system_queries import SystemQueries  # noqa: E402
from aurum.config import Settings  # noqa: E402
from aurum.database.connection import engine_from_settings, init_database  # noqa: E402
from aurum.database.repository import Repository  # noqa: E402
from aurum.decision.repository import DecisionRepository  # noqa: E402
from aurum.orchestration import agent_runs as ar  # noqa: E402
from aurum.orchestration.agent_runs import AgentRuns  # noqa: E402
from aurum.orchestration.worker import Worker  # noqa: E402


class Clock:
    def __init__(self, t: datetime):
        self.t = t

    def __call__(self) -> datetime:
        return self.t


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("agents")
    settings = Settings(_env_file=None, database_url=f"sqlite:///{(tmp / 'a.db').as_posix()}", data_dir=tmp / "data",
                        log_dir=tmp / "logs", aurum_admin_api_key=SecretStr("k" * 24), enabled_instruments=["EURUSD"])
    engine = engine_from_settings(settings)
    init_database(engine)
    m15 = _m15()
    for tf, rule in (("M15", None), ("H1", "1h"), ("H4", "4h"), ("D1", "1D")):
        _store(Repository(engine), "EURUSD", tf, m15 if rule is None else _resample(m15, rule))
    base = AnalysisConfig(min_candles=30)
    cfg = dataclasses.replace(base, multi_timeframe=dataclasses.replace(base.multi_timeframe, timeframes=("D1", "H4", "H1", "M15")))
    tech = TechnicalAnalysisService(settings, engine, cfg)
    last_candle = m15["ts_utc"].max().to_pydatetime()
    return NS(settings=settings, engine=engine, tech=tech, last=last_candle)


class FakeDecision:
    def __init__(self, engine):
        self.calls = []
        self.repo = DecisionRepository(engine)

    def backtest(self, start, end, symbols, template=None, progress=None):
        from aurum.decision.backtest.metrics import report
        self.calls.append((start, end, symbols))
        rep = report([], 0.5, 10_000, None, 30)
        uid = self.repo.save_backtest("fp", symbols, start, end, None, rep, [])
        return {**rep, "run": {"id": uid, "symbols": symbols, "from": start, "to": end}}


def runs(w, clock, decision=None):
    return AgentRuns(w.engine, w.settings, clock=clock, technical=w.tech, decision=decision)


def now() -> datetime:
    return datetime.now(timezone.utc)        # stored run times are wall-clock times, so the step's clock is too


def test_analysis_is_stored_when_none_exists_and_not_repeated_while_no_candles_arrive(world):
    a = runs(world, Clock(now()))
    assert a.analysis_due() == ["EURUSD"]
    out = a.analysis_snapshot()
    assert [x["symbol"] for x in out["analysed"]] == ["EURUSD"] and not out["failed"]
    stored = world.tech.store.runs("EURUSD")
    assert any(r["run_type"] == "confluence" for r in stored) and any(r["run_type"] == "timeframe" for r in stored)
    assert runs(world, Clock(now() + timedelta(minutes=5))).analysis_due() == []           # within the interval
    assert runs(world, Clock(now() + timedelta(hours=3))).analysis_due() == []             # no candles since: closed


def test_analysis_is_due_again_once_the_interval_passed_and_new_candles_arrived(world):
    runs(world, Clock(now())).analysis_snapshot(["EURUSD"])
    later = now() + timedelta(seconds=world.settings.analysis_snapshot_interval_seconds)
    assert runs(world, Clock(later)).analysis_due() == []
    fresh = _m15(200).tail(1).copy()
    fresh["ts_utc"] = (later - timedelta(minutes=15)).replace(second=0, microsecond=0)
    _store(Repository(world.engine), "EURUSD", "M15", fresh)
    assert runs(world, Clock(later)).analysis_due() == ["EURUSD"]


def test_analysis_budget_defers_instead_of_overrunning(world, monkeypatch):
    monkeypatch.setattr(ar, "ANALYSIS_BUDGET_SECONDS", -1.0)
    out = runs(world, Clock(world.last)).analysis_snapshot(["EURUSD"])
    assert out["deferred"] == ["EURUSD"] and out["analysed"] == []


def test_a_failing_instrument_is_reported_not_raised(world):
    out = runs(world, Clock(world.last)).analysis_snapshot(["NOPE"])
    assert "NOPE" in out["failed"]


def test_market_structure_and_smc_agents_report_the_stored_run(world):
    runs(world, Clock(now())).analysis_snapshot(["EURUSD"])
    agents = {a["id"]: a for a in SystemQueries(world.engine, world.settings).agents()}
    for aid in ("structure", "smc"):
        assert agents[aid]["status"] == "completed" and agents[aid]["lastExecution"]


def test_strategy_evaluation_backtests_one_instrument_ending_at_its_newest_candle(world):
    fake = FakeDecision(world.engine)
    clock = Clock(now())
    a = runs(world, clock, fake)
    assert a.evaluation_due() == "EURUSD"
    out = a.strategy_evaluation()
    start, end, symbols = fake.calls[0]
    newest = a.newest_candles()["EURUSD"]
    assert symbols == ["EURUSD"] and end == newest.replace(minute=0, second=0) and end - start == timedelta(hours=24)
    assert out["evaluated"] == "EURUSD" and out["trades"] == 0
    assert a.evaluation_due() is None                                                       # evaluated just now
    clock.t += timedelta(hours=world.settings.strategy_evaluation_interval_hours)
    assert a.evaluation_due() == "EURUSD"
    agent = {x["id"]: x for x in SystemQueries(world.engine, world.settings).agents()}["strategy"]
    assert agent["status"] == "completed" and "EURUSD" in agent["lastResult"] and "simulated trades" in agent["lastResult"]


def test_the_worker_can_leave_the_strategy_evaluation_out(h, monkeypatch):
    monkeypatch.setattr(AgentRuns, "analysis_due", lambda self: [])
    monkeypatch.setattr(AgentRuns, "evaluation_due", lambda self: "EURUSD")
    monkeypatch.setattr(AgentRuns, "strategy_evaluation", lambda self: {"evaluated": "EURUSD"})
    assert "strategy_evaluation" not in Worker(h.svc, strategy_evaluation=False).tick()
    assert Worker(h.svc).tick()["strategy_evaluation"] == {"evaluated": "EURUSD"}


def test_vercel_serves_the_strategy_evaluation_from_its_own_300_second_function():
    import json
    root = Path(__file__).resolve().parents[2]
    cfg = json.loads((root / "vercel.json").read_text())
    assert cfg["functions"]["api/index.py"]["maxDuration"] == 60
    assert cfg["functions"]["api/evaluate.py"]["maxDuration"] == 300
    first = cfg["rewrites"][0]
    assert first == {"source": "/api/v1/orchestration/worker/strategy-evaluation", "destination": "/api/evaluate.py"}
    assert "from index import app" in (root / "api" / "evaluate.py").read_text()


# ---- the worker runs them (Module 08 harness)
def test_worker_runs_both_steps_when_due_and_skips_them_when_switched_off(h, monkeypatch):
    seen = []
    monkeypatch.setattr(AgentRuns, "analysis_due", lambda self: ["EURUSD"])
    monkeypatch.setattr(AgentRuns, "analysis_snapshot", lambda self: seen.append("a") or {"analysed": [{"symbol": "EURUSD"}]})
    monkeypatch.setattr(AgentRuns, "evaluation_due", lambda self: "EURUSD")
    monkeypatch.setattr(AgentRuns, "strategy_evaluation", lambda self: seen.append("s") or {"evaluated": "EURUSD"})
    out = Worker(h.svc).tick()
    assert out["analysis_snapshot"]["analysed"] and "strategy_evaluation" not in out     # never both in one tick
    order = list(out)
    if "monitoring" in out:                                     # Module 10 reads what these steps stored
        assert order.index("analysis_snapshot") < order.index("monitoring")
    monkeypatch.setattr(AgentRuns, "analysis_due", lambda self: [])
    out = Worker(h.svc).tick()
    assert out["strategy_evaluation"]["evaluated"] == "EURUSD" and "analysis_snapshot" not in out
    monkeypatch.setattr(h.svc.settings, "analysis_snapshot_enabled", False)
    monkeypatch.setattr(h.svc.settings, "strategy_evaluation_enabled", False)
    monkeypatch.setattr(AgentRuns, "analysis_due", lambda self: ["EURUSD"])
    out = Worker(h.svc).tick()
    assert "analysis_snapshot" not in out and "strategy_evaluation" not in out and seen == ["a", "s"]


def test_a_failing_agent_step_does_not_stop_the_others(h, monkeypatch):
    monkeypatch.setattr(AgentRuns, "analysis_due", lambda self: ["EURUSD"])
    monkeypatch.setattr(AgentRuns, "evaluation_due", lambda self: None)

    def boom(self):
        raise RuntimeError("candles unavailable")
    monkeypatch.setattr(AgentRuns, "analysis_snapshot", boom)
    out = Worker(h.svc).tick()
    assert "error" in out["analysis_snapshot"] and "schedule" in out and "strategy_evaluation" not in out
