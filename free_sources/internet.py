"""Internet group: IODA (telescope + per-ASN BGP) and Cloudflare Radar (outage annotations, traffic).

Overlap note: config.json already has `iran_internet_bgp` and `iran_internet_ping` (country-level IODA,
group "comms", weighted). They are NOT duplicated here. This module adds only:
  - ioda_ir_telescope   : country-level `merit-nt` (network telescope) — not yet in the registry;
  - ioda_ir_asn_bgp     : BGP visible /24s summed over the main Iranian transit/mobile ASNs.
The legacy host api.ioda.caida.org did not resolve from the probe host (2026-12-08); the current
host api.ioda.inetintel.cc.gatech.edu (already used by collectors.py) is used, with the legacy
host kept as a fallback.
"""
from __future__ import annotations

from typing import Any

import pandas as pd

from free_sources.common import SignalResult, get_credentials, http_get, skipped, unknown

IODA_HOSTS = ["https://api.ioda.inetintel.cc.gatech.edu/v2", "https://api.ioda.caida.org/v2"]
# AS12880 DCI/TIC (international gateway), AS58224 TCI, AS44244 Irancell, AS197207 MCCI
IODA_ASNS = ["12880", "58224", "44244", "197207"]
CF_BASE = "https://api.cloudflare.com/client/v4/radar"

IODA_SIGNALS = ["ioda_ir_telescope", "ioda_ir_asn_bgp"]
CF_SIGNALS = ["cloudflare_ir_outage_annotations", "cloudflare_ir_traffic"]


# ----------------------------------------------------------------------------- IODA
def parse_ioda_daily(payload: dict[str, Any], datasource: str) -> pd.Series:
    """IODA raw signal -> daily mean. Null points are dropped; a day with no points is absent (unknown)."""
    rows = []
    for group in (payload or {}).get("data") or []:
        for sig in group or []:
            if sig.get("datasource") != datasource:
                continue
            t0, step = sig.get("from"), sig.get("step")
            if t0 is None or not step:
                continue
            for i, v in enumerate(sig.get("values") or []):
                if v is not None:
                    rows.append((t0 + i * step, float(v)))
    if not rows:
        return pd.Series(dtype="float64")
    ts, vs = zip(*rows)
    s = pd.Series(vs, index=pd.to_datetime(ts, unit="s"))
    return s.resample("D").mean().dropna()


def _ioda_get(path: str, params: dict) -> dict:
    last = None
    for host in IODA_HOSTS:
        try:
            return http_get("ioda", f"{host}{path}", params=params).json()
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise RuntimeError(f"IODA unreachable: {last}")


def collect_ioda(days: int = 3, end: pd.Timestamp | None = None) -> list[SignalResult]:
    """Last `days` complete UTC days. Each day/signal is independent: a failure yields unknown."""
    end_day = (pd.Timestamp(end) if end is not None else pd.Timestamp.now(tz="UTC").tz_localize(None)).normalize()
    start = end_day - pd.Timedelta(days=days)
    params = {"from": int(start.timestamp()), "until": int(end_day.timestamp())}
    dates = [d.strftime("%Y-%m-%d") for d in pd.date_range(start, end_day - pd.Timedelta(days=1))]
    out: list[SignalResult] = []

    try:
        tel = parse_ioda_daily(_ioda_get("/signals/raw/country/IR", dict(params, datasource="merit-nt")), "merit-nt")
    except Exception as exc:  # noqa: BLE001
        tel, err = pd.Series(dtype="float64"), str(exc)
    else:
        err = ""
    for d in dates:
        v = tel.get(pd.Timestamp(d))
        out.append(SignalResult("ioda_ir_telescope", d, v, detail=err or "merit-nt daily mean"))

    per_asn: dict[str, pd.Series] = {}
    for asn in IODA_ASNS:
        try:
            per_asn[asn] = parse_ioda_daily(_ioda_get(f"/signals/raw/asn/{asn}", dict(params, datasource="bgp")), "bgp")
        except Exception:  # noqa: BLE001
            per_asn[asn] = pd.Series(dtype="float64")
    for d in dates:
        vals = [s.get(pd.Timestamp(d)) for s in per_asn.values()]
        # sum only when EVERY ASN reported; a partial sum would look like an outage
        if any(v is None or pd.isna(v) for v in vals):
            out.append(unknown("ioda_ir_asn_bgp", d, "incomplete ASN coverage"))
        else:
            out.append(SignalResult("ioda_ir_asn_bgp", d, float(sum(vals)), detail=f"ASNs {','.join(IODA_ASNS)}"))
    return out


