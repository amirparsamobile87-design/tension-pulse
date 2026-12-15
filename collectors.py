"""جمع‌آوری داده از منابع رایگان. هر تابع یک سری زمانی روزانه (pandas Series) برمی‌گرداند."""
import csv
import threading
import tempfile
from contextlib import contextmanager
import io
import os
import re
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import requests

import features

HEADERS = {"User-Agent": "tension-index/0.1 (personal research project)"}
TIMEOUT = 40
GDELT_API = "https://api.gdeltproject.org/api/v2/doc/doc"
CACHEABLE_SOURCES = {"yahoo", "wikipedia", "ioda"}
PENDING_FIELDS = ["date", "category", "level", "note", "source", "url"]


_clock = threading.local()
_gdelt_lock = threading.Lock()
_next_gdelt = 0.0


@contextmanager
def fetch_deadline(deadline, gdelt_interval=10):
    previous_interval = getattr(_clock, "gdelt_interval", 10)
    _clock.gdelt_interval = gdelt_interval
    previous = getattr(_clock, "deadline", None)
    _clock.deadline = deadline
    try:
        yield
    finally:
        _clock.deadline = previous
        _clock.gdelt_interval = previous_interval


def _remaining():
    end = getattr(_clock, "deadline", None)
    if end is None:
        return float("inf")
    remaining = end - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("source deadline")
    return remaining


def _pause(seconds):
    if seconds >= _remaining():
        raise TimeoutError("source deadline")
    time.sleep(seconds)


def _pace_gdelt():
    # Space request starts, including retries, across the parallel hourly workers.
    global _next_gdelt
    while True:
        with _gdelt_lock:
            delay = _next_gdelt - time.monotonic()
            if delay <= 0:
                _next_gdelt = time.monotonic() + getattr(_clock, "gdelt_interval", 10)
                return
        _pause(delay)


def _defer_gdelt(seconds):
    global _next_gdelt
    until = time.monotonic() + seconds
    with _gdelt_lock:
        _next_gdelt = max(_next_gdelt, until)


def _get_json(url, params=None, retries=3, pause=5):
    for attempt in range(retries):
        if url == GDELT_API:
            _pace_gdelt()
        delay = pause * (attempt + 1)
        try:
            timeout = min(TIMEOUT, _remaining())
            r = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as exc:
            response = getattr(exc, "response", None)
            if response is not None:
                if 400 <= response.status_code < 500 and response.status_code not in (408, 429):
                    raise
                retry_after = response.headers.get("Retry-After", "")
                if retry_after.isdigit():
                    delay = max(delay, int(retry_after))
                elif retry_after:
                    try:
                        delay = max(delay, parsedate_to_datetime(retry_after).timestamp() - time.time())
                    except (ValueError, TypeError, OverflowError):
                        pass
                if url == GDELT_API and response.status_code == 429:
                    _defer_gdelt(delay)
            if attempt + 1 == retries:
                raise RuntimeError("دریافت ناموفق بود") from exc
            _pause(delay)


def gdelt_series(query, mode="timelinevol", timespan="90d", start=None, end=None):
    """دریافت سری زمانی از GDELT DOC 2.0 (پشتیبانی از timespan یا بازه‌ی start/end)."""
    params = {"query": query, "mode": mode, "format": "json"}
    if start is not None and end is not None:
        s_ts = pd.Timestamp(start)
        e_ts = pd.Timestamp(end)
        params["startdatetime"] = f"{s_ts:%Y%m%d}000000"
        params["enddatetime"] = f"{e_ts:%Y%m%d}235959"
    else:
        params["timespan"] = timespan or "90d"
    j = _get_json(GDELT_API, params=params, pause=6)
    data = j["timeline"][0]["data"]
    df = pd.DataFrame(data)
    idx = pd.to_datetime(df["date"], format="%Y%m%dT%H%M%SZ")
    s = pd.Series(df["value"].astype(float).values, index=idx)
    return s.resample("D").mean()


