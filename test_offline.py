"""تست جامع آفلاین پروژه (v9 + v10 + v11 + v12 + فاز صفر): python test_offline.py"""
import json
import os
import shutil
import subprocess
import tempfile
import zlib
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

import backtest
import build_dashboard
import collectors
import config_check
import features
import lead_lag
import main
import notify
import provenance
import scoring
from scripts import new_source_report, probe_sources
from tests import test_parsers

OLD_SUMMARY_KEYS = {  # کلیدهای v8؛ نباید حذف شوند (notify.py به آن‌ها وابسته است)
    "date", "last_day", "last_hist_day", "score_all", "level_all", "score_hist", "level_hist",
    "breadth_all", "n_groups_all", "breadth_hist", "n_groups_hist", "threshold", "groups",
    "top", "episodes", "warnings"}
OLD_SCORE_COLS = {"composite_hist", "score_hist", "composite_all", "score_all",
                  "breadth_hist", "breadth_all"}


def fake_fetcher(stream, start, end):
    rng = np.random.default_rng(zlib.crc32(stream["name"].encode()))
    days = 90 if stream["source"] == "gdelt" else (end - start).days + 1
    idx = pd.date_range(end - pd.Timedelta(days=days - 1), end, freq="D")
    s = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx)))), index=idx)
    for ep in main.load_config()["episodes"]:
        d = pd.Timestamp(ep["start"])
        s[(s.index >= d - pd.Timedelta(days=5)) & (s.index < d + pd.Timedelta(days=10))] *= 1.4
    s.iloc[-5:] *= 1.3
    return s


def sparse_fetcher(stream, start, end):
    idx = pd.date_range(end - pd.Timedelta(days=89), end, freq="D")
    s = pd.Series(0.0, index=idx)
    s.iloc[::9] = 1.0
    s.iloc[-1] = 3.0
    return s


def _days(n, end="2026-11-17"):
    return pd.date_range(end=end, periods=n, freq="D")


# ---------------------------------------------------------------------------
# تست‌های v9
# ---------------------------------------------------------------------------

def test_coverage():
    idx = _days(5)
    Z = pd.DataFrame({"a": 1.0, "b": 1.0, "c": 1.0}, index=idx)
    w = {"a": 3.0, "b": 1.0, "c": 1.0}
    assert np.allclose(scoring.coverage(Z, w), 1.0)
    Z.loc[idx[-1], "a"] = np.nan
    cov = scoring.coverage(Z, w)
    assert abs(cov.iloc[-1] - 0.4) < 1e-9 and cov.iloc[-1] < 0.6 and cov.iloc[0] == 1.0


def test_coverage_in_pipeline():
    cfg = main.load_config()

    def only_market(stream, start, end):
        s = fake_fetcher(stream, start, end)
        return s if stream.get("group") == "market" else s.iloc[:-10]

    with tempfile.TemporaryDirectory() as tmp:
        report = main.run(cfg, fetcher=only_market, outdir=tmp)
        sm = json.loads((Path(tmp) / "summary.json").read_text(encoding="utf-8"))
    assert sm["coverage_all"] < 0.6 and sm["low_confidence_all"] is True
    assert "کم‌اعتماد" in report and "پوشش داده" in report


def test_percentile_rank():
    inc = pd.Series(np.arange(200, dtype=float), index=_days(200))
    assert scoring.percentile_rank(inc, 100, 30).iloc[-1] > 99
    const = pd.Series(0.0, index=_days(200))
    assert scoring.percentile_rank(const, 100, 30).iloc[-1] == 50.0
    jump = pd.Series([0.0] * 100 + [1.0], index=_days(101))
    assert scoring.percentile_rank(jump, 100, 30).iloc[-1] == 100.0
    short = pd.Series(np.arange(20, dtype=float), index=_days(20))
    assert scoring.percentile_rank(short, 100, 30).isna().all()


