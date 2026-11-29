"""همه‌ی اطلاعات جمع‌شده را در یک فایل LOG.md خلاصه می‌کند (هر بار بعد از اجرا ساخته می‌شود).
اجرا:  python build_log.py   ← LOG.md در ریشه‌ی پروژه"""
import json
import sys
from pathlib import Path

import pandas as pd

BASE = Path(__file__).parent


def read(path, **kw):
    p = BASE / path
    if not p.exists():
        return None
    try:
        df = pd.read_csv(p, **kw)
        return df if len(df) else None
    except Exception:  # noqa: BLE001
        return None


def md(df, max_rows=None):
    if df is None:
        return "_داده‌ای نیست._\n"
    if max_rows and len(df) > max_rows:
        df = df.tail(max_rows)
    df = df.fillna("").astype(str)
    head = "| " + " | ".join(df.columns) + " |\n|" + "---|" * len(df.columns) + "\n"
    rows = "".join("| " + " | ".join(v.replace("|", "/") for v in r) + " |\n" for r in df.values)
    return head + rows


def build():
    out = ["# لاگ کامل پروژه‌ی شاخص تنش\n", "این فایل خودکار ساخته می‌شود؛ دستی ویرایشش نکن.\n"]

    state = BASE / "output" / "notify_state.json"
    if state.exists():
        st = json.loads(state.read_text(encoding="utf-8"))
        out.append(f"**آخرین اعلان:** {st.get('ts')} ، امتیاز {st.get('score_all')} ، گستردگی {st.get('breadth_all')}\n")

    hist = read("logs/history.csv")
    out.append("\n## ۱) تاریخچه‌ی امتیاز (هر اجرای شاخص)\n")
    if hist is not None:
        out.append(f"{len(hist)} اجرا، از {hist['ts_local'].iloc[0]} تا {hist['ts_local'].iloc[-1]}. ۶۰ ردیف آخر:\n\n")
        cols = [c for c in ["ts_local", "score_all", "level_all", "breadth_all", "n_groups_all", "top", "warnings", "git_sha", "config_hash"] if c in hist.columns]
        out.append(md(hist[cols], 60))
    else:
        out.append("_هنوز اجرایی ثبت نشده (از اولین اعلان بعد از به‌روزرسانی شروع می‌شود)._\n")

    polls = read("logs/polls.csv")
    out.append("\n## ۲) نمونه‌گیری‌های ADS-B\n")
    if polls is not None:
        polls["day"] = polls["ts_utc"].astype(str).str[:10]
        g = polls.groupby("day").agg(polls=("ts_utc", "count"), mil_avg=("n_mil", "mean"),
                                     logged_avg=("n_logged", "mean")).round(1).reset_index()
        out.append(f"کل نمونه‌ها: {len(polls)} ، اولین: {polls['ts_utc'].iloc[0]} ، آخرین: {polls['ts_utc'].iloc[-1]}\n\n")
        out.append(md(g, 60))
    else:
        out.append("_داده‌ای نیست._\n")

    daily = read("logs/daily_counts.csv")
    out.append("\n## ۳) شمارش روزانه‌ی هواپیماها به تفکیک دسته\n")
    out.append(md(daily, 150))

    sig = read("logs/sightings.csv")
    out.append("\n## ۴) هواپیماهای نادر دیده‌شده (AWACS، RC-135، U-2، WC-135، بمب‌افکن، پهپاد ...)\n")
    if sig is not None:
        rare = sig[sig["label"].isin(["E3_AWACS", "RC135", "WC135", "U2", "BOMBER", "DRONE", "P8"])]
        cols = [c for c in ["ts_utc", "label", "callsign", "type", "reg", "lat", "lon", "alt_baro", "near_base"] if c in rare]
        out.append(f"{len(rare)} مشاهده. ۱۵۰ مورد آخر:\n\n")
        out.append(md(rare[cols], 150))
    else:
        out.append("_داده‌ای نیست._\n")

    for title, path in [("۵) سهم هواپیماهای با افت دقت GPS", "data/gnss_degraded.csv"),
                        ("۶) ترافیک آسمان (تعداد هواپیما)", "data/airspace_traffic.csv"),
                        ("۷) کیفیت ADS-B", "logs/adsb_quality.csv"),
                        ("۸) ترافیک هرمز (AIS)", "data/hormuz_traffic.csv"),
                        ("۹) کیفیت AIS", "logs/ais_quality.csv")]:
        out.append(f"\n## {title}\n")
        out.append(md(read(path), 60))

    out.append("\n## ۱۰) رویدادهای دستی (events.csv) و ارزیابی هشدارها (alert_grades.csv)\n")
    ev = BASE / "data" / "events.csv"
    if ev.exists():
        try:
            out.append(md(pd.read_csv(ev, comment="#")))
        except Exception as e:  # noqa: BLE001
            out.append(f"_خواندن ناموفق: {e}_\n")
    gr = read("data/alert_grades.csv")
    if gr is not None:
        out.append("\n### برچسب‌های ارزیابی هشدارها (`alert_grades.csv`)\n")
        out.append(md(gr, 60))

    summ = BASE / "output" / "summary.json"
    out.append("\n## ۱۱) آخرین خلاصه‌ی کامل شاخص (summary.json)\n")
    if summ.exists():
        out.append("```json\n" + summ.read_text(encoding="utf-8") + "\n```\n")
    return "".join(out)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    (BASE / "LOG.md").write_text(build(), encoding="utf-8")
    print("LOG.md ساخته شد.")
