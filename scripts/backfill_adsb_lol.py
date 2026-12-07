"""Backfill US-military airlift sub-signals from the adsb.lol historical archive.

The URL pattern https://adsb.lol/data/aircraft-YYYY-MM-DD.json.gz does NOT exist (HTTP 403, verified 2026-12-08).
The real archive is published as GitHub releases:
    https://github.com/adsblol/globe_history_<YEAR>/releases/tag/vYYYY.MM.DD-planes-readsb-prod-0
Each day = a split tar (`.tar.aa` 2 GB + `.tar.ab` 0.1-1.2 GB) containing readsb globe_history
`traces/<xx>/trace_full_<hex>.json` (gzip JSON). We stream the concatenated tar (nothing written to disk except
the per-day output) and keep only US-military hex files (AE0000-AFFFFF).

    python scripts/backfill_adsb_lol.py --check-availability          # GitHub API listing only (~30 requests)
    python scripts/backfill_adsb_lol.py --process --start 2025-06-01 --end 2025-06-30
    python scripts/backfill_adsb_lol.py --process --tar-url <url-of-any-readsb-tar>   # parser check (e.g. mlatonly)

Windows (episodes from config.json -> episodes):
    W1  baseline 2024-06-01 .. 2025-07-31  (contains the June 2025 war)
    W2  baseline 2025-12-01 .. 2026-01-31  + the Feb 2026 war window
Rule: if < 70% of war-window days have usable data -> has_history=false for every airlift sub-signal.
Set GITHUB_TOKEN (optional) to raise the GitHub API rate limit; it is read from env and never printed.
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
import os
import re
import sys
import tarfile
from pathlib import Path

import pandas as pd
import requests

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import adsb_airlift  # noqa: E402

OUT_DIR = BASE / "data" / "backfill"
API = "https://api.github.com/repos/adsblol/globe_history_{year}/releases"
TAG_RE = re.compile(r"^v(\d{4})\.(\d{2})\.(\d{2})-planes-readsb-prod-0$")
TRACE_RE = re.compile(r"trace_full_~?([0-9a-fA-F]{6})\.json$")
WAR_COVERAGE_MIN = 0.70
WINDOWS = {
    "W1_baseline_2024_06_to_2025_07": ("2024-06-01", "2025-07-31"),
    "W2_baseline_2025_12_to_2026_01": ("2025-12-01", "2026-01-31"),
}


def war_windows(cfg_path: Path | None = None) -> dict[str, tuple[str, str]]:
    cfg = json.loads(Path(cfg_path or BASE / "config.json").read_text(encoding="utf-8"))
    out = {}
    for ep in cfg.get("episodes", []):
        s = pd.Timestamp(ep["start"])
        e = s + pd.Timedelta(days=int(ep.get("duration_days", 1)) - 1)
        out[f"war_{s:%Y_%m}"] = (f"{s:%Y-%m-%d}", f"{e:%Y-%m-%d}")
    return out


def _gh_headers() -> dict:
    h = {"Accept": "application/vnd.github+json", "User-Agent": "tension-index-backfill"}
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def list_releases(year: int, get=requests.get, max_pages: int = 15) -> list[dict]:
    url, params, out = API.format(year=year), {"per_page": 100}, []
    for _ in range(max_pages):
        r = get(url, params=params, headers=_gh_headers(), timeout=30)
        if r.status_code in (403, 404, 422, 429):  # 422: listing capped at 1000 items; 403/429: API quota
            if r.status_code != 404:
                print(f"[warn] release listing stopped (HTTP {r.status_code}); remaining days via tag probes")
            return out
        r.raise_for_status()
        out.extend(r.json())
        nxt = r.links.get("next", {}).get("url") if hasattr(r, "links") else None
        if not nxt:
            break
        url, params = nxt, None
    return out


def availability_from_releases(releases: list[dict]) -> dict[str, dict]:
    """date -> {tag, assets:[urls], size_bytes}. Only prod releases whose split tar has an `.aa` part."""
    days: dict[str, dict] = {}
    for rel in releases:
        m = TAG_RE.match(rel.get("tag_name", ""))
        if not m:
            continue
        assets = sorted(rel.get("assets", []), key=lambda a: a["name"])
        parts = [a for a in assets if re.search(r"\.tar(\.a[a-z])?$", a["name"])]
        if not parts:
            continue
        d = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        days[d] = {"tag": rel["tag_name"], "assets": [a["browser_download_url"] for a in parts],
                   "size_bytes": int(sum(a.get("size", 0) for a in parts))}
    return days


TAG_PAGE = "https://github.com/adsblol/globe_history_{year}/releases/tag/{tag}"
ASSET_URL = "https://github.com/adsblol/globe_history_{year}/releases/download/{tag}/{tag}.tar.{part}"


def probe_tags(days: list[str], head=requests.head) -> dict[str, dict]:
    """For days the API listing could not reach: HEAD the public release tag page (no API quota).
    Sizes are unknown in this mode (size_bytes=0); assets are the conventional .tar.aa/.tar.ab names."""
    out = {}
    for d in days:
        y, m, dd = d.split("-")
        tag = f"v{y}.{m}.{dd}-planes-readsb-prod-0"
        try:
            r = head(TAG_PAGE.format(year=y, tag=tag), allow_redirects=True, timeout=20,
                     headers={"User-Agent": "tension-index-backfill"})
        except Exception:  # noqa: BLE001
            continue
        if r.status_code == 200:
            out[d] = {"tag": tag, "assets": [ASSET_URL.format(year=y, tag=tag, part=p) for p in ("aa", "ab")],
                      "size_bytes": 0, "via": "tag_probe"}
    return out


def coverage_table(avail: dict[str, dict], windows: dict[str, tuple[str, str]]) -> list[dict]:
    rows = []
    for name, (s, e) in windows.items():
        days = pd.date_range(s, e, freq="D").strftime("%Y-%m-%d")
        have = [d for d in days if d in avail]
        rows.append({"window": name, "start": s, "end": e, "days": len(days), "available": len(have),
                     "ratio": round(len(have) / len(days), 3) if len(days) else 0.0,
                     "gb": round(sum(avail[d]["size_bytes"] for d in have) / 1e9, 1)})
    return rows


def has_history_decision(rows: list[dict], processed_ratio: dict[str, float] | None = None) -> bool | None:
    """False if any war window has < 70% available days. None (pending) until the signal was actually computed
    from processed archives for >= 70% of each war window; True only then."""
    wars = [r for r in rows if r["window"].startswith("war_")]
    if not wars or any(r["ratio"] < WAR_COVERAGE_MIN for r in wars):
        return False
    if not processed_ratio:
        return None
    return all(processed_ratio.get(r["window"], 0.0) >= WAR_COVERAGE_MIN for r in wars)


# ----------------------------------------------------------------------------- streaming tar processing
class ConcatStream(io.RawIOBase):
    """Read several HTTP bodies back-to-back as one stream (split tar .aa + .ab)."""

    def __init__(self, urls: list[str], get=requests.get):
        self.urls, self.get, self.cur = list(urls), get, None

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        while True:
            if self.cur is None:
                if not self.urls:
                    return 0
                r = self.get(self.urls.pop(0), stream=True, timeout=120, headers={"User-Agent": "tension-index-backfill"})
                r.raise_for_status()
                self.cur = r.raw
            n = self.cur.readinto(b)
            if n:
                return n
            self.cur = None


def iter_us_traces(fileobj, cfg: dict):
    with tarfile.open(fileobj=fileobj, mode="r|*") as tar:
        for m in tar:
            mt = TRACE_RE.search(m.name)
            if not m.isfile() or not mt or not adsb_airlift.is_us_mil_hex(mt.group(1), cfg):
                continue
            raw = tar.extractfile(m).read()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            try:
                yield json.loads(raw)
            except ValueError:
                continue


def process_urls(urls: list[str], cfg: dict) -> pd.DataFrame:
    rows = []
    for obj in iter_us_traces(io.BufferedReader(ConcatStream(urls), buffer_size=1 << 20), cfg):
        rows.extend(adsb_airlift.parse_readsb_trace(obj, cfg))
    if not rows:
        return pd.DataFrame(columns=adsb_airlift.SAMPLE_FIELDS)
    return adsb_airlift.prepare(pd.DataFrame(rows))


def write_day(day: str, samples: pd.DataFrame, cfg: dict, out_dir: Path) -> Path:
    d = pd.Timestamp(day)
    daily = adsb_airlift.compute_daily(samples[samples["date"] == d] if not samples.empty else samples, cfg,
                                       pd.DatetimeIndex([d]))
    rec = {"date": day, "source": "adsblol/globe_history (readsb prod)", "n_samples": int(len(samples)),
           "n_us_hex": int(samples["hex"].nunique()) if not samples.empty else 0,
           "signals": {k: (None if v is None else float(v)) for k, v in daily.iloc[0][adsb_airlift.SIGNALS].items()},
           "coverage_loss": bool(daily.iloc[0]["coverage_loss"]),
           "note": "single-day run: imbalance_3d/7d and unusual_base need consecutive days and stay None here"}
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"adsb_airlift_{day}.json"
    p.write_text(json.dumps(rec, indent=1), encoding="utf-8")
    return p


def write_report(rows: list[dict], decision: bool | None, out_dir: Path, note: str = "") -> Path:
    lines = ["# adsb.lol archive coverage report (US military airlift backfill)", "",
             f"Generated: {pd.Timestamp.now(tz='UTC'):%Y-%m-%d %H:%M} UTC by `scripts/backfill_adsb_lol.py`.", "",
             "Source: GitHub releases `adsblol/globe_history_<year>`, tag `vYYYY.MM.DD-planes-readsb-prod-0` "
             "(the `adsb.lol/data/aircraft-YYYY-MM-DD.json.gz` URL pattern returns HTTP 403 and is not an archive).", "",
             "| window | start | end | days | days with a prod release | ratio | archive size (GB) |",
             "|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['window']} | {r['start']} | {r['end']} | {r['days']} | {r['available']} | {r['ratio']:.0%} "
                     f"| {r['gb']} |")
    dec = {True: "true", False: "false", None: "null (pending: archive available but signals not yet computed)"}[decision]
    lines += ["", f"**Rule:** war-window days with data < {WAR_COVERAGE_MIN:.0%} -> `has_history=false`.", "",
              f"**Decision for all airlift sub-signals:** `has_history = {dec}`", ""]
    if note:
        lines += [note, ""]
    p = out_dir / "adsb_lol_coverage_report.md"
    out_dir.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines), encoding="utf-8")
    return p


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check-availability", action="store_true")
    ap.add_argument("--process", action="store_true")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--tar-url", action="append", default=[], help="process explicit tar part URL(s) (parser check)")
    ap.add_argument("--out", default=str(OUT_DIR))
    args = ap.parse_args()
    out = Path(args.out)
    cfg = adsb_airlift.load_airlift_cfg()
    windows = {**WINDOWS, **war_windows()}

    if args.check_availability:
        releases = []
        for y in (2024, 2025, 2026):
            try:
                releases += list_releases(y)
            except Exception as exc:  # noqa: BLE001
                print(f"[warn] {y}: {str(exc)[:160]}")
        avail = availability_from_releases(releases)
        missing = sorted({d for s_, e_ in windows.values() for d in pd.date_range(s_, e_, freq="D").strftime("%Y-%m-%d")
                          if d not in avail and d <= f"{pd.Timestamp.now(tz='UTC'):%Y-%m-%d}"})
        print(f"probing {len(missing)} window days not reachable via the release listing")
        avail.update(probe_tags(missing))
        out.mkdir(parents=True, exist_ok=True)
        (out / "adsb_lol_availability.json").write_text(
            json.dumps({d: {k: v for k, v in x.items() if k != "assets"} for d, x in sorted(avail.items())}, indent=0),
            encoding="utf-8")
        rows = coverage_table(avail, windows)
        decision = has_history_decision(rows)
        note = ("Archive size is shown only for days found via the release API listing; days found via tag-page "
                "probes (listing capped at 1000 releases / API quota) count as available with unknown size (0 GB). "
                "Signal values for the war windows were NOT computed in this run: each archive day is ~2-3 GB "
                "(streamed, US-hex traces only). Run `--process --start .. --end ..` on a machine with bandwidth, "
                "then re-evaluate has_history from the processed days.") if decision is None else ""
        print(write_report(rows, decision, out, note))
        for r in rows:
            print(r)
        return 0

    if args.process:
        if args.tar_url:
            s = process_urls(args.tar_url, cfg)
            day = s["date"].min().strftime("%Y-%m-%d") if not s.empty else "unknown"
            print(f"parsed {len(s)} US-hex samples, {s['hex'].nunique() if not s.empty else 0} airframes, day {day}")
            print(s["cls"].value_counts().to_dict() if not s.empty else {})
            return 0
        rels = []
        for y in sorted({int(args.start[:4]), int(args.end[:4])}):
            rels += list_releases(y)
        avail = availability_from_releases(rels)
        avail.update(probe_tags([d for d in pd.date_range(args.start, args.end, freq="D").strftime("%Y-%m-%d")
                                 if d not in avail]))
        for d in pd.date_range(args.start, args.end, freq="D").strftime("%Y-%m-%d"):
            if d not in avail:
                print(f"{d}: no archive -> unknown")
                continue
            try:
                p = write_day(d, process_urls(avail[d]["assets"], cfg), cfg, out)
                print(f"{d}: {p}")
            except Exception as exc:  # noqa: BLE001
                print(f"{d}: failed ({str(exc)[:160]}) -> unknown")
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
