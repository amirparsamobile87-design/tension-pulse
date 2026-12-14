"""لاگ‌گیر هواپیماهای نظامی کمیاب از ADS-B رایگان (airplanes.live و adsb.lol).

python adsb_logger.py --discover    # ببین چه نوع‌هایی دیده می‌شود (اول این را بزن)
python adsb_logger.py --once        # یک بار نمونه‌گیری (برای Task Scheduler) + تداخل GPS و ترافیک هوایی
python adsb_logger.py --loop 10     # هر ۱۰ دقیقه نمونه‌گیری
python adsb_logger.py --summarize   # ساخت شمارش روزانه و فایل‌های data/adsb_*.csv, gnss_degraded.csv, airspace_traffic.csv
python adsb_logger.py --selftest    # تست بدون اینترنت
"""
import argparse
import csv
import json
import math
import os
import sys
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

BASE = Path(__file__).parent
HEADERS = {"User-Agent": "tension-index/0.1 (personal research, low rate)"}
SIGHT_FIELDS = ["ts_utc", "hex", "callsign", "reg", "type", "label", "lat", "lon",
                "alt_baro", "gs", "on_ground", "near_base", "in_me_box"]
POLL_FIELDS = ["ts_utc", "source", "n_mil", "n_logged"]
GNSS_FIELDS = ["ts_utc", "point", "n_airborne", "n_nacp", "n_degraded", "frac"]


def load_cfg(path=None):
    p = Path(path) if path else BASE / "adsb_config.json"
    return json.loads(p.read_text(encoding="utf-8"))


def check_log_origin(force=False, notify_cfg_path=None):
    """محافظ تک‌مسیر لاگ‌گیری: اگر LOG_ORIGIN با logging.primary در runtime_config.json نخواند،
    فقط هشدار می‌دهد و چیزی نمی‌نویسد (مگر با --force)."""
    origin = os.environ.get("LOG_ORIGIN", "").strip().lower()
    if not origin or force:
        return True
    p = Path(notify_cfg_path) if notify_cfg_path else BASE / "runtime_config.json"
    primary = ""
    if p.exists():
        try:
            ncfg = json.loads(p.read_text(encoding="utf-8"))
            primary = str((ncfg.get("logging") or {}).get("primary", "")).strip().lower()
        except Exception:  # noqa: BLE001
            primary = ""
    if primary and origin != primary:
        print(
            f"⚠️ هشدار تک‌مسیر لاگ‌گیری (adsb_logger): LOG_ORIGIN={origin!r} است ولی مسیر اصلی روی {primary!r} تنظیم شده؛ "
            "چیزی نوشته نشد (برای اجبار از --force استفاده کن)."
        )
        return False
    return True


def norm(s):
    return "".join(ch for ch in str(s or "").upper() if ch.isalnum())


def haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def classify(ac, cats):
    t, reg = norm(ac.get("t")), norm(ac.get("r"))
    cs = str(ac.get("flight") or "").strip().upper()
    for label, c in cats.items():
        if t and t in {norm(x) for x in c.get("types", [])}:
            return label
        if reg and reg in {norm(x) for x in c.get("regs", [])}:
            return label
        if cs and any(cs.startswith(p.upper()) for p in c.get("callsigns", [])):
            return label
    return None


def nearest_base(lat, lon, cfg):
    best = (None, None, 1e9)
    for name, b in cfg["bases"].items():
        d = haversine_km(lat, lon, b["lat"], b["lon"])
        if d < best[2]:
            best = (name, b["role"], d)
    if best[2] <= cfg["base_radius_km"]:
        return best[0], best[1]
    return "", ""


def in_box(lat, lon, box):
    return box["lat_min"] <= lat <= box["lat_max"] and box["lon_min"] <= lon <= box["lon_max"]


