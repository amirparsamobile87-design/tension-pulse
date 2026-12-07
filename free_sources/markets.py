"""Market group: Yahoo Finance chart API (ILS=X, ^OVX, Brent calendar spread) and Tehran open-market
USD/IRR + Bahar-Azadi gold coin from tgju.org.

Overlap with existing registry (config.json):
- `ovx_volatility` (^OVX) already exists (disabled, weight 0.6). It is NOT touched. The new `ovx_level`
  is an explanatory copy written to data/free/ so it can be compared via new_source_report.
- `brent_vs_wti` exists; the Brent *calendar* spread (front vs M+3 / M+6) is new.

Tehran rates (tgju): https://api.tgju.org/v1/market/indicator/summary-table-data/<slug> returns
{"data": [[open, low, high, close, change_html, pct_html, "YYYY/MM/DD", jalali], ...]} newest first,
numbers with thousands separators. History back to 2011 (USD) / 2013 (coin) -> has_history=true.
robots.txt allows the API path. Values are rial. Data-quality checks:
- stale: close identical to the previous trading row (unchanged > 24h)  -> value=None (unknown)
- outlier: |log-return| > 3 sigma of the previous 30 trading rows      -> value=None (quarantined)
Explanatory only; an open-market FX rate reflects sanctions/inflation far more than military tension.
"""
from __future__ import annotations

import re
from urllib.parse import quote

import numpy as np
import pandas as pd

from free_sources.common import SignalResult, http_get, today_utc, unknown

YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
YAHOO_SIGNALS = {"usd_ils": "ILS=X", "ovx_level": "^OVX"}
BRENT_FRONT = "BZ=F"
MONTH_CODES = "FGHJKMNQUVXZ"
SPREAD_SIGNALS = {"brent_spread_m3": 3, "brent_spread_m6": 6}

TGJU_URL = "https://api.tgju.org/v1/market/indicator/summary-table-data/{slug}"
TGJU_SIGNALS = {"tehran_usd_irr": "price_dollar_rl", "tehran_coin_bahar": "sekeb"}
STALE_DAYS = 1
OUTLIER_SIGMA = 3.0
OUTLIER_WINDOW = 30


# ----------------------------------------------------------------------------- Yahoo
def parse_yahoo_chart(payload: dict) -> pd.Series:
    """Daily close series (UTC-normalised). Missing closes stay NaN and are dropped; never 0."""
    try:
        res = payload["chart"]["result"][0]
        ts = res.get("timestamp") or []
        close = res["indicators"]["quote"][0].get("close") or []
    except (KeyError, IndexError, TypeError):
        return pd.Series(dtype="float64")
    if not ts:
        return pd.Series(dtype="float64")
    idx = pd.to_datetime(ts, unit="s").normalize()
    s = pd.Series([np.nan if c is None else float(c) for c in close], index=idx, dtype="float64").dropna()
    return s[~s.index.duplicated(keep="last")]


def yahoo_close(symbol: str, range_: str = "1mo") -> pd.Series:
    r = http_get("yahoo", YAHOO_CHART.format(sym=quote(symbol, safe="")),
                 params={"range": range_, "interval": "1d"}, headers={"User-Agent": "Mozilla/5.0"})
    return parse_yahoo_chart(r.json())


def brent_contract_symbol(today: pd.Timestamp, months_ahead: int) -> str:
    """Yahoo symbol of a dated ICE-Brent (NYMEX BZ) contract `months_ahead` after the front month.

    The BZ front month is roughly the contract two months out (it expires the last business day of the
    second month preceding delivery), so front = month+2 and M+k = month+2+k."""
    t = pd.Timestamp(today)
    total = t.year * 12 + (t.month - 1) + 2 + months_ahead
    year, month = divmod(total, 12)
    return f"BZ{MONTH_CODES[month]}{year % 100:02d}.NYM"


def spread(front: pd.Series, deferred: pd.Series) -> float | None:
    """front - deferred on the latest common date (positive = backwardation = near-term tightness)."""
    if front.empty or deferred.empty:
        return None
    common = front.index.intersection(deferred.index)
    if common.empty:
        return None
    d = common.max()
    return float(front[d] - deferred[d])


