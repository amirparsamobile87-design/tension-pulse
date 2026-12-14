"""لاگ‌گیر ترافیک دریایی هرمز از AIS رایگان (aisstream.io).

اول یک کلید رایگان از https://aisstream.io بگیر و در ویندوز بگذار:
    setx AISSTREAM_API_KEY "کلید-تو"      (بعد از آن Command Prompt را ببند و دوباره باز کن)

python ais_logger.py --once         # یک نمونه‌ی ۹۰ ثانیه‌ای (برای Task Scheduler، هر ۱۵ دقیقه)
python ais_logger.py --loop 15      # هر ۱۵ دقیقه نمونه‌گیری
python ais_logger.py --summarize    # ساخت data/hormuz_traffic.csv
python ais_logger.py --selftest     # تست بدون اینترنت
"""
import argparse
import asyncio
import csv
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).parent
WS_URL = "wss://stream.aisstream.io/v0/stream"
SAMPLE_FIELDS = ["ts_utc", "box", "n_vessels", "n_moving", "n_tankers", "n_msgs",
                 "n_pos_box", "n_pos", "n_static"]


def load_cfg(path=None):
    p = Path(path) if path else BASE / "ais_config.json"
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
            f"⚠️ هشدار تک‌مسیر لاگ‌گیری (ais_logger): LOG_ORIGIN={origin!r} است ولی مسیر اصلی روی {primary!r} تنظیم شده؛ "
            "چیزی نوشته نشد (برای اجبار از --force استفاده کن)."
        )
        return False
    return True


def in_box(lat, lon, b):
    (la1, lo1), (la2, lo2) = b
    return min(la1, la2) <= lat <= max(la1, la2) and min(lo1, lo2) <= lon <= max(lo1, lo2)


class Sampler:
    """پیام‌های AIS را می‌گیرد و برای هر جعبه کشتی‌های متمایز را می‌شمارد."""

    def __init__(self, cfg, types=None):
        self.cfg = cfg
        self.types = types if types is not None else {}
        self.pos = {}
        self.n_msgs = 0
        self.n_static = 0
        self.pos_box = {name: 0 for name in cfg["boxes"]}

    def feed(self, msg):
        if msg.get("error"):
            raise RuntimeError(f"aisstream: {msg['error']}")
        self.n_msgs += 1
        mt = msg.get("MessageType")
        body = (msg.get("Message") or {}).get(mt) or {}
        mmsi = body.get("UserID") or (msg.get("MetaData") or {}).get("MMSI")
        if not mmsi:
            return
        if mt == "ShipStaticData":
            self.n_static += 1
            t = body.get("Type")
            if isinstance(t, int):
                self.types[str(mmsi)] = t
            return
        if mt != "PositionReport":
            return
        lat, lon = body.get("Latitude"), body.get("Longitude")
        if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180 or (lat == 0 and lon == 0):
            return
        sog = body.get("Sog")
        if sog is not None and sog >= 102.3:
            sog = None
        for name, b in self.cfg["boxes"].items():
            if in_box(lat, lon, b):
                self.pos[mmsi] = (name, sog)
                self.pos_box[name] += 1
                break

    def rows(self, ts):
        mk = self.cfg.get("moving_knots", 1.0)
        out = []
        for name in self.cfg["boxes"]:
            ships = [(m, s) for m, (bn, s) in self.pos.items() if bn == name]
            out.append({
                "ts_utc": ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "box": name, "n_vessels": len(ships),
                "n_moving": sum(1 for _, s in ships if s is not None and s > mk),
                "n_tankers": sum(1 for m, _ in ships if 80 <= self.types.get(str(m), -1) <= 89),
                "n_msgs": self.n_msgs,
                "n_pos_box": self.pos_box[name],
                "n_pos": sum(self.pos_box.values()),
                "n_static": self.n_static,
            })
        return out


def _migrate_csv(path, old_fields, fields):
    extra = [c for c in old_fields if c not in fields]
    if extra:
        raise RuntimeError(f"{path.name} ستون‌هایی دارد که در طرح جدید نیست ({extra}); برای جلوگیری از حذف داده، دستی بررسی کن.")
    with open(path, newline="", encoding="utf-8") as f:
        old_rows = list(csv.DictReader(f))
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in old_rows:
            w.writerow({k: r.get(k, "") for k in fields})
    os.replace(tmp, path)


def append_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > 0:
        with open(path, newline="", encoding="utf-8") as f:
            old = next(csv.reader(f), [])
        if old != fields:
            _migrate_csv(path, old, fields)
    new = not path.exists() or path.stat().st_size == 0
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)