def test_group_level():
    G = pd.DataFrame({"x": [3.0, -1.0, np.nan], "y": [1.0, 0.5, 2.0], "z": [-2.0, 0.0, np.nan]}, index=_days(3))
    top1 = scoring.group_level(G, top_k=1)
    assert np.allclose(top1.values, [3.0, 0.5, 2.0])
    top5 = scoring.group_level(G, top_k=5)
    assert abs(top5.iloc[0] - (3 + 1 + 0) / 3) < 1e-9 and abs(top5.iloc[2] - 2.0) < 1e-9
    mean = scoring.group_level(G, {"x": 2.0})
    assert abs(mean.iloc[0] - (3 * 2 + 1 + 0) / 4) < 1e-9


def test_robustness_band():
    cols, groups = ["a", "b", "c", "d"], {"a": "g1", "b": "g1", "c": "g2", "d": "g3"}
    w = {c: 1.0 for c in cols}
    day = pd.Timestamp("2026-11-17")
    Z = pd.DataFrame([[4.0, 4.0, 0.2, 0.1]], index=[day], columns=cols)
    b1 = scoring.robustness_band(Z, w, groups, day, seed=3)
    b2 = scoring.robustness_band(Z, w, groups, day, seed=3)
    assert b1 == b2
    assert b1["lo"] <= b1["base"] <= b1["hi"]
    assert b1["dependent_groups"] == ["g1"]
    Z2 = pd.DataFrame([[1.0, 1.0, 1.0, 1.0]], index=[day], columns=cols)
    assert scoring.robustness_band(Z2, w, groups, day)["dependent_groups"] == []


def test_same_weekday():
    idx = pd.date_range("2026-01-05", periods=140, freq="D")
    rng = np.random.default_rng(1)
    s = pd.Series(100.0, index=idx) * np.where(idx.dayofweek >= 5, 0.75, 1.0) * (1 + rng.normal(0, 0.05, len(idx)))
    st = {"direction": -1}
    z_norm = features.directed_z(s, st, 60, 20)
    z_wd = features.directed_z(s, {**st, "baseline": "same_weekday"}, 60, 20)
    we = (idx.dayofweek >= 5) & (np.arange(len(idx)) >= 70)
    assert (z_norm[we] >= 1.5).mean() > 0.8 and (z_wd[we] >= 1.5).mean() < 0.25
    assert features.directed_z(s, st, 60, 20).equals(z_norm)


def test_backward_compat():
    cfg = main.load_config()
    with tempfile.TemporaryDirectory() as tmp:
        main.run(cfg, fetcher=fake_fetcher, outdir=tmp)
        sm = json.loads((Path(tmp) / "summary.json").read_text(encoding="utf-8"))
        sc = pd.read_csv(Path(tmp) / "scores.csv")
    assert OLD_SUMMARY_KEYS <= set(sm)
    assert OLD_SCORE_COLS <= set(sc.columns)
    new_cols = {"coverage_hist", "coverage_all", "pct_hist", "pct_all", "composite_group_mean",
                "composite_group_topk", "score_group_mean", "score_group_topk",
                "composite_hist_long", "accel_3d", "breadth_cascade_3d",
                "score_group_mean_cal", "score_group_topk_cal"}
    assert new_cols <= set(sc.columns)
    assert {"coverage_all", "pct_all", "band_all", "baseline_state", "reference_day", "health", "provenance"} <= set(sm)
    cfg8 = {k: v for k, v in cfg.items() if k not in {
        "baseline_long_days", "min_baseline_long_days", "coverage", "percentile",
        "group_weights", "robustness", "health", "cache", "event_feeds"}}
    cfg8["score"] = {"center": cfg["score"]["center"], "steepness": cfg["score"]["steepness"]}
    with tempfile.TemporaryDirectory() as tmp:
        main.run(cfg8, fetcher=fake_fetcher, outdir=tmp)
        sm8 = json.loads((Path(tmp) / "summary.json").read_text(encoding="utf-8"))
    assert abs(sm8["score_all"] - sm["score_all"]) < 1e-9 and abs(sm8["score_hist"] - sm["score_hist"]) < 1e-9


