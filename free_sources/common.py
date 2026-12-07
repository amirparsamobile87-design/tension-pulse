"""Shared helpers for free-source collectors.

Rules enforced here (see PROTOCOL.md and docs/NEW_SOURCES.md):
- missing data -> None ("unknown"), never 0.0 ("calm");
- credentials only from env vars, never logged;
- raw responses cached under data/cache/free_sources/<source>/ (gitignored, persisted by actions/cache);
- daily outputs are `date,value` CSVs under data/free/ (empty value = unknown) so that the existing
  `csv` stream loader and scripts/new_source_report.py can read them unchanged.
"""
from __future__ import annotations

import csv
import hashlib
import json
import logging
import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

import pandas as pd
import requests

BASE = Path(__file__).resolve().parent.parent
DATA_FREE = BASE / "data" / "free"
CACHE_DIR = BASE / "data" / "cache" / "free_sources"
HEADERS = {"User-Agent": "tension-index/0.1 (personal research project; low rate)"}
TIMEOUT = 30

log = logging.getLogger("free_sources")
if not log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)

STATUS_OK = "ok"
STATUS_UNKNOWN = "unknown"      # source reachable but returned nothing usable, or HTTP error
STATUS_SKIPPED = "skipped"      # no credentials / feature flag off / ToS


@dataclass
class SignalResult:
    name: str
    date: str                     # YYYY-MM-DD (UTC)
    value: float | None
    status: str = STATUS_OK
    detail: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.value = clean_value(self.value)
        if self.value is None and self.status == STATUS_OK:
            self.status = STATUS_UNKNOWN


def clean_value(v: Any) -> float | None:
    """None / NaN / non-numeric -> None. Never coerces missing to 0."""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def today_utc() -> str:
    return pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d")


def unknown(name: str, date: str | None = None, detail: str = "") -> SignalResult:
    return SignalResult(name, date or today_utc(), None, STATUS_UNKNOWN, detail)


def skipped(names: Iterable[str], reason: str = "skipped: no credentials") -> list[SignalResult]:
    log.warning(reason)
    d = today_utc()
    return [SignalResult(n, d, None, STATUS_SKIPPED, reason) for n in names]


def get_credentials(*env_names: str) -> dict[str, str] | None:
    """Return {name: value} only if ALL env vars are set and non-empty. Values are never logged."""
    vals = {n: os.environ.get(n, "").strip() for n in env_names}
    if not all(vals.values()):
        return None
    return vals


def feature_enabled(flag: str, default: bool = False) -> bool:
    raw = os.environ.get(flag)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _cache_path(source: str, key: str, ext: str) -> Path:
    h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return CACHE_DIR / source / f"{pd.Timestamp.now(tz='UTC'):%Y-%m-%d}_{h}.{ext}"


def http_get(source: str, url: str, params: dict | None = None, headers: dict | None = None,
             retries: int = 2, pause: float = 2.0, cache: bool = True, timeout: int = TIMEOUT,
             session: Any = None, auth: Any = None) -> requests.Response:
    """GET with retry/backoff; caches raw body. Raises on final failure (callers convert to unknown)."""
    getter = session.get if session is not None else requests.get
    hdr = dict(HEADERS)
    hdr.update(headers or {})
    last: Exception | None = None
    for i in range(max(1, retries)):
        try:
            r = getter(url, params=params, headers=hdr, timeout=timeout, auth=auth)
            if r.status_code == 429:
                raise requests.HTTPError(f"429 rate limited: {url}")
            r.raise_for_status()
            if cache:
                try:
                    ctype = (r.headers.get("Content-Type") or "").lower()
                    ext = "json" if "json" in ctype else ("xml" if "xml" in ctype else "html")
                    p = _cache_path(source, url + json.dumps(params or {}, sort_keys=True), ext)
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(r.text, encoding="utf-8")
                except Exception as exc:  # noqa: BLE001 — cache failure must never break collection
                    log.debug("cache write failed: %s", exc)
            return r
        except Exception as exc:  # noqa: BLE001
            last = exc
            if i + 1 < retries:
                time.sleep(pause * (i + 1))
    raise RuntimeError(f"{source}: request failed ({type(last).__name__}: {str(last)[:160]})")


def read_daily(path: Path) -> pd.Series:
    p = Path(path)
    if not p.exists():
        return pd.Series(dtype="float64")
    df = pd.read_csv(p, parse_dates=["date"])
    if df.empty:
        return pd.Series(dtype="float64")
    return pd.to_numeric(df.set_index("date")["value"], errors="coerce").sort_index()


def upsert_daily(path: Path, date: str, value: float | None, overwrite_known_with_unknown: bool = False) -> None:
    """Write/replace one `date,value` row. `None` is written as an empty cell (unknown), never 0.
    A later unknown does not erase an earlier known value for the same day unless explicitly asked."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    rows: dict[str, str] = {}
    if p.exists():
        with open(p, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                rows[r["date"]] = r.get("value", "")
    v = clean_value(value)
    if v is None and rows.get(date) not in (None, "") and not overwrite_known_with_unknown:
        return
    rows[date] = "" if v is None else repr(round(v, 6))
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "value"])
        for d in sorted(rows):
            w.writerow([d, rows[d]])


def write_results(results: Iterable[SignalResult], out_dir: Path | None = None) -> list[Path]:
    out = Path(out_dir) if out_dir else DATA_FREE
    paths = []
    for r in results:
        if r.status == STATUS_SKIPPED:
            continue          # skipped sources write nothing: absence of a row == unknown
        p = out / f"{r.name}.csv"
        upsert_daily(p, r.date, r.value)
        paths.append(p)
    return paths


def to_z_input(values: Iterable[Any], index: Iterable[Any]) -> pd.Series:
    """Validate a raw signal before it can reach features.directed_z / scoring.

    - None / NaN / '' / non-numeric -> NaN (unknown). NEVER 0.
    - bool values are rejected (a True/False flag is not a measurement).
    Returns float Series with DatetimeIndex."""
    vals = list(values)
    idx = pd.DatetimeIndex(pd.to_datetime(list(index))).normalize()
    if len(vals) != len(idx):
        raise ValueError("values and index length differ")
    out = []
    for v in vals:
        if isinstance(v, bool):
            raise TypeError("boolean value is not a valid z-score input")
        out.append(float("nan") if clean_value(v) is None else float(v))
    return pd.Series(out, index=idx, dtype="float64")


def run_collector(fn: Callable[[], list[SignalResult]], label: str) -> list[SignalResult]:
    """Never let one collector crash the pipeline."""
    try:
        res = fn()
    except Exception as exc:  # noqa: BLE001
        log.error("%s failed: %s", label, str(exc)[:200])
        return []
    for r in res:
        log.info("%s %s %s=%s (%s) %s", label, r.date, r.name, r.value, r.status, r.detail[:120])
    return res


def in_bbox(lat: float, lon: float, box: dict[str, float]) -> bool:
    return box["lat_min"] <= lat <= box["lat_max"] and box["lon_min"] <= lon <= box["lon_max"]
