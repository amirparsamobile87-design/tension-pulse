"""Per-source evaluation stub for the explanatory signals added in the free-sources PR.

For every new stream (role=explanatory, path under data/free/) it reports, from the signal's own CSV:
  coverage      share of days in [first, last] with a value
  missingness   share of days that are unknown (empty cell or no row) — unknown is NEVER counted as calm
  false_alarm   share of *normal* days (outside episodes +/- 45 d) with robust_z >= breadth.group_threshold
  lead/lag      lead_lag.first_crossing on the signal's robust z (only when the CSV covers an episode)
and, with --full, scripts/new_source_report.compare_source (two full main.run passes; slow).

Nothing here changes weights. Descriptive only: two wars are not evidence of predictive power (PROTOCOL.md).

    python scripts/run_new_source_reports.py                  # all new streams -> reports/new_sources/<name>.txt
    python scripts/run_new_source_reports.py usd_ils --full
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import features  # noqa: E402
import lead_lag  # noqa: E402

OUT_DIR = BASE / "reports" / "new_sources"


def new_streams(cfg: dict) -> list[dict]:
    return [s for s in cfg.get("streams", []) if s.get("role") == "explanatory"
            and str(s.get("path", "")).startswith("data/free/")]


def load_signal(path: Path) -> pd.Series:
    if not path.exists():
        return pd.Series(dtype="float64")
    df = pd.read_csv(path, parse_dates=["date"])
    if df.empty:
        return pd.Series(dtype="float64")
    s = pd.to_numeric(df.set_index("date")["value"], errors="coerce").sort_index()
    s.index = s.index.normalize()
    s = s[~s.index.duplicated(keep="last")]
    return s.asfreq("D")             # missing days -> NaN (unknown)


def normal_mask(idx: pd.DatetimeIndex, episodes: list[dict], pad: int = 45) -> pd.Series:
    m = pd.Series(True, index=idx)
    for ep in episodes:
        s = pd.Timestamp(ep["start"]).normalize()
        e = s + pd.Timedelta(days=int(ep.get("duration_days", 14)))
        m[(idx >= s - pd.Timedelta(days=pad)) & (idx <= e + pd.Timedelta(days=pad))] = False
    return m


def evaluate(stream: dict, cfg: dict) -> dict:
    s = load_signal(BASE / stream["path"])
    res = {"name": stream["name"], "group": stream.get("group"), "has_history": stream.get("has_history"),
           "days": int(len(s)), "coverage": None, "missingness": None, "false_alarm_rate": None, "lead_lag": "n/a"}
    if s.empty:
        res["note"] = "no data collected yet -> all metrics unknown"
        return res
    res["coverage"] = round(float(s.notna().mean()), 3)
    res["missingness"] = round(float(s.isna().mean()), 3)
    thr = float(cfg.get("breadth", {}).get("group_threshold", 1.5))
    window, minp = int(cfg.get("baseline_days", 60)), int(cfg.get("min_baseline_days", 20))
    z = features.robust_z(s, window=window, min_periods=minp) * int(stream.get("direction", 1))
    normal = normal_mask(z.index, cfg.get("episodes", [])) & z.notna()
    if normal.sum() >= 10:
        res["false_alarm_rate"] = round(float((z[normal] >= thr).mean()), 3)
    covers = [ep for ep in cfg.get("episodes", []) if s.index.min() < pd.Timestamp(ep["start"]) - pd.Timedelta(days=60)]
    if covers:
        ll = lead_lag.first_crossing(pd.DataFrame({f"grp_{stream['name']}": z}), covers, threshold=thr)
        res["lead_lag"] = "; ".join(f"{r['جنگ']}: {r['روز عبور']} (gap {r['فاصله']})" for _, r in ll.iterrows())
    return res


def format_report(r: dict) -> str:
    lines = [f"New-source report: {r['name']} (group {r['group']}, has_history={r['has_history']})", "=" * 60]
    for k in ("days", "coverage", "missingness", "false_alarm_rate", "lead_lag"):
        v = r.get(k)
        lines.append(f"{k:>17}: {'unknown' if v is None else v}")
    if r.get("note"):
        lines.append(f"note: {r['note']}")
    lines.append("Descriptive only. Weight stays 0 (explanatory); do not tune weights on these numbers.")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="evaluation stub for new explanatory sources")
    ap.add_argument("names", nargs="*")
    ap.add_argument("--full", action="store_true", help="also run new_source_report.compare_source (slow)")
    ap.add_argument("--out", default=str(OUT_DIR))
    args = ap.parse_args()
    cfg = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    streams = [s for s in new_streams(cfg) if not args.names or s["name"] in args.names]
    for st in streams:
        try:
            text = format_report(evaluate(st, cfg))
        except Exception as exc:  # noqa: BLE001
            text = f"{st['name']}: evaluation failed ({str(exc)[:200]})"
        if args.full:
            try:
                from scripts.new_source_report import compare_source  # type: ignore
            except ImportError:
                sys.path.insert(0, str(BASE / "scripts"))
                from new_source_report import compare_source
            try:
                text += "\n\n" + compare_source(cfg, st["name"])
            except Exception as exc:  # noqa: BLE001
                text += f"\n\ncompare_source failed: {str(exc)[:200]}"
        (out / f"{st['name']}.txt").write_text(text + "\n", encoding="utf-8")
        print(text.splitlines()[0], "|", text.splitlines()[3] if len(text.splitlines()) > 3 else "")
    print(f"{len(streams)} reports -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
