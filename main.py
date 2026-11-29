"""اجرای شاخص تنش: python main.py"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import collectors
import config_check
import features
import provenance
import scoring
import target

BASE = Path(__file__).parent


def load_config(path=None):
    path = Path(path) if path else BASE / "config.json"
    return json.loads(path.read_text(encoding="utf-8"))


def fmt(x):
    return "—" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:.2f}"


def fmt_int(x):
    return "—" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:.0f}"


def _event_start(ev):
    return pd.Timestamp(ev.get("start") or ev.get("date")).normalize()


def run(cfg, fetcher=collectors.fetch_stream, today=None, outdir=None, logdir=None):
    today = pd.Timestamp(today).normalize() if today is not None else pd.Timestamp.today().normalize()
    out = Path(outdir) if outdir else BASE / "output"
    out.mkdir(exist_ok=True)
    logs_path = Path(logdir) if logdir else BASE / "logs"

    cfg_warnings = config_check.assert_valid_config(
        cfg,
        base_dir=BASE,
        check_csv_exists=(fetcher is collectors.fetch_stream),
        skip_auto_logger_csvs=True,
    )

    all_events = list(cfg["episodes"]) + list(cfg.get("extra_events") or [])
    first = min(_event_start(e) for e in all_events)
    extra_dates = [_event_start(e) for e in (cfg.get("extra_events") or [])]

    long_days = int(cfg.get("baseline_long_days", 365))
    min_long = int(cfg.get("min_baseline_long_days", 120))
    start = first - pd.Timedelta(days=max(cfg["baseline_days"], long_days) + max(cfg["lead_days"]) + 15)

    health_cfg = cfg.get("health") or {}
    stale_limit = int(health_cfg.get("stale_days", 3))
    min_cov = float(health_cfg.get("min_coverage", 0.5))

    cache_cfg = cfg.get("cache") or {}
    use_cache = bool(cache_cfg.get("enabled", True)) and (fetcher is collectors.fetch_stream)
    cache_dir = (BASE / "data" / "cache") if use_cache else None
    refresh_days = int(cache_cfg.get("refresh_days", 7))

    calm_controls = (cfg.get("backtest") or {}).get("negative_controls") or []
    bt_cfg = cfg.get("backtest") or {}

    zs, z_peace, raws, weights, has_hist, groups, warnings = {}, {}, {}, {}, {}, {}, list(cfg_warnings)
    health_rows = []

    for st in cfg["streams"]:
        if not st.get("enabled", True):
            continue
        st_run = dict(st)
        is_hist = bool(st_run.get("history", True))
        grp = st_run.get("group", st_run["name"])
        try:
            s = collectors.fetch_with_cache(
                st_run, start, today, fetcher=fetcher, cache_dir=cache_dir, refresh_days=refresh_days
            )
            s = s.copy()
            s.index = pd.DatetimeIndex(s.index).normalize()
            s.to_csv(out / f"raw_{st_run['name']}.csv", header=["value"], index_label="date")
            zs[st_run["name"]] = features.directed_z(s, st_run, cfg["baseline_days"], cfg["min_baseline_days"])
            z_peace[st_run["name"]] = scoring.peacetime_directed_z(
                s,
                st_run,
                calm_controls,
                lead_days=int(bt_cfg.get("control_lead_days", 7)),
                aftermath_days=int(bt_cfg.get("control_aftermath_days", 14)),
            )
            raws[st_run["name"]] = (s, st_run)
            weights[st_run["name"]] = st_run.get("weight", 1.0)
            has_hist[st_run["name"]] = is_hist
            groups[st_run["name"]] = grp

            valid_s = s.dropna()
            n_obs = int(len(valid_s))
            last_dt = valid_s.index.max() if n_obs > 0 else None
            stale_days = int((today - last_dt).days) if last_dt is not None else None
            is_stale = bool(stale_days is not None and stale_days > stale_limit)
            if is_stale:
                warnings.append(
                    f"⚠️ منبع {st_run['name']} کهنه است (آخرین داده: {last_dt:%Y-%m-%d}، {stale_days} روز تأخیر)"
                )
            if is_hist and extra_dates and n_obs > 0 and valid_s.index.min() > min(extra_dates):
                warnings.append(
                    f"منبع دارای سابقه‌ی {st_run['name']} داده‌ی دوره‌ی extra_events را ندارد "
                    f"(شروع داده: {valid_s.index.min():%Y-%m-%d})."
                )
            health_rows.append({
                "name": st_run["name"],
                "group": grp,
                "history": is_hist,
                "status": "ok",
                "last_date": f"{last_dt:%Y-%m-%d}" if last_dt is not None else None,
                "stale_days": stale_days,
                "n_obs": n_obs,
                "stale": is_stale,
                "reason": "",
            })
        except Exception as e:  # noqa: BLE001
            warnings.append(f"منبع {st_run['name']} رد شد: {e}")
            health_rows.append({
                "name": st_run["name"],
                "group": grp,
                "history": is_hist,
                "status": "rejected",
                "last_date": None,
                "stale_days": None,
                "n_obs": 0,
                "stale": False,
                "reason": str(e),
            })

    adsb_q = logs_path / "adsb_quality.csv"
    if adsb_q.exists():
        try:
            qdf = pd.read_csv(adsb_q)
            if "flag" in qdf.columns and "date" in qdf.columns:
                bad_days = qdf.loc[qdf["flag"].fillna("").str.contains("خاموشی گیرنده"), "date"].astype(str).tolist()
                if bad_days:
                    warnings.append(
                        f"هشدار QC ADS-B — روزهای مشکوک به خاموشی گیرنده (NaN شدند): {', '.join(bad_days)}"
                    )
        except Exception:  # noqa: BLE001
            pass

    if not zs:
        raise RuntimeError("هیچ منبعی داده نداد. اینترنت و config.json را بررسی کن.")

    Z = pd.DataFrame(zs).sort_index()
    Zp = pd.DataFrame(z_peace).reindex(Z.index)
    hist_cols = [c for c in Z.columns if has_hist[c]]
    if not hist_cols:
        raise RuntimeError("هیچ منبع دارای سابقه‌ای در دسترس نیست؛ مقایسه با جنگ‌های قبلی ممکن نیست.")

    comp_hist = scoring.composite(Z[hist_cols], weights)
    comp_all = scoring.composite(Z, weights)
    comp_peace = scoring.composite(Zp, weights)
    sc = cfg["score"]
    table = pd.DataFrame({
        "composite_hist": comp_hist,
        "score_hist": scoring.to_score(comp_hist, sc["center"], sc["steepness"]),
        "composite_all": comp_all,
        "score_all": scoring.to_score(comp_all, sc["center"], sc["steepness"]),
        "composite_peacetime": comp_peace,
        "score_peacetime": scoring.to_score(comp_peace, sc["center"], sc["steepness"]),
    })

    thr = cfg.get("breadth", {}).get("group_threshold", 1.5)
    G_all = scoring.group_composites(Z, weights, groups)
    G_hist = scoring.group_composites(Z[hist_cols], weights, groups)
    b_all, b_hist = scoring.breadth(G_all, thr), scoring.breadth(G_hist, thr)
    b_casc = scoring.cascade_breadth(G_all, thr, window=3)
    table["breadth_hist"], table["breadth_all"], table["breadth_cascade_3d"] = b_hist, b_all, b_casc
    for g in G_all.columns:
        table[f"grp_{g}"] = G_all[g]

    cov_all, cov_hist = scoring.coverage(Z, weights), scoring.coverage(Z[hist_cols], weights)
    table["coverage_hist"], table["coverage_all"] = cov_hist, cov_all
    pc = cfg.get("percentile", {})
    pw, pm = int(pc.get("window", 365)), int(pc.get("min_obs", 90))
    table["pct_hist"] = scoring.percentile_rank(comp_hist, pw, pm)
    table["pct_all"] = scoring.percentile_rank(comp_all, pw, pm)

    gw, top_k = cfg.get("group_weights", {}), int(sc.get("top_k", 3))
    c_gmean, c_gtop = scoring.group_level(G_all, gw), scoring.group_level(G_all, gw, top_k=top_k)
    table["composite_group_mean"], table["composite_group_topk"] = c_gmean, c_gtop
    table["score_group_mean"] = scoring.to_score(c_gmean, sc["center"], sc["steepness"])
    table["score_group_topk"] = scoring.to_score(c_gtop, sc["center"], sc["steepness"])

    # کالیبراسیون امتیازهای گروهی در برابر توزیع پس‌زمینه‌ی غیرجنگی
    gm_c, gm_s = scoring.calibrate_group_params(c_gmean, comp_all, cfg["episodes"], sc["center"], sc["steepness"])
    gt_c, gt_s = scoring.calibrate_group_params(c_gtop, comp_all, cfg["episodes"], sc["center"], sc["steepness"])
    table["score_group_mean_cal"] = scoring.to_score(c_gmean, gm_c, gm_s)
    table["score_group_topk_cal"] = scoring.to_score(c_gtop, gt_c, gt_s)

    Zl = pd.DataFrame({c: features.directed_z(raws[c][0], raws[c][1], long_days, min_long) for c in hist_cols})
    Zl = Zl.reindex(Z.index)
    comp_hist_long = scoring.composite(Zl, weights)
    table["composite_hist_long"] = comp_hist_long
    table["accel_3d"] = comp_hist - comp_hist.shift(3)
    table.to_csv(out / "scores.csv", index_label="date")

    last_day = comp_all.dropna().index[-1]
    last_hist_day = comp_hist.dropna().index[-1]

    cov_valid = cov_all.dropna()
    cov_ok = cov_valid[cov_valid >= min_cov]
    reference_day = cov_ok.index[-1] if len(cov_ok) else last_day

    today_hist = float(comp_hist[last_hist_day])
    score_hist = float(table.loc[last_hist_day, "score_hist"])
    score_all = float(table.loc[last_day, "score_all"])
    score_ref = float(table.loc[reference_day, "score_all"])
    cov_ref = float(cov_all[reference_day])
    score_peace_last = table.loc[last_day, "score_peacetime"]
    episodes = scoring.episode_table(comp_hist, cfg["episodes"], cfg["lead_days"])

    low_thr = float(cfg.get("coverage", {}).get("low_threshold", 0.6))
    cov_all_last, cov_hist_last = float(cov_all[last_day]), float(cov_hist[last_hist_day])
    low_all, low_hist = cov_all_last < low_thr, cov_hist_last < low_thr
    pct_all_last, pct_hist_last = table.loc[last_day, "pct_all"], table.loc[last_hist_day, "pct_hist"]
    rb = cfg.get("robustness", {})
    band = scoring.robustness_band(
        Z, weights, groups, last_day, sc["center"], sc["steepness"],
        n=int(rb.get("n", 200)), spread=float(rb.get("spread", 0.5)),
        seed=int(rb.get("seed", 0)), drop_threshold=float(rb.get("drop_threshold", 20.0)))
    long_now = comp_hist_long.get(last_hist_day, np.nan)
    if pd.isna(long_now) or pd.isna(today_hist):
        long_state = "خط پایه‌ی بلند در دسترس نیست"
    else:
        a, b = today_hist >= thr, long_now >= thr
        long_state = ("بالا نسبت به هر دو خط پایه" if a and b else
                      "فقط نسبت به ۶۰ روز بالا (نسبت به سال عادی)" if a else
                      "فقط نسبت به سال بالا" if b else "پایین نسبت به هر دو خط پایه")
    accel_now = table.loc[last_hist_day, "accel_3d"]
    prov = provenance.provenance(cfg)
    data_mode = "REAL_DATA" if fetcher is collectors.fetch_stream else "SYNTHETIC_TEST"
    tcfg = cfg.get("target") or {}
    conflict = target.active_conflict(
        target.load_dates(BASE / tcfg.get("file", target.DEFAULT_PATH)), today,
        int(tcfg.get("conflict_calm_days", 14)))

    L = []
    L.append(f"شاخص تنش ایران–آمریکا–اسرائیل — گزارش {today:%Y-%m-%d}")
    L.append("=" * 60)
    L.append("این یک شاخص «غیرعادی بودن فعالیت» است، نه احتمال جنگ.")
    L.append(f"MODE: {data_mode}" + ("  ← داده‌ی ساختگی؛ هیچ عددی را واقعی نخوان" if data_mode != "REAL_DATA" else ""))
    L.append(f"وضعیت درگیری (فقط برچسب): {target.describe(conflict)}")
    L.append("")
    L.append(f"روز مرجع (پوشش ≥ {100 * min_cov:.0f}٪): {reference_day:%Y-%m-%d} — امتیاز {score_ref:.0f}/100 (پوشش {100 * cov_ref:.0f}٪)")
    L.append(f"امتیاز منابع دارای سابقه ({last_hist_day:%Y-%m-%d}): {score_hist:.0f}/100 — {scoring.level(score_hist)}"
             + ("  [کم‌اعتماد]" if low_hist else ""))
    L.append(f"امتیاز همه‌ی منابع، شامل GDELT ({last_day:%Y-%m-%d}): {score_all:.0f}/100 — {scoring.level(score_all)}"
             + ("  [کم‌اعتماد]" if low_all else ""))
    if not pd.isna(score_peace_last):
        L.append(f"امتیاز لنگر صلح منجمد ({last_day:%Y-%m-%d}): {score_peace_last:.0f}/100")
    L.append(f"  پوشش داده: {100 * cov_hist_last:.0f}٪ از وزن (منابع دارای سابقه)، {100 * cov_all_last:.0f}٪ (همه‌ی منابع)"
             + (f" — زیر حد {100 * low_thr:.0f}٪؛ امتیاز را با احتیاط بخوان" if (low_hist or low_all) else ""))
    L.append(f"  باند استحکام (وزن‌ها ±{100 * float(rb.get('spread', 0.5)):.0f}٪): "
             f"{score_all:.0f} (بازه‌ی {band['lo']:.0f} تا {band['hi']:.0f})")
    for g in band["dependent_groups"]:
        L.append(f"  هشدار: با حذف گروه «{g}» امتیاز به {band['drop_group'][g]:.0f} می‌رسد؛ امتیاز به این گروه وابسته است")
    if pd.isna(pct_all_last):
        L.append(f"  صدک: داده‌ی کافی برای صدک نیست (کمتر از {pm} روز سابقه)")
    else:
        L.append(f"  صدک: امروز از {pct_all_last:.0f}٪ روزهای {pw} روز اخیر غیرعادی‌تر است (همه‌ی منابع)")
    if not pd.isna(pct_hist_last):
        L.append(f"        و از {pct_hist_last:.0f}٪ آن روزها با منابع دارای سابقه")
    gm, gt = table.loc[last_day, "score_group_mean"], table.loc[last_day, "score_group_topk"]
    gmc, gtc = table.loc[last_day, "score_group_mean_cal"], table.loc[last_day, "score_group_topk_cal"]
    L.append(f"  ترکیب در سطح گروه: میانگین گروه‌ها {fmt_int(gm)}/100 (کالیبره {fmt_int(gmc)}/100)، "
             f"میانگین {top_k} گروه بالا {fmt_int(gt)}/100 (کالیبره {fmt_int(gtc)}/100)")
    L.append(f"  خط پایه: {long_state}  (۶۰ روزه {fmt(today_hist)}، {long_days} روزه {fmt(long_now)}، شتاب ۳ روزه {fmt(accel_now)})")
    L.append("")
    L.append("مقایسه با روزهای قبل از شروع جنگ‌ها")
    L.append("(شاخص ترکیبی فقط منابع دارای سابقه؛ عدد بزرگ‌تر یعنی غیرعادی‌تر)")
    L.append(f"  امروز: {fmt(today_hist)}")
    for ep in episodes:
        L.append(f"  {ep['name']} (شروع {ep['start']}):")
        for lead, v in ep["leads"].items():
            L.append(f"    {lead:>2} روز قبل از شروع: {fmt(v)}")
        peak = ep["peak30"]
        line = f"    اوج ۳۰ روز قبل از شروع: {fmt(peak)}"
        if peak is not None and not np.isnan(peak) and peak > 0:
            line += f"  ← امروز {100 * today_hist / peak:.0f}٪ این اوج است"
        L.append(line)
    L.append("")
    L.append("اگر قبل از شروع هر دو جنگ این اعداد پایین بوده‌اند، یعنی این منابع برای حمله‌ی غافلگیرانه")
    L.append("هشدار پیشرو نمی‌دهند و فقط حرکتِ همزمان یا بعد از رویداد را نشان می‌دهند.")
    L.append("")
    n_hist = int(G_hist.loc[last_hist_day].notna().sum())
    L.append(f"گستردگی: چند گروه از منابع دارای سابقه همزمان بالاتر از آستانه‌ی {thr:g} هستند")
    L.append(f"  امروز: {fmt_int(b_hist.get(last_hist_day))} از {n_hist} گروه")
    b_hist_n = G_hist.notna().sum(axis=1)
    for ep in cfg["episodes"]:
        s_ = pd.Timestamp(ep["start"])
        parts = []
        for lead in cfg["lead_days"]:
            d = s_ - pd.Timedelta(days=lead)
            v = b_hist.get(d, np.nan)
            n = b_hist_n.get(d, np.nan)
            parts.append(f"{lead}روز:{fmt_int(v)}/{fmt_int(n)}")
        w = b_hist[(b_hist.index >= s_ - pd.Timedelta(days=30)) & (b_hist.index < s_)]
        if len(w.dropna()):
            peak_day = w.idxmax()
            peak_s = f"{fmt_int(w.max())}/{fmt_int(b_hist_n.get(peak_day, np.nan))}"
        else:
            peak_s = "—"
        L.append(f"  {ep['name']}: {'  '.join(parts)}  (اوج ۳۰ روز قبل: {peak_s})")
    L.append("")
    n_all = int(G_all.loc[last_day].notna().sum())
    L.append(
        f"گروه‌ها ({last_day:%Y-%m-%d}، همه‌ی منابع) — {fmt_int(b_all.get(last_day))} از {n_all} گروه بالاتر از آستانه "
        f"(گستردگی آبشاری ۳روزه: {fmt_int(b_casc.get(last_day))} از {n_all}):"
    )
    for g, v in G_all.loc[last_day].dropna().sort_values(ascending=False).items():
        L.append(f"  {g:<12} {v:5.2f}  {'◄ بالاتر از آستانه' if v >= thr else ''}".rstrip())
    L.append("")
    L.append(f"سهم هر منبع در امتیاز ({last_day:%Y-%m-%d}) — z-score جهت‌دار:")
    latest = Z.loc[last_day].dropna().sort_values(ascending=False)
    for name, z in latest.items():
        L.append(f"  {name:<28} {z:+.2f}   (وزن {weights[name]}، گروه {groups[name]})")
    L.append("")
    L.append("سلامت منابع فعال:")
    for h in health_rows:
        if h["status"] == "rejected":
            L.append(f"  ❌ {h['name']:<26} رد شد — {h['reason']}")
        else:
            flag = " ⚠️ کهنه" if h["stale"] else ""
            ld_str = h["last_date"] or "—"
            st_str = f"{h['stale_days']} روز" if h["stale_days"] is not None else "—"
            L.append(f"  {'⚠️' if h['stale'] else '✓ '} {h['name']:<26} آخرین: {ld_str} | تأخیر: {st_str:<7} | مشاهده: {h['n_obs']}{flag}")
    L.append("")
    L.append("توجه: «غیرعادی» نسبت به %d روز اخیر سنجیده می‌شود؛ تنش طولانی‌مدت کم‌کم «عادی» می‌شود." % cfg["baseline_days"])
    if warnings:
        L.append("")
        L.append("هشدارها:")
        L.extend("  - " + w for w in warnings)

    report = "\n".join(L)
    (out / "report.txt").write_text(report, encoding="utf-8")

    def num(x):
        try:
            x = float(x)
        except (TypeError, ValueError):
            return None
        return None if np.isnan(x) else x

    ep_summary = []
    for ep in episodes:
        peak = num(ep["peak30"])
        ep_summary.append({"name": ep["name"], "peak30": peak,
                           "pct_of_peak": (100 * today_hist / peak) if peak and peak > 0 else None})
    summary = {
        "date": f"{today:%Y-%m-%d}", "last_day": f"{last_day:%Y-%m-%d}", "last_hist_day": f"{last_hist_day:%Y-%m-%d}",
        "score_all": num(score_all), "level_all": scoring.level(score_all),
        "score_hist": num(score_hist), "level_hist": scoring.level(score_hist),
        "breadth_all": num(b_all.get(last_day)), "n_groups_all": n_all,
        "breadth_hist": num(b_hist.get(last_hist_day)), "n_groups_hist": n_hist,
        "breadth_cascade_3d": num(b_casc.get(last_day)),
        "threshold": thr,
        "groups": {g: num(v) for g, v in G_all.loc[last_day].dropna().items()},
        "top": [{"name": n, "z": num(z), "group": groups[n], "weight": weights[n]}
                for n, z in latest.items()][:10],
        "z_all": {n: num(z) for n, z in latest.items()},
        "episodes": ep_summary,
        "warnings": warnings,
        "coverage_all": num(cov_all_last), "coverage_hist": num(cov_hist_last),
        "low_confidence_all": bool(low_all), "low_confidence_hist": bool(low_hist),
        "pct_all": num(pct_all_last), "pct_hist": num(pct_hist_last),
        "score_group_mean": num(gm), "score_group_topk": num(gt),
        "score_group_mean_cal": num(gmc), "score_group_topk_cal": num(gtc),
        "score_peacetime": num(score_peace_last),
        "band_all": {"lo": num(band["lo"]), "hi": num(band["hi"]),
                     "dependent_groups": band["dependent_groups"]},
        "baseline_state": long_state,
        "composite_hist_long": num(long_now), "accel_3d": num(accel_now),
        "reference_day": f"{reference_day:%Y-%m-%d}",
        "score_reference_day": num(score_ref),
        "coverage_reference_day": num(cov_ref),
        "health": health_rows,
        "provenance": prov,
    }
    summary["data_mode"] = data_mode
    summary["active_conflict"] = conflict
    (out / "run_meta.json").write_text(json.dumps(
        {"mode": data_mode, "date": f"{today:%Y-%m-%d}"}, ensure_ascii=False), encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    cfg = load_config(sys.argv[1] if len(sys.argv) > 1 else None)
    report = run(cfg)
    print(report)
    print("\nخروجی کامل در پوشه‌ی output است (report.txt را با Notepad باز کن).")


if __name__ == "__main__":
    main()
