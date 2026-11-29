from __future__ import annotations

import json
import sys
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd

import config_check
import lead_lag
import provenance

BASE = Path(__file__).parent
YEAR = 365.25

DEFAULTS = {
    "column": "composite_hist",
    "lead_days": 7,
    "aftermath_days": 30,
    "default_duration_days": 14,
    "scheme": "walk_forward",
    "objective": "fixed",
    "gap_days": 2,
    "max_alerts_per_year": 12.0,
    "budget_basis": "upper",
    "bound_alpha": 0.20,
    "budget_safety_factor": 1.0,
    "max_bg_alarm_fraction": 0.20,
    "min_events_for_rate": 5,
    "min_hit_days": 2,
    "reference_threshold": None,
    "reference_tag": "",
    "reference_is_preregistered": False,
    "report_loeo_fa": False,
    "negative_controls": [],
    "control_lead_days": 7,
    "control_aftermath_days": 14,
    "threshold_grid": None,
    "placebo_n": 1000,
    "placebo_seed": 0,
    "lead_lag_lookback_days": 60,
}


def build_labels(index, cfg, bt):
    lab = pd.DataFrame(index=index)
    lab["label"] = "background"
    lab["episode"] = ""

    def mark(days, label, name, only_bg=False):
        m = lab.index.isin(pd.DatetimeIndex(days))
        if only_bg:
            m &= lab["label"] == "background"
        lab.loc[m, "label"] = label
        lab.loc[m, "episode"] = name

    eps = cfg["episodes"]
    dur = {e["name"]: int(e.get("duration_days", bt["default_duration_days"])) for e in eps}
    for e in eps:
        s = pd.Timestamp(e["start"])
        a0 = s + pd.Timedelta(days=dur[e["name"]])
        mark(pd.date_range(a0, a0 + pd.Timedelta(days=bt["aftermath_days"] - 1)), "aftermath", e["name"])
    for c in bt["negative_controls"]:
        s = pd.Timestamp(c["date"])
        mark(pd.date_range(s - pd.Timedelta(days=bt["control_lead_days"]),
                           s + pd.Timedelta(days=bt["control_aftermath_days"])), "escalation", c["name"])
    for ev in cfg.get("extra_events") or []:
        s = pd.Timestamp(ev.get("date") or ev.get("start"))
        mark(pd.date_range(s - pd.Timedelta(days=bt["lead_days"]), s - pd.Timedelta(days=1)),
             "extra_event", ev["name"], only_bg=True)
    for e in eps:
        s = pd.Timestamp(e["start"])
        mark(pd.date_range(s, s + pd.Timedelta(days=dur[e["name"]] - 1)), "war", e["name"])
    for e in eps:
        s = pd.Timestamp(e["start"])
        mark(pd.date_range(s - pd.Timedelta(days=bt["lead_days"]), s - pd.Timedelta(days=1)), "pre_war", e["name"])
    return lab


def alarm_events(dates, gap_days=2):
    d = np.unique(np.asarray(pd.DatetimeIndex(dates).values, dtype="datetime64[D]"))
    if d.size == 0:
        return []
    gaps = np.diff(d).astype("timedelta64[D]").astype(int)
    return list(np.split(d, np.where(gaps > int(gap_days))[0] + 1))


def poisson_upper(count, alpha=0.20):
    nu = 2.0 * (int(count) + 1)
    z = NormalDist().inv_cdf(1.0 - float(alpha))
    return 0.5 * nu * (1.0 - 2.0 / (9.0 * nu) + z * np.sqrt(2.0 / (9.0 * nu))) ** 3


def _bg_stats(bg, thr, bt):
    n = int(len(bg))
    if n == 0:
        return {"fa_days": 0, "fa_events": 0, "fa_per_year": np.nan,
                "fa_per_year_upper": np.nan, "bg_alarm_fraction": np.nan}
    hit = bg[bg >= thr]
    ev = len(alarm_events(hit.index, bt["gap_days"]))
    return {"fa_days": int(len(hit)), "fa_events": ev,
            "fa_per_year": ev / n * YEAR,
            "fa_per_year_upper": poisson_upper(ev, bt["bound_alpha"]) / n * YEAR,
            "bg_alarm_fraction": len(hit) / n}


