"""Module 08 worker steps that keep the analysis agents' stored results current.

Module 03 (technical analysis) and Module 05's backtester only store a run when someone asks them to (the CLI, or an
admin API call). Module 05's live decision runs compute the analysis they need in memory, so on a hosted deployment
nothing was ever stored and the Market Structure, ICT/SMC and Strategy Evaluation agents (and Module 10's module_03
health) stayed idle. These two steps ask the modules to store their own runs on a schedule. They call each module's
public service unchanged and add no analysis logic of their own:

* ``analysis_snapshot``  - Module 03 ``analyze_confluence(persist=True)`` for each enabled instrument whose last stored
                           run is older than ``ANALYSIS_SNAPSHOT_INTERVAL_SECONDS`` and that received candles since then
                           (a closed market adds no identical runs). Stops starting new instruments after
                           ``ANALYSIS_BUDGET_SECONDS``.
* ``strategy_evaluation`` - Module 05 ``backtest`` of ONE instrument per pass (the one evaluated longest ago) over its last
                           ``STRATEGY_EVALUATION_HOURS`` (default 8) of stored history, ending at its newest stored candle. Each
                           instrument is evaluated once per ``STRATEGY_EVALUATION_INTERVAL_HOURS``. Skipped when the tick
                           has already used ``STRATEGY_START_LIMIT_SECONDS``, so the hosted 60-second limit holds; the next
                           tick picks it up because "due" is read from the database.

Both read stored candles only. Nothing here talks to MT5 or the broker, and nothing places, approves or changes a trade:
backtests are simulations on stored history.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from aurum.config import Settings
from aurum.database.connection import session_scope

log = logging.getLogger(__name__)

ANALYSIS_BUDGET_SECONDS = 10.0
STRATEGY_START_LIMIT_SECONDS = 15.0
# A candle is stamped with its open time and stored a little after it closes: one this close to the last analysis may be
# newer data than that analysis saw. Older than this, the market has not moved since (closed market, stopped feed).
CANDLE_SLACK = timedelta(minutes=15)


def _utc(t: datetime | None) -> datetime | None:
    if t is None:
        return None
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


def _iso(t: datetime | None) -> str | None:
    t = _utc(t)
    return t.isoformat().replace("+00:00", "Z") if t else None


class AgentRuns:
    def __init__(self, engine: Engine, settings: Settings, clock: Callable[[], datetime] | None = None,
                 technical: Any = None, decision: Any = None):
        self.engine = engine
        self.settings = settings
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._technical = technical
        self._decision = decision

    # ------------------------------------------------------------------ module services (built only when needed)
    def technical(self) -> Any:
        if self._technical is None:
            from aurum.analysis.services.analysis_service import TechnicalAnalysisService
            self._technical = TechnicalAnalysisService(self.settings, self.engine)
        return self._technical

    def decision(self) -> Any:
        if self._decision is None:
            from aurum.decision.service import DecisionService
            self._decision = DecisionService(self.settings, self.engine)
        return self._decision

    def symbols(self) -> list[str]:
        configured = self.technical().instruments
        return [s for s in self.settings.enabled_instruments if s in configured] or list(configured)

    def newest_candles(self) -> dict[str, datetime]:
        """Newest stored candle time per symbol (any timeframe)."""
        from aurum.database.models import Instrument, MarketCandle
        with session_scope(self.engine) as s:
            rows = s.execute(select(Instrument.symbol, func.max(MarketCandle.ts_utc))
                             .join(Instrument, Instrument.id == MarketCandle.instrument_id).group_by(Instrument.symbol)).all()
        return {sym: _utc(ts) for sym, ts in rows if ts is not None}

    # ------------------------------------------------------------------ Module 03 snapshot
    def last_analysis(self) -> dict[str, datetime]:
        """When each symbol's multi-timeframe (confluence) analysis was last stored."""
        from aurum.analysis.services.db_models import TaAnalysisRun as T
        with session_scope(self.engine) as s:
            rows = s.execute(select(T.symbol, func.max(T.generated_at)).where(T.run_type == "confluence")
                             .group_by(T.symbol)).all()
        return {sym: _utc(ts) for sym, ts in rows}

    def analysis_due(self) -> list[str]:
        """Symbols whose stored analysis is older than the interval and that have candles newer than that analysis."""
        try:
            now, interval = self.clock(), timedelta(seconds=self.settings.analysis_snapshot_interval_seconds)
            last, newest, symbols = self.last_analysis(), self.newest_candles(), self.symbols()
        except Exception:  # noqa: BLE001 - Module 01/03 tables missing: nothing to analyse
            log.warning("Analysis snapshot check failed", exc_info=True)
            return []
        due = []
        for sym in symbols:
            at, data = last.get(sym), newest.get(sym)
            if data is None:
                continue
            if at is None or (now - at >= interval - timedelta(seconds=5) and data >= at - CANDLE_SLACK):
                due.append(sym)
        return sorted(due, key=lambda x: last.get(x) or datetime.min.replace(tzinfo=timezone.utc))

    def analysis_snapshot(self, symbols: list[str] | None = None) -> dict[str, Any]:
        symbols = self.analysis_due() if symbols is None else symbols
        started, out = time.monotonic(), {"analysed": [], "failed": {}, "deferred": []}
        for sym in symbols:
            if time.monotonic() - started > ANALYSIS_BUDGET_SECONDS:
                out["deferred"].append(sym)
                continue
            try:
                rep = self.technical().analyze_confluence(sym, persist=True)
                out["analysed"].append({"symbol": sym, "bias": rep.score.bias, "score": rep.score.score,
                                        "grade": rep.score.grade})
            except Exception as exc:  # noqa: BLE001 - one instrument failing must not stop the others
                log.warning("Analysis snapshot failed", extra={"symbol": sym, "error": type(exc).__name__})
                out["failed"][sym] = f"{type(exc).__name__}: {exc}"[:200]
        out["seconds"] = round(time.monotonic() - started, 2)
        return out

    # ------------------------------------------------------------------ Module 05 strategy evaluation
    def last_evaluation(self) -> dict[str, datetime]:
        """When each symbol last had a single-instrument backtest stored."""
        from aurum.decision.db_models import BacktestRun as B
        since = self.clock() - timedelta(hours=self.settings.strategy_evaluation_interval_hours * 2)
        out: dict[str, datetime] = {}
        with session_scope(self.engine) as s:
            for symbols, created in s.execute(select(B.symbols, B.created_at).where(B.created_at >= since)).all():
                if isinstance(symbols, list) and len(symbols) == 1:
                    at = _utc(created)
                    if at and (symbols[0] not in out or at > out[symbols[0]]):
                        out[symbols[0]] = at
        return out

    def evaluation_due(self) -> str | None:
        """The symbol evaluated longest ago, when its last evaluation is older than the interval."""
        try:
            now = self.clock()
            interval = timedelta(hours=self.settings.strategy_evaluation_interval_hours)
            last, newest, symbols = self.last_evaluation(), self.newest_candles(), self.symbols()
        except Exception:  # noqa: BLE001 - Module 05 tables missing: nothing to evaluate
            log.warning("Strategy evaluation check failed", exc_info=True)
            return None
        stale = [s for s in symbols if s in newest and (s not in last or now - last[s] >= interval - timedelta(minutes=1))]
        stale.sort(key=lambda s: last.get(s) or datetime.min.replace(tzinfo=timezone.utc))
        return stale[0] if stale else None

    def strategy_evaluation(self, symbol: str | None = None, tick_started: float | None = None) -> dict[str, Any]:
        if tick_started is not None and time.monotonic() - tick_started > STRATEGY_START_LIMIT_SECONDS:
            return {"deferred": "the tick is already busy; the next tick evaluates"}
        symbol = symbol or self.evaluation_due()
        if symbol is None:
            return {"evaluated": None}
        newest = self.newest_candles().get(symbol)
        if newest is None:
            return {"evaluated": None, "reason": f"no stored candles for {symbol}"}
        end = newest.replace(minute=0, second=0, microsecond=0)
        begin = end - timedelta(hours=self.settings.strategy_evaluation_hours)
        started = time.monotonic()
        rep = self.decision().backtest(begin, end, [symbol])
        m = rep.get("metrics") or {}
        return {"evaluated": symbol, "from": _iso(begin), "to": _iso(end), "run": (rep.get("run") or {}).get("id"),
                "trades": m.get("totalTrades"), "win_rate": m.get("winRate"),
                "seconds": round(time.monotonic() - started, 2)}
