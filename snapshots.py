"""نسخه‌بندی داده‌ی ورودی هر اجرا و بازپخش آفلاین (replay).

- هر سری ورودی با هش محتوا (sha256 روی CSV استاندارد) و زمان دریافت (UTC) ثبت می‌شود.
- محتوا به‌صورت content-addressed ذخیره می‌شود: داده‌ی یکسان دوباره نوشته نمی‌شود.
- مانیفست هر اجرا: runs/<run_id>.json (هش‌ها، زمان دریافت، خطاهای دریافت، config، git_sha).
- بازپخش (replay.py) فقط از همین فایل‌ها می‌خواند؛ هیچ پیام تلگرامی نمی‌فرستد و به دفتر هشدار
  (logs/alerts_ledger.csv) یا وضعیت اعلان دست نمی‌زند.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
from pathlib import Path

import pandas as pd

import timeutil

BASE = Path(__file__).parent
DEFAULTS = {"enabled": True, "store_content": True, "dir": "snapshots"}


def canonical_csv(series: pd.Series) -> bytes:
    s = pd.Series(series, dtype="float64").copy()
    s.index = pd.DatetimeIndex(s.index).normalize()
    s = s[~s.index.duplicated(keep="last")].sort_index()
    buf = io.StringIO()
    s.to_csv(buf, header=["value"], index_label="date", float_format="%.17g", date_format="%Y-%m-%d")
    return buf.getvalue().encode("utf-8")


def content_hash(series: pd.Series) -> str:
    return hashlib.sha256(canonical_csv(series)).hexdigest()


def input_hash(entries: dict, config_hash: str) -> str:
    """هش ترکیبی ورودی یک اجرا (برای جلوگیری از اعلان تکراری روی ورودی یکسان)."""
    parts = [config_hash or ""]
    for name in sorted(entries):
        e = entries[name]
        parts.append(f"{name}={e.get('content_hash') or ('ERR:' + str(e.get('status', 'error')))}")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def settings(cfg: dict) -> dict:
    return {**DEFAULTS, **(cfg.get("snapshots") or {})}


class SnapshotStore:
    def __init__(self, root):
        self.root = Path(root)
        if not self.root.is_absolute():
            self.root = BASE / self.root
        self.objects = self.root / "objects"
        self.runs = self.root / "runs"

    def _obj_path(self, h: str) -> Path:
        return self.objects / h[:2] / f"{h}.csv.gz"

    def put_series(self, series: pd.Series, store_content=True) -> dict:
        data = canonical_csv(series)
        h = hashlib.sha256(data).hexdigest()
        reused = True
        if store_content:
            p = self._obj_path(h)
            if not p.exists():
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_suffix(".tmp")
                with gzip.open(tmp, "wb") as f:
                    f.write(data)
                tmp.replace(p)
                reused = False
        return {"content_hash": h, "stored": bool(store_content), "reused": reused}

    def get_series(self, h: str) -> pd.Series:
        p = self._obj_path(h)
        if not p.exists():
            raise FileNotFoundError(f"شیء داده با هش {h[:12]} در مخزن نسخه‌ها پیدا نشد")
        with gzip.open(p, "rb") as f:
            raw = f.read()
        if hashlib.sha256(raw).hexdigest() != h:
            raise ValueError(f"هش شیء {h[:12]} با محتوایش نمی‌خواند (فایل خراب است)")
        # %.17g + round_trip parsing => bit-exact floats, so replay reproduces score and input hash
        df = pd.read_csv(io.BytesIO(raw), parse_dates=["date"], float_precision="round_trip")
        return df.set_index("date")["value"].astype(float)

    def write_manifest(self, run_id: str, manifest: dict) -> Path:
        self.runs.mkdir(parents=True, exist_ok=True)
        p = self.runs / f"{run_id}.json"
        p.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        return p

    def load_manifest(self, run_id: str) -> dict:
        p = self.runs / f"{run_id}.json"
        if not p.exists():
            raise FileNotFoundError(f"اجرای {run_id} در {self.runs} پیدا نشد")
        return json.loads(p.read_text(encoding="utf-8"))

    def list_runs(self) -> list[str]:
        return sorted(p.stem for p in self.runs.glob("*.json")) if self.runs.exists() else []

    def replay_fetcher(self, manifest: dict):
        """fetcher آفلاین: همان سری ذخیره‌شده را برمی‌گرداند؛ منبعی که در اجرای اصلی شکست خورده بود
        در بازپخش هم با همان خطا شکست می‌خورد (تا پوشش و امتیاز قابل بازتولید باشد)."""
        entries = manifest.get("inputs") or {}

        def fetch(stream, start, end):
            e = entries.get(stream["name"])
            if e is None:
                raise RuntimeError(f"منبع {stream['name']} در اجرای ذخیره‌شده نبود")
            if e.get("status") != "ok":
                raise RuntimeError(f"(بازپخش) خطای ثبت‌شده‌ی اجرای اصلی: {e.get('error', '')}")
            s = self.get_series(e["content_hash"])
            if e.get("spread_precomputed"):
                stream["_spread_precomputed"] = True
            return s.loc[(s.index >= pd.Timestamp(start).normalize()) & (s.index <= pd.Timestamp(end).normalize())]

        return fetch


def new_run_id(now=None) -> str:
    t = timeutil.ensure_utc(now if now is not None else timeutil.utc_now())
    return t.strftime("%Y%m%dT%H%M%SZ")