def select_threshold(train, bt):
    if bt["objective"] == "fixed":
        return float(bt["_reference"]), "آستانه از config؛ هیچ انتخابی روی داده انجام نشد"
    pos = train.loc[train.label == "pre_war", "value"].dropna()
    bg = train.loc[train.label == "background", "value"].dropna()
    if pos.empty or bg.empty:
        return None, "داده‌ی آموزش کافی نیست"
    if bt["threshold_grid"]:
        grid = np.unique(np.asarray(bt["threshold_grid"], dtype=float))
    else:
        grid = np.unique(np.round(np.quantile(train["value"].dropna(), np.linspace(0.50, 0.999, 200)), 4))
    budget = float(bt["max_alerts_per_year"]) * float(bt["budget_safety_factor"])
    cands = []
    for t in grid:
        s = _bg_stats(bg, t, bt)
        if not np.isfinite(s["bg_alarm_fraction"]) or s["bg_alarm_fraction"] > bt["max_bg_alarm_fraction"]:
            continue
        rec = float((pos >= t).mean())
        if bt["objective"] == "alarm_budget":
            rate = s["fa_per_year_upper"] if bt["budget_basis"] == "upper" else s["fa_per_year"]
            if not np.isfinite(rate) or rate > budget:
                continue
            key = rec
        else:
            key = rec - s["bg_alarm_fraction"]
        cands.append((key, -s["fa_per_year"], float(t)))
    if not cands:
        return None, "هیچ آستانه‌ای بودجه‌ی هشدار و سقف چرخه‌ی کاری را رعایت نکرد"
    return max(cands)[2], ""


def evaluate_at(df, thr, episodes, bt):
    bg = df.loc[df.label == "background", "value"].dropna()
    s = _bg_stats(bg, thr, bt)
    m = {"threshold": thr, "n_bg": int(len(bg)), **s,
         "days_per_fa_event": (len(bg) / s["fa_events"]) if s["fa_events"] else None,
         "duty_exceeded": bool(np.isfinite(s["bg_alarm_fraction"])
                               and s["bg_alarm_fraction"] > bt["max_bg_alarm_fraction"])}
    rows = []
    for e in episodes:
        st = pd.Timestamp(e["start"])
        w = df.loc[(df.label == "pre_war") & (df.episode == e["name"]), "value"]
        obs = w.dropna()
        hit = obs[obs >= thr]
        peak = float(obs.max()) if len(obs) else np.nan
        rows.append({
            "episode": e["name"], "n_days": int(len(w)), "n_obs": int(len(obs)),
            "coverage": float(len(obs) / len(w)) if len(w) else np.nan,
            "n_hit_days": int(len(hit)),
            "detected": (bool(len(hit)) if len(obs) else None),
            "detected_persistent": (bool(len(hit) >= bt["min_hit_days"]) if len(obs) else None),
            "day_recall": float((obs >= thr).mean()) if len(obs) else np.nan,
            "peak": peak, "margin": (peak - thr) if len(obs) else np.nan,
            "lead_first": int((st - hit.index.min()).days) if len(hit) else None,
        })
    return m, rows


def evaluate_extra_events(df, thr, extra_events, bt):
    rows = []
    for ev in extra_events or []:
        st = pd.Timestamp(ev.get("date") or ev.get("start")).normalize()
        w = df.loc[(df.index >= st - pd.Timedelta(days=bt["lead_days"])) & (df.index < st), "value"]
        obs = w.dropna()
        hit = obs[obs >= thr]
        peak = float(obs.max()) if len(obs) else np.nan
        rows.append({
            "name": ev["name"],
            "date": f"{st:%Y-%m-%d}",
            "verify": bool(ev.get("verify", False)),
            "n_days": int(len(w)),
            "n_obs": int(len(obs)),
            "n_hit_days": int(len(hit)),
            "detected": (bool(len(hit)) if len(obs) else None),
            "detected_persistent": (bool(len(hit) >= bt["min_hit_days"]) if len(obs) else None),
            "day_recall": float((obs >= thr).mean()) if len(obs) else np.nan,
            "peak": peak,
            "margin": (peak - thr) if len(obs) else np.nan,
            "lead_first": int((st - hit.index.min()).days) if len(hit) else None,
        })
    return rows


