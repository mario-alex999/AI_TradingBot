-- =====================================================================
-- AURUM AI - Module 09 trade execution (MT5 DEMO accounts only). See docs/MODULE_09_EXECUTION.md.
-- Module 07's tables (execution_handoffs, managed_positions, notifications, outbox_events) are reused; these are
-- Module 09's own records. A request is committed as SUBMITTING before any order is sent, so a crash or timeout can
-- never send a second order for it (it is reconciled against the broker instead).
-- Safe to run more than once.
-- =====================================================================

CREATE TABLE IF NOT EXISTS execution_requests (
    execution_request_id  VARCHAR(36)   PRIMARY KEY,
    kind                  VARCHAR(16)   NOT NULL,
    status                VARCHAR(24)   NOT NULL,
    version               INTEGER       NOT NULL DEFAULT 1,
    environment           VARCHAR(8)    NOT NULL DEFAULT 'DEMO' CHECK (environment = 'DEMO'),
    mode                  VARCHAR(8)    NOT NULL,
    client_id             VARCHAR(20)   NOT NULL UNIQUE,
    approval_id           VARCHAR(36),
    management_request_id VARCHAR(36),
    trade_idea_id         VARCHAR(64),
    risk_assessment_id    VARCHAR(36),
    payload_hash          VARCHAR(64)   NOT NULL,
    correlation_id        VARCHAR(64),
    account_login         VARCHAR(32),
    symbol                VARCHAR(32),
    broker_symbol         VARCHAR(64),
    action                VARCHAR(32),
    order_type            VARCHAR(24),
    requested_volume      NUMERIC(24, 8),
    volume                NUMERIC(24, 8),
    executed_volume       NUMERIC(24, 8),
    requested_price       NUMERIC(24, 8),
    market_price          NUMERIC(24, 8),
    fill_price            NUMERIC(24, 8),
    stop_loss             NUMERIC(24, 8),
    take_profit           NUMERIC(24, 8),
    broker_order_id       VARCHAR(32),
    position_id           VARCHAR(32),
    position_open         BOOLEAN,
    checks                JSONB,
    message               TEXT,
    checks_run            INTEGER       NOT NULL DEFAULT 0,
    first_seen_at         TIMESTAMPTZ   NOT NULL DEFAULT now(),
    submitted_at          TIMESTAMPTZ,
    completed_at          TIMESTAMPTZ,
    reported_status       VARCHAR(16),
    reported_at           TIMESTAMPTZ,
    updated_at            TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_execution_requests_status ON execution_requests (status);
CREATE INDEX IF NOT EXISTS ix_execution_requests_approval ON execution_requests (approval_id);
CREATE INDEX IF NOT EXISTS ix_execution_requests_position ON execution_requests (position_id);
CREATE INDEX IF NOT EXISTS ix_execution_requests_submitted ON execution_requests (submitted_at);

CREATE TABLE IF NOT EXISTS execution_transitions (
    id                   BIGSERIAL     PRIMARY KEY,
    execution_request_id VARCHAR(36)   NOT NULL,
    from_status          VARCHAR(24),
    to_status            VARCHAR(24)   NOT NULL,
    actor                VARCHAR(64)   NOT NULL,
    reason               TEXT,
    details              JSONB,
    at                   TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_execution_transitions_request ON execution_transitions (execution_request_id);

CREATE TABLE IF NOT EXISTS execution_attempts (
    id                   BIGSERIAL     PRIMARY KEY,
    execution_request_id VARCHAR(36)   NOT NULL UNIQUE,
    request              JSONB         NOT NULL,
    response             JSONB,
    outcome              VARCHAR(16)   NOT NULL,
    error                TEXT,
    started_at           TIMESTAMPTZ   NOT NULL DEFAULT now(),
    finished_at          TIMESTAMPTZ,
    latency_ms           INTEGER
);

CREATE TABLE IF NOT EXISTS execution_discrepancies (
    id                   BIGSERIAL     PRIMARY KEY,
    kind                 VARCHAR(40)   NOT NULL,
    ref                  VARCHAR(80)   NOT NULL,
    severity             VARCHAR(8)    NOT NULL,
    detail               TEXT          NOT NULL,
    data                 JSONB,
    execution_request_id VARCHAR(36),
    account_login        VARCHAR(32),
    resolved             BOOLEAN       NOT NULL DEFAULT FALSE,
    resolved_by          VARCHAR(64),
    resolution           TEXT,
    found_at             TIMESTAMPTZ   NOT NULL DEFAULT now(),
    last_seen_at         TIMESTAMPTZ   NOT NULL DEFAULT now(),
    resolved_at          TIMESTAMPTZ,
    CONSTRAINT uq_execution_discrepancy UNIQUE (kind, ref)
);

CREATE TABLE IF NOT EXISTS execution_protection (
    id             BIGSERIAL     PRIMARY KEY,
    scope          VARCHAR(8)    NOT NULL CHECK (scope IN ('global', 'account', 'symbol')),
    target         VARCHAR(32),
    active         BOOLEAN       NOT NULL DEFAULT TRUE,
    reason         TEXT          NOT NULL,
    set_by         VARCHAR(64)   NOT NULL,
    set_at         TIMESTAMPTZ   NOT NULL DEFAULT now(),
    cleared_by     VARCHAR(64),
    cleared_reason TEXT,
    cleared_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_execution_protection_active ON execution_protection (active);

-- History is append-only: transitions and broker attempts can never be edited or deleted.
CREATE OR REPLACE FUNCTION execution_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Module 09 % rows are append-only', TG_TABLE_NAME;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_execution_transitions_append_only ON execution_transitions;
CREATE TRIGGER trg_execution_transitions_append_only BEFORE UPDATE OR DELETE ON execution_transitions
    FOR EACH ROW EXECUTE FUNCTION execution_append_only();
