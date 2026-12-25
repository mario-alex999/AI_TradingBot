-- =====================================================================
-- AURUM AI - Module 07: one active approval request per trade idea AND trading account (was: per trade idea).
-- With a second administrator's account in EXECUTION_ALLOWED_LOGINS, every trade idea opens its own request for each
-- account; each is assessed by Module 06 on that account and executed by Module 09 only on that account. With one
-- account nothing changes. Safe to run more than once.
-- =====================================================================

CREATE UNIQUE INDEX IF NOT EXISTS uq_approval_requests_active_idea_account
    ON approval_requests (idea_id, COALESCE(account_login, ''))
    WHERE status IN ('PENDING','UNDER_REVIEW','APPROVED','EXECUTION_PENDING','EXECUTION_SUBMITTED');

DROP INDEX IF EXISTS uq_approval_requests_active_idea;