def process(ac_list, cfg, ts):
    rows = []
    for ac in ac_list:
        label = classify(ac, cfg["categories"])
        lat, lon = ac.get("lat"), ac.get("lon")
        if not label or lat is None or lon is None:
            continue
        near, _ = nearest_base(lat, lon, cfg)
        box = in_box(lat, lon, cfg["me_box"])
        if cfg["categories"][label]["scope"] == "theater" and not (box or near):
            continue
        alt = ac.get("alt_baro")
        rows.append({
            "ts_utc": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "hex": ac.get("hex", ""), "callsign": str(ac.get("flight") or "").strip(),
            "reg": ac.get("r", ""), "type": ac.get("t", ""), "label": label,
            "lat": round(lat, 4), "lon": round(lon, 4), "alt_baro": alt, "gs": ac.get("gs", ""),
            "on_ground": 1 if alt == "ground" else 0, "near_base": near, "in_me_box": 1 if box else 0,
        })
    return rows


def append_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)


def fetch_mil(cfg):
    last = None
    for url in cfg["sources"]:
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            r.raise_for_status()
            j = r.json()
            return url, (j.get("ac") or j.get("aircraft") or [])
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"هیچ منبعی جواب نداد: {last}")


def poll(cfg, ac_list, source, ts, logdir):
    rows = process(ac_list, cfg, ts)
    append_csv(logdir / "sightings.csv", SIGHT_FIELDS, rows)
    append_csv(logdir / "polls.csv", POLL_FIELDS,
               [{"ts_utc": ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "source": source,
                 "n_mil": len(ac_list), "n_logged": len(rows)}])
    return rows


def gnss_stats(ac_list, max_degraded_nacp):
    n_air = n_nacp = n_deg = 0
    for a in ac_list:
        if a.get("lat") is None or a.get("lon") is None or a.get("alt_baro") == "ground":
            continue
        seen = a.get("seen_pos")
        if isinstance(seen, (int, float)) and seen > 60:
            continue
        n_air += 1
        nac = a.get("nac_p")
        if isinstance(nac, (int, float)):
            n_nacp += 1
            if nac <= max_degraded_nacp:
                n_deg += 1
    return n_air, n_nacp, n_deg


def fetch_point(cfg, p):
    last = None
    for tpl in cfg["gnss"]["point_sources"]:
        url = tpl.format(lat=p["lat"], lon=p["lon"], radius=p["radius_nm"])
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            r.raise_for_status()
            j = r.json()
            return j.get("ac") or j.get("aircraft") or []
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"هیچ منبعی برای این نقطه جواب نداد: {last}")


def poll_gnss(cfg, ts, logdir, fetcher=None):
    g = cfg["gnss"]
    rows = []
    for name, p in g["points"].items():
        try:
            ac = fetcher(name) if fetcher else fetch_point(cfg, p)
        except Exception as e:  # noqa: BLE001
            print(f"  gnss {name}: خطا — {e}")
            continue
        n_air, n_nacp, n_deg = gnss_stats(ac, g["degraded_nacp_max"])
        rows.append({"ts_utc": ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "point": name, "n_airborne": n_air,
                     "n_nacp": n_nacp, "n_degraded": n_deg,
                     "frac": round(n_deg / n_nacp, 4) if n_nacp else ""})
        if not fetcher:
            time.sleep(g.get("pause_s", 1.5))
    if rows:
        append_csv(logdir / "gnss.csv", GNSS_FIELDS, rows)
    return rows


