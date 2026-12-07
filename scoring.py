"""ترکیب امتیازها، تبدیل به عدد ۰ تا ۱۰۰ و مقایسه با روزهای قبل از شروع جنگ‌ها."""
import numpy as np
import pandas as pd

LEVELS = [(25, "عادی"), (50, "کمی بالاتر از عادی"), (75, "بالا"), (101, "خیلی بالا")]


def _dampen_tone_series(Z):
    """تضعیف لحن اخبار (tone) وقتی حجم خبر متناظر (vol) پایین است تا از جهش کاذب جلوگیری شود."""
    Z_adj = Z.copy()
    for col in list(Z_adj.columns):
        if col.endswith("_tone"):
            vol_col = col[:-5] + "_vol"
            if vol_col in Z_adj.columns:
                vol = Z_adj[vol_col]
                factor = np.where(
                    vol.isna(),
                    0.35,
                    np.where(vol <= 0.0, 0.20, np.where(vol < 1.0, 0.20 + 0.80 * vol, 1.0)),
                )
                Z_adj[col] = Z_adj[col] * factor
            else:
                Z_adj[col] = Z_adj[col] * 0.35
    return Z_adj


def weighted_core(zadj, W, fixed_denominator=True):
    """هسته‌ی مشترک محاسبه (shared path) برای امتیاز اصلی و تحلیل حساسیت.

    zadj: آرایه‌ی (r, c) از z-score های «تضعیف‌شده‌ی لحن»؛ W: آرایه‌ی (k, c) یا (c,) وزن‌ها.
    یکی از r یا k می‌تواند ۱ باشد (broadcast). سیاست داده‌ی گمشده (صریح):
      - fixed_denominator=True  : مخرج = مجموع وزن همه‌ی ستون‌ها (منابع فعال، شامل منبع ناموفق)؛
                                  مقدار گمشده سهمی در صورت ندارد و در «پوشش» کسر می‌شود.
      - fixed_denominator=False : مخرج = مجموع وزن ستون‌های دارای مقدار.
    اگر در یک ردیف هیچ مقداری نباشد، نتیجه NaN است (نه صفر)."""
    zadj = np.atleast_2d(np.asarray(zadj, dtype=float))
    W = np.atleast_2d(np.asarray(W, dtype=float))
    avail = ~np.isnan(zadj)
    zp = np.where(avail, np.clip(np.nan_to_num(zadj, nan=0.0), 0, None), 0.0)
    num = (zp * W).sum(axis=1)
    any_valid = avail.any(axis=1)
    den = W.sum(axis=1) if fixed_denominator else (avail * W).sum(axis=1)
    num, den = np.broadcast_arrays(num, den)
    with np.errstate(divide="ignore", invalid="ignore"):
        res = np.where(den > 0, num / np.where(den > 0, den, 1.0), np.nan)
    return np.where(np.broadcast_to(any_valid, res.shape), res, np.nan)


def composite(Z, weights, fixed_denominator=True):
    """میانگین وزنی z-score ها با تضعیف لحن روی حجم کم و مخرج پایدار برای جلوگیری از پرش کاذب."""
    if Z.shape[1] == 0:
        return pd.Series(np.nan, index=Z.index, dtype=float)
    Z_adj = _dampen_tone_series(Z)
    w = np.array([float(weights[c]) for c in Z_adj.columns])
    if fixed_denominator and float(w.sum()) <= 0:
        return pd.Series(np.nan, index=Z.index, dtype=float)
    vals = weighted_core(Z_adj.values.astype(float), w[None, :], fixed_denominator)
    return pd.Series(vals, index=Z.index, dtype=float)


def contributions(Z, weights, day, fixed_denominator=True):
    """سهم محاسباتی واقعی هر منبع در شاخص ترکیبی روز `day` (به واحد composite، نه z خام و نه وزن).
    جمع سهم‌ها دقیقاً برابر composite همان روز است (با سیاست مخرج ثابت)."""
    cols = list(Z.columns)
    zadj = _dampen_tone_series(Z.loc[[day], cols]).iloc[0].astype(float)
    w = pd.Series({c: float(weights[c]) for c in cols})
    den = float(w.sum()) if fixed_denominator else float(w[zadj.notna()].sum())
    zp = zadj.clip(lower=0)
    out = {}
    for c in cols:
        out[c] = None if (pd.isna(zp[c]) or den <= 0) else float(w[c] * zp[c] / den)
    return {"contrib": out, "zp": {c: (None if pd.isna(zp[c]) else float(zp[c])) for c in cols},
            "denominator": den, "weights": {c: float(w[c]) for c in cols}}


def group_composites(Z, weights, groups):
    """برای هر گروه (بازار، لجستیک، رزمی، ...) یک شاخص ترکیبی جدا با مخرج ثابت."""
    out = {}
    for g in sorted(set(groups[c] for c in Z.columns)):
        cols = [c for c in Z.columns if groups[c] == g]
        out[g] = composite(Z[cols], weights, fixed_denominator=True)
    return pd.DataFrame(out, index=Z.index)


