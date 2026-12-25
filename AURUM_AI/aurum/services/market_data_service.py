"""Orchestrates one collection run: specs -> ticks -> candles -> raw snapshot -> validation ->
processed snapshot -> database upsert -> logs. Failures for one symbol/timeframe never stop the others."""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from aurum.collectors.candle_collector import collect_candles, incremental_count
from aurum.collectors.instrument_collector import collect_specs
from aurum.collectors.tick_collector import collect_tick
from aurum.config import InstrumentConfig, Settings
from aurum.database.repository import Repository
from aurum.gateways.mt5_gateway import MT5Gateway
from aurum.services.validation_service import QualityIssue, ValidationService

log = logging.getLogger(__name__)


def is_connection_drop(exc: BaseException) -> bool:
    """True when ``exc`` means the database connection was lost (the server or the pooler closed it, the network
    dropped), not that the data or the SQL was wrong. Such a save can simply be tried again on a new connection: every
    candle write is an upsert, so a second attempt never stores a candle twice."""
    from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
    if isinstance(exc, (OperationalError, InterfaceError)):
        return True
    return isinstance(exc, DBAPIError) and bool(getattr(exc, "connection_invalidated", False))


@dataclass
class SeriesResult:
    symbol: str
    timeframe: str
    status: str
    received: int = 0
    stored: int = 0
    excluded_forming: int = 0
    issues: dict[str, int] = field(default_factory=dict)
    message: str = ""


@dataclass
class RunSummary:
    run_id: str
    started_at: datetime
    finished_at: datetime | None = None
    unavailable: dict[str, str] = field(default_factory=dict)
    series: list[SeriesResult] = field(default_factory=list)
    ticks: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def status(self) -> str:
        if not self.series:
            return "failed"
        ok = [s for s in self.series if s.status == "success"]
        return "success" if len(ok) == len(self.series) and not self.unavailable else ("partial" if ok else "failed")


