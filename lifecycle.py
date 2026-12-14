"""چرخه‌ی عمر اپیزود (قطعی، با hysteresis) — فقط توضیحی؛ امتیاز رسمی را تغییر نمی‌دهد.

حالت‌ها: none (بیرون از اپیزود)، start، continuation، expansion، subsidence، unknown.
آستانه‌ها از runtime_config.json → change_mode خوانده می‌شوند برای بازسازی اپیزودهای تاریخی
(enter/exit/jump/breadth_jump)؛ اگر نبود، همان پیش‌فرض‌های evaluate_change_mode (70/60/10/2).

قواعد روزانه (به ترتیب):
1. اگر امتیاز NaN یا پوشش < min_coverage → unknown. اپیزود باز بسته نمی‌شود و شمارنده‌ی آرامش جلو نمی‌رود
   (افت پوشش ≠ فروکش).
2. بیرون از اپیزود: score >= enter → start (شناسه = EP-YYYYMMDD روز شروع؛ پایدار در اجرای دوباره).
3. داخل اپیزود و score >= exit:
   - score >= اوج قبلی + jump  یا  breadth >= اوج گستردگی + breadth_jump → expansion (اوج‌ها به‌روز می‌شوند)
   - وگرنه continuation (و شمارنده‌ی آرامش صفر می‌شود)
4. داخل اپیزود و score < exit → subsidence؛ پس از end_days روز «معتبر» پیاپی زیر exit اپیزود بسته می‌شود
   (ended=True). روز unknown بین این روزها شمارنده را نه صفر می‌کند نه جلو می‌برد.
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

STATES = {
    "none": "بیرون از اپیزود",
    "start": "شروع اپیزود",
    "continuation": "ادامه",
    "expansion": "گسترش",
    "subsidence": "فروکش",
    "unknown": "نامشخص (داده/پوشش ناکافی)",
}
NOTIFY_STATES = ("start", "expansion", "subsidence")
BASE = Path(__file__).parent


def settings(cfg: dict, notify_cfg: dict | None = None) -> dict:
    if notify_cfg is None:
        p = BASE / "runtime_config.json"
        try:
            notify_cfg = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            notify_cfg = {}
    cm = (notify_cfg or {}).get("change_mode") or {}
    lc = cfg.get("lifecycle") or {}
    return {
        "enter": float(lc.get("enter", cm.get("enter", 70))),
        "exit": float(lc.get("exit", cm.get("exit", 60))),
        "jump": float(lc.get("jump", cm.get("jump", 10))),
        "breadth_jump": float(lc.get("breadth_jump", cm.get("breadth_jump", 2))),
        "end_days": int(lc.get("end_days", 2)),
        "min_coverage": float(lc.get("min_coverage", (cfg.get("health") or {}).get("min_coverage", 0.5))),
        "thresholds_source": "config.lifecycle" if lc else ("runtime_config.change_mode" if cm else "defaults"),
    }


def run_lifecycle(score: pd.Series, breadth: pd.Series, coverage: pd.Series, st: dict) -> list[dict]:
    rows = []
    ep = None          # dict of open episode
    calm = 0
    for day in score.sort_index().index:
        sc, br, cv = score.get(day), breadth.get(day), coverage.get(day)
        valid = not (pd.isna(sc) or pd.isna(cv) or float(cv) < st["min_coverage"])
        br = None if pd.isna(br) else float(br)
        prev_state = rows[-1]["state"] if rows else "none"
        ended = False
        if not valid:
            state = "unknown"
        elif ep is None:
            if sc >= st["enter"]:
                ep = {"id": f"EP-{pd.Timestamp(day):%Y%m%d}", "start": f"{pd.Timestamp(day):%Y-%m-%d}",
                      "peak": float(sc), "peak_breadth": br if br is not None else 0.0}
                state, calm = "start", 0
            else:
                state = "none"
        elif sc >= st["exit"]:
            calm = 0
            grow = sc >= ep["peak"] + st["jump"] or (br is not None and br >= ep["peak_breadth"] + st["breadth_jump"])
            state = "expansion" if grow else "continuation"
            ep["peak"] = max(ep["peak"], float(sc))
            if br is not None:
                ep["peak_breadth"] = max(ep["peak_breadth"], br)
        else:
            calm += 1
            state = "subsidence"
            ended = calm >= st["end_days"]
        rows.append({
            "date": f"{pd.Timestamp(day):%Y-%m-%d}", "state": state, "prev_state": prev_state,
            "episode_id": ep["id"] if ep else None, "score": None if pd.isna(sc) else float(sc),
            "breadth": br, "coverage": None if pd.isna(cv) else float(cv), "ended": ended,
            "peak": ep["peak"] if ep else None, "peak_breadth": ep["peak_breadth"] if ep else None,
        })
        if ended:
            ep, calm = None, 0
    return rows


def episodes_from_rows(rows: list[dict]) -> list[dict]:
    eps: dict[str, dict] = {}
    for r in rows:
        eid = r["episode_id"]
        if not eid:
            continue
        e = eps.setdefault(eid, {"episode_id": eid, "start": r["date"], "end": None, "days": [],
                                 "status": "open"})
        e["days"].append({k: r[k] for k in ("date", "state", "score", "breadth", "coverage")})
        if r["ended"]:
            e["end"], e["status"] = r["date"], "closed"
    return list(eps.values())


def explain(row: dict, prev_row: dict | None) -> str:
    """متن قاعده‌محور تغییر معنادار نسبت به وضعیت قبلی (بدون تفسیر سیاسی/نظامی)."""
    s, p = row["state"], (prev_row or {}).get("state", "none")
    base = f"وضعیت اپیزود {row.get('episode_id') or '—'}: {STATES[s]} (قبلی: {STATES.get(p, p)})"
    if s == "start":
        return base + f" — امتیاز {row['score']:.0f} از آستانه‌ی ورود گذشت"
    if s == "expansion":
        pb = prev_row.get("peak_breadth") if prev_row else None
        pk = prev_row.get("peak") if prev_row else None
        return base + (f" — امتیاز {row['score']:.0f} (اوج قبلی {pk:.0f})" if pk is not None else "") + (
            f"، گستردگی {row['breadth']:.0f} (اوج قبلی {pb:.0f})" if pb is not None and row["breadth"] is not None else "")
    if s == "subsidence":
        return base + (" — اپیزود بسته شد (چند روز معتبر پیاپی زیر آستانه‌ی خروج)" if row["ended"]
                       else f" — امتیاز {row['score']:.0f} زیر آستانه‌ی خروج")
    if s == "unknown":
        return base + " — پوشش یا داده ناکافی؛ این به معنای آرامش نیست و اپیزود بسته نمی‌شود"
    return base


def notification_key(row: dict) -> str | None:
    """کلید یکتای اعلان چرخه‌ی عمر؛ فقط حالت‌های معنادار. اجرای دوباره روی همان ورودی همان کلید را می‌دهد."""
    if row["state"] not in NOTIFY_STATES:
        return None
    if row["state"] == "subsidence" and not row["ended"]:
        return None
    return f"{row['episode_id']}:{row['state']}:{row['date']}"
