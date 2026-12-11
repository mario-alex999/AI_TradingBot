"""Several MT5 accounts: each keeps its own history; the live combined view and the end-of-day merge combine them into
the bot's overall trade history, every trade tagged with its account. Synthetic rows in an isolated SQLite DB."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from cot_helpers import cot_cfg
from fastapi.testclient import TestClient

from aurum.account.db_models import BotHistoryMerge, BotTradeHistory, TradeRecord
from aurum.account.history import BotHistory, combine
from aurum.account.recorder import AccountRecorder
from aurum.api.app import create_app
from aurum.config import Settings
from aurum.database.connection import engine_from_settings, init_database, session_scope

DAY = date(2026, 3, 2)                                    # a Monday
NOW = datetime(2026, 3, 3, 9, 0, tzinfo=timezone.utc)      # next morning: 2 March is finished


def snap(login: int, currency: str = "USD") -> dict:
    return {"login": login, "server": "Demo-1", "currency": currency, "trade_mode": 0, "leverage": 100, "balance": 10_000.0,
            "equity": 10_000.0, "margin": 0.0, "margin_free": 10_000.0, "margin_level": 0, "profit": 0.0}


def trade(s, login: int, tid: str, closed: datetime | None, pnl: float, symbol: str = "EURUSD") -> None:
    opened = (closed or NOW) - timedelta(hours=1)
    s.add(TradeRecord(login=login, id=tid, position_id=int(tid), symbol=symbol, broker_symbol=symbol, side="buy",
                      status="closed" if closed else "open", volume=0.1, open_time=opened, open_price=1.1,
                      close_time=closed, close_price=1.101 if closed else None, pnl=pnl))


@pytest.fixture
def env(tmp_path):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{(tmp_path / 'h.db').as_posix()}", data_dir=tmp_path / "data",
                        log_dir=tmp_path / "logs", mt5_server_timezone="Etc/UTC")
    eng = engine_from_settings(settings)
    init_database(eng)
    AccountRecorder(eng, login=111).record_snapshot(snap(111), NOW - timedelta(hours=1))
    AccountRecorder(eng, login=222).record_snapshot(snap(222), NOW - timedelta(hours=1))
    AccountRecorder(eng, login=333).record_snapshot(snap(333, "EUR"), NOW - timedelta(hours=1))
    at = datetime(2026, 3, 2, 10, 0, tzinfo=timezone.utc)
    with session_scope(eng) as s:
        trade(s, 111, "1", at, 50.0)                               # same ticket number on two accounts:
        trade(s, 222, "1", at + timedelta(hours=1), -20.0)          # they must stay two separate trades
        trade(s, 222, "2", at + timedelta(hours=2), 30.0, "XAUUSD")
        trade(s, 333, "7", at + timedelta(hours=3), 15.0)           # EUR account
        trade(s, 111, "3", datetime(2026, 3, 3, 8, 0, tzinfo=timezone.utc), 99.0)   # today: not merged yet
        trade(s, 111, "4", None, 0.0)                               # still open
    return eng, settings


def test_merge_day_keeps_every_trade_with_its_account(env):
    eng, settings = env
    out = BotHistory(eng, settings).merge_day(DAY, NOW)
    assert out == {"day": "2026-03-02", "accounts": 3, "trades": 4}
    with session_scope(eng) as s:
        rows = {(r.login, r.trade_id): r for r in s.query(BotTradeHistory).all()}
    assert set(rows) == {(111, "1"), (222, "1"), (222, "2"), (333, "7")}
    assert rows[(333, "7")].currency == "EUR" and rows[(222, "2")].symbol == "XAUUSD"
    assert all(r.trading_day == DAY for r in rows.values())


def test_daily_totals_per_account_and_combined_per_currency(env):
    eng, settings = env
    bh = BotHistory(eng, settings)
    bh.merge_day(DAY, NOW)
    d = bh.daily()["days"][0]
    assert d["day"] == "2026-03-02"
    by = {a["login"]: a for a in d["accounts"]}
    assert by["111"] == {"login": "111", "currency": "USD", "trades": 1, "wins": 1, "losses": 0, "pnl": 50.0}
    assert by["222"]["trades"] == 2 and by["222"]["pnl"] == 10.0 and by["222"]["losses"] == 1
    usd, = [c for c in d["combined"] if c["currency"] == "USD"]
    eur, = [c for c in d["combined"] if c["currency"] == "EUR"]
    assert usd == {"currency": "USD", "accounts": ["111", "222"], "trades": 3, "wins": 2, "losses": 1, "pnl": 60.0}
    assert eur["pnl"] == 15.0 and eur["accounts"] == ["333"]      # never added to the USD total


def test_remerge_replaces_the_day_and_picks_up_late_trades(env):
    eng, settings = env
    bh = BotHistory(eng, settings)
    bh.merge_day(DAY, NOW)
    with session_scope(eng) as s:                                 # synced late, after the first merge
        trade(s, 222, "9", datetime(2026, 3, 2, 23, 0, tzinfo=timezone.utc), 5.0)
    assert bh.merge_day(DAY, NOW)["trades"] == 5
    with session_scope(eng) as s:
        assert s.query(BotTradeHistory).count() == 5 and s.query(BotHistoryMerge).count() == 1


def test_merge_recent_skips_today_and_marks_empty_days(env):
    eng, settings = env
    out = BotHistory(eng, settings).merge_recent(NOW, days=3)
    assert [m["day"] for m in out["merged"]] == ["2026-03-02", "2026-03-01", "2026-02-28"]
    with session_scope(eng) as s:
        assert s.query(BotHistoryMerge).count() == 3
        assert s.query(BotTradeHistory).filter(BotTradeHistory.trade_id == "3").count() == 0   # today's trade


def test_merge_due_until_yesterday_is_merged_then_hourly(env):
    eng, settings = env
    bh = BotHistory(eng, settings)
    assert bh.merge_due(NOW)
    bh.merge_recent(NOW)
    assert not bh.merge_due(NOW + timedelta(minutes=30))
    assert bh.merge_due(NOW + timedelta(hours=1))
    assert bh.merge_due(NOW + timedelta(days=1, minutes=1))       # a new finished day


def test_trading_day_follows_the_configured_timezone(env):
    eng, settings = env
    # 23:00 UTC on 2 March is already 3 March in Athens (UTC+2): it belongs to the next trading day there.
    with session_scope(eng) as s:
        trade(s, 111, "8", datetime(2026, 3, 2, 23, 0, tzinfo=timezone.utc), 1.0)
    athens = BotHistory(eng, settings.model_copy(update={"history_day_timezone": "Europe/Athens"}))
    assert athens.window(DAY)[0] == datetime(2026, 3, 1, 22, 0, tzinfo=timezone.utc)
    assert athens.merge_day(DAY, NOW)["trades"] == 4 and athens.merge_day(date(2026, 3, 3), NOW)["trades"] == 2
    with pytest.raises(ValueError):
        BotHistory(eng, settings.model_copy(update={"history_day_timezone": "Mars/Base"}))


def test_scoped_reads_only_show_the_callers_accounts(env):
    eng, settings = env
    BotHistory(eng, settings).merge_day(DAY, NOW)
    mine = BotHistory(eng, settings, logins=[222])
    assert {t["account"] for t in mine.live_history()} == {"222"}
    assert {t["account"] for t in mine.merged_trades()} == {"222"}
    day = mine.daily()["days"][0]
    assert [a["login"] for a in day["accounts"]] == ["222"] and day["combined"][0]["pnl"] == 10.0
    assert BotHistory(eng, settings, logins=[]).live_history() == []


def test_combine_groups_by_currency():
    rows = [{"login": "1", "currency": "USD", "trades": 2, "wins": 1, "losses": 1, "pnl": 1.005},
            {"login": "2", "currency": "USD", "trades": 1, "wins": 1, "losses": 0, "pnl": 2.0}]
    assert combine(rows) == [{"currency": "USD", "accounts": ["1", "2"], "trades": 3, "wins": 2, "losses": 1, "pnl": 3.0}]
    assert combine([]) == []


# ---------------------------------------------------------------------------------------------------------------- API
@pytest.fixture
def client(env):
    eng, settings = env
    with TestClient(create_app(settings, cot_cfg(), eng)) as c:
        token, _ = c.app.state.auth.create_service_token("history-tests", "test", ["approvals:view"])
        c.headers["Authorization"] = f"Bearer {token}"
        yield c, eng, settings


def test_api_live_combined_history_and_per_account(client):
    c, _, _ = client
    allrows = c.get("/api/v1/trades/history", params={"login": "all"}).json()
    assert len(allrows) == 5 and {r["account"] for r in allrows} == {"111", "222", "333"}
    assert allrows[0]["ticket"] == "3"                            # newest first
    one = c.get("/api/v1/trades/history", params={"login": "222"}).json()
    assert {r["ticket"] for r in one} == {"1", "2"} and {r["account"] for r in one} == {"222"}
    opened = c.get("/api/v1/trades/open", params={"login": "all"}).json()
    assert [(r["account"], r["ticket"]) for r in opened if r["kind"] == "position"] == [("111", "4")]
    assert c.get("/api/v1/trades/history", params={"login": "abc"}).status_code == 422


def test_api_daily_and_merged_history(client):
    c, eng, settings = client
    assert c.get("/api/v1/trades/history/daily").json() == {"timezone": "Etc/UTC", "days": []}
    BotHistory(eng, settings).merge_day(DAY, NOW)
    daily = c.get("/api/v1/trades/history/daily").json()
    assert daily["days"][0]["day"] == "2026-03-02" and len(daily["days"][0]["accounts"]) == 3
    merged = c.get("/api/v1/trades/history/merged", params={"from": "2026-03-02", "to": "2026-03-02"}).json()
    assert len(merged) == 4 and {(r["account"], r["ticket"]) for r in merged} >= {("111", "1"), ("222", "1")}
    assert len(c.get("/api/v1/trades/history/merged", params={"login": "333"}).json()) == 1
    assert c.get("/api/v1/trades/history/merged", params={"login": "x"}).status_code == 422


def test_api_needs_sign_in(client):
    c, _, _ = client
    del c.headers["Authorization"]
    assert c.get("/api/v1/trades/history/daily").status_code in (401, 403)


def test_worker_runs_the_merge_when_due(env):
    from types import SimpleNamespace

    from aurum.orchestration.worker import Worker
    eng, settings = env
    w = Worker.__new__(Worker)
    w.svc = SimpleNamespace(repo=SimpleNamespace(engine=eng), settings=settings, now=lambda: NOW)
    assert w._history_merge_due()
    assert [m["day"] for m in w._history_merge()["merged"]][0] == "2026-03-02"
    assert not w._history_merge_due()