def wikipedia_series(article, start, end, project="en.wikipedia"):
    url = (
        "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/"
        f"{project}/all-access/user/{quote(article, safe='')}/daily/{start:%Y%m%d}/{end:%Y%m%d}"
    )
    j = _get_json(url, pause=3)
    items = j["items"]
    idx = pd.to_datetime([i["timestamp"] for i in items], format="%Y%m%d%H")
    return pd.Series([float(i["views"]) for i in items], index=idx).asfreq("D")


def yahoo_series(symbol, start, end):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}"
    params = {
        "period1": int(start.timestamp()),
        "period2": int((end + pd.Timedelta(days=1)).timestamp()),
        "interval": "1d",
    }
    j = _get_json(url, params=params, pause=3)
    res = j["chart"]["result"][0]
    idx = pd.to_datetime(res["timestamp"], unit="s").normalize()
    close = res["indicators"]["quote"][0]["close"]
    s = pd.Series(close, index=idx, dtype="float64").dropna()
    s = s[~s.index.duplicated(keep="last")]
    return s.asfreq("D").ffill()  # آخر هفته‌ها و تعطیلی‌ها با آخرین قیمت پر می‌شوند


def prediction_market_series(market_id, start, end, api_url=None):
    """سری روزانه‌ی قیمت/احتمال یک قرارداد بازار پیش‌بینی.
    آدرس API و شناسه‌ی قرارداد باید صریحاً در config تنظیم شوند (بدون حدس از حافظه)."""
    if not api_url or not str(api_url).strip():
        raise ValueError("TODO: آدرس عمومی API بازار پیش‌بینی (api_url) در config تنظیم نشده است.")
    if not market_id or str(market_id).strip().upper() == "TODO":
        raise ValueError("TODO: شناسه‌ی قرارداد (market_id) در config تنظیم نشده است.")

    url = str(api_url).format(market_id=quote(str(market_id).strip(), safe=""))
    j = _get_json(url, pause=3)
    items = j if isinstance(j, list) else (j.get("history") or j.get("data") or [])
    if not items:
        raise RuntimeError(f"داده‌ای برای قرارداد {market_id} از بازار پیش‌بینی برنگشت.")

    rows = []
    for it in items:
        ts_val = it.get("t") or it.get("timestamp") or it.get("date")
        p_val = it.get("p") if it.get("p") is not None else it.get("price")
        if ts_val is None or p_val is None:
            continue
        if isinstance(ts_val, (int, float)):
            dt = pd.to_datetime(ts_val, unit="s").normalize()
        else:
            dt = pd.Timestamp(ts_val).normalize()
        rows.append((dt, float(p_val)))

    if not rows:
        raise RuntimeError(f"ساختار نقاط قیمت برای قرارداد {market_id} قابل خواندن نبود.")
    dts, vals = zip(*rows)
    s = pd.Series(vals, index=pd.DatetimeIndex(dts), dtype="float64").sort_index()
    s = s[~s.index.duplicated(keep="last")].asfreq("D").ffill()
    return s.loc[(s.index >= pd.Timestamp(start).normalize()) & (s.index <= pd.Timestamp(end).normalize())]


def csv_daily(path):
    """خواندن ستون‌های یک فایل روزانه با شاخص تاریخ."""
    p = Path(path)
    if not p.is_absolute():
        p = Path(__file__).parent / p
    df = pd.read_csv(p, parse_dates=["date"])
    return df.set_index("date").sort_index()


def csv_series(path):
    s = csv_daily(path)["value"].astype(float)
    return s.resample("D").mean()


def events_series(path, start, end, window=14):
    """رویدادهای دستی: CSV با ستون‌های date,category,level,note. هر رویداد `window` روز اثر می‌ماند."""
    p = Path(path)
    if not p.is_absolute():
        p = Path(__file__).parent / p
    df = pd.read_csv(p, comment="#", parse_dates=["date"])
    if df.empty:
        raise ValueError(f"{p.name} خالی است؛ رویدادها را اضافه کن")
    df["level"] = df["level"].astype(float)
    idx = pd.date_range(pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize(), freq="D")
    daily = df.groupby(df["date"].dt.normalize())["level"].sum().reindex(idx, fill_value=0.0)
    return daily.rolling(int(window), min_periods=1).sum()


