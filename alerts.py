"""دفتر هشدارهای واقعاً صادرشده و ارزیابی پنجره‌ی هدف ۱ تا ۳ روزه (طبق PROTOCOL.md).

تعریف‌ها (قطعی و تست‌شده):
- هشدار روز t «اصابت» (hit) است فقط اگر یک رویداد هدف در بازه‌ی [t+1, t+horizon] باشد (horizon=3).
- رویداد هدف در همان روز t  → «هم‌روز» (same_day)؛ اصابت حساب نمی‌شود (هشدار پیشرو نبوده).
- اگر پنجره هنوز بسته نشده (t+horizon > today) و اصابتی هم نیست → «نابالغ» (immature)؛ در هیچ نرخی شمرده نمی‌شود.
- پنجره بسته و رویدادی نیست → «بدون رویداد» (no_event).
- هشدارهای پیاپی با فاصله‌ی کمتر از episode_gap روز = یک اپیزود هشدار؛ هر اپیزود حداکثر «یک» موفقیت دارد
  و زمان پیش‌دستی فقط از روز اول اپیزود حساب می‌شود.
- رویداد هدف e «ازدست‌رفته» (missed) است اگر هیچ هشداری در [e-horizon, e-1] نباشد. رویدادی که پیش از شروع
  دوره‌ی ارزیابی (اولین روز قابل‌ارزیابی) باشد «غیرقابل‌ارزیابی» است.
- هشدارهای «صادرشده» (issued؛ از logs/alerts_ledger.csv که فقط notify.py پس از ارسال موفق می‌نویسد) و
  «بازسازی‌شده» (reconstructed؛ از تاریخچه‌ی امتیاز) هرگز با هم ترکیب نمی‌شوند.
"""
from __future__ import annotations

import csv
from pathlib import Path

import pandas as pd

LEDGER_FIELDS = ["alert_id", "issued_utc", "alert_date", "kind", "reason", "score_all",
                 "episode_id", "input_hash", "run_id"]
KINDS = ("issued", "reconstructed")
OUTCOME_LABELS = {
    "hit": "اصابت (رویداد هدف در ۱ تا ۳ روز بعد)",
    "same_day": "رویداد هم‌روز (پیشرو نبوده)",
    "immature": "نابالغ (پنجره‌ی ۳روزه هنوز بسته نشده)",
    "no_event": "بدون رویداد در پنجره",
}
HISTORICAL_COMPARISON_LABEL = "مقایسه‌ی توصیفی با روزهای پیش از جنگ‌های گذشته (ارزیابی پیش‌بینی نیست)"


def _d(x) -> pd.Timestamp:
    return pd.Timestamp(x).tz_localize(None).normalize() if pd.Timestamp(x).tzinfo else pd.Timestamp(x).normalize()


# ---------------------------------------------------------------------------
# ledger
# ---------------------------------------------------------------------------

