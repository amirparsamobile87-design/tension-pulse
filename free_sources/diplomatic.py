"""Diplomatic group: US State Dept + UK FCDO travel advisories, official statements (DoD / CENTCOM RSS)
and US embassy security alerts.

Automates the manual `travel_advisory` event category of data/events.csv (the manual category stays
valid; nothing is written into events.csv automatically).

Travel-advisory sources (verified 2026-12-08 from the probe host):
- US: RSS feed https://travel.state.gov/_res/rss/TAsTWs.xml (the HTML page answered 403). Each item has
  <category domain="Threat-Level">Level N: ...</category> and <category domain="Country-Tag">XX</category>.
- UK: GOV.UK Content API https://www.gov.uk/api/content/foreign-travel-advice/<country> (official public
  API). details.alert_status gives the FCDO advice level, details.change_history gives dated changes.
History: FCDO change_history (multi-year) and Wayback Machine CDX snapshots of the US RSS feed
(snapshots exist from 2025-01, verified via CDX) -> has_history=true.
"""
from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from typing import Any

import pandas as pd

from free_sources.common import DATA_FREE, SignalResult, http_get, today_utc, unknown

US_RSS = "https://travel.state.gov/_res/rss/TAsTWs.xml"
FCDO_API = "https://www.gov.uk/api/content/foreign-travel-advice/{slug}"
WAYBACK_CDX = "https://web.archive.org/cdx/search/cdx"
STATE_FILE = DATA_FREE / "state" / "travel_advisories.json"

# State Dept Country-Tag codes are FIPS-like (IR, IS, LE, IZ), not ISO.
US_COUNTRIES = {"IR": "Iran", "IS": "Israel", "LE": "Lebanon", "IZ": "Iraq"}
FCDO_COUNTRIES = {"iran": "Iran", "israel": "Israel", "lebanon": "Lebanon", "iraq": "Iraq"}
FCDO_LEVELS = {  # mapped onto the US 1..4 scale; the most severe status wins
    "avoid_all_travel_to_whole_country": 4,
    "avoid_all_travel_to_parts": 3,
    "avoid_all_but_essential_travel_to_whole_country": 3,
    "avoid_all_but_essential_travel_to_parts": 2,
}
TRAVEL_SIGNALS = ["travel_advisory_level_sum", "travel_advisory_changes"]

DOD_RSS = "https://www.defense.gov/DesktopModules/ArticleCS/RSS.ashx?max=10&ContentType=1&Site=945"
CENTCOM_RSS = "https://www.centcom.mil/MEDIA/RSS/"
EMBASSY_FEEDS = {
    "IL": "https://il.usembassy.gov/category/alert/feed/",
    "IQ": "https://iq.usembassy.gov/category/alert/feed/",
    "LB": "https://lb.usembassy.gov/category/alert/feed/",
    # Iran: no US embassy since 1980 (Swiss protecting power) — nothing to collect.
}
DRAWDOWN_RE = re.compile(r"ordered departure|authorized departure|drawdown|draw down|evacuat|depart(ure)? immediately|"
                         r"leave (the country|immediately)|shelter in place|suspend(ed|s)? (routine )?(consular|operations)",
                         re.I)
OFFICIAL_SIGNALS = ["dod_news_new_items", "centcom_news_new_items", "embassy_alert_drawdown_flags"]


# ----------------------------------------------------------------------------- travel advisories
def parse_us_levels(xml_text: str) -> dict[str, dict[str, Any]]:
    root = ET.fromstring(xml_text)
    out: dict[str, dict[str, Any]] = {}
    for item in root.iter("item"):
        tags = {c.attrib.get("domain"): (c.text or "").strip() for c in item.findall("category")}
        code = tags.get("Country-Tag", "").upper()
        if code not in US_COUNTRIES:
            continue
        m = re.search(r"Level\s*(\d)", tags.get("Threat-Level", "") or (item.findtext("title") or ""))
        if not m:
            continue
        desc = item.findtext("description") or ""
        out[code] = {"level": int(m.group(1)), "pub": (item.findtext("pubDate") or "").strip(),
                     "hash": hashlib.sha1(desc.encode("utf-8")).hexdigest()[:12]}
    return out


def fcdo_level(alert_status: list[str] | None) -> int:
    lv = [FCDO_LEVELS.get(s, 1) for s in (alert_status or [])]
    return max(lv) if lv else 1


def parse_fcdo(payload: dict[str, Any]) -> dict[str, Any]:
    d = payload.get("details") or {}
    if "alert_status" not in d:
        raise ValueError("FCDO payload without details.alert_status")
    body = "".join(str(p.get("body", "")) for p in (d.get("parts") or []))
    return {"level": fcdo_level(d.get("alert_status")), "updated": payload.get("public_updated_at"),
            "hash": hashlib.sha1(body.encode("utf-8")).hexdigest()[:12],
            "history": [h.get("public_timestamp", "")[:10] for h in (d.get("change_history") or [])]}


def diff_states(prev: dict[str, Any], cur: dict[str, Any]) -> int:
    """Number of (source,country) whose level or text hash changed. Missing previous = no change."""
    n = 0
    for key, v in cur.items():
        p = prev.get(key)
        if p and (p.get("level") != v.get("level") or p.get("hash") != v.get("hash")):
            n += 1
    return n