# ---------------------------------------------------------------------------
# تست‌های v10
# ---------------------------------------------------------------------------

def test_v10_lead_lag_and_config_check():
    lead_lag.selftest()
    config_check.selftest()
    cfg = main.load_config()
    cfg["streams"][0]["direction"] = 2
    try:
        main.run(cfg, fetcher=fake_fetcher)
        raise AssertionError("باید ValueError می‌داد")
    except ValueError as e:
        assert "direction" in str(e) and cfg["streams"][0]["name"] in str(e)


def test_v10_health_and_reference_day():
    cfg = main.load_config()
    today = pd.Timestamp("2026-11-17")

    def stale_gdelt(stream, start, end):
        s = fake_fetcher(stream, start, end)
        return s if stream.get("group") == "market" else s.iloc[:-5]

    with tempfile.TemporaryDirectory() as tmp:
        report = main.run(cfg, fetcher=stale_gdelt, today=today, outdir=tmp)
        sm = json.loads((Path(tmp) / "summary.json").read_text(encoding="utf-8"))
    assert sm["last_day"] == "2026-11-17"
    assert sm["reference_day"] == "2026-11-12"
    assert "⚠️" in report and "سلامت منابع فعال" in report
    assert any(h["stale"] for h in sm["health"])


def test_v10_provenance_and_preregister():
    eps = [{"name": "w1", "start": "2025-06-13"}]
    with patch.object(subprocess, "check_output", return_value="2025-01-10T00:00:00+00:00\n"):
        ok, _ = provenance.check_tag_preregistered("ref-20250110", eps)
        assert ok is True
    with patch.object(subprocess, "check_output", return_value="2025-07-01T00:00:00+00:00\n"):
        late, _ = provenance.check_tag_preregistered("ref-20250701", eps)
        assert late is False
    with patch.object(subprocess, "check_output", side_effect=FileNotFoundError("no git")):
        no, _ = provenance.check_tag_preregistered("missing-tag", eps)
        assert no is False
        assert provenance.git_sha() in ("unknown", os.environ.get("GITHUB_SHA", "unknown"))

    if shutil.which("git"):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo, check=True)
            (repo / "a.txt").write_text("1", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            env = {**os.environ, "GIT_AUTHOR_DATE": "2025-01-10T00:00:00Z", "GIT_COMMITTER_DATE": "2025-01-10T00:00:00Z"}
            subprocess.run(["git", "commit", "-q", "-m", "early"], cwd=repo, env=env, check=True)
            subprocess.run(["git", "tag", "ref-20250110"], cwd=repo, check=True)
            ok_real, _ = provenance.check_tag_preregistered("ref-20250110", eps, repo_dir=repo)
            assert ok_real is True


def test_v10_parsers():
    test_parsers.test_saved_fixtures()
    test_parsers.test_parsers_with_mock_fixtures()


# ---------------------------------------------------------------------------
# تست‌های v11 و v12
# ---------------------------------------------------------------------------

def test_v11_sources_and_event_suggester():
    # ۱) spread_vs در features.transform و collectors.fetch_stream
    idx = _days(10)
    s1 = pd.Series([100, 102, 104, 106, 108, 120, 122, 124, 126, 128], index=idx, dtype=float)
    s2 = pd.Series([100, 101, 102, 103, 104, 105, 106, 107, 108, 109], index=idx, dtype=float)
    sp = features.transform(s1, "spread_vs", vs_series=s2)
    assert abs(sp.iloc[5] - ((120 / 100 - 1) - (105 / 100 - 1))) < 1e-9

    # ۲) کش سری‌های تاریخی (fetch_with_cache)
    calls = []

    def counting_fetcher(st, s, e):
        calls.append((s, e))
        d_idx = pd.date_range(s, e, freq="D")
        return pd.Series(np.arange(len(d_idx), dtype=float), index=d_idx)

    with tempfile.TemporaryDirectory() as tmp:
        cdir = Path(tmp) / "cache"
        st_y = {"name": "oil_brent", "source": "yahoo"}
        r1 = collectors.fetch_with_cache(st_y, pd.Timestamp("2026-11-01"), pd.Timestamp("2026-11-10"), fetcher=counting_fetcher, cache_dir=cdir, refresh_days=3)
        assert len(r1) == 10 and len(calls) == 1
        r2 = collectors.fetch_with_cache(st_y, pd.Timestamp("2026-11-01"), pd.Timestamp("2026-11-12"), fetcher=counting_fetcher, cache_dir=cdir, refresh_days=3)
        assert len(r2) == 12 and len(calls) == 2
        assert calls[1][0] == pd.Timestamp("2026-11-07")

    # ۳) پیشنهاددهنده‌ی رویدادهای غیرعددی و پارسر سخت‌گیر USNI
    rss_xml = """<rss><channel><item><title>Iran Travel Advisory: Level 4 Do Not Travel</title><link>https://example.test/ir</link><pubDate>Mon, 16 Nov 2026 12:00:00 GMT</pubDate></item></channel></rss>"""
    usni_ok = "<html><h1>USNI News Fleet and Marine Tracker: Nov. 16, 2026</h1><p>USS Abraham Lincoln (CVN-72) is in the Red Sea.</p></html>"
    usni_bad = "<html><h1>Random News Page</h1><p>Nothing here.</p></html>"

    class FakeResp:
        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            return None

    with tempfile.TemporaryDirectory() as tmp:
        p_csv = Path(tmp) / "events_pending.csv"
        e_csv = Path(tmp) / "events.csv"
        feeds = [
            {"name": "us_travel", "kind": "rss", "url": "https://example.test/rss", "enabled": True},
            {"name": "usni", "kind": "usni", "url": "https://example.test/usni_ok", "enabled": True},
            {"name": "usni_broken", "kind": "usni", "url": "https://example.test/usni_bad", "enabled": True},
        ]

        def fake_get(url, headers=None, timeout=25):
            if "rss" in url:
                return FakeResp(rss_xml)
            if "usni_ok" in url:
                return FakeResp(usni_ok)
            return FakeResp(usni_bad)

        added, errs = collectors.suggest_events_from_feeds(feeds, pending_path=p_csv, events_path=e_csv, get_fn=fake_get)
        assert len(added) == 2 and len(errs) == 1
        assert "USS Abraham Lincoln (CVN-72)" in p_csv.read_text(encoding="utf-8")

    # ۴) گزارش مقایسه منبع جدید (new_source_report)
    rep = new_source_report.compare_source(main.load_config(), "ovx_volatility", fetcher=fake_fetcher)
    assert "ovx_volatility" in rep and "placebo" in rep


def test_v12_cascade_and_peacetime_anchor():
    # تست گستره‌ی آبشاری ۳روزه: دو گروه در دو روز متوالی بالا می‌روند -> هم‌زمان=۱، آبشاری ۳روزه=۲
    idx = _days(4)
    G = pd.DataFrame({
        "logistics": [0.0, 2.2, 0.2, 0.1],
        "combat":    [0.0, 0.1, 2.4, 0.2],
    }, index=idx)
    b_same = scoring.breadth(G, 1.5)
    b_casc = scoring.cascade_breadth(G, 1.5, window=3)
    assert b_same.iloc[2] == 1 and b_casc.iloc[2] == 2

    # تست لنگر صلح منجمد: در دوره آرام مقدار=100±1 است؛ اگر 60 روز بحران مقدار=150 بماند،
    # z متحرک پایین می‌آید اما peacetime_directed_z همچنان بالا می‌ماند!
    idx_long = pd.date_range("2025-01-01", periods=150, freq="D")
    rng = np.random.default_rng(5)
    vals = np.concatenate([
        100.0 + rng.normal(0, 1.0, 50),   # 50 روز اول: صلح کامل
        150.0 + rng.normal(0, 1.0, 100),  # 100 روز بعدی: بحران فرسایشی
    ])
    s = pd.Series(vals, index=idx_long)
    controls = [{"name": "calm", "date": "2025-01-25"}]
    zp = scoring.peacetime_directed_z(s, {"direction": 1}, controls, lead_days=10, aftermath_days=10, min_obs=10)
    assert zp.iloc[-1] >= 8.0


def test_phase0_mode_and_target():
    import json as _json
    import backtest
    import target
    cfg = main.load_config()
    assert cfg["target"]["horizon_days"] == 3 and cfg["target"]["conflict_calm_days"] == 14
    with tempfile.TemporaryDirectory() as tmp:
        report = main.run(cfg, fetcher=fake_fetcher, outdir=tmp)
        sm = _json.loads((Path(tmp) / "summary.json").read_text(encoding="utf-8"))
        meta = _json.loads((Path(tmp) / "run_meta.json").read_text(encoding="utf-8"))
        assert sm["data_mode"] == "SYNTHETIC_TEST" and meta["mode"] == "SYNTHETIC_TEST"
        assert "MODE: SYNTHETIC_TEST" in report and "داده‌ی ساختگی" in report
        assert sm["active_conflict"]["state"] in ("NO_DATA", "PEACE", "ACTIVE_CONFLICT")
        scores = pd.read_csv(Path(tmp) / "scores.csv", parse_dates=["date"], index_col="date")
        res = backtest.run_backtest(scores, cfg, mode=meta["mode"])
        txt = backtest.render(res)
        assert "MODE: SYNTHETIC_TEST" in txt
        assert "منشأ داده معلوم نیست" in backtest.render(backtest.run_backtest(scores, cfg))   # بدون meta: واقعی فرض نمی‌شود
    target.selftest()
    # امتیاز اصلی با فایل هدف عوض نمی‌شود: وجود/عدم وجود ردیف‌های هدف
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp) / "t.csv"
        target.append_target(tp, "2026-11-10", "تست")
        cfg2 = {**cfg, "target": {**cfg["target"], "file": str(tp)}}
        main.run(cfg2, fetcher=fake_fetcher, outdir=tmp, today="2026-11-17")
        a = _json.loads((Path(tmp) / "summary.json").read_text(encoding="utf-8"))
        assert a["active_conflict"]["state"] == "ACTIVE_CONFLICT"
    with tempfile.TemporaryDirectory() as tmp:
        main.run(cfg, fetcher=fake_fetcher, outdir=tmp, today="2026-11-17")
        b = _json.loads((Path(tmp) / "summary.json").read_text(encoding="utf-8"))
    assert abs(a["score_all"] - b["score_all"]) < 1e-9 and abs(a["score_hist"] - b["score_hist"]) < 1e-9