def suggest_controls(index, episodes, extra_events=None, min_gap=60, length=30, default_duration=14):
    idx = pd.DatetimeIndex(pd.to_datetime(index)).normalize().unique().sort_values()
    if len(idx) < length:
        return []

    blocked = pd.Series(False, index=idx)
    for ep in episodes or []:
        s = pd.Timestamp(ep["start"]).normalize()
        dur = int(ep.get("duration_days", default_duration))
        e = s + pd.Timedelta(days=max(dur - 1, 0))
        blocked |= (idx >= s - pd.Timedelta(days=min_gap)) & (idx <= e + pd.Timedelta(days=min_gap))
    for ev in extra_events or []:
        s = pd.Timestamp(ev.get("date") or ev.get("start")).normalize()
        blocked |= (idx >= s - pd.Timedelta(days=min_gap)) & (idx <= s + pd.Timedelta(days=min_gap))

    suggestions = []
    i = 0
    n = len(idx)
    while i + length <= n:
        if blocked.iloc[i]:
            i += 1
            continue
        window_idx = idx[i : i + length]
        if (window_idx[-1] - window_idx[0]).days == length - 1 and not blocked.iloc[i : i + length].any():
            mid = window_idx[length // 2]
            suggestions.append({
                "name": f"بازه‌ی آرام پیشنهادی ({window_idx[0]:%Y-%m-%d} تا {window_idx[-1]:%Y-%m-%d})",
                "date": f"{mid:%Y-%m-%d}",
                "start": f"{window_idx[0]:%Y-%m-%d}",
                "end": f"{window_idx[-1]:%Y-%m-%d}",
            })
            i += length
        else:
            i += 1
    return suggestions


def threshold_free_eval(df, episodes, window_days=7, exclude_days=45, n_placebo=1000, seed=0, default_duration=14):
    s = df["value"].astype(float).sort_index()
    idx = s.index

    non_war_day = pd.Series(True, index=idx)
    for ep in episodes:
        st = pd.Timestamp(ep["start"]).normalize()
        dur = int(ep.get("duration_days", default_duration))
        en = st + pd.Timedelta(days=max(dur - 1, 0))
        non_war_day &= (idx < st - pd.Timedelta(days=exclude_days)) | (idx > en + pd.Timedelta(days=exclude_days))

    roll_mean = s.rolling(window_days, min_periods=window_days).mean()
    roll_non_war = non_war_day.rolling(window_days, min_periods=window_days).min().fillna(0).astype(bool)
    bg_windows = roll_mean[roll_non_war].dropna().values

    ep_stats = []
    real_vals = []
    for ep in episodes:
        st = pd.Timestamp(ep["start"]).normalize()
        w = s.loc[(idx >= st - pd.Timedelta(days=window_days)) & (idx < st)].dropna()
        if len(w) == 0 or len(bg_windows) == 0:
            ep_stats.append({"episode": ep["name"], "mean_7d": np.nan, "percentile": np.nan})
            continue
        m_val = float(w.mean())
        real_vals.append(m_val)
        pct = float(100.0 * ((bg_windows < m_val).sum() + 0.5 * (bg_windows == m_val).sum()) / len(bg_windows))
        ep_stats.append({"episode": ep["name"], "mean_7d": m_val, "percentile": pct})

    real_stat = float(np.mean(real_vals)) if real_vals else float("nan")
    p_val = float("nan")
    if np.isfinite(real_stat) and len(bg_windows) > 0 and len(real_vals) > 0:
        rng = np.random.default_rng(int(seed))
        draws = rng.choice(bg_windows, size=(int(n_placebo), len(real_vals)), replace=True)
        placebo_stats = draws.mean(axis=1)
        p_val = float((placebo_stats >= real_stat).mean())

    return {
        "window_days": int(window_days),
        "n_bg_windows": int(len(bg_windows)),
        "episode_stats": ep_stats,
        "real_stat": real_stat,
        "placebo_n": int(n_placebo),
        "placebo_seed": int(seed),
        "p_value": p_val,
    }


def control_rows(df, thr, bt):
    out = []
    for c in bt["negative_controls"]:
        d = pd.Timestamp(c["date"])
        w = df.loc[(df.label == "escalation") & (df.episode == c["name"]), "value"]
        if w.empty:
            out.append({"control": c["name"], "in_range": False})
            continue

        def part(x):
            o = x.dropna()
            h = o[o >= thr]
            return {"n_obs": int(len(o)), "n_hit": int(len(h)),
                    "events": len(alarm_events(h.index, bt["gap_days"])),
                    "peak": float(o.max()) if len(o) else np.nan}

        a, b = part(w[w.index < d]), part(w[w.index >= d])
        out.append({"control": c["name"], "in_range": True, "date": c["date"], "pre": a, "post": b,
                    "fired": bool(a["n_hit"] + b["n_hit"] > 0), "fired_pre": bool(a["n_hit"] > 0)})
    return out


def run_backtest(scores, cfg, repo_dir=None, mode="UNKNOWN"):
    config_check.assert_valid_config(cfg, check_csv_exists=False, require_streams=False)
    bt = {**DEFAULTS, **cfg.get("backtest", {})}
    notes = []
    col = bt["column"]
    if col not in scores.columns:
        raise KeyError(f"ستون {col} در scores.csv نیست. ستون‌ها: {list(scores.columns)}")
    df = pd.DataFrame({"value": scores[col].astype(float)}).join(build_labels(scores.index, cfg, bt))
    eps = sorted(cfg["episodes"], key=lambda e: pd.Timestamp(e["start"]))

    ref = bt["reference_threshold"]
    if ref is None:
        ref = float(cfg.get("score", {}).get("center", 2.0))
    bt["_reference"] = float(ref)

    is_prereg, prereg_reason = provenance.check_tag_preregistered(
        bt.get("reference_tag"), eps, repo_dir=repo_dir
    )
    bt["reference_is_preregistered"] = bool(is_prereg)
    notes.append(f"وضعیت پیش‌ثبت از روی تگ git محاسبه شد (مقدار دستی نادیده گرفته شد): {prereg_reason}.")

    for e in eps:
        if "duration_days" not in e:
            notes.append(f"«{e['name']}» duration_days ندارد؛ {bt['default_duration_days']} فرض شد.")
    for c in bt["negative_controls"]:
        if not (df.index.min() <= pd.Timestamp(c["date"]) <= df.index.max()):
            notes.append(f"کنترل منفی «{c['name']}» خارج از محدوده‌ی داده است و اثری ندارد.")

    fixed = bt["objective"] == "fixed"
    folds = []
    for i, held in enumerate(eps):
        train_eps = eps[:i] if bt["scheme"] == "walk_forward" else [e for j, e in enumerate(eps) if j != i]
        names = {e["name"] for e in train_eps}
        cutoff = pd.Timestamp(held["start"]) - pd.Timedelta(days=bt["lead_days"])
        tr_mask = ((df.label == "pre_war") & (df.episode.isin(names))) | df.label.isin(["background", "escalation"])
        if bt["scheme"] == "walk_forward":
            tr_mask &= df.index < cutoff
        train = df[tr_mask]
        thr, why = select_threshold(train, bt)
        fo = {"held": held["name"], "scheme": bt["scheme"], "objective": bt["objective"],
              "train_episodes": sorted(names),
              "train_max_date": str(train.index.max().date()) if len(train) else None,
              "lookahead": bool(not fixed and bt["scheme"] == "loeo"
                                and any(pd.Timestamp(e["start"]) > cutoff for e in train_eps)),
              "fa_in_sample": bool(not fixed and bt["scheme"] == "loeo"),
              "threshold": thr, "note": why}
        if thr is not None:
            m, rows = evaluate_at(df[df.index >= cutoff], thr, [held], bt)
            fo.update(m)
            fo["episode_rows"] = rows
        folds.append(fo)

    m_ref, rows_ref = evaluate_at(df, float(ref), eps, bt)
    extra_rows = evaluate_extra_events(df, float(ref), cfg.get("extra_events") or [], bt)
    tf_eval = threshold_free_eval(
        df,
        eps,
        window_days=int(bt["lead_days"]),
        exclude_days=45,
        n_placebo=int(bt.get("placebo_n", 1000)),
        seed=int(bt.get("placebo_seed", 0)),
        default_duration=int(bt["default_duration_days"]),
    )
    suggested = suggest_controls(
        df.index,
        eps,
        cfg.get("extra_events") or [],
        min_gap=60,
        length=30,
        default_duration=int(bt["default_duration_days"]),
    )

    grp_cols = [c for c in scores.columns if c.startswith("grp_")]
    ll_df = None
    if grp_cols:
        grp_thr = float(cfg.get("breadth", {}).get("group_threshold", 1.5))
        ll_df = lead_lag.first_crossing(
            scores[grp_cols],
            eps,
            threshold=grp_thr,
            lookback_days=int(bt.get("lead_lag_lookback_days", 60)),
            exclude_days=45,
            default_duration=int(bt["default_duration_days"]),
        )

    return {
        "mode": mode,
        "bt": bt,
        "df": df,
        "folds": folds,
        "n_episodes": len(eps),
        "notes": notes,
        "n_evaluable": sum(f["threshold"] is not None and f["episode_rows"][0]["n_obs"] > 0 for f in folds),
        "reference": {
            "threshold": float(ref),
            "fa_in_sample": False,
            "is_preregistered": bool(is_prereg),
            "preregister_reason": prereg_reason,
            **m_ref,
            "episode_rows": rows_ref,
            "controls": control_rows(df, float(ref), bt),
        },
        "extra_event_rows": extra_rows,
        "threshold_free": tf_eval,
        "suggested_controls": suggested,
        "lead_lag": ll_df,
    }


def _fa_line(m, bt, suppress=False):
    if suppress:
        return "هشدار کاذب: in-sample (پس‌زمینه در آموزش هم بوده) — گزارش نشد"
    n, e = m["n_bg"], m["fa_events"]
    if not n:
        return "هشدار کاذب: روز پس‌زمینه‌ای وجود ندارد"
    if e == 0:
        return (f"هشدار کاذب: ۰ رویداد در {n} روز (کران پایین: هر ≥{n} روز؛ "
                f"کران بالای {1-bt['bound_alpha']:.0%}: ≤{m['fa_per_year_upper']:.1f}/سال)")
    tail = (f"≈{m['fa_per_year']:.1f}/سال (هر {m['days_per_fa_event']:.0f} روز)"
            if e >= bt["min_events_for_rate"]
            else f"شمار کم است، نرخ سالانه گزارش نمی‌شود (کران بالا ≤{m['fa_per_year_upper']:.1f}/سال)")
    return (f"هشدار کاذب: {e} رویداد در {n} روز | {tail} | {m['fa_days']} روز درگیر "
            f"| چرخه‌ی کاری {m['bg_alarm_fraction']:.1%}"
            + ("  ⚠ از سقف عبور کرد" if m.get("duty_exceeded") else ""))


def _det(d):
    return {True: "بله", False: "خیر", None: "بدون داده"}[d]


def _ep_line(x, bt, ind="   "):
    f = lambda v: "—" if v is None or (isinstance(v, float) and not np.isfinite(v)) else f"{v:.2f}"
    return (f"{ind}{x['episode']}: عبور≥۱روز {_det(x['detected'])} | "
            f"پایدار(≥{bt['min_hit_days']}روز) {_det(x['detected_persistent'])} | "
            f"{x['n_hit_days']}/{x['n_obs']} روز (recall {f(x['day_recall'])}) | "
            f"اوج {f(x['peak'])} | حاشیه {f(x['margin'])} | اولین عبور {x['lead_first']} روز قبل")


def render(res):
    bt, df = res["bt"], res["df"]
    n_ep = res["n_episodes"]
    descriptive_note = f"با {n_ep} رویداد این نتیجه توصیفی است و اثبات توان پیش‌بینی نیست"

    mode = res.get("mode", "UNKNOWN")
    L = ["ارزیابی توصیفی شاخص تنش", "=" * 60,
         f"MODE: {mode}" + {"REAL_DATA": "", "SYNTHETIC_TEST": "  ← داده‌ی ساختگی؛ هیچ عددی واقعی نیست"}.get(
             mode, "  ← منشأ داده معلوم نیست (output/run_meta.json نیست)؛ واقعی فرض نکن"),
         f"ستون: {bt['column']}   بازه: {df.index.min():%Y-%m-%d} تا {df.index.max():%Y-%m-%d}", "",
         f"⚠ تعداد رویداد مستقل = {n_ep}. روزهای مثبت پشت‌سرهم نمونه‌ی مستقل نیستند.",
         f"⚠ اپیزودهای ارزیابی‌پذیر در این طرح: {res['n_evaluable']} از {n_ep}.", "",
         "ترکیب روزها: " + "  ".join(f"{k}:{v}" for k, v in df.label.value_counts().items()),
         f"روزهای بدون مقدار: {int(df.value.isna().sum())}",
         f"تعریف هشدار: روزهای پیاپی با فاصله‌ی ≤ {bt['gap_days']} روز = یک رویداد.",
         f"روش انتخاب آستانه: {bt['objective']}", ""]

    r = res["reference"]
    tag = (f"محاسبه‌شده از تگ: از پیش ثبت‌شده ({r['preregister_reason']})"
           if r["is_preregistered"]
           else f"محاسبه‌شده از تگ: از پیش ثبت‌شده نیست ({r['preregister_reason']})")
    L.append(f"۱) آستانه‌ی مرجع = {r['threshold']:g} — {tag}")
    L.append("   " + _fa_line(r, bt))
    for x in r["episode_rows"]:
        L.append(_ep_line(x, bt))
    L.append(f"   ({descriptive_note})")
    fired = [c for c in r["controls"] if c.get("in_range") and c["fired"]]
    usable = [c for c in r["controls"] if c.get("in_range")]
    L.append(f"   کنترل‌های منفی: {len(fired)} از {len(usable)} کنترل قابل‌استفاده حداقل یک رویداد هشدار داشتند.")
    for c in r["controls"]:
        if not c.get("in_range"):
            L.append(f"     {c['control']}: خارج از بازه‌ی داده")
            continue
        a, b = c["pre"], c["post"]
        L.append(f"     {c['control']} ({c['date']}): پیش {a['events']} رویداد/{a['n_hit']} روز از {a['n_obs']} | "
                 f"پس {b['events']} رویداد/{b['n_hit']} روز از {b['n_obs']} | شلیک پیش از موعد: {_det(c['fired_pre'])}")
    L.append("")

    tf = res.get("threshold_free") or {}
    if tf:
        L.append(f"۲) ارزیابی بدون آستانه (پنجره‌ی {tf['window_days']} روز قبل از شروع جنگ)")
        for es in tf.get("episode_stats", []):
            m_s = f"{es['mean_7d']:.2f}" if np.isfinite(es["mean_7d"]) else "—"
            p_s = f"{es['percentile']:.1f}٪" if np.isfinite(es["percentile"]) else "—"
            L.append(f"   {es['episode']}: میانگین ۷روزه = {m_s} | رتبه‌ی صدکی در پنجره‌های غیرجنگی = {p_s}")
        pv = tf.get("p_value", np.nan)
        pv_s = f"{pv:.4f}" if np.isfinite(pv) else "—"
        L.append(f"   آزمون placebo (n={tf['placebo_n']}، seed={tf['placebo_seed']}): p = {pv_s}")
        L.append(f"   ⚠ {descriptive_note}.")
        L.append("")

    ll_df = res.get("lead_lag")
    if ll_df is not None and not ll_df.empty:
        L.append("۳) جدول زمان‌بندی گروه‌ها (کدام گروه زودتر بالا می‌رود — output/lead_lag.csv)")
        for _, row in ll_df.iterrows():
            dist_s = f"{int(row['فاصله'])} روز قبل" if pd.notna(row["فاصله"]) else "—"
            base_s = f"{row['نرخ پایه']:.1f}٪" if pd.notna(row["نرخ پایه"]) else "—"
            L.append(f"   {row['جنگ']} | {row['گروه']:<16} | عبور: {row['روز عبور']:<10} | فاصله: {dist_s:<11} | نرخ پایه: {base_s}")
        L.append(f"   ⚠ {descriptive_note}.")
        L.append("")

    extra_rows = res.get("extra_event_rows") or []
    if extra_rows:
        L.append("۴) ارزیابی بیرون‌نمونه‌ی رویدادهای اضافه (extra_events — خارج از انتخاب آستانه)")
        for ev in extra_rows:
            v_mark = " [تاریخ تأییدنشده]" if ev.get("verify") else ""
            f_num = lambda v: "—" if v is None or (isinstance(v, float) and not np.isfinite(v)) else f"{v:.2f}"
            L.append(
                f"   {ev['name']} ({ev['date']}){v_mark}: عبور≥۱روز {_det(ev['detected'])} | "
                f"{ev['n_hit_days']}/{ev['n_obs']} روز | اوج {f_num(ev['peak'])} | اولین عبور {ev['lead_first']} روز قبل"
            )
        L.append(f"   ⚠ {descriptive_note}.")
        L.append("")

    sug = res.get("suggested_controls") or []
    if sug:
        L.append("۵) بازه‌های آرام پیشنهادی برای backtest.negative_controls (خودکار در config نوشته نمی‌شوند):")
        for sc in sug[:8]:
            L.append(f"   • {sc['name']} -> {{\"name\": \"{sc['name']}\", \"date\": \"{sc['date']}\"}}")
        L.append("")

    L.append(f"۶) ارزیابی per-fold — طرح: {bt['scheme']}")
    if bt["objective"] == "fixed":
        L.append("   آستانه از config است؛ انتخابی روی داده نیست ⇒ هر دو اپیزود ارزیابی می‌شوند و نشتی انتخاب وجود ندارد.")
        L.append("   پس‌زمینه‌ی foldها هم‌پوشان است؛ اعدادشان مستقل نیستند.")
    elif bt["scheme"] == "loeo":
        L.append("   ⚠ LOEO: آموزش از آینده + نرخ هشدار کاذب in-sample (پیش‌فرض گزارش نمی‌شود).")
    else:
        L.append("   walk_forward: برای جنگ اول آموزش گذشته‌ای نیست ⇒ با انتخاب آستانه، ارزیابی‌پذیر نیست.")
    thrs = []
    for fo in res["folds"]:
        L.append(f"   نگه‌داشته‌شده: {fo['held']}")
        if fo["threshold"] is None:
            L.append(f"      رد شد: {fo['note']}")
            continue
        thrs.append(fo["threshold"])
        L.append(f"      آستانه: {fo['threshold']:g}  ({fo['note']})")
        L.append("      " + _fa_line(fo, bt, suppress=fo["fa_in_sample"] and not bt["report_loeo_fa"]))
        for x in fo["episode_rows"]:
            L.append(_ep_line(x, bt, ind="      "))
    if len(thrs) > 1 and bt["objective"] != "fixed":
        L.append(f"   ناپایداری آستانه بین foldها: {max(thrs) - min(thrs):.2f}")
    L += ["", "این گزارش چه چیزی نمی‌گوید:",
          "  • احتمال جنگ نمی‌دهد؛ با ۲ رویداد بازه‌ی اطمینان بی‌معنا پهن است.",
          "  • «پس‌زمینه» یعنی جنگ نبود، نه آرام بود؛ بخشی از هشدارها ممکن است تنش واقعی باشند.",
          "  • پوشش صفر یعنی ارزیابی نشده، نه رد شده.",
          "  • کران بالای پواسون استقلال رویدادها را فرض می‌کند و خوش‌بین است.",
          "  • نرخ سالانه از روزهای مشاهده‌شده مقیاس شده، نه از تقویم."]
    L += ["  - " + n for n in res["notes"]]
    return "\n".join(L)


def _synthetic(cfg, bt, seed=0, ramp=True):
    idx = pd.date_range("2025-01-01", "2026-12-31", freq="D")
    lab = build_labels(idx, cfg, bt)
    rng = np.random.default_rng(seed)
    v = np.zeros(len(idx))
    e = rng.normal(0, 1, len(idx))
    for i in range(1, len(idx)):
        v[i] = 0.85 * v[i - 1] + e[i]
    v = 0.5 + 0.3 * v
    if ramp:
        for ep in cfg["episodes"]:
            s = pd.Timestamp(ep["start"])
            for k in range(1, 21):
                v[(idx == (s - pd.Timedelta(days=k)))] += 1.8 * (1 - k / 21.0)
    df = pd.DataFrame({bt["column"]: v}, index=idx)
    df.index.name = "date"
    return df, lab


def _cfg():
    return {"episodes": [{"name": "w1", "start": "2025-06-13", "duration_days": 12},
                         {"name": "w2", "start": "2026-02-28", "duration_days": 40}],
            "score": {"center": 2.0},
            "backtest": {"negative_controls": [{"name": "c1", "date": "2025-10-01"}]}}


def selftest():
    cfg = _cfg()
    bt = {**DEFAULTS, **cfg["backtest"]}
    col = bt["column"]
    idx = pd.date_range("2025-01-01", "2026-12-31", freq="D")
    lab = build_labels(idx, cfg, bt)
    assert (lab.label == "pre_war").sum() == 2 * bt["lead_days"]
    assert (lab.label == "war").sum() == 52
    rng = np.random.default_rng(0)
    frame = lambda v: pd.DataFrame({col: pd.Series(v, index=idx, dtype=float)})
    base = rng.normal(0, 0.1, len(idx))
    base[lab.label.values == "pre_war"] = 5.0
    sel = {**bt, "objective": "alarm_budget", "budget_basis": "point", "scheme": "walk_forward"}

    r = run_backtest(frame(base), {**cfg, "backtest": sel})
    fo = r["folds"][1]
    assert fo["threshold"] is not None and fo["fa_events"] == 0
    assert fo["days_per_fa_event"] is None and fo["fa_in_sample"] is False
    assert r["folds"][0]["threshold"] is None
    assert pd.Timestamp(fo["train_max_date"]) < pd.Timestamp("2026-02-21")

    runs = [d for k in range(12) for d in pd.date_range(pd.Timestamp("2025-01-01") + pd.Timedelta(days=25 * k), periods=5)]
    assert len(alarm_events(runs, 2)) == 12 and len(alarm_events(runs, 30)) == 1
    v = base.copy()
    bgpos = np.where(lab.label.values == "background")[0]
    for k in range(12):
        v[bgpos[k * 10:k * 10 + 5]] = 9.0
    rr = run_backtest(frame(v), cfg)["reference"]
    assert rr["fa_days"] == 60 and rr["fa_events"] == 12

    for const in (1.0, 0.0):
        rc = run_backtest(frame(np.full(len(idx), const)), {**cfg, "backtest": sel})
        assert all(x["threshold"] is None for x in rc["folds"])

    v = base.copy()
    v[((lab.label == "pre_war") & (lab.episode == "w2")).values] = np.nan
    row = [x for x in run_backtest(frame(v), cfg)["reference"]["episode_rows"] if x["episode"] == "w2"][0]
    assert row["detected"] is None and row["n_obs"] == 0

    rl = run_backtest(frame(base), {**cfg, "backtest": {**sel, "scheme": "loeo"}})
    assert rl["folds"][0]["lookahead"] and all(x["fa_in_sample"] for x in rl["folds"])
    assert "in-sample" in render(rl)

    rg = run_backtest(frame(base), {**cfg, "backtest": {**sel, "threshold_grid": [5.0, 0.18, 2.0, 0.5]}})
    assert rg["folds"][1]["fa_events"] == 0

    rf = run_backtest(frame(base), {**cfg, "backtest": {**bt, "scheme": "loeo"}})
    assert rf["n_evaluable"] == 2
    assert not any(x["fa_in_sample"] or x["lookahead"] for x in rf["folds"])

    v = rng.normal(0, 0.1, len(idx))
    m = ((lab.label == "pre_war") & (lab.episode == "w2")).values
    v[m] = 0.0
    v[np.where(m)[0][0]] = 5.0
    row = [x for x in run_backtest(frame(v), cfg)["reference"]["episode_rows"] if x["episode"] == "w2"][0]
    assert row["detected"] is True and row["detected_persistent"] is False and row["n_hit_days"] == 1

    v = base.copy()
    v[(idx == pd.Timestamp("2025-09-25"))] = 9.0
    c = run_backtest(frame(v), cfg)["reference"]["controls"][0]
    assert c["in_range"] and c["fired"] and c["fired_pre"] and c["pre"]["events"] == 1

    assert abs(poisson_upper(0, 0.05) - 3.0) < 0.1

    df_spike, _ = _synthetic(cfg, bt, seed=0, ramp=True)
    df_flat, _ = _synthetic(cfg, bt, seed=0, ramp=False)
    res_spike = run_backtest(df_spike, cfg)
    res_flat = run_backtest(df_flat, cfg)
    assert res_spike["threshold_free"]["p_value"] < 0.05
    assert res_flat["threshold_free"]["p_value"] > 0.20
    assert "توصیفی است و اثبات توان پیش‌بینی نیست" in render(res_spike)

    cfg_extra = {
        **cfg,
        "extra_events": [{"name": "ev2024", "date": "2024-04-13", "verify": True}],
        "backtest": {**sel},
    }
    idx_ext = pd.date_range("2024-01-01", "2026-12-31", freq="D")
    v_ext = pd.Series(rng.normal(0, 0.1, len(idx_ext)), index=idx_ext)
    v_ext.loc[pd.date_range("2025-06-06", "2025-06-12")] = 5.0
    v_ext.loc[pd.date_range("2026-02-21", "2026-02-27")] = 5.0
    v_ext.loc[pd.date_range("2024-04-06", "2024-04-12")] = 99.0
    r_no_ext = run_backtest(pd.DataFrame({col: v_ext}), {**cfg, "backtest": {**sel}})
    r_with_ext = run_backtest(pd.DataFrame({col: v_ext}), cfg_extra)
    assert r_no_ext["folds"][1]["threshold"] == r_with_ext["folds"][1]["threshold"]
    assert "تاریخ تأییدنشده" in render(r_with_ext)

    sugs = suggest_controls(idx_ext, cfg["episodes"], cfg_extra["extra_events"], min_gap=60, length=30)
    assert len(sugs) > 0
    for sc_item in sugs:
        d_mid = pd.Timestamp(sc_item["date"])
        assert abs((d_mid - pd.Timestamp("2025-06-13")).days) >= 60

    print("selftest: هر ۱۳ گروه تست پاس شد.")


def smoke():
    import subprocess
    import tempfile
    cfg = _cfg()
    bt = {**DEFAULTS, **cfg["backtest"]}
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / "output").mkdir()
        cfgp, sp = td / "config.json", td / "output" / "scores.csv"
        cfgp.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        df_syn, _ = _synthetic(cfg, bt)
        df_syn["grp_logistics"] = 0.5
        df_syn.to_csv(sp, index_label="date")
        r = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(cfgp), str(sp)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        assert r.returncode == 0, f"CLI شکست:\n{r.stderr}"
        for name in ("backtest.txt", "backtest_folds.csv", "backtest_episodes.csv", "backtest.json", "lead_lag.csv"):
            assert (td / "output" / name).exists(), f"{name} ساخته نشد"
        assert "ارزیابی توصیفی" in (td / "output" / "backtest.txt").read_text(encoding="utf-8")
    print("smoke: مسیر CLI سالم است.")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if "--selftest" in sys.argv:
        selftest()
        return
    if "--smoke" in sys.argv:
        smoke()
        return
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    cfg = json.loads(Path(args[0] if args else BASE / "config.json").read_text(encoding="utf-8"))
    sp = Path(args[1] if len(args) > 1 else BASE / "output" / "scores.csv")
    scores = pd.read_csv(sp, parse_dates=["date"], index_col="date").sort_index()
    meta = sp.parent / "run_meta.json"
    try:
        mode = json.loads(meta.read_text(encoding="utf-8")).get("mode", "UNKNOWN")
    except Exception:  # noqa: BLE001
        mode = "UNKNOWN"
    res = run_backtest(scores, cfg, mode=mode)
    out = sp.parent
    out.mkdir(parents=True, exist_ok=True)
    report = render(res)
    (out / "backtest.txt").write_text(report, encoding="utf-8")
    pd.DataFrame([{k: v for k, v in f.items() if k != "episode_rows"} for f in res["folds"]]).to_csv(
        out / "backtest_folds.csv", index=False)
    pd.DataFrame(res["reference"]["episode_rows"]).to_csv(out / "backtest_episodes.csv", index=False)
    if res["lead_lag"] is not None:
        res["lead_lag"].assign(mode=mode).to_csv(out / "lead_lag.csv", index=False, encoding="utf-8-sig")
    (out / "backtest.json").write_text(json.dumps(
        {
            "mode": mode,
            "n_episodes": res["n_episodes"],
            "n_evaluable": res["n_evaluable"],
            "bt": res["bt"],
            "notes": res["notes"],
            "controls": res["reference"]["controls"],
            "extra_events": res["extra_event_rows"],
            "threshold_free": res["threshold_free"],
            "suggested_controls": res["suggested_controls"],
        },
        ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