def breadth(G, threshold):
    """هر روز: چند گروه همزمان بالاتر از آستانه‌اند. اگر هیچ گروهی داده نداشت NaN."""
    n = G.notna().sum(axis=1)
    return (G >= threshold).sum(axis=1).where(n > 0)


def cascade_breadth(G, threshold, window=3):
    """گستردگی آبشاری (چندروزه): چند گروه در بازه‌ی `window` روز اخیر حداقل یک بار
    بالاتر از آستانه رفته‌اند (برای تشخیص تنش‌های زنجیره‌ای مثل لجستیک -> رزمی -> GPS)."""
    n = G.notna().sum(axis=1)
    peak_win = G.rolling(int(window), min_periods=1).max()
    return (peak_win >= threshold).sum(axis=1).where(n > 0)


def to_score(c, center=2.0, steepness=1.0):
    return 100.0 / (1.0 + np.exp(-steepness * (c - center)))


def level(score):
    if score is None or (isinstance(score, float) and np.isnan(score)):
        return "نامشخص"
    for limit, name in LEVELS:
        if score < limit:
            return name
    return LEVELS[-1][1]


def episode_table(comp, episodes, lead_days):
    """مقدار شاخص ترکیبی در N روز قبل از شروع هر جنگ و اوج ۳۰ روز قبل از آن."""
    out = []
    for ep in episodes:
        s = pd.Timestamp(ep["start"])
        leads = {}
        for L in lead_days:
            leads[L] = comp.get(s - pd.Timedelta(days=L), np.nan)
        window = comp[(comp.index >= s - pd.Timedelta(days=30)) & (comp.index < s)]
        peak = window.max() if len(window.dropna()) else np.nan
        out.append({"name": ep["name"], "start": ep["start"], "leads": leads, "peak30": peak})
    return out


# ---------------------------------------------------------------------------
# v9: پوشش، صدک، وزن گروهی و باند استحکام
# ---------------------------------------------------------------------------

def coverage(Z, weights, active=None):
    """سهم وزن منابع دارای داده از کل وزن منابع فعال.
    `active`: فهرست کامل منابع فعال (پیش از دریافت داده). منبعی که دریافتش شکست خورده
    از مخرج حذف نمی‌شود؛ بنابراین قطع یک منبع هرگز پوشش را بهتر نمی‌کند."""
    names = list(active) if active is not None else list(Z.columns)
    w = pd.Series({c: float(weights[c]) for c in names})
    total = float(w.sum())
    if total <= 0:
        return pd.Series(np.nan, index=Z.index)
    present = [c for c in names if c in Z.columns]
    return (Z[present].notna() * w[present]).sum(axis=1) / total


def percentile_rank(series, window=365, min_obs=90):
    def f(a):
        today, prev = a[-1], a[:-1]
        prev = prev[~np.isnan(prev)]
        if np.isnan(today) or len(prev) < min_obs:
            return np.nan
        return 100.0 * ((prev < today).sum() + 0.5 * (prev == today).sum()) / len(prev)
    return series.rolling(window + 1, min_periods=1).apply(f, raw=True)


def group_level(G, group_weights=None, top_k=None):
    group_weights = group_weights or {}
    Gp = G.clip(lower=0)
    if top_k:
        k = int(top_k)

        def row(v):
            v = v[~np.isnan(v)]
            if len(v) == 0:
                return np.nan
            return float(np.sort(v)[::-1][:k].mean())
        return pd.Series(np.apply_along_axis(row, 1, Gp.values) if len(Gp) else [], index=G.index, dtype=float)
    w = pd.Series({c: float(group_weights.get(c, 1.0)) for c in G.columns})
    num = (Gp * w).sum(axis=1, skipna=True)
    den = (G.notna() * w).sum(axis=1)
    return num / den.replace(0, np.nan)


SENSITIVITY_LABEL = "بازه‌ی حساسیت به فرض‌های وزن"   # not a confidence interval


def _score_rows(zadj_row, W, center, steepness, fixed_denominator=True):
    c = weighted_core(zadj_row[None, :], W, fixed_denominator)
    return 100.0 / (1.0 + np.exp(-steepness * (c - center)))