async def _listen(cfg, key, sampler, seconds):
    import websockets

    boxes = [[list(c) for c in b] for b in cfg["boxes"].values()]
    sub = {"APIKey": key, "BoundingBoxes": boxes, "FilterMessageTypes": ["PositionReport", "ShipStaticData"]}
    async with websockets.connect(WS_URL, open_timeout=20) as ws:
        await ws.send(json.dumps(sub))
        end = time.monotonic() + seconds
        while True:
            left = end - time.monotonic()
            if left <= 0:
                break
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=left)
            except asyncio.TimeoutError:
                break
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            sampler.feed(msg)


def take_sample(cfg, logdir):
    key = os.environ.get(cfg["api_key_env"])
    if not key:
        raise RuntimeError(f"کلید رایگان را از aisstream.io بگیر و در متغیر محیطی {cfg['api_key_env']} بگذار")
    tp = logdir / "ais_types.json"
    types = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else {}
    sampler = Sampler(cfg, types)
    asyncio.run(_listen(cfg, key, sampler, cfg["sample_seconds"]))
    ts = datetime.now(timezone.utc)
    rows = sampler.rows(ts)
    append_csv(logdir / "ais_samples.csv", SAMPLE_FIELDS, rows)
    logdir.mkdir(parents=True, exist_ok=True)
    tp.write_text(json.dumps(sampler.types), encoding="utf-8")
    return rows


def _prepare_polls(df, hormuz_box):
    df = df.copy()
    for c in SAMPLE_FIELDS[2:]:
        if c not in df.columns:
            df[c] = np.nan
        df[c] = pd.to_numeric(df[c], errors="coerce")
    g = df.groupby("ts_utc").agg(n_msgs=("n_msgs", "max"), n_pos=("n_pos", "max"))
    h = (df[df["box"] == hormuz_box].drop_duplicates("ts_utc", keep="last")
         .set_index("ts_utc")[["n_vessels", "n_moving", "n_tankers", "n_pos_box"]])
    pg = (df[df["box"] == "Persian_Gulf"].drop_duplicates("ts_utc", keep="last")
          .set_index("ts_utc")[["n_moving"]].rename(columns={"n_moving": "pg_moving"}))
    polls = g.join(h, how="left").join(pg, how="left")
    cover = polls["n_pos"].where(polls["n_pos"].notna(), polls["n_msgs"])
    polls["reason"] = ""
    polls.loc[cover.isna(), "reason"] = "coverage_unknown"
    polls.loc[cover.notna() & (cover < 1), "reason"] = "feed_silent"
    polls.loc[(polls["reason"] == "") & polls["n_moving"].isna(), "reason"] = "no_hormuz_row"
    polls["valid"] = polls["reason"] == ""
    polls["date"] = pd.to_datetime(polls.index).strftime("%Y-%m-%d")
    polls["n_pos_other"] = polls["n_pos"] - polls["n_pos_box"]
    return polls


def _quality(polls, value, min_polls, window=14, drop_ratio=0.25, other_ratio=0.5):
    q = pd.DataFrame(index=sorted(polls["date"].unique()))
    q.index.name = "date"
    v = polls[polls["valid"]]
    q["polls_total"] = polls.groupby("date").size()
    q["polls_valid"] = v.groupby("date").size().reindex(q.index).fillna(0).astype(int)
    q["polls_dropped"] = q["polls_total"] - q["polls_valid"]
    q["value"] = value.reindex(q.index)
    q["hormuz_pos_median"] = v.groupby("date")["n_pos_box"].median().reindex(q.index)
    q["other_pos_median"] = v.groupby("date")["n_pos_other"].median().reindex(q.index)
    bh = q["hormuz_pos_median"].shift(1).rolling(window, min_periods=7).median()
    bo = q["other_pos_median"].shift(1).rolling(window, min_periods=7).median()
    only = (bh > 0) & (q["hormuz_pos_median"] < drop_ratio * bh) & (bo > 0) & (q["other_pos_median"] >= other_ratio * bo)
    flags = []
    for d, r in q.iterrows():
        f = []
        if r["polls_dropped"] > 0:
            f.append("silent_polls")
        if r["polls_valid"] < min_polls:
            f.append("low_polls_day_excluded")
        if bool(only.get(d, False)):
            f.append("hormuz_only_drop")
        flags.append(";".join(f))
    q["flag"] = flags
    return q