def collect_travel(day: str | None = None) -> list[SignalResult]:
    day = day or today_utc()
    cur: dict[str, Any] = {}
    try:
        us = parse_us_levels(http_get("travel_us", US_RSS).text)
        missing = set(US_COUNTRIES) - set(us)
        if missing:
            raise ValueError(f"US advisory missing for {sorted(missing)}")
        cur.update({f"us:{k}": v for k, v in us.items()})
        for slug in FCDO_COUNTRIES:
            cur[f"uk:{slug}"] = parse_fcdo(http_get("travel_uk", FCDO_API.format(slug=slug)).json())
    except Exception as exc:  # noqa: BLE001
        return [unknown(n, day, str(exc)) for n in TRAVEL_SIGNALS]

    prev = {}
    if STATE_FILE.exists():
        try:
            prev = json.loads(STATE_FILE.read_text(encoding="utf-8")).get("state", {})
        except Exception:  # noqa: BLE001
            prev = {}
    changes = diff_states(prev, cur) if prev else None
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps({"date": day, "state": {k: {kk: vv for kk, vv in v.items() if kk != "history"}
                                                            for k, v in cur.items()}}, indent=1), encoding="utf-8")
    level_sum = float(sum(v["level"] for v in cur.values()))
    return [SignalResult("travel_advisory_level_sum", day, level_sum,
                         detail=" ".join(f"{k}={v['level']}" for k, v in sorted(cur.items()))),
            SignalResult("travel_advisory_changes", day, changes,
                         detail="first run: baseline saved" if changes is None else "")]


def fcdo_change_counts(payloads: dict[str, dict[str, Any]]) -> pd.Series:
    """Backfill helper: FCDO change_history -> number of FCDO updates per day across the 4 countries."""
    dates = []
    for p in payloads.values():
        dates += [d for d in parse_fcdo(p)["history"] if d]
    if not dates:
        return pd.Series(dtype="float64")
    s = pd.Series(1.0, index=pd.to_datetime(dates)).groupby(level=0).sum()
    return s.asfreq("D", fill_value=0.0)


def wayback_snapshots(url: str, start: str, end: str) -> list[str]:
    """One 200-status snapshot timestamp per day (CDX collapse=timestamp:8)."""
    j = http_get("wayback", WAYBACK_CDX, params={"url": url, "output": "json", "from": start.replace("-", ""),
                                                 "to": end.replace("-", ""), "filter": "statuscode:200",
                                                 "collapse": "timestamp:8"}, retries=3, pause=5).json()
    return [row[1] for row in j[1:]] if j else []


def backfill_us_levels(start: str, end: str, sleep_s: float = 1.5) -> pd.DataFrame:
    """US levels per day from Wayback snapshots of the RSS feed. Days without a snapshot are absent (unknown)."""
    import time
    rows = []
    for ts in wayback_snapshots(US_RSS, start, end):
        try:
            txt = http_get("wayback", f"https://web.archive.org/web/{ts}id_/{US_RSS}", retries=2, pause=5).text
            lv = parse_us_levels(txt)
        except Exception:  # noqa: BLE001
            continue
        if set(US_COUNTRIES) <= set(lv):
            rows.append({"date": f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}", **{k: lv[k]["level"] for k in US_COUNTRIES}})
        time.sleep(sleep_s)
    return pd.DataFrame(rows)


# ----------------------------------------------------------------------------- official statements
def parse_rss_items(xml_text: str) -> list[dict[str, str]]:
    root = ET.fromstring(xml_text)
    atom = "{http://www.w3.org/2005/Atom}"
    out = []
    for it in list(root.iter("item")) + list(root.iter(f"{atom}entry")):
        title = (it.findtext("title") or it.findtext(f"{atom}title") or "").strip()
        guid = (it.findtext("guid") or it.findtext("link") or it.findtext(f"{atom}id") or title).strip()
        desc = (it.findtext("description") or it.findtext(f"{atom}summary") or "")
        pub = (it.findtext("pubDate") or it.findtext(f"{atom}updated") or "").strip()
        try:
            date = parsedate_to_datetime(pub).astimezone(tz=None).strftime("%Y-%m-%d") if pub else ""
        except Exception:  # noqa: BLE001
            date = pub[:10]
        out.append({"guid": guid, "title": title, "date": date,
                    "drawdown": bool(DRAWDOWN_RE.search(f"{title} {desc}"))})
    return out


def _count_new(source: str, url: str, day: str) -> tuple[float | None, list[dict[str, str]], str]:
    try:
        items = parse_rss_items(http_get(source, url).text)
    except Exception as exc:  # noqa: BLE001
        return None, [], str(exc)
    return float(sum(1 for i in items if i["date"] == day)), items, ""


def collect_official(day: str | None = None) -> list[SignalResult]:
    day = day or today_utc()
    out = []
    for name, src, url in (("dod_news_new_items", "dod", DOD_RSS), ("centcom_news_new_items", "centcom", CENTCOM_RSS)):
        v, _, err = _count_new(src, url, day)
        out.append(SignalResult(name, day, v, detail=err))
    flags, errs = 0.0, []
    for cc, url in EMBASSY_FEEDS.items():
        v, items, err = _count_new(f"embassy_{cc}", url, day)
        if v is None:
            errs.append(f"{cc}: {err[:60]}")
            continue
        flags += sum(1 for i in items if i["date"] == day and i["drawdown"])
    # any failed embassy feed -> unknown (a blocked feed must not read as "no drawdown")
    out.append(SignalResult("embassy_alert_drawdown_flags", day, None if errs else flags, detail="; ".join(errs)))
    return out