def append_ledger(path, row: dict) -> bool:
    """یک هشدار صادرشده را ثبت می‌کند. اگر alert_id قبلاً ثبت شده باشد چیزی نمی‌نویسد (idempotent)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = load_ledger(p)
    if any(r.get("alert_id") == row.get("alert_id") for r in rows):
        return False
    new = not p.exists() or p.stat().st_size == 0
    with open(p, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=LEDGER_FIELDS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in LEDGER_FIELDS})
    return True


def load_ledger(path) -> list[dict]:
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        return []
    with open(p, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def issued_alert_dates(path) -> list[pd.Timestamp]:
    return sorted({_d(r["alert_date"]) for r in load_ledger(path)
                   if r.get("kind", "issued") == "issued" and r.get("alert_date")})


def reconstruct_alerts(score: pd.Series, enter: float, exit_: float) -> list[pd.Timestamp]:
    """هشدار بازسازی‌شده = روزهای عبور از آستانه‌ی ورود با همان hysteresis تابع change_mode
    (ورود با score>=enter، خروج با score<exit). روز NaN وضعیت را تغییر نمی‌دهد."""
    out, above = [], False
    for day, v in score.sort_index().items():
        if pd.isna(v):
            continue
        if not above and v >= enter:
            above = True
            out.append(_d(day))
        elif above and v < exit_:
            above = False
    return out


# ---------------------------------------------------------------------------
# evaluation
# ---------------------------------------------------------------------------

def group_alert_episodes(alert_dates, episode_gap=3) -> list[list[pd.Timestamp]]:
    ds = sorted({_d(x) for x in alert_dates})
    eps: list[list[pd.Timestamp]] = []
    for d in ds:
        if eps and (d - eps[-1][-1]).days < episode_gap:
            eps[-1].append(d)
        else:
            eps.append([d])
    return eps


def classify_alert(t, targets, today, horizon=3) -> dict:
    t = _d(t)
    ts = sorted({_d(x) for x in targets})
    hits = [e for e in ts if t + pd.Timedelta(days=1) <= e <= t + pd.Timedelta(days=horizon)]
    same = [e for e in ts if e == t]
    if hits:
        outcome, matched = "hit", hits[0]
    elif t + pd.Timedelta(days=horizon) > _d(today):
        outcome, matched = "immature", None
    elif same:
        outcome, matched = "same_day", same[0]
    else:
        outcome, matched = "no_event", None
    return {"date": f"{t:%Y-%m-%d}", "outcome": outcome, "same_day_event": bool(same),
            "matched_target": f"{matched:%Y-%m-%d}" if matched is not None else None,
            "lead_days": int((matched - t).days) if outcome == "hit" else None}


def evaluate(alert_dates, targets, today, kind, horizon=3, episode_gap=3, eval_start=None) -> dict:
    if kind not in KINDS:
        raise ValueError(f"kind باید یکی از {KINDS} باشد")
    today = _d(today)
    ts = sorted({_d(x) for x in targets if _d(x) <= today})
    eps = group_alert_episodes([d for d in alert_dates if _d(d) <= today and
                                (eval_start is None or _d(d) >= _d(eval_start))], episode_gap)
    alerts, episodes = [], []
    for ep in eps:
        rows = [classify_alert(t, ts, today, horizon) for t in ep]
        alerts.extend(rows)
        outs = [r["outcome"] for r in rows]
        if "hit" in outs:
            ep_out = "hit"
        elif "immature" in outs:
            ep_out = "immature"
        elif "same_day" in outs:
            ep_out = "same_day"
        else:
            ep_out = "no_event"
        first = ep[0]
        first_hit = next((r for r in rows if r["outcome"] == "hit"), None)
        lead = int((_d(first_hit["matched_target"]) - first).days) if first_hit else None
        episodes.append({"start": f"{first:%Y-%m-%d}", "end": f"{ep[-1]:%Y-%m-%d}", "n_alerts": len(ep),
                         "outcome": ep_out, "lead_days_from_first": lead})
    start = _d(eval_start) if eval_start is not None else (min(eps[0]) if eps else None)
    all_alerts = [d for ep in eps for d in ep]
    missed, detected, not_evaluable = [], [], []
    for e in ts:
        if start is None or e - pd.Timedelta(days=1) < start:
            not_evaluable.append(f"{e:%Y-%m-%d}")
            continue
        win = [a for a in all_alerts if e - pd.Timedelta(days=horizon) <= a <= e - pd.Timedelta(days=1)]
        (detected if win else missed).append(f"{e:%Y-%m-%d}")
    count = lambda xs, k: sum(1 for x in xs if x["outcome"] == k)  # noqa: E731
    # An early hit may already be known, but its episode is still open.
    eligible = [ep for ep in episodes if (_d(ep["end"]) + pd.Timedelta(days=horizon)) <= today]
    n = len(eligible)
    rates = {}
    for outcome in ("hit", "no_event"):
        hits = count(eligible, outcome)
        rates[outcome] = dict(numerator=hits, denominator=n, rate=hits / n if n else None)
    return {
        "rates": rates, "eligible_episodes": n,
        "observation_days": (today - start).days + 1 if start is not None else None,
        "start": str(start.date()) if start is not None else None, "end": str(today.date()),
        "kind": kind, "horizon_days": int(horizon), "episode_gap_days": int(episode_gap),
        "alerts": alerts, "episodes": episodes,
        "counts": {
            "alerts": len(alerts), "episodes": len(episodes),
            "episode_hits": count(episodes, "hit"), "episode_no_event": count(episodes, "no_event"),
            "episode_immature": count(episodes, "immature"), "episode_same_day": count(episodes, "same_day"),
            "alert_same_day": sum(1 for a in alerts if a["same_day_event"]),
            "targets_detected": len(detected), "targets_missed": len(missed),
            "targets_not_evaluable": len(not_evaluable),
        },
        "targets_detected": detected, "targets_missed": missed, "targets_not_evaluable": not_evaluable,
        "note": "نرخ‌ها با تعداد کم رویداد معنادار نیستند؛ هیچ عددی از این بخش در امتیاز رسمی استفاده نمی‌شود.",
    }


def describe(ev: dict) -> list[str]:
    c = ev["counts"]
    name = "هشدارهای واقعاً صادرشده" if ev["kind"] == "issued" else "هشدارهای بازسازی‌شده (بک‌تست، صادر نشده)"
    lines = [f"  {name} — {c['alerts']} هشدار در {c['episodes']} اپیزود — اصابت {c['episode_hits']}، "
             f"بدون رویداد {c['episode_no_event']}، نابالغ {c['episode_immature']}، هم‌روز {c['alert_same_day']}، "
             f"هدف ازدست‌رفته {c['targets_missed']}، شناسایی‌شده {c['targets_detected']}"]
    period = (f"{ev['observation_days']} روز ({ev['start']} تا {ev['end']})"
              if ev.get("start") else "بازه‌ی نامشخص")
    for key, label in (("hit", "اصابت"), ("no_event", "بدون رویداد")):
        r = ev.get("rates", {}).get(key)
        if r:
            value = "نامشخص" if r["rate"] is None else f"{100*r['rate']:.1f}٪"
            lines.append(f"    نرخ {label} {value} — {r['numerator']} از {r['denominator']} "
                         f"اپیزود واجد شرایط در {period}")
    return lines