def summarize(cfg, logdir, datadir):
    """data/hormuz_traffic.csv و سری‌های رفتاری مکمل (نسبت نفتکش و شکاف خلیج فارس/هرمز) را می‌سازد."""
    sp = logdir / "ais_samples.csv"
    if not sp.exists():
        print("هنوز لاگی وجود ندارد؛ اول --once یا --loop را اجرا کن.")
        return None
    polls = _prepare_polls(pd.read_csv(sp), cfg["hormuz_box"])
    min_polls = int(cfg["min_polls_per_day"])
    valid = polls[polls["valid"]].copy()
    n_valid = valid.groupby("date").size()
    good_dates = n_valid[n_valid >= min_polls].index

    value = valid.groupby("date")["n_moving"].median().rename("value").reindex(good_dates)

    # ۱) نسبت نفتکش‌ها به کل کشتی‌ها در هرمز
    valid["tanker_ratio"] = np.where(valid["n_vessels"] > 0, valid["n_tankers"] / valid["n_vessels"], np.nan)
    tanker_ratio = valid.groupby("date")["tanker_ratio"].median().rename("value").reindex(good_dates).dropna()

    # ۲) نسبت کشتی‌های متحرک هرمز به خلیج فارس (تشخیص توقف/صف پیش از تنگه)
    valid["gh_gap"] = np.where(valid["pg_moving"] > 0, valid["n_moving"] / valid["pg_moving"], np.nan)
    gh_gap = valid.groupby("date")["gh_gap"].median().rename("value").reindex(good_dates).dropna()

    datadir.mkdir(parents=True, exist_ok=True)
    value.to_csv(datadir / "hormuz_traffic.csv", index_label="date")
    tanker_ratio.to_csv(datadir / "hormuz_tanker_ratio.csv", index_label="date")
    gh_gap.to_csv(datadir / "gulf_hormuz_gap.csv", index_label="date")
    _quality(polls, value, min_polls).to_csv(logdir / "ais_quality.csv")
    return value


def selftest():
    cfg = load_cfg()
    cfg["min_polls_per_day"] = 2
    d1 = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    d2 = datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc)

    def pos(mmsi, lat, lon, sog):
        return {"MessageType": "PositionReport", "MetaData": {"MMSI": mmsi},
                "Message": {"PositionReport": {"UserID": mmsi, "Latitude": lat, "Longitude": lon, "Sog": sog}}}

    def static(mmsi, t):
        return {"MessageType": "ShipStaticData", "MetaData": {"MMSI": mmsi},
                "Message": {"ShipStaticData": {"UserID": mmsi, "Type": t}}}

    def fake_sample(n_hormuz):
        s = Sampler(cfg)
        for i in range(n_hormuz):
            s.feed(pos(200000000 + i, 26.5, 56.3, 12.0))
        s.feed(pos(300000001, 26.6, 56.4, 0.0))
        s.feed(pos(300000002, 27.0, 50.0, 10.0))
        s.feed(pos(300000003, 0.0, 0.0, 5.0))
        s.feed(static(200000000, 84))
        s.feed({"MessageType": "Other"})
        return s

    with tempfile.TemporaryDirectory() as tmp:
        logdir, datadir = Path(tmp) / "logs", Path(tmp) / "data"
        for ts, n in [(d1, 30), (d1.replace(hour=13), 30), (d2, 5), (d2.replace(hour=13), 5)]:
            rows = fake_sample(n).rows(ts)
            append_csv(logdir / "ais_samples.csv", SAMPLE_FIELDS, rows)
        r = {x["box"]: x for x in fake_sample(30).rows(d1)}
        assert r["Hormuz"]["n_vessels"] == 31 and r["Hormuz"]["n_moving"] == 30, r
        assert r["Hormuz"]["n_tankers"] == 1 and r["Persian_Gulf"]["n_vessels"] == 1, r
        value = summarize(cfg, logdir, datadir)
        assert value["2026-11-10"] == 30 and value["2026-11-11"] == 5, value
        assert (datadir / "hormuz_tanker_ratio.csv").exists()
        assert (datadir / "gulf_hormuz_gap.csv").exists()
        try:
            Sampler(cfg).feed({"error": "Api Key Is Not Valid"})
            raise AssertionError("باید خطا می‌داد")
        except RuntimeError:
            pass
    print("\nتست آفلاین AIS موفق بود.")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", type=int, metavar="MINUTES")
    ap.add_argument("--summarize", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--force", action="store_true", help="اجرا حتی اگر LOG_ORIGIN با مسیر اصلی متفاوت باشد")
    args = ap.parse_args()
    cfg = load_cfg()
    logdir, datadir = BASE / "logs", BASE / "data"

    if args.selftest:
        return selftest()
    if args.summarize:
        value = summarize(cfg, logdir, datadir)
        if value is not None:
            print(value.tail(15).to_string())
            print("\nفایل data/hormuz_traffic.csv و سری‌های رفتاری ساخته شد.")
        return
    if args.once or args.loop:
        if not check_log_origin(force=args.force):
            return 0
        while True:
            try:
                rows = take_sample(cfg, logdir)
                h = next(r for r in rows if r["box"] == cfg["hormuz_box"])
                print(f"{datetime.now():%H:%M:%S}  هرمز: {h['n_vessels']} کشتی، {h['n_moving']} در حال حرکت  (پیام کل: {h['n_msgs']}، موقعیت هرمز: {h['n_pos_box']})")
            except Exception as e:  # noqa: BLE001
                print("خطا:", e)
            if not args.loop:
                break
            time.sleep(args.loop * 60)
        return
    ap.print_help()


if __name__ == "__main__":
    main()