def firms_series(bbox, key_env="FIRMS_MAP_KEY", days=60, end=None, source="VIIRS_SNPP_NRT"):
    """تعداد روزانه‌ی نقاط حرارتی ماهواره‌ای NASA FIRMS در یک جعبه (west,south,east,north)."""
    key = os.environ.get(key_env)
    if not key:
        raise RuntimeError(f"کلید رایگان FIRMS را در متغیر محیطی {key_env} بگذار")
    end = pd.Timestamp(end).normalize()
    d = end - pd.Timedelta(days=days - 1)
    frames = []
    while d <= end:
        n = min(5, (end - d).days + 1)
        url = f"https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/{source}/{bbox}/{n}/{d:%Y-%m-%d}"
        r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        if r.text.lstrip().startswith("latitude"):
            frames.append(pd.read_csv(io.StringIO(r.text), usecols=["acq_date"]))
        d += pd.Timedelta(days=n)
        time.sleep(1)
    if not frames:
        raise RuntimeError("FIRMS داده‌ای برنگرداند (کلید یا جعبه را بررسی کن)")
    df = pd.concat(frames)
    s = df.groupby(pd.to_datetime(df["acq_date"])).size().astype(float)
    return s.reindex(pd.date_range(s.index.min(), end, freq="D"), fill_value=0.0)


def ioda_series(country, datasource, start, end, chunk_days=30):
    """اتصال اینترنت یک کشور از IODA (Georgia Tech)؛ رایگان، بدون کلید، با تاریخچه."""
    start = pd.Timestamp(start).normalize()
    end = pd.Timestamp(end).normalize()
    parts = []
    d = start
    while d <= end:
        e = min(d + pd.Timedelta(days=chunk_days), end + pd.Timedelta(days=1))
        url = f"https://api.ioda.inetintel.cc.gatech.edu/v2/signals/raw/country/{country}"
        res = _get_json(url, {"from": int(d.timestamp()), "until": int(e.timestamp()),
                              "datasource": datasource})
        parts.append(_parse_ioda(res, datasource))
        d = e
        time.sleep(1)
    s = pd.concat([p for p in parts if len(p)])
    if s.empty:
        raise RuntimeError(f"IODA داده‌ای برای {country}/{datasource} برنگرداند")
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s.resample("D").mean().dropna()


def _parse_ioda(res, datasource):
    """پاسخ IODA: {"data": [[{"datasource","from","step","values":[...]}]]} ؛ مقادیر null حذف می‌شوند."""
    rows = []
    for group in res.get("data") or []:
        for sig in group:
            if sig.get("datasource") != datasource:
                continue
            t0, step, vals = sig.get("from"), sig.get("step"), sig.get("values") or []
            if t0 is None or not step:
                continue
            for i, v in enumerate(vals):
                if v is not None:
                    rows.append((t0 + i * step, float(v)))
    if not rows:
        return pd.Series(dtype="float64")
    ts, vs = zip(*rows)
    return pd.Series(vs, index=pd.to_datetime(ts, unit="s"))


def fetch_stream(stream, start, end):
    src = stream["source"]
    if src == "gdelt":
        if stream.get("use_startdatetime"):
            return gdelt_series(stream["query"], stream.get("mode", "timelinevol"), start=start, end=end)
        return gdelt_series(stream["query"], stream.get("mode", "timelinevol"), timespan=stream.get("timespan", "90d"))
    if src == "wikipedia":
        return wikipedia_series(stream["article"], start, end, project=stream.get("project", "en.wikipedia"))
    if src == "yahoo":
        s = yahoo_series(stream["symbol"], start, end)
        if stream.get("transform") == "spread_vs" and stream.get("vs_symbol"):
            vs = yahoo_series(stream["vs_symbol"], start, end)
            stream["_spread_precomputed"] = True
            return features.transform(s, "spread_vs", vs_series=vs)
        return s
    if src == "prediction_market":
        return prediction_market_series(stream.get("market_id"), start, end, api_url=stream.get("api_url"))
    if src == "csv":
        return csv_series(stream["path"])
    if src == "events":
        return events_series(stream["path"], start, end, stream.get("window", 14))
    if src == "firms":
        return firms_series(stream["bbox"], stream.get("key_env", "FIRMS_MAP_KEY"), stream.get("days", 60), end)
    if src == "ioda":
        return ioda_series(stream.get("country", "IR"), stream.get("datasource", "bgp"), start, end)
    raise ValueError(f"منبع ناشناخته: {src}")


