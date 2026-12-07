"""US military air-logistics sub-signals (group military_logistics, explanatory, weight 0).

    python adsb_airlift.py --poll                    # one poll of the /v2/mil feed -> logs/airlift_samples.csv
    python adsb_airlift.py --poll --loop 60 --interval 300   # dense sampling (needed for orbit/coronet)
    python adsb_airlift.py --summarize               # -> data/free/airlift_*.csv
    python adsb_airlift.py --selftest

Classification (config: adsb_config.json -> us_military_airlift):
  primary   = ICAO hex in AE0000-AFFFFF  AND  type code in airlift_types / tanker_types
  secondary = callsign ^RCH/^REACH/^IRON/^JAKE — recorded as evidence only, never sufficient on its own.

Daily sub-signals (UTC day; None = unknown, never 0):
  airlift_inbound                 unique airlift airframes crossing outside -> inside middle_east_geofence
  airlift_direction_imbalance_3d  sum(inbound - outbound) over the trailing 3 days (None if any day unknown)
  airlift_direction_imbalance_7d  same over 7 days
  airlift_unique_airframes        unique airlift airframes seen in the geofence or within 30 nm of a transit base
  airlift_tanker_coronet          unique tankers crossing lon<0 -> lon>0 eastbound above FL200
  airlift_tanker_orbit            unique tankers in a tanker_orbit_region for >30 min with circular heading
                                  std > 45 deg or median gs < 250 kt (distinct from the older adsb_tanker_orbit)
  airlift_unusual_base            airlift landings (<2000 ft / ground) at a 0.2-deg airfield cell inside the
                                  geofence whose baseline (previous baseline_days) is < 2 landings/week
Coverage proxy: if any 6-h window of the day has < coverage_proxy_min_aircraft_per_6h distinct US-hex aircraft,
the day is coverage_loss=True and ALL sub-signals are None (a warning is logged).
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import re
import sys
import time
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent
log = logging.getLogger("adsb_airlift")
if not log.handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")

SAMPLE_FIELDS = ["ts_utc", "hex", "callsign", "type", "cls", "evidence", "lat", "lon", "alt_baro", "gs", "track"]
SIGNALS = ["airlift_inbound", "airlift_direction_imbalance_3d", "airlift_direction_imbalance_7d",
           "airlift_unique_airframes", "airlift_tanker_coronet", "airlift_tanker_orbit", "airlift_unusual_base"]
NM_KM = 1.852
FL200_FT = 20000
ORBIT_MIN_MINUTES = 30
ORBIT_HEADING_STD = 45.0
ORBIT_MAX_GS = 250.0
LANDING_ALT_FT = 2000
LANDING_MAX_GS = 200.0
UNUSUAL_PER_WEEK = 2.0
CELL_DEG = 0.2


# ----------------------------------------------------------------------------- config & classification
def load_airlift_cfg(path: Path | None = None) -> dict:
    p = Path(path) if path else BASE / "adsb_config.json"
    return json.loads(p.read_text(encoding="utf-8"))["us_military_airlift"]


def _norm(s: Any) -> str:
    return "".join(ch for ch in str(s or "").upper() if ch.isalnum())


def is_us_mil_hex(hex_code: Any, cfg: dict) -> bool:
    h = str(hex_code or "").strip().lstrip("~").upper()
    if not re.fullmatch(r"[0-9A-F]{6}", h):
        return False
    lo, hi = int(cfg["hex_range"]["start"], 16), int(cfg["hex_range"]["end"], 16)
    return lo <= int(h, 16) <= hi


def callsign_evidence(callsign: Any, cfg: dict) -> bool:
    cs = str(callsign or "").strip().upper()
    return bool(cs) and any(re.match(p, cs) for p in cfg["callsign_patterns"])


def classify_airlift(ac: dict, cfg: dict) -> tuple[str | None, str]:
    """Return (cls, evidence). cls in {"airlift", "tanker", None}. A callsign alone never classifies."""
    if not is_us_mil_hex(ac.get("hex"), cfg):
        return None, ""
    t = _norm(ac.get("t") or ac.get("type"))
    cs = callsign_evidence(ac.get("flight") or ac.get("callsign"), cfg)
    ev = "hex+type" + ("+callsign" if cs else "")
    if t and t in {_norm(x) for x in cfg["airlift_types"]}:
        return "airlift", ev
    if t and t in {_norm(x) for x in cfg["tanker_types"]}:
        return "tanker", ev
    return None, ("callsign_only" if cs else "")


def haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(a)) / NM_KM


def in_geofence_nm(lat: float, lon: float, center: dict) -> bool:
    return haversine_nm(lat, lon, center["lat"], center["lon"]) <= float(center.get("radius_nm", 30))


def in_box(lat: float, lon: float, box: dict) -> bool:
    return box["lat_min"] <= lat <= box["lat_max"] and box["lon_min"] <= lon <= box["lon_max"]


def _box_mask(df: pd.DataFrame, box: dict) -> pd.Series:
    """Row mask (a plain list would select *columns* when the frame is empty)."""
    return pd.Series([in_box(la, lo, box) for la, lo in zip(df["lat"], df["lon"])], index=df.index, dtype=bool)


def near_transit_base(lat: float, lon: float, cfg: dict) -> str:
    for name, b in cfg["transit_bases"].items():
        if in_geofence_nm(lat, lon, b):
            return name
    return ""


def _alt_ft(v: Any) -> float | None:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    if str(v).strip().lower() == "ground":
        return 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ----------------------------------------------------------------------------- samples
def sample_rows(ac_list: Iterable[dict], cfg: dict, ts: pd.Timestamp) -> list[dict]:
    """All US-hex aircraft with a position (needed by the coverage proxy), tagged with their airlift class."""
    rows = []
    for ac in ac_list:
        if not is_us_mil_hex(ac.get("hex"), cfg) or ac.get("lat") is None or ac.get("lon") is None:
            continue
        cls, ev = classify_airlift(ac, cfg)
        rows.append({"ts_utc": ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "hex": str(ac.get("hex")).lstrip("~").lower(),
                     "callsign": str(ac.get("flight") or "").strip(), "type": ac.get("t", "") or "",
                     "cls": cls or "", "evidence": ev, "lat": ac["lat"], "lon": ac["lon"],
                     "alt_baro": ac.get("alt_baro", ""), "gs": ac.get("gs", ""), "track": ac.get("track", "")})
    return rows


def parse_readsb_trace(obj: dict, cfg: dict) -> list[dict]:
    """readsb globe_history `trace_full_<hex>.json` -> sample rows (US-hex only).
    trace entry: [dt_s, lat, lon, alt ('ground'|ft|None), gs, track, flags, vrate, aircraft_dict|None, ...]"""
    hex_code = str(obj.get("icao", "")).lstrip("~").lower()
    if not is_us_mil_hex(hex_code, cfg):
        return []
    t0 = float(obj.get("timestamp", 0))
    actype, callsign = obj.get("t", ""), ""
    rows = []
    for e in obj.get("trace") or []:
        if not isinstance(e, list) or len(e) < 6 or e[1] is None or e[2] is None:
            continue
        if len(e) > 8 and isinstance(e[8], dict) and e[8].get("flight"):
            callsign = str(e[8]["flight"]).strip()
        ac = {"hex": hex_code, "t": actype, "flight": callsign}
        cls, ev = classify_airlift(ac, cfg)
        rows.append({"ts_utc": pd.Timestamp(t0 + float(e[0]), unit="s").strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "hex": hex_code, "callsign": callsign, "type": actype, "cls": cls or "", "evidence": ev,
                     "lat": e[1], "lon": e[2], "alt_baro": e[3], "gs": e[4], "track": e[5]})
    return rows


def load_samples(path: Path) -> pd.DataFrame:
    if not Path(path).exists():
        return pd.DataFrame(columns=SAMPLE_FIELDS)
    return prepare(pd.read_csv(path, dtype={"hex": str, "cls": str, "evidence": str}))


def prepare(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["ts"] = pd.to_datetime(df["ts_utc"], utc=True).dt.tz_localize(None)
    df["alt_ft"] = df["alt_baro"].map(_alt_ft)
    for c in ("lat", "lon", "gs", "track"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["cls"] = df["cls"].fillna("")
    df["date"] = df["ts"].dt.normalize()
    return df.sort_values(["hex", "ts"]).reset_index(drop=True)


# ----------------------------------------------------------------------------- coverage
def coverage_by_day(df: pd.DataFrame, cfg: dict, days: pd.DatetimeIndex) -> pd.DataFrame:
    """min over the four 6-h windows of distinct US-hex aircraft; a window with no samples counts as 0."""
    thr = int(cfg["coverage_proxy_min_aircraft_per_6h"])
    out = []
    win = df.assign(win=df["ts"].dt.floor("6h")).groupby("win")["hex"].nunique() if not df.empty else pd.Series(dtype=int)
    for d in days:
        counts = [int(win.get(d + pd.Timedelta(hours=h), 0)) for h in (0, 6, 12, 18)]
        mn = min(counts)
        out.append({"date": d, "min_6h_aircraft": mn, "coverage_loss": mn < thr})
    return pd.DataFrame(out).set_index("date") if out else pd.DataFrame(columns=["min_6h_aircraft", "coverage_loss"])


# ----------------------------------------------------------------------------- sub-signals
def crossings(df: pd.DataFrame, box: dict) -> pd.DataFrame:
    """Per airlift sample, whether this sample is inside the box and the previous sample of the same hex was not
    (inbound) or vice versa (outbound). The previous sample may be from an earlier day."""
    a = df[df["cls"] == "airlift"].copy()
    if a.empty:
        return a.assign(inbound=False, outbound=False)
    a["inside"] = [in_box(la, lo, box) for la, lo in zip(a["lat"], a["lon"])]
    prev = a.groupby("hex")["inside"].shift(1)
    a["inbound"] = a["inside"] & prev.eq(False)
    a["outbound"] = (~a["inside"]) & prev.eq(True)
    return a


def circ_std_deg(angles: Iterable[float]) -> float:
    r = np.deg2rad(np.asarray([x for x in angles if x is not None and not np.isnan(x)], dtype=float))
    if r.size < 2:
        return 0.0
    R = math.hypot(np.cos(r).mean(), np.sin(r).mean())
    return float(np.rad2deg(math.sqrt(-2 * math.log(max(R, 1e-12)))))


def tanker_orbit_hexes(day_df: pd.DataFrame, cfg: dict) -> set[str]:
    hits: set[str] = set()
    t = day_df[day_df["cls"] == "tanker"]
    for region in cfg["tanker_orbit_regions"].values():
        r = t[_box_mask(t, region)]
        for hx, g in r.groupby("hex"):
            if len(g) < 2 or (g["ts"].max() - g["ts"].min()) < pd.Timedelta(minutes=ORBIT_MIN_MINUTES):
                continue
            if circ_std_deg(g["track"]) > ORBIT_HEADING_STD or float(g["gs"].median()) < ORBIT_MAX_GS:
                hits.add(hx)
    return hits


def coronet_hexes(df: pd.DataFrame, day: pd.Timestamp) -> set[str]:
    t = df[df["cls"] == "tanker"]
    hits: set[str] = set()
    for hx, g in t.groupby("hex"):
        prev = g.shift(1)
        m = ((prev["lon"] < 0) & (g["lon"] >= 0) & (g["date"] == day) & (g["alt_ft"] > FL200_FT)
             & (prev["alt_ft"] > FL200_FT) & g["track"].between(0, 180))
        if m.any():
            hits.add(hx)
    return hits


def landings(df: pd.DataFrame, box: dict) -> pd.DataFrame:
    """Airlift landing events: first low/slow sample per hex per day per 0.2-degree cell inside the geofence."""
    a = df[(df["cls"] == "airlift") & df["alt_ft"].notna()]
    a = a[(a["alt_ft"] < LANDING_ALT_FT) & ((a["gs"].isna()) | (a["gs"] < LANDING_MAX_GS))]
    a = a[_box_mask(a, box)]
    if a.empty:
        return pd.DataFrame(columns=["date", "hex", "cell"])
    a = a.assign(cell=[f"{math.floor(la / CELL_DEG) * CELL_DEG:.1f},{math.floor(lo / CELL_DEG) * CELL_DEG:.1f}"
                       for la, lo in zip(a["lat"], a["lon"])])
    return a.drop_duplicates(["date", "hex", "cell"])[["date", "hex", "cell"]]


def compute_daily(df: pd.DataFrame, cfg: dict, days: pd.DatetimeIndex | None = None) -> pd.DataFrame:
    """One row per UTC day with every sub-signal (None where unknown) + coverage columns."""
    if days is None:
        if df.empty:
            return pd.DataFrame(columns=SIGNALS + ["coverage_loss", "min_6h_aircraft"])
        days = pd.date_range(df["date"].min(), df["date"].max(), freq="D")
    cov = coverage_by_day(df, cfg, days)
    box = cfg["middle_east_geofence"]
    cr = crossings(df, box)
    lands = landings(df, box)
    baseline_days = int(cfg["baseline_days"])
    rows = []
    for d in days:
        if bool(cov.loc[d, "coverage_loss"]):
            log.warning("airlift %s: coverage_loss (min %d US-hex aircraft per 6h < %d) -> all sub-signals None",
                        d.date(), cov.loc[d, "min_6h_aircraft"], cfg["coverage_proxy_min_aircraft_per_6h"])
            rows.append({"date": d, **{s: None for s in SIGNALS}})
            continue
        day = df[df["date"] == d]
        c = cr[cr["date"] == d] if not cr.empty else cr
        inbound = int(c.loc[c["inbound"], "hex"].nunique()) if not c.empty else 0
        outbound = int(c.loc[c["outbound"], "hex"].nunique()) if not c.empty else 0
        a = day[day["cls"] == "airlift"]
        seen = {hx for hx, la, lo in zip(a["hex"], a["lat"], a["lon"])
                if in_box(la, lo, box) or near_transit_base(la, lo, cfg)}
        # unusual base: baseline needs baseline_days of covered days before d
        prior_days = pd.date_range(d - pd.Timedelta(days=baseline_days), d - pd.Timedelta(days=1), freq="D")
        covered_prior = [p for p in prior_days if p in cov.index and not bool(cov.loc[p, "coverage_loss"])]
        if len(covered_prior) < baseline_days:
            unusual = None
        else:
            prior = lands[lands["date"].isin(covered_prior)].groupby("cell").size()
            today = lands[lands["date"] == d]
            weeks = len(covered_prior) / 7.0
            unusual = int(sum(1 for cell in today["cell"] if prior.get(cell, 0) / weeks < UNUSUAL_PER_WEEK))
        rows.append({"date": d, "airlift_inbound": inbound, "_net": inbound - outbound,
                     "airlift_unique_airframes": len(seen),
                     "airlift_tanker_coronet": len(coronet_hexes(df, d)),
                     "airlift_tanker_orbit": len(tanker_orbit_hexes(day, cfg)),
                     "airlift_unusual_base": unusual})
    base_cols = ["airlift_inbound", "_net", "airlift_unique_airframes", "airlift_tanker_coronet",
                 "airlift_tanker_orbit", "airlift_unusual_base"]
    out = pd.DataFrame(rows).set_index("date").reindex(columns=base_cols)
    net = pd.to_numeric(out["_net"], errors="coerce")
    out["airlift_direction_imbalance_3d"] = net.rolling(3, min_periods=3).sum()   # any unknown day -> NaN
    out["airlift_direction_imbalance_7d"] = net.rolling(7, min_periods=7).sum()
    out = out.drop(columns=["_net"], errors="ignore").join(cov)
    for s in SIGNALS:
        out[s] = out[s].astype(object).where(out[s].notna(), None)
    return out[SIGNALS + ["coverage_loss", "min_6h_aircraft"]]


def write_daily(daily: pd.DataFrame, datadir: Path) -> list[Path]:
    datadir.mkdir(parents=True, exist_ok=True)
    paths = []
    for s in SIGNALS:
        p = datadir / f"{s}.csv"
        daily[[s]].rename(columns={s: "value"}).to_csv(p, index_label="date", date_format="%Y-%m-%d")
        paths.append(p)
    daily[["coverage_loss", "min_6h_aircraft"]].to_csv(datadir / "airlift_coverage.csv", index_label="date",
                                                       date_format="%Y-%m-%d")
    return paths


def summarize_airlift(logdir: Path | None = None, datadir: Path | None = None, cfg_path: Path | None = None) -> pd.DataFrame:
    cfg = load_airlift_cfg(cfg_path)
    df = load_samples((logdir or BASE / "logs") / "airlift_samples.csv")
    daily = compute_daily(df, cfg)
    if not daily.empty:
        write_daily(daily, datadir or BASE / "data" / "free")
    return daily


# ----------------------------------------------------------------------------- CLI
def poll_once(logdir: Path, cfg_path: Path | None = None) -> int:
    import adsb_logger  # reuse its source list + fetcher; nothing in adsb_logger is modified

    full = adsb_logger.load_cfg(cfg_path)
    cfg = full["us_military_airlift"]
    ts = pd.Timestamp.now(tz="UTC").tz_localize(None)
    _, ac = adsb_logger.fetch_mil(full)
    rows = sample_rows(ac, cfg, ts)
    adsb_logger.append_csv(logdir / "airlift_samples.csv", SAMPLE_FIELDS, rows)
    log.info("airlift poll: %d US-hex aircraft (%d airlift, %d tanker)", len(rows),
             sum(r["cls"] == "airlift" for r in rows), sum(r["cls"] == "tanker" for r in rows))
    return len(rows)


def selftest() -> None:
    cfg = load_airlift_cfg()
    assert is_us_mil_hex("AE1234", cfg) and is_us_mil_hex("afffff", cfg) and not is_us_mil_hex("ADFFFF", cfg)
    assert classify_airlift({"hex": "ae01ce", "t": "C17", "flight": "RCH123"}, cfg) == ("airlift", "hex+type+callsign")
    assert classify_airlift({"hex": "ae01ce", "t": "", "flight": "RCH123"}, cfg) == (None, "callsign_only")
    assert classify_airlift({"hex": "4b1234", "t": "C17"}, cfg)[0] is None
    print("OK: adsb_airlift selftest passed.")


def main() -> int:
    ap = argparse.ArgumentParser(description="US military airlift sub-signals (explanatory)")
    ap.add_argument("--poll", action="store_true")
    ap.add_argument("--loop", type=int, default=1)
    ap.add_argument("--interval", type=int, default=300)
    ap.add_argument("--summarize", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--logdir", default=str(BASE / "logs"))
    ap.add_argument("--datadir", default=str(BASE / "data" / "free"))
    args = ap.parse_args()
    if args.selftest:
        selftest()
        return 0
    if args.poll:
        for i in range(max(1, args.loop)):
            try:
                poll_once(Path(args.logdir))
            except Exception as exc:  # noqa: BLE001
                log.error("airlift poll failed: %s", str(exc)[:200])
            if i + 1 < args.loop:
                time.sleep(args.interval)
    if args.summarize:
        daily = summarize_airlift(Path(args.logdir), Path(args.datadir))
        print(daily.tail(10).to_string() if not daily.empty else "no airlift samples yet (all unknown)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