def summarize_gnss(cfg, logdir, datadir, good_days):
    g = cfg.get("gnss") or {}
    gp = logdir / "gnss.csv"
    if not g or not gp.exists():
        return None
    df = pd.read_csv(gp)
    if df.empty:
        return None
    df["date"] = pd.to_datetime(df["ts_utc"]).dt.strftime("%Y-%m-%d")
    ok = df[df["n_nacp"] >= g["min_aircraft"]]
    agg = ok.groupby("date")[["n_degraded", "n_nacp"]].sum()
    frac = (agg["n_degraded"] / agg["n_nacp"]).rename("value")
    frac = frac[frac.index.isin(good_days)]

    per_ts = df.groupby("ts_utc").agg(n=("point", "nunique"), air=("n_airborne", "sum"))
    per_ts = per_ts[per_ts["n"] == len(g["points"])].copy()
    per_ts["date"] = pd.to_datetime(per_ts.index).strftime("%Y-%m-%d")
    traffic = per_ts.groupby("date")["air"].mean().rename("value")
    traffic = traffic[traffic.index.isin(good_days)].sort_index()

    min_ratio = float((cfg.get("qc") or {}).get("min_ratio", 0.3))
    med14 = traffic.shift(1).rolling(14, min_periods=3).median()
    outage = (med14 > 0) & (traffic < min_ratio * med14)
    q = pd.DataFrame({
        "traffic_raw": traffic,
        "median_14d": med14,
        "flag": ["مشکوک به خاموشی گیرنده" if bool(outage.loc[d]) else "" for d in traffic.index],
    }, index=traffic.index)
    q.index.name = "date"
    logdir.mkdir(parents=True, exist_ok=True)
    q.to_csv(logdir / "adsb_quality.csv")

    if outage.any():
        dropped = list(traffic.index[outage])
        print(f"⚠️ هشدار QC ADS-B — مشکوک به خاموشی گیرنده (NaN شد): {', '.join(dropped)}")
        traffic = traffic.copy()
        traffic.loc[outage] = np.nan

    datadir.mkdir(parents=True, exist_ok=True)
    frac.to_csv(datadir / "gnss_degraded.csv", index_label="date")
    traffic.to_csv(datadir / "airspace_traffic.csv", index_label="date")
    return frac, traffic


def summarize(cfg, logdir, datadir):
    sp, pp = logdir / "sightings.csv", logdir / "polls.csv"
    if not pp.exists():
        print("هنوز لاگی وجود ندارد؛ اول --once یا --loop را اجرا کن.")
        return None
    polls = pd.read_csv(pp)
    polls["date"] = pd.to_datetime(polls["ts_utc"]).dt.strftime("%Y-%m-%d")
    polls_per_day = polls.groupby("date").size()

    rows = []
    orbit_by_day = pd.Series(0.0, index=polls_per_day.index)
    if sp.exists():
        df = pd.read_csv(sp)
        df["near_base"] = df["near_base"].fillna("")
        roles = {n: b["role"] for n, b in cfg["bases"].items()}
        df["role"] = df["near_base"].map(roles).fillna("")
        df["date"] = pd.to_datetime(df["ts_utc"]).dt.strftime("%Y-%m-%d")
        df["theater"] = (df["in_me_box"] == 1) | (df["role"] == "forward")
        df["staging_only"] = (~df["theater"]) & (df["role"] == "staging")
        for (date, label), g in df.groupby(["date", "label"]):
            th = set(g.loc[g["theater"], "hex"])
            st = set(g.loc[g["staging_only"], "hex"]) - th
            eff = len(th) + cfg["staging_factor"] * len(st)
            rows.append({"date": date, "label": label, "total": g["hex"].nunique(),
                         "theater": len(th), "staging_only": len(st), "eff": eff,
                         "stage": cfg["categories"][label].get("stage", "combat"),
                         "weighted": cfg["categories"][label]["weight"] * eff ** cfg.get("count_exponent", 0.5)})

        # سیگنال رفتاری: تانکرهای سوخت‌رسان در مدار عملیاتی (ارتفاع >= 20000 پا و سرعت زمینی <= 380 گره)
        alt_num = pd.to_numeric(df["alt_baro"], errors="coerce")
        gs_num = pd.to_numeric(df["gs"], errors="coerce")
        tankers = df[df["label"].isin(["KC135", "KC46"]) & (alt_num >= 20000) & (gs_num.notna() & (gs_num <= 380))]
        if not tankers.empty:
            orb_counts = tankers.groupby("date")["hex"].nunique().astype(float)
            orbit_by_day = orb_counts.reindex(polls_per_day.index, fill_value=0.0)

    daily = pd.DataFrame(rows, columns=["date", "label", "total", "theater", "staging_only", "eff", "stage", "weighted"])
    daily["polls"] = daily["date"].map(polls_per_day)
    logdir.mkdir(parents=True, exist_ok=True)
    daily.to_csv(logdir / "daily_counts.csv", index=False)

    good = polls_per_day >= cfg["min_polls_per_day"]

    def series_of(sub):
        v = sub.groupby("date")["weighted"].sum().reindex(polls_per_day.index, fill_value=0.0)
        return v[good]

    value = series_of(daily)
    datadir.mkdir(parents=True, exist_ok=True)
    value.rename("value").to_csv(datadir / "rare_enablers.csv", index_label="date")
    for stage in ("logistics", "combat"):
        series_of(daily[daily["stage"] == stage]).rename("value").to_csv(
            datadir / f"adsb_{stage}.csv", index_label="date")
    orbit_by_day[good].rename("value").to_csv(datadir / "adsb_tanker_orbit.csv", index_label="date")
    summarize_gnss(cfg, logdir, datadir, set(polls_per_day[good].index))
    return daily, value


