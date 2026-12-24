"""Module 09 tables (migrations 0018_trade_execution.sql and 0019_execution_limit_orders.sql).

Module 09 reuses what exists: Module 07 owns approvals, execution hand-offs (``execution_handoffs``), managed positions,
notifications and the transactional outbox (``outbox_events``, bridged by Module 08). Module 09 adds only its own
execution records:

- ``execution_requests``: one row per Module 07 hand-off Module 09 has looked at, with its formal state (states.py).
  The row moves to SUBMITTING in a committed, version-checked transaction *before* anything is sent to the broker, so a
  crash, a timeout or a second worker can never send a second order for the same request: a request left in SUBMITTING
  or UNKNOWN is reconciled against the account by its client id, never sent again.
- ``execution_transitions``: append-only state history (who, when, why).
- ``execution_attempts``: every broker call that could change the account (body sent, answer, timing). At most one per
  request.
- ``execution_discrepancies``: what reconciliation found that does not match AURUM's records. Recorded and escalated,
  never "fixed" by trading.
- ``execution_protection``: kill switches (global, account or symbol), with who set and cleared them.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from aurum.database.models import Base, BigIntPK, JsonType, UTCDateTime, utcnow
from aurum.risk.db_models import Money


class ExecutionRequest(Base):
    __tablename__ = "execution_requests"
    execution_request_id: Mapped[str] = mapped_column(String(36), primary_key=True)   # Module 07's hand-off id
    kind: Mapped[str] = mapped_column(String(16), nullable=False)                     # trade | management
    status: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    environment: Mapped[str] = mapped_column(String(8), nullable=False, default="DEMO")
    mode: Mapped[str] = mapped_column(String(8), nullable=False)                       # dry_run | demo (when last checked)
    client_id: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)   # sent to the broker; reconciliation key
    approval_id: Mapped[str | None] = mapped_column(String(36), index=True)
    management_request_id: Mapped[str | None] = mapped_column(String(36))
    trade_idea_id: Mapped[str | None] = mapped_column(String(64))
    risk_assessment_id: Mapped[str | None] = mapped_column(String(36))
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    account_login: Mapped[str | None] = mapped_column(String(32))
    symbol: Mapped[str | None] = mapped_column(String(32))
    broker_symbol: Mapped[str | None] = mapped_column(String(64))
    action: Mapped[str | None] = mapped_column(String(32))                            # BUY | SELL | management action
    order_type: Mapped[str | None] = mapped_column(String(24))                        # MARKET | POSITION_MODIFY | ...
    requested_volume: Mapped[Decimal | None] = mapped_column(Money)                   # approved volume
    volume: Mapped[Decimal | None] = mapped_column(Money)                             # sent (rounded down to the lot step)
    executed_volume: Mapped[Decimal | None] = mapped_column(Money)
    requested_price: Mapped[Decimal | None] = mapped_column(Money)                    # approved entry
    market_price: Mapped[Decimal | None] = mapped_column(Money)                       # price when last checked / sent
    fill_price: Mapped[Decimal | None] = mapped_column(Money)
    stop_loss: Mapped[Decimal | None] = mapped_column(Money)
    take_profit: Mapped[Decimal | None] = mapped_column(Money)
    broker_order_id: Mapped[str | None] = mapped_column(String(32))
    position_id: Mapped[str | None] = mapped_column(String(32), index=True)
    position_open: Mapped[bool | None] = mapped_column(Boolean)                    # trade: still open at the broker
    checks: Mapped[dict | None] = mapped_column(JsonType)                             # last validation, check by check
    message: Mapped[str | None] = mapped_column(Text)
    checks_run: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # limit orders (migration 0019): new trades rest at the broker at the approved entry until filled or cancelled
    order_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)            # AURUM cancels it at this time
    cancel_reason: Mapped[str | None] = mapped_column(Text)                           # why the order is being cancelled
    cancel_requested_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    cancel_requested_by: Mapped[str | None] = mapped_column(String(64))
    order_missing_since: Mapped[datetime | None] = mapped_column(UTCDateTime)         # not pending, not found anywhere
    reported_status: Mapped[str | None] = mapped_column(String(16))                   # last status reported to Module 07
    reported_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class ExecutionTransition(Base):
    __tablename__ = "execution_transitions"
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    execution_request_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    from_status: Mapped[str | None] = mapped_column(String(24))
    to_status: Mapped[str] = mapped_column(String(24), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict | None] = mapped_column(JsonType)
    at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class ExecutionAttempt(Base):
    __tablename__ = "execution_attempts"
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    execution_request_id: Mapped[str] = mapped_column(String(36), nullable=False, unique=True)   # one broker call per request
    request: Mapped[dict] = mapped_column(JsonType, nullable=False)
    response: Mapped[dict | None] = mapped_column(JsonType)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)       # sent | done | partial | placed | rejected | unknown
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    latency_ms: Mapped[int | None] = mapped_column(Integer)


class ExecutionDiscrepancy(Base):
    __tablename__ = "execution_discrepancies"
    __table_args__ = (UniqueConstraint("kind", "ref", name="uq_execution_discrepancy"),)
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    ref: Mapped[str] = mapped_column(String(80), nullable=False)          # position id, client id or request id
    severity: Mapped[str] = mapped_column(String(8), nullable=False)      # info | warning | critical
    detail: Mapped[str] = mapped_column(Text, nullable=False)
    data: Mapped[dict | None] = mapped_column(JsonType)
    execution_request_id: Mapped[str | None] = mapped_column(String(36))
    account_login: Mapped[str | None] = mapped_column(String(32))
    resolved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    resolved_by: Mapped[str | None] = mapped_column(String(64))
    resolution: Mapped[str | None] = mapped_column(Text)
    found_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class ExecutionProtection(Base):
    __tablename__ = "execution_protection"
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(8), nullable=False)          # global | account | symbol
    target: Mapped[str | None] = mapped_column(String(32))                 # account login or symbol; null for global
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    set_by: Mapped[str] = mapped_column(String(64), nullable=False)
    set_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    cleared_by: Mapped[str | None] = mapped_column(String(64))
    cleared_reason: Mapped[str | None] = mapped_column(Text)
    cleared_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