if __name__ == "__main__":
    cfg = main.load_config()
    with tempfile.TemporaryDirectory() as tmp:
        report = main.run(cfg, fetcher=fake_fetcher, outdir=tmp)
        sc = pd.read_csv(Path(tmp) / "scores.csv")
        assert (Path(tmp) / "report.txt").exists()
        assert {"breadth_hist", "breadth_all", "breadth_cascade_3d", "grp_logistics", "grp_combat"} <= set(sc.columns)

    z = features.directed_z(sparse_fetcher({}, None, pd.Timestamp("2026-11-12")),
                            {"direction": 1, "min_scale": 1.0}, 60, 20)
    assert 0 < z.iloc[-1] < 5
    for t in (
        test_coverage,
        test_coverage_in_pipeline,
        test_percentile_rank,
        test_group_level,
        test_robustness_band,
        test_same_weekday,
        test_backward_compat,
        test_v10_lead_lag_and_config_check,
        test_v10_health_and_reference_day,
        test_v10_provenance_and_preregister,
        test_v10_parsers,
        probe_sources.selftest,
        test_v11_sources_and_event_suggester,
        test_v12_cascade_and_peacetime_anchor,
        build_dashboard.selftest,
        test_phase0_mode_and_target,
    ):
        t()
        print("  ✓", t.__name__)
    print(report)
    print("\nتست آفلاین جامع (v9 + v10 + v11 + v12 + فاز صفر) موفق بود.")
