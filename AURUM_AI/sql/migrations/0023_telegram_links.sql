-- =====================================================================
-- AURUM AI - per-person Telegram links (docs/module07/TELEGRAM.md).
-- telegram_links: a person's own Telegram chat. Their approval notifications go there with Approve / Reject buttons,
--   and a button press is accepted only from that Telegram user, then checked by Module 07 like a dashboard decision.
-- telegram_link_codes: one-time codes (hash only) that a signed-in person sends to the bot to link the chat.
-- Nothing existing changes: people without a link keep the shared TELEGRAM_CHAT_ID. Safe to run more than once.
-- =====================================================================

CREATE TABLE IF NOT EXISTS telegram_links (
    user_id            VARCHAR(36) PRIMARY KEY REFERENCES users (id) ON DELETE CASCADE,
    telegram_user_id   BIGINT NOT NULL UNIQUE,
    chat_id            BIGINT NOT NULL,
    telegram_name      VARCHAR(128),
    linked_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS telegram_link_codes (
    code_hash          VARCHAR(64) PRIMARY KEY,
    user_id            VARCHAR(36) NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at         TIMESTAMPTZ NOT NULL,
    used_at            TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_telegram_link_codes_user_id ON telegram_link_codes (user_id);
