-- =====================================================================
-- AURUM AI - Module 09 limit orders. New trades are no longer sent as market orders: Module 09 places a LIMIT order at
-- the approved entry (stop-loss and take-profit attached) and keeps it until it fills or Module 09 cancels it (trade idea
-- expired, kill switch, take-profit reached first, cancelled by a person, mode no longer demo). See
-- docs/MODULE_09_EXECUTION.md. Adds the columns that track a resting order. Safe to run more than once.
-- =====================================================================

ALTER TABLE execution_requests ADD COLUMN IF NOT EXISTS order_expires_at    TIMESTAMPTZ;
ALTER TABLE execution_requests ADD COLUMN IF NOT EXISTS cancel_reason       TEXT;
ALTER TABLE execution_requests ADD COLUMN IF NOT EXISTS cancel_requested_at TIMESTAMPTZ;
ALTER TABLE execution_requests ADD COLUMN IF NOT EXISTS cancel_requested_by VARCHAR(64);
ALTER TABLE execution_requests ADD COLUMN IF NOT EXISTS order_missing_since TIMESTAMPTZ;
