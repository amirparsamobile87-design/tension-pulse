"""خوشه‌بندی شواهد تکراری/مشابه و برآورد «خانواده‌های تقریباً مستقل» — فقط توضیحی.

روش مستند (قطعی):
1. نرمال‌سازی متن: حروف کوچک، یکسان‌سازی ي/ك عربی به ی/ک، حذف نیم‌فاصله/علائم، حذف اعداد.
2. مجموعه‌ی توکن‌ها (طول ≥ 2). شباهت = Jaccard دو مجموعه.
3. دو مورد در یک خوشه‌اند اگر |اختلاف تاریخ| ≤ max_day_gap و Jaccard ≥ similarity، یا URL یکسان داشته باشند
   (پیوند تکی / single-linkage با union-find؛ ترتیب ورودی نتیجه را عوض نمی‌کند).
4. خانواده‌ی مستقل: خوشه‌هایی که ناشرشان (provider) از طریق provider_dependencies به یک «ریشه» برسند یکی می‌شوند.
5. ناشر نامعلوم مستقل فرض نمی‌شود: independent_families_min آن‌ها را وابسته به خانواده‌های موجود فرض می‌کند
   و independent_families_max مستقل؛ هر دو گزارش می‌شوند.
هیچ خروجی این ماژول در وزن‌ها یا امتیاز رسمی استفاده نمی‌شود.
"""
from __future__ import annotations

import re

DEFAULTS = {"similarity": 0.6, "max_day_gap": 1, "min_tokens": 3, "provider_dependencies": {}}
_AR = str.maketrans({"ي": "ی", "ك": "ک", "\u200c": " ", "ة": "ه", "أ": "ا", "إ": "ا", "آ": "ا"})


def settings(cfg: dict) -> dict:
    return {**DEFAULTS, **(cfg.get("evidence") or {})}


def tokens(text: str) -> frozenset:
    t = str(text or "").lower().translate(_AR)
    t = re.sub(r"[\d۰-۹٠-٩]+", " ", t)
    t = re.sub(r"[^\w]+", " ", t, flags=re.UNICODE)
    return frozenset(w for w in t.split() if len(w) >= 2)


def jaccard(a: frozenset, b: frozenset) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _root(provider, deps: dict) -> str | None:
    if not provider:
        return None
    seen, p = set(), str(provider).strip().lower()
    deps_l = {str(k).strip().lower(): str(v).strip().lower() for k, v in (deps or {}).items()}
    while p in deps_l and p not in seen:
        seen.add(p)
        p = deps_l[p]
    return p


def cluster(items: list[dict], cfg: dict | None = None) -> dict:
    """items: [{"id","date","text","provider"?,"url"?}]. خروجی: خوشه‌ها، شمار خام و خانواده‌ها، محدودیت‌ها."""
    st = settings(cfg or {})
    n = len(items)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[max(ri, rj)] = min(ri, rj)

    import pandas as pd
    toks = [tokens(it.get("text", "")) for it in items]
    dates = [pd.Timestamp(it["date"]).normalize() if it.get("date") else None for it in items]
    for i in range(n):
        for j in range(i + 1, n):
            ui, uj = (items[i].get("url") or "").strip(), (items[j].get("url") or "").strip()
            if ui and ui == uj:
                union(i, j)
                continue
            if dates[i] is None or dates[j] is None or abs((dates[i] - dates[j]).days) > int(st["max_day_gap"]):
                continue
            if jaccard(toks[i], toks[j]) >= float(st["similarity"]):
                union(i, j)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    clusters = []
    for k, idxs in sorted(groups.items()):
        roots = sorted({r for r in (_root(items[i].get("provider"), st["provider_dependencies"]) for i in idxs) if r})
        unknown = any(not items[i].get("provider") for i in idxs)
        clusters.append({"cluster": len(clusters) + 1, "items": [items[i].get("id", i) for i in idxs],
                         "provider_roots": roots, "has_unknown_provider": unknown})
    # families: union clusters sharing a provider root
    fam_parent = list(range(len(clusters)))

    def ffind(i):
        while fam_parent[i] != i:
            i = fam_parent[i]
        return i

    for a in range(len(clusters)):
        for b in range(a + 1, len(clusters)):
            if set(clusters[a]["provider_roots"]) & set(clusters[b]["provider_roots"]):
                fam_parent[ffind(b)] = ffind(a)
    fams = {ffind(i) for i in range(len(clusters))}
    known_fams = {ffind(i) for i, c in enumerate(clusters) if c["provider_roots"]}
    unknown_only = [i for i, c in enumerate(clusters) if not c["provider_roots"]]
    fam_max = len(fams)
    fam_min = len(known_fams) if known_fams else (1 if unknown_only else 0)
    limitations = []
    short = sum(1 for t in toks if len(t) < int(st["min_tokens"]))
    if short:
        limitations.append(f"{short} مورد متن کافی برای مقایسه ندارد؛ ممکن است تکراری‌ها جدا شمرده شوند")
    if any(not it.get("provider") for it in items):
        limitations.append("ناشرِ برخی موارد نامعلوم است؛ وابستگی آن‌ها مستقل فرض نشده (بازه‌ی min تا max)")
    if any(it.get("date") is None for it in items):
        limitations.append("برخی موارد تاریخ ندارند و فقط با URL یکسان خوشه می‌شوند")
    if n == 0:
        limitations.append("هیچ شاهد ثبت‌شده‌ای در دسترس نیست؛ این به معنای نبودِ رویداد نیست")
    return {"method": "jaccard_token_single_linkage+provider_roots", "params":
            {"similarity": float(st["similarity"]), "max_day_gap": int(st["max_day_gap"])},
            "raw_count": n, "n_clusters": len(clusters), "independent_families_min": fam_min,
            "independent_families_max": fam_max, "clusters": clusters, "limitations": limitations}
