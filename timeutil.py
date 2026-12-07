"""زمان و تقویم: ذخیره‌ی همه‌ی زمان‌ها به UTC (آگاه از منطقه‌ی زمانی) و نمایش به وقت تهران.

Definitions used across the project (documented in CHANGES_v14.md):
- calendar day   : a UTC calendar date (index of every daily series after normalisation).
- trading day    : a calendar day on which the exchange of a market stream is open. Approximated by a
                   weekmask (default Mon–Fri, overridable per stream with "weekmask"); exchange holidays
                   are only known if listed in config health.market_holidays; otherwise they show up as
                   missing observations, never as zero.
- observation    : one non-NaN value of a stream. Baseline windows (baseline_days etc.) are counted in
                   observations of the stream's own series, i.e. ≈ trading days for market streams and
                   calendar days for daily streams.
- incomplete day : the current UTC date of the run; data for it may still change.
A missing day is never converted to 0 in raw data; it stays NaN and is reported through coverage.
"""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pandas as pd

TEHRAN_TZ_NAME = "Asia/Tehran"
DEFAULT_WEEKMASK = "Mon Tue Wed Thu Fri"
TRADING_SOURCES = {"yahoo"}


def _tehran_tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(TEHRAN_TZ_NAME)
    except Exception:  # noqa: BLE001  (no tzdata) -> fixed offset; Iran has no DST since 2022
        from datetime import timedelta
        return timezone(timedelta(hours=3, minutes=30), "IRST")


def utc_now() -> pd.Timestamp:
    return pd.Timestamp(datetime.now(timezone.utc))


def ensure_utc(ts) -> pd.Timestamp:
    """Naive timestamps are interpreted as UTC (project convention)."""
    t = pd.Timestamp(ts)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def to_tehran(ts) -> pd.Timestamp:
    return ensure_utc(ts).tz_convert(_tehran_tz())


def iso_utc(ts) -> str:
    return ensure_utc(ts).strftime("%Y-%m-%dT%H:%M:%SZ")


def fmt_tehran(ts) -> str:
    return to_tehran(ts).strftime("%Y-%m-%d %H:%M") + " (وقت تهران)"


def utc_today(now=None) -> pd.Timestamp:
    """Naive normalised UTC date of `now` (the run's calendar day)."""
    return ensure_utc(now if now is not None else utc_now()).tz_localize(None).normalize()


def stream_calendar(stream: dict) -> str:
    cal = stream.get("calendar")
    if cal in ("calendar", "trading"):
        return cal
    return "trading" if stream.get("source") in TRADING_SOURCES else "calendar"


def _hol(holidays):
    return [pd.Timestamp(h).date() for h in (holidays or [])]


def stale_units(last_dt, today, calendar="calendar", weekmask=DEFAULT_WEEKMASK, holidays=None):
    """Days since last observation, counted in the stream's own calendar unit (None if no data)."""
    if last_dt is None:
        return None
    last_dt, today = pd.Timestamp(last_dt).normalize(), pd.Timestamp(today).normalize()
    if calendar == "trading":
        return int(np.busday_count(last_dt.date(), today.date(), weekmask=weekmask, holidays=_hol(holidays)))
    return int((today - last_dt).days)


def day_complete_flags(index, today) -> pd.Series:
    """True for dates strictly before the run's UTC date (complete), False for the current/partial day."""
    idx = pd.DatetimeIndex(index)
    return pd.Series(idx < pd.Timestamp(today).normalize(), index=idx)


def observation_stats(series: pd.Series, start, end, calendar="calendar", weekmask=DEFAULT_WEEKMASK,
                      holidays=None) -> dict:
    """Expected vs observed days in [start, end] in the stream's calendar; missing days are counted, not zero-filled."""
    s = series.dropna()
    start, end = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    s = s[(s.index >= start) & (s.index <= end)]
    if calendar == "trading":
        expected = int(np.busday_count(start.date(), (end + pd.Timedelta(days=1)).date(), weekmask=weekmask,
                                       holidays=_hol(holidays)))
    else:
        expected = int((end - start).days) + 1
    observed = int(len(s.index.normalize().unique()))
    return {"calendar": calendar, "expected_days": expected, "observed_days": observed,
            "missing_days": max(expected - observed, 0)}
