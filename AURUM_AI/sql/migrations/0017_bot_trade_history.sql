-- =====================================================================
-- AURUM AI - the bot's overall trade history across several MT5 accounts.
-- Each mirrored account keeps its own history (trade_records, keyed by login). Once a trading day is over, the
-- end-of-day merge (aurum/account/history.py; Module 08 worker step "history_merge" or `aurum.cli merge-history`)
-- copies every account's closed trades of that day into bot_trade_history, each row tagged with its account, and
-- stores per-account day totals. Re-merging a day replaces that day's rows, so it is safe to run more than once.
-- Safe to run more than once.
-- =====================================================================

CREATE TABLE IF NOT EXISTS bot_trade_history (
    login        BIGINT       NOT NULL,
    trade_id     VARCHAR(32)  NOT NULL,
    trading_day  DATE         NOT NULL,
    symbol       VARCHAR(64)  NOT NULL,
    side         VARCHAR(4)   NOT NULL,
    volume       DOUBLE PRECISION NOT NULL,
    open_time    TIMESTAMPTZ  NOT NULL,
    open_price   DOUBLE PRECISION NOT NULL,
    close_time   TIMESTAMPTZ  NOT NULL,
    close_price  DOUBLE PRECISION,
    stop_loss    DOUBLE PRECISION,
    take_profit  DOUBLE PRECISION,
    pnl          DOUBLE PRECISION NOT NULL DEFAULT 0,
    currency     VARCHAR(16),
    strategy     VARCHAR(128),
    merged_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (login, trade_id)
);
CREATE INDEX IF NOT EXISTS ix_bot_trade_history_day ON bot_trade_history (trading_day);

CREATE TABLE IF NOT EXISTS bot_history_days (
    trading_day  DATE         NOT NULL,
    login        BIGINT       NOT NULL,
    currency     VARCHAR(16),
    trades       INTEGER      NOT NULL,
    wins         INTEGER      NOT NULL,
    losses       INTEGER      NOT NULL,
    pnl          DOUBLE PRECISION NOT NULL,
    merged_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (trading_day, login)
);

CREATE TABLE IF NOT EXISTS bot_history_merges (
    trading_day  DATE         PRIMARY KEY,
    timezone     VARCHAR(64)  NOT NULL,
    accounts     INTEGER      NOT NULL,
    trades       INTEGER      NOT NULL,
    merged_at    TIMESTAMPTZ  NOT NULL DEFAULT now()
);
