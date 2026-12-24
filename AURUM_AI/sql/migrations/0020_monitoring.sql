-- =====================================================================
-- AURUM AI - Module 10 Intelligence & Observability Centre. See docs/MODULE_10_MONITORING.md.
-- Module 10 reads the records of Modules 01-09 and the account mirror; it copies and changes none of them. These are
-- its own records only: alerts, incidents, the component health history and generated reports.
-- Safe to run more than once.
-- =====================================================================

CREATE TABLE IF NOT EXISTS monitoring_alerts (
    id               BIGSERIAL     PRIMARY KEY,
    alert_key        VARCHAR(160)  NOT NULL,
    rule_id          VARCHAR(48)   NOT NULL,
    category         VARCHAR(12)   NOT NULL CHECK (category IN ('trading', 'operations')),
    severity         VARCHAR(8)    NOT NULL CHECK (severity IN ('INFO', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    status           VARCHAR(14)   NOT NULL CHECK (status IN ('OPEN', 'ACKNOWLEDGED', 'RESOLVED', 'SUPPRESSED')),
    title            VARCHAR(200)  NOT NULL,
    detail           TEXT          NOT NULL,
    module           VARCHAR(16),
    subject          VARCHAR(80),
    data             JSONB,
    occurrences      INTEGER       NOT NULL DEFAULT 1,
    first_seen_at    TIMESTAMPTZ   NOT NULL DEFAULT now(),
    last_seen_at     TIMESTAMPTZ   NOT NULL DEFAULT now(),
    acknowledged_by  VARCHAR(64),
    acknowledged_at  TIMESTAMPTZ,
    assigned_to      VARCHAR(64),
    escalated_at     TIMESTAMPTZ,
    resolved_by      VARCHAR(64),
    resolved_at      TIMESTAMPTZ,
    resolution       TEXT,
    suppressed_until TIMESTAMPTZ,
    incident_id      VARCHAR(36),
    notified_at      TIMESTAMPTZ,
    updated_at       TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_monitoring_alerts_key_status ON monitoring_alerts (alert_key, status);
CREATE INDEX IF NOT EXISTS ix_monitoring_alerts_status_seen ON monitoring_alerts (status, last_seen_at);
-- At most one alert per key that is not resolved: the database enforces the deduplication too.
CREATE UNIQUE INDEX IF NOT EXISTS uq_monitoring_alerts_active_key ON monitoring_alerts (alert_key) WHERE status <> 'RESOLVED';

CREATE TABLE IF NOT EXISTS monitoring_alert_events (
    id        BIGSERIAL    PRIMARY KEY,
    alert_id  BIGINT       NOT NULL REFERENCES monitoring_alerts (id) ON DELETE CASCADE,
    action    VARCHAR(16)  NOT NULL,
    actor     VARCHAR(64)  NOT NULL,
    note      TEXT,
    details   JSONB,
    at        TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_monitoring_alert_events_alert ON monitoring_alert_events (alert_id);

CREATE TABLE IF NOT EXISTS monitoring_incidents (
    incident_id      VARCHAR(36)   PRIMARY KEY,
    title            VARCHAR(200)  NOT NULL,
    category         VARCHAR(32)   NOT NULL,
    severity         VARCHAR(8)    NOT NULL CHECK (severity IN ('INFO', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    status           VARCHAR(14)   NOT NULL CHECK (status IN ('OPEN', 'ACKNOWLEDGED', 'INVESTIGATING', 'MITIGATING',
                                                              'RESOLVED', 'CLOSED')),
    modules          JSONB,
    owner            VARCHAR(64),
    detected_by      VARCHAR(64)   NOT NULL,
    root_cause       VARCHAR(32),
    resolution_notes TEXT,
    summary          TEXT,
    opened_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    acknowledged_at  TIMESTAMPTZ,
    resolved_at      TIMESTAMPTZ,
    closed_at        TIMESTAMPTZ,
    updated_at       TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_monitoring_incidents_status ON monitoring_incidents (status, opened_at);

CREATE TABLE IF NOT EXISTS monitoring_incident_events (
    id           BIGSERIAL    PRIMARY KEY,
    incident_id  VARCHAR(36)  NOT NULL REFERENCES monitoring_incidents (incident_id) ON DELETE CASCADE,
    kind         VARCHAR(16)  NOT NULL,
    from_status  VARCHAR(14),
    to_status    VARCHAR(14),
    actor        VARCHAR(64)  NOT NULL,
    note         TEXT,
    at           TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_monitoring_incident_events_incident ON monitoring_incident_events (incident_id);

CREATE TABLE IF NOT EXISTS monitoring_health_records (
    id               BIGSERIAL    PRIMARY KEY,
    component        VARCHAR(32)  NOT NULL,
    status           VARCHAR(12)  NOT NULL CHECK (status IN ('HEALTHY', 'DEGRADED', 'UNAVAILABLE', 'UNKNOWN', 'MAINTENANCE')),
    detail           TEXT,
    latency_ms       DOUBLE PRECISION,
    last_success_at  TIMESTAMPTZ,
    data             JSONB,
    checked_at       TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_monitoring_health_component_at ON monitoring_health_records (component, checked_at);

CREATE TABLE IF NOT EXISTS monitoring_reports (
    report_id            VARCHAR(36)   PRIMARY KEY,
    kind                 VARCHAR(24)   NOT NULL,
    title                VARCHAR(200)  NOT NULL,
    period_start         TIMESTAMPTZ   NOT NULL,
    period_end           TIMESTAMPTZ   NOT NULL,
    environment          VARCHAR(12)   NOT NULL,
    account              VARCHAR(32),
    timezone             VARCHAR(64)   NOT NULL,
    data_status          VARCHAR(24)   NOT NULL,
    calculation_version  VARCHAR(16)   NOT NULL,
    content              JSONB         NOT NULL,
    generated_by         VARCHAR(64)   NOT NULL,
    generated_at         TIMESTAMPTZ   NOT NULL DEFAULT now(),
    scheduled            BOOLEAN       NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS ix_monitoring_reports_generated ON monitoring_reports (generated_at);
