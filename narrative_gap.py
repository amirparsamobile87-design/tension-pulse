"""شکاف «روایت» (رسانه/توجه عمومی) و «رفتار» (بازار، ترافیک، اینترنت، ...) — فقط توضیحی.

روش (مستند و قابل تنظیم در config["narrative_gap"]):
- هر منبع با نگاشت صریح به یکی از دو سمت می‌رود: اول کلید `role` خود منبع ("narrative"/"behavioral")،
  بعد نگاشت گروه (`narrative_groups`/`behavioral_groups`). منبعِ بی‌نگاشت در هیچ سمتی شمرده نمی‌شود.
- شاخص هر سمت = همان composite رسمی (scoring.composite، تضعیف لحن + مخرج ثابت) فقط روی منابع آن سمت.
- «بالا» یعنی شاخص سمت ≥ `threshold` (پیش‌فرض: breadth.group_threshold؛ هیچ تنظیمی روی داده نشده).
- پوشش هر سمت جدا سنجیده می‌شود (منبع ناموفق در مخرج می‌ماند)؛ اگر پوشش یک سمت < `min_side_coverage`
  باشد، وضعیت «نامشخص» است.
این خروجی برچسب «تهدید واقعی/جعلی» نیست و در امتیاز رسمی اثری ندارد.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import scoring

DEFAULT_NARRATIVE_GROUPS = ["media", "attention"]

STATES = {
    "narrative_high_behavior_normal": "روایت بالا / رفتار عادی",
    "narrative_normal_behavior_high": "روایت عادی / رفتار بالا",
    "both_high": "هر دو بالا",
    "both_normal": "هر دو عادی",
    "unknown": "نامشخص (داده‌ی کافی برای یک یا هر دو سمت نیست)",
}


def settings(cfg: dict) -> dict:
    ng = dict(cfg.get("narrative_gap") or {})
    ng.setdefault("enabled", True)
    ng.setdefault("narrative_groups", DEFAULT_NARRATIVE_GROUPS)
    ng.setdefault("behavioral_groups", None)  # None = every group not in narrative_groups
    ng.setdefault("threshold", float((cfg.get("breadth") or {}).get("group_threshold", 1.5)))
    ng.setdefault("min_side_coverage", float((cfg.get("health") or {}).get("min_coverage", 0.5)))
    return ng


def classify_sources(streams_by_name: dict, groups: dict, ng: dict) -> dict:
    narr = set(ng.get("narrative_groups") or [])
    beh = ng.get("behavioral_groups")
    out = {}
    for name, grp in groups.items():
        role = (streams_by_name.get(name) or {}).get("role")
        if role in ("narrative", "behavioral"):
            out[name] = role
        elif grp in narr:
            out[name] = "narrative"
        elif beh is None or grp in set(beh):
            out[name] = "behavioral"
        else:
            out[name] = "unclassified"
    return out


def _side(Z, weights, cols, day, active, threshold, min_cov):
    if not cols:
        return {"value": None, "coverage": 0.0, "high": None, "sufficient": False, "sources": []}
    present = [c for c in cols if c in Z.columns]
    comp = scoring.composite(Z[present].reindex(columns=cols), weights) if present else pd.Series(np.nan, index=Z.index)
    cov = scoring.coverage(Z, weights, active=cols)
    v = comp.get(day, np.nan)
    c = float(cov.get(day, 0.0)) if not pd.isna(cov.get(day, np.nan)) else 0.0
    ok = c >= min_cov and not pd.isna(v)
    return {"value": None if pd.isna(v) else float(v), "coverage": c,
            "high": (bool(v >= threshold) if ok else None), "sufficient": bool(ok), "sources": list(cols)}


def narrative_gap(Z, weights, groups, day, cfg, streams_by_name=None, active=None):
    ng = settings(cfg)
    cls = classify_sources(streams_by_name or {}, groups, ng)
    active = list(active) if active is not None else list(Z.columns)
    narr_cols = [c for c in active if cls.get(c) == "narrative"]
    beh_cols = [c for c in active if cls.get(c) == "behavioral"]
    thr, mc = float(ng["threshold"]), float(ng["min_side_coverage"])
    n = _side(Z, weights, narr_cols, day, active, thr, mc)
    b = _side(Z, weights, beh_cols, day, active, thr, mc)
    if not (n["sufficient"] and b["sufficient"]):
        state = "unknown"
    elif n["high"] and b["high"]:
        state = "both_high"
    elif n["high"]:
        state = "narrative_high_behavior_normal"
    elif b["high"]:
        state = "narrative_normal_behavior_high"
    else:
        state = "both_normal"
    return {"state": state, "label": STATES[state], "narrative": n, "behavioral": b,
            "classification": cls,
            "method": {"threshold": thr, "min_side_coverage": mc,
                       "narrative_groups": list(ng["narrative_groups"]),
                       "behavioral_groups": ng["behavioral_groups"],
                       "aggregation": "scoring.composite (fixed denominator, tone dampening)"},
            "note": "توضیحی است؛ برچسب تهدید واقعی/جعلی نیست و امتیاز رسمی را تغییر نمی‌دهد."}
