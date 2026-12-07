"""محدودیت‌های تفسیر و نشانه‌های ردکننده — متن فقط قاعده‌محور؛ هیچ توضیح سیاسی/نظامی خودکار تولید نمی‌شود.

قواعد (آستانه‌ها در config → interpretation):
- domain_concentration : سهم بزرگ‌ترین گروه از composite روز ≥ group_share (پیش‌فرض 0.6)
- single_source        : سهم بزرگ‌ترین منبع ≥ source_share (پیش‌فرض 0.5) یا گروه وابسته در بازه‌ی حساسیت
- no_corroboration     : گستردگی ≤ 1 گروه، یا حداقل خانواده‌ی مستقل شواهد ≤ 1
- missing_data         : پوشش زیر آستانه یا منبع ناموفق/کهنه — صریحاً «نبودِ داده شاهد ردکننده نیست»
- alternative_explanation : فقط از یادداشت‌های پرونده با نوع alternative_explanation که «سند» (doc/url) یا
  «یادداشت انسانی» دارند؛ هرگز خودکار ساخته نمی‌شود.
"""
from __future__ import annotations

DEFAULTS = {"group_share": 0.6, "source_share": 0.5}


def settings(cfg: dict) -> dict:
    return {**DEFAULTS, **(cfg.get("interpretation") or {})}


def limits(contrib: dict, groups: dict, breadth, coverage, low_threshold, health_rows=None,
           band=None, evidence=None, notes=None, cfg=None) -> list[dict]:
    st = settings(cfg or {})
    out = []
    vals = {k: v for k, v in (contrib or {}).items() if v is not None and v > 0}
    total = sum(vals.values())
    if total > 0:
        by_g: dict[str, float] = {}
        for k, v in vals.items():
            by_g[groups.get(k, k)] = by_g.get(groups.get(k, k), 0.0) + v
        g, gv = max(by_g.items(), key=lambda kv: (kv[1], kv[0]))
        if gv / total >= st["group_share"]:
            out.append({"code": "domain_concentration", "evidence": {"group": g, "share": round(gv / total, 3)},
                        "text": f"تمرکز در یک حوزه: {100 * gv / total:.0f}٪ از امتیاز از گروه «{g}» است"})
        s, sv = max(vals.items(), key=lambda kv: (kv[1], kv[0]))
        if sv / total >= st["source_share"]:
            out.append({"code": "single_source", "evidence": {"source": s, "share": round(sv / total, 3)},
                        "text": f"وابستگی به یک منبع: {100 * sv / total:.0f}٪ از امتیاز از «{s}» است"})
    for g in (band or {}).get("dependent_groups") or []:
        out.append({"code": "single_source", "evidence": {"group": g},
                    "text": f"با حذف گروه «{g}» امتیاز به‌طور معنادار افت می‌کند"})
    fam_min = (evidence or {}).get("independent_families_min")
    if (breadth is not None and breadth <= 1) or (fam_min is not None and (evidence or {}).get("raw_count", 0) > 0
                                                  and fam_min <= 1):
        out.append({"code": "no_corroboration", "evidence": {"breadth": breadth, "families_min": fam_min},
                    "text": "تأیید مستقل کافی نیست (گستردگی ≤ ۱ گروه یا شواهد از یک خانواده‌ی منبع)"})
    failed = [h["name"] for h in (health_rows or []) if h.get("state") in ("fetch_error", "stale", "insufficient_history")]
    if coverage is None or coverage < low_threshold or failed:
        cov_s = "نامعلوم" if coverage is None else f"{100 * coverage:.0f}٪"
        out.append({"code": "missing_data", "evidence": {"coverage": coverage, "sources": failed},
                    "text": f"داده‌ی ناقص (پوشش {cov_s}" + (f"؛ منابع مشکل‌دار: {'، '.join(failed[:6])}" if failed else "")
                    + ") — نبودِ داده شاهد ردکننده یا نشانه‌ی آرامش نیست"})
    for n in notes or []:
        if n.get("kind") == "alternative_explanation" and (n.get("doc") or n.get("url") or n.get("human_note")):
            out.append({"code": "alternative_explanation",
                        "evidence": {k: n.get(k) for k in ("doc", "url") if n.get(k)},
                        "text": "توضیح جایگزین مستند: " + str(n.get("text", "")).strip()})
    return out
