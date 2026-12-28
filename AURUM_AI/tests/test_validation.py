from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from aurum.config import TradingHours
from aurum.services.validation_service import ValidationService, is_market_open
from module01_helpers import TUESDAY, candle_frame

V = ValidationService()


def _types(res):
    return set(res.counts)


def test_clean_data_has_no_issues(fx_hours):
    res = V.validate(candle_frame(TUESDAY, 48), "H1", fx_hours)
    assert not [i for i in res.issues if i.severity != "info"]
    assert (res.candles["quality_status"] == "valid").all()


def test_invalid_ohlc_detected_and_kept(fx_hours):
    df = candle_frame(TUESDAY, 20)
    df.loc[5, "high"] = df.loc[5, "low"] - 0.001          # high below everything
    df.loc[7, "low"] = df.loc[7, "high"] + 0.001          # low above everything
    res = V.validate(df, "H1", fx_hours)
    bad = [i for i in res.issues if i.issue_type == "invalid_ohlc"]
    assert len(bad) == 2
    assert len(res.candles) == 20                          # not deleted
    assert res.candles.loc[5, "quality_status"] == "invalid"
    assert "invalid_ohlc" in res.candles.loc[7, "quality_flags"]
    assert bad[0].details["high"] == df.loc[5, "high"]    # evidence retained


def test_non_positive_and_missing_values(fx_hours):
    df = candle_frame(TUESDAY, 20)
    df.loc[3, "open"] = 0.0
    df.loc[4, "close"] = -1.0
    df.loc[6, "high"] = np.nan
    res = V.validate(df, "H1", fx_hours)
    assert res.counts["non_positive_price"] == 2
    assert res.counts["missing_values"] == 1
    assert (res.candles.loc[[3, 4, 6], "quality_status"] == "invalid").all()


def test_missing_timestamp(fx_hours):
    df = candle_frame(TUESDAY, 10)
    df.loc[2, "ts_utc"] = pd.NaT
    res = V.validate(df, "H1", fx_hours)
    assert res.counts["missing_timestamp"] == 1


def test_duplicates_identical_and_conflicting(fx_hours):
    df = candle_frame(TUESDAY, 10)
    dup_same = df.iloc[[3]]
    dup_conflict = df.iloc[[5]].copy()
    dup_conflict["close"] += 0.01
    res = V.validate(pd.concat([df, dup_same, dup_conflict], ignore_index=True), "H1", fx_hours)
    assert res.counts["duplicate_candle"] == 1
    assert res.counts["conflicting_duplicate"] == 1
    assert len(res.candles) == 10 and len(res.duplicates) == 4
    assert res.candles["ts_utc"].is_unique
    kept = res.candles[res.candles["ts_utc"] == df.loc[5, "ts_utc"]].iloc[0]
    assert kept["close"] == df.loc[5, "close"] and "duplicate" in kept["quality_flags"]


def test_unexpected_missing_candles_detected(fx_hours):
    df = candle_frame(TUESDAY, 24).drop(index=[10, 11, 12]).reset_index(drop=True)
    res = V.validate(df, "H1", fx_hours)
    miss = [i for i in res.issues if i.issue_type == "missing_candles"]
    assert len(miss) == 1 and miss[0].details["unexpected_candles"] == 3
    assert miss[0].ts_utc == TUESDAY + timedelta(hours=10)


def test_weekend_gap_is_market_closure_not_error(fx_hours):
    fri = datetime(2026, 3, 6, 15, 0, tzinfo=timezone.utc)
    sun = datetime(2026, 3, 8, 21, 0, tzinfo=timezone.utc)
    df = pd.concat([candle_frame(fri, 6), candle_frame(sun, 6)], ignore_index=True)   # Fri 15:00-20:00, Sun 21:00+
    res = V.validate(df, "H1", fx_hours)
    assert "missing_candles" not in res.counts
    assert res.counts["market_closure_gap"] == 1


def test_daily_break_gap_is_closure():
    hours = TradingHours.from_dict({"daily_breaks": [["21:00", "22:00"]]})
    df = candle_frame(TUESDAY, 30).drop(index=[21]).reset_index(drop=True)   # 21:00 bar missing
    res = V.validate(df, "H1", hours)
    assert "missing_candles" not in res.counts and res.counts["market_closure_gap"] == 1


ROLLOVER = TradingHours.from_dict({"timezone": "America/New_York", "weekly_close": "FRI 17:00",
                                   "weekly_open": "SUN 17:05", "rollover_quiet": [["17:00", "17:30"]]})


