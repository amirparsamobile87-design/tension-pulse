"""تحلیل تقدم و تأخر گروه‌های شاخص تنش (Lead-Lag) نسبت به شروع جنگ‌ها."""
from __future__ import annotations

import argparse
from typing import Any

import numpy as np
import pandas as pd


def _ep_bounds(ep: dict[str, Any], default_duration: int = 14) -> tuple[pd.Timestamp, pd.Timestamp]:
    start = pd.Timestamp(ep["start"]).normalize()
    if ep.get("end"):
        end = pd.Timestamp(ep["end"]).normalize()
    else:
        dur = int(ep.get("duration_days", default_duration))
        end = start + pd.Timedelta(days=max(dur - 1, 0))
    return start, end


def baseline_rates(
    G: pd.DataFrame,
    episodes: list[dict[str, Any]],
    threshold: float,
    exclude_days: int = 45,
    default_duration: int = 14,
) -> dict[str, float]:
    """نرخ پایه: درصد روزهای غیرجنگی (دورتر از exclude_days روز از هر جنگ) که گروه >= threshold بوده است."""
    if G.empty:
        return {}
    idx = pd.DatetimeIndex(pd.to_datetime(G.index)).normalize()
    non_war = pd.Series(True, index=idx)
    for ep in episodes:
        s, e = _ep_bounds(ep, default_duration=default_duration)
        non_war &= (idx < s - pd.Timedelta(days=exclude_days)) | (idx > e + pd.Timedelta(days=exclude_days))

    grp_cols = [c for c in G.columns if c.startswith("grp_")]
    sub = G.loc[non_war.values, grp_cols]
    rates: dict[str, float] = {}
    for col in grp_cols:
        valid = sub[col].dropna()
        rates[col] = float("nan") if valid.empty else round(float((valid >= threshold).mean() * 100.0), 2)
    return rates


def first_crossing(
    G: pd.DataFrame,
    episodes: list[dict[str, Any]],
    threshold: float,
    lookback_days: int = 60,
    exclude_days: int = 45,
    default_duration: int = 14,
) -> pd.DataFrame:
    """برای هر جنگ و هر گروه (grp_*) اولین روز در [start - lookback_days, start) که گروه >= threshold شد."""
    df = G.copy()
    df.index = pd.DatetimeIndex(pd.to_datetime(df.index)).normalize()
    df = df.sort_index()

    grp_cols = [c for c in df.columns if c.startswith("grp_")]
    rates = baseline_rates(df, episodes, threshold, exclude_days=exclude_days, default_duration=default_duration)

    rows: list[dict[str, Any]] = []
    for ep in episodes:
        ep_name = ep.get("name", str(ep["start"]))
        start = pd.Timestamp(ep["start"]).normalize()
        win = df.loc[(df.index >= start - pd.Timedelta(days=int(lookback_days))) & (df.index < start)]

        for col in grp_cols:
            base_rate = rates.get(col, float("nan"))
            if win.empty or win[col].dropna().empty:
                rows.append({
                    "گروه": col,
                    "جنگ": ep_name,
                    "روز عبور": "داده نبود",
                    "فاصله": np.nan,
                    "نرخ پایه": base_rate,
                })
                continue
            crossed = win[win[col] >= threshold]
            if crossed.empty:
                rows.append({
                    "گروه": col,
                    "جنگ": ep_name,
                    "روز عبور": "هرگز",
                    "فاصله": np.nan,
                    "نرخ پایه": base_rate,
                })
            else:
                first_day = crossed.index[0]
                rows.append({
                    "گروه": col,
                    "جنگ": ep_name,
                    "روز عبور": first_day.strftime("%Y-%m-%d"),
                    "فاصله": int((start - first_day).days),
                    "نرخ پایه": base_rate,
                })
    return pd.DataFrame(rows, columns=["گروه", "جنگ", "روز عبور", "فاصله", "نرخ پایه"])


def selftest() -> None:
    dates = pd.date_range("2025-01-01", "2025-06-20", freq="D")
    rng = np.random.default_rng(7)
    G = pd.DataFrame({
        "grp_logistics": rng.normal(0.0, 0.25, len(dates)),
        "grp_combat": rng.normal(0.0, 0.25, len(dates)),
        "grp_nodata": np.nan,
    }, index=dates)
    war_start = pd.Timestamp("2025-06-13")
    G.loc[war_start - pd.Timedelta(days=5):war_start, "grp_logistics"] = 2.4
    G.loc[war_start:, "grp_combat"] = 2.6

    eps = [{"name": "جنگ تست", "start": "2025-06-13", "duration_days": 12}]
    tbl = first_crossing(G, eps, threshold=1.5, lookback_days=60)
    r_log = tbl[tbl["گروه"] == "grp_logistics"].iloc[0]
    r_cmb = tbl[tbl["گروه"] == "grp_combat"].iloc[0]
    r_nd = tbl[tbl["گروه"] == "grp_nodata"].iloc[0]
    assert r_log["روز عبور"] == "2025-06-08" and int(r_log["فاصله"]) == 5, r_log.to_dict()
    assert r_cmb["روز عبور"] == "هرگز" and pd.isna(r_cmb["فاصله"]), r_cmb.to_dict()
    assert r_nd["روز عبور"] == "داده نبود" and pd.isna(r_nd["فاصله"]), r_nd.to_dict()
    assert r_log["نرخ پایه"] == 0.0, r_log.to_dict()
    print("OK: lead_lag selftest passed.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    if ap.parse_args().selftest:
        selftest()
