"""کاوش منابع داده‌ی جدید پیش از نوشتن collector (مرحله ۳ — بخش ۱ / v11-1).

اجرا روی کامپیوتر کاربر (با اینترنت):
    python scripts/probe_sources.py
    python scripts/probe_sources.py --fa-article "تنگه_هرمز" --he-article "איראן"

تست آفلاین بدون اینترنت:
    python scripts/probe_sources.py --selftest

این اسکریپت هیچ فایلی خارج از output/ نمی‌نویسد و تغییری در config.json نمی‌دهد.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pandas as pd
import requests

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import collectors  # noqa: E402

YAHOO_SYMBOLS = ["^OVX", "FRO", "STNG", "DHT", "ELAL.TA", "^GSPC", "CL=F"]
WARSHIP_PATTERNS = re.compile(r"\b(USS|CVN-\d+|DDG-\d+|LHD-\d+|CSG|Carrier Strike Group)\b", re.IGNORECASE)


def _short_err(exc: Exception) -> str:
    msg = str(exc).strip().replace("\n", " ")
    return msg[:180] if msg else type(exc).__name__


def _find_gdelt_query(cfg: dict[str, Any]) -> str:
    for st in cfg.get("streams") or []:
        if st.get("name") == "gdelt_iran_israel_vol" and st.get("query"):
            return str(st["query"])
    for st in cfg.get("streams") or []:
        if st.get("source") == "gdelt" and st.get("query"):
            return str(st["query"])
    raise ValueError("پرسش gdelt_iran_israel_vol در config.json پیدا نشد")


def _parse_gdelt_daily(payload: dict[str, Any]) -> pd.Series:
    timeline = payload.get("timeline") or []
    if not timeline or not timeline[0].get("data"):
        raise ValueError("پاسخ GDELT فاقد داده (timeline[0].data خالی است)")
    df = pd.DataFrame(timeline[0]["data"])
    idx = pd.to_datetime(df["date"], format="%Y%m%dT%H%M%SZ")
    s = pd.Series(df["value"].astype(float).values, index=idx)
    return s.resample("D").mean().dropna()


def probe_gdelt(query: str, today: pd.Timestamp, retries: int = 1, sleep_fn=time.sleep) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []

    # ۱الف) timespan=24m
    try:
        j1 = collectors._get_json(
            collectors.GDELT_API,
            params={"query": query, "mode": "timelinevol", "format": "json", "timespan": "24m"},
            retries=retries,
            pause=1,
        )
        s1 = _parse_gdelt_daily(j1)
        if s1.empty:
            raise ValueError("سری روزانه خالی است")
        detail = f"{len(s1)} نقطه‌ی روزانه | از {s1.index.min():%Y-%m-%d} تا {s1.index.max():%Y-%m-%d}"
        results.append({"name": "gdelt_timespan_24m", "status": "OK", "detail": detail})
    except Exception as exc:  # noqa: BLE001
        results.append({"name": "gdelt_timespan_24m", "status": "FAIL", "detail": _short_err(exc)})

    # رعایت وقفه‌ی ۶ ثانیه‌ای بین دو درخواست GDELT
    sleep_fn(6)

    # ۱ب) startdatetime=20250101000000 تا امروز
    end_dt_str = f"{today:%Y%m%d}235959"
    try:
        j2 = collectors._get_json(
            collectors.GDELT_API,
            params={
                "query": query,
                "mode": "timelinevol",
                "format": "json",
                "startdatetime": "20250101000000",
                "enddatetime": end_dt_str,
            },
            retries=retries,
            pause=1,
        )
        s2 = _parse_gdelt_daily(j2)
        if s2.empty:
            raise ValueError("سری روزانه خالی است")
        detail = f"{len(s2)} نقطه‌ی روزانه | از {s2.index.min():%Y-%m-%d} تا {s2.index.max():%Y-%m-%d}"
        results.append({"name": "gdelt_startdatetime_20250101", "status": "OK", "detail": detail})
    except Exception as exc:  # noqa: BLE001
        results.append({"name": "gdelt_startdatetime_20250101", "status": "FAIL", "detail": _short_err(exc)})

    return results


def probe_wikipedia(
    project: str,
    article: str | None,
    start: pd.Timestamp,
    end: pd.Timestamp,
    retries: int = 1,
) -> dict[str, str]:
    label = f"wikipedia_{project}"
    if not article or not str(article).strip():
        return {
            "name": label,
            "status": "SKIP",
            "detail": "TODO (اسم مقاله از حافظه حدس زده نشد؛ با پارامتر CLI بده)",
        }
    art = str(article).strip()
    url = (
        "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/"
        f"{project}/all-access/user/{quote(art, safe='')}/daily/{start:%Y%m%d}/{end:%Y%m%d}"
    )
    try:
        j = collectors._get_json(url, retries=retries, pause=1)
        items = j.get("items") or []
        if not items:
            raise ValueError("فهرست items خالی است")
        idx = pd.to_datetime([i["timestamp"] for i in items], format="%Y%m%d%H")
        s = pd.Series([float(i["views"]) for i in items], index=idx).dropna()
        detail = f"مقاله={art} | {len(s)} روز | از {s.index.min():%Y-%m-%d} تا {s.index.max():%Y-%m-%d}"
        return {"name": label, "status": "OK", "detail": detail}
    except Exception as exc:  # noqa: BLE001
        return {"name": label, "status": "FAIL", "detail": f"مقاله={art} | {_short_err(exc)}"}


def probe_yahoo(symbols: list[str], start: pd.Timestamp, end: pd.Timestamp, retries: int = 1) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    for sym in symbols:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym, safe='')}"
        params = {
            "period1": int(start.timestamp()),
            "period2": int((end + pd.Timedelta(days=1)).timestamp()),
            "interval": "1d",
        }
        try:
            j = collectors._get_json(url, params=params, retries=retries, pause=1)
            res_list = (j.get("chart") or {}).get("result") or []
            if not res_list:
                err = (j.get("chart") or {}).get("error")
                raise ValueError(f"result خالی است ({err})")
            res = res_list[0]
            ts = res.get("timestamp") or []
            close = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
            idx = pd.to_datetime(ts, unit="s").normalize()
            s = pd.Series(close, index=idx, dtype="float64").dropna()
            s = s[~s.index.duplicated(keep="last")].sort_index()
            if s.empty:
                raise ValueError("داده‌ی قیمت معتبر (non-null) برنگشت")
            detail = f"آخرین تاریخ: {s.index.max():%Y-%m-%d} | تعداد روز معاملاتی در ۲ سال اخیر: {len(s)}"
            results.append({"name": f"yahoo_{sym}", "status": "OK", "detail": detail})
        except Exception as exc:  # noqa: BLE001
            results.append({"name": f"yahoo_{sym}", "status": "FAIL", "detail": _short_err(exc)})
    return results


def probe_prediction_markets() -> list[dict[str, str]]:
    # طبق قانون ۳: آدرس‌های API عمومی پولی‌مارکت و کالشی بدون مستندات رسمی تأییدشده حدس زده نمی‌شوند.
    return [
        {
            "name": "prediction_market_polymarket",
            "status": "SKIP",
            "detail": "TODO (آدرس عمومی API پولی‌مارکت از مستندات رسمی تأیید نشده است؛ حدس زده نشد)",
        },
        {
            "name": "prediction_market_kalshi",
            "status": "SKIP",
            "detail": "TODO (آدرس عمومی API کالشی از مستندات رسمی تأیید نشده است؛ حدس زده نشد)",
        },
    ]


def probe_http_page(
    name: str,
    url: str | None,
    todo_reason: str,
    check_warships: bool = False,
    get_fn=requests.get,
) -> dict[str, str]:
    if not url or not str(url).strip():
        return {"name": name, "status": "SKIP", "detail": f"TODO ({todo_reason})"}
    try:
        r = get_fn(str(url).strip(), headers=collectors.HEADERS, timeout=20)
        r.raise_for_status()
        ctype = r.headers.get("Content-Type", "unknown").split(";")[0].strip()
        text = r.text or ""
        n_items = len(re.findall(r"<item\b|<entry\b", text, flags=re.IGNORECASE))
        extra = f" | تعداد آیتم XML: {n_items}" if n_items > 0 else f" | طول صفحه: {len(text)} کاراکتر"
        if check_warships:
            hits = sorted({m.group(0).upper() for m in WARSHIP_PATTERNS.finditer(text)})
            has_ships = "بله (" + ", ".join(hits[:5]) + ")" if hits else "خیر"
            extra += f" | شامل نام ناوها: {has_ships}"
        return {
            "name": name,
            "status": "OK",
            "detail": f"HTTP {r.status_code} | نوع محتوا: {ctype}{extra}",
        }
    except Exception as exc:  # noqa: BLE001
        return {"name": name, "status": "FAIL", "detail": _short_err(exc)}


# ----------------------------------------------------------------------------- free sources (feature/free-sources)
# (name, url, credential env vars or (), group, ToS / rate-limit note). Credentials are read from env only and are
# never printed. A source whose credential is missing is still probed anonymously: 400/401/403 with a
# "missing auth" style answer counts as reachable-but-needs-credentials and is reported as SKIP.
FREE_SOURCE_PROBES: list[tuple[str, str, tuple[str, ...], str, str]] = [
    ("ioda_v2", "https://api.ioda.inetintel.cc.gatech.edu/v2/datasources", (), "internet",
     "public research API, no key; be polite (1 req/s)"),
    ("cloudflare_radar", "https://api.cloudflare.com/client/v4/radar/annotations/outages?location=IR&limit=5&format=json",
     ("CLOUDFLARE_API_TOKEN",), "internet", "free token (Radar:Read); CC BY-NC 4.0 data licence"),
    ("nga_navarea_ix", "https://msi.nga.mil/api/publications/broadcast-warn?output=json&status=A&navArea=9", (),
     "maritime", "US Gov public domain"),
    ("ukmto", "https://www.ukmto.org/indian-ocean/recent-incidents", (), "maritime",
     "public page; bot protection observed (403)"),
    ("marad_msci", "https://www.maritime.dot.gov/msci-advisories", (), "maritime", "US Gov public domain"),
    ("faa_notam", "https://external-api.faa.gov/notamapi/v1/notams?icaoLocation=OIIX&pageSize=5",
     ("FAA_NOTAM_CLIENT_ID", "FAA_NOTAM_CLIENT_SECRET"), "aviation", "free FAA API key; NOTAM history ~ current only"),
    ("us_state_travel_rss", "https://travel.state.gov/_res/rss/TAsTWs.xml", (), "diplomatic", "US Gov public domain"),
    ("uk_fcdo_content_api", "https://www.gov.uk/api/content/foreign-travel-advice/iran", (), "diplomatic",
     "Open Government Licence; GOV.UK API rate limit 10 req/s"),
    ("wayback_cdx", "https://web.archive.org/cdx/search/cdx?url=travel.state.gov/_res/rss/TAsTWs.xml&limit=3&output=json",
     (), "diplomatic", "Internet Archive CDX; keep low rate"),
    ("yahoo_ils", "https://query1.finance.yahoo.com/v8/finance/chart/ILS%3DX?range=5d&interval=1d", (), "market",
     "unofficial endpoint; personal/research use"),
    ("yahoo_brent_front", "https://query1.finance.yahoo.com/v8/finance/chart/BZ%3DF?range=5d&interval=1d", (), "market",
     "unofficial endpoint; dated contracts BZ<M><YY>.NYM partially available"),
    ("tgju_usd", "https://api.tgju.org/v1/market/indicator/summary-table-data/price_dollar_rl", (), "market",
     "robots.txt allows; history since 2011"),
    ("tgju_coin", "https://api.tgju.org/v1/market/indicator/summary-table-data/sekeb", (), "market",
     "robots.txt allows; history since 2013"),
    ("opensky", "https://opensky-network.org/api/flights/arrival?airport=OIIE&begin=1700000000&end=1700086400",
     ("OPENSKY_USER", "OPENSKY_PASS"), "aviation", "free account; non-commercial research terms"),
    ("telegram_preview", "https://t.me/s/bbcpersian", (), "media", "public web preview; low rate, few pages"),
    ("google_trends", "https://trends.google.com/trends/", (), "media",
     "no official API; pytrends unofficial; opt-in GOOGLE_TRENDS_ENABLED"),
    ("dod_rss", "https://www.defense.gov/DesktopModules/ArticleCS/RSS.ashx?max=10&ContentType=1&Site=945", (),
     "diplomatic", "US Gov public domain"),
    ("centcom_rss", "https://www.centcom.mil/MEDIA/RSS/", (), "diplomatic", "US Gov public domain"),
    ("embassy_il_alerts", "https://il.usembassy.gov/category/alert/feed/", (), "diplomatic", "US Gov public domain"),
    ("acled_api", "https://acleddata.com/api/acled/read?limit=1", ("ACLED_KEY", "ACLED_EMAIL"), "eval-only",
     "free researcher account; ACLED EULA (no redistribution of raw data)"),
    ("polymarket_gamma", "https://gamma-api.polymarket.com/public-search?q=iran&limit_per_type=1", (), "eval-only",
     "public read API"),
    ("adsb_lol_history", "https://api.github.com/repos/adsblol/globe_history_2025/releases?per_page=1", (),
     "military_logistics", "ODbL; daily readsb archives (multi-GB) on GitHub releases"),
]


_REQUESTS_GET_AT_IMPORT = requests.get


def probe_free_sources(get_fn=None) -> list[dict[str, str]]:
    import os

    # resolve at call time so that patch.object(requests, "get", ...) in selftest/tests is honoured
    if get_fn is None or get_fn is _REQUESTS_GET_AT_IMPORT:
        get_fn = requests.get
    rows: list[dict[str, str]] = []
    for name, url, creds, group, tos in FREE_SOURCE_PROBES:
        have_creds = bool(creds) and all(os.environ.get(c, "").strip() for c in creds)
        label = f"free_{name}"
        try:
            r = get_fn(url, headers={"User-Agent": "Mozilla/5.0 (tension-index probe)"}, timeout=20)
            code = int(getattr(r, "status_code", 0) or 0)
        except Exception as exc:  # noqa: BLE001
            rows.append({"name": label, "status": "FAIL", "detail": f"[{group}] {_short_err(exc)} | ToS: {tos}"})
            continue
        if 200 <= code < 300:
            ctype = (getattr(r, "headers", {}) or {}).get("Content-Type", "?").split(";")[0]
            rows.append({"name": label, "status": "OK", "detail": f"[{group}] HTTP {code} {ctype} | ToS: {tos}"})
        elif creds and not have_creds and code in (400, 401, 403):
            rows.append({"name": label, "status": "SKIP",
                         "detail": f"[{group}] skipped: no credentials ({', '.join(creds)}); endpoint answered HTTP {code} "
                                   f"(reachable, auth required) | ToS: {tos}"})
        else:
            rows.append({"name": label, "status": "FAIL", "detail": f"[{group}] HTTP {code} | ToS: {tos}"})
    return rows


def run_probe(
    cfg_path: Path | None = None,
    out_path: Path | None = None,
    fa_article: str | None = None,
    he_article: str | None = None,
    us_travel_url: str | None = None,
    easa_czib_url: str | None = None,
    usni_url: str | None = None,
    today: pd.Timestamp | None = None,
    retries: int = 1,
    sleep_fn=time.sleep,
    get_fn=requests.get,
    include_free: bool = True,
) -> tuple[list[dict[str, str]], Path]:
    cfg_file = Path(cfg_path) if cfg_path else BASE / "config.json"
    cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
    now_day = pd.Timestamp(today).normalize() if today is not None else pd.Timestamp.today().normalize()

    rows: list[dict[str, str]] = []

    # ۱) GDELT تاریخچه
    try:
        q = _find_gdelt_query(cfg)
        rows.extend(probe_gdelt(q, now_day, retries=retries, sleep_fn=sleep_fn))
    except Exception as exc:  # noqa: BLE001
        rows.append({"name": "gdelt_history", "status": "FAIL", "detail": _short_err(exc)})

    # ۲) ویکی‌پدیای فارسی و عبری
    wiki_start = now_day - pd.Timedelta(days=60)
    rows.append(probe_wikipedia("fa.wikipedia", fa_article, wiki_start, now_day, retries=retries))
    rows.append(probe_wikipedia("he.wikipedia", he_article, wiki_start, now_day, retries=retries))

    # ۳) نمادهای Yahoo (۲ سال اخیر)
    yahoo_start = now_day - pd.Timedelta(days=730)
    rows.extend(probe_yahoo(YAHOO_SYMBOLS, yahoo_start, now_day, retries=retries))

    # ۴) بازار پیش‌بینی
    rows.extend(probe_prediction_markets())

    # ۵) توصیه‌های سفر وزارت خارجه‌ی آمریکا و صفحه‌ی CZIB آژانس ایمنی هوایی اروپا (EASA)
    rows.append(
        probe_http_page(
            "us_state_travel_advisories",
            us_travel_url,
            "آدرس رسمی خوراک توصیه‌های سفر وزارت خارجه‌ی آمریکا تأیید نشده است؛ در صورت داشتن با --us-travel-url بده",
            get_fn=get_fn,
        )
    )
    rows.append(
        probe_http_page(
            "easa_czib",
            easa_czib_url,
            "آدرس رسمی صفحه‌ی CZIB آژانس ایمنی هوایی اروپا (EASA) تأیید نشده است؛ با --easa-czib-url بده",
            get_fn=get_fn,
        )
    )

    # ۶) USNI Fleet Tracker
    rows.append(
        probe_http_page(
            "usni_fleet_tracker",
            usni_url,
            "آدرس عمومی گزارش هفتگی USNI Fleet Tracker از منبع رسمی تأیید نشده است؛ با --usni-url بده",
            check_warships=True,
            get_fn=get_fn,
        )
    )

    # ۷) free sources (internet, maritime, aviation, diplomatic, market, media, eval-only, military_logistics)
    if include_free:
        rows.extend(probe_free_sources(get_fn=get_fn))

    for r in rows:
        print(f"[{r['status']}] {r['name']}: {r['detail']}")

    report_file = Path(out_path) if out_path else BASE / "output" / "probe_report.md"
    if report_file.parent.name != "output" and out_path is None:
        raise ValueError("مسیر خروجی باید داخل پوشه‌ی output/ باشد.")
    report_file.parent.mkdir(parents=True, exist_ok=True)

    md_lines = [
        f"# گزارش کاوش منابع جدید (`probe_sources.py`) — {now_day:%Y-%m-%d}",
        "",
        "این گزارش به‌صورت خودکار روی سیستم کاربر اجرا شده و مبنای انتخاب منابع در بخش ۳ب است.",
        "",
        "| منبع / آزمون | وضعیت | جزئیات |",
        "|---|---|---|",
    ]
    for r in rows:
        detail_esc = r["detail"].replace("|", "/")
        md_lines.append(f"| `{r['name']}` | **{r['status']}** | {detail_esc} |")
    md_lines.append("")

    report_file.write_text("\n".join(md_lines), encoding="utf-8")
    return rows, report_file


def selftest() -> None:
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as tmp:
        out_md = Path(tmp) / "output" / "probe_report.md"

        # ۱) شبیه‌سازی قطع کامل اینترنت: هیچ کرشی رخ نمی‌دهد و شبکه‌ها FAIL و TODOها SKIP می‌شوند
        with patch.object(collectors, "_get_json", side_effect=ConnectionError("offline")), \
             patch.object(requests, "get", side_effect=ConnectionError("offline")):
            rows_off, rp = run_probe(
                out_path=out_md,
                fa_article="تنگه_هرمز",
                usni_url="https://example.invalid/usni",
                today=pd.Timestamp("2026-11-17"),
                retries=1,
                sleep_fn=lambda _: None,
            )
        assert rp.exists(), "probe_report.md ساخته نشد"
        by_name = {r["name"]: r for r in rows_off}
        assert by_name["gdelt_timespan_24m"]["status"] == "FAIL"
        assert by_name["gdelt_startdatetime_20250101"]["status"] == "FAIL"
        assert by_name["wikipedia_fa.wikipedia"]["status"] == "FAIL"
        assert by_name["wikipedia_he.wikipedia"]["status"] == "SKIP" and "TODO" in by_name["wikipedia_he.wikipedia"]["detail"]
        assert by_name["yahoo_^OVX"]["status"] == "FAIL"
        assert by_name["prediction_market_polymarket"]["status"] == "SKIP" and "TODO" in by_name["prediction_market_polymarket"]["detail"]
        assert by_name["usni_fleet_tracker"]["status"] == "FAIL"
        assert by_name["free_ioda_v2"]["status"] == "FAIL"
        assert all(f"free_{n}" in by_name for n, *_ in FREE_SOURCE_PROBES)

        # ۲) شبیه‌سازی پاسخ‌های سالم (mock) برای بررسی فرمت گزارش
        def fake_json(url, params=None, retries=1, pause=1):
            if "gdeltproject.org" in url:
                return {
                    "timeline": [
                        {
                            "data": [
                                {"date": "20250101T000000Z", "value": 1.1},
                                {"date": "20250615T000000Z", "value": 3.4},
                            ]
                        }
                    ]
                }
            if "wikimedia.org" in url:
                return {
                    "items": [
                        {"timestamp": "2026100100", "views": 500},
                        {"timestamp": "2026100200", "views": 700},
                    ]
                }
            if "finance.yahoo.com" in url:
                return {
                    "chart": {
                        "result": [
                            {
                                "timestamp": [1735689600, 1767225600],
                                "indicators": {"quote": [{"close": [20.5, 22.1]}]},
                            }
                        ]
                    }
                }
            raise AssertionError(f"URL غیرمنتظره: {url}")

        class FakeResp:
            status_code = 200
            headers = {"Content-Type": "text/html; charset=utf-8"}
            text = "<html><body>USS Abraham Lincoln (CVN-72) operating in area.</body></html>"

            def raise_for_status(self):
                return None

        with patch.object(collectors, "_get_json", side_effect=fake_json):
            rows_ok, rp2 = run_probe(
                out_path=out_md,
                fa_article="تنگه_هرمز",
                he_article="איראן",
                usni_url="https://example.test/fleet",
                today=pd.Timestamp("2026-11-17"),
                retries=1,
                sleep_fn=lambda _: None,
                get_fn=lambda *a, **kw: FakeResp(),
            )
        by_ok = {r["name"]: r for r in rows_ok}
        assert by_ok["gdelt_timespan_24m"]["status"] == "OK" and "2 نقطه‌ی روزانه" in by_ok["gdelt_timespan_24m"]["detail"]
        assert by_ok["wikipedia_fa.wikipedia"]["status"] == "OK"
        assert by_ok["wikipedia_he.wikipedia"]["status"] == "OK"
        assert by_ok["yahoo_^OVX"]["status"] == "OK" and "تعداد روز معاملاتی در ۲ سال اخیر: 2" in by_ok["yahoo_^OVX"]["detail"]
        assert by_ok["usni_fleet_tracker"]["status"] == "OK" and "بله" in by_ok["usni_fleet_tracker"]["detail"]
        assert by_ok["free_tgju_usd"]["status"] == "OK"
        md_text = rp2.read_text(encoding="utf-8")
        assert "# گزارش کاوش منابع جدید" in md_text and "| `yahoo_^OVX` | **OK** |" in md_text

    print("OK: probe_sources selftest passed.")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="کاوش منابع جدید برای نسخه‌ی v11")
    ap.add_argument("--config", default=None, help="مسیر config.json")
    ap.add_argument("--out", default=None, help="مسیر فایل گزارش خروجی (پیش‌فرض: output/probe_report.md)")
    ap.add_argument("--fa-article", default=None, help="نام مقاله‌ی ویکی‌پدیای فارسی (مثلاً تنگه_هرمز)")
    ap.add_argument("--he-article", default=None, help="نام مقاله‌ی ویکی‌پدیای عبری")
    ap.add_argument("--us-travel-url", default=None, help="آدرس رسمی خوراک توصیه‌های سفر وزارت خارجه‌ی آمریکا")
    ap.add_argument("--easa-czib-url", default=None, help="آدرس رسمی صفحه‌ی CZIB آژانس ایمنی هوایی اروپا")
    ap.add_argument("--usni-url", default=None, help="آدرس عمومی گزارش هفتگی USNI Fleet Tracker")
    ap.add_argument("--retries", type=int, default=1, help="تعداد تلاش مجدد برای هر درخواست شبکه")
    ap.add_argument("--selftest", action="store_true", help="اجرای تست آفلاین با mock")
    ap.add_argument("--free-only", action="store_true", help="probe only the new free sources (no GDELT/wiki/yahoo)")
    args = ap.parse_args()

    if args.selftest:
        selftest()
        return 0
    if args.free_only:
        for r in probe_free_sources():
            print(f"[{r['status']}] {r['name']}: {r['detail']}")
        return 0

    _, out_file = run_probe(
        cfg_path=Path(args.config) if args.config else None,
        out_path=Path(args.out) if args.out else None,
        fa_article=args.fa_article,
        he_article=args.he_article,
        us_travel_url=args.us_travel_url,
        easa_czib_url=args.easa_czib_url,
        usni_url=args.usni_url,
        retries=args.retries,
    )
    print(f"\nگزارش کاوش ذخیره شد: {out_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
