"""EVALUATION-ONLY sources: ACLED (conflict events) and Polymarket (prediction-market prices).

These are *labels / benchmarks*, not inputs. They are written ONLY under data/acled/ and data/polymarket/
and must never become a stream in config.json (that would leak the target into the index and break the
"unusual activity, not war probability" framing of PROTOCOL.md). `assert_not_in_signal_pipeline()` is
called by scripts/collect_free_sources.py and by the test-suite and raises if any stream references them.

Note: the pre-existing `polymarket_contract` stream (disabled, group prediction) predates this PR and is
left untouched; it reads a single market via collectors.prediction_market_series, not data/polymarket/.

ACLED: needs a free researcher account. Credentials: ACLED_KEY + ACLED_EMAIL (env / GitHub Secrets).
The API moved to https://acleddata.com/api/acled/read (legacy api.acleddata.com no longer resolves);
the new API uses OAuth (email + password). We send key/email as legacy query params first and fall back
to OAuth (ACLED_EMAIL as username, ACLED_KEY as password). NOT verified live (no credentials on probe host).
Polymarket: public Gamma API (no key), https://gamma-api.polymarket.com/public-search.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pandas as pd
import requests

from free_sources.common import BASE, HEADERS, get_credentials, http_get, log, today_utc

ACLED_DIR = BASE / "data" / "acled"
POLYMARKET_DIR = BASE / "data" / "polymarket"
EVAL_ONLY_DIRS = ("data/acled", "data/polymarket")
EVAL_ONLY_SOURCES = ("acled", "polymarket_eval")

ACLED_READ = "https://acleddata.com/api/acled/read"
ACLED_TOKEN = "https://acleddata.com/oauth/token"
ACLED_COUNTRIES = ["Iran", "Israel", "Lebanon", "Iraq", "Yemen", "Syria"]

POLY_SEARCH = "https://gamma-api.polymarket.com/public-search"
POLY_QUERIES = ["iran", "israel iran", "strike iran"]


class EvalLeakError(AssertionError):
    pass


def assert_not_in_signal_pipeline(cfg: dict) -> None:
    """Raise EvalLeakError if any registered stream reads ACLED / eval-Polymarket data."""
    for s in cfg.get("streams", []):
        path = str(s.get("path", "")).replace("\\", "/")
        src = str(s.get("source", "")).lower()
        if any(d in path for d in EVAL_ONLY_DIRS) or src in EVAL_ONLY_SOURCES:
            raise EvalLeakError(f"eval-only data referenced by stream '{s.get('name')}' — forbidden")


# ----------------------------------------------------------------------------- ACLED
def parse_acled(payload: Any) -> list[dict] | None:
    """Return event rows, [] for a valid empty answer, None if the payload is not an ACLED response."""
    if not isinstance(payload, dict):
        return None
    if payload.get("success") is False or "data" not in payload:
        return None
    data = payload["data"]
    return data if isinstance(data, list) else None


def acled_daily_counts(rows: list[dict]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=["date", "country", "events", "fatalities"])
    df = pd.DataFrame(rows)
    df["fatalities"] = pd.to_numeric(df.get("fatalities"), errors="coerce")
    g = df.groupby(["event_date", "country"]).agg(events=("event_date", "size"), fatalities=("fatalities", "sum"))
    return g.reset_index().rename(columns={"event_date": "date"})


def _acled_oauth_token(email: str, password: str) -> str | None:
    try:
        r = requests.post(ACLED_TOKEN, data={"username": email, "password": password, "grant_type": "password",
                                             "client_id": "acled"}, headers=HEADERS, timeout=30)
        if r.ok:
            return r.json().get("access_token")
    except Exception as exc:  # noqa: BLE001
        log.warning("acled oauth failed: %s", type(exc).__name__)
    return None


def collect_acled(days: int = 14, out_dir: Path | None = None) -> dict:
    creds = get_credentials("ACLED_KEY", "ACLED_EMAIL")
    if not creds:
        log.warning("acled skipped: no credentials")
        return {"status": "skipped", "detail": "skipped: no credentials"}
    out = Path(out_dir) if out_dir else ACLED_DIR
    end = pd.Timestamp.now(tz="UTC").normalize().tz_localize(None)
    start = end - pd.Timedelta(days=days)
    params = {"country": "|".join(ACLED_COUNTRIES), "event_date": f"{start:%Y-%m-%d}|{end:%Y-%m-%d}",
              "event_date_where": "BETWEEN", "limit": 5000, "_format": "json"}
    rows = None
    try:
        r = http_get("acled", ACLED_READ, params={**params, "key": creds["ACLED_KEY"], "email": creds["ACLED_EMAIL"]},
                     retries=1, cache=False)
        rows = parse_acled(r.json())
    except Exception as exc:  # noqa: BLE001
        log.info("acled legacy auth failed (%s); trying OAuth", str(exc)[:80])
    if rows is None:
        tok = _acled_oauth_token(creds["ACLED_EMAIL"], creds["ACLED_KEY"])
        if tok:
            try:
                r = http_get("acled", ACLED_READ, params=params, headers={"Authorization": f"Bearer {tok}"},
                             retries=1, cache=False)
                rows = parse_acled(r.json())
            except Exception as exc:  # noqa: BLE001
                log.warning("acled read failed: %s", str(exc)[:120])
    if rows is None:
        return {"status": "unknown", "detail": "acled unreachable or auth rejected"}
    out.mkdir(parents=True, exist_ok=True)
    (out / f"acled_events_{end:%Y-%m-%d}.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    counts = acled_daily_counts(rows)
    path = out / "acled_daily_counts.csv"
    old = pd.read_csv(path) if path.exists() else pd.DataFrame(columns=counts.columns)
    merged = pd.concat([old, counts]).drop_duplicates(["date", "country"], keep="last").sort_values(["date", "country"])
    merged.to_csv(path, index=False)
    return {"status": "ok", "rows": len(rows), "path": str(path)}


# ----------------------------------------------------------------------------- Polymarket
def _json_list(v: Any) -> list:
    if isinstance(v, list):
        return v
    try:
        x = json.loads(v)
        return x if isinstance(x, list) else []
    except (TypeError, ValueError):
        return []


def parse_polymarket_search(payload: Any) -> list[dict]:
    """Flatten open binary markets: [{market_id, question, yes_price|None, volume|None, end_date}]."""
    out = []
    events = payload.get("events", []) if isinstance(payload, dict) else []
    for ev in events:
        for m in ev.get("markets", []) or []:
            if m.get("closed"):
                continue
            outcomes = [str(o).lower() for o in _json_list(m.get("outcomes"))]
            prices = _json_list(m.get("outcomePrices"))
            yes = None
            if "yes" in outcomes and len(prices) == len(outcomes):
                try:
                    yes = float(prices[outcomes.index("yes")])
                except (TypeError, ValueError):
                    yes = None
            try:
                vol = float(m.get("volume")) if m.get("volume") is not None else None
            except (TypeError, ValueError):
                vol = None
            out.append({"market_id": str(m.get("id")), "question": m.get("question", ""), "yes_price": yes,
                        "volume": vol, "end_date": m.get("endDate", "")})
    return out


def collect_polymarket(out_dir: Path | None = None) -> dict:
    out = Path(out_dir) if out_dir else POLYMARKET_DIR
    seen: dict[str, dict] = {}
    errors = []
    for q in POLY_QUERIES:
        try:
            r = http_get("polymarket", POLY_SEARCH, params={"q": q, "limit_per_type": 20, "events_status": "active"})
            for m in parse_polymarket_search(r.json()):
                if "iran" in m["question"].lower():     # search is fuzzy; keep Iran-related markets only
                    seen[m["market_id"]] = m
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc)[:80])
    if not seen and errors:
        return {"status": "unknown", "detail": "; ".join(errors)}
    day = today_utc()
    out.mkdir(parents=True, exist_ok=True)
    (out / f"snapshot_{day}.json").write_text(json.dumps(list(seen.values()), ensure_ascii=False, indent=1),
                                               encoding="utf-8")
    path = out / "markets_daily.csv"
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "market_id", "question", "yes_price", "volume", "end_date"])
        for m in seen.values():
            w.writerow([day, m["market_id"], m["question"], "" if m["yes_price"] is None else m["yes_price"],
                        "" if m["volume"] is None else m["volume"], m["end_date"]])
    return {"status": "ok", "markets": len(seen), "path": str(path)}
