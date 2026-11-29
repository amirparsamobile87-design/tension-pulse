"""رویدادهای هدف (تبادل آتش مستقیم تأییدشده) و وضعیت ACTIVE_CONFLICT.

فایل جدا از data/events.csv است: events.csv ورودی شاخص (NOTAM، تخلیه‌ی سفارت، ...) است و این فایل «پاسخ» است؛
اگر یکی شوند شاخص با خودش سنجیده می‌شود. هیچ‌چیز در امتیاز از این فایل نمی‌آید.

قالب data/target_events.csv:   date,note       (خط‌های # توضیح‌اند)
قاعده‌ی پایان درگیری (عددی، بدون قضاوت): ۱۴ روز تقویمی پیاپی بدون ردیف جدید.
فعلاً فقط برچسب و گزارش است؛ امتیاز و ارسال پیام را تغییر نمی‌دهد.
"""
import csv
import re
from pathlib import Path

import pandas as pd

BASE = Path(__file__).parent
DEFAULT_PATH = "data/target_events.csv"
HEADER = "date,note\n"


def load_dates(path):
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        return []
    df = pd.read_csv(p, comment="#")
    if df.empty or "date" not in df.columns:
        return []
    return sorted(pd.to_datetime(df["date"], errors="coerce").dropna().dt.normalize().unique())


def active_conflict(dates, today, calm_days=14):
    """وضعیت در روز today. فعال: کمتر از calm_days روز از آخرین ردیف گذشته باشد
    (۱۴ روز پیاپی بدون ردیف جدید = پایان). برمی‌گرداند dict با state در {NO_DATA, PEACE, ACTIVE_CONFLICT}."""
    today = pd.Timestamp(today).normalize()
    ds = [pd.Timestamp(d).normalize() for d in dates if pd.Timestamp(d).normalize() <= today]
    if not ds:
        return {"state": "NO_DATA", "calm_days": int(calm_days), "last_target": None, "since": None,
                "days_since": None, "n_episodes": 0}
    ds = sorted(set(ds))
    since, n_ep = ds[0], 1
    for a, b in zip(ds, ds[1:]):
        if (b - a).days >= calm_days:
            since, n_ep = b, n_ep + 1
    last = ds[-1]
    gap = (today - last).days
    return {"state": "ACTIVE_CONFLICT" if gap < calm_days else "PEACE", "calm_days": int(calm_days),
            "last_target": f"{last:%Y-%m-%d}", "since": f"{since:%Y-%m-%d}" if gap < calm_days else None,
            "days_since": int(gap), "n_episodes": n_ep}


def append_target(path, date_str, note):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists() or p.stat().st_size == 0
    clean = re.sub(r"[\r\n,]+", " ", str(note or "")).strip()
    with open(p, "a", encoding="utf-8", newline="") as f:
        if new:
            f.write(HEADER)
        csv.writer(f).writerow([date_str, clean])


def describe(state):
    if state["state"] == "NO_DATA":
        return "هیچ رویداد هدفی ثبت نشده (data/target_events.csv)"
    if state["state"] == "ACTIVE_CONFLICT":
        return (f"ACTIVE_CONFLICT از {state['since']} (آخرین تبادل آتش {state['last_target']}؛ "
                f"پایان بعد از {state['calm_days']} روز بدون ردیف جدید)")
    return f"PEACE (آخرین تبادل آتش {state['last_target']}، {state['days_since']} روز پیش)"


def selftest():
    d = [pd.Timestamp("2026-03-01"), pd.Timestamp("2026-03-05")]
    assert active_conflict([], "2026-03-10")["state"] == "NO_DATA"
    s = active_conflict(d, "2026-03-10")
    assert s["state"] == "ACTIVE_CONFLICT" and s["since"] == "2026-03-01" and s["n_episodes"] == 1, s
    assert active_conflict(d, "2026-03-18")["state"] == "ACTIVE_CONFLICT"       # روز ۱۳ بعد از آخرین ردیف
    assert active_conflict(d, "2026-03-19")["state"] == "PEACE"                  # روز ۱۴: پایان
    d2 = d + [pd.Timestamp("2026-06-01")]
    s2 = active_conflict(d2, "2026-06-03")
    assert s2["since"] == "2026-06-01" and s2["n_episodes"] == 2, s2
    assert active_conflict(d, "2026-02-01")["state"] == "NO_DATA"                # ردیف‌های آینده نادیده
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.csv"
        append_target(p, "2026-03-01", "تبادل, آتش\nمستقیم")
        append_target(p, "2026-03-05", "x")
        assert [f"{x:%Y-%m-%d}" for x in load_dates(p)] == ["2026-03-01", "2026-03-05"]
        assert "," not in p.read_text(encoding="utf-8").splitlines()[1].split(",", 1)[1]
    print("target selftest: پاس شد.")


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        selftest()
