"""Module 10 Engine A: trading performance intelligence. Read-only; every figure is calculated on request from the stored
records (sources.py), so a correction in a source record is reflected at once and nothing needs rebuilding.

Environments are never mixed: every call is for ONE environment (BACKTEST, SIMULATION, DEMO or LIVE). Account-currency
figures are only combined across accounts that share a currency; R figures can be combined because they are unitless.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from sqlalchemy.engine import Engine

from aurum.monitoring import metrics as M
from aurum.monitoring.sources import ENVIRONMENTS, Loaded, Sources, mask, utc

DEFAULT_DAYS = 90
SERIES_LIMIT = 1500          # chart series are thinned to at most this many points (the first and last are kept)
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
SESSION_LABELS = {"asia": "Asian", "london": "London", "newyork": "New York",
                  "london-newyork overlap": "London/New York overlap", "off-hours": "Off-hours"}
DIMENSIONS: dict[str, Callable[[M.Trade, ZoneInfo], str | None]] = {
    "instrument": lambda t, z: t.symbol,
    "timeframe": lambda t, z: t.timeframe,
    "session": lambda t, z: SESSION_LABELS.get(t.session or "", t.session),
    "strategy": lambda t, z: t.strategy,
    "setup": lambda t, z: t.setup,
    "direction": lambda t, z: t.direction,
    "grade": lambda t, z: t.grade,
    "model": lambda t, z: t.model,
    "market_condition": lambda t, z: t.market_condition,
    "weekday": lambda t, z: WEEKDAYS[t.open_time.astimezone(z).weekday()],
    "entry_hour": lambda t, z: f"{t.open_time.astimezone(z).hour:02d}:00",
    "exit_hour": lambda t, z: f"{t.close_time.astimezone(z).hour:02d}:00",
    "origin": lambda t, z: t.origin,
    "account": lambda t, z: t.account,
}


class AnalyticsError(ValueError):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


@dataclass(frozen=True)
class Filters:
    since: datetime | None = None
    until: datetime | None = None
    environment: str = "DEMO"
    account: str | None = None            # a login, "all", or None = the account synced most recently
    instrument: str | None = None
    direction: str | None = None
    strategy: str | None = None
    setup: str | None = None
    timeframe: str | None = None
    session: str | None = None
    grade: str | None = None
    model: str | None = None
    origin: str | None = None             # aurum | external
    backtest_run: str | None = None

    def view(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v not in (None, "")}


def _thin(series: list[dict[str, Any]], limit: int = SERIES_LIMIT) -> list[dict[str, Any]]:
    if len(series) <= limit:
        return series
    step = math.ceil(len(series) / limit)
    return [*series[::step][:-1], series[-1]]


class Analytics:
    def __init__(self, engine: Engine, settings: Any, clock: Callable[[], datetime] | None = None):
        self.engine, self.settings = engine, settings
        self.src = Sources(engine)
        self.now = clock or (lambda: datetime.now(timezone.utc))
        self.tz = ZoneInfo(getattr(settings, "monitoring_report_timezone", None) or "Africa/Lagos")
        self._conf_cache: dict[str, float | None] = {}

    # ------------------------------------------------------------------------------------------- loading
    def normalise(self, f: Filters) -> Filters:
        env = (f.environment or "DEMO").upper()
        if env not in ENVIRONMENTS:
            raise AnalyticsError("INVALID_ENVIRONMENT", f"environment must be one of {', '.join(ENVIRONMENTS)}.")
        since = utc(f.since) or (utc(self.now()) - timedelta(days=DEFAULT_DAYS))
        until = utc(f.until)
        if until and until < since:
            raise AnalyticsError("INVALID_RANGE", "until is before since.")
        return replace(f, environment=env, since=since, until=until)

    def _login(self, f: Filters) -> int | None | str:
        if f.account in (None, ""):
            accts = [a for a in self.src.accounts() if a["environment"] == f.environment]
            return accts[0]["login"] if accts else None
        if f.account == "all":
            return "all"
        try:
            return int(f.account)
        except ValueError:
            raise AnalyticsError("INVALID_ACCOUNT", "account must be a login number or 'all'.") from None

    def trades(self, f: Filters) -> tuple[list[M.Trade], Loaded, int | None | str]:
        f = self.normalise(f)
        login: int | None | str = None
        if f.environment == "BACKTEST":
            loaded = self.src.backtest_trades(f.since, f.until, f.backtest_run)
        elif f.environment == "SIMULATION":
            loaded = self.src.simulated_trades(f.since, f.until)
        else:
            login = self._login(f)
            if login is None:
                loaded = Loaded(notes=[f"No {f.environment} account has been mirrored yet."])
            else:
                loaded = self.src.broker_trades(f.since, f.until, None if login == "all" else login)   # type: ignore[arg-type]
                loaded.trades = [t for t in loaded.trades if t.environment == f.environment]
        ts = loaded.trades
        sel = {"symbol": f.instrument, "direction": f.direction, "strategy": f.strategy, "setup": f.setup,
               "timeframe": f.timeframe, "grade": f.grade, "model": f.model, "origin": f.origin}
        for attr, want in sel.items():
            if want:
                ts = [t for t in ts if (getattr(t, attr) or "").lower() == want.lower()]
        if f.session:
            want = f.session.lower().replace(" ", "")
            keep = {"asia": {"asia"}, "london": {"london", "london-newyork overlap"},
                    "newyork": {"newyork", "london-newyork overlap"}, "overlap": {"london-newyork overlap"}}.get(want, {want})
            ts = [t for t in ts if t.session in keep]
        return ts, loaded, login

    @staticmethod
    def _currency_note(trades: list[M.Trade]) -> tuple[list[M.Trade], str | None]:
        """Account-currency figures are only added up within one currency."""
        cur = {t.currency for t in trades if t.pnl is not None}
        if len(cur) <= 1:
            return trades, None
        stripped = [replace(t, pnl=None) for t in trades]
        return stripped, (f"The selection spans accounts in {', '.join(sorted(c or '?' for c in cur))}: money figures are "
                          "not added across currencies. Choose one account; R figures are shown.")

    # ------------------------------------------------------------------------------------------- performance
    def performance(self, f: Filters) -> dict[str, Any]:
        f = self.normalise(f)
        ts, loaded, login = self.trades(f)
        ts, cur_note = self._currency_note(ts)
        stats = M.trade_statistics(ts)
        out: dict[str, Any] = {"filters": f.view(), "environment": f.environment,
                               "account": mask(login) if isinstance(login, int) else login,
                               "basis": "realised (closed trades only)", "calculation_version": M.CALCULATION_VERSION,
                               "reporting_timezone": str(self.tz), "statistics": stats,
                               "notes": [*loaded.notes, *([cur_note] if cur_note else [])],
                               "cumulative_r": _thin(M.cumulative_r(ts)), "r_distribution": M.r_distribution(ts),
                               "realised_curve": _thin(M.realised_curve(ts)),
                               "monthly": self._periods(ts, "month"), "weekly": self._periods(ts, "week")[-26:],
                               "daily": self._periods(ts, "day")[-60:],
                               "data_quality": self._quality(ts, loaded)}
        out["win_loss"] = [{"outcome": k, "trades": stats.get(v, 0)} for k, v in
                           (("Win", "winning_trades"), ("Loss", "losing_trades"), ("Breakeven", "breakeven_trades"))]
        out["durations"] = self._duration_buckets(ts)
        if isinstance(login, int):
            out["equity"] = self.equity(login, f.since, f.until)
        else:
            dd = M.drawdown([(p["time"], p["value"]) for p in M.realised_curve(ts)]) if ts and stats.get("net_profit") is not None else None
            out["equity"] = {"source": "realised P/L of the selection (no single account selected)",
                             "drawdown": {k: v for k, v in (dd or {}).items() if k != "series"} if dd else None}
        return out

    def _periods(self, ts: list[M.Trade], unit: str) -> list[dict[str, Any]]:
        agg: dict[str, dict[str, Any]] = {}
        for t in ts:
            local = t.close_time.astimezone(self.tz)
            key = (local.strftime("%Y-%m") if unit == "month" else local.date().isoformat() if unit == "day"
                   else f"{local.isocalendar()[0]}-W{local.isocalendar()[1]:02d}")
            a = agg.setdefault(key, {"period": key, "trades": 0, "net_profit": 0.0, "net_r": 0.0, "wins": 0,
                                     "has_cash": True, "has_r": False})
            a["trades"] += 1
            a["wins"] += 1 if M.outcome(t) == "WIN" else 0
            if t.pnl is None:
                a["has_cash"] = False
            else:
                a["net_profit"] += t.pnl
            if t.r is not None:
                a["net_r"] += t.r
                a["has_r"] = True
        rows = []
        for k in sorted(agg):
            a = agg[k]
            rows.append({"period": k, "trades": a["trades"], "win_rate": round(a["wins"] / a["trades"] * 100, 2),
                         "net_profit": round(a["net_profit"], 2) if a["has_cash"] else None,
                         "net_r": round(a["net_r"], 3) if a["has_r"] else None})
        return rows

    @staticmethod
    def _duration_buckets(ts: list[M.Trade]) -> list[dict[str, Any]]:
        edges = (("under 1 h", 1), ("1-4 h", 4), ("4-24 h", 24), ("1-3 days", 72), ("over 3 days", math.inf))
        counts = {name: 0 for name, _ in edges}
        for t in ts:
            for name, hi in edges:
                if t.duration_hours < hi:
                    counts[name] += 1
                    break
        return [{"bucket": k, "trades": v} for k, v in counts.items()]

    def _quality(self, ts: list[M.Trade], loaded: Loaded) -> dict[str, Any]:
        counts: dict[str, int] = defaultdict(int)
        for t in ts:
            for i in t.issues:
                counts[i] += 1
        return {"status": M.data_status(ts), "findings": loaded.issues[:50],
                "issues": [{"code": k, "trades": v, "explanation": ISSUE_TEXT.get(k, k)} for k, v in counts.items()]}

    # ------------------------------------------------------------------------------------------- equity
    def equity(self, login: int, since: datetime | None, until: datetime | None) -> dict[str, Any]:
        """Balance and equity curves and drawdown from the broker-confirmed account snapshots of ONE account. Deposits and
        withdrawals are taken out of the daily returns (they are not performance)."""
        snaps = self.src.snapshots(login, since, until)
        flows = self.src.cash_flows(login, since, until)
        if len(snaps) < 2:
            return {"account": mask(login), "points": len(snaps), "source": "account snapshots",
                    "reason": "Fewer than two account snapshots in the period: no equity curve or drawdown yet."}
        eq = M.drawdown([(t, e) for t, _, e in snaps])
        bal = M.drawdown([(t, b) for t, b, _ in snaps])
        gaps = [(b[0] - a[0]).total_seconds() / 3600 for a, b in zip(snaps, snaps[1:])]
        day_end: dict[date, float] = {}
        for t, _, e in snaps:
            day_end[t.astimezone(self.tz).date()] = e
        flow_by_day: dict[date, float] = defaultdict(float)
        for fl in flows:
            flow_by_day[fl["time"].astimezone(self.tz).date()] += fl["amount"]
        days = sorted(day_end)
        rets = []
        for a, b in zip(days, days[1:]):
            base = day_end[a]
            if base > 0:
                rets.append((day_end[b] - flow_by_day.get(b, 0.0)) / base - 1)
        returns = M.return_statistics(rets, eq.get("max_drawdown_pct"))
        net = snaps[-1][2] - snaps[0][2] - sum(fl["amount"] for fl in flows)
        return {
            "account": mask(login), "source": "account snapshots (broker-confirmed)", "points": len(snaps),
            "first_at": snaps[0][0], "last_at": snaps[-1][0], "start_equity": round(snaps[0][2], 2),
            "end_equity": round(snaps[-1][2], 2), "start_balance": round(snaps[0][1], 2), "end_balance": round(snaps[-1][1], 2),
            "deposits_withdrawals": round(sum(fl["amount"] for fl in flows), 2), "cash_flows": flows[-50:],
            "net_change_excluding_cash_flows": round(net, 2),
            "return_on_starting_equity_pct": round(net / snaps[0][2] * 100, 2) if snaps[0][2] > 0 else None,
            "largest_gap_hours": round(max(gaps), 1) if gaps else None,
            "gap_note": "Snapshots older than a week are kept hourly, so short dips between them are not seen."
            if gaps and max(gaps) >= 1 else None,
            "drawdown": {k: v for k, v in eq.items() if k != "series"},
            "balance_drawdown": {k: v for k, v in bal.items() if k != "series"},
            "recovery_factor": round(net / abs(eq["max_drawdown_abs"]), 2) if eq.get("max_drawdown_abs") else None,
            "returns": returns,
            "curve": _thin([{"time": t, "balance": round(b, 2), "equity": round(e, 2)} for t, b, e in snaps]),
            "drawdown_series": _thin(eq["series"]),
        }

    # ------------------------------------------------------------------------------------------- attribution
    def attribution(self, f: Filters, by: str) -> dict[str, Any]:
        if by not in DIMENSIONS:
            raise AnalyticsError("INVALID_DIMENSION", f"by must be one of {', '.join(DIMENSIONS)}.")
        f = self.normalise(f)
        ts, loaded, _ = self.trades(f)
        ts, note = self._currency_note(ts)
        key = DIMENSIONS[by]
        rows = M.group_statistics(ts, lambda t: key(t, self.tz), label="name")
        return {"filters": f.view(), "environment": f.environment, "by": by, "items": rows,
                "notes": [*loaded.notes, *([note] if note else [])],
                "caution": "Differences between groups with small samples are usually noise, not evidence of an edge."}

    def comparison(self, f: Filters) -> dict[str, Any]:
        """The same selection in every environment, side by side, in R (the only unit all four share)."""
        f = self.normalise(f)
        cols = []
        for env in ENVIRONMENTS:
            g = replace(f, environment=env, account="all" if env in ("DEMO", "LIVE") and f.account is None else f.account)
            try:
                ts, loaded, _ = self.trades(g)
            except AnalyticsError:
                ts, loaded = [], Loaded()
            st = M.trade_statistics(ts)
            cols.append({"environment": env, "trades": st["completed_trades"], "win_rate": st.get("win_rate"),
                         "net_r": st.get("net_r"), "expectancy_r": st.get("expectancy_r"),
                         "average_r": st.get("average_r"), "r_coverage": st.get("r_coverage"),
                         "max_drawdown_r": M._cum_drawdown(ts), "average_duration_hours": st.get("average_duration_hours"),
                         "average_slippage_points": M._avg([t.slippage_points for t in ts]),
                         "sample_sufficient": st["sample"]["sufficient"], "notes": loaded.notes})
        ref = {c["environment"]: c for c in cols}
        bt, demo = ref["BACKTEST"], ref["DEMO"]
        deterioration = None
        if bt["expectancy_r"] is not None and demo["expectancy_r"] is not None:
            deterioration = round(demo["expectancy_r"] - bt["expectancy_r"], 3)
        return {"filters": f.view(), "items": cols, "demo_minus_backtest_expectancy_r": deterioration,
                "caution": "Backtest and simulated results ignore spreads, commissions and real fills; neither demo nor "
                           "backtest results guarantee live performance."}

    def trade_list(self, f: Filters, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        ts, loaded, _ = self.trades(f)
        ts = sorted(ts, key=lambda t: t.close_time, reverse=True)
        return {"total": len(ts), "items": [{**t.__dict__, "outcome": M.outcome(t), "duration_hours": round(t.duration_hours, 2)}
                                            for t in ts[offset:offset + limit]], "notes": loaded.notes}

    # ------------------------------------------------------------------------------------------- portfolio
    def portfolio(self, logins: set[str] | None = None) -> dict[str, Any]:
        """``logins``: only these accounts (a person limited to some accounts); None = every account."""
        accts = [a for a in self.src.accounts() if logins is None or str(a["login"]) in logins]
        masked = {a["account"] for a in accts}
        positions = [p for p in self.src.open_positions() if logins is None or p["account"] in masked]
        expo: dict[str, dict[str, Any]] = {}
        for p in positions:
            e = expo.setdefault(f"{p['account']}|{p['symbol']}", {"account": p["account"], "symbol": p["symbol"],
                                                                  "long_volume": 0.0, "short_volume": 0.0, "positions": 0})
            e["positions"] += 1
            e["long_volume" if p["side"] == "BUY" else "short_volume"] += p["volume"]
        for e in expo.values():
            e["net_volume"] = round(e["long_volume"] - e["short_volume"], 4)
        pending = []
        try:
            from aurum.account.db_models import AccountOrder as O
            from aurum.database.connection import session_scope
            from sqlalchemy import select
            with session_scope(self.engine) as s:
                pending = [{"account": mask(o.login), "symbol": o.symbol, "type": o.order_type, "volume": o.volume,
                            "price": o.price, "placed_at": utc(o.placed_at)} for o in s.execute(select(O)).scalars()
                           if logins is None or str(o.login) in logins]
        except Exception:  # noqa: BLE001
            pass
        open_risk = self._open_risk()
        for a in accts:
            a.pop("login", None)
            a["unrealised_pnl"] = a.pop("floating_pnl", None)
        return {"accounts": accts, "open_positions": positions, "pending_orders": pending, "exposure": list(expo.values()),
                "aggregate_open_risk": open_risk,
                "note": "Balances of different accounts are never added together; each account is shown on its own."}

    def _open_risk(self) -> dict[str, Any]:
        """Approved risk of the positions AURUM opened that are still open (Module 07 approved risk amounts)."""
        try:
            from sqlalchemy import select

            from aurum.account.db_models import TradeRecord as T
            from aurum.approvals.db_models import ApprovalRequest as A
            from aurum.database.connection import session_scope
            from aurum.execution.db_models import ExecutionRequest as X
            with session_scope(self.engine) as s:
                open_keys = {(str(lg), str(pid)) for lg, pid in s.execute(
                    select(T.login, T.position_id).where(T.status == "open")).all()}
                linked = s.execute(select(A.risk_amount, A.symbol, X.account_login, X.position_id).join(
                    X, X.approval_id == A.approval_id).where(X.position_id.is_not(None))).all()
            rows = [r for r in linked if (str(r[2] or ""), str(r[3])) in open_keys]
            by: dict[str, float] = defaultdict(float)
            for amt, sym, _, _ in rows:
                if amt is not None:
                    by[sym] += float(amt)
            return {"total": round(sum(by.values()), 2), "by_symbol": {k: round(v, 2) for k, v in by.items()},
                    "positions": len(rows)}
        except Exception:  # noqa: BLE001
            return {"total": None, "by_symbol": {}, "positions": 0}

    # ------------------------------------------------------------------------------------------- AI intelligence
    def ai(self, f: Filters) -> dict[str, Any]:
        f = self.normalise(f)
        try:
            life = self.src.lifecycle(f.since, f.until)
        except Exception as exc:  # noqa: BLE001
            life = []
            note = f"Trade ideas could not be read ({type(exc).__name__})."
        else:
            note = None
        from aurum.monitoring.sources import STAGES
        counts = {s: 0 for s in STAGES}
        for r in life:
            counts[r["stage"]] += 1
        n = len(life)
        decided = n - counts["NO_APPROVAL_REQUEST"] - counts["AWAITING_APPROVAL"]
        risk_eligible = n - counts["NO_APPROVAL_REQUEST"] - counts["RISK_BLOCKED"]
        approved = sum(counts[s] for s in STAGES[STAGES.index("APPROVED_NOT_SENT"):])
        executed = counts["POSITION_OPEN"] + counts["COMPLETED"]
        sent = executed + counts["ORDER_RESTING"] + counts["ORDER_CANCELLED"] + counts["OUTCOME_UNRESOLVED"]

        def rate(a: int, b: int) -> float | None:
            return round(a / b * 100, 2) if b else None
        funnel = {"ideas": n, "stages": M.counts(counts, "stage", "ideas"), "approved": approved, "sent_to_broker": sent, "executed": executed,
                  "completed": counts["COMPLETED"], "open": counts["POSITION_OPEN"],
                  "conversion": {"risk_pass_rate": rate(risk_eligible, n - counts["NO_APPROVAL_REQUEST"]),
                                 "idea_to_approval_rate": rate(approved, risk_eligible - counts["AWAITING_APPROVAL"]),
                                 "approval_to_execution_rate": rate(executed, approved),
                                 "execution_to_completion_rate": rate(counts["COMPLETED"], executed),
                                 "limit_fill_rate": rate(executed, sent - counts["OUTCOME_UNRESOLVED"]) if sent else None},
                  "decided": decided}
        sim, _, _ = self.trades(replace(f, environment="SIMULATION"))
        buckets = []
        for lo in range(0, 100, 10):
            # Module 05's confidence is a score, not a probability: buckets show what happened, nothing is "calibrated".
            ts = [t for t in sim if t.trade_id.startswith("sim:") and self._confidence(t) is not None
                  and lo <= self._confidence(t) < lo + 10]                                    # type: ignore[operator]
            if ts:
                st = M.trade_statistics(ts)
                buckets.append({"confidence": f"{lo}-{lo + 10}", "trades": len(ts), "win_rate": st.get("win_rate"),
                                "expectancy_r": st.get("expectancy_r")})
        broker, _, _ = self.trades(replace(f, account="all"))
        return {"filters": f.view(), "funnel": funnel, "notes": [note] if note else [],
                "denominators": DENOMINATORS, "quality": self._ai_quality(f.since),
                "by_model_broker": M.group_statistics(broker, lambda t: t.model, "name"),
                "by_grade_simulated": M.group_statistics(sim, lambda t: t.grade, "name"),
                "by_grade_broker": M.group_statistics(broker, lambda t: t.grade, "name"),
                "confidence_buckets_simulated": buckets,
                "calibration": {"available": False,
                                "reason": "Module 05 supplies a 0-100 confidence score, not a calibrated probability, so no "
                                          "Brier score or reliability diagram is calculated. The buckets above only show "
                                          "what happened at each score."},
                "recent": sorted(life, key=lambda r: r["created_at"], reverse=True)[:50]}

    def _confidence(self, t: M.Trade) -> float | None:
        uid = t.trade_id.split(":", 1)[1]
        if uid not in self._conf_cache:
            self._conf_cache.update(self._confidences())
        return self._conf_cache.get(uid)

    def _confidences(self) -> dict[str, float | None]:
        try:
            from sqlalchemy import select

            from aurum.database.connection import session_scope
            from aurum.decision.db_models import TradeCandidate as C
            with session_scope(self.engine) as s:
                return {u: c for u, c in s.execute(select(C.candidate_uid, C.confidence)).all()}
        except Exception:  # noqa: BLE001
            return {}

    def _ai_quality(self, since: datetime | None) -> dict[str, Any]:
        try:
            from sqlalchemy import func, select

            from aurum.database.connection import session_scope
            from aurum.decision.db_models import CandidateAiReview as R, DecisionRun as D
            with session_scope(self.engine) as s:
                runs = dict(s.execute(select(D.status, func.count()).where(D.created_at >= since).group_by(D.status)).all())
                rev = s.execute(select(R.status, R.reason, R.model, R.latency_ms, R.cost_microusd, R.input_tokens,
                                       R.output_tokens, R.verdict).where(R.created_at >= since)).all()
        except Exception:  # noqa: BLE001
            return {"available": False}
        reviewed = [r for r in rev if r[0] == "reviewed"]
        reasons: dict[str, int] = defaultdict(int)
        for r in rev:
            if r[0] != "reviewed":
                reasons[r[1] or "unavailable"] += 1
        lat = [float(r[3]) for r in reviewed if r[3] is not None]
        return {"available": True, "decision_runs": {k: int(v) for k, v in runs.items()},
                "decision_success_rate": round((runs.get("ok", 0) + runs.get("no_setup", 0)) / sum(runs.values()) * 100, 2)
                if runs else None,
                "ai_reviews": len(rev), "ai_reviewed": len(reviewed), "unavailable_reasons": dict(reasons),
                "verdicts": {v: sum(1 for r in reviewed if r[7] == v) for v in ("agree", "caution", "reject")},
                "models": sorted({r[2] for r in reviewed if r[2]}),
                "median_latency_ms": M.percentile(lat, 50), "p95_latency_ms": M.percentile(lat, 95) if len(lat) >= 20 else None,
                "cost_usd": round(sum(r[4] or 0 for r in rev) / 1e6, 4),
                "tokens": {"input": sum(r[5] or 0 for r in rev), "output": sum(r[6] or 0 for r in rev)}}

    # ------------------------------------------------------------------------------------------- overview
    def overview(self, f: Filters) -> dict[str, Any]:
        p = self.performance(f)
        st = p["statistics"]
        eq = p.get("equity") or {}
        dd = eq.get("drawdown") or {}
        return {"environment": p["environment"], "account": p["account"], "filters": p["filters"],
                "cards": {"net_profit": st.get("net_profit"), "net_r": st.get("net_r"), "win_rate": st.get("win_rate"),
                          "profit_factor": st.get("profit_factor"), "expectancy": st.get("expectancy"),
                          "expectancy_r": st.get("expectancy_r"), "completed_trades": st["completed_trades"],
                          "max_drawdown_pct": dd.get("max_drawdown_pct"), "current_drawdown_pct": dd.get("current_drawdown_pct")},
                "sample": st["sample"], "data_quality": p["data_quality"]["status"], "notes": p["notes"],
                "equity_curve": eq.get("curve", []), "drawdown_series": eq.get("drawdown_series", []),
                "cumulative_r": p["cumulative_r"], "monthly": p["monthly"]}


DENOMINATORS = {
    "risk_pass_rate": "ideas that Module 06 did not block / ideas that reached Module 07",
    "idea_to_approval_rate": "ideas a person approved / ideas that passed Module 06 and were decided (still-waiting ideas "
                             "are left out)",
    "approval_to_execution_rate": "approved ideas whose limit order filled (position opened) / approved ideas",
    "execution_to_completion_rate": "positions closed / positions opened",
    "limit_fill_rate": "orders filled / orders sent whose outcome is known (resting, cancelled or filled)",
}

ISSUE_TEXT = {
    "MISSING_INITIAL_RISK": "No approved risk amount is known for the trade, so it has no R value.",
    "NOT_TRACED_TO_APPROVAL": "A trade on the account that AURUM did not send (opened by hand or by another tool).",
    "PARTIAL_FILL_RISK_SCALED": "Only part of the approved volume filled; the initial risk is the approved risk scaled by "
                                "the filled share (an estimate).",
    "OPEN_DISCREPANCY": "Module 09 reconciliation has an open discrepancy for this position.",
    "MISSING_CLOSE_PRICE": "The closing deal carries no price.",
    "INCONSISTENT_PNL": "The stored result differs from the sum of the position's broker deals.",
    "UNRESOLVED_EXECUTION": "The execution outcome is not known yet.",
}
