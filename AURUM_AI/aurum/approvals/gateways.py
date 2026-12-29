"""Adapters between Module 07 and the modules around it. Each is a small protocol so tests can substitute a controlled
implementation, and so a module can later move behind HTTP without changing the approval logic.

- ``RiskGateway``  -> Module 06 (in-process ``RiskService``). Module 07 never computes risk itself.
- ``IdeaSource``   -> Module 05 trade candidates (read) and status write-back.
- ``PositionSource`` -> positions: Module 09 when it reports them; until then the read-only account mirror.
- ``EvidenceSource`` -> Modules 02-04 context through Module 04's analysis.
- ``PriceSource``  -> current bid/ask (stored Module 01 quote or the live broker price) and the stored ticks since a
  request opened, so a request whose price already reached its stop-loss or take-profit is closed before approval.

None of these can place, modify or close an order.
"""
from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal
from typing import Any, Callable, Protocol

log = logging.getLogger(__name__)


SCREENING_KEY_PREFIX = "wf08-03:"        # idempotency keys of WF08-03's screening assessments (Module 08)


class GatewayUnavailable(RuntimeError):
    """A module Module 07 depends on cannot answer. Callers fail safe: no approval or handoff proceeds."""


# ---- Module 06 ------------------------------------------------------------------------------------------------------------
class RiskGateway(Protocol):
    def assess(self, proposal: dict[str, Any], actor: str, correlation_id: str, idempotency_key: str,
               overrides: dict[str, Any] | None = None) -> dict[str, Any]: ...
    def validate(self, assessment_id: str) -> dict[str, Any]: ...
    def cancel(self, assessment_id: str, actor: str, reason: str, correlation_id: str | None) -> None: ...
    def release_screenings(self, idea_id: str, actor: str, reason: str, correlation_id: str | None) -> list[str]: ...
    def normalised_entry(self, candidate_uid: str) -> Decimal | None: ...
    def quote_time(self, symbol: str, now: datetime) -> datetime | None: ...
    def symbols(self) -> dict[str, str]: ...
    def account_login(self, login: str | None = None) -> str | None: ...
    def active_locks(self, symbol: str | None = None, strategy: str | None = None) -> list[dict[str, Any]]: ...


