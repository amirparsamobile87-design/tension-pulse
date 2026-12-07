"""Maritime group: NGA NAVAREA IX broadcast warnings and US MARAD MSCI advisories.

UKMTO (www.ukmto.org) is probed but NOT collected: it answered HTTP 403 behind a bot-protection
challenge from the probe host on 2026-12-08. Getting around bot protection is out of scope, so
there is no UKMTO collector (see docs/NEW_SOURCES.md).
"""
from __future__ import annotations

import json
import re
from typing import Any

import pandas as pd

from free_sources.common import DATA_FREE, SignalResult, http_get, in_bbox, today_utc, unknown

NGA_URL = "https://msi.nga.mil/api/publications/broadcast-warn"
MARAD_URL = "https://www.maritime.dot.gov/msci-advisories"
STATE_DIR = DATA_FREE / "state"

REGIONS = {
    "persian_gulf": {"lat_min": 23.5, "lat_max": 30.5, "lon_min": 47.5, "lon_max": 56.0},
    "hormuz": {"lat_min": 24.5, "lat_max": 27.5, "lon_min": 55.5, "lon_max": 58.5},
    "red_sea": {"lat_min": 12.0, "lat_max": 30.0, "lon_min": 32.0, "lon_max": 44.0},
}
REGION_WORDS = re.compile(r"persian gulf|arabian gulf|hormuz|red sea|bab[- ]el[- ]mandeb|bab al[- ]mandeb|gulf of oman|"
                          r"gulf of aden|iran|israel|yemen|houthi", re.I)
# NGA position format, e.g. "26-34.50N 056-15.00E" or "26-34N 056-15E"
POS_RE = re.compile(r"(\d{1,2})-(\d{1,2}(?:\.\d+)?)\s*([NS])\s+(\d{1,3})-(\d{1,2}(?:\.\d+)?)\s*([EW])")
NGA_SIGNALS = ["nga_navarea9_new_warnings"]
MARAD_SIGNALS = ["marad_msci_new_advisories"]


def parse_positions(text: str) -> list[tuple[float, float]]:
    out = []
    for m in POS_RE.finditer(text or ""):
        lat = int(m.group(1)) + float(m.group(2)) / 60.0
        lon = int(m.group(4)) + float(m.group(5)) / 60.0
        out.append((-lat if m.group(3) == "S" else lat, -lon if m.group(6) == "W" else lon))
    return out


def warning_regions(text: str) -> set[str]:
    hits = set()
    for lat, lon in parse_positions(text):
        for name, box in REGIONS.items():
            if in_bbox(lat, lon, box):
                hits.add(name)
    if not hits:
        low = (text or "").lower()
        if "persian gulf" in low or "arabian gulf" in low:
            hits.add("persian_gulf")
        if "hormuz" in low:
            hits.add("hormuz")
        if "red sea" in low or "mandeb" in low:
            hits.add("red_sea")
    return hits


def parse_nga_issue_date(s: str) -> str | None:
    """NGA issueDate like '081200Z DEC 2026' -> '2026-12-08'."""
    m = re.match(r"\s*(\d{2})(\d{4})Z\s+([A-Z]{3})\s+(\d{4})", str(s or "").upper())
    if not m:
        return None
    try:
        return pd.Timestamp(f"{m.group(4)}-{m.group(3)}-{m.group(1)}").strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        return None


def parse_nga_warnings(payload: Any) -> list[dict[str, Any]] | None:
    """Return list of {id, date, regions}. None when the payload is not a recognisable NGA response."""
    if isinstance(payload, dict):
        items = payload.get("broadcast-warn")
        if items is None:
            items = payload.get("warnings")
    elif isinstance(payload, list):
        items = payload
    else:
        items = None
    if items is None:
        return None
    rows = []
    for it in items:
        if str(it.get("navArea", "9")).strip().upper() not in ("9", "IX"):
            continue
        wid = f"{it.get('msgYear')}-{it.get('msgNumber')}"
        rows.append({"id": wid, "date": parse_nga_issue_date(it.get("issueDate")),
                     "regions": sorted(warning_regions(it.get("text", "")))})
    return rows


def count_new_in_regions(rows: list[dict[str, Any]], day: str) -> float:
    return float(sum(1 for r in rows if r["date"] == day and r["regions"]))


def collect_nga(day: str | None = None) -> list[SignalResult]:
    day = day or today_utc()
    try:
        j = http_get("nga", NGA_URL, params={"output": "json", "status": "A", "navArea": "9"}).json()
    except Exception as exc:  # noqa: BLE001
        return [unknown("nga_navarea9_new_warnings", day, str(exc))]
    rows = parse_nga_warnings(j)
    if rows is None:
        return [unknown("nga_navarea9_new_warnings", day, "unrecognised payload")]
    # previous days are re-counted too, since warnings issued late in a day may appear on the next run
    days = sorted({r["date"] for r in rows if r["date"]} | {day})[-3:]
    return [SignalResult("nga_navarea9_new_warnings", d, count_new_in_regions(rows, d),
                         detail=f"{len(rows)} active NAVAREA IX warnings") for d in days]


# ----------------------------------------------------------------------------- MARAD
ADVISORY_RE = re.compile(r"\b(20\d{2})-(\d{3})\b")


def parse_marad_advisories(html: str) -> list[dict[str, str]]:
    """Extract MSCI advisory ids (YYYY-NNN) whose surrounding text mentions the region."""
    if not html or "advisor" not in html.lower():
        raise ValueError("MARAD page layout not recognised")
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text)
    out: dict[str, str] = {}
    for m in ADVISORY_RE.finditer(text):
        ctx = text[m.start(): m.start() + 220]
        if REGION_WORDS.search(ctx):
            out.setdefault(m.group(0), ctx[:160])
    return [{"id": k, "title": v} for k, v in sorted(out.items())]


def _load_seen(name: str) -> set[str]:
    p = STATE_DIR / f"{name}_seen.json"
    if not p.exists():
        return set()
    try:
        return set(json.loads(p.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001
        return set()


def _save_seen(name: str, seen: set[str]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / f"{name}_seen.json").write_text(json.dumps(sorted(seen), indent=0), encoding="utf-8")


def new_ids(current: list[str], seen: set[str], first_run: bool) -> list[str]:
    """On the very first run everything is 'already seen' (no spurious spike)."""
    return [] if first_run else [i for i in current if i not in seen]


def collect_marad(day: str | None = None, state_name: str = "marad") -> list[SignalResult]:
    day = day or today_utc()
    try:
        html = http_get("marad", MARAD_URL).text
        advs = parse_marad_advisories(html)
    except Exception as exc:  # noqa: BLE001
        return [unknown("marad_msci_new_advisories", day, str(exc))]
    seen = _load_seen(state_name)
    ids = [a["id"] for a in advs]
    fresh = new_ids(ids, seen, first_run=not seen)
    _save_seen(state_name, seen | set(ids))
    if not seen:
        return [unknown("marad_msci_new_advisories", day, f"first run: {len(ids)} ids baselined")]
    return [SignalResult("marad_msci_new_advisories", day, float(len(fresh)), detail=",".join(fresh)[:200])]

