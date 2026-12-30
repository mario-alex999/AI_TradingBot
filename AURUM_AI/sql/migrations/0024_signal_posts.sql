-- =====================================================================
-- AURUM AI - trade-idea posts to the Telegram channel (docs/module08/SIGNAL_POSTS.md).
-- signal_posts: one row per idea posted to a channel (and per weekly scorecard), so follow-up replies (entry reached,
--   take profit / stop loss hit, expired) thread under the idea's post and nothing is posted twice. Read-only broadcast:
--   nothing here approves or places anything. New table only; nothing existing changes. Safe to run more than once.
-- =====================================================================

CREATE TABLE IF NOT EXISTS signal_posts (
    id                 BIGSERIAL PRIMARY KEY,
    kind               VARCHAR(16) NOT NULL,
    ref                VARCHAR(64) NOT NULL,
    destination        VARCHAR(16) NOT NULL,
    chat_id            VARCHAR(64) NOT NULL,
    message_id         VARCHAR(64),
    posted_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    entry_posted_at    TIMESTAMPTZ,
    result             VARCHAR(16),
    result_posted_at   TIMESTAMPTZ,
    CONSTRAINT uq_signal_posts_kind_ref_dest UNIQUE (kind, ref, destination)
);
CREATE INDEX IF NOT EXISTS ix_signal_posts_open ON signal_posts (kind, result_posted_at);
