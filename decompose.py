"""تجزیه‌ی تغییر امتیاز بین دو نقطه (روز قبل در همین اجرا، یا اجرای قبلی) — فقط توضیحی.

همه‌چیز در واحد composite است (امتیاز ۰..۱۰۰ تابع غیرخطیِ composite است، پس جمع‌پذیر نیست).
سهم هر منبع = سهم محاسباتی واقعی از scoring.contributions (نه z خام، نه وزن).
اجزا:
- shared      : منابعی که در هر دو نقطه مقدار دارند (Δسهم)
- outage      : منابعی که قبلاً مقدار داشتند و حالا ندارند (−سهم قبلی)
- returned    : منابعی که قبلاً مقدار نداشتند و حالا دارند (+سهم فعلی)
- unexplained : Δcomposite − مجموع اجزا (تغییر مخرج/وزن/مجموعه‌ی منابع یا گردکردن)
اگر git_sha یا config_hash دو اجرا فرق کند، «تغییر کد/پیکربندی» به‌عنوان علت احتمالی صریحاً گزارش می‌شود.
مقایسه‌ی کمکی روی منابع مشترک (aux_shared_only) جدا از عدد رسمی است.
"""
from __future__ import annotations

import math


def _v(x):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else float(x)


def decompose(prev: dict, curr: dict, prev_meta: dict | None = None, curr_meta: dict | None = None) -> dict:
    """prev/curr: {"composite": float, "contrib": {name: float|None}, "weights": {name: w}}"""
    pc, cc = prev.get("contrib") or {}, curr.get("contrib") or {}
    names = sorted(set(pc) | set(cc))
    shared, outage, returned = {}, {}, {}
    for n in names:
        a, b = _v(pc.get(n)), _v(cc.get(n))
        if a is not None and b is not None:
            shared[n] = b - a
        elif a is not None:
            outage[n] = -a
        elif b is not None:
            returned[n] = b
    c0, c1 = _v(prev.get("composite")), _v(curr.get("composite"))
    delta = None if c0 is None or c1 is None else c1 - c0
    parts = sum(shared.values()) + sum(outage.values()) + sum(returned.values())
    unexplained = None if delta is None else delta - parts
    causes = []
    pm, cm = prev_meta or {}, curr_meta or {}
    if pm and cm:
        if pm.get("git_sha") and cm.get("git_sha") and pm["git_sha"] != cm["git_sha"]:
            causes.append("code_version_changed")
        if pm.get("config_hash") and cm.get("config_hash") and pm["config_hash"] != cm["config_hash"]:
            causes.append("config_changed")
    w0, w1 = prev.get("weights") or {}, curr.get("weights") or {}
    if set(w0) != set(w1) or any(abs(float(w0[k]) - float(w1[k])) > 1e-12 for k in set(w0) & set(w1)):
        causes.append("weights_or_source_set_changed")
    if outage:
        causes.append("source_outage")
    if returned:
        causes.append("source_returned")
    shared_names = [n for n in names if n in shared]
    aux = None
    if shared_names:
        aux = {"sources": shared_names,
               "composite_prev": sum(_v(pc[n]) for n in shared_names),
               "composite_curr": sum(_v(cc[n]) for n in shared_names),
               "note": "مقایسه‌ی کمکی فقط روی منابع مشترک (با همان مخرج هر نقطه)؛ عدد رسمی نیست"}
    top = sorted(shared.items(), key=lambda kv: (-abs(kv[1]), kv[0]))[:5]
    return {"delta_composite": delta, "shared": shared, "outage": outage, "returned": returned,
            "unexplained": unexplained, "causes": causes, "aux_shared_only": aux,
            "top_shared": [{"name": n, "delta": d} for n, d in top]}


def describe(d: dict) -> list[str]:
    if d.get("delta_composite") is None:
        return ["  تجزیه‌ی تغییر: یکی از دو نقطه composite ندارد"]
    L = [f"  Δ composite: {d['delta_composite']:+.3f} = منابع مشترک {sum(d['shared'].values()):+.3f}"
         f" + قطع منبع {sum(d['outage'].values()):+.3f} + بازگشت منبع {sum(d['returned'].values()):+.3f}"
         f" + باقی‌مانده‌ی توضیح‌داده‌نشده {d['unexplained']:+.3f}"]
    for t in d["top_shared"]:
        L.append(f"    • {t['name']}: {t['delta']:+.3f}")
    if d["outage"]:
        L.append("    منابع قطع‌شده: " + "، ".join(sorted(d["outage"])))
    if d["returned"]:
        L.append("    منابع برگشته: " + "، ".join(sorted(d["returned"])))
    if any(c in d["causes"] for c in ("code_version_changed", "config_changed")):
        L.append("    ⚠️ نسخه‌ی کد یا پیکربندی بین دو اجرا عوض شده؛ بخشی از تغییر ممکن است از آن باشد")
    return L


def explain_scores(Z, weights, groups, scores, valid_days, minimum, scale):
    """Rescore subsets with their own denominators, including tone adjustment."""
    import scoring

    result = {"group_dependency": None, "shared_change": None}
    days = valid_days.intersection(scores.dropna().index).sort_values()
    if days.empty:
        return result
    day = days[-1]

    def rescore(frame):
        return scoring.to_score(scoring.composite(frame, weights), scale["center"], scale["steepness"])

    row = Z.loc[[day]]
    present = sorted({groups[n] for n in row.dropna(axis=1) if weights[n] > 0})
    candidates = []
    if len(present) >= 2:
        for group in present:
            rest = row[[n for n in row if groups[n] != group]]
            active = [n for n in weights if groups[n] != group]
            if scoring.coverage(rest, weights, active).iloc[0] < minimum:
                break
            score = float(rescore(rest).iloc[0])
            candidates.append(dict(group=group, score=score, delta=score - float(scores[day])))
        else:
            result["group_dependency"] = max(candidates, key=lambda x: abs(x["delta"]))

    if len(days) >= 2:
        prev = days[-2]
        pair = Z.loc[[prev, day]]
        points = [scoring.contributions(pair, weights, d) for d in pair.index]
        names = list(decompose(*points)["shared"])
        coverage = sum(weights[n] for n in names) / sum(weights.values())
        change = dict(start=str(prev.date()), end=str(day.date()), coverage=coverage,
                      total=float(scores[day] - scores[prev]), delta=None)
        if coverage >= minimum and coverage > 0:
            a, b = map(float, rescore(pair[names]))
            change.update(previous=a, current=b, delta=b - a)
        result["shared_change"] = change
    return result
