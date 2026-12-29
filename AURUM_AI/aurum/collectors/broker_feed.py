"""Cloud broker feed: the hosted API reads the MT5 DEMO account itself, through MetaApi (no Windows PC, no tunnel).

Runs as the Module 08 worker step ``broker_feed`` (once per worker tick, about once a minute on the hosted API), only
when MARKET_DATA_BACKEND=metaapi, METAAPI_TOKEN and METAAPI_ACCOUNT_ID are set and METAAPI_CLOUD_FEED is on. Each pass:

1. connects (account lookup, DEMO check) - a non-DEMO account stops the pass before anything is read or stored;
2. stores the latest bid/ask of every enabled instrument (``source = "mt5"``: these are the broker's own prices);
3. mirrors the account: a balance/equity snapshot on every pass; the deal history and pending orders (as
   ``sync-account`` does) at most every METAAPI_HISTORY_SYNC_SECONDS (default 300), because reading the history once a
   minute runs into MetaApi's rate limit (429);
4. runs the normal Module 01 collection (specs, candles, validation, storage) for each instrument that has a new
   complete M5 candle due, without the parquet snapshots, because the hosted API's disk is read-only. Instruments whose
   last candle collection failed go last, then the ones with the oldest candles go first, so one instrument that
   MetaApi is slow to answer cannot block the others pass after pass. Each candle request waits at most
   METAAPI_CANDLE_TIMEOUT_SECONDS and is retried up to METAAPI_CANDLE_RETRIES times on a new connection (MetaApi's
   market-data servers sometimes hang on one request and answer the next at once); after that the rest of that
   instrument's timeframes wait for the next pass. The pass stops starting new instruments after METAAPI_FEED_BUDGET_SECONDS, so the worker tick (60 s limit on
   the hosted API) always finishes; the rest are collected on the next ticks. The first download of
   HISTORICAL_CANDLE_COUNT candles is therefore spread over a few ticks. An instrument with no new M5 candle for an
   hour (closed for the weekend or a holiday) is checked only every METAAPI_IDLE_CANDLE_CHECK_MINUTES (default 15).

Standby (METAAPI_FEED_STANDBY_SECONDS, default 180): while the Windows PC collector is running, the feed stays out of
its way. When the PC stored a price within that many seconds, the pass skips prices and the account mirror (the PC
already writes both) and connects to MetaApi only if some instrument's candles are overdue (the PC's candle loop
stopped while its price stream still runs). Once the PC goes quiet, the next pass does everything. When the PC comes
back, the feed stands by again at its next pass. Both may write for one pass at the handover; that is safe: prices are
keyed by instrument and time (a second copy is ignored), candles are upserted per slot, and both read the same broker
account, so the values are the same. The feed's own rows carry a ``feed-`` run id, so it never mistakes them for the
PC's. 0 turns standby off (the feed always runs).

More accounts (METAAPI_EXTRA_ACCOUNT_IDS, e.g. a second administrator's own DEMO account): after the main pass, each
one's account is mirrored the same way (balance/equity every pass, history on the same cadence), on its own MetaApi
connection, also while the PC is running (the PC mirrors only its own account). Prices and candles come from the main
account only. One account failing does not stop the others.

It reads only. It cannot place, change or close a trade: the MetaApi gateway sends GET requests on an allowlist of read
paths and nothing else.
"""
from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from aurum.config import Settings
from aurum.database.connection import session_scope
from aurum.database.models import DataCollectionLog, MarketCandle, MarketTick
from aurum.database.repository import Repository

log = logging.getLogger(__name__)


def _utc(t: datetime | None) -> datetime | None:
    if t is None:
        return None
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


def enabled(settings: Any) -> bool:
    return (getattr(settings, "market_data_backend", "mt5") == "metaapi" and getattr(settings, "metaapi_cloud_feed", False)
            and getattr(settings, "metaapi_token", None) is not None and bool(getattr(settings, "metaapi_account_id", None)))


