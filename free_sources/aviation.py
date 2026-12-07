"""Aviation group: FAA NOTAM API (closure/restriction NOTAMs) and OpenSky airport movements.

FAA NOTAM API: `type` in the API is N/R/C (new/replace/cancel), not a closure category, so closures
and restrictions are recognised from the ICAO Q-code (e.g. QAFLC FIR closed, QRTCA temporary
restricted area, QARLC route closed) with keyword fallback (CLSD / CLOSED / PROHIBITED / RESTRICTED).

OpenSky overlap: the existing `airspace_traffic` signal is the mean number of airborne aircraft in five
regional circles (ADS-B point queries). OpenSky airport arrivals+departures at OIIE/LLBG/OJAM/ORBI
measure airline scheduling at specific airports — partially overlapping (Levant / Iraq circles), so
it is kept as an explanatory candidate and must be checked for correlation with airspace_traffic
before any promotion (see docs/NEW_SOURCES.md).
"""
from __future__ import annotations

import re
from typing import Any

import pandas as pd
import requests

from free_sources.common import SignalResult, get_credentials, http_get, skipped, today_utc, unknown

FAA_URL = "https://external-api.faa.gov/notamapi/v1/notams"
FIRS = ["OIIX", "ORBB", "OJAC", "LLLL"]
CLOSURE_QCODES = re.compile(r"/Q(AFLC|AFXX|ARLC|ARXX|RTCA|RRCA|RPCA|RDCA|RACA|RTXX|RPXX|RRXX|RDXX)\b")
CLOSURE_WORDS = re.compile(r"\b(CLSD|CLOSED|CLOSURE|PROHIBITED|RESTRICTED|DANGER AREA|NOT AVBL FOR (?:CIVIL|INTL))\b")

OPENSKY_API = "https://opensky-network.org/api"
OPENSKY_TOKEN_URL = "https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token"
AIRPORTS = ["OIIE", "LLBG", "OJAM", "ORBI"]

NOTAM_SIGNALS = ["faa_notam_closures"]
OPENSKY_SIGNALS = ["opensky_airport_movements"]


def is_closure_notam(text: str) -> bool:
    t = (text or "").upper()
    return bool(CLOSURE_QCODES.search(t) or CLOSURE_WORDS.search(t))


def parse_faa_notams(payload: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Return [{id, location, text, closure}] or None if the payload is not an FAA NOTAM response."""
    if not isinstance(payload, dict) or "items" not in payload:
        return None
    out = []
    for it in payload.get("items") or []:
        core = (((it or {}).get("properties") or {}).get("coreNOTAMData") or {}).get("notam") or {}
        if not core:
            continue
        text = str(core.get("text") or "")
        icao_text = ""
        for tr in (((it.get("properties") or {}).get("coreNOTAMData") or {}).get("notamTranslation") or []):
            if tr.get("type") == "ICAO":
                icao_text = str(tr.get("formattedText") or "")
        full = f"{icao_text}\n{text}"
        out.append({"id": core.get("id") or core.get("number"), "location": core.get("icaoLocation") or core.get("location"),
                    "type": core.get("type"), "text": full, "closure": is_closure_notam(full)})
    return out


def collect_faa_notams() -> list[SignalResult]:
    creds = get_credentials("FAA_NOTAM_CLIENT_ID", "FAA_NOTAM_CLIENT_SECRET")
    if creds is None:
        return skipped(NOTAM_SIGNALS)
    hdr = {"client_id": creds["FAA_NOTAM_CLIENT_ID"], "client_secret": creds["FAA_NOTAM_CLIENT_SECRET"]}
    day = today_utc()
    per_fir: dict[str, int] = {}
    for fir in FIRS:
        try:
            j = http_get("faa_notam", FAA_URL, params={"icaoLocation": fir, "pageSize": 1000}, headers=hdr).json()
        except Exception as exc:  # noqa: BLE001
            return [unknown("faa_notam_closures", day, f"{fir}: {exc}")]
        rows = parse_faa_notams(j)
        if rows is None:
            return [unknown("faa_notam_closures", day, f"{fir}: unrecognised payload")]
        per_fir[fir] = sum(1 for r in rows if r["closure"] and r.get("type") != "C")
    return [SignalResult("faa_notam_closures", day, float(sum(per_fir.values())),
                         detail=" ".join(f"{k}={v}" for k, v in per_fir.items()), extra=per_fir)]


# ----------------------------------------------------------------------------- OpenSky
def _opensky_auth() -> tuple[dict[str, str], Any] | None:
    """OAuth2 client credentials (current OpenSky accounts) or legacy basic auth (OPENSKY_USER/PASS)."""
    oauth = get_credentials("OPENSKY_CLIENT_ID", "OPENSKY_CLIENT_SECRET")
    if oauth:
        r = requests.post(OPENSKY_TOKEN_URL, data={"grant_type": "client_credentials",
                                                   "client_id": oauth["OPENSKY_CLIENT_ID"],
                                                   "client_secret": oauth["OPENSKY_CLIENT_SECRET"]}, timeout=30)
        r.raise_for_status()
        return {"Authorization": f"Bearer {r.json()['access_token']}"}, None
    basic = get_credentials("OPENSKY_USER", "OPENSKY_PASS")
    if basic:
        return {}, (basic["OPENSKY_USER"], basic["OPENSKY_PASS"])
    return None


def parse_opensky_flights(payload: Any) -> int | None:
    if payload is None:
        return None
    if isinstance(payload, list):
        return len(payload)
    return None


def collect_opensky(day: str | None = None) -> list[SignalResult]:
    try:
        auth = _opensky_auth()
    except Exception as exc:  # noqa: BLE001
        return [unknown("opensky_airport_movements", day or today_utc(), f"auth failed: {type(exc).__name__}")]
    if auth is None:
        return skipped(OPENSKY_SIGNALS)
    hdr, basic = auth
    # OpenSky airport endpoints are filled in a nightly batch -> use the previous complete UTC day
    d = pd.Timestamp(day) if day else pd.Timestamp.now(tz="UTC").tz_localize(None).normalize() - pd.Timedelta(days=1)
    begin, end = int(d.timestamp()), int((d + pd.Timedelta(days=1)).timestamp()) - 1
    counts = {}
    for ap in AIRPORTS:
        n_total = 0
        for kind in ("arrival", "departure"):
            try:
                r = http_get("opensky", f"{OPENSKY_API}/flights/{kind}", params={"airport": ap, "begin": begin, "end": end},
                             headers=hdr, auth=basic)
                n = parse_opensky_flights(r.json())
            except Exception as exc:  # noqa: BLE001
                # OpenSky answers 404 when there are no flights; any other failure is unknown
                if "404" in str(exc):
                    n = 0
                else:
                    return [unknown("opensky_airport_movements", d.strftime("%Y-%m-%d"), f"{ap} {kind}: {exc}")]
            if n is None:
                return [unknown("opensky_airport_movements", d.strftime("%Y-%m-%d"), f"{ap} {kind}: bad payload")]
            n_total += n
        counts[ap] = n_total
    if sum(counts.values()) == 0:
        # four major airports with zero movements is far likelier to be a data gap than real silence
        return [unknown("opensky_airport_movements", d.strftime("%Y-%m-%d"), "all airports returned 0/404")]
    return [SignalResult("opensky_airport_movements", d.strftime("%Y-%m-%d"), float(sum(counts.values())),
                         detail=" ".join(f"{k}={v}" for k, v in counts.items()), extra=counts)]
