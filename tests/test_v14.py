"""تست‌های v14 — همه‌ی داده‌ها «ساختگی» (SYNTHETIC) هستند و فقط در پوشه‌های موقت نوشته می‌شوند.

اجرای مستقل:  python -m tests.test_v14
در پایان بررسی می‌شود که هیچ فایلی در logs/ ، data/ ، snapshots/ یا output/ واقعی تغییر نکرده باشد.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import zlib
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

import alerts
import decompose
import dossier
import evidence
import interpretation
import lifecycle
import main
import narrative_gap
import notify
import scoring
import snapshots
import timeutil

BASE = Path(__file__).resolve().parent.parent
TODAY = pd.Timestamp("2026-11-17")
SYNTHETIC = "SYNTHETIC TEST DATA — not real observations"


# ---------------------------------------------------------------------------
# synthetic fixtures
# ---------------------------------------------------------------------------

def synth_fetcher(stream, start, end):
    """SYNTHETIC: deterministic random walk per stream name (same recipe as test_offline.fake_fetcher)."""
    rng = np.random.default_rng(zlib.crc32(stream["name"].encode()))
    days = 90 if stream["source"] == "gdelt" else (end - start).days + 1
    idx = pd.date_range(end - pd.Timedelta(days=days - 1), end, freq="D")
    s = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx)))), index=idx)
    s.iloc[-5:] *= 1.3
    return s


def failing(names):
    def f(stream, start, end):
        if stream["name"] in names:
            raise ConnectionError(f"synthetic outage {stream['name']}")
        return synth_fetcher(stream, start, end)
    return f


def run(cfg=None, fetcher=synth_fetcher, today=TODAY, **kw):
    cfg = cfg or main.load_config()
    tmp = kw.pop("tmp")
    out = Path(tmp) / kw.pop("sub", "out")
    data_dir = kw.pop("data_dir", Path(tmp) / "data")
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    rep = main.run(cfg, fetcher=fetcher, today=today, outdir=out, logdir=Path(tmp) / "logs",
                   data_dir=data_dir, notify_cfg=kw.pop("notify_cfg", None), **kw)
    return rep, json.loads((out / "summary.json").read_text(encoding="utf-8")), out


def _tree_hash(*dirs):
    h = hashlib.sha256()
    for d in dirs:
        p = BASE / d
        if not p.exists():
            continue
        for f in sorted(p.rglob("*")):
            if f.is_file() and "__pycache__" not in f.parts:
                h.update(str(f.relative_to(BASE)).encode())
                h.update(f.read_bytes())
    return h.hexdigest()


# ---------------------------------------------------------------------------
# §1 coverage & failed sources
# ---------------------------------------------------------------------------

def test_coverage_outage_never_improves():
    idx = pd.date_range(end=TODAY, periods=4, freq="D")
    Z = pd.DataFrame({"a": [1.0, np.nan, 1, 1], "b": 1.0, "c": [np.nan, 1, 1, np.nan]}, index=idx)
    w = {"a": 2.0, "b": 1.0, "c": 1.0}
    full = scoring.coverage(Z, w, active=["a", "b", "c"])
    for drop in ("a", "b", "c"):
        cut = scoring.coverage(Z.drop(columns=[drop]), w, active=["a", "b", "c"])
        assert (cut <= full + 1e-12).all(), (drop, cut, full)
    # legacy behaviour (denominator = fetched columns only) would have improved coverage:
    assert scoring.coverage(Z.drop(columns=["c"]), w).iloc[-1] > full.iloc[-1]


def test_pipeline_outage_keeps_denominator():
    with tempfile.TemporaryDirectory() as tmp:
        _, sm0, _ = run(tmp=tmp, sub="a")
        _, sm1, _ = run(fetcher=failing({"oil_brent", "gold"}), tmp=tmp, sub="b")
        cfg = main.load_config()
        cfg["missing_data"] = {"failed_source_policy": "legacy_drop"}
        _, sm2, _ = run(cfg=cfg, fetcher=failing({"oil_brent", "gold"}), tmp=tmp, sub="c")
    assert sm1["coverage_all"] < sm0["coverage_all"] and sm2["coverage_all"] == sm1["coverage_all"]
    st = {h["name"]: h["state"] for h in sm1["health"]}
    assert st["oil_brent"] == "fetch_error" and st["gold"] == "fetch_error"
    assert set(sm1["status"]["failed_sources"]) == {"oil_brent", "gold"}
    assert "oil_brent" in sm1["weights"] and sm1["contrib_all"]["oil_brent"] is None
    assert sm1["status"]["missing_data_policy"] == "keep_in_denominator"
    assert sm2["status"]["missing_data_policy"] == "legacy_drop"
    # same-path invariant: contributions add up to the official composite
    assert abs(sm1["contrib_sum"] - sm1["composite_all"]) < 1e-9


def test_health_states_distinguished():
    def f(stream, start, end):
        s = synth_fetcher(stream, start, end)
        if stream["name"] == "wiki_hormuz":
            return s.iloc[:-6]                      # stale
        if stream["name"] == "wiki_irgc":
            return s.iloc[-10:]                     # insufficient history (< min_baseline_days)
        if stream["name"] == "gold":
            raise TimeoutError("synthetic")          # fetch error
        return s
    with tempfile.TemporaryDirectory() as tmp:
        _, sm, _ = run(fetcher=f, tmp=tmp)
    st = {h["name"]: h["state"] for h in sm["health"]}
    assert st["wiki_hormuz"] == "stale" and st["wiki_irgc"] == "insufficient_history"
    assert st["gold"] == "fetch_error" and st["oil_brent"] == "incomplete_day"


# ---------------------------------------------------------------------------
# §2 shared calculation path
# ---------------------------------------------------------------------------

def _reference_composite(Z, w):
    """Independent re-implementation of the documented v13 formula (fixed denominator)."""
    Zt = scoring._dampen_tone_series(Z)
    W = np.array([w[c] for c in Z.columns])
    vals = []
    for _, r in Zt.iterrows():
        if r.isna().all():
            vals.append(np.nan)
            continue
        vals.append(float((r.clip(lower=0).fillna(0).values * W).sum() / W.sum()))
    return pd.Series(vals, index=Z.index)


def test_shared_path_and_sensitivity_base():
    idx = pd.date_range(end=TODAY, periods=3, freq="D")
    Z = pd.DataFrame({"g_vol": [0.5, np.nan, 3.0], "g_tone": [2.0, 4.0, 3.0], "x": [1.0, np.nan, -1.0],
                      "y": [np.nan, np.nan, 2.5]}, index=idx)
    w = {"g_vol": 1.0, "g_tone": 0.5, "x": 2.0, "y": 1.0}
    groups = {"g_vol": "media", "g_tone": "media", "x": "market", "y": "combat"}
    comp = scoring.composite(Z, w)
    assert np.allclose(comp.values, _reference_composite(Z, w).values, equal_nan=True)
    for day in idx:
        b = scoring.robustness_band(Z, w, groups, day)
        assert abs(b["base"] - float(scoring.to_score(comp[day]))) < 1e-9
        assert b["lo"] <= b["base"] <= b["hi"] and b["kind"] == "sensitivity_range_to_weight_assumptions"
        c = scoring.contributions(Z, w, day)
        assert abs(sum(v for v in c["contrib"].values() if v is not None) - comp[day]) < 1e-12
    with tempfile.TemporaryDirectory() as tmp:
        rep, sm, _ = run(tmp=tmp)
    assert abs(sm["band_all"]["base"] - sm["score_all"]) < 1e-9
    assert scoring.SENSITIVITY_LABEL in rep and "باند استحکام" not in rep


# ---------------------------------------------------------------------------
# §3 target window
# ---------------------------------------------------------------------------

def test_target_window_rules():
    d = pd.Timestamp
    today = d("2026-03-30")
    targets = [d("2026-03-05"), d("2026-03-12"), d("2026-03-20"), d("2026-03-29")]
    al = [d("2026-03-03"), d("2026-03-04"),       # same episode, both would hit 03-05
          d("2026-03-12"),                        # same day only
          d("2026-03-15"),                        # no event in [16, 18]
          d("2026-03-28")]                        # 03-29 hit (window open but hit is final)
    ev = alerts.evaluate(al, targets, today, "reconstructed")
    out = {a["date"]: a["outcome"] for a in ev["alerts"]}
    assert out == {"2026-03-03": "hit", "2026-03-04": "hit", "2026-03-12": "same_day",
                   "2026-03-15": "no_event", "2026-03-28": "hit"}, out
    assert ev["counts"]["episodes"] == 4 and ev["counts"]["episode_hits"] == 2   # 1 success per episode
    assert ev["episodes"][0]["lead_days_from_first"] == 2
    assert ev["targets_missed"] == ["2026-03-12", "2026-03-20"] and ev["targets_detected"] == ["2026-03-05", "2026-03-29"]
    ev2 = alerts.evaluate(list(reversed(al)), list(reversed(targets)), today, "reconstructed")
    assert ev2 == ev                                                            # deterministic
    imm = alerts.evaluate([d("2026-03-29")], [], today, "issued")
    assert imm["alerts"][0]["outcome"] == "immature"
    try:
        alerts.evaluate([], [], today, "mixed")
        raise AssertionError("kind must be validated")
    except ValueError:
        pass
    s = pd.Series([50, 72, 66, 59, 71, np.nan, 40], index=pd.date_range("2026-01-01", periods=7))
    assert alerts.reconstruct_alerts(s, 70, 60) == [d("2026-01-02"), d("2026-01-05")]


def test_issued_ledger_separate_and_idempotent():
    with tempfile.TemporaryDirectory() as tmp:
        led = Path(tmp) / "alerts_ledger.csv"
        sm = {"last_day": "2026-11-16", "score_all": 80.0, "input_hash": "abc", "data_mode": "REAL_DATA"}
        assert notify.record_issued_alert(led, sm, "score_jump", pd.Timestamp("2026-11-16T10:00Z"))
        assert not notify.record_issued_alert(led, sm, "score_jump", pd.Timestamp("2026-11-16T12:00Z"))
        assert not notify.record_issued_alert(led, sm, "min_interval_heartbeat", pd.Timestamp("2026-11-16T12:00Z"))
        assert not notify.record_issued_alert(led, {**sm, "data_mode": "SYNTHETIC_TEST"}, "score_jump",
                                              pd.Timestamp("2026-11-16T12:00Z"))
        assert alerts.issued_alert_dates(led) == [pd.Timestamp("2026-11-16")]
        (Path(tmp) / "logs").mkdir()
        led.rename(Path(tmp) / "logs" / "alerts_ledger.csv")
        _, s2, _ = run(tmp=tmp)
    assert s2["target_window"]["issued"]["counts"]["alerts"] == 1
    assert s2["target_window"]["reconstructed"]["kind"] == "reconstructed"


# ---------------------------------------------------------------------------
# §4 calendar & time
# ---------------------------------------------------------------------------

def test_calendar_units_and_tz():
    fri, mon, tue = pd.Timestamp("2026-11-13"), pd.Timestamp("2026-11-16"), pd.Timestamp("2026-11-17")
    assert timeutil.stale_units(fri, mon, "trading") == 1 and timeutil.stale_units(fri, mon, "calendar") == 3
    assert timeutil.stale_units(fri, tue, "trading", holidays=["2026-11-16"]) == 1     # holiday not counted
    s = pd.Series(1.0, index=pd.date_range("2026-11-02", "2026-11-13", freq="B")).drop(pd.Timestamp("2026-11-10"))
    ob = timeutil.observation_stats(s, "2026-11-02", "2026-11-13", "trading")
    assert ob == {"calendar": "trading", "expected_days": 10, "observed_days": 9, "missing_days": 1}
    assert timeutil.stream_calendar({"source": "yahoo"}) == "trading"
    assert timeutil.stream_calendar({"source": "wikipedia"}) == "calendar"
    assert timeutil.iso_utc("2026-11-17 10:00") == "2026-11-17T10:00:00Z"
    assert timeutil.to_tehran("2026-11-17T10:00Z").strftime("%H:%M") == "13:30"
    fl = timeutil.day_complete_flags(pd.date_range("2026-11-15", "2026-11-17"), "2026-11-17")
    assert fl.tolist() == [True, True, False]


def test_missing_and_partial_day_in_pipeline():
    gap = pd.Timestamp("2026-11-10")

    def f(stream, start, end):
        s = synth_fetcher(stream, start, end)
        return s.drop(gap) if gap in s.index else s
    with tempfile.TemporaryDirectory() as tmp:
        _, sm, out = run(fetcher=f, tmp=tmp)
        raw = pd.read_csv(out / "raw_wiki_irgc.csv", parse_dates=["date"]).set_index("date")["value"]
        assert gap not in raw.index                                      # missing day is not zero-filled
        sc = pd.read_csv(out / "scores.csv", parse_dates=["date"]).set_index("date")
        assert bool(sc.loc[TODAY, "day_complete"]) is False and bool(sc.loc[gap - pd.Timedelta(days=1), "day_complete"])
    assert sm["status"]["last_day_complete"] is False

    def ends_yesterday(stream, start, end):
        return synth_fetcher(stream, start, end - pd.Timedelta(days=1))
    with tempfile.TemporaryDirectory() as tmp:
        _, sm2, _ = run(fetcher=ends_yesterday, tmp=tmp)
    assert sm2["status"]["last_day_complete"] is True
    assert all(h["state"] != "incomplete_day" for h in sm2["health"])


# ---------------------------------------------------------------------------
# §5 snapshots, duplicate input, replay, restart
# ---------------------------------------------------------------------------

def test_snapshot_dedupe_and_replay():
    import replay
    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / "snap"
        f = failing({"gold"})
        _, sm1, out1 = run(fetcher=f, tmp=tmp, sub="o1", snapshot_dir=snap)
        n_obj = len(list((snap / "objects").rglob("*.csv.gz")))
        _, sm2, _ = run(fetcher=f, tmp=tmp, sub="o2", snapshot_dir=snap,
                        today=TODAY)
        assert len(list((snap / "objects").rglob("*.csv.gz"))) == n_obj           # identical data deduped
        assert sm1["input_hash"] == sm2["input_hash"]
        man = snapshots.SnapshotStore(snap).load_manifest(snapshots.SnapshotStore(snap).list_runs()[-1])
        assert man["inputs"]["gold"]["status"] == "fetch_error" and man["inputs"]["oil_brent"]["fetched_utc"].endswith("Z")
        with patch.object(notify, "send_message", side_effect=AssertionError("replay must not send")):
            res = replay.replay(snapshot_dir=snap, outdir=Path(tmp) / "replay", data_dir=Path(tmp) / "data")
        rsm = json.loads((Path(tmp) / "replay" / "summary.json").read_text(encoding="utf-8"))
        assert rsm["data_mode"] == "REPLAY" and abs(rsm["score_all"] - sm2["score_all"]) < 1e-9
        assert res["input_hash_replay"] == res["input_hash_original"]
        assert not (Path(tmp) / "logs" / "alerts_ledger.csv").exists()
        assert len(snapshots.SnapshotStore(snap).list_runs()) <= 2                # replay records nothing
        assert (out1 / "summary.json").exists()


def test_restart_and_duplicate_notifications():
    cfg = {"change_mode": {"enabled": True, "enter": 70, "exit": 60, "jump": 10, "breadth_jump": 2,
                           "min_interval_hours": 12}}
    t0 = pd.Timestamp("2026-11-17T10:00").to_pydatetime()
    lc = {"state": "start", "episode_id": "EP-20261117", "notification_key": "EP-20261117:start:2026-11-17"}
    summ = {"score_all": 66.0, "breadth_all": 2, "input_hash": "h1", "lifecycle": lc, "z_all": {}}
    prev = {"ts": "2026-11-17T09:00:00", "score_all": 64.0, "breadth_all": 2, "above_threshold": False}
    ok, why, _ = notify.evaluate_change_mode(summ, prev, cfg, t0)
    assert ok and why == "lifecycle_start", why
    with tempfile.TemporaryDirectory() as tmp:
        sp = Path(tmp) / "notify_state.json"
        notify.save_state(sp, summ, t0, extra_state=prev)
        st = notify.load_state(sp)                                                # restart
    ok2, why2, _ = notify.evaluate_change_mode(summ, st, cfg, t0)
    assert not ok2 and why2 == "duplicate_input", why2
    ok3, why3, _ = notify.evaluate_change_mode({**summ, "input_hash": "h2"}, st, cfg, t0)
    assert not ok3, why3                                                          # same lifecycle key -> no repeat
    unk = {"score_all": 10.0, "breadth_all": 0, "status": {"state": "unknown"}}
    _, _, above = notify.evaluate_change_mode(unk, {**st, "above_threshold": True}, cfg, t0)
    assert above is True                                                          # unknown != calm


# ---------------------------------------------------------------------------
# §6 unknown status / zero coverage / stale / no history
# ---------------------------------------------------------------------------

def test_unknown_status_zero_coverage_and_no_history():
    cfg = main.load_config()
    names = [s["name"] for s in cfg["streams"] if s.get("enabled", True)]
    keep = {"oil_brent"}
    with tempfile.TemporaryDirectory() as tmp:
        rep, sm, _ = run(fetcher=failing(set(names) - keep), tmp=tmp)
    assert sm["status"]["state"] == "unknown" and sm["reference_day"] is None
    assert "به معنای آرامش نیست" in rep
    with tempfile.TemporaryDirectory() as tmp:
        try:
            run(fetcher=failing(set(names)), tmp=tmp)
            raise AssertionError("zero coverage must raise")
        except RuntimeError:
            pass

    def stale_all(stream, start, end):
        return synth_fetcher(stream, start, end - pd.Timedelta(days=10))
    with tempfile.TemporaryDirectory() as tmp:
        _, sm2, _ = run(fetcher=stale_all, tmp=tmp)
    assert sm2["status"]["state"] == "unknown" and sm2["status"]["data_lag_days"] == 10
    hist = {s["name"] for s in cfg["streams"] if s.get("enabled", True) and s.get("history", True)}
    with tempfile.TemporaryDirectory() as tmp:
        rep3, sm3, _ = run(fetcher=failing(hist), tmp=tmp)
    assert sm3["status"]["historical_section"] == "disabled" and sm3["score_hist"] is None
    assert "این بخش غیرفعال است" in rep3 and sm3["score_all"] is not None


# ---------------------------------------------------------------------------
# §7 decomposition
# ---------------------------------------------------------------------------

def test_decomposition():
    prev = {"composite": 1.0, "contrib": {"a": 0.6, "b": 0.4, "c": None}, "weights": {"a": 1, "b": 1, "c": 1}}
    curr = {"composite": 1.3, "contrib": {"a": 0.9, "b": None, "c": 0.4}, "weights": {"a": 1, "b": 1, "c": 1}}
    d = decompose.decompose(prev, curr, {"git_sha": "x", "config_hash": "1"}, {"git_sha": "y", "config_hash": "1"})
    assert abs(d["shared"]["a"] - 0.3) < 1e-12 and d["outage"] == {"b": -0.4} and d["returned"] == {"c": 0.4}
    assert abs(d["unexplained"]) < 1e-12 and "code_version_changed" in d["causes"]
    assert "config_changed" not in d["causes"] and d["aux_shared_only"]["sources"] == ["a"]
    d2 = decompose.decompose(prev, {**curr, "composite": 1.5})
    assert abs(d2["unexplained"] - 0.2) < 1e-12


# ---------------------------------------------------------------------------
# §9 narrative gap, §11 evidence, §13 interpretation
# ---------------------------------------------------------------------------

def test_narrative_gap_states():
    day = TODAY
    groups = {"m": "media", "k": "market"}
    w = {"m": 1.0, "k": 1.0}
    cfg = {"narrative_gap": {"threshold": 1.5, "min_side_coverage": 0.5}}
    cases = {(3.0, 0.0): "narrative_high_behavior_normal", (0.0, 3.0): "narrative_normal_behavior_high",
             (3.0, 3.0): "both_high", (0.0, 0.0): "both_normal", (np.nan, 3.0): "unknown"}
    for (m, k), want in cases.items():
        Z = pd.DataFrame({"m": [m], "k": [k]}, index=[day])
        got = narrative_gap.narrative_gap(Z, w, groups, day, cfg, {}, ["m", "k"])
        assert got["state"] == want, (m, k, got)


def test_evidence_clustering():
    items = [
        {"id": 1, "date": "2026-11-16", "text": "ناو هواپیمابر آمریکا وارد خلیج فارس شد", "provider": "reuters"},
        {"id": 2, "date": "2026-11-16", "text": "ناو هواپیمابر آمريکا وارد خليج فارس شد", "provider": "yahoo-news"},
        {"id": 3, "date": "2026-11-17", "text": "Embassy staff evacuated from Baghdad", "provider": None},
        {"id": 4, "date": "2026-11-17", "text": "airline suspends Tehran flights", "provider": "ap"},
    ]
    cfg = {"evidence": {"provider_dependencies": {"yahoo-news": "reuters"}}}
    r = evidence.cluster(items, cfg)
    assert r["raw_count"] == 4 and r["n_clusters"] == 3
    assert r["independent_families_min"] == 2 and r["independent_families_max"] == 3
    assert any("نامعلوم" in x for x in r["limitations"])
    r2 = evidence.cluster(list(reversed(items)), cfg)
    assert (r2["n_clusters"], r2["independent_families_min"]) == (r["n_clusters"], r["independent_families_min"])
    assert "نبودِ رویداد نیست" in evidence.cluster([], {})["limitations"][0]


def test_interpretation_limits():
    lim = interpretation.limits({"a": 0.9, "b": 0.1}, {"a": "market", "b": "media"}, 1, 0.4, 0.6,
                                [{"name": "gold", "state": "fetch_error"}], None, None,
                                [{"kind": "alternative_explanation", "text": "بدون سند"},
                                 {"kind": "alternative_explanation", "text": "تعطیلی بازار", "doc": "https://x"}])
    codes = [x["code"] for x in lim]
    assert {"domain_concentration", "single_source", "no_corroboration", "missing_data"} <= set(codes)
    assert codes.count("alternative_explanation") == 1
    assert "شاهد ردکننده" in next(x["text"] for x in lim if x["code"] == "missing_data")


# ---------------------------------------------------------------------------
# §10/§12 lifecycle & dossier, §14 review queue
# ---------------------------------------------------------------------------

def test_lifecycle_transitions():
    st = {"enter": 70, "exit": 60, "jump": 10, "breadth_jump": 2, "end_days": 2, "min_coverage": 0.5}
    idx = pd.date_range("2026-01-01", periods=10)
    score = pd.Series([50, 72, 75, 85, 65, 55, 40, 58, 45, 30], index=idx, dtype=float)
    breadth = pd.Series([0, 1, 1, 2, 1, 1, 1, 1, 0, 0], index=idx, dtype=float)
    cov = pd.Series([1, 1, 1, 1, 1, 1, 0.1, 1, 1, 1], index=idx, dtype=float)   # day 7: coverage drop
    rows = lifecycle.run_lifecycle(score, breadth, cov, st)
    states = [r["state"] for r in rows]
    assert states == ["none", "start", "continuation", "expansion", "continuation", "subsidence",
                      "unknown", "subsidence", "none", "none"], states
    assert rows[6]["episode_id"] == "EP-20260102" and not rows[6]["ended"]   # coverage drop doesn't end
    assert rows[7]["ended"] is True
    assert lifecycle.run_lifecycle(score, breadth, cov, st) == rows               # deterministic
    keys = [lifecycle.notification_key(r) for r in rows]
    assert [k for k in keys if k] == ["EP-20260102:start:2026-01-02", "EP-20260102:expansion:2026-01-04",
                                      "EP-20260102:subsidence:2026-01-08"]
    eps = lifecycle.episodes_from_rows(rows)
    assert eps[0]["end"] == "2026-01-08" and eps[0]["status"] == "closed"
    assert "پوشش" in lifecycle.explain(rows[6], rows[5])
    s2 = lifecycle.settings({}, {"change_mode": {"enter": 65, "exit": 55}})
    assert (s2["enter"], s2["exit"], s2["thresholds_source"]) == (65.0, 55.0, "notify_config.change_mode")


def test_review_queue_and_dossier():
    with tempfile.TemporaryDirectory() as tmp:
        dd = Path(tmp) / "data"
        dd.mkdir()
        (dd / "events.csv").write_text("date,category,level,note\n2026-11-16,carrier,2,SYNTHETIC test note\n",
                                       encoding="utf-8")
        calls = []

        class R:
            status_code = 200

            def __init__(self, b):
                self._b = b

            def json(self):
                return self._b

        upd = {"ok": True, "result": [
            {"update_id": 1, "message": {"chat": {"id": 999}, "text": "/review EP-20261116 data-error hack"}},
            {"update_id": 2, "message": {"chat": {"id": 42}, "text": "/review EP-20261116 insufficient-evidence synthetic"}},
            {"update_id": 3, "message": {"chat": {"id": 42}, "text": "/review EP-20261116 maybe"}},
            {"update_id": 4, "message": {"chat": {"id": 42}, "text": "/note EP-20261116 alt: synthetic alt doc=https://example.org/x"}},
            {"update_id": 5, "message": {"chat": {"id": 42}, "text": "/queue"}},
        ]}

        def post(url, data=None, timeout=None, proxies=None):
            if url.endswith("/getUpdates"):
                return R(upd)
            calls.append(data)
            return R({"ok": True})
        st = notify.process_telegram_commands("1:x", "42", {}, {}, post=post, log_fn=lambda _: None,
                                              now_utc=pd.Timestamp("2026-11-17T08:00Z"), review_dir=dd)
        assert st["update_offset"] == 5 and len(calls) == 4
        rv = dossier.reviews_for(dd / "reviews.csv", "EP-20261116")
        assert [r["verdict"] for r in rv] == ["insufficient-evidence"] and "42" not in rv[0]["reviewer"]
        nt = dossier.notes_for(dd / "analyst_notes.csv", "EP-20261116")
        assert nt[0]["kind"] == "alternative_explanation" and nt[0]["doc"] == "https://example.org/x"
        ep = {"episode_id": "EP-20261116", "start": "2026-11-16", "end": None, "status": "open"}
        d = dossier.build(ep, {"evidence": dossier.load_evidence(dd / "events.csv", None, "2026-11-15", "2026-11-17")},
                          {"reviews": dd / "reviews.csv", "notes": dd / "analyst_notes.csv"})
        assert d["review"]["current"] == "insufficient-evidence"
        assert d["computed"]["evidence"][0]["published_time"] is None                # not fabricated
        pub = json.dumps(dossier.public_view(d), ensure_ascii=False)
        assert "reviewer" not in pub and "rv-" not in pub
        p, changed = dossier.write(d, Path(tmp) / "dos")
        assert changed and dossier.write(d, Path(tmp) / "dos")[1] is False         # idempotent
        try:
            dossier.add_review(dd / "reviews.csv", "EP-20261116", "real", "", pd.Timestamp("2026-11-17T08:00Z"))
            raise AssertionError("invalid verdict must fail")
        except ValueError:
            pass
        # feedback never changes the official score
        _, sm_a, _ = run(tmp=tmp, sub="a", data_dir=Path(tmp) / "empty")
        _, sm_b, _ = run(tmp=tmp, sub="b", data_dir=dd)
    assert sm_a["score_all"] == sm_b["score_all"] and sm_a["weights"] == sm_b["weights"]


def test_dossier_from_pipeline():
    """Synthetic upward drift produces an episode; its dossier is written only under the temp output."""
    def surge(stream, start, end):
        s = synth_fetcher(stream, start, end)
        s.iloc[-8:] *= 1.6 if stream.get("direction", 1) > 0 else 0.4
        return s
    with tempfile.TemporaryDirectory() as tmp:
        _, sm, out = run(fetcher=surge, tmp=tmp)
        files = sorted((out / "dossiers").glob("EP-*.json")) if (out / "dossiers").exists() else []
        if sm["lifecycle"] and sm["lifecycle"]["episode_id"]:
            assert files and (out / "dossiers_public" / files[-1].name).exists()
            j = json.loads(files[-1].read_text(encoding="utf-8"))
            assert j["episode_id"].startswith("EP-") and "contributing_sources" in j["computed"]
        _, sm2, _ = run(fetcher=surge, tmp=tmp)                                   # same input again
        assert sm2["dossiers_written"] == [] and sm2["input_hash"] == sm["input_hash"]


ALL = [
    test_coverage_outage_never_improves, test_pipeline_outage_keeps_denominator, test_health_states_distinguished,
    test_shared_path_and_sensitivity_base, test_target_window_rules, test_issued_ledger_separate_and_idempotent,
    test_calendar_units_and_tz, test_missing_and_partial_day_in_pipeline, test_snapshot_dedupe_and_replay,
    test_restart_and_duplicate_notifications, test_unknown_status_zero_coverage_and_no_history,
    test_decomposition, test_narrative_gap_states, test_evidence_clustering, test_interpretation_limits,
    test_lifecycle_transitions, test_review_queue_and_dossier, test_dossier_from_pipeline,
]


def run_all():
    before = _tree_hash("logs", "data", "snapshots", "output")
    for t in ALL:
        t()
        print("  ✓", t.__name__)
    assert _tree_hash("logs", "data", "snapshots", "output") == before, "synthetic test wrote into real data dirs!"
    print(f"تست‌های v14 ({len(ALL)} تست، داده‌ی ساختگی) پاس شد.")


if __name__ == "__main__":
    run_all()
