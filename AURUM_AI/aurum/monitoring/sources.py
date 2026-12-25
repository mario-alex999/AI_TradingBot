"""Module 10 data ingestion: reads the records Modules 05-09 and the account mirror already store and normalises them.

Read-only. Nothing here writes to, or changes, another module's table.

Sources and what each is the authority for:

* Broker results (DEMO / LIVE): ``trade_records`` - positions rebuilt by the account mirror from every stored MT5 deal of
  the position (``account_deals``), so partial fills and partial closes are already summed and a deal is never counted
  twice (deals are keyed by account + ticket). This is the only source of actual profit and loss.
* The trace from idea to position: ``trade_ideas`` (Module 07 intake of Module 05 ideas) -> ``approval_requests``
  (Module 06 risk decision and approved risk, Module 07 decision) -> ``execution_requests`` (Module 09) -> the broker
  position (``position_id`` + account login). Identifiers are never assumed to be interchangeable: each hop uses the
  column the owning module stores.
* Classification: ``trade_candidates`` (Module 05 grade, setup template, market condition) and
  ``candidate_ai_reviews`` (the AI model). Missing classification stays missing ("Unclassified").
* BACKTEST: ``backtest_trades`` (Module 05 backtester; results in R only).
* SIMULATION: ``candidate_outcomes`` (Module 05's hypothetical labelling of every signal from stored candles; R only).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from aurum.database.connection import session_scope
from aurum.monitoring.metrics import Trade

log = logging.getLogger(__name__)

ENVIRONMENTS = ("BACKTEST", "SIMULATION", "DEMO", "LIVE")


def utc(t: datetime | None) -> datetime | None:
    if t is None:
        return None
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


def mask(login: Any) -> str | None:
    """Account logins are shown masked, as Module 09 does: only the last three digits."""
    if login in (None, ""):
        return None
    s = str(login)
    return ("•" * max(0, len(s) - 3)) + s[-3:]


def f(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def environment_of(trade_mode: str | None) -> str:
    """MT5 trade mode -> Module 10 environment. CONTEST accounts are demo money."""
    return "LIVE" if (trade_mode or "").upper() == "REAL" else "DEMO"


@dataclass
class Loaded:
    trades: list[Trade] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)       # data quality findings
    notes: list[str] = field(default_factory=list)                   # sources that could not be read


def _session(t: datetime) -> str:
    from aurum.learning.features import session_of
    return session_of(t)


class Sources:
    def __init__(self, engine: Engine):
        self.engine = engine

    # ------------------------------------------------------------------------------------------- accounts
    def accounts(self) -> list[dict[str, Any]]:
        """Every account the mirror has a snapshot for, with its environment (from the broker's trade mode)."""
        from aurum.account.db_models import AccountSnapshot as S
        try:
            with session_scope(self.engine) as s:
                last = dict(s.execute(select(S.login, func.max(S.captured_at)).group_by(S.login)).all())
                rows = []
                for login, at in last.items():
                    snap = s.execute(select(S).where(S.login == login, S.captured_at == at)).scalars().first()
                    rows.append({"login": int(login), "account": mask(login), "currency": snap.currency if snap else None,
                                 "environment": environment_of(snap.trade_mode if snap else None),
                                 "trade_mode": snap.trade_mode if snap else None, "last_snapshot_at": utc(at),
                                 "balance": snap.balance if snap else None, "equity": snap.equity if snap else None,
                                 "margin": snap.margin if snap else None, "free_margin": snap.margin_free if snap else None,
                                 "margin_level": snap.margin_level if snap else None,
                                 "floating_pnl": snap.profit if snap else None, "leverage": snap.leverage if snap else None})
            return sorted(rows, key=lambda r: r["last_snapshot_at"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        except Exception as exc:  # noqa: BLE001 - the account mirror tables may not exist on this database
            log.debug("Accounts unavailable", extra={"error": type(exc).__name__})
            return []

    def snapshots(self, login: int, since: datetime | None, until: datetime | None) -> list[tuple[datetime, float, float]]:
        """(time, balance, equity) from the broker-confirmed account snapshots."""
        from aurum.account.db_models import AccountSnapshot as S
        q = select(S.captured_at, S.balance, S.equity).where(S.login == login)
        if since:
            q = q.where(S.captured_at >= since)
        if until:
            q = q.where(S.captured_at <= until)
        with session_scope(self.engine) as s:
            return [(utc(t), b, e) for t, b, e in s.execute(q.order_by(S.captured_at)).all()]   # type: ignore[misc]

    def cash_flows(self, login: int, since: datetime | None, until: datetime | None) -> list[dict[str, Any]]:
        """Deposits, withdrawals and other balance operations, kept apart from trading results."""
        from aurum.account.db_models import AccountDeal as D
        from aurum.account.deals import CANCELED_TYPES, CASH_KINDS, TRADE_TYPES
        q = select(D).where(D.login == login, D.type.not_in(TRADE_TYPES + CANCELED_TYPES))
        if since:
            q = q.where(D.ts_utc >= since)
        if until:
            q = q.where(D.ts_utc <= until)
        with session_scope(self.engine) as s:
            return [{"ticket": d.ticket, "time": utc(d.ts_utc), "kind": CASH_KINDS.get(d.type, f"type_{d.type}"),
                     "amount": round(sum(v or 0.0 for v in (d.profit, d.swap, d.commission, d.fee)), 2), "comment": d.comment}
                    for d in s.execute(q.order_by(D.ts_utc)).scalars()]

    def open_positions(self, login: int | None = None) -> list[dict[str, Any]]:
        from aurum.account.db_models import TradeRecord as T
        q = select(T).where(T.status == "open")
        if login is not None:
            q = q.where(T.login == login)
        links = self._execution_links()
        with session_scope(self.engine) as s:
            return [{"account": mask(t.login), "position_id": str(t.position_id), "symbol": t.symbol, "side": t.side.upper(),
                     "volume": t.volume, "open_time": utc(t.open_time), "open_price": t.open_price,
                     "stop_loss": t.stop_loss, "take_profit": t.take_profit, "pnl_so_far": t.pnl,
                     "origin": "aurum" if (str(t.login), str(t.position_id)) in links else "external"}
                    for t in s.execute(q.order_by(T.open_time)).scalars()]

    # ------------------------------------------------------------------------------------------- traces
    def _execution_links(self) -> dict[tuple[str, str], Any]:
        """(account login, position id) -> the Module 09 request that opened that position."""
        try:
            from aurum.execution.db_models import ExecutionRequest as X
            with session_scope(self.engine) as s:
                rows = s.execute(select(X).where(X.kind == "trade", X.position_id.is_not(None))).scalars().all()
                s.expunge_all()
            return {(str(r.account_login or ""), str(r.position_id)): r for r in rows}
        except Exception:  # noqa: BLE001 - Module 09 not migrated
            return {}

    def _approvals(self, ids: set[str]) -> dict[str, Any]:
        if not ids:
            return {}
        from aurum.approvals.db_models import ApprovalRequest as A
        with session_scope(self.engine) as s:
            rows = s.execute(select(A).where(A.approval_id.in_(ids))).scalars().all()
            s.expunge_all()
        return {r.approval_id: r for r in rows}

    def classification(self, idea_ids: set[str]) -> dict[str, dict[str, Any]]:
        """idea id -> Module 05 classification (grade, setup template, market condition, AI model)."""
        if not idea_ids:
            return {}
        out: dict[str, dict[str, Any]] = {}
        try:
            from aurum.approvals.db_models import TradeIdea as I
            from aurum.decision.db_models import CandidateAiReview as R, TradeCandidate as C
            with session_scope(self.engine) as s:
                refs = dict(s.execute(select(I.idea_id, I.source_ref).where(I.idea_id.in_(idea_ids))).all())
                uids = {v for v in refs.values() if v}
                cands = {c.candidate_uid: c for c in s.execute(select(C).where(C.candidate_uid.in_(uids))).scalars()} if uids else {}
                models: dict[str, str] = {}
                if uids:
                    for uid, model, prompt in s.execute(select(R.candidate_uid, R.model, R.prompt_version).where(
                            R.candidate_uid.in_(uids), R.status == "reviewed").order_by(R.created_at)).all():
                        models[uid] = f"{model} (prompt {prompt})" if model else f"prompt {prompt}"
                for idea_id, uid in refs.items():
                    c = cands.get(uid) if uid else None
                    out[idea_id] = {"grade": c.grade if c else None, "setup": c.template if c else None,
                                    "market_condition": c.market_condition if c else None,
                                    "model": models.get(uid) if uid else None,
                                    "confidence": c.confidence if c else None}
        except Exception as exc:  # noqa: BLE001 - Module 05 tables missing: classification stays unknown
            log.debug("Classification unavailable", extra={"error": type(exc).__name__})
        return out

    def _open_discrepancy_refs(self) -> set[str]:
        try:
            from aurum.execution.db_models import ExecutionDiscrepancy as D
            with session_scope(self.engine) as s:
                return {str(r) for r in s.execute(select(D.ref).where(D.resolved.is_(False))).scalars()}
        except Exception:  # noqa: BLE001
            return set()

    def _points(self) -> dict[str, float]:
        """symbol -> point size from the newest stored instrument specification."""
        try:
            from aurum.database.models import Instrument, InstrumentSpec as P
            with session_scope(self.engine) as s:
                latest = select(P.instrument_id, func.max(P.captured_at).label("at")).group_by(P.instrument_id).subquery()
                rows = s.execute(select(Instrument.symbol, P.point).join(P, P.instrument_id == Instrument.id).join(
                    latest, (latest.c.instrument_id == P.instrument_id) & (latest.c.at == P.captured_at))).all()
            return {sym: pt for sym, pt in rows if pt}
        except Exception:  # noqa: BLE001
            return {}

    def _deal_sums(self, keys: set[tuple[int, int]]) -> dict[tuple[int, int], float]:
        """Net amount of every stored deal per (login, position): the integrity check of the rebuilt positions."""
        if not keys:
            return {}
        from aurum.account.db_models import AccountDeal as D
        logins = {k[0] for k in keys}
        with session_scope(self.engine) as s:
            rows = s.execute(select(D.login, D.position_id, func.sum(func.coalesce(D.profit, 0) + func.coalesce(D.swap, 0)
                                                                    + func.coalesce(D.commission, 0) + func.coalesce(D.fee, 0)))
                             .where(D.login.in_(logins), D.position_id.is_not(None)).group_by(D.login, D.position_id)).all()
        return {(int(a), int(b)): float(c or 0) for a, b, c in rows if (int(a), int(b)) in keys}

    # ------------------------------------------------------------------------------------------- broker trades
    def broker_trades(self, since: datetime | None = None, until: datetime | None = None,
                      login: int | None = None) -> Loaded:
        """Closed broker positions (by close time), each traced back to its approval where AURUM sent it."""
        out = Loaded()
        try:
            from aurum.account.db_models import AccountSnapshot as S, TradeRecord as T
            q = select(T).where(T.status == "closed", T.close_time.is_not(None))
            if since:
                q = q.where(T.close_time >= since)
            if until:
                q = q.where(T.close_time <= until)
            if login is not None:
                q = q.where(T.login == login)
            with session_scope(self.engine) as s:
                recs = s.execute(q.order_by(T.close_time)).scalars().all()
                s.expunge_all()
                modes = {}
                for lg in {r.login for r in recs}:
                    snap = s.execute(select(S.trade_mode, S.currency).where(S.login == lg)
                                     .order_by(S.captured_at.desc()).limit(1)).first()
                    modes[lg] = (snap[0], snap[1]) if snap else (None, None)
        except Exception as exc:  # noqa: BLE001
            out.notes.append(f"Broker trade records could not be read ({type(exc).__name__}).")
            return out
        links = self._execution_links()
        approvals = self._approvals({x.approval_id for x in links.values() if x.approval_id})
        cls = self.classification({x.trade_idea_id for x in links.values() if x.trade_idea_id})
        disc = self._open_discrepancy_refs()
        points = self._points()
        legs_per_position: dict[tuple[int, int], int] = {}
        for r in recs:
            legs_per_position[(r.login, r.position_id)] = legs_per_position.get((r.login, r.position_id), 0) + 1
        sums = self._deal_sums({k for k, n in legs_per_position.items() if n == 1})
        for r in recs:
            issues: list[str] = []
            x = links.get((str(r.login), str(r.position_id)))
            a = approvals.get(x.approval_id) if x is not None and x.approval_id else None
            c = cls.get(x.trade_idea_id, {}) if x is not None and x.trade_idea_id else {}
            risk = None
            if a is not None and a.risk_amount is not None and a.risk_amount > 0:
                risk = float(a.risk_amount)
                approved_vol, filled = f(a.position_size), f(x.executed_volume) if x is not None else None
                if approved_vol and filled and filled < approved_vol - 1e-9:
                    # Only part of the approved volume was filled: the risk actually taken is that share of the approved
                    # risk (the stop distance is unchanged). Flagged as an estimate.
                    risk *= filled / approved_vol
                    issues.append("PARTIAL_FILL_RISK_SCALED")
            elif x is not None:
                issues.append("MISSING_INITIAL_RISK")
            if x is None:
                issues += ["NOT_TRACED_TO_APPROVAL", "MISSING_INITIAL_RISK"]
            if r.close_price is None:
                issues.append("MISSING_CLOSE_PRICE")
            if str(r.position_id) in disc or (x is not None and x.client_id in disc):
                issues.append("OPEN_DISCREPANCY")
            key = (r.login, r.position_id)
            if key in sums and abs(sums[key] - (r.pnl or 0.0)) > 0.011:
                issues.append("INCONSISTENT_PNL")
                out.issues.append({"code": "INCONSISTENT_PNL", "severity": "HIGH", "ref": f"position {r.position_id}",
                                   "account": mask(r.login), "detail": f"Stored result {r.pnl:.2f} differs from the sum of "
                                                                      f"its broker deals {sums[key]:.2f}."})
            slip = None
            if x is not None and x.fill_price is not None and x.requested_price is not None and points.get(r.symbol):
                diff = float(x.fill_price) - float(x.requested_price)
                adverse = diff if r.side == "buy" else -diff
                slip = round(adverse / points[r.symbol], 1)
            mode, currency = modes.get(r.login, (None, None))
            open_t, close_t = utc(r.open_time), utc(r.close_time)
            out.trades.append(Trade(
                trade_id=f"{r.login}:{r.id}", symbol=r.symbol, direction=r.side.upper(), open_time=open_t,   # type: ignore[arg-type]
                close_time=close_t, pnl=float(r.pnl or 0.0),                                               # type: ignore[arg-type]
                r=(float(r.pnl or 0.0) / risk) if risk else None, initial_risk=risk,
                planned_rr=f(a.risk_reward) if a is not None else None, environment=environment_of(mode),
                account=mask(r.login), currency=currency, origin="aurum" if x is not None else "external",
                strategy=(a.strategy if a is not None else None) or r.strategy, setup=c.get("setup"),
                timeframe=a.timeframe if a is not None else None, grade=c.get("grade"),
                market_condition=c.get("market_condition"), model=c.get("model"), session=_session(open_t),       # type: ignore[arg-type]
                volume=r.volume, slippage_points=slip, issues=tuple(dict.fromkeys(issues))))
        return out

    # ------------------------------------------------------------------------------------------- BACKTEST / SIMULATION
    def backtest_trades(self, since: datetime | None = None, until: datetime | None = None,
                        run_uid: str | None = None) -> Loaded:
        out = Loaded()
        try:
            from aurum.decision.db_models import BacktestRun as BR, BacktestTrade as BT
            with session_scope(self.engine) as s:
                if run_uid is None:
                    run_uid = s.execute(select(BR.run_uid).order_by(BR.created_at.desc()).limit(1)).scalar()
                if run_uid is None:
                    out.notes.append("No backtest has been run.")
                    return out
                q = select(BT).where(BT.run_uid == run_uid, BT.result.in_(("tp", "sl")))
                rows = s.execute(q).scalars().all()
                s.expunge_all()
        except Exception as exc:  # noqa: BLE001
            out.notes.append(f"Backtest results could not be read ({type(exc).__name__}).")
            return out
        for b in rows:
            close = utc(b.resolved_at) or utc(b.as_of)
            if (since and close < since) or (until and close > until):      # type: ignore[operator]
                continue
            out.trades.append(Trade(trade_id=f"bt:{b.id}", symbol=b.symbol, direction="BUY" if b.direction == "long" else "SELL",
                                    open_time=utc(b.as_of), close_time=close, pnl=None, r=b.r_multiple,   # type: ignore[arg-type]
                                    initial_risk=None, environment="BACKTEST", origin="backtest", strategy=b.template,
                                    setup=b.template, timeframe=b.timeframe, session=b.session or _session(utc(b.as_of)),  # type: ignore[arg-type]
                                    model="rule-based"))
        out.notes.append(f"Backtest run {run_uid}.")
        return out

    def simulated_trades(self, since: datetime | None = None, until: datetime | None = None) -> Loaded:
        """Module 05's hypothetical outcome of every signal whose entry was reached (from stored candles). Nothing was
        traded; spreads, commissions and fills are not modelled."""
        out = Loaded()
        try:
            from aurum.decision.db_models import CandidateOutcome as O, TradeCandidate as C
            q = select(C, O).join(O, O.candidate_uid == C.candidate_uid).where(
                O.filled.is_(True), O.result.in_(("tp", "sl")), O.r_multiple.is_not(None), O.resolved_at.is_not(None))
            if since:
                q = q.where(O.resolved_at >= since)
            if until:
                q = q.where(O.resolved_at <= until)
            with session_scope(self.engine) as s:
                rows = s.execute(q).all()
                s.expunge_all()
        except Exception as exc:  # noqa: BLE001
            out.notes.append(f"Simulated outcomes could not be read ({type(exc).__name__}).")
            return out
        for c, o in rows:
            opened = utc(o.filled_at) or utc(c.as_of)
            out.trades.append(Trade(trade_id=f"sim:{c.candidate_uid}", symbol=c.symbol,
                                    direction="BUY" if c.direction == "long" else "SELL", open_time=opened,   # type: ignore[arg-type]
                                    close_time=utc(o.resolved_at), pnl=None, r=o.r_multiple,                 # type: ignore[arg-type]
                                    planned_rr=c.risk_reward, environment="SIMULATION", origin="simulation",
                                    strategy=c.template, setup=c.template, timeframe=c.timeframe, grade=c.grade,
                                    market_condition=c.market_condition, session=_session(opened),          # type: ignore[arg-type]
                                    mfe_r=o.mfe_r, mae_r=o.mae_r))
        return out

    # ------------------------------------------------------------------------------------------- lifecycle
    def lifecycle(self, since: datetime | None = None, until: datetime | None = None) -> list[dict[str, Any]]:
        """One row per trade idea created in the window: how far it got, with every identifier on the way."""
        from aurum.approvals.db_models import ApprovalRequest as A, TradeIdea as I
        with session_scope(self.engine) as s:
            q = select(I)
            if since:
                q = q.where(I.created_at >= since)
            if until:
                q = q.where(I.created_at <= until)
            ideas = s.execute(q.order_by(I.created_at)).scalars().all()
            ids = [i.idea_id for i in ideas]
            reqs: dict[str, Any] = {}
            if ids:
                for a in s.execute(select(A).where(A.idea_id.in_(ids)).order_by(A.created_at)).scalars():
                    reqs[a.idea_id] = a                                    # the latest request of the idea wins
            s.expunge_all()
        execs: dict[str, Any] = {}
        try:
            from aurum.execution.db_models import ExecutionRequest as X
            aids = [a.approval_id for a in reqs.values()]
            if aids:
                with session_scope(self.engine) as s:
                    for x in s.execute(select(X).where(X.approval_id.in_(aids), X.kind == "trade")).scalars():
                        execs[x.approval_id] = x
                    s.expunge_all()
        except Exception:  # noqa: BLE001 - Module 09 not migrated
            pass
        positions: dict[tuple[str, str], str] = {}
        try:
            from aurum.account.db_models import TradeRecord as T
            keys = {(str(x.account_login or ""), str(x.position_id)) for x in execs.values() if x.position_id}
            if keys:
                with session_scope(self.engine) as s:
                    for lg, pid, st in s.execute(select(T.login, T.position_id, T.status).where(
                            T.position_id.in_([int(k[1]) for k in keys if k[1].isdigit()]))).all():
                        positions[(str(lg), str(pid))] = st
        except Exception:  # noqa: BLE001
            pass
        rows = []
        for i in ideas:
            a = reqs.get(i.idea_id)
            x = execs.get(a.approval_id) if a is not None else None
            pos = positions.get((str(x.account_login or ""), str(x.position_id))) if x is not None and x.position_id else None
            rows.append({"idea_id": i.idea_id, "created_at": utc(i.created_at), "symbol": i.symbol, "timeframe": i.timeframe,
                         "strategy": i.strategy, "idea_status": i.status,
                         "approval_id": a.approval_id if a else None, "approval_status": a.status if a else None,
                         "risk_assessment_id": a.risk_assessment_id if a else None,
                         "risk_decision": a.risk_decision if a else None, "direction": a.direction if a else None,
                         "execution_request_id": x.execution_request_id if x else None,
                         "execution_status": x.status if x else None, "broker_order_id": x.broker_order_id if x else None,
                         "position_id": x.position_id if x else None, "position_status": pos,
                         "stage": stage(a, x, pos)})
        return rows


# The furthest point a trade idea reached. Exactly one per idea; the order is the order of the journey.
STAGES = ("NO_APPROVAL_REQUEST", "RISK_BLOCKED", "AWAITING_APPROVAL", "REJECTED_BY_PERSON", "EXPIRED_BEFORE_DECISION",
          "CANCELLED_OR_INVALIDATED", "APPROVED_NOT_SENT", "EXECUTION_REJECTED", "ORDER_RESTING", "ORDER_CANCELLED",
          "OUTCOME_UNRESOLVED", "POSITION_OPEN", "COMPLETED")


def stage(a: Any, x: Any, position_status: str | None) -> str:
    if a is None:
        return "NO_APPROVAL_REQUEST"
    if a.risk_decision in ("BLOCK", "ERROR") and a.status not in ("APPROVED", "EXECUTION_PENDING", "EXECUTION_SUBMITTED",
                                                                    "EXECUTED", "EXECUTION_FAILED"):
        return "RISK_BLOCKED"
    if a.status in ("PENDING", "UNDER_REVIEW"):
        return "AWAITING_APPROVAL"
    if a.status in ("REJECTED", "MODIFICATION_REQUESTED"):
        return "REJECTED_BY_PERSON"
    if a.status == "EXPIRED":
        return "EXPIRED_BEFORE_DECISION"
    if a.status in ("CANCELLED", "INVALIDATED") and x is None:
        return "CANCELLED_OR_INVALIDATED"
    if x is None:
        return "APPROVED_NOT_SENT"
    st = x.status
    if st in ("RECEIVED", "WAITING", "DRY_RUN_READY"):
        return "APPROVED_NOT_SENT"
    if st in ("REJECTED", "EXPIRED", "FAILED"):
        return "EXECUTION_REJECTED"
    if st == "PLACED":
        return "ORDER_RESTING"
    if st == "CANCELLED":
        return "ORDER_CANCELLED"
    if st in ("SUBMITTING", "UNKNOWN", "MANUAL_REVIEW"):
        return "OUTCOME_UNRESOLVED"
    if position_status == "closed":
        return "COMPLETED"
    return "POSITION_OPEN"