class InProcessRiskGateway:
    """Module 06 through its service object (same process, same database)."""

    def __init__(self, service: Callable[[], Any]):
        self._svc = service

    def _call(self, fn: Callable[[], Any]) -> Any:
        from aurum.risk.service import RiskError
        try:
            return fn()
        except RiskError:
            raise
        except Exception as exc:  # noqa: BLE001 - Module 06 failure: fail safe upstream
            raise GatewayUnavailable(f"Module 06 is unavailable: {type(exc).__name__}") from exc

    def assess(self, proposal: dict[str, Any], actor: str, correlation_id: str, idempotency_key: str,
               overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        if overrides:
            return self._call(lambda: self._svc().assess(proposal, actor, correlation_id, idempotency_key, overrides=overrides))
        return self._call(lambda: self._svc().assess(proposal, actor, correlation_id, idempotency_key))

    def validate(self, assessment_id: str) -> dict[str, Any]:
        return self._call(lambda: self._svc().validate_assessment(assessment_id))

    def cancel(self, assessment_id: str, actor: str, reason: str, correlation_id: str | None) -> None:
        from aurum.risk.service import RiskError
        try:
            self._call(lambda: self._svc().set_assessment_state(assessment_id, "cancelled", actor, reason, correlation_id))
        except RiskError as exc:          # already consumed/cancelled/expired: nothing reserved any more
            if exc.code not in ("STATE_FINAL", "NOT_FOUND"):
                raise

    def release_screenings(self, idea_id: str, actor: str, reason: str, correlation_id: str | None) -> list[str]:
        """Cancels this idea's live WF08-03 screening assessments (keys ``wf08-03:...``); returns their ids."""
        return self._call(lambda: self._svc().release_idea_assessments(idea_id, SCREENING_KEY_PREFIX, actor, reason,
                                                                       correlation_id))

    def normalised_entry(self, candidate_uid: str) -> Decimal | None:
        try:
            raw = self._svc().engine.proposal_from_idea(candidate_uid, {})
            return Decimal(str(raw["entry"]))
        except Exception as exc:  # noqa: BLE001 - spec missing etc.: the zone mid-point is used and Module 06 judges it
            log.info("Module 06 could not normalise the entry", extra={"candidate": candidate_uid, "error": type(exc).__name__})
            return None

    def quote_time(self, symbol: str, now: datetime) -> datetime | None:
        q = self._call(lambda: self._svc().data.quote(symbol, now))
        return q.at if q is not None else None

    def symbols(self) -> dict[str, str]:
        return self._call(lambda: self._svc().data.symbols())

    def account_login(self, login: str | None = None) -> str | None:
        """The account Module 06 sees: the most recently synced one, or - with ``login`` - that account if it is still
        mirrored (None when it is not), so a hand-off checks the approval's own account even when others are linked."""
        def snap_of() -> Any:
            data = self._svc().data
            if login and hasattr(data, "with_account"):
                return data.with_account(int(login)).account_snapshot()
            return data.account_snapshot()
        snap = self._call(snap_of)
        return str(snap.login) if snap is not None and snap.login is not None else None

    def active_locks(self, symbol: str | None = None, strategy: str | None = None) -> list[dict[str, Any]]:
        locks = self._call(lambda: self._svc().locks(False))["active"]
        out = []
        for lk in locks:
            scope, value = lk.get("scope"), lk.get("scope_value")
            if scope in ("global", "account") or (scope == "instrument" and value == symbol) or (scope == "strategy" and value == strategy):
                out.append(lk)
        return out


# ---- Module 05 ------------------------------------------------------------------------------------------------------------
class IdeaSource(Protocol):
    def active_candidates(self) -> list[dict[str, Any]]: ...
    def candidate(self, uid: str) -> dict[str, Any] | None: ...
    def evidence(self, uid: str) -> list[dict[str, Any]]: ...
    def ai_review(self, uid: str) -> dict[str, Any] | None: ...
    def gates(self, uid: str) -> list[dict[str, Any]]: ...
    def feedback(self, uid: str, decision: str, actor: str, note: str) -> str: ...


class Module05Source:
    """Reads Module 05 through its repository and writes status back through its own service, so Module 05's rules
    (status machine, gate re-checks) stay in charge of Module 05's data."""

    def __init__(self, decision_service: Callable[[], Any]):
        self._svc = decision_service

    def active_candidates(self) -> list[dict[str, Any]]:
        return [r for r in self._svc().repo.active() if r["status"] in ("new", "under_review")]

    def candidate(self, uid: str) -> dict[str, Any] | None:
        try:
            return self._svc()._candidate(uid)
        except Exception:  # noqa: BLE001 - unknown uid
            return None

    def evidence(self, uid: str) -> list[dict[str, Any]]:
        return self._svc().repo.evidence(uid)

    def ai_review(self, uid: str) -> dict[str, Any] | None:
        try:
            return self._svc().ai.audit.latest(uid)
        except Exception:  # noqa: BLE001 - AI review is optional
            return None

    def gates(self, uid: str) -> list[dict[str, Any]]:
        try:
            return self._svc().repo.gates(uid)
        except Exception:  # noqa: BLE001
            return []

    def feedback(self, uid: str, decision: str, actor: str, note: str) -> str:
        """Mirror a Module 07 outcome into Module 05. Returns what happened; never raises into the approval flow."""
        svc = self._svc()
        try:
            if decision == "APPROVED":
                svc.approve(uid, actor, note)
            elif decision in ("REJECTED",):
                svc.reject(uid, actor, note)
            elif decision == "PLAYED_OUT":          # the price reached the stop-loss or take-profit before approval
                svc.retire(uid, actor, note)
            else:
                return "not_applicable"
            return "applied"
        except Exception as exc:  # noqa: BLE001 - e.g. Module 05 gate fails now, or the candidate already moved on
            return f"not_applied: {exc}"[:300]


# ---- positions ------------------------------------------------------------------------------------------------------------
class PositionSource(Protocol):
    name: str

    def positions(self, now: datetime) -> tuple[list[dict[str, Any]], datetime | None]: ...


class AccountMirrorPositions:
    """Open positions from the account mirror (``trade_records``), filled by the read-only ``sync-account``. Used until
    Module 09 reports positions itself. Freshness is the time of the latest account snapshot."""
    name = "account_mirror"

    def __init__(self, engine: Any, quote: Callable[[str, datetime], Any] | None = None):
        self.engine, self.quote = engine, quote

    def positions(self, now: datetime) -> tuple[list[dict[str, Any]], datetime | None]:
        from sqlalchemy import select

        from aurum.account.db_models import AccountSnapshot, TradeRecord
        from aurum.database.connection import session_scope
        with session_scope(self.engine) as s:
            snap = s.execute(select(AccountSnapshot).order_by(AccountSnapshot.captured_at.desc()).limit(1)).scalar_one_or_none()
            rows = s.execute(select(TradeRecord).where(TradeRecord.status == "open")).scalars().all()
            out = []
            for r in rows:
                price = None
                if self.quote is not None:
                    try:
                        q = self.quote(r.symbol, now)
                        price = (q.bid if r.side == "buy" else q.ask) if q is not None else None
                    except Exception:  # noqa: BLE001 - no quote: shown as unavailable
                        price = None
                out.append({
                    "position_id": str(r.position_id), "account_login": str(snap.login) if snap and snap.login else None,
                    "symbol": r.symbol, "side": "BUY" if r.side == "buy" else "SELL", "volume": Decimal(str(r.volume)),
                    "entry_price": Decimal(str(r.open_price)), "current_price": Decimal(str(price)) if price is not None else None,
                    "stop_loss": Decimal(str(r.stop_loss)) if r.stop_loss else None,
                    "take_profit": Decimal(str(r.take_profit)) if r.take_profit else None,
                    "unrealized_pnl": Decimal(str(r.pnl)), "realized_pnl": None, "status": "OPEN", "opened_at": r.open_time})
            return out, (snap.captured_at if snap else None)


# ---- prices (Module 01 stored ticks and the live broker price) ------------------------------------------------------------
LIVE_FUTURE_TOLERANCE_SECONDS = 120      # a live price further ahead than this is a clock problem, not a fresh price


class PriceSource(Protocol):
    def current(self, symbol: str, now: datetime, max_age_seconds: float | None = None,
                prefer_live: bool = False) -> dict[str, Any] | None: ...
    def first_crossing(self, symbol: str, side: str, above: bool, level: Decimal, since: datetime,
                       until: datetime) -> tuple[Decimal, datetime] | None: ...
    def pip_size(self, symbol: str) -> tuple[Decimal | None, str]: ...


def _utc(t: datetime) -> datetime:
    from datetime import timezone
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


class MarketPrices:
    """Read-only prices for Module 07.

    ``current`` returns ``{"bid", "ask", "at", "source"}``: the stored quote (Module 06's view of Module 01) or the live
    broker price (MetaApi current-price, through the shared dashboard cache), whichever is newer. With ``prefer_live``
    off, the live price is only read when the stored quote is missing or older than ``max_age_seconds`` (the worker
    tick, which runs right after the broker feed stored fresh ticks). ``first_crossing`` finds the first stored tick
    since a time whose bid or ask was at or beyond a level. Nothing here writes anything or talks to an order path."""

    def __init__(self, engine: Any, stored: Callable[[str, datetime], Any] | None,
                 live: Callable[[str], dict[str, Any] | None] | None = None, spec: Callable[[str], Any] | None = None):
        self.engine, self.stored, self.live, self.spec = engine, stored, live, spec

    def _live(self, symbol: str, now: datetime) -> dict[str, Any] | None:
        if self.live is None:
            return None
        try:
            t = self.live(symbol)
        except Exception as exc:  # noqa: BLE001 - the live price is optional; the stored one still counts
            log.warning("Live broker price unavailable", extra={"symbol": symbol, "error": str(exc)[:200]})
            return None
        if not t or t.get("bid") is None or t.get("ask") is None or t.get("ts_utc") is None:
            return None
        at = _utc(t["ts_utc"])
        if (at - now).total_seconds() > LIVE_FUTURE_TOLERANCE_SECONDS:
            return None
        return {"bid": Decimal(str(t["bid"])), "ask": Decimal(str(t["ask"])), "at": min(at, now), "source": "broker_live"}

    def current(self, symbol: str, now: datetime, max_age_seconds: float | None = None,
                prefer_live: bool = False) -> dict[str, Any] | None:
        stored = None
        if self.stored is not None:
            try:
                q = self.stored(symbol, now)
            except Exception as exc:  # noqa: BLE001
                log.info("Stored quote unavailable", extra={"symbol": symbol, "error": type(exc).__name__})
                q = None
            if q is not None and q.bid is not None and q.ask is not None:
                stored = {"bid": Decimal(str(q.bid)), "ask": Decimal(str(q.ask)), "at": _utc(q.at), "source": str(q.source)}
        if not prefer_live and stored is not None and max_age_seconds is not None \
                and (now - stored["at"]).total_seconds() <= max_age_seconds:
            return stored
        live = self._live(symbol, now)
        if live is not None and (stored is None or live["at"] >= stored["at"]):
            return live
        return stored

    def first_crossing(self, symbol: str, side: str, above: bool, level: Decimal, since: datetime,
                       until: datetime) -> tuple[Decimal, datetime] | None:
        from sqlalchemy import and_, select

        from aurum.database.connection import session_scope
        from aurum.database.models import Instrument, MarketTick
        col = MarketTick.ask if side == "ask" else MarketTick.bid
        cond = col >= float(level) if above else col <= float(level)
        with session_scope(self.engine) as s:
            iid = s.execute(select(Instrument.id).where(Instrument.symbol == symbol)).scalar()
            if iid is None:
                return None
            row = s.execute(select(col, MarketTick.ts_utc).where(and_(
                MarketTick.instrument_id == iid, MarketTick.ts_utc >= since, MarketTick.ts_utc <= until, col.is_not(None),
                cond)).order_by(MarketTick.ts_utc).limit(1)).first()
        return (Decimal(str(row[0])), _utc(row[1])) if row else None

    def pip_size(self, symbol: str) -> tuple[Decimal | None, str]:
        """A pip for forex (10 points on 5- and 3-digit quotes); otherwise one point."""
        if self.spec is None:
            return None, "points"
        try:
            sp = self.spec(symbol)
        except Exception:  # noqa: BLE001 - no stored specification: distances are shown in price only
            return None, "points"
        if sp.digits in (3, 5):
            return Decimal(str(sp.point)) * 10, "pips"
        return Decimal(str(sp.point)), "points"


# ---- evidence (Modules 02-04) ----------------------------------------------------------------------------------------------
class EvidenceSource(Protocol):
    def market_context(self, symbol: str, now: datetime) -> dict[str, Any] | None: ...


class Module04Evidence:
    """Module 04's analysis, which also carries the Module 02 (COT) and Module 03 (structure) integrations."""

    def __init__(self, intelligence: Callable[[], Any]):
        self._svc = intelligence

    def market_context(self, symbol: str, now: datetime) -> dict[str, Any] | None:
        try:
            return self._svc().analyze(symbol, now, include_module03=True)
        except Exception as exc:  # noqa: BLE001 - reported as missing evidence, never invented
            log.info("Module 04 analysis unavailable for evidence", extra={"symbol": symbol, "error": type(exc).__name__})
            return None