# ---------------------------------------------------------------------------
# کش سری‌های تاریخی برای کاهش مصرف دقیقه‌های GitHub Actions و محدودیت نرخ درخواست
# ---------------------------------------------------------------------------

def fetch_with_cache(stream, start, end, fetcher=fetch_stream, cache_dir=None, refresh_days=7):
    """سری‌های تاریخی (yahoo, wikipedia, ioda) را در data/cache ذخیره می‌کند و در اجراهای بعدی
    فقط چند روز اخیر را دوباره می‌گیرد."""
    src = stream.get("source")
    if cache_dir is None or src not in CACHEABLE_SOURCES:
        return fetcher(stream, start, end)

    cdir = Path(cache_dir)
    cdir.mkdir(parents=True, exist_ok=True)
    cfile = cdir / f"{stream['name']}.csv"
    s_req = pd.Timestamp(start).normalize()
    e_req = pd.Timestamp(end).normalize()

    cached = None
    if cfile.exists():
        try:
            df_c = pd.read_csv(cfile, parse_dates=["date"])
            if not df_c.empty and "value" in df_c.columns:
                cached = df_c.set_index("date")["value"].astype(float).sort_index()
                cached = cached[~cached.index.duplicated(keep="last")]
        except Exception:  # noqa: BLE001
            cached = None

    if cached is not None and len(cached) > 0 and cached.index.min() <= s_req:
        fetch_from = max(s_req, cached.index.max() - pd.Timedelta(days=int(refresh_days)))
        if fetch_from <= e_req:
            fresh = fetcher(stream, fetch_from, e_req)
            fresh = fresh.copy()
            fresh.index = pd.DatetimeIndex(fresh.index).normalize()
            if fresh.dropna().empty:
                raise ValueError("empty refresh")
            # Preserve previously observed days when the upstream response is truncated.
            merged = pd.concat([cached[cached.index < fresh.index.min()], fresh])
            merged = merged[~merged.index.duplicated(keep="last")].sort_index()
        else:
            merged = cached
    else:
        merged = fetcher(stream, s_req, e_req)
        merged = merged.copy()
        merged.index = pd.DatetimeIndex(merged.index).normalize()
        merged = merged[~merged.index.duplicated(keep="last")].sort_index()

    if merged.dropna().empty:
        raise ValueError("empty observations")
    with tempfile.NamedTemporaryFile(dir=cdir, delete=False, mode="w", encoding="utf-8") as temp:
        merged.to_csv(temp, header=["value"], index_label="date")
    Path(temp.name).replace(cfile)
    return merged.loc[(merged.index >= s_req) & (merged.index <= e_req)]


# ---------------------------------------------------------------------------
# پیشنهاددهنده‌ی رویداد برای منابع غیرعددی (توصیه‌های سفر / CZIB / USNI)
# ---------------------------------------------------------------------------

_REGION_KEYWORDS = re.compile(
    r"\b(iran|israel|hormuz|persian gulf|iraq|lebanon|syria|yemen|red sea|middle east)\b",
    re.IGNORECASE,
)


def _load_existing_event_keys(paths):
    keys = set()
    for p in paths:
        fp = Path(p)
        if not fp.exists():
            continue
        try:
            with open(fp, newline="", encoding="utf-8") as f:
                lines = [ln for ln in f if not ln.lstrip().startswith("#")]
            for r in csv.DictReader(lines):
                d = str(r.get("date", "")).strip()
                n = str(r.get("note", "")).strip()
                if d and n:
                    keys.add((d, n))
        except Exception:  # noqa: BLE001
            continue
    return keys