def _m15_without(*utc_times):
    df = candle_frame(TUESDAY, 96, step_min=15, tf="M15")          # Tue 00:00-23:45 UTC
    return df[~df["ts_utc"].isin(pd.to_datetime(list(utc_times), utc=True))].reset_index(drop=True)


def test_missing_candle_at_fx_rollover_is_not_unexpected():
    # 2026-03-03 is winter time: 17:00 New York = 22:00 UTC. GBPUSD on Exness printed no 22:00 M15 bar on 2026-12-23.
    res = V.validate(_m15_without(TUESDAY + timedelta(hours=22)), "M15", ROLLOVER)
    assert "missing_candles" not in res.counts
    roll = [i for i in res.issues if i.issue_type == "rollover_gap"]
    assert len(roll) == 1 and roll[0].severity == "info" and roll[0].details["rollover_candles"] == 1


def test_rollover_window_follows_dst():
    summer = datetime(2026, 7, 7, 0, 0, tzinfo=timezone.utc)        # EDT: rollover is 21:00 UTC
    df = candle_frame(summer, 288, step_min=5, tf="M5")
    gone = pd.to_datetime([summer + timedelta(hours=21, minutes=m) for m in (0, 5, 10, 15)], utc=True)
    res = V.validate(df[~df["ts_utc"].isin(gone)].reset_index(drop=True), "M5", ROLLOVER)
    assert "missing_candles" not in res.counts and res.counts["rollover_gap"] == 1
    gone = pd.to_datetime([summer + timedelta(hours=22)], utc=True)  # 22:00 UTC is not rollover in summer
    res = V.validate(df[~df["ts_utc"].isin(gone)].reset_index(drop=True), "M5", ROLLOVER)
    assert res.counts.get("missing_candles") == 1


def test_gaps_outside_rollover_still_count():
    res = V.validate(_m15_without(TUESDAY + timedelta(hours=14)), "M15", ROLLOVER)
    assert res.counts.get("missing_candles") == 1 and "rollover_gap" not in res.counts
    # a bar that runs past the quiet window is still unexpected (22:30 bar = 17:30-17:45 New York)
    res = V.validate(_m15_without(TUESDAY + timedelta(hours=22, minutes=30)), "M15", ROLLOVER)
    assert res.counts.get("missing_candles") == 1


def test_whole_missing_hour_at_rollover_is_still_unexpected():
    df = candle_frame(TUESDAY, 30).drop(index=[22]).reset_index(drop=True)   # 22:00 H1 bar missing
    res = V.validate(df, "H1", ROLLOVER)
    assert res.counts.get("missing_candles") == 1 and "rollover_gap" not in res.counts


def test_rollover_quiet_does_not_close_the_market():
    assert is_market_open(TUESDAY + timedelta(hours=22, minutes=10), ROLLOVER)


def test_d1_dst_spacing_is_not_a_gap(fx_hours):
    ts = [TUESDAY, TUESDAY + timedelta(hours=25), TUESDAY + timedelta(hours=48)]
    df = candle_frame(TUESDAY, 3, tf="D1")
    df["ts_utc"] = pd.to_datetime(ts, utc=True)
    assert "missing_candles" not in V.validate(df, "D1", fx_hours).counts


def test_abnormal_gap_flagged_as_suspect(fx_hours):
    df = candle_frame(TUESDAY, 40)
    df.loc[30:, ["open", "high", "low", "close"]] += 0.05   # 100x the typical candle range
    res = V.validate(df, "H1", fx_hours)
    gap = [i for i in res.issues if i.issue_type == "abnormal_gap"]
    assert len(gap) == 1 and gap[0].details["multiple"] > 8
    assert res.candles.loc[30, "quality_status"] == "suspect"


def test_incomplete_candle_reported(fx_hours):
    df = candle_frame(TUESDAY, 5)
    df.loc[4, "is_complete"] = False
    res = V.validate(df, "H1", fx_hours)
    assert res.counts["incomplete_candle"] == 1


def test_no_data(fx_hours):
    res = V.validate(candle_frame(TUESDAY, 0), "H1", fx_hours, "EURUSD")
    assert res.counts == {"no_data": 1} and res.has_errors


