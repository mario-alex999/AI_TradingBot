"""Application configuration.

* Runtime settings come from environment variables / a local ``.env`` file (Pydantic Settings).
* Instrument definitions and broker-symbol mappings come from ``config/instruments.yaml``,
  so symbols can be changed without editing Python source code.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, time
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

#: Timeframes supported by the engine, with their candle length in seconds.
TIMEFRAME_SECONDS: dict[str, int] = {
    "M1": 60, "M5": 300, "M15": 900, "M30": 1800,
    "H1": 3600, "H4": 14400, "D1": 86400, "W1": 604800,
}
DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]


def _split_csv(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [v.strip().upper() for v in value.split(",") if v.strip()]
    return [str(v).strip().upper() for v in value]


class Settings(BaseSettings):
    """All runtime settings. Secrets are ``SecretStr`` and never printed."""

    model_config = SettingsConfigDict(env_file=(".env", str(PROJECT_ROOT / ".env")), env_file_encoding="utf-8", extra="ignore",
                                      case_sensitive=False)

    # MetaTrader 5
    mt5_terminal_path: str | None = None
    mt5_login: int | None = None
    mt5_password: SecretStr | None = None
    mt5_server: str | None = None
    mt5_timeout_ms: int = 60_000
    mt5_server_timezone: str = "Etc/UTC"
    mt5_portable: bool = False            # start the terminal with /portable (used by the per-person terminal slots)

    # Where Module 01 reads the broker from. "mt5": the MetaTrader5 Python package and a local terminal (Windows only).
    # "metaapi": the same MT5 DEMO account through MetaApi's cloud REST API (works on macOS, Linux and the hosted API).
    # Read-only and DEMO-only either way. METAAPI_TOKEN is a secret: never logged or returned.
    market_data_backend: Literal["mt5", "metaapi"] = "mt5"
    metaapi_token: SecretStr | None = None
    metaapi_account_id: str | None = None
    # More MetaApi account ids, comma-separated (e.g. a second administrator's own MT5 DEMO account). The worker mirrors
    # each one's balance, positions and history (read-only), and Module 09 sends an approved order for that account's
    # login only through that account's own id. Blank = one account, as before. Not secrets, but never logged in full.
    metaapi_extra_account_ids: str = ""
    # Secret. Only when an extra account belongs to ANOTHER MetaApi login: "accountId=token,accountId2=token2". That
    # account is then read and traded with its own token (it needs trading permission for Module 09); accounts not
    # listed use METAAPI_TOKEN (and EXECUTION_METAAPI_TOKEN for orders). Never logged or returned.
    metaapi_extra_account_tokens: SecretStr | None = None
    metaapi_domain: str = "agiliumtrade.agiliumtrade.ai"     # provisioning API domain; the client domain is looked up
    metaapi_region: str | None = None                        # blank = the account's own region from MetaApi
    metaapi_timeout_seconds: float = Field(20, gt=0, le=120)
    metaapi_require_investor: bool = False                   # refuse a connection made with the master password
    metaapi_cloud_feed: bool = True                          # hosted API: the worker reads prices + account itself
    metaapi_account_lookback_days: int = Field(30, ge=1, le=3650)
    metaapi_feed_budget_seconds: float = Field(25, ge=5, le=50)  # hosted API: start no new instrument after this
    metaapi_feed_deadline_seconds: float = Field(40, ge=10, le=55)  # hosted API: no MetaApi request after this
    metaapi_candle_timeout_seconds: float = Field(4, gt=0, le=60)   # hosted API: per candle request attempt
    metaapi_candle_retries: int = Field(2, ge=0, le=5)                # hosted API: new-connection retries on timeout
    metaapi_feed_standby_seconds: float = Field(180, ge=0, le=86400)  # hosted API: stand by while the PC stored a price this recently (0 = always run)
    metaapi_history_sync_seconds: float = Field(300, ge=0, le=86400)  # hosted API: read deal history + pending orders at most this often (0 = every pass)
    metaapi_idle_candle_check_minutes: float = Field(15, ge=0, le=1440)  # hosted API: no new candle for an hour (market closed) -> check this often (0 = every pass)
    metaapi_live_quotes: bool = True                         # quotes/stream read the live MetaApi price (read-only)
    metaapi_live_quote_seconds: float = Field(5, ge=1, le=60)  # at most one live read per this many seconds (per process)

    # Per-person MT5 link: after signing in, a person authorises their own DEMO account and AURUM mirrors it read-only
    # through a dedicated terminal copy ("slot"). 0 slots = the feature is off. Create slots with
    # `python -m aurum.cli mt5-slots setup --count N`. Broker passwords are only ever held in the connector's memory.
    mt5_slots_dir: Path = Path("C:/AURUM/mt5")
    mt5_slot_count: int = Field(0, ge=0, le=32)
    mt5_link_sync_seconds: int = Field(30, ge=5, le=3600)
    mt5_link_lookback_days: int = Field(90, ge=1, le=3650)
    mt5_link_connect_timeout_seconds: int = Field(360, ge=10, le=900)   # a link still CONNECTING after this is LOST
    mt5_link_terminal_timeout_ms: int = Field(180_000, ge=10_000, le=600_000)  # slot terminal start + login (slow PCs)

    # Database
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "aurum"
    db_user: str = "aurum"
    db_password: SecretStr = SecretStr("")
    database_url: SecretStr | None = None

    # Collection
    collection_interval_seconds: int = Field(300, ge=10)
    historical_candle_count: int = Field(500, ge=1, le=100_000)
    enabled_instruments: Annotated[list[str], NoDecode] = ["EURUSD", "GBPUSD", "XAUUSD", "US30"]
    enabled_timeframes: Annotated[list[str], NoDecode] = ["D1", "H4", "H1", "M15", "M5"]
    exclude_forming_candle: bool = True
    collection_db_retries: int = Field(1, ge=0, le=3)           # retry a candle save after the database connection dropped
    collection_db_retry_delay_seconds: float = Field(2, ge=0, le=30)
    gap_range_multiple: float = Field(8.0, gt=0)

    # Paths & logging
    instruments_config: Path = Path("config/instruments.yaml")
    data_dir: Path = Path("data")
    log_dir: Path = Path("logs")
    log_level: str = "INFO"

    # Backend API (Module 02+). Admin operations (POST backfill/update/calculate) require the
    # X-AURUM-Admin-Key header to equal AURUM_ADMIN_API_KEY; when unset they are disabled.
    aurum_admin_api_key: SecretStr | None = None
    api_host: str = "127.0.0.1"
    api_port: int = Field(8000, ge=1, le=65535)
    api_cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    # User authentication (added with Module 07). Sessions are server-side rows; the browser holds only an httpOnly
    # cookie. Set AUTH_COOKIE_SECURE=true whenever the API is served over HTTPS.
    auth_session_idle_minutes: int = Field(30, ge=5, le=24 * 60)
    auth_session_absolute_hours: int = Field(12, ge=1, le=7 * 24)
    auth_cookie_secure: bool = False
    auth_password_iterations: int = Field(600_000, ge=1_000)   # PBKDF2-SHA256; tests lower it for speed
    auth_max_failed_logins: int = Field(5, ge=1)
    auth_lockout_minutes: int = Field(15, ge=1)

    # Module 09 - trade execution (DEMO accounts only). Places an order only for a trade a person approved in Module 07,
    # after Module 06 validates it again. Every new trade is a LIMIT order at the approved entry (at market only when the price is already slightly better);
    # it fills only if the price reaches the entry and is cancelled when the trade idea expires. Off by default. "dry_run" runs every check and records the order it would send
    # without sending it; "demo" sends it to an allow-listed MT5 DEMO account through MetaApi (METAAPI_ACCOUNT_ID). The
    # MetaApi account must use the trading (master) password; with the investor password the broker refuses every order.
    execution_mode: Literal["off", "dry_run", "demo"] = "off"
    execution_allowed_logins: str = ""                       # comma-separated MT5 logins; empty = no account may trade
    execution_metaapi_token: SecretStr | None = None         # blank = METAAPI_TOKEN (it needs trading permission)
    execution_limit_max_hours: int = Field(24, ge=1, le=168)        # a limit order never rests longer, even if the idea does
    # The price is already BETTER than the approved entry (below it for a buy, above it for a sell) by at least one spread
    # and by at most this share of the entry-to-stop distance: enter at market instead of waiting. 0 = limit orders only.
    execution_market_entry_fraction: float = Field(0.25, ge=0, le=0.5)
    execution_max_wait_minutes: int = Field(10, ge=1, le=240)       # held for another reason this long -> request expires
    execution_max_orders_per_day: int = Field(5, ge=1, le=100)      # UTC day; further requests wait, then expire
    execution_quote_max_age_seconds: int = Field(30, ge=2, le=600)  # older broker quote = market closed / feed stale: wait
    execution_max_spread_fraction: float = Field(0.3, gt=0, le=1)  # spread above this share of the stop distance: wait
    execution_unknown_review_minutes: int = Field(5, ge=1, le=240)  # unknown outcome not found at the broker -> manual review
    execution_budget_seconds: float = Field(15, ge=3, le=50)        # hosted worker tick: no new request after this

    # Module 07 - human approval. The worker expires requests, hands approved trades to Module 09's queue, dispatches
    # events and delivers notifications. Email is off until SMTP is configured; nothing is ever reported as sent without it.
    approvals_config: Path = Path("config/approvals.yaml")
    approvals_worker_interval_seconds: int = Field(15, ge=2)
    approvals_events_webhook_url: str | None = None
    notify_email_enabled: bool = False
    notify_telegram_enabled: bool = False                   # also needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID
    smtp_host: str | None = None
    smtp_port: int = Field(587, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None
    smtp_use_tls: bool = True
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    # Per-person Telegram links with Approve / Reject buttons (docs/module07/TELEGRAM.md). Off until the secret is set:
    # Telegram must send it in X-Telegram-Bot-Api-Secret-Token, or the webhook refuses the update.
    telegram_webhook_secret: SecretStr | None = None
    telegram_webhook_url: str | None = None                 # blank = AURUM_INTERNAL_BASE_URL + /telegram/webhook
    telegram_link_code_minutes: int = Field(10, ge=2, le=60)
    # Trade-idea posts (docs/module08/SIGNAL_POSTS.md): one read-only post with a chart per idea WF08-04 sends for approval.
    # Telegram channel: the TELEGRAM_BOT_TOKEN bot must be an admin of the channel. @channelname or -100... id.
    telegram_signals_enabled: bool = False
    telegram_signals_chat_id: str | None = None
    # WhatsApp group via Green-API (built, not in use: the linked number can be banned). Instance id + token from
    # console.green-api.com, apiUrl / mediaUrl of the instance.
    whatsapp_enabled: bool = False
    whatsapp_api_url: str | None = None                     # e.g. https://7103.api.greenapi.com
    whatsapp_media_url: str | None = None                   # e.g. https://7103.media.greenapi.com (blank = api url)
    whatsapp_instance_id: str | None = None
    whatsapp_api_token: SecretStr | None = None
    whatsapp_group_id: str | None = None                    # ...@g.us

    # Module 08 - workflow orchestration with n8n. Secrets are SecretStr, never logged and never returned by the API.
    # N8N_BASE_URL is how AURUM reaches n8n (inside Docker use the service name, e.g. http://n8n:5678, never localhost);
    # ORCHESTRATION_CALLBACK_BASE_URL is how n8n reaches AURUM (from the n8n container: http://host.docker.internal:8000/...).
    orchestration_environment: Literal["development", "test", "demo", "production"] = "demo"
    orchestration_config: Path = Path("config/orchestration.yaml")
    orchestration_worker_interval_seconds: int = Field(10, ge=2)
    orchestration_callback_base_url: str = "http://host.docker.internal:8000/api/v1/orchestration"
    aurum_internal_base_url: str = "http://127.0.0.1:8000/api/v1"
    orchestration_service_token: SecretStr | None = None
    n8n_base_url: str = "http://localhost:5678"
    n8n_public_url: str | None = None                  # editor URL shown in the UI (defaults to N8N_BASE_URL)
    aurum_dashboard_url: str | None = None             # public address of the AURUM frontend, used in notification links
    n8n_webhook_base_url: str | None = None            # defaults to N8N_BASE_URL/webhook
    n8n_environment: Literal["development", "test", "demo", "production"] | None = None   # must match when set
    n8n_api_key: SecretStr | None = None
    n8n_webhook_shared_secret: SecretStr | None = None
    n8n_webhook_shared_secret_previous: SecretStr | None = None
    n8n_webhook_auth_token: SecretStr | None = None
    n8n_request_timeout: float = Field(10, gt=0, le=120)
    n8n_retry_limit: int = Field(5, ge=1, le=20)       # upper bound on automatic dispatch attempts

    # Module 04 - market intelligence. Provider keys are secrets: never logged, never returned by the API.
    economic_calendar_enabled: bool = True
    economic_calendar_provider: str | None = None          # fmp | finnhub | tradingeconomics
    economic_calendar_api_key: SecretStr | None = None
    economic_calendar_base_url: str | None = None
    fred_api_key: SecretStr | None = None                  # optional: FRED release dates + US macro vintages
    official_data_enabled: bool = True                     # keyless official central-bank / statistics sources
    news_enabled: bool = True                              # official central-bank RSS feeds (+ Finnhub news if keyed)

    # Module 01 - cloud backup price feed (Twelve Data). Used only while the MT5 PC sends no prices; broker prices always
    # replace backup prices. Without TWELVE_DATA_API_KEY the feed is off. The key is a secret: never logged or returned.
    backup_prices_enabled: bool = True
    twelve_data_api_key: SecretStr | None = None
    twelve_data_base_url: str = "https://api.twelvedata.com"
    backup_prices_interval_minutes: int = Field(10, ge=1, le=240)    # how often to fetch while MT5 is offline
    backup_prices_mt5_stale_minutes: int = Field(5, ge=1, le=240)    # MT5 counts as offline after this long without a tick
    backup_prices_unavailable_hours: int = Field(24, ge=1, le=720)   # pause a symbol the plan does not cover

    # Deploy fork sync (aurum/orchestration/fork_sync.py): the hosted worker merges upstream's deploy branch into the fork
    # Vercel deploys from. Off unless both FORK_SYNC_TOKEN (a secret, never logged) and FORK_SYNC_REPO are set.
    fork_sync_token: SecretStr | None = None
    fork_sync_repo: str | None = None                       # e.g. codyisangry/AI_TradingBot
    fork_sync_branch: str = "claude/aurum-frontend-foundation"
    fork_sync_timeout_seconds: float = Field(8, gt=0, le=30)

    # Optional AI review: advisory only, off by default. It needs all three of AI_REVIEW_ENABLED=true, ANTHROPIC_API_KEY
    # and AI_REVIEW_MONTHLY_BUDGET_USD. The budget is a hard stop, enforced before each API call.
    ai_review_enabled: bool = False
    anthropic_api_key: SecretStr | None = None
    ai_review_monthly_budget_usd: float | None = Field(None, gt=0)
    ai_review_model: str = "claude-opus-5-5"
    ai_review_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    ai_review_max_tokens: int = Field(8000, ge=1024, le=16_000)
    ai_review_timeout_seconds: float = Field(300, gt=0, le=600)
    ai_review_max_calls_per_hour: int = Field(20, ge=1)    # Module 05 candidate reviews

    # Module 05 - AI provider. Claude is the default and the only provider the monthly budget can cap.
    ai_provider: Literal["anthropic", "openai", "local"] = "anthropic"
    ai_provider_model: str | None = None         # openai and local only
    ai_provider_base_url: str | None = None      # openai-compatible local server, for example Ollama
    openai_api_key: SecretStr | None = None

    # Module 05 - decision engine
    decision_loop_interval_seconds: int = Field(300, ge=30)

    # Module 08 worker steps that keep the analysis agents' stored results current (aurum/orchestration/agent_runs.py).
    # analysis_snapshot: store Module 03's multi-timeframe analysis per instrument when new candles arrived and the
    # last stored run is older than the interval. strategy_evaluation: Module 05's backtest of one instrument (the one
    # evaluated longest ago) over its last STRATEGY_EVALUATION_HOURS of stored history
    # (each replayed hour costs seconds, so the hosted tick leaves it to POST /orchestration/worker/strategy-evaluation,
    # which may run 300 s; run longer backtests with `python -m aurum.cli decide backtest`), every instrument once per interval.
    analysis_snapshot_enabled: bool = True
    analysis_snapshot_interval_seconds: int = Field(900, ge=120, le=86_400)
    strategy_evaluation_enabled: bool = True
    strategy_evaluation_interval_hours: float = Field(24, ge=1, le=24 * 30)
    strategy_evaluation_hours: int = Field(24, ge=1, le=168)

    # Several MT5 accounts: the end-of-day merge of every account's trades into the bot's overall history uses trading
    # days that run midnight to midnight in this zone (IANA name, for example Etc/UTC or Europe/Athens for broker time).
    history_day_timezone: str = "Etc/UTC"

    # Trade Learning Agent: the worker step "learning" feeds it the account mirror's closed trades (trade_records) every
    # LEARNING_INTERVAL_SECONDS and keeps its lineage in the database (learning_lineages). Read-only towards trading.
    learning_enabled: bool = True
    learning_interval_seconds: int = Field(300, ge=60, le=3600)

    # Module 10 - monitoring and performance analytics (read-only towards trading). Timestamps stay UTC internally; the
    # reporting timezone only decides trading days, weekdays and hours in reports. Thresholds: a JSON object overriding
    # the alert defaults (see docs/MODULE_10_MONITORING.md), e.g. {"drawdown_pct": 8, "loss_streak": 4}.
    monitoring_enabled: bool = True
    monitoring_interval_seconds: int = Field(300, ge=60, le=3600)
    monitoring_report_timezone: str = "Africa/Lagos"
    monitoring_alert_thresholds: str | None = None
    # Market holidays (FX closed): comma-separated MM-DD or YYYY-MM-DD; empty = 12-25,01-01. Freshness is not judged then.
    monitoring_market_holidays: str | None = None
    # After the market reopens (Sunday 22:00 UTC or the end of a holiday) freshness is not judged for this many minutes;
    # afterwards idleness counts from the reopening, not from the last data before the close.
    monitoring_reopen_grace_minutes: int = Field(30, ge=0, le=720)

    # Risk monitoring thresholds (percent of equity / counts). Unset = not configured. AURUM places no orders, so these
    # are monitored, not enforced on the broker: a breach raises a risk_limit notification.
    risk_max_per_trade_pct: float | None = Field(None, gt=0)
    risk_max_daily_loss_pct: float | None = Field(None, gt=0)
    risk_max_open_positions: int | None = Field(None, ge=1)
    risk_max_total_exposure_pct: float | None = Field(None, gt=0)
    risk_max_correlated_exposure_pct: float | None = Field(None, gt=0)

    @field_validator("api_cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, v: Any) -> Any:
        return [x.strip() for x in v.split(",") if x.strip()] if isinstance(v, str) else v

    @field_validator("mt5_login", "mt5_terminal_path", "mt5_server", "mt5_password", "database_url",
                     "aurum_admin_api_key", "economic_calendar_provider", "economic_calendar_api_key",
                     "economic_calendar_base_url", "fred_api_key", "twelve_data_api_key", "fork_sync_token", "fork_sync_repo", "metaapi_token", "metaapi_account_id", "metaapi_extra_account_tokens", "metaapi_region", "risk_max_per_trade_pct", "risk_max_daily_loss_pct",
                     "risk_max_open_positions", "risk_max_total_exposure_pct", "risk_max_correlated_exposure_pct", "anthropic_api_key", "openai_api_key", "ai_provider_model", "ai_provider_base_url",
                     "ai_review_monthly_budget_usd", "approvals_events_webhook_url", "smtp_host", "smtp_username",
                     "smtp_password", "smtp_from", "telegram_bot_token", "telegram_chat_id", "telegram_webhook_secret", "telegram_webhook_url", "telegram_signals_chat_id", "whatsapp_api_url", "whatsapp_media_url", "whatsapp_instance_id", "whatsapp_api_token", "whatsapp_group_id", "orchestration_service_token",
                     "n8n_public_url", "aurum_dashboard_url", "n8n_webhook_base_url", "n8n_environment", "n8n_api_key", "n8n_webhook_shared_secret",
                     "n8n_webhook_shared_secret_previous", "n8n_webhook_auth_token", mode="before")
    @classmethod
    def _blank_is_none(cls, v: Any) -> Any:
        return None if isinstance(v, str) and v.strip() == "" else v

    @field_validator("enabled_instruments", "enabled_timeframes", mode="before")
    @classmethod
    def _parse_list(cls, v: Any) -> list[str]:
        return _split_csv(v)

    @field_validator("enabled_timeframes")
    @classmethod
    def _check_timeframes(cls, v: list[str]) -> list[str]:
        bad = [tf for tf in v if tf not in TIMEFRAME_SECONDS]
        if bad:
            raise ValueError(f"Unsupported timeframe(s) {bad}. Supported: {list(TIMEFRAME_SECONDS)}")
        return v

    @field_validator("log_level")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.upper()

    def resolve(self, p: Path) -> Path:
        """Resolve a configured path relative to the project root."""
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def sqlalchemy_url(self) -> str:
        """Database URL. Built from DB_* values unless DATABASE_URL is set. Contains the password -
        never log it; use :pyattr:`safe_database_url` for display."""
        if self.database_url is not None:
            url = self.database_url.get_secret_value()
            if url.startswith("sqlite:///") and not url.startswith("sqlite:////") and ":memory:" not in url:
                url = "sqlite:///" + str(self.resolve(Path(url.removeprefix("sqlite:///"))))
            # Hosted databases (Supabase, Neon, Heroku...) hand out postgres:// or postgresql:// URLs;
            # use the psycopg 3 driver that requirements.txt installs.
            for prefix in ("postgres://", "postgresql://"):
                if url.startswith(prefix):
                    url = "postgresql+psycopg://" + url[len(prefix):]
                    break
            return url
        pw = quote_plus(self.db_password.get_secret_value())
        return f"postgresql+psycopg://{quote_plus(self.db_user)}:{pw}@{self.db_host}:{self.db_port}/{self.db_name}"

    @property
    def safe_database_url(self) -> str:
        url = self.sqlalchemy_url
        if "@" in url and "://" in url:
            scheme, rest = url.split("://", 1)
            creds, host = rest.rsplit("@", 1)
            user = creds.split(":", 1)[0]
            return f"{scheme}://{user}:***@{host}"
        return url


# --------------------------------------------------------------------------- instruments
@dataclass(frozen=True)
class TradingHours:
    """Expected market closures, used to classify candle gaps.

    Times and holiday dates are wall-clock values in ``timezone`` (an IANA name, default ``UTC``).
    Using the exchange's own zone (e.g. ``America/New_York``) makes the schedule follow daylight-saving
    changes automatically; with ``UTC`` the hours are fixed and must be edited twice a year.
    """

    weekly_close_day: int = 4          # 0=Mon ... 6=Sun
    weekly_close_time: time = time(21, 0)
    weekly_open_day: int = 6
    weekly_open_time: time = time(21, 0)
    daily_breaks: tuple[tuple[time, time], ...] = ()
    holidays: frozenset[date] = frozenset()
    timezone: str = "UTC"
    # Windows when the market is open but a broker may print no candle at all (FX daily rollover: spreads widen and
    # quiet minutes are normal). A missing candle that lies wholly inside one is reported as a rollover gap, not a
    # data problem. The market still counts as open there.
    rollover_quiet: tuple[tuple[time, time], ...] = ()
    # Local time at which a trading day begins on the previous calendar day (FX: 17:00 New York). When set, a holiday
    # closes the market from that time on the day before until that time on the holiday itself, so the evening before
    # Christmas counts as closed. None keeps holidays as plain calendar days.
    trading_day_start: time | None = None
    # (local date, local time) pairs: the market closes early at that time and stays closed until trading_day_start
    # (or midnight when that is not set), e.g. gold and US30 on Christmas Eve.
    early_closes: tuple[tuple[date, time], ...] = ()

    @property
    def tz(self) -> ZoneInfo:
        return _zoneinfo(self.timezone)

    @staticmethod
    def _parse_day_time(text: str) -> tuple[int, time]:
        day, hhmm = text.strip().upper().split()
        return DAYS.index(day[:3]), time.fromisoformat(hhmm)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "TradingHours":
        d = d or {}
        cd, ct = cls._parse_day_time(d.get("weekly_close", "FRI 21:00"))
        od, ot = cls._parse_day_time(d.get("weekly_open", "SUN 21:00"))
        breaks = tuple((time.fromisoformat(a), time.fromisoformat(b)) for a, b in d.get("daily_breaks", []) or [])
        quiet = tuple((time.fromisoformat(a), time.fromisoformat(b)) for a, b in d.get("rollover_quiet", []) or [])
        hols = frozenset(date.fromisoformat(str(h)) for h in d.get("holidays", []) or [])
        tzname = str(d.get("timezone") or "UTC").strip()
        _zoneinfo(tzname)  # fail fast on a typo
        start = d.get("trading_day_start")
        early = tuple(sorted((date.fromisoformat(str(k)), time.fromisoformat(str(v)))
                             for k, v in (d.get("early_closes") or {}).items()))
        return cls(cd, ct, od, ot, breaks, hols, tzname, quiet,
                   time.fromisoformat(str(start)) if start else None, early)


@lru_cache(maxsize=None)
def _zoneinfo(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Unknown trading_hours timezone '{name}'. Use an IANA name such as "
                         f"'America/New_York' or 'UTC' (on Windows: pip install tzdata).") from exc


@dataclass(frozen=True)
class InstrumentConfig:
    symbol: str                      # canonical AURUM name
    broker_symbol: str               # exact broker Market Watch name
    asset_class: str = "unknown"
    description: str = ""
    trading_hours: TradingHours = field(default_factory=TradingHours)
    backup_symbol: str | None = None  # the same market at the cloud backup price feed (Twelve Data), e.g. EUR/USD


class SymbolMappingError(ValueError):
    """Raised when an instrument has no broker-symbol mapping."""


def load_instruments(path: Path) -> dict[str, InstrumentConfig]:
    """Load ``instruments.yaml`` into ``{canonical_symbol: InstrumentConfig}``."""
    if not path.exists():
        raise FileNotFoundError(f"Instrument configuration not found: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    default_hours = (raw.get("defaults") or {}).get("trading_hours") or {}
    out: dict[str, InstrumentConfig] = {}
    for sym, spec in (raw.get("instruments") or {}).items():
        spec = spec or {}
        broker = str(spec.get("broker_symbol") or "").strip()
        if not broker:
            raise SymbolMappingError(f"Instrument '{sym}' has no broker_symbol in {path}")
        hours = {**default_hours, **(spec.get("trading_hours") or {})}
        out[str(sym).upper()] = InstrumentConfig(
            symbol=str(sym).upper(), broker_symbol=broker, asset_class=str(spec.get("asset_class", "unknown")),
            description=str(spec.get("description", "")), trading_hours=TradingHours.from_dict(hours),
            backup_symbol=str(spec.get("backup_symbol") or "").strip() or None)
    return out


def enabled_instruments(settings: Settings, instruments: dict[str, InstrumentConfig]) -> list[InstrumentConfig]:
    """Return enabled instruments in configured order. Unknown names raise SymbolMappingError."""
    missing = [s for s in settings.enabled_instruments if s not in instruments]
    if missing:
        raise SymbolMappingError(f"Enabled instrument(s) {missing} are not defined in "
                                 f"{settings.instruments_config}. Add a broker_symbol mapping for them.")
    return [instruments[s] for s in settings.enabled_instruments]


def metaapi_extra_account_ids(settings: Any) -> list[str]:
    """METAAPI_EXTRA_ACCOUNT_IDS as a list, without the main METAAPI_ACCOUNT_ID or repeats."""
    main = str(getattr(settings, "metaapi_account_id", None) or "").strip()
    out: list[str] = []
    for x in str(getattr(settings, "metaapi_extra_account_ids", "") or "").replace(";", ",").split(","):
        x = x.strip()
        if x and x != main and x not in out:
            out.append(x)
    return out


def _extra_token(settings: Any, account_id: str) -> SecretStr | None:
    raw = getattr(settings, "metaapi_extra_account_tokens", None)
    text = raw.get_secret_value() if isinstance(raw, SecretStr) else str(raw or "")
    for part in text.replace(";", ",").split(","):
        k, sep, v = part.partition("=")
        if sep and k.strip() == account_id and v.strip():
            return SecretStr(v.strip())
    return None


def settings_for_metaapi_account(settings: Any, account_id: str) -> Any:
    """A copy of the settings that reads (or, in Module 09, trades) through another MetaApi account id - with that
    account's own token from METAAPI_EXTRA_ACCOUNT_TOKENS when it belongs to another MetaApi login."""
    update: dict[str, Any] = {"metaapi_account_id": account_id}
    token = _extra_token(settings, account_id)
    if token is not None:
        update.update(metaapi_token=token, execution_metaapi_token=token)
    if hasattr(settings, "model_copy"):
        return settings.model_copy(update=update)
    import copy
    c = copy.copy(settings)
    for k, v in update.items():
        setattr(c, k, v)
    return c


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