def parse_rss_travel_items(xml_text, source_name="travel_advisory", default_category="travel_advisory"):
    """استخراج آیتم‌های مرتبط منطقه‌ای از خوراک RSS/Atom."""
    root = ET.fromstring(xml_text)
    rows = []
    for item in root.findall(".//item") + root.findall(".//{http://www.w3.org/2005/Atom}entry"):
        title = (item.findtext("title") or item.findtext("{http://www.w3.org/2005/Atom}title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if not link:
            link_el = item.find("{http://www.w3.org/2005/Atom}link")
            if link_el is not None:
                link = (link_el.attrib.get("href") or "").strip()
        pub = (
            item.findtext("pubDate")
            or item.findtext("{http://www.w3.org/2005/Atom}updated")
            or item.findtext("{http://www.w3.org/2005/Atom}published")
            or ""
        ).strip()
        if not title or not _REGION_KEYWORDS.search(title):
            continue
        try:
            dt_str = parsedate_to_datetime(pub).strftime("%Y-%m-%d") if pub else pd.Timestamp.utcnow().strftime("%Y-%m-%d")
        except Exception:  # noqa: BLE001
            dt_str = pub[:10] if len(pub) >= 10 else pd.Timestamp.utcnow().strftime("%Y-%m-%d")

        lvl = 2 if re.search(r"level\s*4|do not travel|evacuat|suspend", title, re.I) else 1
        clean_note = re.sub(r"[\r\n,]+", " ", title)[:180]
        rows.append({
            "date": dt_str,
            "category": default_category,
            "level": lvl,
            "note": clean_note,
            "source": source_name,
            "url": link,
        })
    return rows


def parse_usni_fleet_tracker(html_text, url=""):
    """پارسر سخت‌گیر گزارش USNI Fleet Tracker.
    اگر قالب صفحه به‌وضوح قابل خواندن نباشد، خطای مختصر می‌دهد و هیچ ردیفی برنمی‌گرداند."""
    if not html_text or "USNI News Fleet and Marine Tracker" not in html_text:
        raise ValueError("قالب گزارش USNI Fleet Tracker شناسایی نشد؛ ردیفی نوشته نشد.")
    ships = sorted(set(re.findall(r"\bUSS\s+[A-Z][A-Za-z0-9\s-]{2,30}\((?:CVN|DDG|LHD|LHA|CG)-\d+\)", html_text)))
    if not ships:
        raise ValueError("نام ناو با شناسه‌ی استاندارد در صفحه USNI یافت نشد؛ ردیفی نوشته نشد.")
    today_utc = pd.Timestamp.utcnow().strftime("%Y-%m-%d")
    note = re.sub(r"[\r\n,]+", " ", "گزارش ناوگان USNI: " + " / ".join(ships[:5]))[:180]
    return [{
        "date": today_utc,
        "category": "naval_deployment",
        "level": 1,
        "note": note,
        "source": "usni_fleet_tracker",
        "url": url,
    }]


def suggest_events_from_feeds(
    feed_specs,
    pending_path=None,
    events_path=None,
    get_fn=requests.get,
):
    """دریافت خوراک‌های غیرعددی و افزودن ردیف‌های پیشنهادی جدید به data/events_pending.csv."""
    base = Path(__file__).parent
    p_path = Path(pending_path) if pending_path else base / "data" / "events_pending.csv"
    e_path = Path(events_path) if events_path else base / "data" / "events.csv"
    existing = _load_existing_event_keys([p_path, e_path])

    added = []
    errors = []
    for spec in feed_specs or []:
        if not spec.get("enabled", False):
            continue
        url = (spec.get("url") or "").strip()
        kind = spec.get("kind", "rss")
        if not url:
            errors.append(f"{spec.get('name', kind)}: آدرس (url) تنظیم نشده است.")
            continue
        try:
            r = get_fn(url, headers=HEADERS, timeout=25)
            r.raise_for_status()
            if kind == "usni":
                candidates = parse_usni_fleet_tracker(r.text, url=url)
            else:
                candidates = parse_rss_travel_items(
                    r.text,
                    source_name=spec.get("name", kind),
                    default_category=spec.get("category", "travel_advisory"),
                )
            for row in candidates:
                key = (row["date"], row["note"])
                if key not in existing:
                    existing.add(key)
                    added.append(row)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{spec.get('name', kind)}: {exc}")

    if added:
        p_path.parent.mkdir(parents=True, exist_ok=True)
        is_new = not p_path.exists() or p_path.stat().st_size == 0
        with open(p_path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=PENDING_FIELDS)
            if is_new:
                w.writeheader()
            w.writerows(added)

    return added, errors
