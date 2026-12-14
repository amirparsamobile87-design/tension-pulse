"""اجرای شاخص تنش: python main.py"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import alerts
import collectors
import config_check
import decompose
import observations
import insights
import dossier
import evidence
import features
import interpretation
import lifecycle
import narrative_gap
import provenance
import scoring
import snapshots
import target
import timeutil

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


MISSING_POLICIES = ("keep_in_denominator", "legacy_drop")
STATE_LABELS = {
    "ok": "سالم", "fetch_error": "خطای دریافت", "stale": "کهنه", "insufficient_history": "سابقه‌ی ناکافی",
    "incomplete_day": "روز ناقص (امروز هنوز تمام نشده)",
}


def active_sources(cfg):
    """فهرست کامل منابع فعال (با وزن، گروه، سابقه و تقویم) پیش از هر دریافت داده."""
    out = []
    for st in cfg["streams"]:
        if not st.get("enabled", True):
            continue
        out.append({"name": st["name"], "group": st.get("group", st["name"]),
                    "weight": float(st.get("weight", 1.0)), "history": bool(st.get("history", True)),
                    "calendar": timeutil.stream_calendar(st)})
    return out


def missing_data_policy(cfg):
    pol = str((cfg.get("missing_data") or {}).get("failed_source_policy", "keep_in_denominator"))
    if pol not in MISSING_POLICIES:
        raise ValueError(f"missing_data.failed_source_policy باید یکی از {MISSING_POLICIES} باشد")
    return pol


class SnapshotRecorder:
    """ثبت داده‌ی ورودی هر منبع با هش محتوا و زمان دریافت (UTC)؛ داده‌ی یکسان دوباره ذخیره نمی‌شود."""

    def __init__(self, cfg, snapshot_dir, enabled=True):
        st = snapshots.settings(cfg)
        self.enabled = bool(enabled and snapshot_dir is not None and st.get("enabled", True))
        self.store_content = bool(st.get("store_content", True))
        self.store = snapshots.SnapshotStore(snapshot_dir) if self.enabled else None
        self.inputs = {}

    def ok(self, stream, s, fetched_utc):
        e = {"status": "ok", "fetched_utc": timeutil.iso_utc(fetched_utc),
             "spread_precomputed": bool(stream.get("_spread_precomputed"))}
        if self.enabled:
            e.update(self.store.put_series(s, store_content=self.store_content))
        else:
            e["content_hash"] = snapshots.content_hash(s)
        self.inputs[stream["name"]] = e

    def error(self, stream, exc, fetched_utc):
        self.inputs[stream["name"]] = {"status": "fetch_error", "error": str(exc)[:300],
                                       "fetched_utc": timeutil.iso_utc(fetched_utc)}


def _num(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(x) else x


def run(cfg, fetcher=collectors.fetch_stream, today=None, outdir=None, logdir=None,
        snapshot_dir=None, record=True, mode=None, data_dir=None, notify_cfg=None, prev_summary=None):
    """اجرای کامل. پارامترهای v14:
    snapshot_dir : محل ذخیره‌ی داده‌ی ورودی (پیش‌فرض: فقط در اجرای واقعی، config.snapshots.dir)
    record       : False برای بازپخش (هیچ snapshot جدیدی ثبت نمی‌شود)
    mode         : برچسب حالت داده (REAL_DATA / SYNTHETIC_TEST / REPLAY)؛ پیش‌فرض از روی fetcher
    data_dir     : پوشه‌ی داده‌های انسانی (events/target/reviews/notes)؛ پیش‌فرض data/
    """
    run_started_utc = timeutil.utc_now()
    today = pd.Timestamp(today).normalize() if today is not None else pd.Timestamp.today().normalize()
    out = Path(outdir) if outdir else BASE / "output"
    out.mkdir(exist_ok=True)
    logs_path = Path(logdir) if logdir else BASE / "logs"
    data_path = Path(data_dir) if data_dir else BASE / "data"
    real = fetcher is collectors.fetch_stream
    if snapshot_dir is None and real:
        snapshot_dir = snapshots.settings(cfg)["dir"]
    prev_summary_path = out / "summary.json"
    if prev_summary is None and prev_summary_path.exists():
        try:
            prev_summary = json.loads(prev_summary_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            prev_summary = None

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

    # v14 (§1): full list of active sources BEFORE fetching. A failed source keeps its weight in
    # every denominator (coverage and, by default, the composite) — cutting a source can never improve coverage.
    active = active_sources(cfg)
    for a in active:
        weights[a["name"]], has_hist[a["name"]], groups[a["name"]] = a["weight"], a["history"], a["group"]
    active_names = [a["name"] for a in active]
    md_policy = missing_data_policy(cfg)
    weekmask = str(health_cfg.get("weekmask", timeutil.DEFAULT_WEEKMASK))
    holidays = list(health_cfg.get("market_holidays") or [])
    min_hist_obs = int(cfg["min_baseline_days"])
    recorder = SnapshotRecorder(cfg, snapshot_dir, enabled=record)

    receipt_path = logs_path / "receipts.sqlite3"
    receipt_errors = set()

    def tracked_fetch(stream, start, end):
        series = fetcher(stream, start, end)
        if real and record and stream.get("publication_utc"):
            try:
                observations.record_receipts(receipt_path, stream, series, timeutil.utc_now())
            except Exception:
                receipt_errors.add(stream["name"])
        return series

    for st in cfg["streams"]:
        if not st.get("enabled", True):
            continue
        st_run = dict(st)
        is_hist = bool(st_run.get("history", True))
        grp = st_run.get("group", st_run["name"])
        cal = timeutil.stream_calendar(st_run)
        wm = str(st_run.get("weekmask", weekmask))
        fetched_utc = timeutil.utc_now()
        try:
            s = collectors.fetch_with_cache(
                st_run, start, today, fetcher=tracked_fetch, cache_dir=cache_dir, refresh_days=refresh_days
            )
            fetched_utc = timeutil.utc_now()
            s = s.copy()
            s.index = pd.DatetimeIndex(s.index).normalize()
            s = s[~s.index.duplicated(keep="last")].sort_index()
            recorder.ok(st_run, s, fetched_utc)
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

            valid_s = s.dropna()
            n_obs = int(len(valid_s))
            last_dt = valid_s.index.max() if n_obs > 0 else None
            stale_days = int((today - last_dt).days) if last_dt is not None else None
            stale_u = timeutil.stale_units(last_dt, today, cal, wm, holidays)
            is_stale = bool(stale_u is not None and stale_u > stale_limit)
            if is_stale:
                warnings.append(
                    f"⚠️ منبع {st_run['name']} کهنه است (آخرین داده: {last_dt:%Y-%m-%d}، {stale_days} روز تأخیر)"
                )
            if is_hist and extra_dates and n_obs > 0 and valid_s.index.min() > min(extra_dates):
                warnings.append(
                    f"منبع دارای سابقه‌ی {st_run['name']} داده‌ی دوره‌ی extra_events را ندارد "
                    f"(شروع داده: {valid_s.index.min():%Y-%m-%d})."
                )
            obs = timeutil.observation_stats(s, today - pd.Timedelta(days=int(cfg["baseline_days"]) - 1), today,
                                             cal, wm, holidays)
            last_complete = bool(last_dt is not None and last_dt < today)
            if n_obs < min_hist_obs:
                state = "insufficient_history"
            elif is_stale:
                state = "stale"
            elif not last_complete:
                state = "incomplete_day"
            else:
                state = "ok"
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
                "state": state,
                "calendar": cal,
                "stale_units": stale_u,
                "last_day_complete": last_complete,
                "baseline_window": obs,
                "fetched_utc": timeutil.iso_utc(fetched_utc),
            })
        except Exception as e:  # noqa: BLE001
            recorder.error(st_run, e, fetched_utc)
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
                "state": "fetch_error",
                "calendar": cal,
                "stale_units": None,
                "last_day_complete": False,
                "baseline_window": None,
                "fetched_utc": timeutil.iso_utc(fetched_utc),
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
    if md_policy == "keep_in_denominator":
        # failed sources become all-NaN columns: same treatment as a missing day of a working source
        Z, Zp = Z.reindex(columns=active_names), Zp.reindex(columns=active_names)
    hist_cols = [c for c in Z.columns if has_hist[c]]
    hist_fetched = [c for c in hist_cols if c in zs]
    hist_available = bool(hist_fetched)
    if not hist_available:
        warnings.append("هیچ منبع دارای سابقه‌ای داده نداد؛ فقط بخش مقایسه‌ی تاریخی غیرفعال شد.")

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

    hist_active = [n for n in active_names if has_hist[n]]
    cov_all = scoring.coverage(Z, weights, active=active_names)
    cov_hist = scoring.coverage(Z, weights, active=hist_active) if hist_active else pd.Series(np.nan, index=Z.index)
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

    Zl = pd.DataFrame({c: features.directed_z(raws[c][0], raws[c][1], long_days, min_long) for c in hist_fetched})
    Zl = Zl.reindex(index=Z.index, columns=hist_cols if md_policy == "keep_in_denominator" else hist_fetched)
    comp_hist_long = scoring.composite(Zl, weights)
    table["composite_hist_long"] = comp_hist_long
    table["accel_3d"] = comp_hist - comp_hist.shift(3)
    table["day_complete"] = timeutil.day_complete_flags(table.index, today).values
    table.to_csv(out / "scores.csv", index_label="date")

    if comp_all.notna().sum() == 0:
        raise RuntimeError("هیچ روزی امتیاز ترکیبی ندارد (پوشش صفر). وضعیت: نامشخص.")
    last_day = comp_all.dropna().index[-1]
    last_hist_day = comp_hist.dropna().index[-1] if comp_hist.notna().any() else last_day

    # v14 (§6): a reference day requires sufficient coverage; without it there is NO reference day
    cov_valid = cov_all.dropna()
    cov_ok = cov_valid[cov_valid >= min_cov]
    reference_day = cov_ok.index[-1] if len(cov_ok) else None

    today_hist = float(comp_hist[last_hist_day]) if hist_available else np.nan
    score_hist = float(table.loc[last_hist_day, "score_hist"])
    score_all = float(table.loc[last_day, "score_all"])
    score_ref = float(table.loc[reference_day, "score_all"]) if reference_day is not None else None
    cov_ref = float(cov_all[reference_day]) if reference_day is not None else None
    score_peace_last = table.loc[last_day, "score_peacetime"]
    episodes = scoring.episode_table(comp_hist, cfg["episodes"], cfg["lead_days"])

    low_thr = float(cfg.get("coverage", {}).get("low_threshold", 0.6))
    cov_all_last, cov_hist_last = float(cov_all[last_day]), float(cov_hist.get(last_hist_day, np.nan))
    low_all, low_hist = cov_all_last < low_thr, bool(not cov_hist_last >= low_thr)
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
    data_mode = mode or ("REAL_DATA" if real else "SYNTHETIC_TEST")
    tcfg = cfg.get("target") or {}
    target_file = (data_path / Path(tcfg.get("file", target.DEFAULT_PATH)).name) if data_dir else \
        BASE / tcfg.get("file", target.DEFAULT_PATH)
    target_dates = target.load_dates(target_file)
    conflict = target.active_conflict(target_dates, today, int(tcfg.get("conflict_calm_days", 14)))

    # ---------------- v14 explanatory analytics (official score unchanged) ----------------
    data_lag = int((today - last_day).days)
    if cov_all_last < min_cov or data_lag > stale_limit:
        score_status = "unknown"
    elif low_all:
        score_status = "low_confidence"
    else:
        score_status = "ok"
    status = {
        "state": score_status,
        "label": {"unknown": "نامشخص — پوشش/تازگی ناکافی (به معنای آرامش نیست)",
                  "low_confidence": "کم‌اعتماد", "ok": "قابل‌استفاده"}[score_status],
        "coverage_last_day": _num(cov_all_last), "min_coverage": min_cov,
        "data_lag_days": data_lag, "last_day_complete": bool(last_day < today),
        "failed_sources": [h["name"] for h in health_rows if h["state"] == "fetch_error"],
        "stale_sources": [h["name"] for h in health_rows if h["state"] == "stale"],
        "insufficient_history": [h["name"] for h in health_rows if h["state"] == "insufficient_history"],
        "historical_section": "enabled" if hist_available else "disabled",
        "missing_data_policy": md_policy,
    }
    contrib = scoring.contributions(Z, weights, last_day)
    contrib_sum = sum(v for v in contrib["contrib"].values() if v is not None)
    streams_by_name = {st["name"]: st for st in cfg["streams"]}
    ngap = narrative_gap.narrative_gap(Z, weights, groups, last_day, cfg, streams_by_name, active_names)

    lc_st = lifecycle.settings(cfg, notify_cfg)
    lc_rows = lifecycle.run_lifecycle(table["score_all"], table["breadth_all"], cov_all, lc_st)
    lc_last = lc_rows[-1] if lc_rows else None
    lc_prev = lc_rows[-2] if len(lc_rows) > 1 else None
    lc_eps = lifecycle.episodes_from_rows(lc_rows)

    horizon = int(tcfg.get("horizon_days", 3))
    issued_dates = alerts.issued_alert_dates(logs_path / "alerts_ledger.csv")
    recon_dates = alerts.reconstruct_alerts(table["score_all"], lc_st["enter"], lc_st["exit"])
    eval_start = table["score_all"].dropna().index.min()
    tw = {
        "issued": alerts.evaluate(issued_dates, target_dates, today, "issued", horizon, horizon,
                                  eval_start=min(issued_dates) if issued_dates else None),
        "reconstructed": alerts.evaluate(recon_dates, target_dates, today, "reconstructed", horizon, horizon,
                                         eval_start=eval_start),
    }

    prev_day_idx = comp_all.dropna().index
    dec_day = None
    if len(prev_day_idx) >= 2:
        pday = prev_day_idx[-2]
        cprev = scoring.contributions(Z, weights, pday)
        dec_day = decompose.decompose(
            {"composite": comp_all[pday], "contrib": cprev["contrib"], "weights": cprev["weights"]},
            {"composite": comp_all[last_day], "contrib": contrib["contrib"], "weights": contrib["weights"]})
        dec_day["from"], dec_day["to"] = f"{pday:%Y-%m-%d}", f"{last_day:%Y-%m-%d}"
    dec_run = None
    if prev_summary and isinstance(prev_summary.get("contrib_all"), dict):
        dec_run = decompose.decompose(
            {"composite": prev_summary.get("composite_all"), "contrib": prev_summary["contrib_all"],
             "weights": prev_summary.get("weights") or {}},
            {"composite": comp_all[last_day], "contrib": contrib["contrib"], "weights": contrib["weights"]},
            prev_summary.get("provenance") or {}, prov)
        dec_run["from"], dec_run["to"] = prev_summary.get("last_day"), f"{last_day:%Y-%m-%d}"

    ev_window_start = (pd.Timestamp(lc_eps[-1]["start"]) if lc_eps else last_day) - pd.Timedelta(days=2)
    ev_items = dossier.load_evidence(data_path / "events.csv", data_path / "pending_events.csv",
                                     ev_window_start, today)
    ev_cluster = evidence.cluster(ev_items, cfg)
    lc_cur_id = lc_last["episode_id"] if lc_last and lc_last["episode_id"] else None
    rv_cfg = cfg.get("review") or {}
    reviews_path = data_path / Path(rv_cfg.get("reviews_file", "data/reviews.csv")).name
    notes_path = data_path / Path(rv_cfg.get("notes_file", "data/analyst_notes.csv")).name
    cur_notes = dossier.notes_for(notes_path, lc_cur_id) if lc_cur_id else []
    limits = interpretation.limits(contrib["contrib"], groups, _num(b_all.get(last_day)), _num(cov_all_last),
                                   low_thr, health_rows, band, ev_cluster, cur_notes, cfg)

    dossier_dir = out / Path(rv_cfg.get("dossier_dir", "dossiers")).name
    dossier_public_dir = out / Path(rv_cfg.get("public_dossier_dir", "dossiers_public")).name
    written = []
    for ep in lc_eps:
        days = ep["days"]
        valid_scores = [d["score"] for d in days if d["score"] is not None]
        e_start, e_end = pd.Timestamp(ep["start"]), pd.Timestamp(ep["end"] or f"{last_day:%Y-%m-%d}")
        peak_day = max((d for d in days if d["score"] is not None), key=lambda d: d["score"], default=None)
        pc = scoring.contributions(Z, weights, pd.Timestamp(peak_day["date"])) if peak_day else None
        ep_items = dossier.load_evidence(data_path / "events.csv", data_path / "pending_events.csv",
                                         e_start - pd.Timedelta(days=2), e_end)
        linked = [f"{d:%Y-%m-%d}" for d in target_dates
                  if e_start <= d <= e_end + pd.Timedelta(days=horizon)]
        trend = ("rising" if len(valid_scores) >= 2 and valid_scores[-1] > valid_scores[0] else
                 "falling" if len(valid_scores) >= 2 and valid_scores[-1] < valid_scores[0] else "flat")
        computed = {
            "trend": trend, "daily": days,
            "peak": peak_day,
            "contributing_sources": sorted(
                [{"name": k, "contribution": v, "group": groups[k]} for k, v in (pc or {"contrib": {}})["contrib"].items()
                 if v is not None and v > 0], key=lambda r: (-r["contribution"], r["name"]))[:10],
            "coverage_min": min((d["coverage"] for d in days if d["coverage"] is not None), default=None),
            "evidence": ep_items, "evidence_clusters": evidence.cluster(ep_items, cfg),
            "linked_target_events": linked,
            "linked_target_note": "پیوند فقط با data/target_events.csv (ثبت انسانی /target)؛ هیچ پیوندی خودکار ساخته نمی‌شود",
            "config_hash": prov.get("config_hash"),
        }
        d = dossier.build(ep, computed, {"reviews": reviews_path, "notes": notes_path})
        if record or data_mode != "REPLAY":
            _, changed = dossier.write(d, dossier_dir)
            dossier.write(dossier.public_view(d), dossier_public_dir)
            if changed:
                written.append(ep["episode_id"])

    entries = recorder.inputs
    in_hash = snapshots.input_hash(entries, prov.get("config_hash", ""))
    run_id = snapshots.new_run_id(run_started_utc)
    manifest_path = None
    if recorder.enabled:
        manifest_path = recorder.store.write_manifest(run_id, {
            "run_id": run_id, "created_utc": timeutil.iso_utc(run_started_utc), "today": f"{today:%Y-%m-%d}",
            "mode": data_mode, "provenance": prov, "input_hash": in_hash, "inputs": entries,
            "config": cfg, "published": data_mode == "REAL_DATA"})

    L = []
    L.append(f"شاخص تنش ایران–آمریکا–اسرائیل — گزارش {today:%Y-%m-%d}")
    L.append("=" * 60)
    L.append("این یک شاخص «غیرعادی بودن فعالیت» است، نه احتمال جنگ.")
    L.append(f"MODE: {data_mode}" + ("  ← داده‌ی ساختگی؛ هیچ عددی را واقعی نخوان" if data_mode != "REAL_DATA" else ""))
    L.append(f"وضعیت درگیری (فقط برچسب): {target.describe(conflict)}")
    L.append(f"زمان تولید: {timeutil.fmt_tehran(run_started_utc)} — {timeutil.iso_utc(run_started_utc)}")
    L.append(f"وضعیت داده: {status['label']} (پوشش آخرین روز {100 * cov_all_last:.0f}٪، تأخیر {data_lag} روز"
             + ("، روز آخر هنوز کامل نشده" if not status["last_day_complete"] else "") + ")")
    L.append("")
    if reference_day is not None:
        L.append(f"روز مرجع (پوشش ≥ {100 * min_cov:.0f}٪): {reference_day:%Y-%m-%d} — امتیاز {score_ref:.0f}/100 (پوشش {100 * cov_ref:.0f}٪)")
    else:
        L.append(f"روز مرجع: هیچ روزی پوشش ≥ {100 * min_cov:.0f}٪ ندارد — نامشخص")
    if hist_available:
        L.append(f"امتیاز منابع دارای سابقه ({last_hist_day:%Y-%m-%d}): {score_hist:.0f}/100 — {scoring.level(score_hist)}"
                 + ("  [کم‌اعتماد]" if low_hist else ""))
    else:
        L.append("امتیاز منابع دارای سابقه: نامشخص (هیچ منبع دارای سابقه‌ای داده نداد)")
    L.append(f"امتیاز همه‌ی منابع، شامل GDELT ({last_day:%Y-%m-%d}): {score_all:.0f}/100 — {scoring.level(score_all)}"
             + ("  [کم‌اعتماد]" if low_all else ""))
    if not pd.isna(score_peace_last):
        L.append(f"امتیاز لنگر صلح منجمد ({last_day:%Y-%m-%d}): {score_peace_last:.0f}/100")
    L.append(f"  پوشش داده: {fmt_int(100 * cov_hist_last)}٪ از وزن (منابع دارای سابقه)، {100 * cov_all_last:.0f}٪ (همه‌ی منابع)"
             + (f" — زیر حد {100 * low_thr:.0f}٪؛ امتیاز را با احتیاط بخوان" if (low_hist or low_all) else ""))
    L.append(f"  {scoring.SENSITIVITY_LABEL} (وزن‌ها ±{100 * float(rb.get('spread', 0.5)):.0f}٪؛ بازه‌ی اطمینان نیست): "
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
    L.append("مقایسه با روزهای قبل از شروع جنگ‌ها — " + alerts.HISTORICAL_COMPARISON_LABEL)
    L.append("(شاخص ترکیبی فقط منابع دارای سابقه؛ عدد بزرگ‌تر یعنی غیرعادی‌تر)")
    if not hist_available:
        L.append("  این بخش غیرفعال است: هیچ منبع دارای سابقه‌ای داده نداد.")
    L.append(f"  امروز: {fmt(today_hist)}")
    for ep in episodes:
        L.append(f"  {ep['name']} (شروع {ep['start']}):")
        for lead, v in ep["leads"].items():
            L.append(f"    {lead:>2} روز قبل از شروع: {fmt(v)}")
        peak = ep["peak30"]
        line = f"    اوج ۳۰ روز قبل از شروع: {fmt(peak)}"
        if hist_available and peak is not None and not np.isnan(peak) and peak > 0:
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
    L.append(f"ارزیابی پنجره‌ی هدف {horizon} روزه (هشدار روز t فقط با رویداد در [t+1, t+{horizon}] اصابت است):")
    L.extend(alerts.describe(tw["issued"]))
    L.extend(alerts.describe(tw["reconstructed"]))
    L.append("")
    if lc_last:
        L.append(lifecycle.explain(lc_last, lc_prev))
    L.append(f"شکاف روایت/رفتار: {ngap['label']}")
    if limits:
        L.append("محدودیت‌های تفسیر (قاعده‌محور):")
        L.extend("  - " + x["text"] for x in limits)
    if dec_day:
        L.append(f"تجزیه‌ی تغییر composite ({dec_day['from']} → {dec_day['to']}، سهم محاسباتی واقعی):")
        L.extend(decompose.describe(dec_day))
    if dec_run and dec_run.get("delta_composite") is not None:
        L.append(f"تجزیه‌ی تغییر نسبت به اجرای قبلی ({dec_run['from']} → {dec_run['to']}):")
        L.extend(decompose.describe(dec_run))
    L.append("")
    L.append("سلامت منابع فعال:")
    for h in health_rows:
        if h["status"] == "rejected":
            L.append(f"  ❌ {h['name']:<26} رد شد — {h['reason']}")
        else:
            flag = " ⚠️ کهنه" if h["stale"] else ""
            ld_str = h["last_date"] or "—"
            st_str = f"{h['stale_days']} روز" if h["stale_days"] is not None else "—"
            L.append(f"  {'⚠️' if h['stale'] else '✓ '} {h['name']:<26} آخرین: {ld_str} | تأخیر: {st_str:<7} | مشاهده: {h['n_obs']}{flag}"
                     + (f" | {STATE_LABELS[h['state']]}" if h["state"] not in ("ok", "stale") else ""))
    L.append("")
    L.append("توجه: «غیرعادی» نسبت به %d روز اخیر سنجیده می‌شود؛ تنش طولانی‌مدت کم‌کم «عادی» می‌شود." % cfg["baseline_days"])
    if warnings:
        L.append("")
        L.append("هشدارها:")
        L.extend("  - " + w for w in warnings)

    report = "\n".join(L)
    (out / "report.txt").write_text(report, encoding="utf-8")

    num = _num

    ep_summary = []
    for ep in episodes:
        peak = num(ep["peak30"])
        ep_summary.append({"name": ep["name"], "peak30": peak,
                           "pct_of_peak": (100 * today_hist / peak) if peak and peak > 0 and hist_available else None})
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
        "reference_day": f"{reference_day:%Y-%m-%d}" if reference_day is not None else None,
        "score_reference_day": num(score_ref),
        "coverage_reference_day": num(cov_ref),
        "health": health_rows,
        "provenance": prov,
    }
    summary.update(decompose.explain_scores(Z, weights, groups, table["score_all"],
                                             cov_ok.index, min_cov, sc))
    summary["receipt_delay"] = observations.delays(
        receipt_path, [streams_by_name[n] if real and record and n not in receipt_errors
                       else {"name": n} for n in active_names], today, timeutil.utc_now())
    if mode != "REPLAY":
        summary["civil_cancellations"] = observations.cancellations(
            cfg.get("civil_cancellations") or {}, today)
    summary["data_mode"] = data_mode
    summary["active_conflict"] = conflict
    # ---- v14 additive keys (old keys keep their meaning; see CHANGES_v14.md) ----
    summary["band_all"].update({"base": num(band["base"]), "label": band["label"], "kind": band["kind"]})
    summary.update({
        "schema_version": 14,
        "generated_utc": timeutil.iso_utc(run_started_utc),
        "generated_tehran": timeutil.fmt_tehran(run_started_utc),
        "status": status,
        "active_sources": active,
        "composite_all": num(comp_all[last_day]),
        "contrib_all": contrib["contrib"], "contrib_sum": num(contrib_sum),
        "weights": contrib["weights"],
        "narrative_gap": ngap,
        "lifecycle": ({**lc_last, "explanation": lifecycle.explain(lc_last, lc_prev),
                       "notification_key": lifecycle.notification_key(lc_last),
                       "thresholds": lc_st} if lc_last else None),
        "target_window": tw,
        "historical_comparison_label": alerts.HISTORICAL_COMPARISON_LABEL,
        "decomposition_day": dec_day, "decomposition_run": dec_run,
        "evidence": ev_cluster,
        "interpretation_limits": limits,
        "dossiers_written": written,
        "input_hash": in_hash, "run_id": run_id,
        "snapshot_manifest": str(manifest_path.relative_to(manifest_path.parents[2])) if manifest_path else None,
    })
    (out / "run_meta.json").write_text(json.dumps(
        {"mode": data_mode, "date": f"{today:%Y-%m-%d}"}, ensure_ascii=False), encoding="utf-8")
    try:
        insights.capture(out, summary, cfg, Z, raws)
    except (OSError, ValueError, TypeError) as err:
        summary["analysis_error"] = type(err).__name__
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    # Optional local exports must never interrupt the notification pipeline.
    studio_cfg = cfg.get("studio") or {}
    if studio_cfg.get("enabled") and data_mode != "REPLAY":
        try:
            import studio
            studio.build(out, out / "studio", pdf=studio_cfg.get("pdf", True))
        except Exception as err:
            print(f"خطای ساخت داشبورد خصوصی: {type(err).__name__}", file=sys.stderr)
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