def test_market_hours():
    h = TradingHours.from_dict({"weekly_close": "FRI 21:00", "weekly_open": "SUN 22:00",
                                "daily_breaks": [["21:00", "22:00"]], "holidays": ["2026-12-25"]})
    assert is_market_open(datetime(2026, 3, 3, 12, tzinfo=timezone.utc), h)
    assert not is_market_open(datetime(2026, 3, 3, 21, 30, tzinfo=timezone.utc), h)   # daily break
    assert not is_market_open(datetime(2026, 3, 7, 12, tzinfo=timezone.utc), h)       # Saturday
    assert is_market_open(datetime(2026, 3, 8, 22, 30, tzinfo=timezone.utc), h)       # Sunday open
    assert not is_market_open(datetime(2026, 12, 25, 12, tzinfo=timezone.utc), h)     # holiday


def test_market_hours_follow_dst_in_exchange_timezone():
    # 17:00 New York = 21:00 UTC in summer (EDT) and 22:00 UTC in winter (EST).
    h = TradingHours.from_dict({"timezone": "America/New_York", "weekly_close": "FRI 17:00",
                                "weekly_open": "SUN 18:00", "daily_breaks": [["17:00", "18:00"]],
                                "holidays": ["2026-04-03"]})
    utc = timezone.utc
    # Summer (EDT): break is 21:00-22:00 UTC
    assert not is_market_open(datetime(2026, 10, 27, 21, 30, tzinfo=utc), h)
    assert is_market_open(datetime(2026, 10, 27, 22, 30, tzinfo=utc), h)
    # Winter (EST, after 2026-11-01): break is 22:00-23:00 UTC; Sunday open is 23:00 UTC
    assert is_market_open(datetime(2026, 11, 3, 21, 30, tzinfo=utc), h)
    assert not is_market_open(datetime(2026, 11, 3, 22, 30, tzinfo=utc), h)
    assert not is_market_open(datetime(2026, 11, 1, 22, 30, tzinfo=utc), h)
    assert is_market_open(datetime(2026, 11, 1, 23, 30, tzinfo=utc), h)
    # Holiday dates are local dates (Good Friday 2026)
    assert not is_market_open(datetime(2026, 4, 3, 14, tzinfo=utc), h)
    # Naive datetimes are treated as UTC
    assert not is_market_open(datetime(2026, 11, 3, 22, 30), h)


def test_unknown_trading_hours_timezone_rejected():
    with pytest.raises(ValueError, match="Unknown trading_hours timezone"):
        TradingHours.from_dict({"timezone": "Mars/Olympus"})


def test_shipped_instruments_yaml_loads():
    from aurum.config import PROJECT_ROOT, load_instruments
    inst = load_instruments(PROJECT_ROOT / "config" / "instruments.yaml")
    assert set(inst) >= {"EURUSD", "GBPUSD", "XAUUSD", "US30"}
    assert all(i.trading_hours.timezone == "America/New_York" for i in inst.values())
    assert all(i.trading_hours.rollover_quiet for i in inst.values())     # FX rollover quiet window from defaults


# --------------------------------------------------------------------------- holidays as trading days, early closes
def _shipped(symbol):
    from aurum.config import PROJECT_ROOT, load_instruments
    return load_instruments(PROJECT_ROOT / "config" / "instruments.yaml")[symbol].trading_hours


def _around_gap(last_before, first_after, step_min, tf, n=60):
    step = timedelta(minutes=step_min)
    before = candle_frame(last_before - step * (n - 1), n, step_min, tf)
    after = candle_frame(first_after, n, step_min, tf)
    return pd.concat([before, after], ignore_index=True)


UTC = timezone.utc
# Stored Exness candles over Christmas 2026: (symbol, timeframe, minutes, last candle before, first candle after)
CHRISTMAS_2026 = [
    ("EURUSD", "M5", 5, datetime(2026, 12, 24, 21, 55, tzinfo=UTC), datetime(2026, 12, 27, 22, 5, tzinfo=UTC)),
    ("EURUSD", "H1", 60, datetime(2026, 12, 24, 21, tzinfo=UTC), datetime(2026, 12, 27, 22, tzinfo=UTC)),
    ("EURUSD", "H4", 240, datetime(2026, 12, 24, 20, tzinfo=UTC), datetime(2026, 12, 27, 20, tzinfo=UTC)),
    ("GBPUSD", "H4", 240, datetime(2026, 12, 24, 20, tzinfo=UTC), datetime(2026, 12, 27, 20, tzinfo=UTC)),
    ("XAUUSD", "M5", 5, datetime(2026, 12, 24, 18, 40, tzinfo=UTC), datetime(2026, 12, 27, 23, tzinfo=UTC)),
    ("XAUUSD", "H1", 60, datetime(2026, 12, 24, 18, tzinfo=UTC), datetime(2026, 12, 27, 23, tzinfo=UTC)),
    ("XAUUSD", "H4", 240, datetime(2026, 12, 24, 16, tzinfo=UTC), datetime(2026, 12, 27, 20, tzinfo=UTC)),
    ("US30", "M5", 5, datetime(2026, 12, 24, 18, 10, tzinfo=UTC), datetime(2026, 12, 27, 23, tzinfo=UTC)),
    ("US30", "H1", 60, datetime(2026, 12, 24, 18, tzinfo=UTC), datetime(2026, 12, 27, 23, tzinfo=UTC)),
    ("US30", "H4", 240, datetime(2026, 12, 24, 16, tzinfo=UTC), datetime(2026, 12, 27, 20, tzinfo=UTC)),
]


