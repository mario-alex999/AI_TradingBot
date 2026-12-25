-- =====================================================================
-- AURUM AI - Trade Learning Agent state. See docs/TRADE_LEARNING_AGENT.md.
-- One row per lineage holding the whole lineage as JSON, so the agent keeps learning on hosts without a lasting disk
-- (Vercel) and the API, Module 05 scoring and Module 10 all read the same state. The agent only reads closed trades;
-- it never places, modifies or closes one. Safe to run more than once.
-- =====================================================================

CREATE TABLE IF NOT EXISTS learning_lineages (
    id               VARCHAR(32)   PRIMARY KEY,
    status           VARCHAR(16)   NOT NULL,
    trades_observed  INTEGER       NOT NULL DEFAULT 0,
    state            JSONB         NOT NULL,
    updated_at       TIMESTAMPTZ   NOT NULL DEFAULT now(),
    checked_at       TIMESTAMPTZ
);
