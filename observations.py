"""Optional measurements outside the official scoring path."""
import sqlite3
from contextlib import closing
from datetime import time

import numpy as np
import pandas as pd

import collectors
import timeutil


def record_receipts(path, stream, series, received):
    """Only newly fetched observations, never cache hits or replay."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS receipts
                    (name TEXT, day TEXT, received TEXT, PRIMARY KEY(name, day))""")
        db.executemany("INSERT OR IGNORE INTO receipts VALUES (?,?,?)",
                       ((stream["name"], str(day.date()), timeutil.iso_utc(received))
                        for day in series.dropna().index if day.date() <= received.date()))


def delays(path, streams, today, now):
    counts = dict(on_time=0, late=0, missing=0, unknown=0)
    rows = {}
    for stream in streams:
        name = stream["name"]
        row = rows[name] = {"state": "unknown"}
        try:
            clock = time.fromisoformat(stream["publication_utc"])
            offset = int(stream.get("publication_offset_days", 0))
            grace = float(stream.get("grace_minutes", 0))
            expected = pd.Timestamp.combine(today.date(), clock).tz_localize("UTC")
            if expected > now:
                expected -= pd.Timedelta(days=1)
            day = str((expected - pd.Timedelta(days=offset)).date())
            row.update(day=day, expected_utc=timeutil.iso_utc(expected))
            hit = None
            if path.exists():
                with closing(sqlite3.connect(path)) as db:
                    hit = db.execute("SELECT received FROM receipts WHERE name=? AND day=?",
                                     (name, day)).fetchone()
            if hit:
                minutes = (pd.Timestamp(hit[0]) - expected).total_seconds() / 60
                row.update(first_utc=hit[0], minutes=minutes,
                           state="late" if minutes > grace else "on_time")
            else:
                row["state"] = "missing"
        except (KeyError, ValueError, TypeError, OverflowError, sqlite3.Error):
            pass
        counts[row["state"]] += 1
    return {"counts": counts, "sources": rows}


def cancellations(options, today):
    if not options.get("enabled"):
        return None
    try:
        frame = collectors.csv_daily(options["path"])
        if not isinstance(frame.index, pd.DatetimeIndex) or frame.index.hasnans:
            return {}
        synthetic = "label" in frame and frame.label.eq("SYNTHETIC").any()
        frame = frame.loc[frame.index < today, ["cancelled", "scheduled"]]
        if frame.empty or frame.index.has_duplicates:
            return {}
        frame = frame.apply(pd.to_numeric, errors="coerce")
        c, n = frame.cancelled, frame.scheduled
        valid = ((n >= max(1, options.get("min_flights", 30))) & (c >= 0) & (c <= n)
                 & (n % 1 == 0) & (c % 1 == 0))
        day = frame.index[-1]
        sample = n.iloc[-1]
        result = dict(day=str(day.date()), synthetic=bool(synthetic),
                      scheduled=int(sample) if np.isfinite(sample) and sample >= 0 and sample % 1 == 0 else None)
        ratios = c[valid] / n[valid]
        past = ratios[(ratios.index < day) & (ratios.index.day_of_week == day.weekday())]
        result["weeks"] = len(past)
        if valid.iloc[-1] and len(past) >= max(1, options.get("min_weeks", 3)):
            result.update(ratio=float(ratios.loc[day]), baseline=float(past.mean()))
        return result
    except (OSError, KeyError, ValueError, TypeError, OverflowError):
        return {}