@pytest.mark.parametrize("symbol,tf,minutes,last_before,first_after", CHRISTMAS_2026)
def test_christmas_2026_gap_is_a_closure(symbol, tf, minutes, last_before, first_after):
    res = V.validate(_around_gap(last_before, first_after, minutes, tf), tf, _shipped(symbol))
    assert "missing_candles" not in res.counts, res.issues
    assert res.counts["market_closure_gap"] == 1


def test_holiday_starts_at_trading_day_start_the_evening_before():
    h = _shipped("EURUSD")
    assert is_market_open(datetime(2026, 12, 24, 21, 30, tzinfo=UTC), h)       # 16:30 New York, Christmas Eve
    assert not is_market_open(datetime(2026, 12, 24, 23, 0, tzinfo=UTC), h)    # 18:00 New York = Christmas trading day
    assert not is_market_open(datetime(2026, 12, 31, 23, 0, tzinfo=UTC), h)    # New Year's Day 2027 trading day
    # the evening after a weekday holiday is the next trading day: open again
    hol = TradingHours.from_dict({"timezone": "America/New_York", "weekly_close": "FRI 17:00",
                                  "weekly_open": "SUN 17:05", "holidays": ["2026-01-01"], "trading_day_start": "17:00"})
    assert not is_market_open(datetime(2026, 1, 1, 15, 0, tzinfo=UTC), hol)    # Thu 1 Jan 10:00 New York
    assert is_market_open(datetime(2026, 1, 1, 23, 0, tzinfo=UTC), hol)        # Thu 18:00 New York = 2 Jan trading day


def test_holiday_without_trading_day_start_stays_a_calendar_day():
    hol = TradingHours.from_dict({"timezone": "America/New_York", "holidays": ["2026-01-01"]})
    assert is_market_open(datetime(2026, 1, 1, 3, 0, tzinfo=UTC), hol)         # 31 Dec 22:00 New York
    assert not is_market_open(datetime(2026, 1, 1, 6, 0, tzinfo=UTC), hol)


def test_early_close_lasts_until_trading_day_start():
    h = TradingHours.from_dict({"timezone": "America/New_York", "daily_breaks": [["17:00", "18:00"]],
                                "trading_day_start": "17:00", "early_closes": {"2026-12-30": "13:45"}})
    assert is_market_open(datetime(2026, 12, 30, 18, 40, tzinfo=UTC), h)       # 13:40 New York
    assert not is_market_open(datetime(2026, 12, 30, 18, 50, tzinfo=UTC), h)   # 13:50 New York
    assert is_market_open(datetime(2026, 12, 30, 23, 30, tzinfo=UTC), h)       # 18:30 New York, next trading day
    assert is_market_open(datetime(2026, 12, 29, 18, 50, tzinfo=UTC), h)       # other days are normal


def test_real_gaps_around_the_holiday_still_count():
    # an hour missing on Christmas Eve afternoon, before the FX close, is still a data problem
    last, first = datetime(2026, 12, 24, 21, tzinfo=UTC), datetime(2026, 12, 27, 22, tzinfo=UTC)
    df = _around_gap(last, first, 60, "H1")
    df = df[df["ts_utc"] != pd.Timestamp(datetime(2026, 12, 24, 15, tzinfo=UTC))].reset_index(drop=True)
    res = V.validate(df, "H1", _shipped("EURUSD"))
    assert res.counts.get("missing_candles") == 1
    # and gold missing a bar before its 13:45 New York early close
    df = _around_gap(datetime(2026, 12, 24, 18, tzinfo=UTC), datetime(2026, 12, 27, 23, tzinfo=UTC), 60, "H1")
    df = df[df["ts_utc"] != pd.Timestamp(datetime(2026, 12, 24, 16, tzinfo=UTC))].reset_index(drop=True)
    assert V.validate(df, "H1", _shipped("XAUUSD")).counts.get("missing_candles") == 1