class BrokerFeed:
    def __init__(self, engine: Engine, settings: Settings, gateway_factory: Callable[[Settings], Any] | None = None,
                 clock: Callable[[], datetime] | None = None, timer: Callable[[], float] = time.monotonic):
        self.engine, self.settings, self.timer = engine, settings, timer
        self.repo = Repository(engine)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        if gateway_factory is None:
            from aurum.gateways.metaapi_gateway import MetaApiGateway
            gateway_factory = MetaApiGateway
        self.gateway_factory = gateway_factory

    def _instruments(self) -> list[Any]:
        from aurum.config import enabled_instruments, load_instruments
        return enabled_instruments(self.settings, load_instruments(self.settings.resolve(self.settings.instruments_config)))

    def _last_m5(self, inst: Any) -> datetime | None:
        iid = self.repo.instrument_id(inst.symbol)
        if iid is None:
            return None
        with session_scope(self.engine) as s:
            return _utc(s.execute(select(func.max(MarketCandle.ts_utc)).where(
                MarketCandle.instrument_id == iid, MarketCandle.timeframe == "M5", MarketCandle.source == "mt5",
                MarketCandle.is_complete.is_(True))).scalar())

    FEED_PREFIX = "feed-"

    def _pc_price_age(self, now: datetime) -> float | None:
        """Seconds since the PC collector (any writer but this feed) last stored a broker price, if it did so within
        the standby window; None when it did not."""
        window = self.settings.metaapi_feed_standby_seconds
        with session_scope(self.engine) as s:
            last = _utc(s.execute(select(func.max(MarketTick.ingested_at)).where(
                MarketTick.ingested_at >= now - timedelta(seconds=window), MarketTick.source == "mt5",
                MarketTick.collection_run_id.is_not(None),
                MarketTick.collection_run_id.not_like(f"{self.FEED_PREFIX}%"))).scalar())
        return None if last is None else max(0.0, (now - last).total_seconds())

    def _last_failed(self, symbols: list[str]) -> set[str]:
        """Symbols whose most recent candle collection log is a failure."""
        if not symbols:
            return set()
        with session_scope(self.engine) as s:
            latest = (select(DataCollectionLog.symbol, func.max(DataCollectionLog.started_at).label("at"))
                      .where(DataCollectionLog.event == "candles", DataCollectionLog.symbol.in_(symbols))
                      .group_by(DataCollectionLog.symbol).subquery())
            rows = s.execute(select(DataCollectionLog.symbol, DataCollectionLog.status).join(
                latest, (DataCollectionLog.symbol == latest.c.symbol) & (DataCollectionLog.started_at == latest.c.at))
                .where(DataCollectionLog.event == "candles")).all()
        return {sym for sym, status in rows if status == "failed"}

    def _last_candle_attempt(self, symbols: list[str]) -> dict[str, datetime]:
        """When each symbol's candles were last collected (any writer, any outcome)."""
        if not symbols:
            return {}
        with session_scope(self.engine) as s:
            rows = s.execute(select(DataCollectionLog.symbol, func.max(DataCollectionLog.started_at))
                             .where(DataCollectionLog.event == "candles", DataCollectionLog.symbol.in_(symbols))
                             .group_by(DataCollectionLog.symbol)).all()
        return {sym: _utc(at) for sym, at in rows}

    def _candles_due(self, instruments: list[Any], now: datetime, force: bool) -> list[Any]:
        """Instruments with a newer complete M5 candle than the stored one (all of them when forced): the ones whose
        last collection failed go last, otherwise the oldest stored candles go first.

        An instrument with no new candle for an hour is most likely closed (weekend, holiday, the gap between sessions):
        it is checked again only every METAAPI_IDLE_CANDLE_CHECK_MINUTES, instead of on every pass, so MetaApi is not
        asked for the same unchanged history once a minute."""
        far_past = datetime(1970, 1, 1, tzinfo=timezone.utc)
        last = {i.symbol: self._last_m5(i) for i in instruments}
        due = [i for i in instruments if force or last[i.symbol] is None or last[i.symbol] + timedelta(minutes=10) <= now]
        idle = float(getattr(self.settings, "metaapi_idle_candle_check_minutes", 0) or 0)
        if idle > 0 and not force:
            quiet = [i.symbol for i in due if last[i.symbol] is not None and last[i.symbol] + timedelta(hours=1) <= now]
            tried = self._last_candle_attempt(quiet)
            due = [i for i in due if not (i.symbol in tried and tried[i.symbol] + timedelta(minutes=idle) > now)]
        failed = self._last_failed([i.symbol for i in due])
        return sorted(due, key=lambda i: (i.symbol in failed, last[i.symbol] or far_past))

    HISTORY_EVENT = "account_history"

    def _history_due(self, now: datetime, which: str = "") -> bool:
        """The deal history and pending orders are read at most every METAAPI_HISTORY_SYNC_SECONDS (the balance and
        equity snapshot on every pass). A read that failed also waits the full interval, so a MetaApi rate limit (429)
        is not hit again a minute later."""
        every = float(getattr(self.settings, "metaapi_history_sync_seconds", 0) or 0)
        if every <= 0:
            return True
        with session_scope(self.engine) as s:
            last = _utc(s.execute(select(func.max(DataCollectionLog.started_at))
                                  .where(DataCollectionLog.event == self.HISTORY_EVENT + (f"_{which}" if which else ""))).scalar())
        return last is None or last + timedelta(seconds=every) <= now

    def _mark_history(self, run_id: str, now: datetime, status: str, message: str | None, which: str = "") -> None:
        try:
            self.repo.log_collection(run_id=run_id, event=self.HISTORY_EVENT + (f"_{which}" if which else ""), status=status, started_at=now,
                                     finished_at=self.clock(), message=message)
        except Exception:  # noqa: BLE001 - the marker only spaces out the reads; the pass carries on without it
            log.warning("Could not record the account history read time", exc_info=True)

    def run(self, force_candles: bool = False) -> dict[str, Any]:
        if not enabled(self.settings):
            return {"outcome": "off", "reason": "MARKET_DATA_BACKEND is not metaapi, or METAAPI_* is not set."}
        from aurum.account.recorder import AccountRecorder
        from aurum.collectors.tick_collector import collect_tick
        from aurum.gateways.mt5_gateway import MT5Error
        now = self.clock()
        started = self.timer()
        budget = self.settings.metaapi_feed_budget_seconds
        instruments = self._instruments()
        out: dict[str, Any] = {"outcome": "updated"}
        pc_age = self._pc_price_age(now) if self.settings.metaapi_feed_standby_seconds > 0 else None
        due = self._candles_due(instruments, now, force_candles)
        if pc_age is not None:
            # The PC is sending prices and mirroring the account: leave both to it, and fill in candles only if its
            # candle loop fell behind.
            out["standby"] = {"pcLastPriceSecondsAgo": round(pc_age)}
            levels = self._main_position_levels(now)
            if levels is not None:
                out["standby"]["positionLevels"] = levels
            if not due:
                extra = self._mirror_extra_accounts(now, started)
                return {"outcome": "standby", "reason": "The PC collector is running.", **out["standby"],
                        **({"extraAccounts": extra} if extra else {})}
        try:
            with self.gateway_factory(self.settings) as gw:
                if hasattr(gw, "api") and self.timer is time.monotonic:
                    gw.api.deadline = started + self.settings.metaapi_feed_deadline_seconds   # hard stop for requests
                if hasattr(gw, "candle_timeout"):
                    gw.candle_timeout = self.settings.metaapi_candle_timeout_seconds
                    gw.candle_retries = self.settings.metaapi_candle_retries
                run_id = f"{self.FEED_PREFIX}{uuid.uuid4().hex[:31]}"
                ticks = 0
                for inst in instruments if pc_age is None else ():
                    try:
                        tick = collect_tick(gw, inst)
                    except MT5Error as exc:
                        out.setdefault("tickErrors", {})[inst.symbol] = str(exc)[:200]
                        continue
                    if tick:
                        iid = self.repo.instrument_id(inst.symbol) or self.repo.upsert_instrument(
                            inst.symbol, inst.broker_symbol, inst.asset_class, inst.description)
                        self.repo.upsert_tick(iid, tick, run_id)
                        ticks += 1
                out["ticks"] = ticks
                if pc_age is None:
                    history = self._history_due(now)
                    try:
                        out["account"] = AccountRecorder(self.engine).sync(
                            gw, lookback_days=self.settings.metaapi_account_lookback_days, now=now, history=history)
                        if history:
                            self._mark_history(run_id, now, "success", None)
                            self._mark_history(run_id, now, "success", None, "levels")   # the sync read them too
                    except (MT5Error, ValueError) as exc:
                        out["account"] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
                        if history:
                            self._mark_history(run_id, now, "skipped", out["account"]["error"])
                if due:
                    from aurum.services.market_data_service import MarketDataService
                    cc = gw.verify_clock(instruments, now_utc=now)
                    if not cc.ok:
                        out["candles"] = {"status": "skipped", "reason": cc.message}
                    else:
                        service = MarketDataService(self.settings, gw, self.repo, snapshots=False,
                                                    run_prefix=self.FEED_PREFIX)
                        done: dict[str, Any] = {}
                        for inst in due:
                            if self.timer() - started >= budget:
                                break                      # next tick continues; the worker tick must finish in time
                            summary = service.run([inst], self.settings.enabled_timeframes, now_utc=now)
                            done[inst.symbol] = {"status": summary.status, "stored": sum(x.stored for x in summary.series)}
                        out["candles"] = {"collected": done, "deferred": [i.symbol for i in due if i.symbol not in done]}
                offsets = {k: int(v.total_seconds()) for k, v in getattr(gw, "time_offsets", {}).items() if v}
                if offsets:
                    out["timeOffsetSeconds"] = offsets
        except MT5Error as exc:
            log.warning("Broker feed failed: %s", exc)
            out = {"outcome": "failed", "error": f"{type(exc).__name__}: {exc}"[:300]}
        extra = self._mirror_extra_accounts(now, started)
        if extra:
            out["extraAccounts"] = extra
        if out["outcome"] == "failed":
            return out
        if out.get("tickErrors") and not out["ticks"]:
            out["outcome"] = "failed"
        return out


    def _main_position_levels(self, now: datetime) -> int | str | None:
        """While the PC mirrors the main account, its deals still lack the stop and target of a position that a limit
        order opened, and the PC cannot read open positions (``ReadOnlyMT5`` blocks that). So on the history cadence
        this reads the broker's open positions over MetaApi (read-only GET /positions) and copies their stop and target
        onto the stored open positions; the deal sync then keeps them. Without this, Module 06 saw a position with no
        stop and blocked every new trade (R041 OPEN_RISK_UNBOUNDED). None when not due."""
        from aurum.account.recorder import AccountRecorder
        if not self._history_due(now, "levels"):
            return None
        run_id = f"{self.FEED_PREFIX}{uuid.uuid4().hex[:31]}"
        try:
            with self.gateway_factory(self.settings) as gw:
                login = getattr(getattr(gw, "report", None), "login", None)
                if not login or not hasattr(gw, "open_positions"):
                    self._mark_history(run_id, now, "skipped", "No account login or open-position read.", "levels")
                    return "skipped"
                n = AccountRecorder(self.engine).store_position_levels(gw.open_positions(), login)
        except Exception as exc:  # noqa: BLE001 - the stored levels stay; the rest of the pass carries on
            msg = f"{type(exc).__name__}: {exc}"[:300]
            log.warning("Open position levels not read: %s", msg)
            self._mark_history(run_id, now, "skipped", msg, "levels")
            return "failed"
        self._mark_history(run_id, now, "success", None, "levels")
        return n

    def _mirror_extra_accounts(self, now: datetime, started: float) -> dict[str, Any]:
        """Mirrors each METAAPI_EXTRA_ACCOUNT_IDS account (read-only). Keys are the id's last 4 characters."""
        from aurum.account.recorder import AccountRecorder
        from aurum.config import metaapi_extra_account_ids, settings_for_metaapi_account
        from aurum.gateways.mt5_gateway import MT5Error
        ids = metaapi_extra_account_ids(self.settings)
        if not ids:
            return {}
        history = self._history_due(now, "extra")
        out: dict[str, Any] = {}
        for acc in ids:
            tag = f"…{acc[-4:]}"
            if self.timer() - started >= self.settings.metaapi_feed_budget_seconds:
                out[tag] = {"deferred": "time budget"}
                continue
            try:
                with self.gateway_factory(settings_for_metaapi_account(self.settings, acc)) as gw:
                    if hasattr(gw, "api") and self.timer is time.monotonic:
                        gw.api.deadline = started + self.settings.metaapi_feed_deadline_seconds
                    out[tag] = AccountRecorder(self.engine).sync(
                        gw, lookback_days=self.settings.metaapi_account_lookback_days, now=now, history=history)
            except (MT5Error, ValueError) as exc:
                log.warning("Extra account mirror failed for %s: %s", tag, exc)
                out[tag] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
        if history:
            self._mark_history(f"{self.FEED_PREFIX}{uuid.uuid4().hex[:31]}", now, "success", None, "extra")
        return out


def feed_from_settings(engine: Engine, settings: Settings) -> BrokerFeed:
    return BrokerFeed(engine, settings)
