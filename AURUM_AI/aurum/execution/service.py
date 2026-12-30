"""Module 09 execution service: turns Module 07's execution hand-offs into broker orders on an MT5 DEMO account, exactly
once, after checking every authority again. See docs/MODULE_09_EXECUTION.md for the full lifecycle.

One pass (:meth:`ExecutionService.run_once`, the Module 08 worker step ``execution`` or ``aurum.cli execution run``):

1. Take new hand-offs from Module 07's queue and record each as an execution request (RECEIVED).
2. For every request not yet sent, run all checks (below). A request that fails a check that cannot change is REJECTED;
   one that may pass later (stale quote, daily cap, kill switch, broker unreachable) WAITS, and EXPIRES once that
   problem has lasted EXECUTION_MAX_WAIT_MINUTES (counted from its first pass, not from intake). One whose price is already through the entry (a limit order there cannot be placed)
   enters at market when the price is better than the entry by one spread to EXECUTION_MARKET_ENTRY_FRACTION of the
   stop distance, and otherwise waits for the price to come back for as long as the trade idea and Module 06 allow. In dry-run mode a request that
   passes is recorded as DRY_RUN_READY and nothing is sent or reported.
3. In demo mode, a request that passes is claimed (SUBMITTING, version-checked, committed under Module 09's lock),
   Module 06 marks its assessment consumed, and exactly one broker call places a LIMIT order at the approved entry with
   the stop-loss and take-profit attached (at market only when the price is already slightly better than the entry). The broker's answer decides the state (PLACED when
   the order rests); a timeout leaves it UNKNOWN.
4. Requests in flight (UNKNOWN, or SUBMITTING left by a crash) are reconciled against the account by client id. One that
   cannot be found goes to MANUAL_REVIEW and a person is alerted. Nothing is ever sent twice.
5. Resting limit orders (PLACED) are watched: filled -> FILLED; cancelled when the trade idea expires or is withdrawn, a
   kill switch or a Module 06 lock covers it, a person cancels it, the take-profit is reached before the entry, EXECUTION_LIMIT_MAX_HOURS
   pass, or the mode is no longer demo. A cancel may be sent again on a later pass (it only ever reduces exposure); the
   order itself never is.
6. Positions Module 09 opened are synchronised into Module 07, and the account is compared with AURUM's records;
   differences are recorded as discrepancies and escalated, never corrected by trading.

Checks for a new trade: the global/account/symbol kill switch; Module 07's authorisation (hand-off payload hash, approval
status, approved symbol/direction/stops/volume/assessment and approvers); the account (DEMO only, allow-listed login, the
approved account, trading allowed, not the investor password); Module 06's validation of the assessment (decision,
expiry, unused, configuration, locks) and its approved volume; the controlled symbol mapping and the broker's symbol
specification (trade mode, limit orders allowed); the trade idea still active and unexpired; quote freshness; the price
still between the stop-loss and take-profit and on the side of the entry where a limit order can rest (a SELL LIMIT above
the bid, a BUY LIMIT below the ask, at least the broker's stop level away); the spread; the stops at least the broker's
stop level from the entry; volume rounded *down* to the lot step within the broker's limits; an estimated margin check
at the entry; and the daily order cap.
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from aurum.database.connection import session_scope
from aurum.execution import states as ST
from aurum.execution.broker import (
    AccountInfo,
    BrokerAdapter,
    BrokerAmbiguous,
    BrokerError,
    BrokerPosition,
    BrokerRefused,
    TradeInstruction,
    TradeResult,
)
from aurum.execution.db_models import (
    ExecutionAttempt,
    ExecutionDiscrepancy,
    ExecutionProtection,
    ExecutionRequest,
    ExecutionTransition,
)
from aurum.risk.repository import jsonable

log = logging.getLogger(__name__)

MODULE_VERSION = "1.0.0"
MAGIC = 909090                    # every AURUM order carries this magic number
COMMENT = "AURUM"
ADVISORY_KEY = 909009             # PostgreSQL advisory lock: one Module 09 writer at a time across processes
_PROCESS_LOCK = threading.RLock()
STALE_SUBMITTING = timedelta(seconds=60)
SERVICE_NAME = "module09"
MANAGEMENT_ACTIONS = {"MOVE_STOP_LOSS": "MODIFY", "BREAKEVEN": "MODIFY", "MOVE_TAKE_PROFIT": "MODIFY",
                      "PARTIAL_CLOSE": "CLOSE_PARTIAL", "CLOSE": "CLOSE", "EMERGENCY_EXIT": "CLOSE"}


class ExecutionError(Exception):
    def __init__(self, status: int, code: str, message: str, details: Any = None):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


class _Wait(Exception):
    """A check that may pass later."""


LIMITED_SINCE = "waiting"   # in ``checks``: {"since": ISO UTC} = when the current run of limited waits began


def _parse_iso(value: Any) -> datetime | None:
    try:
        return utc(datetime.fromisoformat(str(value))) if value else None
    except ValueError:
        return None


class _WaitForPrice(_Wait):
    """The price is through the entry, so a limit order there cannot rest yet. Not limited by EXECUTION_MAX_WAIT_MINUTES:
    the trade idea's expiry and Module 06's validation end the wait."""


class _Reject(Exception):
    """A check that cannot pass: nothing is sent, Module 07 is told."""


def D(v: Any) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v))
    except Exception:  # noqa: BLE001
        return None


def utc(t: datetime | None) -> datetime | None:
    if t is None:
        return None
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)


def _parse(v: Any) -> datetime | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return utc(v)
    try:
        return utc(datetime.fromisoformat(str(v).replace("Z", "+00:00")))
    except ValueError:
        return None


def client_id_for(execution_request_id: str) -> str:
    """Short, unique and stable: the broker keeps it on the order, deal and position, so an uncertain outcome can be
    found again. MetaApi requires the `strategyId_positionId_orderId` shape (it answers "Validation failed" to a client
    id without the underscores) and allows 26 characters for comment + client id together. "AU_" + 15 hex + "_1" is
    20 characters: it fits the execution_requests.client_id column (VARCHAR(20)) and, with "AURUM", MetaApi's 26."""
    return "AU_" + execution_request_id.replace("-", "")[:15].upper() + "_1"


def floor_to_step(volume: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        return volume
    return (volume / step).to_integral_value(rounding=ROUND_DOWN) * step


def round_price(price: Decimal, digits: int) -> Decimal:
    return price.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)


def service_principal() -> Any:
    from aurum.auth import roles as perm
    from aurum.auth.roles import Role
    from aurum.auth.service import Principal
    return Principal(id=SERVICE_NAME, username=SERVICE_NAME, display_name="Module 09 - MT5 Execution", role=Role.SERVICE,
                     kind="service", permissions=frozenset({perm.VIEW, perm.EXECUTION_READ, perm.EXECUTION_REPORT,
                                                             perm.EVENTS_IN}))


class Module06Check:
    """Module 06 through its service object: validation right before an order, then marking the assessment consumed so
    it can never authorise a second order."""

    def __init__(self, service: Callable[[], Any]):
        self._svc = service

    def validate(self, assessment_id: str) -> dict[str, Any]:
        return self._svc().validate_assessment(assessment_id)

    def consume(self, assessment_id: str, reason: str, correlation_id: str | None) -> None:
        self._svc().set_assessment_state(assessment_id, "consumed", SERVICE_NAME, reason, correlation_id)

    def active_locks(self, symbol: str | None, account_login: str | None) -> list[dict[str, Any]]:
        """Module 06 locks that cover this symbol on this account (global, the account, or the instrument). Read-only."""
        out = []
        for lk in self._svc().locks(False).get("active") or []:
            scope, value = lk.get("scope"), lk.get("scope_value")
            if scope == "global" or (scope == "account" and (value is None or str(value) == str(account_login or ""))) \
                    or (scope == "instrument" and symbol and str(value or "").upper() == symbol.upper()):
                out.append(lk)
        return out