def collect_yahoo(days: int = 10, range_: str = "1mo") -> list[SignalResult]:
    out: list[SignalResult] = []
    for name, sym in YAHOO_SIGNALS.items():
        try:
            s = yahoo_close(sym, range_)
        except Exception as exc:  # noqa: BLE001
            out.append(unknown(name, detail=str(exc)[:200]))
            continue
        if s.empty:
            out.append(unknown(name, detail="empty chart"))
            continue
        for d, v in s.tail(days).items():   # rewrite recent days: Yahoo revises closes
            out.append(SignalResult(name, d.strftime("%Y-%m-%d"), v, detail=sym))
    try:
        front = yahoo_close(BRENT_FRONT)
    except Exception as exc:  # noqa: BLE001
        return out + [unknown(n, detail=f"front: {exc}"[:200]) for n in SPREAD_SIGNALS]
    now = pd.Timestamp.now(tz="UTC").tz_localize(None)
    for name, k in SPREAD_SIGNALS.items():
        val, used = None, ""
        for shift in (0, 1):    # around roll dates the computed contract may already be the next one
            sym = brent_contract_symbol(now, k + shift)
            try:
                val = spread(front, yahoo_close(sym))
            except Exception:  # noqa: BLE001 — many dated contracts are "Not Found" on Yahoo
                val = None
            if val is not None:
                used = sym
                break
        date = front.index.max().strftime("%Y-%m-%d") if not front.empty else today_utc()
        out.append(SignalResult(name, date, val, detail=used or "deferred contract unavailable"))
    return out


# ----------------------------------------------------------------------------- tgju
_NUM_RE = re.compile(r"[^\d.]")


def _num(x) -> float | None:
    if x is None:
        return None
    s = _NUM_RE.sub("", str(x))
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_tgju_rows(payload: dict) -> pd.Series:
    """Close series indexed by Gregorian date (column 6). Unparseable rows are skipped."""
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not rows:
        return pd.Series(dtype="float64")
    vals, idx = [], []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 7:
            continue
        close = _num(row[3])
        try:
            d = pd.to_datetime(str(row[6]).strip(), format="%Y/%m/%d")
        except (ValueError, TypeError):
            continue
        if close is None or close <= 0:
            continue
        idx.append(d)
        vals.append(close)
    s = pd.Series(vals, index=pd.DatetimeIndex(idx), dtype="float64").sort_index()
    return s[~s.index.duplicated(keep="last")]


def quality_flags(s: pd.Series, window: int = OUTLIER_WINDOW, sigma: float = OUTLIER_SIGMA) -> pd.DataFrame:
    """Per-row flags: stale (unchanged vs previous row) and outlier (|log-ret| > sigma * rolling std of
    the previous `window` rows; needs >= 10 prior returns, otherwise not flagged)."""
    s = s.sort_index().astype("float64")
    stale = s.eq(s.shift(1))
    lr = np.log(s / s.shift(1))
    sd = lr.shift(1).rolling(window, min_periods=10).std()
    mu = lr.shift(1).rolling(window, min_periods=10).mean()
    z = (lr - mu) / sd.replace(0, np.nan)
    outlier = z.abs() > sigma
    return pd.DataFrame({"value": s, "stale": stale.fillna(False), "outlier": outlier.fillna(False), "z": z})


def clean_tgju(s: pd.Series) -> pd.Series:
    """Values that fail a quality check become NaN (unknown), never a copied-forward or 0 value."""
    f = quality_flags(s)
    return f["value"].where(~(f["stale"] | f["outlier"]))


def collect_tgju(days: int = 10, backfill: bool = False) -> list[SignalResult]:
    out: list[SignalResult] = []
    for name, slug in TGJU_SIGNALS.items():
        try:
            r = http_get("tgju", TGJU_URL.format(slug=slug), headers={"User-Agent": "Mozilla/5.0"})
            raw = parse_tgju_rows(r.json())
        except Exception as exc:  # noqa: BLE001
            out.append(unknown(name, detail=str(exc)[:200]))
            continue
        if raw.empty:
            out.append(unknown(name, detail="tgju layout not recognised"))
            continue
        flags = quality_flags(raw)
        sel = flags if backfill else flags.tail(days)
        for d, row in sel.iterrows():
            bad = [k for k in ("stale", "outlier") if bool(row[k])]
            val = None if bad else row["value"]
            out.append(SignalResult(name, d.strftime("%Y-%m-%d"), val,
                                    detail=("quality:" + ",".join(bad)) if bad else slug))
        last = raw.index.max()
        age = (pd.Timestamp.now(tz="UTC").tz_localize(None).normalize() - last).days
        if age > STALE_DAYS + 1:   # +1: Friday closure in Iran
            out.append(unknown(name, detail=f"stale feed: newest row {last.date()} ({age}d old)"))
    return out


def collect_markets() -> list[SignalResult]:
    return collect_yahoo() + collect_tgju()


__all__ = ["collect_yahoo", "collect_tgju", "collect_markets", "parse_yahoo_chart", "parse_tgju_rows",
           "quality_flags", "clean_tgju", "brent_contract_symbol", "spread"]
