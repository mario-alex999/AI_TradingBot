"""Tables for the account mirror. ``sql/migrations/0005_account_trading.sql`` is the PostgreSQL equivalent."""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import BigInteger, Date, Float, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from aurum.database.models import Base, BigIntPK, UTCDateTime, utcnow


class AccountSnapshot(Base):
    """What ``account_info()`` reported at one instant. Equity history, drawdowns and the summary come from here."""
    __tablename__ = "account_snapshots"
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    captured_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    login: Mapped[int] = mapped_column(BigInteger, nullable=False)
    server: Mapped[str | None] = mapped_column(String(128))
    currency: Mapped[str] = mapped_column(String(16), nullable=False)
    trade_mode: Mapped[str] = mapped_column(String(16), nullable=False)        # DEMO | CONTEST | REAL
    leverage: Mapped[int | None] = mapped_column(Integer)
    balance: Mapped[float] = mapped_column(Float, nullable=False)
    equity: Mapped[float] = mapped_column(Float, nullable=False)
    margin: Mapped[float | None] = mapped_column(Float)
    margin_free: Mapped[float | None] = mapped_column(Float)
    margin_level: Mapped[float | None] = mapped_column(Float)                  # % ; None when no margin is used
    profit: Mapped[float | None] = mapped_column(Float)                        # floating P/L reported by MT5
    __table_args__ = (Index("ix_account_snapshots_time", "captured_at"),
                      Index("ix_account_snapshots_login_time", "login", "captured_at"))


class AccountDeal(Base):
    """One raw MT5 deal (trade or balance operation). Positions are always rebuilt from every stored deal of the
    position, so syncing overlapping or late windows never double-counts anything."""
    __tablename__ = "account_deals"
    # Several people can link their own MT5 accounts, so every mirrored row carries the account it came from
    # (migration 0011). Deal tickets are only unique within one broker account.
    login: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False, default=0)
    ticket: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    position_id: Mapped[int | None] = mapped_column(BigInteger)
    ts_utc: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    type: Mapped[int] = mapped_column(Integer, nullable=False)
    entry: Mapped[int | None] = mapped_column(Integer)
    symbol: Mapped[str | None] = mapped_column(String(64))
    volume: Mapped[float | None] = mapped_column(Float)
    price: Mapped[float | None] = mapped_column(Float)
    profit: Mapped[float | None] = mapped_column(Float)
    swap: Mapped[float | None] = mapped_column(Float)
    commission: Mapped[float | None] = mapped_column(Float)
    fee: Mapped[float | None] = mapped_column(Float)
    sl: Mapped[float | None] = mapped_column(Float)
    tp: Mapped[float | None] = mapped_column(Float)
    magic: Mapped[int | None] = mapped_column(BigInteger)
    comment: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (Index("ix_account_deals_position", "position_id"), Index("ix_account_deals_time", "ts_utc"),
                      Index("ix_account_deals_login_time", "login", "ts_utc"))


class TradeRecord(Base):
    """One position leg rebuilt from its deals (open or closed). ``id`` is the MT5 position id, or
    ``<position_id>-<n>`` for the legs a netting reversal opens."""
    __tablename__ = "trade_records"
    login: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False, default=0)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    position_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)            # canonical when mapped, else broker symbol
    broker_symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)               # buy | sell
    status: Mapped[str] = mapped_column(String(8), nullable=False)             # open | closed
    volume: Mapped[float] = mapped_column(Float, nullable=False)               # volume still open (open) or opened (closed)
    open_time: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    open_price: Mapped[float] = mapped_column(Float, nullable=False)
    close_time: Mapped[datetime | None] = mapped_column(UTCDateTime)
    close_price: Mapped[float | None] = mapped_column(Float)
    stop_loss: Mapped[float | None] = mapped_column(Float)                     # as set on the entry deal
    take_profit: Mapped[float | None] = mapped_column(Float)
    pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)     # net: profit + swap + commission + fee so far
    strategy: Mapped[str | None] = mapped_column(String(128))
    magic: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow, onupdate=utcnow)
    __table_args__ = (Index("ix_trade_records_status_close", "status", "close_time"),
                      Index("ix_trade_records_position", "position_id"),
                      Index("ix_trade_records_login_status", "login", "status"))


class AccountOrder(Base):
    """A pending order (limit / stop) currently on the MT5 account. Replaced as a whole on every sync, so an order that
    was filled, cancelled or expired disappears. Read from ``orders_get``; AURUM never places or changes orders."""
    __tablename__ = "account_orders"
    login: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    ticket: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)            # canonical when mapped, else broker symbol
    broker_symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    order_type: Mapped[str] = mapped_column(String(20), nullable=False)        # buy_limit | sell_stop | ...
    side: Mapped[str] = mapped_column(String(4), nullable=False)               # buy | sell
    volume: Mapped[float] = mapped_column(Float, nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)                # trigger / limit price
    stop_loss: Mapped[float | None] = mapped_column(Float)
    take_profit: Mapped[float | None] = mapped_column(Float)
    placed_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    magic: Mapped[int | None] = mapped_column(BigInteger)
    comment: Mapped[str | None] = mapped_column(Text)
    synced_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class BotTradeHistory(Base):
    """The bot's overall trade history: every closed trade of every mirrored account, copied here by the end-of-day
    merge (``aurum.account.history``). Each row keeps the account it came from. Migration ``0017``."""
    __tablename__ = "bot_trade_history"
    login: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    trade_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    trading_day: Mapped[date] = mapped_column(Date, nullable=False)          # close day in HISTORY_DAY_TIMEZONE
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)
    volume: Mapped[float] = mapped_column(Float, nullable=False)
    open_time: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    open_price: Mapped[float] = mapped_column(Float, nullable=False)
    close_time: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    close_price: Mapped[float | None] = mapped_column(Float)
    stop_loss: Mapped[float | None] = mapped_column(Float)
    take_profit: Mapped[float | None] = mapped_column(Float)
    pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    currency: Mapped[str | None] = mapped_column(String(16))                 # the account's deposit currency
    strategy: Mapped[str | None] = mapped_column(String(128))
    merged_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    __table_args__ = (Index("ix_bot_trade_history_day", "trading_day"),)


class BotHistoryDay(Base):
    """One account's totals for one merged trading day."""
    __tablename__ = "bot_history_days"
    trading_day: Mapped[date] = mapped_column(Date, primary_key=True)
    login: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    currency: Mapped[str | None] = mapped_column(String(16))
    trades: Mapped[int] = mapped_column(Integer, nullable=False)
    wins: Mapped[int] = mapped_column(Integer, nullable=False)
    losses: Mapped[int] = mapped_column(Integer, nullable=False)
    pnl: Mapped[float] = mapped_column(Float, nullable=False)
    merged_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class BotHistoryMerge(Base):
    """Marks a trading day as merged (also days without trades), so the scheduled merge knows what is done."""
    __tablename__ = "bot_history_merges"
    trading_day: Mapped[date] = mapped_column(Date, primary_key=True)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    accounts: Mapped[int] = mapped_column(Integer, nullable=False)
    trades: Mapped[int] = mapped_column(Integer, nullable=False)
    merged_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