def discover(cfg):
    src, ac = fetch_mil(cfg)
    print(f"منبع: {src} — {len(ac)} هواپیمای نظامی\n")
    types, cs = Counter(), defaultdict(set)
    for a in ac:
        t = a.get("t") or "?"
        types[t] += 1
        if len(cs[t]) < 3 and a.get("flight"):
            cs[t].add(a["flight"].strip())
    watched = {norm(x) for c in cfg["categories"].values() for x in c.get("types", [])}
    for t, n in types.most_common(60):
        mark = "  <-- در adsb_config.json هست" if norm(t) in watched else ""
        print(f"{t:<8} {n:>4}   {', '.join(sorted(cs[t]))}{mark}")
    print("\nاگر نوع E-3 یا RC-135 یا E-4B را می‌بینی ولی علامت ندارد، کدش را در types اضافه کن.")


def selftest():
    import features

    cfg = load_cfg()
    cfg["min_polls_per_day"] = 2
    d1 = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    d2 = datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc)
    day1 = [
        {"hex": "ae0001", "flight": "DENALI01", "t": "E3TF", "lat": 52.36, "lon": 0.49, "alt_baro": "ground"},
        {"hex": "ae0002", "flight": "QUID11", "t": "K35R", "lat": 25.12, "lon": 51.31, "alt_baro": 38000, "gs": 460},
        {"hex": "ae0003", "flight": "REACH1", "t": "C17", "lat": 45.0, "lon": -40.0, "alt_baro": 35000},
    ]
    day2 = [
        {"hex": "ae0001", "flight": "DENALI01", "t": "E3TF", "lat": 24.06, "lon": 47.58, "alt_baro": "ground"},
        {"hex": "ae0004", "flight": "DENALI02", "t": "E3TF", "lat": 27.0, "lon": 45.0, "alt_baro": 30000},
        {"hex": "ae0005", "flight": "GOLD31", "t": "K46", "lat": 32.01, "lon": 34.89, "alt_baro": 26000, "gs": 320},
        {"hex": "ae0006", "flight": "GOLD32", "t": "K46", "lat": 32.02, "lon": 34.88, "alt_baro": "ground"},
        {"hex": "ae0007", "flight": "", "t": "B742", "r": "74-0787", "lat": 41.1, "lon": -95.9, "alt_baro": 20000},
        {"hex": "ae0008", "flight": "COBRA49", "t": "R135", "lat": 52.36, "lon": 0.49, "alt_baro": "ground"},
        {"hex": "ae0009", "flight": "", "t": "F22", "lat": 52.409, "lon": 0.561, "alt_baro": "ground"},
    ]
    with tempfile.TemporaryDirectory() as tmp:
        logdir, datadir = Path(tmp) / "logs", Path(tmp) / "data"
        n = [len(poll(cfg, day, "selftest", ts, logdir)) for day, ts in
             [(day1, d1), (day1, d1.replace(hour=13)), (day2, d2), (day2, d2.replace(hour=13))]]
        assert n == [2, 2, 7, 7], n

        cfg["gnss"]["points"] = {"A": {"lat": 26, "lon": 52, "radius_nm": 250}, "B": {"lat": 33, "lon": 36, "radius_nm": 250}}
        cfg["gnss"]["min_aircraft"] = 5

        def mk(n_bad, n_good):
            base = {"lat": 26.0, "lon": 52.0, "alt_baro": 35000}
            return ([dict(base, nac_p=0) for _ in range(n_bad)] + [dict(base, nac_p=10) for _ in range(n_good)]
                    + [dict(base, alt_baro="ground", nac_p=0)])

        for ts, nb in [(d1, 1), (d1.replace(hour=13), 1), (d2, 10), (d2.replace(hour=13), 10)]:
            rows = poll_gnss(cfg, ts, logdir, fetcher=lambda name, nb=nb: mk(nb, 20 - nb))
            assert len(rows) == 2 and rows[0]["n_airborne"] == 20, rows

        daily, value = summarize(cfg, logdir, datadir)
        assert (datadir / "rare_enablers.csv").exists()
        assert (datadir / "adsb_tanker_orbit.csv").exists()
        orb = pd.read_csv(datadir / "adsb_tanker_orbit.csv", index_col="date")["value"]
        assert orb["2026-11-10"] == 0.0 and orb["2026-11-11"] == 1.0, orb.to_dict()
        assert value["2026-11-11"] > value["2026-11-10"] > 0, value
        comb = pd.read_csv(datadir / "adsb_combat.csv", index_col="date")["value"]
        logi = pd.read_csv(datadir / "adsb_logistics.csv", index_col="date")["value"]
        assert comb["2026-11-11"] > comb["2026-11-10"] > 0 and logi["2026-11-10"] > 0, (comb, logi)
        gn = pd.read_csv(datadir / "gnss_degraded.csv", index_col="date")["value"]
        assert gn["2026-11-11"] > gn["2026-11-10"], gn
        assert (datadir / "airspace_traffic.csv").exists()

    # تست محافظ LOG_ORIGIN
    with tempfile.TemporaryDirectory() as tmp3:
        ncfg_p = Path(tmp3) / "runtime_config.json"
        ncfg_p.write_text(json.dumps({"logging": {"primary": "github"}}), encoding="utf-8")
        old_origin = os.environ.get("LOG_ORIGIN")
        try:
            os.environ["LOG_ORIGIN"] = "local"
            assert check_log_origin(force=False, notify_cfg_path=ncfg_p) is False
            assert check_log_origin(force=True, notify_cfg_path=ncfg_p) is True
        finally:
            if old_origin is None:
                os.environ.pop("LOG_ORIGIN", None)
            else:
                os.environ["LOG_ORIGIN"] = old_origin

    print("\nتست آفلاین لاگ‌گیر موفق بود.")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", type=int, metavar="MINUTES")
    ap.add_argument("--discover", action="store_true")
    ap.add_argument("--summarize", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--no-gnss", action="store_true", help="درخواست‌های تداخل GPS و ترافیک هوایی را نزن")
    ap.add_argument("--force", action="store_true", help="اجرا حتی اگر LOG_ORIGIN با مسیر اصلی متفاوت باشد")
    args = ap.parse_args()
    cfg = load_cfg()
    logdir, datadir = BASE / "logs", BASE / "data"

    if args.selftest:
        return selftest()
    if args.discover:
        return discover(cfg)
    if args.summarize:
        res = summarize(cfg, logdir, datadir)
        if res is not None:
            print(res[1].tail(15).to_string())
            print("\nفایل‌های data/adsb_combat.csv، adsb_logistics.csv، adsb_tanker_orbit.csv و (در صورت وجود لاگ) gnss_degraded.csv و airspace_traffic.csv ساخته شد.")
        return
    if args.once or args.loop:
        if not check_log_origin(force=args.force):
            return 0
        while True:
            try:
                src, ac = fetch_mil(cfg)
                ts = datetime.now(timezone.utc)
                rows = poll(cfg, ac, src, ts, logdir)
                print(f"{datetime.now():%H:%M:%S}  نظامی: {len(ac)}  ثبت‌شده: {len(rows)}")
                if (cfg.get("gnss") or {}).get("enabled") and not args.no_gnss:
                    g_rows = poll_gnss(cfg, ts, logdir)
                    print(f"   GNSS/ترافیک: {len(g_rows)} نقطه از {len(cfg['gnss']['points'])}")
            except Exception as e:  # noqa: BLE001
                print("خطا:", e)
            if not args.loop:
                break
            time.sleep(args.loop * 60)
        return
    ap.print_help()


if __name__ == "__main__":
    main()
