"""Module 10 tables (migration ``sql/migrations/0020_monitoring.sql``).

Module 10 keeps only what it produces itself. Every trading figure is calculated from the records Modules 05-09 and the
account mirror already store (trade ideas, approvals, execution requests, broker deals and positions, account
snapshots); none of those rows is copied or changed here.

- ``monitoring_alerts`` / ``monitoring_alert_events``: alerts raised by the rule engine, one open alert per
  ``alert_key`` (deduplicated), with every action on it (created, repeated, acknowledged, assigned, escalated,
  resolved, suppressed, notified).
- ``monitoring_incidents`` / ``monitoring_incident_events``: operational incidents and their timeline.
- ``monitoring_health_records``: the component health history behind the system health timeline and the availability
  figures: one row per component per monitoring pass, kept 30 days.
- ``monitoring_reports``: generated reports with their figures frozen at generation time.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, Float, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from aurum.database.models import Base, BigIntPK, JsonType, UTCDateTime, utcnow


class MonitoringAlert(Base):
    __tablename__ = "monitoring_alerts"
    __table_args__ = (Index("ix_monitoring_alerts_key_status", "alert_key", "status"),
                      Index("ix_monitoring_alerts_status_seen", "status", "last_seen_at"))
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    alert_key: Mapped[str] = mapped_column(String(160), nullable=False)        # rule id + subject: the deduplication key
    rule_id: Mapped[str] = mapped_column(String(48), nullable=False)
    category: Mapped[str] = mapped_column(String(12), nullable=False)          # trading | operations
    severity: Mapped[str] = mapped_column(String(8), nullable=False)           # INFO | LOW | MEDIUM | HIGH | CRITICAL
    status: Mapped[str] = mapped_column(String(14), nullable=False)            # OPEN | ACKNOWLEDGED | RESOLVED | SUPPRESSED
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False)
    module: Mapped[str | None] = mapped_column(String(16))
    subject: Mapped[str | None] = mapped_column(String(80))
    data: Mapped[dict | None] = mapped_column(JsonType)
    occurrences: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    acknowledged_by: Mapped[str | None] = mapped_column(String(64))
    acknowledged_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    assigned_to: Mapped[str | None] = mapped_column(String(64))
    escalated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    resolved_by: Mapped[str | None] = mapped_column(String(64))
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    resolution: Mapped[str | None] = mapped_column(Text)
    suppressed_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    incident_id: Mapped[str | None] = mapped_column(String(36))
    notified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class MonitoringAlertEvent(Base):
    __tablename__ = "monitoring_alert_events"
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    alert_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict | None] = mapped_column(JsonType)
    at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class MonitoringIncident(Base):
    __tablename__ = "monitoring_incidents"
    __table_args__ = (Index("ix_monitoring_incidents_status", "status", "opened_at"),)
    incident_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(14), nullable=False)            # OPEN ... CLOSED
    modules: Mapped[list | None] = mapped_column(JsonType)
    owner: Mapped[str | None] = mapped_column(String(64))
    detected_by: Mapped[str] = mapped_column(String(64), nullable=False)       # "auto" or the person who opened it
    root_cause: Mapped[str | None] = mapped_column(String(32))
    resolution_notes: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    acknowledged_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class MonitoringIncidentEvent(Base):
    __tablename__ = "monitoring_incident_events"
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    incident_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)               # opened | status | note | alert | assigned
    from_status: Mapped[str | None] = mapped_column(String(14))
    to_status: Mapped[str | None] = mapped_column(String(14))
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class MonitoringHealthRecord(Base):
    __tablename__ = "monitoring_health_records"
    __table_args__ = (Index("ix_monitoring_health_component_at", "component", "checked_at"),)
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    component: Mapped[str] = mapped_column(String(32), nullable=False)          # module_01 ... module_09, database, n8n, learning
    status: Mapped[str] = mapped_column(String(12), nullable=False)             # HEALTHY | DEGRADED | UNAVAILABLE | UNKNOWN | MAINTENANCE
    detail: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    data: Mapped[dict | None] = mapped_column(JsonType)
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class MonitoringReport(Base):
    __tablename__ = "monitoring_reports"
    __table_args__ = (Index("ix_monitoring_reports_generated", "generated_at"),)
    report_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    period_start: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    period_end: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    environment: Mapped[str] = mapped_column(String(12), nullable=False)
    account: Mapped[str | None] = mapped_column(String(32))                     # masked login, or null for every account
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    data_status: Mapped[str] = mapped_column(String(24), nullable=False)        # VALID | INCOMPLETE | ...
    calculation_version: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[dict] = mapped_column(JsonType, nullable=False)
    generated_by: Mapped[str] = mapped_column(String(64), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    scheduled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