class MarketDataService:
    def __init__(self, settings: Settings, gateway: MT5Gateway, repo: Repository,
                 validator: ValidationService | None = None, snapshots: bool = True, run_prefix: str = ""):
        self.settings = settings
        self.run_prefix = run_prefix        # marks rows written by the cloud feed ("feed-"), so the PC's rows stay apart
        self.snapshots = snapshots          # False on hosts with a read-only disk (the hosted API's cloud feed)
        self.gateway = gateway
        self.repo = repo
        self.validator = validator or ValidationService(settings.gap_range_multiple)
        self.data_dir = settings.resolve(settings.data_dir)
        self.sleep = time.sleep

    def run(self, instruments: list[InstrumentConfig], timeframes: list[str], full: bool = False,
            now_utc: datetime | None = None) -> RunSummary:
        now_utc = now_utc or datetime.now(timezone.utc)
        run_id = f"{self.run_prefix}{uuid.uuid4().hex}"[:36] if self.run_prefix else str(uuid.uuid4())
        summary = RunSummary(run_id=run_id, started_at=now_utc)
        log.info("Collection run started", extra={"run_id": summary.run_id, "symbols": [i.symbol for i in instruments],
                                                  "timeframes": timeframes})
        specs = collect_specs(self.gateway, instruments)
        summary.unavailable = dict(specs.unavailable)
        for inst in instruments:
            inst_id = self.repo.upsert_instrument(inst.symbol, inst.broker_symbol, inst.asset_class, inst.description,
                                                  is_available=inst.symbol in specs.available)
            if inst.symbol not in specs.available:
                reason = specs.unavailable.get(inst.symbol, "unavailable")
                log.error("Instrument unavailable - skipped", extra={"symbol": inst.symbol, "reason": reason})
                issue = QualityIssue("instrument_unavailable", "error", None, {"message": reason, "symbol": inst.symbol})
                self.repo.record_issues([issue], inst_id, inst.symbol, None, summary.run_id)
                self.repo.log_collection(run_id=summary.run_id, event="specs", status="skipped", instrument_id=inst_id,
                                         symbol=inst.symbol, started_at=now_utc, finished_at=_now(), message=reason)
                continue
            self.repo.insert_spec(inst_id, specs.available[inst.symbol], now_utc, summary.run_id)
            self._collect_tick(inst, inst_id, summary)
            for tf in timeframes:
                summary.series.append(self._collect_series(inst, inst_id, tf, full, now_utc, summary.run_id))
        summary.finished_at = _now()
        self.repo.log_collection(run_id=summary.run_id, event="run", status=summary.status, started_at=summary.started_at,
                                 finished_at=summary.finished_at,
                                 rows_received=sum(s.received for s in summary.series),
                                 rows_stored=sum(s.stored for s in summary.series),
                                 issues_found=sum(sum(s.issues.values()) for s in summary.series),
                                 details={"unavailable": summary.unavailable})
        log.info("Collection run finished", extra={"run_id": summary.run_id, "status": summary.status})
        return summary

    def _collect_tick(self, inst: InstrumentConfig, inst_id: int, summary: RunSummary) -> None:
        try:
            tick = collect_tick(self.gateway, inst)
            if tick:
                self.repo.upsert_tick(inst_id, tick, summary.run_id)
                summary.ticks[inst.symbol] = tick
        except Exception as exc:
            log.exception("Tick collection failed", extra={"symbol": inst.symbol})
            self.repo.log_collection(run_id=summary.run_id, event="ticks", status="failed", instrument_id=inst_id,
                                     symbol=inst.symbol, started_at=_now(), finished_at=_now(), message=str(exc))

    def _collect_series(self, inst: InstrumentConfig, inst_id: int, tf: str, full: bool, now_utc: datetime,
                        run_id: str) -> SeriesResult:
        """Collect one instrument and timeframe. When the database connection drops part-way (the PC's link to a hosted
        database does now and then), the whole step is tried again on a new connection, up to COLLECTION_DB_RETRIES
        times, before it is logged as failed. Any other error fails the step at once."""
        started = _now()
        retries = max(0, int(getattr(self.settings, "collection_db_retries", 1) or 0))
        delay = float(getattr(self.settings, "collection_db_retry_delay_seconds", 2) or 0)
        reconnects: list[str] = []
        while True:
            res = SeriesResult(inst.symbol, tf, "failed")
            try:
                self._series_attempt(inst, inst_id, tf, full, now_utc, run_id, res)
                break
            except Exception as exc:
                if is_connection_drop(exc) and len(reconnects) < retries:
                    reconnects.append(f"{type(exc).__name__}: {exc}"[:300])
                    log.warning("Database connection dropped while saving candles; trying again",
                                extra={"symbol": inst.symbol, "timeframe": tf, "attempt": len(reconnects)})
                    if delay:
                        self.sleep(delay)
                    continue
                log.exception("Candle collection failed", extra={"symbol": inst.symbol, "timeframe": tf})
                res.message = f"{type(exc).__name__}: {exc}"
                if reconnects:
                    res.message = f"{res.message} (after {len(reconnects)} retry(ies) on a new database connection)"
                break
        if reconnects and res.status == "success":
            res.message = f"{res.message}; saved after {len(reconnects)} database reconnect(s)"
        details: dict[str, Any] = {"issues": res.issues, "excluded_forming": res.excluded_forming}
        if reconnects:
            details["db_reconnects"] = reconnects
        self._retry_db(lambda: self.repo.log_collection(
            run_id=run_id, event="candles", status=res.status, instrument_id=inst_id, symbol=inst.symbol, timeframe=tf,
            started_at=started, finished_at=_now(), rows_received=res.received, rows_stored=res.stored,
            issues_found=sum(res.issues.values()), message=res.message, details=details))
        return res

    def _retry_db(self, write: Any) -> Any:
        """Run one database write, trying it again on a new connection when the connection dropped."""
        retries = max(0, int(getattr(self.settings, "collection_db_retries", 1) or 0))
        for attempt in range(retries + 1):
            try:
                return write()
            except Exception as exc:
                if attempt >= retries or not is_connection_drop(exc):
                    raise
                log.warning("Database connection dropped while writing the collection log; trying again")
                delay = float(getattr(self.settings, "collection_db_retry_delay_seconds", 2) or 0)
                if delay:
                    self.sleep(delay)
        return None

    def _series_attempt(self, inst: InstrumentConfig, inst_id: int, tf: str, full: bool, now_utc: datetime,
                        run_id: str, res: SeriesResult) -> None:
        last = None if full else self.repo.latest_candle_ts(inst_id, tf, source="mt5")
        count = incremental_count(last, tf, self.settings.historical_candle_count, now_utc)
        batch = collect_candles(self.gateway, inst, tf, count, self.settings.exclude_forming_candle, now_utc)
        res.received, res.excluded_forming = len(batch.raw), batch.excluded_forming
        self._snapshot(batch.raw, "raw", run_id, inst.symbol, tf)
        result = self.validator.validate(batch.candles, tf, inst.trading_hours, inst.symbol)
        self._snapshot(result.candles, "processed", run_id, inst.symbol, tf)
        stored, revisions = self.repo.upsert_candles(inst_id, result.candles, run_id)
        issues = list(result.issues) + [QualityIssue("candle_revision", "warning", r["ts_utc"], r) for r in revisions]
        if batch.excluded_forming:
            issues.append(QualityIssue("forming_candle_excluded", "info", None,
                                       {"message": "currently forming candle excluded", "count": batch.excluded_forming}))
        self.repo.record_issues(issues, inst_id, inst.symbol, tf, run_id)
        res.stored = stored
        res.issues = {i.issue_type: sum(1 for j in issues if j.issue_type == i.issue_type) for i in issues}
        no_data = any(i.issue_type == "no_data" for i in issues)
        res.status = "failed" if no_data else "success"
        res.message = "no data returned by MT5" if no_data else f"requested {count}"

    def _snapshot(self, df: pd.DataFrame, kind: str, run_id: str, symbol: str, tf: str) -> Path | None:
        """Immutable per-run parquet snapshot: data/raw|processed/<YYYYMMDD>/<run_id>/<SYMBOL>_<TF>.parquet."""
        if df is None or df.empty or not self.snapshots:
            return None
        path = self.data_dir / kind / datetime.now(timezone.utc).strftime("%Y%m%d") / run_id / f"{symbol}_{tf}.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(path, index=False)
        return path


def _now() -> datetime:
    return datetime.now(timezone.utc)