# ----------------------------------------------------------------------------- Cloudflare Radar
def _naive_utc(x: Any) -> pd.Timestamp:
    ts = pd.Timestamp(x)
    return ts.tz_convert(None) if ts.tzinfo is not None else ts


def parse_cf_outages(payload: dict[str, Any], dates: list[str], location: str = "IR") -> dict[str, float | None]:
    """Count outage annotations active on each date for `location`. Unsuccessful payload -> all None."""
    if not payload or not payload.get("success"):
        return {d: None for d in dates}
    anns = (payload.get("result") or {}).get("annotations")
    if anns is None:
        return {d: None for d in dates}
    counts = {d: 0.0 for d in dates}
    for a in anns:
        locs = [str(x).upper() for x in (a.get("locations") or [])]
        locs += [str((x or {}).get("code", "")).upper() for x in (a.get("locationsDetails") or [])]
        if locs and location.upper() not in locs:
            continue
        try:
            s = _naive_utc(a.get("startDate"))
            e = _naive_utc(a.get("endDate")) if a.get("endDate") else pd.Timestamp.now(tz="UTC").tz_localize(None)
        except Exception:  # noqa: BLE001
            continue
        for d in dates:
            ds, de = pd.Timestamp(d), pd.Timestamp(d) + pd.Timedelta(days=1)
            if s < de and e >= ds:
                counts[d] += 1.0
    return counts


def parse_cf_timeseries(payload: dict[str, Any]) -> pd.Series:
    if not payload or not payload.get("success"):
        return pd.Series(dtype="float64")
    res = payload.get("result") or {}
    key = next((k for k in res if k.startswith("serie") or k == "main"), None)
    if key is None:
        return pd.Series(dtype="float64")
    ser = res[key] or {}
    ts, vals = ser.get("timestamps") or [], ser.get("values") or []
    if not ts or len(ts) != len(vals):
        return pd.Series(dtype="float64")
    s = pd.Series(pd.to_numeric(pd.Series(vals), errors="coerce").values,
                  index=pd.to_datetime(ts, utc=True).tz_convert(None))
    return s.resample("D").mean().dropna()


def collect_cloudflare(days: int = 3) -> list[SignalResult]:
    creds = get_credentials("CLOUDFLARE_API_TOKEN")
    if creds is None:
        return skipped(CF_SIGNALS)
    hdr = {"Authorization": f"Bearer {creds['CLOUDFLARE_API_TOKEN']}"}
    end_day = pd.Timestamp.now(tz="UTC").tz_localize(None).normalize()
    dates = [d.strftime("%Y-%m-%d") for d in pd.date_range(end_day - pd.Timedelta(days=days), end_day - pd.Timedelta(days=1))]
    out: list[SignalResult] = []
    try:
        j = http_get("cloudflare", f"{CF_BASE}/annotations/outages",
                     params={"location": "IR", "dateRange": "14d", "limit": 100, "format": "json"}, headers=hdr).json()
        counts, err = parse_cf_outages(j, dates), ""
    except Exception as exc:  # noqa: BLE001
        counts, err = {d: None for d in dates}, str(exc)
    out += [SignalResult("cloudflare_ir_outage_annotations", d, counts[d], detail=err) for d in dates]
    try:
        j = http_get("cloudflare", f"{CF_BASE}/netflows/timeseries",
                     params={"location": "IR", "dateRange": "14d", "aggInterval": "1h", "format": "json"},
                     headers=hdr).json()
        ts, err = parse_cf_timeseries(j), ""
    except Exception as exc:  # noqa: BLE001
        ts, err = pd.Series(dtype="float64"), str(exc)
    out += [SignalResult("cloudflare_ir_traffic", d, ts.get(pd.Timestamp(d)), detail=err or "netflows normalized")
            for d in dates]
    return out