def robustness_band(Z, weights, groups, day, center=2.0, steepness=1.0,
                    n=200, spread=0.5, seed=0, drop_threshold=20.0, fixed_denominator=True):
    """بازه‌ی حساسیت امتیاز به فرض‌های وزن (sensitivity range to weight assumptions؛ بازه‌ی اطمینان نیست).

    از همان مسیر محاسبه‌ی امتیاز اصلی استفاده می‌کند (تضعیف لحن + سیاست مخرج یکسان)،
    پس با وزن‌های اصلی `base` دقیقاً برابر امتیاز اصلی همان روز است."""
    cols = list(Z.columns)
    zadj = _dampen_tone_series(Z.loc[[day], cols]).iloc[0].astype(float).values
    w0 = np.array([float(weights[c]) for c in cols])
    base = float(_score_rows(zadj, w0[None, :], center, steepness, fixed_denominator)[0])
    rng = np.random.default_rng(seed)
    W = w0[None, :] * rng.uniform(1 - spread, 1 + spread, size=(int(n), len(cols)))
    sims = _score_rows(zadj, W, center, steepness, fixed_denominator)
    sims = sims[~np.isnan(sims)]
    lo = min(float(np.percentile(sims, 5)), base) if len(sims) else base
    hi = max(float(np.percentile(sims, 95)), base) if len(sims) else base
    drop, dependent = {}, []
    for g in sorted(set(groups[c] for c in cols)):
        wg = np.array([0.0 if groups[c] == g else float(weights[c]) for c in cols])
        sc = float(_score_rows(zadj, wg[None, :], center, steepness, fixed_denominator)[0])
        if np.isnan(sc):
            continue
        drop[g] = sc
        if base - sc >= drop_threshold:
            dependent.append(g)
    return {"base": base, "lo": lo, "hi": hi, "drop_group": drop, "dependent_groups": dependent,
            "label": SENSITIVITY_LABEL, "kind": "sensitivity_range_to_weight_assumptions"}


# ---------------------------------------------------------------------------
# v12: لنگر صلح منجمد و کالیبراسیون امتیازهای سطح گروه
# ---------------------------------------------------------------------------

def peacetime_directed_z(series, stream, calm_controls, lead_days=7, aftermath_days=14, min_obs=15, clip=(-6.0, 10.0)):
    """z-score منجمد بر اساس بازه‌های آرام تأییدشده (negative_controls) تا بحران طولانی عادی نشود."""
    import features

    if not calm_controls:
        return pd.Series(np.nan, index=series.index, dtype=float)

    kind = stream.get("transform", "none")
    if kind == "spread_vs" and stream.get("_spread_precomputed"):
        s = series
    else:
        s = features.transform(series, kind)
    k = int(stream.get("smooth", 1))
    if k > 1:
        s = s.rolling(k, min_periods=1).mean()

    calm_mask = pd.Series(False, index=s.index)
    for c in calm_controls:
        d = pd.Timestamp(c["date"]).normalize()
        calm_mask |= (s.index >= d - pd.Timedelta(days=int(lead_days))) & (s.index <= d + pd.Timedelta(days=int(aftermath_days)))

    anchor = s[calm_mask].dropna()
    if len(anchor) < int(min_obs):
        return pd.Series(np.nan, index=series.index, dtype=float)

    vals = anchor.values.astype(float)
    med = float(np.nanmedian(vals))
    mad = 1.4826 * float(np.nanmedian(np.abs(vals - med)))
    mean_ad = 1.2533 * float(np.nanmean(np.abs(vals - med)))
    spread = mad if mad > 0 else mean_ad
    ms = float(stream.get("min_scale", 0.0))
    floor = max(0.05 * abs(med), max(ms, 1e-6))
    scale = max(spread, floor)
    z = ((s - med) / scale).clip(*clip)
    return z * float(stream.get("direction", 1))


def calibrate_group_params(comp_group, comp_ref, episodes, default_center=2.0, default_steepness=1.0, exclude_days=30):
    """کالیبره‌کردن (center, steepness) شاخص سطح گروه بر اساس توزیع روزهای غیرجنگی
    تا امتیازهای گروهی با مقیاس امتیاز اصلی (score_all) هم‌تراز شوند."""
    idx = comp_group.index.intersection(comp_ref.index)
    if len(idx) < 30:
        return float(default_center), float(default_steepness)

    non_war = pd.Series(True, index=idx)
    for ep in episodes or []:
        st = pd.Timestamp(ep["start"]).normalize()
        dur = int(ep.get("duration_days", 14))
        en = st + pd.Timedelta(days=max(dur - 1, 0))
        non_war &= (idx < st - pd.Timedelta(days=exclude_days)) | (idx > en + pd.Timedelta(days=exclude_days))

    g_bg = comp_group.loc[non_war].dropna()
    r_bg = comp_ref.loc[non_war].dropna()
    if len(g_bg) < 30 or len(r_bg) < 30:
        return float(default_center), float(default_steepness)

    g50, g95 = float(np.percentile(g_bg, 50)), float(np.percentile(g_bg, 95))
    r50, r95 = float(np.percentile(r_bg, 50)), float(np.percentile(r_bg, 95))
    if (g95 - g50) <= 1e-6 or (r95 - r50) <= 1e-6:
        return float(default_center), float(default_steepness)

    # نگاشت خطی (g50, g95) به (r50, r95) در فضای لاجیت امتیاز مرجع
    ratio = (r95 - r50) / (g95 - g50)
    cal_steep = float(np.clip(default_steepness * ratio, 0.2, 5.0))
    cal_center = float(g50 + (default_center - r50) / ratio)
    return cal_center, cal_steep