class ExecutionService:
    def __init__(self, engine: Engine, settings: Any, *, approvals: Callable[[], Any] | None = None,
                 risk: Any = None, broker_factory: Callable[[], BrokerAdapter] | None = None,
                 extra_broker_factories: list[Callable[[], BrokerAdapter]] | None = None,
                 symbol_map: dict[str, str] | None = None, clock: Callable[[], datetime] | None = None,
                 timer: Callable[[], float] = time.monotonic):
        self.engine, self.settings = engine, settings
        self.now = clock or (lambda: datetime.now(UTC))
        self.timer = timer
        if approvals is None:
            holder: dict[str, Any] = {}

            def approvals() -> Any:
                if "s" not in holder:
                    from aurum.approvals.wiring import build_service
                    holder["s"] = build_service(engine, settings)
                return holder["s"]
        self._approvals = approvals
        if risk is None:
            from aurum.risk.service import RiskService
            risk_holder: dict[str, Any] = {}

            def _risk() -> Any:
                if "r" not in risk_holder:
                    risk_holder["r"] = RiskService(engine, settings)
                return risk_holder["r"]
            risk = Module06Check(_risk)
        self.risk = risk
        self._broker_factory = broker_factory
        self._extra_broker_factories = extra_broker_factories
        self._symbol_map = symbol_map
        self.principal = service_principal()

    # ---- infrastructure ----------------------------------------------------------------------------------------------------
    @property
    def approvals(self) -> Any:
        return self._approvals()

    @contextmanager
    def write(self) -> Iterator[Session]:
        """One transaction holding Module 09's lock (advisory lock on PostgreSQL, so it covers every worker process)."""
        with _PROCESS_LOCK, session_scope(self.engine) as s:
            if self.engine.dialect.name == "postgresql":
                s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": ADVISORY_KEY})
            yield s

    def read(self) -> Any:
        return session_scope(self.engine)

    @property
    def mode(self) -> str:
        return str(getattr(self.settings, "execution_mode", "off") or "off")

    def allowed_logins(self) -> set[str]:
        raw = str(getattr(self.settings, "execution_allowed_logins", "") or "")
        return {x.strip() for x in raw.replace(";", ",").split(",") if x.strip()}

    def symbol_map(self) -> dict[str, str]:
        if self._symbol_map is None:
            from aurum.config import load_instruments
            self._symbol_map = {k: v.broker_symbol for k, v in
                                load_instruments(self.settings.resolve(self.settings.instruments_config)).items()}
        return self._symbol_map

    def broker(self) -> BrokerAdapter:
        if self._broker_factory is not None:
            return self._broker_factory()
        from aurum.execution.broker import MetaApiBroker
        return MetaApiBroker.from_settings(self.settings)

    def broker_factories(self) -> list[Callable[[], BrokerAdapter]]:
        """The main account first, then one per METAAPI_EXTRA_ACCOUNT_IDS account (e.g. a second administrator's own
        DEMO account, possibly under its own MetaApi token). A request is only ever sent through the connection whose
        account login is the request's own approved account."""
        extra = self._extra_broker_factories
        if extra is None:
            extra = []
            if self._broker_factory is None:
                from aurum.config import metaapi_extra_account_ids, settings_for_metaapi_account
                from aurum.execution.broker import MetaApiBroker
                for acc in metaapi_extra_account_ids(self.settings):
                    extra.append(lambda acc=acc: MetaApiBroker.from_settings(settings_for_metaapi_account(self.settings, acc)))
        return [self.broker, *extra]

    def _connect_all(self) -> tuple[list[tuple[BrokerAdapter, AccountInfo] | None], list[str]]:
        """Connects every configured account, in broker_factories() order: (broker, account), or None for one that did
        not answer (its error is in the second list)."""
        live: list[tuple[BrokerAdapter, AccountInfo] | None] = []
        errors: list[str] = []
        for factory in self.broker_factories():
            b = None
            try:
                b = factory()
                live.append((b, b.connect()))
            except BrokerError as exc:
                live.append(None)
                errors.append(str(exc))
                if b is not None:
                    try:
                        b.close()
                    except Exception:  # noqa: BLE001
                        pass
        return live, errors

    def schema_ready(self) -> bool:
        try:
            with self.read() as s:
                s.execute(select(func.count()).select_from(ExecutionRequest)).scalar_one()
            return True
        except Exception:  # noqa: BLE001
            return False

    # ---- state changes -------------------------------------------------------------------------------------------------------
    def _move(self, s: Session, row: ExecutionRequest, target: str, actor: str, reason: str | None,
              details: dict[str, Any] | None = None) -> None:
        ST.check(row.status, target)
        now = self.now()
        if target != row.status:
            s.add(ExecutionTransition(execution_request_id=row.execution_request_id, from_status=row.status, to_status=target,
                                      actor=actor, reason=(reason or "")[:2000] or None, details=jsonable(details), at=now))
        row.status, row.version, row.updated_at = target, row.version + 1, now
        if reason:
            row.message = reason[:2000]
        if target in ST.FINAL:
            row.completed_at = now

    def _emit(self, s: Session, event_type: str, row: ExecutionRequest, extra: dict[str, Any] | None = None,
              key: str | None = None) -> None:
        """Into the shared transactional outbox (same transaction as the state change). Module 08 bridges it."""
        from aurum.approvals import SCHEMA_VERSION
        from aurum.approvals.db_models import OutboxEvent
        idem = key or f"m09:{event_type}:{row.execution_request_id}:{row.version}"
        if s.execute(select(OutboxEvent.event_id).where(OutboxEvent.idempotency_key == idem)).first():
            return
        now = self.now()
        payload = {"execution_request_id": row.execution_request_id, "approval_id": row.approval_id,
                   "management_request_id": row.management_request_id, "trade_idea_id": row.trade_idea_id,
                   "account_login": row.account_login, "symbol": row.symbol, "action": row.action, "status": row.status,
                   "environment": row.environment, **(extra or {})}
        s.add(OutboxEvent(event_id=str(uuid.uuid4()), event_type=event_type, event_version=SCHEMA_VERSION, occurred_at=now,
                          source_module="module_09", correlation_id=(row.correlation_id or row.execution_request_id)[:64],
                          causation_id=row.execution_request_id, idempotency_key=idem[:160], payload=jsonable(payload),
                          status="pending", attempts=0, next_attempt_at=now))

    def _report(self, row_id: str) -> None:
        """Tells Module 07 the outcome (its /execution/results contract). Deduplicated there by event id."""
        with self.read() as s:
            row = s.get(ExecutionRequest, row_id)
            # Dry-run requests are not reported, except a definite rejection (that is true in any mode).
            if row is None or (row.mode != "demo" and row.status != ST.REJECTED):
                return
            status = ST.MODULE07_STATUS.get(row.status)
            if status is None or status == row.reported_status:
                return
            body = {"event_id": f"m09:{row.execution_request_id}:{status}", "execution_request_id": row.execution_request_id,
                    "status": status, "broker_ticket": row.broker_order_id, "position_id": row.position_id,
                    "filled_volume": str(row.executed_volume) if row.executed_volume is not None else None,
                    "fill_price": str(row.fill_price) if row.fill_price is not None else None,
                    "message": row.message}
        try:
            self.approvals.report_execution(self.principal, body)
        except Exception as exc:  # noqa: BLE001 - retried on the next pass (reported_status stays behind)
            log.warning("Could not report the execution outcome to Module 07", extra={"request": row_id, "error": str(exc)[:200]})
            return
        with self.write() as s:
            row = s.get(ExecutionRequest, row_id)
            row.reported_status, row.reported_at = status, self.now()

    def _alert(self, row: ExecutionRequest | None, key: str, title: str, message: str, priority: str = "critical") -> None:
        try:
            self.approvals.operator_alert(dedupe_key=f"m09:{key}", title=title, message=message, priority=priority,
                                          account_login=row.account_login if row else None,
                                          approval_id=row.approval_id if row else None,
                                          management_request_id=row.management_request_id if row else None,
                                          position_id=row.position_id if row else None)
        except Exception:
            log.warning("Module 09 alert could not be stored", exc_info=True)

    # ---- intake --------------------------------------------------------------------------------------------------------------
    def intake(self) -> int:
        """New Module 07 hand-offs -> RECEIVED execution requests. Only the pending queue is read; the request's
        authority is verified again on every check, not trusted from here."""
        items = self.approvals.execution_queue(self.principal, 100)
        added = 0
        for it in items:
            eid = str(it["execution_request_id"])
            p = it.get("payload") or {}
            with self.write() as s:
                if s.get(ExecutionRequest, eid) is not None:
                    continue
                kind = str(it.get("kind") or "trade")
                row = ExecutionRequest(
                    execution_request_id=eid, kind=kind, status=ST.RECEIVED, version=1, environment="DEMO",
                    mode=self.mode if self.mode != "off" else "dry_run", client_id=client_id_for(eid),
                    approval_id=p.get("approval_id"), management_request_id=p.get("management_request_id"),
                    trade_idea_id=p.get("trade_idea_id"), risk_assessment_id=p.get("risk_assessment_id"),
                    payload_hash=str(it.get("payload_hash") or ""), correlation_id=p.get("correlation_id"),
                    account_login=p.get("account_reference"), symbol=(p.get("symbol") or "").upper() or None,
                    action=p.get("direction") if kind == "trade" else p.get("action"),
                    order_type=f"{str(p.get('direction') or '').upper()}_LIMIT" if kind == "trade"
                    else MANAGEMENT_ACTIONS.get(str(p.get("action")), p.get("action")),
                    requested_volume=D(p.get("approved_volume")), requested_price=D((p.get("entry") or {}).get("price"))
                    if isinstance(p.get("entry"), dict) else None, stop_loss=D(p.get("stop_loss")),
                    take_profit=D(p.get("take_profit")), position_id=p.get("position_id"),
                    first_seen_at=self.now(), updated_at=self.now())
                s.add(row)
                s.flush()
                s.add(ExecutionTransition(execution_request_id=eid, from_status=None, to_status=ST.RECEIVED, actor=SERVICE_NAME,
                                          reason="Execution request received from Module 07.", at=self.now()))
                self._emit(s, "execution.request.received", row)
                added += 1
        return added

    # ---- protection ----------------------------------------------------------------------------------------------------------
    def active_protection(self, s: Session | None = None) -> list[ExecutionProtection]:
        if s is None:
            with self.read() as s2:
                return list(s2.execute(select(ExecutionProtection).where(ExecutionProtection.active.is_(True))).scalars())
        return list(s.execute(select(ExecutionProtection).where(ExecutionProtection.active.is_(True))).scalars())

    def _blocked_by(self, row: ExecutionRequest, login: str | None) -> list[str]:
        out = []
        for p in self.active_protection():
            if p.scope == "global" or (p.scope == "account" and p.target and p.target == (login or row.account_login)) or \
                    (p.scope == "symbol" and p.target and p.target.upper() == (row.symbol or "")):
                out.append(f"{p.scope} kill switch{f' ({p.target})' if p.target else ''}: {p.reason}")
        return out

    def set_kill_switch(self, who: Any, body: dict[str, Any]) -> dict[str, Any]:
        scope = str(body.get("scope") or "global").lower()
        target = (str(body.get("target") or "").strip() or None)
        reason = str(body.get("reason") or "").strip()
        if scope not in ("global", "account", "symbol"):
            raise ExecutionError(422, "INVALID_SCOPE", "scope must be global, account or symbol.")
        if scope != "global" and not target:
            raise ExecutionError(422, "TARGET_REQUIRED", "An account or symbol kill switch needs a target.")
        if not reason:
            raise ExecutionError(422, "REASON_REQUIRED", "Say why execution is being stopped.")
        with self.write() as s:
            p = ExecutionProtection(scope=scope, target=target.upper() if scope == "symbol" and target else target, active=True,
                                    reason=reason[:2000], set_by=who.username, set_at=self.now())
            s.add(p)
            s.flush()
            pid = p.id
            self._emit_plain(s, "execution.kill_switch.activated", {"protection_id": pid, "scope": scope, "target": target,
                                                                    "reason": reason, "by": who.username}, f"m09:ks:on:{pid}")
        self._alert(None, f"ks:{pid}", f"Execution stopped ({scope}{f' {target}' if target else ''})",
                    f"{who.username} activated the Module 09 kill switch: {reason}. New orders are held and resting limit "
                    f"orders it covers are cancelled; open positions are not touched.", "high")
        self.sweep_orders()                         # cancel the resting limit orders it covers now, not on the next pass
        return self.protection()

    def reset_kill_switch(self, who: Any, protection_id: int, body: dict[str, Any]) -> dict[str, Any]:
        reason = str(body.get("reason") or "").strip()
        if not reason:
            raise ExecutionError(422, "REASON_REQUIRED", "Say why execution may resume.")
        with self.write() as s:
            p = s.get(ExecutionProtection, int(protection_id))
            if p is None or not p.active:
                raise ExecutionError(404, "NOT_FOUND", "No active kill switch with that id.")
            p.active, p.cleared_by, p.cleared_reason, p.cleared_at = False, who.username, reason[:2000], self.now()
            self._emit_plain(s, "execution.kill_switch.reset", {"protection_id": p.id, "scope": p.scope, "target": p.target,
                                                                "reason": reason, "by": who.username}, f"m09:ks:off:{p.id}")
        return self.protection()

    def _emit_plain(self, s: Session, event_type: str, payload: dict[str, Any], key: str) -> None:
        from aurum.approvals import SCHEMA_VERSION
        from aurum.approvals.db_models import OutboxEvent
        if s.execute(select(OutboxEvent.event_id).where(OutboxEvent.idempotency_key == key)).first():
            return
        now = self.now()
        s.add(OutboxEvent(event_id=str(uuid.uuid4()), event_type=event_type, event_version=SCHEMA_VERSION, occurred_at=now,
                          source_module="module_09", correlation_id=key[:64], idempotency_key=key[:160],
                          payload=jsonable({**payload, "environment": "DEMO"}), status="pending", attempts=0, next_attempt_at=now))

    # ---- the pass ------------------------------------------------------------------------------------------------------------
    def run_once(self) -> dict[str, Any]:
        out: dict[str, Any] = {"mode": self.mode}
        if not self.schema_ready():
            return {**out, "skipped": "Module 09 tables are not migrated yet."}
        start = self.timer()
        budget = float(getattr(self.settings, "execution_budget_seconds", 15))
        if self.mode != "off":
            out["received"] = self.intake()
        with self.read() as s:
            open_ids = list(s.execute(select(ExecutionRequest.execution_request_id).where(
                ExecutionRequest.status.in_(ST.OPEN)).order_by(ExecutionRequest.first_seen_at)).scalars())
            flight_ids = list(s.execute(select(ExecutionRequest.execution_request_id).where(
                ExecutionRequest.status.in_(ST.IN_FLIGHT))).scalars())
            resting_ids = list(s.execute(select(ExecutionRequest.execution_request_id).where(
                ExecutionRequest.status.in_(ST.RESTING)).order_by(ExecutionRequest.submitted_at)).scalars())
            tracked = s.execute(select(func.count()).select_from(ExecutionRequest).where(
                ExecutionRequest.position_open.is_(True))).scalar_one()
            unreported = [r for r, st, rep, mode in s.execute(select(
                ExecutionRequest.execution_request_id, ExecutionRequest.status, ExecutionRequest.reported_status,
                ExecutionRequest.mode).where(ExecutionRequest.status.in_(list(ST.MODULE07_STATUS))))
                if ST.MODULE07_STATUS[st] != rep and (mode == "demo" or st == ST.REJECTED)]
        for rid in unreported:                     # a report that failed earlier is retried
            self._report(rid)
        if self.mode == "off":
            open_ids = []                          # nothing new is checked or sent while off
        if not open_ids and not flight_ids and not resting_ids and not (tracked and self.mode == "demo"):
            return {**out, "checked": 0}
        slots, errors = self._connect_all()
        broker_error = "; ".join(errors) or None
        single = len(slots) == 1                   # the usual set-up: exactly the behaviour before extra accounts
        main = slots[0]
        live = [x for x in slots if x is not None]
        by_login = {a.login: (b, a) for b, a in live}
        with self.read() as s:
            logins = dict(s.execute(select(ExecutionRequest.execution_request_id, ExecutionRequest.account_login).where(
                ExecutionRequest.execution_request_id.in_(open_ids + flight_ids + resting_ids))).all())

        def route(rid: str) -> tuple[BrokerAdapter, AccountInfo] | None:
            """Only the connection to the request's own account; a request with no account uses the main one."""
            login = logins.get(rid)
            if single or login is None:
                return main                        # one account: its own checks refuse a request for another account
            return by_login.get(login)             # None: that account's connection is down, so the request waits
        results: dict[str, str] = {}
        try:
            for rid in flight_ids:
                r = route(rid)
                if r is not None:
                    results[rid] = self.reconcile_request(rid, r[0])
            for rid in resting_ids:                # resting limit orders: filled? still wanted? (any mode: may cancel)
                r = route(rid)
                if r is not None:
                    results[rid] = self.watch_order(rid, r[0], r[1])
            for rid in open_ids:
                if self.timer() - start > budget:
                    results[rid] = "deferred (time budget)"
                    continue
                r = route(rid)
                err = broker_error if r is None else None
                if r is None and not single and logins.get(rid):
                    err = f"account {logins[rid]} is not connected" + (f" ({broker_error})" if broker_error else "")
                results[rid] = self.process(rid, r[0] if r else None, r[1] if r else None, err)
            if self.mode == "demo":
                for b, a in live:
                    if single:
                        out["positions"] = self.sync_positions(b, a)
                    else:                          # each account compares only its own positions
                        out.setdefault("positions_by_account", {})[f"…{a.login[-3:]}"] = self.sync_positions(
                            b, a, only_login=a.login, include_unassigned=(b, a) == main)
        finally:
            for b, _ in live:
                b.close()
        out.update({"checked": len(results), "results": results})
        if broker_error:
            out["broker"] = broker_error[:300]
        return out

    # ---- one request ---------------------------------------------------------------------------------------------------------
    def process(self, rid: str, broker: BrokerAdapter | None, account: AccountInfo | None,
                broker_error: str | None = None) -> str:
        with self.read() as s:
            row = s.get(ExecutionRequest, rid)
            if row is None or row.status not in ST.OPEN:
                return row.status if row else "missing"
            snapshot = {c.name: getattr(row, c.name) for c in ExecutionRequest.__table__.columns}
        checks: dict[str, Any] = {}
        plan: dict[str, Any] = {}
        try:
            if broker is None or account is None:
                checks["broker"] = {"ok": False, "detail": broker_error or "Broker not reachable."}
                raise _Wait(f"Broker not reachable: {broker_error or 'unknown error'}")
            if snapshot["kind"] == "trade":
                plan = self._check_trade(snapshot, broker, account, checks)
            else:
                plan = self._check_management(snapshot, broker, account, checks)
        except _Reject as exc:
            return self._finish_unsent(rid, ST.REJECTED, str(exc), checks)
        except _Wait as exc:
            return self._wait(rid, str(exc), checks, limited=not isinstance(exc, _WaitForPrice))
        except BrokerError as exc:
            checks["broker"] = {"ok": False, "detail": str(exc)[:300]}
            return self._wait(rid, f"Broker error during checks: {exc}", checks)
        if self.mode == "dry_run":
            with self.write() as s:
                row = s.get(ExecutionRequest, rid)
                self._apply_plan(row, plan, checks)
                row.mode = "dry_run"
                self._move(s, row, ST.DRY_RUN_READY, SERVICE_NAME, "Dry run: every check passed; nothing was sent.",
                           {"instruction": plan["instruction"].public()})
            return ST.DRY_RUN_READY
        return self._submit(rid, plan, checks, broker)

    def _apply_plan(self, row: ExecutionRequest, plan: dict[str, Any], checks: dict[str, Any]) -> None:
        ins: TradeInstruction = plan["instruction"]
        row.checks, row.checks_run = jsonable(checks), row.checks_run + 1
        row.broker_symbol, row.volume, row.market_price = plan.get("broker_symbol"), ins.volume, plan.get("price")
        if plan.get("order_expires_at") is not None:
            row.order_expires_at = plan["order_expires_at"]
        if ins.open_price is not None or ins.action in ("BUY", "SELL"):
            row.order_type = ins.action
        if plan.get("account_login"):
            row.account_login = plan["account_login"]
        if ins.stop_loss is not None:
            row.stop_loss = ins.stop_loss
        if ins.take_profit is not None:
            row.take_profit = ins.take_profit

    def _wait(self, rid: str, reason: str, checks: dict[str, Any], limited: bool = True) -> str:
        max_wait = timedelta(minutes=int(getattr(self.settings, "execution_max_wait_minutes", 10)))
        with self.write() as s:
            row = s.get(ExecutionRequest, rid)
            if row.status not in ST.OPEN:
                return row.status
            # EXECUTION_MAX_WAIT_MINUTES counts from the first pass of the current run of limited waits (stale quote, cap,
            # kill switch, broker error), not from when the request arrived: a request that waited for its price for
            # longer than that must not expire on the first broker hiccup (one MetaApi 429) after the price came back.
            prev = (row.checks or {}).get(LIMITED_SINCE) if isinstance(row.checks, dict) else None
            since = prev.get("since") if isinstance(prev, dict) else None
            if limited:
                since = since or self.now().isoformat()
                checks = {**checks, LIMITED_SINCE: {
                    "ok": False, "since": since,
                    "detail": f"waiting since {since[11:16]} UTC; expires after {max_wait} of waiting"}}
            row.checks, row.checks_run = jsonable(checks), row.checks_run + 1
            started = _parse_iso(since) if limited else None
            expired = limited and self.mode == "demo" and self.now() - (started or utc(row.first_seen_at)) > max_wait
        if expired:
            return self._finish_unsent(rid, ST.EXPIRED, f"Not executed: still waiting after {max_wait} ({reason}).", checks)
        with self.write() as s:
            row = s.get(ExecutionRequest, rid)
            self._move(s, row, ST.WAITING, SERVICE_NAME, reason)
        return ST.WAITING

    def _finish_unsent(self, rid: str, target: str, reason: str, checks: dict[str, Any]) -> str:
        with self.write() as s:
            row = s.get(ExecutionRequest, rid)
            if row.status not in ST.OPEN:
                return row.status
            row.checks = jsonable(checks)
            if self.mode == "dry_run" and target == ST.REJECTED:
                row.mode = "dry_run"
            elif self.mode == "demo":
                row.mode = "demo"
            self._move(s, row, target, SERVICE_NAME, reason, {"checks": checks})
            self._emit(s, "execution.order.rejected", row, {"reason": reason})
        self._report(rid)
        return target

    # ---- checks: new trade ---------------------------------------------------------------------------------------------------
    def _authorisation(self, snap: dict[str, Any], checks: dict[str, Any]) -> dict[str, Any]:
        auth = self.approvals.execution_authorisation(snap["execution_request_id"])
        if auth is None:
            checks["authorisation"] = {"ok": False, "detail": "Module 07 has no such hand-off."}
            raise _Reject("Module 07 does not know this execution request.")
        if not auth["hash_ok"] or auth["payload_hash"] != snap["payload_hash"]:
            checks["authorisation"] = {"ok": False, "detail": "Payload hash mismatch."}
            raise _Reject("The execution request does not match what Module 07 authorised (payload hash mismatch).")
        return auth

    def _account_checks(self, snap: dict[str, Any], account: AccountInfo, checks: dict[str, Any],
                        approved_login: str | None) -> None:
        if account.environment != "DEMO":
            checks["environment"] = {"ok": False, "detail": account.environment}
            self._alert(None, f"nondemo:{account.login}", "Execution refused: not a DEMO account",
                        f"Account {account.login} on {account.server} is {account.environment}. Module 09 only trades DEMO "
                        f"accounts; nothing was sent.")
            raise _Reject(f"Account {account.login} is a {account.environment} account. Module 09 only trades DEMO accounts.")
        checks["environment"] = {"ok": True, "detail": "DEMO"}
        allowed = self.allowed_logins()
        if account.login not in allowed:
            checks["account_allowed"] = {"ok": False, "detail": f"{account.login} not in EXECUTION_ALLOWED_LOGINS"}
            raise _Wait(f"Account {account.login} is not in EXECUTION_ALLOWED_LOGINS.")
        checks["account_allowed"] = {"ok": True, "detail": account.login}
        if approved_login and str(approved_login) != account.login:
            checks["account_match"] = {"ok": False, "detail": f"approved {approved_login}, connected {account.login}"}
            raise _Reject(f"The trade was approved for account {approved_login}, but the execution account is {account.login}.")
        checks["account_match"] = {"ok": True, "detail": account.login}
        if account.investor_mode is True:
            checks["trading_password"] = {"ok": False, "detail": "investor (read-only) password"}
            raise _Wait("The MetaApi account is connected with the investor (read-only) password, so the broker refuses "
                        "orders. Reconnect it with the trading password.")
        if account.trade_allowed is False:
            checks["trade_allowed"] = {"ok": False, "detail": "the broker does not allow trading on this account"}
            raise _Wait("The broker does not allow trading on this account right now.")
        checks["trade_allowed"] = {"ok": True, "detail": "trading allowed"}

    def _check_trade(self, snap: dict[str, Any], broker: BrokerAdapter, account: AccountInfo,
                     checks: dict[str, Any]) -> dict[str, Any]:
        rid = snap["execution_request_id"]
        auth = self._authorisation(snap, checks)
        if auth["kind"] != "trade" or not auth.get("approval"):
            raise _Reject("The hand-off is not linked to an approved trade.")
        a, p = auth["approval"], auth["payload"]
        problems = []
        if a["status"] not in ("EXECUTION_PENDING", "EXECUTION_SUBMITTED"):
            problems.append(f"approval status is {a['status']}")
        if not a["approved_by"] or a["rejected"]:
            problems.append("no valid APPROVED decision")
        if len(a["approved_by"]) < int(a.get("approvals_required") or 1):
            problems.append("fewer approvals than required")
        for field, key in (("symbol", "symbol"), ("direction", "direction"), ("stop_loss", "stop_loss"),
                           ("take_profit", "take_profit"), ("position_size", "approved_volume"),
                           ("risk_assessment_id", "risk_assessment_id")):
            av, pv = a.get(field), p.get(key)
            if field in ("stop_loss", "take_profit", "position_size"):
                if D(av) != D(pv):
                    problems.append(f"{key} differs from the approval ({pv} vs {av})")
            elif str(av or "") != str(pv or ""):
                problems.append(f"{key} differs from the approval ({pv} vs {av})")
        if D(p.get("stop_loss")) is None:
            problems.append("no stop-loss")
        if problems:
            checks["authorisation"] = {"ok": False, "detail": "; ".join(problems)}
            raise _Reject("Module 07 authorisation check failed: " + "; ".join(problems) + ".")
        checks["authorisation"] = {"ok": True, "detail": f"approved by {len(a['approved_by'])}; hash verified"}
        direction = str(p["direction"]).upper()
        symbol = str(p["symbol"]).upper()
        entry, sl, tp = D((p.get("entry") or {}).get("price")), D(p["stop_loss"]), D(p.get("take_profit"))
        approved = D(p["approved_volume"])
        if direction not in ("BUY", "SELL") or entry is None or sl is None or approved is None or approved <= 0:
            raise _Reject("The execution request is incomplete (direction, entry, stop-loss or volume).")
        # protection first: a kill switch holds the request without touching the broker for orders
        blocked = self._blocked_by(ExecutionRequest(symbol=symbol, account_login=snap["account_login"]), account.login)
        if blocked:
            checks["kill_switch"] = {"ok": False, "detail": "; ".join(blocked)}
            raise _Wait("Held by " + "; ".join(blocked))
        checks["kill_switch"] = {"ok": True, "detail": "no kill switch active"}
        self._account_checks(snap, account, checks, a.get("account_login") or p.get("account_reference"))
        # Module 06: fresh validation of the assessment the approval is bound to
        try:
            rv = self.risk.validate(str(p["risk_assessment_id"]))
        except Exception as exc:
            from aurum.risk.service import RiskError
            if isinstance(exc, RiskError) and exc.code == "NOT_FOUND":
                checks["risk"] = {"ok": False, "detail": "assessment not found"}
                raise _Reject("Module 06 has no such risk assessment.") from exc
            checks["risk"] = {"ok": False, "detail": f"Module 06 unavailable ({type(exc).__name__})"}
            raise _Wait("Module 06 could not validate the risk assessment.") from exc
        if not rv.get("valid") or rv.get("decision") not in ("PASS", "REVIEW"):
            checks["risk"] = {"ok": False, "detail": "; ".join(rv.get("reasons") or [str(rv.get("decision"))])}
            raise _Reject("Module 06 no longer validates the risk assessment: " + "; ".join(rv.get("reasons") or ["invalid"]))
        risk_volume = D(rv.get("final_volume"))
        if risk_volume is not None and risk_volume < approved:
            checks["risk"] = {"ok": False, "detail": f"Module 06 volume {risk_volume} below approved {approved}"}
            raise _Reject(f"Module 06 now allows {risk_volume} lots, less than the approved {approved}. Reassess and approve again.")
        checks["risk"] = {"ok": True, "detail": f"{rv.get('decision')} valid until {rv.get('expires_at')}"}
        # symbol
        broker_symbol = self.symbol_map().get(symbol)
        if not broker_symbol:
            checks["symbol"] = {"ok": False, "detail": "no broker symbol mapping"}
            raise _Reject(f"{symbol} has no broker symbol in config/instruments.yaml; instruments are never substituted.")
        spec = broker.symbol(broker_symbol)
        if spec is None:
            checks["symbol"] = {"ok": False, "detail": f"{broker_symbol} not available"}
            raise _Reject(f"The broker does not offer {broker_symbol}.")
        if spec.trade_mode in ("DISABLED", "CLOSEONLY") or (spec.trade_mode == "LONGONLY" and direction == "SELL") or \
                (spec.trade_mode == "SHORTONLY" and direction == "BUY"):
            checks["symbol"] = {"ok": False, "detail": f"trade mode {spec.trade_mode}"}
            raise _Reject(f"{broker_symbol} does not allow a {direction} now (trade mode {spec.trade_mode}).")
        if spec.order_types and "LIMIT" not in spec.order_types:
            checks["symbol"] = {"ok": False, "detail": f"{broker_symbol} does not accept limit orders"}
            raise _Reject(f"{broker_symbol} does not accept limit orders; new trades are limit orders at the approved entry.")
        checks["symbol"] = {"ok": True, "detail": f"{symbol} -> {broker_symbol}, trade mode {spec.trade_mode}"}
        # the trade idea: a limit order is only placed (and only kept) while the idea behind it is still valid
        idea_stop = self._idea_problem(a)
        if idea_stop:
            checks["idea"] = {"ok": False, "detail": idea_stop}
            raise _Reject(f"Not placed: {idea_stop}.")
        order_expires = self._order_expiry(a)
        checks["idea"] = {"ok": True, "detail": f"valid until {order_expires.isoformat()}"}
        # quote
        q = broker.quote(broker_symbol)
        if q is None:
            checks["quote"] = {"ok": False, "detail": "no price"}
            raise _Wait(f"No price for {broker_symbol} (market closed?).")
        age = (self.now() - utc(q.at)).total_seconds()
        max_age = int(getattr(self.settings, "execution_quote_max_age_seconds", 30))
        if age > max_age:
            checks["quote"] = {"ok": False, "detail": f"{age:.0f} s old"}
            raise _Wait(f"The {broker_symbol} price is {age:.0f} s old (market closed or feed stale).")
        price = q.ask if direction == "BUY" else q.bid
        offset = getattr(broker, "clock_offset", None)
        checks["quote"] = {"ok": True, "detail": f"bid {q.bid} ask {q.ask}, {age:.0f} s old"
                           + (f" (broker clock {offset} ahead of UTC, corrected)" if offset else "")}
        sign = 1 if direction == "BUY" else -1
        if sign * (price - sl) <= 0:
            checks["price"] = {"ok": False, "detail": f"price {price} beyond stop-loss {sl}"}
            raise _Reject(f"The price ({price}) has already passed the stop-loss ({sl}).")
        if tp is not None and sign * (tp - price) <= 0:
            checks["price"] = {"ok": False, "detail": f"price {price} beyond take-profit {tp}"}
            raise _Reject(f"The price ({price}) has already passed the take-profit ({tp}).")
        # limit order at the approved entry: a BUY LIMIT rests below the ask, a SELL LIMIT above the bid, at least the
        # broker's stop level away. When the price is already BETTER than the entry (below it for a buy, above it for a
        # sell) by at least one spread and by at most EXECUTION_MARKET_ENTRY_FRACTION of the entry-to-stop distance, the
        # trade enters at market at that better price. Otherwise, when the order cannot rest there, Module 09 waits.
        limit_price = round_price(entry, spec.digits)
        min_dist = spec.point * spec.stops_level
        stop_dist = abs(entry - sl)
        room = sign * (price - limit_price)            # > 0: the price still has to come to the entry
        market = False
        # A limit order also needs at least one spread of room: with less, the price can reach the entry while the order
        # travels, and the broker refuses it (TRADE_RETCODE_INVALID_PRICE, seen on 2026-12-28 with 0.5 points of room).
        rest_gap = max(min_dist, spec.point, q.ask - q.bid)
        if room < rest_gap:
            better = -room                             # > 0: the price is better than the entry by this much
            frac = Decimal(str(getattr(self.settings, "execution_market_entry_fraction", 0) or 0))
            cap = frac * stop_dist
            gap = max(q.ask - q.bid, spec.point)
            allowed = not spec.order_types or "MARKET" in spec.order_types
            clear = sign * (price - sl) >= max(min_dist, spec.point) and (tp is None or sign * (tp - price) >= max(min_dist, spec.point))
            if frac > 0 and allowed and clear and gap <= better <= cap:
                market = True
                checks["price"] = {"ok": True, "detail": f"{direction} at market: price {price} is {better} better than the "
                                                         f"entry {limit_price} (allowed {gap} to {cap:.{spec.digits}f})"}
            else:
                why = ("" if frac <= 0 else
                       f" (a market entry needs the price {gap} to {cap:.{spec.digits}f} better than the entry; it is "
                       f"{better} {'better' if better > 0 else 'away'})")
                checks["price"] = {"ok": False, "detail": f"price {price} is through the entry {limit_price} "
                                                          f"(a {direction} LIMIT needs the price {'above' if sign > 0 else 'below'} "
                                                          f"{limit_price + sign * rest_gap}){why}"}
                raise _WaitForPrice(f"The price ({price}) is already through the approved entry ({limit_price}), so a "
                                    f"{direction} LIMIT cannot rest there{why}. Waiting for the price to move back.")
        else:
            checks["price"] = {"ok": True, "detail": f"{direction} LIMIT at {limit_price}; price {price} is {room} away"}
        spread = q.ask - q.bid
        spread_limit = stop_dist * Decimal(str(getattr(self.settings, "execution_max_spread_fraction", 0.3)))
        if spread > spread_limit:
            checks["spread"] = {"ok": False, "detail": f"{spread} > {spread_limit}"}
            raise _Wait(f"The spread ({spread}) is too wide for this stop ({spread_limit} allowed).")
        checks["spread"] = {"ok": True, "detail": f"{spread}"}
        if abs(limit_price - sl) < min_dist or (tp is not None and abs(tp - limit_price) < min_dist):
            checks["stop_level"] = {"ok": False, "detail": f"stops must be at least {min_dist} from the entry"}
            raise _Reject(f"The stop-loss or take-profit is closer to the entry than the broker's stop level ({min_dist}).")
        checks["stop_level"] = {"ok": True, "detail": f"minimum distance {min_dist}"}
        # volume: never rounded up
        vol = floor_to_step(approved, spec.volume_step)
        if vol < spec.min_volume:
            checks["volume"] = {"ok": False, "detail": f"{approved} -> {vol}, minimum {spec.min_volume}"}
            raise _Reject(f"The approved volume {approved} is below the broker minimum {spec.min_volume} after rounding down "
                          f"to the lot step {spec.volume_step}. Reassess and approve again.")
        if vol > spec.max_volume:
            checks["volume"] = {"ok": False, "detail": f"{vol} above maximum {spec.max_volume}"}
            raise _Reject(f"The approved volume {vol} is above the broker maximum {spec.max_volume}.")
        checks["volume"] = {"ok": True, "detail": f"approved {approved}, sending {vol} (step {spec.volume_step})"}
        # margin (estimate at the entry: contract size x price / leverage, in the symbol's quote currency)
        if spec.contract_size and account.leverage:
            need = vol * spec.contract_size * (price if market else limit_price) / Decimal(account.leverage)
            if need > account.free_margin:
                checks["margin"] = {"ok": False, "detail": f"estimated {need:.2f} > free {account.free_margin}"}
                raise _Reject(f"Not enough free margin (needs about {need:.2f}, free {account.free_margin}).")
            checks["margin"] = {"ok": True, "detail": f"estimated {need:.2f} of free {account.free_margin} (estimate)"}
        else:
            checks["margin"] = {"ok": True, "detail": "not estimated (no contract size or leverage); the broker checks it"}
        # daily cap
        if self._sent_today() >= int(getattr(self.settings, "execution_max_orders_per_day", 5)):
            checks["daily_cap"] = {"ok": False, "detail": "EXECUTION_MAX_ORDERS_PER_DAY reached"}
            raise _Wait("Today's order limit (EXECUTION_MAX_ORDERS_PER_DAY) is reached.")
        checks["daily_cap"] = {"ok": True, "detail": f"{self._sent_today()} sent today"}
        # the broker also expires the order at the same time when the symbol allows a specified expiry (a backstop if
        # AURUM stops running); otherwise it is good-till-cancelled and AURUM cancels it
        broker_expiry = order_expires if (not spec.expiration_modes or "SPECIFIED" in spec.expiration_modes) else None
        if market:
            # slippage cap so the fill is no worse than the approved entry where the broker honours it (not under
            # SYMBOL_TRADE_EXECUTION_MARKET, which Exness uses: there the one-spread gap is the protection)
            slip = int((sign * (limit_price - price)) / spec.point) if spec.point else None
            ins = TradeInstruction(action=direction, symbol=broker_symbol, client_id=client_id_for(rid), comment=COMMENT,
                                   magic=MAGIC, volume=vol, stop_loss=round_price(sl, spec.digits),
                                   take_profit=round_price(tp, spec.digits) if tp is not None else None,
                                   slippage_points=slip)
        else:
            ins = TradeInstruction(action=f"{direction}_LIMIT", symbol=broker_symbol, client_id=client_id_for(rid),
                                   comment=COMMENT, magic=MAGIC, volume=vol, stop_loss=round_price(sl, spec.digits),
                                   take_profit=round_price(tp, spec.digits) if tp is not None else None,
                                   open_price=limit_price, expires_at=broker_expiry)
        return {"instruction": ins, "broker_symbol": broker_symbol, "price": price, "account_login": account.login,
                "assessment_id": str(p["risk_assessment_id"]), "order_expires_at": None if market else order_expires}

    def _idea_problem(self, approval: dict[str, Any]) -> str | None:
        """Why the trade idea no longer supports a (resting) limit order, or None."""
        status = approval.get("idea_status")
        if status and status != "active":
            return f"the trade idea is {status}"
        exp = _parse(approval.get("idea_expires_at"))
        if exp is not None and exp <= self.now():
            return f"the trade idea expired at {exp.isoformat()}"
        return None

    def _order_expiry(self, approval: dict[str, Any]) -> datetime:
        cap = self.now() + timedelta(hours=int(getattr(self.settings, "execution_limit_max_hours", 24)))
        exp = _parse(approval.get("idea_expires_at"))
        out = min(cap, exp) if exp is not None else cap
        return out.replace(microsecond=0)

    def _sent_today(self) -> int:
        day = self.now().replace(hour=0, minute=0, second=0, microsecond=0)
        with self.read() as s:
            return s.execute(select(func.count()).select_from(ExecutionRequest).where(
                ExecutionRequest.kind == "trade", ExecutionRequest.submitted_at >= day)).scalar_one()

    # ---- checks: position management -----------------------------------------------------------------------------------------
    def _check_management(self, snap: dict[str, Any], broker: BrokerAdapter, account: AccountInfo,
                          checks: dict[str, Any]) -> dict[str, Any]:
        rid = snap["execution_request_id"]
        auth = self._authorisation(snap, checks)
        m, p = auth.get("management"), auth["payload"]
        if auth["kind"] != "management" or not m:
            raise _Reject("The hand-off is not linked to an approved management request.")
        if m["status"] not in ("EXECUTION_PENDING", "EXECUTION_SUBMITTED") or not m["approved_by"]:
            checks["authorisation"] = {"ok": False, "detail": f"status {m['status']}"}
            raise _Reject(f"The management request is {m['status']}, not approved for execution.")
        if str(m["action"]) != str(p.get("action")) or str(m["position_id"]) != str(p.get("position_id")):
            raise _Reject("The hand-off does not match the approved management request.")
        checks["authorisation"] = {"ok": True, "detail": f"{m['action']} approved; hash verified"}
        action = str(m["action"])
        kind = MANAGEMENT_ACTIONS.get(action)
        if kind is None:
            checks["action"] = {"ok": False, "detail": f"{action} not supported"}
            raise _Reject(f"Module 09 does not carry out {action} yet; nothing was changed.")
        blocked = self._blocked_by(ExecutionRequest(symbol=m["symbol"], account_login=m["account_login"]), account.login)
        if blocked and kind != "CLOSE":            # closing reduces risk: allowed under a kill switch
            checks["kill_switch"] = {"ok": False, "detail": "; ".join(blocked)}
            raise _Wait("Held by " + "; ".join(blocked))
        checks["kill_switch"] = {"ok": True, "detail": "closing is allowed under a kill switch" if blocked else "none active"}
        self._account_checks(snap, account, checks, m.get("account_login"))
        pos = next((x for x in broker.positions() if x.position_id == str(m["position_id"])), None)
        if pos is None:
            checks["position"] = {"ok": False, "detail": "not open at the broker"}
            raise _Reject(f"Position {m['position_id']} is not open at the broker.")
        expected = self.symbol_map().get(str(m["symbol"]).upper())
        if expected and pos.symbol != expected:
            raise _Reject(f"Position {pos.position_id} is {pos.symbol}, not {expected}.")
        checks["position"] = {"ok": True, "detail": f"{pos.side} {pos.volume} {pos.symbol}"}
        spec = broker.symbol(pos.symbol)
        if spec is None:
            raise _Wait(f"No specification for {pos.symbol}.")
        params = m.get("params") or {}
        ins_kw: dict[str, Any] = {"position_id": pos.position_id}
        if kind == "MODIFY":
            if params.get("risk_assessment_id"):                  # a wider stop carries its own Module 06 assessment
                rv = self.risk.validate(str(params["risk_assessment_id"]))
                if not rv.get("valid") or rv.get("decision") != "PASS":
                    raise _Reject("Module 06 no longer validates the assessment for the wider stop.")
            q = broker.quote(pos.symbol)
            if q is None:
                raise _Wait(f"No price for {pos.symbol}.")
            price = q.bid if pos.side == "BUY" else q.ask
            sign = 1 if pos.side == "BUY" else -1
            new_sl, new_tp = D(params.get("stop_loss")), D(params.get("take_profit"))
            if new_sl is None and new_tp is None:
                raise _Reject("The management request has no new stop-loss or take-profit.")
            min_dist = spec.point * spec.stops_level
            freeze = spec.point * spec.freeze_level
            if new_sl is not None and (sign * (price - new_sl) <= 0 or abs(price - new_sl) < min_dist):
                raise _Wait(f"The new stop-loss {new_sl} is not valid against the price {price} right now.")
            if new_tp is not None and (sign * (new_tp - price) <= 0 or abs(new_tp - price) < min_dist):
                raise _Wait(f"The new take-profit {new_tp} is not valid against the price {price} right now.")
            for cur in (pos.stop_loss, pos.take_profit):
                if cur is not None and freeze and abs(price - cur) <= freeze:
                    raise _Wait("The position is inside the broker's freeze level; it cannot be changed right now.")
            ins_kw.update(stop_loss=round_price(new_sl, spec.digits) if new_sl is not None else pos.stop_loss,
                          take_profit=round_price(new_tp, spec.digits) if new_tp is not None else pos.take_profit)
            checks["levels"] = {"ok": True, "detail": f"SL {ins_kw['stop_loss']} TP {ins_kw['take_profit']} vs price {price}"}
        elif kind == "CLOSE_PARTIAL":
            want = D(params.get("volume"))
            vol = floor_to_step(want, spec.volume_step) if want is not None else None
            if vol is None or vol < spec.min_volume or vol >= pos.volume:
                raise _Reject(f"The partial close volume ({want}) is not valid for a {pos.volume} lot position "
                              f"(step {spec.volume_step}, minimum {spec.min_volume}).")
            ins_kw["volume"] = vol
            checks["volume"] = {"ok": True, "detail": f"closing {vol} of {pos.volume}"}
        ins = TradeInstruction(action=kind, symbol=pos.symbol, client_id=client_id_for(rid), comment=COMMENT, magic=MAGIC,
                               **ins_kw)
        return {"instruction": ins, "broker_symbol": pos.symbol, "price": None, "account_login": account.login,
                "position_before": {"volume": str(pos.volume), "stop_loss": str(pos.stop_loss), "take_profit": str(pos.take_profit)}}

    # ---- sending -------------------------------------------------------------------------------------------------------------
    def _submit(self, rid: str, plan: dict[str, Any], checks: dict[str, Any], broker: BrokerAdapter) -> str:
        ins: TradeInstruction = plan["instruction"]
        now = self.now()
        with self.write() as s:
            row = s.get(ExecutionRequest, rid)
            if row is None or row.status not in ST.OPEN:
                return row.status if row else "missing"
            version = row.version
            claimed = s.execute(update(ExecutionRequest).where(ExecutionRequest.execution_request_id == rid,
                                                               ExecutionRequest.version == version,
                                                               ExecutionRequest.status.in_(ST.OPEN))
                                .values(version=version + 1)).rowcount
            if claimed != 1:
                return "claimed by another worker"
            s.refresh(row)
            if row.kind == "trade" and self._count_sent(s, now) >= int(getattr(self.settings, "execution_max_orders_per_day", 5)):
                row.checks = jsonable({**checks, "daily_cap": {"ok": False, "detail": "reached"}})
                self._move(s, row, ST.WAITING, SERVICE_NAME, "Today's order limit is reached.")
                return ST.WAITING
            self._apply_plan(row, plan, checks)
            row.mode, row.submitted_at = "demo", now
            self._move(s, row, ST.SUBMITTING, SERVICE_NAME, "All checks passed; sending to the broker.",
                       {"instruction": ins.public()})
            s.add(ExecutionAttempt(execution_request_id=rid, request=jsonable(ins.public()), outcome="sent", started_at=now))
            self._emit(s, "execution.submitted", row, {"order_ticket": None, "volume": str(ins.volume) if ins.volume else None})
        self._report(rid)                                  # Module 07: EXECUTION_SUBMITTED
        if plan.get("assessment_id"):
            try:
                self.risk.consume(plan["assessment_id"], f"Module 09 execution {rid}", None)
            except Exception as exc:  # noqa: BLE001 - not consumed = not valid: nothing is sent
                return self._settle(rid, ST.REJECTED, f"Module 06 refused to mark the assessment used: {exc}", None,
                                    attempt="rejected")
        t0 = self.timer()
        try:
            result = broker.send(ins)
        except BrokerRefused as exc:
            return self._settle(rid, ST.REJECTED, f"The broker refused the order: {exc} ({exc.code or 'no code'}).",
                                {"refused": exc.body}, attempt="rejected", latency=self.timer() - t0)
        except BrokerAmbiguous as exc:
            out = self._settle(rid, ST.UNKNOWN, f"Outcome unknown: {exc}. Reconciling with the broker; it will not be sent "
                                                f"again.", None, attempt="unknown", latency=self.timer() - t0)
            return out
        except BrokerError as exc:                         # could not connect: the request never left
            return self._settle(rid, ST.REJECTED, f"Could not reach the broker to send the order; nothing was sent ({exc}).",
                                None, attempt="rejected", latency=self.timer() - t0)
        return self._apply_result(rid, result, broker, latency=self.timer() - t0)

    @staticmethod
    def _count_sent(s: Session, now: datetime) -> int:
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return s.execute(select(func.count()).select_from(ExecutionRequest).where(
            ExecutionRequest.kind == "trade", ExecutionRequest.submitted_at >= day)).scalar_one()

    def _apply_result(self, rid: str, result: TradeResult, broker: BrokerAdapter, latency: float | None = None) -> str:
        with self.read() as s:
            row = s.get(ExecutionRequest, rid)
            kind, action = row.kind, row.order_type
        fill: dict[str, Any] = {"broker_order_id": result.order_id, "position_id": result.position_id or None}
        if kind == "trade":
            target = {"done": ST.FILLED, "partial": ST.PARTIALLY_FILLED, "placed": ST.PLACED}[result.outcome]
            if str(action or "").endswith("_LIMIT"):
                # MT5 answers TRADE_RETCODE_DONE (not PLACED) when a pending order is accepted: "done" means the order
                # is at the broker, not that it filled. Only a position with its client id proves a fill.
                target = ST.PLACED
            pos = self._find_position(broker, row.client_id, result.position_id)   # confirm with broker records
            if pos is not None:
                fill.update(position_id=pos.position_id, executed_volume=pos.volume, fill_price=pos.open_price,
                            position_open=True)
                target = ST.PARTIALLY_FILLED if pos.volume < (row.volume or pos.volume) else ST.FILLED
                reason = f"Broker confirmed: {result.code}; position {pos.position_id} open."
                sign = 1 if str(action or "").startswith("BUY") else -1
                if action in ("BUY", "SELL") and row.requested_price is not None and pos.open_price is not None and \
                        sign * (pos.open_price - row.requested_price) > 0:
                    self._alert(row, f"slip:{rid}", f"Market entry filled worse than the approved entry ({row.symbol})",
                                f"{action} {row.symbol} filled at {pos.open_price}, worse than the approved entry "
                                f"{row.requested_price}: the price moved between the check and the fill. The stop-loss and "
                                f"take-profit are unchanged.", "high")
            elif target == ST.PLACED:
                reason = (f"Limit order placed: {row.order_type} {row.volume} {row.broker_symbol} at {row.requested_price}, "
                          f"stop-loss {row.stop_loss}, take-profit {row.take_profit}. It fills only if the price reaches the "
                          f"entry; AURUM cancels it by {row.order_expires_at.isoformat() if row.order_expires_at else 'the idea expiry'}.")
                fill["position_id"] = None
            else:
                fill["position_open"] = True if result.position_id else None
                fill["executed_volume"] = row.volume if target == ST.FILLED else None
                reason = f"Broker confirmed: {result.code}. Position not yet listed; reconciliation follows."
        else:
            target = ST.CLOSED if action == "CLOSE" else ST.MODIFIED
            reason = f"Broker confirmed {action}: {result.code}."
        return self._settle(rid, target, reason, result.raw, attempt=result.outcome, latency=latency, fields=fill)

    def _settle(self, rid: str, target: str, reason: str, response: dict[str, Any] | None, *, attempt: str,
                latency: float | None = None, fields: dict[str, Any] | None = None, actor: str = SERVICE_NAME) -> str:
        with self.write() as s:
            row = s.get(ExecutionRequest, rid)
            if target == row.status:
                return target
            for k, v in (fields or {}).items():
                setattr(row, k, v)
            self._move(s, row, target, actor, reason, {"response": response})
            att = s.execute(select(ExecutionAttempt).where(ExecutionAttempt.execution_request_id == rid)).scalar_one_or_none()
            if att is not None and att.outcome in ("sent", "unknown"):
                att.outcome, att.response, att.finished_at = attempt, jsonable(response), self.now()
                att.latency_ms = int(latency * 1000) if latency is not None else att.latency_ms
                att.error = reason[:2000] if target in (ST.REJECTED, ST.UNKNOWN, ST.FAILED) else None
            event = {ST.FILLED: "execution.order.filled", ST.PARTIALLY_FILLED: "execution.order.partially_filled",
                     ST.ACCEPTED: "execution.order.accepted", ST.REJECTED: "execution.order.rejected",
                     ST.UNKNOWN: "execution.outcome.unknown", ST.MANUAL_REVIEW: "execution.reconciliation.required",
                     ST.MODIFIED: "execution.position.modified", ST.CLOSED: "execution.position.closed",
                     ST.FAILED: "execution.order.rejected", ST.PLACED: "execution.order.placed",
                     ST.CANCELLED: "execution.order.cancelled"}.get(target)
            if event:
                self._emit(s, event, row, {"order_ticket": row.broker_order_id, "position_id": row.position_id,
                                           "fill_price": str(row.fill_price) if row.fill_price is not None else None,
                                           "executed_volume": str(row.executed_volume) if row.executed_volume is not None
                                           else None, "reason": reason})
            if target in (ST.FILLED, ST.PARTIALLY_FILLED) and row.kind == "trade":
                self._emit(s, "execution.position.opened", row, {"position_id": row.position_id,
                                                                  "fill_price": str(row.fill_price) if row.fill_price else None})
            snapshot = row
            kind, position_id = row.kind, row.position_id
        if target in (ST.UNKNOWN, ST.MANUAL_REVIEW):
            self._alert(snapshot, f"{target}:{rid}", f"Execution outcome {'unknown' if target == ST.UNKNOWN else 'needs review'}: "
                        f"{snapshot.action} {snapshot.symbol}", reason)
        self._report(rid)
        if kind == "management" and target in (ST.MODIFIED, ST.CLOSED) and position_id:
            self._refresh_managed_position(rid)
        return target

    @staticmethod
    def _find_position(broker: BrokerAdapter, client_id: str, position_id: str | None) -> BrokerPosition | None:
        try:
            for p in broker.positions():
                if (position_id and p.position_id == position_id) or (p.client_id and p.client_id == client_id):
                    return p
        except BrokerError:
            return None
        return None

    # ---- resting limit orders ------------------------------------------------------------------------------------------------
    def watch_order(self, rid: str, broker: BrokerAdapter, account: AccountInfo) -> str:
        """One look at a resting limit order: settle it when it filled or the broker removed it, cancel it when it is no
        longer wanted. Never places anything."""
        with self.read() as s:
            row = s.get(ExecutionRequest, rid)
            if row is None or row.status not in ST.RESTING:
                return row.status if row else "missing"
            snap = {c.name: getattr(row, c.name) for c in ExecutionRequest.__table__.columns}
        cid, oid = snap["client_id"], snap["broker_order_id"]
        try:
            mine = next((o for o in broker.orders() if (oid and o.order_id == oid) or o.client_id == cid), None)
            pos = next((x for x in broker.positions() if x.client_id == cid), None)
        except BrokerError as exc:
            return f"{ST.PLACED} (broker: {str(exc)[:80]})"
        if pos is not None:                                # the price reached the entry
            if mine is not None:                           # partly filled: the rest is not left behind unattended
                self._cancel_order(rid, mine.order_id, "The limit order filled in part; the unfilled rest is cancelled.",
                                   broker, settle=False)
            target = ST.PARTIALLY_FILLED if snap["volume"] and pos.volume < snap["volume"] else ST.FILLED
            return self._settle(rid, target, f"Limit order filled: position {pos.position_id}, {pos.volume} lots at "
                                f"{pos.open_price}.", None, attempt="done",
                                fields={"position_id": pos.position_id, "executed_volume": pos.volume,
                                        "fill_price": pos.open_price, "position_open": True, "order_missing_since": None})
        if mine is None:
            return self._order_gone(rid, snap, broker)
        reason = self._cancel_reason(snap, broker, account)
        if reason:
            return self._cancel_order(rid, mine.order_id, reason, broker)
        with self.write() as s:
            r = s.get(ExecutionRequest, rid)
            r.checks_run, r.order_missing_since, r.updated_at = r.checks_run + 1, None, self.now()
        return ST.PLACED

    def _order_gone(self, rid: str, snap: dict[str, Any], broker: BrokerAdapter) -> str:
        """The order is no longer pending and no position carries its client id: filled and already closed, cancelled or
        expired at the broker, or (if nothing explains it) a person must look."""
        cid, now = snap["client_id"], self.now()
        since = (utc(snap["submitted_at"]) or now) - timedelta(minutes=5)
        try:
            deal = next((d for d in broker.deals(since, now + timedelta(minutes=1))
                         if d.client_id == cid and d.entry in ("IN", "INOUT")), None)
            hist = None if deal else next((h for h in broker.history_orders(since, now + timedelta(minutes=1))
                                           if h.client_id == cid or h.order_id == snap["broker_order_id"]), None)
        except BrokerError as exc:
            return f"{ST.PLACED} (broker: {str(exc)[:80]})"
        if deal is not None:
            target = ST.PARTIALLY_FILLED if snap["volume"] and deal.volume < snap["volume"] else ST.FILLED
            return self._settle(rid, target, f"Limit order filled (deal {deal.deal_id} at {deal.price}); the position is "
                                f"already closed.", None, attempt="done",
                                fields={"position_id": deal.position_id, "executed_volume": deal.volume,
                                        "fill_price": deal.price, "position_open": False})
        if hist is not None and hist.state in ("CANCELED", "EXPIRED", "REJECTED"):
            why = snap["cancel_reason"] or ("its expiry time passed" if hist.state == "EXPIRED" else
                                            "it was cancelled outside AURUM" if hist.state == "CANCELED" else
                                            "the broker rejected it")
            return self._settle(rid, ST.CANCELLED, f"The limit order is {hist.state.lower()} at the broker ({why}). "
                                f"Nothing was filled.", None, attempt="done")
        review_after = timedelta(minutes=int(getattr(self.settings, "execution_unknown_review_minutes", 5)))
        missing = utc(snap["order_missing_since"])
        if missing is None:
            with self.write() as s:
                r = s.get(ExecutionRequest, rid)
                r.order_missing_since = now
            return ST.PLACED
        if now - missing >= review_after:
            return self._settle(rid, ST.MANUAL_REVIEW, f"The limit order {snap['broker_order_id']} is no longer pending, and "
                                f"no position, deal or order history explains it after {review_after}. Check the account "
                                f"and settle it (execution:resolve). Nothing will be sent again.", None, attempt="unknown")
        return ST.PLACED

    def _cancel_reason(self, snap: dict[str, Any], broker: BrokerAdapter, account: AccountInfo) -> str | None:
        if snap["cancel_reason"]:
            return snap["cancel_reason"]
        blocked = self._blocked_by(ExecutionRequest(symbol=snap["symbol"], account_login=snap["account_login"]), account.login)
        if blocked:
            return "Stopped by " + "; ".join(blocked)
        locks = self._risk_locks(snap["symbol"], snap["account_login"] or account.login)
        if locks:
            return ("Cancelled because Module 06 locked new trading: "
                    + "; ".join(str(lk.get("reason") or lk.get("scope")) for lk in locks)[:600] + ".")
        if self.mode != "demo":
            return f"Execution mode is now {self.mode}; resting orders are cancelled outside demo mode."
        exp = utc(snap["order_expires_at"])
        if exp is not None and exp <= self.now():
            return f"The limit order reached its expiry ({exp.isoformat()}) without filling."
        auth = self.approvals.execution_authorisation(snap["execution_request_id"]) or {}
        a = auth.get("approval") or {}
        if a:
            problem = self._idea_problem(a)
            if problem:
                return f"Cancelled because {problem}."
            if a.get("status") not in ("EXECUTION_PENDING", "EXECUTION_SUBMITTED"):
                return f"The approval is now {a.get('status')}."
        tp = snap["take_profit"]
        if tp is not None and snap["broker_symbol"]:
            q = broker.quote(snap["broker_symbol"])
            if q is not None:
                buy = str(snap["action"]).upper() == "BUY"
                if (buy and q.ask >= tp) or (not buy and q.bid <= tp):
                    return (f"The price reached the take-profit ({tp}) before the entry filled; the setup has played "
                            f"out without this trade.")
        return None

    def _risk_locks(self, symbol: str | None, account_login: str | None) -> list[dict[str, Any]]:
        """Active Module 06 locks covering a resting order. A lock appearing after approval (daily loss limit, a manual
        lock) means Module 06 would no longer allow this trade, so the order that has not filled yet is cancelled. Empty
        when Module 06 cannot be asked (the order is then left as it is; its other cancel conditions still apply)."""
        fn = getattr(self.risk, "active_locks", None)
        if fn is None:
            return []
        try:
            return list(fn(symbol, account_login) or [])
        except Exception as exc:  # noqa: BLE001 - a Module 06 read problem must not stop the watch pass
            log.warning("Module 06 locks unavailable for the resting-order check", extra={"error": str(exc)[:200]})
            return []

    def _cancel_order(self, rid: str, order_id: str, reason: str, broker: BrokerAdapter, settle: bool = True) -> str:
        """Cancels a resting order. A cancel only ever reduces exposure, so one that fails or times out is tried again on
        the next pass; the order itself is never sent again."""
        now = self.now()
        with self.write() as s:
            row = s.get(ExecutionRequest, rid)
            if row.status not in ST.RESTING:
                return row.status
            if not row.cancel_reason:
                row.cancel_reason, row.cancel_requested_at = reason[:2000], now
                row.cancel_requested_by = row.cancel_requested_by or SERVICE_NAME
            cid, symbol = row.client_id, row.broker_symbol or row.symbol or ""
        ins = TradeInstruction(action="CANCEL", symbol=symbol, client_id=cid, comment=COMMENT, magic=MAGIC, order_id=order_id)
        try:
            result = broker.send(ins)
        except BrokerRefused as exc:                    # usually: it filled or vanished a moment ago; the next pass sees it
            self._log(rid, f"Cancel refused by the broker ({exc.code or exc}); checking the order again next pass.",
                      {"cancel": ins.public(), "refused": exc.body})
            return ST.PLACED
        except BrokerError as exc:                       # unreachable or no answer: try again next pass
            self._log(rid, f"Cancel not confirmed ({type(exc).__name__}: {str(exc)[:200]}); it is tried again next pass.",
                      {"cancel": ins.public()})
            return ST.PLACED
        if not settle:
            self._log(rid, f"Cancelled the unfilled rest of order {order_id}: {reason}", {"cancel": ins.public()})
            return ST.PLACED
        return self._settle(rid, ST.CANCELLED, f"Limit order cancelled before it filled: {reason}", result.raw,
                            attempt="done")

    def _log(self, rid: str, reason: str, details: dict[str, Any] | None = None) -> None:
        """A history line for a resting order whose state does not change (cancel attempts)."""
        with self.write() as s:
            row = s.get(ExecutionRequest, rid)
            s.add(ExecutionTransition(execution_request_id=rid, from_status=row.status, to_status=row.status, actor=SERVICE_NAME,
                                      reason=reason[:2000], details=jsonable(details), at=self.now()))
            row.message, row.updated_at = reason[:2000], self.now()

    def cancel_request(self, who: Any, rid: str, body: dict[str, Any]) -> dict[str, Any]:
        """A person cancels one resting limit order (or a request not yet sent). Only ever reduces exposure."""
        reason = str(body.get("reason") or "").strip()
        if not reason:
            raise ExecutionError(422, "REASON_REQUIRED", "Say why the order is being cancelled.")
        with self.read() as s:
            row = s.get(ExecutionRequest, rid)
            if row is None:
                raise ExecutionError(404, "NOT_FOUND", "Execution request not found.")
            status, kind = row.status, row.kind
        text_ = f"Cancelled by {who.username}: {reason}"
        if status in ST.OPEN:
            self._finish_unsent(rid, ST.REJECTED, f"{text_} Nothing was sent.", {})
            return self.request_detail(rid)
        if status not in ST.RESTING or kind != "trade":
            raise ExecutionError(409, "NOT_CANCELLABLE", f"The request is {status}; only a resting limit order (or one not yet "
                                                         f"sent) can be cancelled.")
        with self.write() as s:
            row = s.get(ExecutionRequest, rid)
            if row.status in ST.RESTING:
                row.cancel_reason, row.cancel_requested_at, row.cancel_requested_by = text_[:2000], self.now(), who.username
        self.sweep_orders()
        return self.request_detail(rid)

    def sweep_orders(self) -> dict[str, str]:
        """Looks at every resting order now (after a kill switch or a cancel), so a stop takes effect at once instead of
        on the next worker pass. Best effort: anything not done here is done by the next pass."""
        with self.read() as s:
            ids = list(s.execute(select(ExecutionRequest.execution_request_id).where(
                ExecutionRequest.status.in_(ST.RESTING))).scalars())
        if not ids:
            return {}
        out: dict[str, str] = {}
        if len(self.broker_factories()) > 1:
            return self._sweep_each_account(ids)
        broker = None
        try:
            broker = self.broker()
            account = broker.connect()
            for rid in ids:
                out[rid] = self.watch_order(rid, broker, account)
        except Exception as exc:  # noqa: BLE001 - the next worker pass tries again
            log.warning("Resting order sweep failed", extra={"error": str(exc)[:200]})
        finally:
            if broker is not None:
                try:
                    broker.close()
                except Exception:  # noqa: BLE001
                    pass
        return out

    def _sweep_each_account(self, ids: list[str]) -> dict[str, str]:
        """sweep_orders with several accounts: each resting order is looked at only on its own account's connection."""
        out: dict[str, str] = {}
        slots: list[tuple[BrokerAdapter, AccountInfo] | None] = []
        try:
            slots, _ = self._connect_all()
            by_login = {x[1].login: x for x in slots if x is not None}
            with self.read() as s:
                logins = dict(s.execute(select(ExecutionRequest.execution_request_id, ExecutionRequest.account_login)
                                        .where(ExecutionRequest.execution_request_id.in_(ids))).all())
            for rid in ids:
                r = by_login.get(logins.get(rid)) if logins.get(rid) else slots[0]
                if r is not None:
                    out[rid] = self.watch_order(rid, r[0], r[1])
        except Exception as exc:  # noqa: BLE001 - the next worker pass tries again
            log.warning("Resting order sweep failed", extra={"error": str(exc)[:200]})
        finally:
            for x in slots:
                if x is not None:
                    try:
                        x[0].close()
                    except Exception:  # noqa: BLE001
                        pass
        return out

    # ---- reconciliation of uncertain outcomes --------------------------------------------------------------------------------
    def reconcile_request(self, rid: str, broker: BrokerAdapter) -> str:
        with self.read() as s:
            row = s.get(ExecutionRequest, rid)
            if row is None or row.status not in ST.IN_FLIGHT:
                return row.status if row else "missing"
            snap = {c.name: getattr(row, c.name) for c in ExecutionRequest.__table__.columns}
        now = self.now()
        sent_at = utc(snap["submitted_at"]) or utc(snap["updated_at"])
        if snap["status"] == ST.SUBMITTING and now - sent_at < STALE_SUBMITTING:
            return ST.SUBMITTING                           # another worker may be sending right now
        if snap["status"] == ST.SUBMITTING:
            with self.write() as s:
                row = s.get(ExecutionRequest, rid)
                if row.status == ST.SUBMITTING:
                    self._move(s, row, ST.UNKNOWN, SERVICE_NAME, "Left in SUBMITTING (worker stopped mid-send); reconciling.")
            snap["status"] = ST.UNKNOWN
        if snap["status"] == ST.MANUAL_REVIEW:
            return ST.MANUAL_REVIEW
        try:
            found = self._search_broker(snap, broker, sent_at)
        except BrokerError as exc:
            return f"{ST.UNKNOWN} (broker: {str(exc)[:80]})"
        if found is not None:
            target, fields, reason = found
            with self.write() as s:
                row = s.get(ExecutionRequest, rid)
                self._emit(s, "execution.reconciliation.completed", row, {"result": target}, key=f"m09:rec:{rid}:{target}")
            return self._settle(rid, target, reason, None, attempt="done", fields=fields)
        review_after = timedelta(minutes=int(getattr(self.settings, "execution_unknown_review_minutes", 5)))
        if now - sent_at >= review_after:
            return self._settle(rid, ST.MANUAL_REVIEW, f"No trace of the order at the broker {review_after} after sending. "
                                f"Check the account and settle it (execution:resolve). It will not be sent again.", None,
                                attempt="unknown")
        return ST.UNKNOWN

    def _search_broker(self, snap: dict[str, Any], broker: BrokerAdapter, sent_at: datetime
                       ) -> tuple[str, dict[str, Any], str] | None:
        cid = snap["client_id"]
        if snap["kind"] == "trade":
            for p in broker.positions():
                if p.client_id == cid:
                    tgt = ST.PARTIALLY_FILLED if snap["volume"] and p.volume < snap["volume"] else ST.FILLED
                    return tgt, {"position_id": p.position_id, "executed_volume": p.volume, "fill_price": p.open_price,
                                 "position_open": True}, f"Reconciled: position {p.position_id} found by client id."
            for d in broker.deals(sent_at - timedelta(minutes=5), self.now() + timedelta(minutes=1)):
                if d.client_id == cid and d.entry in ("IN", "INOUT"):
                    tgt = ST.PARTIALLY_FILLED if snap["volume"] and d.volume < snap["volume"] else ST.FILLED
                    return tgt, {"position_id": d.position_id, "broker_order_id": d.order_id, "executed_volume": d.volume,
                                 "fill_price": d.price, "position_open": False}, \
                        f"Reconciled: deal {d.deal_id} found by client id (position already closed)."
            for o in broker.orders():
                if o.client_id == cid:
                    return ST.PLACED, {"broker_order_id": o.order_id}, \
                        f"Reconciled: limit order {o.order_id} found resting at the broker."
            for h in broker.history_orders(sent_at - timedelta(minutes=5), self.now() + timedelta(minutes=1)):
                if h.client_id == cid and h.state in ("CANCELED", "EXPIRED", "REJECTED"):
                    return ST.CANCELLED, {"broker_order_id": h.order_id}, \
                        f"Reconciled: the limit order {h.order_id} was placed and is now {h.state.lower()} at the broker."
            return None
        pos = next((p for p in broker.positions() if p.position_id == snap["position_id"]), None)
        if snap["order_type"] == "CLOSE":
            if pos is None:
                return ST.CLOSED, {}, "Reconciled: the position is no longer open."
            return None
        if pos is None:
            return None
        if snap["order_type"] == "MODIFY" and pos.stop_loss == snap["stop_loss"] and pos.take_profit == snap["take_profit"]:
            return ST.MODIFIED, {}, "Reconciled: the position carries the new stop-loss and take-profit."
        if snap["order_type"] == "CLOSE_PARTIAL":
            for d in broker.deals(sent_at - timedelta(minutes=5), self.now() + timedelta(minutes=1)):
                if d.position_id == snap["position_id"] and d.entry in ("OUT", "OUT_BY") and d.at >= sent_at - timedelta(seconds=5):
                    return ST.MODIFIED, {}, f"Reconciled: closing deal {d.deal_id} found."
        return None

    def resolve(self, who: Any, rid: str, body: dict[str, Any]) -> dict[str, Any]:
        """A person settles a request in MANUAL_REVIEW after checking the account. Recorded with their name."""
        outcome = str(body.get("outcome") or "").upper()
        note = str(body.get("note") or "").strip()
        if outcome not in ST.TRANSITIONS[ST.MANUAL_REVIEW]:
            raise ExecutionError(422, "INVALID_OUTCOME", f"outcome must be one of {', '.join(ST.TRANSITIONS[ST.MANUAL_REVIEW])}.")
        if not note:
            raise ExecutionError(422, "NOTE_REQUIRED", "Say what you found on the account.")
        with self.read() as s:
            row = s.get(ExecutionRequest, rid)
            if row is None:
                raise ExecutionError(404, "NOT_FOUND", "Execution request not found.")
            if row.status != ST.MANUAL_REVIEW:
                raise ExecutionError(409, "NOT_IN_REVIEW", f"The request is {row.status}, not MANUAL_REVIEW.")
        fields: dict[str, Any] = {}
        if body.get("position_id"):
            fields["position_id"] = str(body["position_id"])[:32]
            fields["position_open"] = outcome in (ST.FILLED, ST.PARTIALLY_FILLED)
        if D(body.get("executed_volume")) is not None:
            fields["executed_volume"] = D(body.get("executed_volume"))
        if D(body.get("fill_price")) is not None:
            fields["fill_price"] = D(body.get("fill_price"))
        self._settle(rid, outcome, f"Settled by {who.username}: {note}", {"resolved_by": who.username}, attempt="done",
                     fields=fields, actor=who.username)
        return self.request_detail(rid)

    # ---- positions and discrepancies -----------------------------------------------------------------------------------------
    def sync_positions(self, broker: BrokerAdapter, account: AccountInfo, only_login: str | None = None,
                       include_unassigned: bool = True) -> dict[str, Any]:
        """Keeps Module 07's record of the positions Module 09 opened current, and compares the account with AURUM's
        records. Read-only towards the broker: a discrepancy is recorded and escalated, never traded away.
        ``only_login`` (several accounts): only the positions opened on that account (plus, on the main account,
        records with no account), so one account's positions are never reported missing from another."""
        positions = {p.position_id: p for p in broker.positions()}
        with self.read() as s:
            q = select(ExecutionRequest).where(ExecutionRequest.position_open.is_(True))
            if only_login is not None:
                cond = ExecutionRequest.account_login == only_login
                q = q.where(or_(cond, ExecutionRequest.account_login.is_(None)) if include_unassigned else cond)
            tracked = list(s.execute(q).scalars())
            known = set(s.execute(select(ExecutionRequest.position_id).where(ExecutionRequest.position_id.is_not(None))).scalars())
            known_cids = set(s.execute(select(ExecutionRequest.client_id)).scalars())
        updated = closed = 0
        for row in tracked:
            p = positions.get(row.position_id or "")
            if p is None:
                self._position_event(row, None, account)
                with self.write() as s:
                    r = s.get(ExecutionRequest, row.execution_request_id)
                    r.position_open = False
                    self._emit(s, "execution.position.closed", r, {"position_id": r.position_id, "closed_by": "broker"},
                               key=f"m09:posclosed:{r.position_id}")
                self._discrepancy("position_closed_at_broker", row.position_id or row.execution_request_id, "info",
                                  f"Position {row.position_id} ({row.action} {row.symbol}) is no longer open at the broker "
                                  f"(stop-loss, take-profit or closed outside AURUM).", row)
                closed += 1
                continue
            self._position_event(row, p, account)
            updated += 1
            if row.stop_loss is not None and p.stop_loss is not None and p.stop_loss != row.stop_loss:
                self._discrepancy("stop_loss_mismatch", f"{p.position_id}:{p.stop_loss}", "warning",
                                  f"Position {p.position_id} has stop-loss {p.stop_loss} at the broker; AURUM recorded "
                                  f"{row.stop_loss}.", row)
            if p.stop_loss is None and row.stop_loss is not None:
                self._discrepancy("stop_loss_missing", p.position_id, "critical",
                                  f"Position {p.position_id} has no stop-loss at the broker.", row, alert=True)
            if row.executed_volume is not None and p.volume > row.executed_volume:
                self._discrepancy("volume_mismatch", f"{p.position_id}:{p.volume}", "critical",
                                  f"Position {p.position_id} is {p.volume} lots at the broker, more than the {row.executed_volume} "
                                  f"AURUM executed.", row, alert=True)
        for p in positions.values():
            if p.magic == MAGIC and p.position_id not in known and (p.client_id or "") not in known_cids:
                self._discrepancy("unrecorded_aurum_position", p.position_id, "critical",
                                  f"Position {p.position_id} ({p.side} {p.volume} {p.symbol}) carries AURUM's magic number but "
                                  f"has no execution record. It was not closed; investigate.", None, alert=True,
                                  account_login=account.login)
        return {"tracked": len(tracked), "updated": updated, "closed": closed, "broker_positions": len(positions)}

    def _position_event(self, row: ExecutionRequest, p: BrokerPosition | None, account: AccountInfo) -> None:
        now = self.now()
        payload: dict[str, Any] = {"position_id": row.position_id, "account_login": account.login, "symbol": row.symbol,
                                   "side": row.action, "status": "CLOSED" if p is None else "OPEN"}
        if p is not None:
            payload.update(volume=str(p.volume), entry_price=str(p.open_price),
                           current_price=str(p.current_price) if p.current_price is not None else None,
                           stop_loss=str(p.stop_loss) if p.stop_loss is not None else None,
                           take_profit=str(p.take_profit) if p.take_profit is not None else None,
                           unrealized_pnl=str(p.profit) if p.profit is not None else None)
        else:
            payload.update(volume=str(row.executed_volume or 0), entry_price=str(row.fill_price or 0))
        bucket = now.replace(second=0, microsecond=0).isoformat()
        try:
            self.approvals.receive_event(self.principal, {
                "event_id": f"m09:pos:{row.position_id}:{payload['status']}:{bucket}"[:128], "event_type": "position.updated",
                "event_version": "1.0", "occurred_at": now.isoformat(), "source_module": "module_09",
                "correlation_id": (row.correlation_id or row.execution_request_id)[:64], "payload": payload})
        except Exception:
            log.warning("Position update to Module 07 failed", exc_info=True)

    def _refresh_managed_position(self, rid: str) -> None:
        """After a confirmed modify/close, the next position sync carries the new state; a close of a position Module 09
        did not open is also marked closed in Module 07 now."""
        with self.read() as s:
            row = s.get(ExecutionRequest, rid)
            if row is None or row.status != ST.CLOSED or not row.position_id:
                return
            snap = row
        with self.write() as s:
            for t in s.execute(select(ExecutionRequest).where(ExecutionRequest.position_id == snap.position_id,
                                                              ExecutionRequest.position_open.is_(True))).scalars():
                t.position_open = False
        try:
            self.approvals.receive_event(self.principal, {
                "event_id": f"m09:pos:{snap.position_id}:CLOSED:mgmt", "event_type": "position.updated", "event_version": "1.0",
                "occurred_at": self.now().isoformat(), "source_module": "module_09",
                "correlation_id": (snap.correlation_id or rid)[:64],
                "payload": {"position_id": snap.position_id, "account_login": snap.account_login, "symbol": snap.symbol,
                            "side": "BUY", "volume": "0", "entry_price": "0", "status": "CLOSED"}})
        except Exception:
            log.warning("Position close update to Module 07 failed", exc_info=True)

    def _discrepancy(self, kind: str, ref: str, severity: str, detail: str, row: ExecutionRequest | None,
                     alert: bool = False, account_login: str | None = None) -> None:
        now = self.now()
        new = False
        with self.write() as s:
            d = s.execute(select(ExecutionDiscrepancy).where(ExecutionDiscrepancy.kind == kind,
                                                             ExecutionDiscrepancy.ref == ref[:80])).scalar_one_or_none()
            if d is None:
                s.add(ExecutionDiscrepancy(kind=kind, ref=ref[:80], severity=severity, detail=detail,
                                           execution_request_id=row.execution_request_id if row else None,
                                           account_login=(row.account_login if row else account_login),
                                           found_at=now, last_seen_at=now))
                self._emit_plain(s, "execution.reconciliation.required", {"kind": kind, "ref": ref, "severity": severity,
                                                                          "detail": detail}, f"m09:disc:{kind}:{ref}")
                new = True
            else:
                d.last_seen_at = now
        if new and alert:
            self._alert(row, f"disc:{kind}:{ref}", f"Account check: {kind.replace('_', ' ')}", detail)

    def resolve_discrepancy(self, who: Any, discrepancy_id: int, body: dict[str, Any]) -> dict[str, Any]:
        note = str(body.get("note") or "").strip()
        if not note:
            raise ExecutionError(422, "NOTE_REQUIRED", "Say how the discrepancy was resolved.")
        with self.write() as s:
            d = s.get(ExecutionDiscrepancy, int(discrepancy_id))
            if d is None:
                raise ExecutionError(404, "NOT_FOUND", "Discrepancy not found.")
            d.resolved, d.resolved_by, d.resolution, d.resolved_at = True, who.username, note[:2000], self.now()
            return self._disc_view(d)

    # ---- views ---------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _row_view(r: ExecutionRequest) -> dict[str, Any]:
        return jsonable({c.name: getattr(r, c.name) for c in ExecutionRequest.__table__.columns})

    @staticmethod
    def _disc_view(d: ExecutionDiscrepancy) -> dict[str, Any]:
        return jsonable({c.name: getattr(d, c.name) for c in ExecutionDiscrepancy.__table__.columns})

    @staticmethod
    def _prot_view(p: ExecutionProtection) -> dict[str, Any]:
        return jsonable({c.name: getattr(p, c.name) for c in ExecutionProtection.__table__.columns})

    def requests(self, status: list[str] | None = None, symbol: str | None = None, kind: str | None = None,
                 since: datetime | None = None, until: datetime | None = None, limit: int = 100, offset: int = 0,
                 accounts: list[str] | None = None) -> dict[str, Any]:
        """``accounts``: only these logins (and requests with no account), for a person limited to some accounts."""
        with self.read() as s:
            q = select(ExecutionRequest)
            if accounts is not None:
                q = q.where(or_(ExecutionRequest.account_login.is_(None), ExecutionRequest.account_login.in_(accounts)))
            if status:
                q = q.where(ExecutionRequest.status.in_([x.upper() for x in status]))
            if symbol:
                q = q.where(ExecutionRequest.symbol == symbol.upper())
            if kind:
                q = q.where(ExecutionRequest.kind == kind)
            if since:
                q = q.where(ExecutionRequest.first_seen_at >= since)
            if until:
                q = q.where(ExecutionRequest.first_seen_at <= until)
            total = s.execute(select(func.count()).select_from(q.subquery())).scalar_one()
            rows = s.execute(q.order_by(ExecutionRequest.first_seen_at.desc()).limit(limit).offset(offset)).scalars().all()
            return {"total": total, "items": [self._row_view(r) for r in rows]}

    def request_detail(self, rid: str) -> dict[str, Any]:
        with self.read() as s:
            r = s.get(ExecutionRequest, rid)
            if r is None:
                raise ExecutionError(404, "NOT_FOUND", "Execution request not found.")
            tr = s.execute(select(ExecutionTransition).where(ExecutionTransition.execution_request_id == rid)
                           .order_by(ExecutionTransition.id)).scalars().all()
            att = s.execute(select(ExecutionAttempt).where(ExecutionAttempt.execution_request_id == rid)).scalar_one_or_none()
            return {**self._row_view(r),
                    "transitions": [jsonable({c.name: getattr(t, c.name) for c in ExecutionTransition.__table__.columns})
                                    for t in tr],
                    "attempt": jsonable({c.name: getattr(att, c.name) for c in ExecutionAttempt.__table__.columns}) if att else None}

    def discrepancies(self, include_resolved: bool = False, limit: int = 100,
                      accounts: list[str] | None = None) -> dict[str, Any]:
        with self.read() as s:
            q = select(ExecutionDiscrepancy)
            if accounts is not None:
                q = q.where(or_(ExecutionDiscrepancy.account_login.is_(None), ExecutionDiscrepancy.account_login.in_(accounts)))
            if not include_resolved:
                q = q.where(ExecutionDiscrepancy.resolved.is_(False))
            rows = s.execute(q.order_by(ExecutionDiscrepancy.last_seen_at.desc()).limit(limit)).scalars().all()
            return {"items": [self._disc_view(d) for d in rows]}

    def protection(self) -> dict[str, Any]:
        with self.read() as s:
            active = s.execute(select(ExecutionProtection).where(ExecutionProtection.active.is_(True))
                               .order_by(ExecutionProtection.set_at.desc())).scalars().all()
            recent = s.execute(select(ExecutionProtection).order_by(ExecutionProtection.set_at.desc()).limit(20)).scalars().all()
            return {"mode": self.mode, "environment": "DEMO", "live_trading": False,
                    "allowed_logins": sorted(self.allowed_logins()),
                    "kill_switch_active": any(p.scope == "global" for p in active),
                    "active": [self._prot_view(p) for p in active], "recent": [self._prot_view(p) for p in recent],
                    "policy": {"entry_orders": "every new trade is a LIMIT order at the approved entry, with the stop-loss "
                                               "and take-profit attached; at market only when the price is already better "
                                               "by one spread to EXECUTION_MARKET_ENTRY_FRACTION of the stop distance",
                               "new_orders": "held while a global, account or symbol kill switch applies",
                               "pending_orders": "cancelled when a kill switch covers them, the trade idea expires, the "
                                                 "take-profit is reached first, a person cancels them, or the mode leaves demo",
                               "modifications": "held while a kill switch applies",
                               "closures": "allowed (they reduce risk); a kill switch never closes or changes a position"},
                    "limits": {"limit_max_hours": getattr(self.settings, "execution_limit_max_hours", None),
                               "max_spread_fraction": getattr(self.settings, "execution_max_spread_fraction", None),
                               "quote_max_age_seconds": getattr(self.settings, "execution_quote_max_age_seconds", None),
                               "max_wait_minutes": getattr(self.settings, "execution_max_wait_minutes", None),
                               "max_orders_per_day": getattr(self.settings, "execution_max_orders_per_day", None),
                               "unknown_review_minutes": getattr(self.settings, "execution_unknown_review_minutes", None)}}

    def statistics(self, since: datetime | None = None) -> dict[str, Any]:
        since = since or (self.now() - timedelta(days=30))
        with self.read() as s:
            rows = s.execute(select(ExecutionRequest.status, func.count()).where(ExecutionRequest.first_seen_at >= since)
                             .group_by(ExecutionRequest.status)).all()
            lat = s.execute(select(func.avg(ExecutionAttempt.latency_ms)).where(ExecutionAttempt.started_at >= since)).scalar()
            open_disc = s.execute(select(func.count()).select_from(ExecutionDiscrepancy)
                                  .where(ExecutionDiscrepancy.resolved.is_(False))).scalar_one()
            day = self.now().replace(hour=0, minute=0, second=0, microsecond=0)
            today_done = s.execute(select(func.count()).select_from(ExecutionRequest).where(
                ExecutionRequest.completed_at >= day, ExecutionRequest.status.in_([ST.FILLED, ST.PARTIALLY_FILLED]))).scalar_one()
            today_failed = s.execute(select(func.count()).select_from(ExecutionRequest).where(
                ExecutionRequest.completed_at >= day, ExecutionRequest.status.in_([ST.REJECTED, ST.EXPIRED, ST.FAILED]))).scalar_one()
        by = {k: int(v) for k, v in rows}
        sent = sum(by.get(x, 0) for x in (*ST.OUTCOMES, ST.UNKNOWN, ST.MANUAL_REVIEW)) + by.get(ST.REJECTED, 0)
        return {"since": since, "by_status": by, "executed_today": today_done, "failed_today": today_failed,
                "fill_rate": round((by.get(ST.FILLED, 0) + by.get(ST.PARTIALLY_FILLED, 0)) / sent, 4) if sent else None,
                "unknown_outcomes": by.get(ST.UNKNOWN, 0) + by.get(ST.MANUAL_REVIEW, 0),
                "average_latency_ms": round(float(lat), 1) if lat is not None else None, "open_discrepancies": open_disc}

    def account_overview(self, who: Any = None) -> dict[str, Any]:
        """Live account view for the dashboard (read-only broker calls). Never includes credentials. With ``who``, a
        person limited to other accounts is told the execution account is not theirs instead of seeing it."""
        if self.mode == "off" and self._broker_factory is None:
            return {"connected": False, "detail": "Execution is switched off (EXECUTION_MODE=off)."}
        factories = self.broker_factories()
        if who is not None and getattr(who, "account_scope", None) is not None and len(factories) > 1:
            last: dict[str, Any] = {"connected": False, "hidden": True,
                                    "detail": "None of the execution accounts is one of your trading accounts."}
            for f in factories:                    # the first execution account this person may see: their own
                view = self._account_view(f, who)
                if view.get("connected"):
                    return view
                if not view.get("hidden"):
                    last = {**view, "hidden": True}  # unreachable: it may be theirs, so say why without showing others
            return last
        return self._account_view(factories[0], who)

    def _account_view(self, factory: Callable[[], BrokerAdapter], who: Any) -> dict[str, Any]:
        try:
            b = factory()
        except BrokerError as exc:
            return {"connected": False, "detail": str(exc)[:300]}
        try:
            a = b.connect()
            if who is not None and not who.may_access_account(a.login):
                return {"connected": False, "hidden": True,
                        "detail": "The execution account is not one of your trading accounts, so it is not shown."}
            positions = b.positions()
            orders = b.orders()
        except BrokerError as exc:
            return {"connected": False, "detail": str(exc)[:300]}
        finally:
            b.close()
        login = a.login
        masked = ("•" * max(0, len(login) - 3)) + login[-3:] if login else ""
        return jsonable({"connected": True, "broker": a.broker, "server": a.server, "account": masked,
                         "allowed": login in self.allowed_logins(), "environment": a.environment, "currency": a.currency,
                         "leverage": a.leverage, "balance": a.balance, "equity": a.equity, "free_margin": a.free_margin,
                         "margin_level": a.margin_level, "trade_allowed": a.trade_allowed, "investor_mode": a.investor_mode,
                         "margin_mode": a.margin_mode, "adapter": getattr(b, "name", "?"),
                         "positions": [p.__dict__ | {"aurum": p.magic == MAGIC} for p in positions],
                         "pending_orders": [o.__dict__ for o in orders]})

    def health(self) -> dict[str, Any]:
        ready = self.schema_ready()
        if not ready:
            return {"status": "not_ready", "module_version": MODULE_VERSION, "mode": self.mode,
                    "detail": "Run init-db: the Module 09 tables are missing."}
        with self.read() as s:
            stuck = s.execute(select(func.count()).select_from(ExecutionRequest).where(
                ExecutionRequest.status.in_([ST.UNKNOWN, ST.MANUAL_REVIEW]))).scalar_one()
            open_disc = s.execute(select(func.count()).select_from(ExecutionDiscrepancy).where(
                ExecutionDiscrepancy.resolved.is_(False), ExecutionDiscrepancy.severity == "critical")).scalar_one()
        ks = [self._prot_view(p) for p in self.active_protection()]
        problems = []
        if self.mode == "demo" and not self.allowed_logins():
            problems.append("EXECUTION_ALLOWED_LOGINS is empty, so no account may trade")
        if stuck:
            problems.append(f"{stuck} request(s) with an unknown outcome")
        if open_disc:
            problems.append(f"{open_disc} critical discrepancy(ies)")
        return {"status": "ok" if not problems else "degraded", "module_version": MODULE_VERSION, "mode": self.mode,
                "environment": "DEMO", "live_trading": False, "kill_switches": ks, "problems": problems,
                "detail": ("Dry run: checks only, nothing is sent. " if self.mode == "dry_run" else "") +
                          ("; ".join(problems) if problems else "Ready.")}
