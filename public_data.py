"""Public aggregates for context only. These values never enter the scoring matrix."""

import csv
import io
import json
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from xml.etree import ElementTree

import requests

HEADERS = {
    "User-Agent": "TensionPulse/1.0 (https://github.com/amirparsamobile87-design/tension-pulse)"
}
PORTWATCH = "https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/Daily_Chokepoints_Data/FeatureServer/0/query"
OONI = "https://api.ooni.io/api/v1/aggregation"
RIPE = "https://stat.ripe.net/data/country-routing-stats/data.json"
BBC = "https://feeds.bbci.co.uk/news/world/middle_east/rss.xml"
EURO = (
    "https://www.eurocontrol.int/performance/data/download/csv/airport_traffic_{}.csv"
)
POOL = ThreadPoolExecutor(max_workers=5)


def count(value):
    if isinstance(value, bool) or not str(value).isdigit():
        raise ValueError("invalid count")
    return int(value)


def latest(pairs, today):
    eligible = [(day, n) for day, n in pairs if day < today and n is not None]
    day, value = max(eligible, key=lambda x: x[0])
    return day, count(value)


def portwatch(get, today):
    # PortWatch publishes an ID and a name. Validate both to avoid mixing straits.
    for attempt in range(2):
        try:
            rows = get(
                PORTWATCH,
                where="portid='chokepoint6'",
                outFields="date,portname,n_total,portid",
                orderByFields="date DESC",
                resultRecordCount=5,
                f="json",
            ).json()["features"]
            return latest(
                (
                    (date.fromisoformat(r["date"]), r["n_total"])
                    for r in (item["attributes"] for item in rows)
                    if r["portname"] == "Strait of Hormuz"
                    and r["portid"] == "chokepoint6"
                ),
                today,
            )
        except (
            requests.Timeout,
            requests.ConnectionError,
            ValueError,
            KeyError,
            requests.HTTPError,
        ) as exc:
            if attempt or (
                isinstance(exc, requests.HTTPError) and exc.response.status_code < 500
            ):
                raise
            time.sleep(2)


def ooni(get, today):
    rows = get(
        OONI,
        probe_cc="IR",
        test_name="web_connectivity",
        axis_x="measurement_start_day",
        since=str(today - timedelta(days=10)),
        until=str(today),
    ).json()["result"]
    return latest(
        (
            (date.fromisoformat(r["measurement_start_day"]), r["measurement_count"])
            for r in rows
        ),
        today,
    )


def ripe(get, today):
    rows = get(
        RIPE,
        resource="IR",
        starttime=str(today - timedelta(days=14)),
        endtime=str(today),
        resolution="1d",
    ).json()["data"]["stats"]
    return latest(
        (
            (date.fromisoformat(r["stats_date"][:10]), r["v4_prefixes_ris"])
            for r in rows
            if r.get("v4_prefixes_ris", -1) >= 0
        ),
        today,
    )


def bbc(get, today):
    root = ElementTree.fromstring(get(BBC).content)
    stories = {}
    for item in root.findall("channel/item"):
        key = item.findtext("guid") or item.findtext("link")
        if key and item.findtext("pubDate"):
            day = (
                parsedate_to_datetime(item.findtext("pubDate"))
                .astimezone(timezone.utc)
                .date()
            )
            stories.setdefault(day, set()).add(key)
    return latest(((d, len(items)) for d, items in stories.items()), today)


def aviation(get, today):
    for year in (today.year, today.year - 1):
        try:
            response = get(EURO.format(year))
        except requests.HTTPError as error:
            if error.response.status_code == 404:
                continue
            raise
        reader = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
        totals = {}
        for row in reader:
            if row["STATE_NAME"] not in ("Türkiye", "Turkey"):
                continue
            day = date.fromisoformat(row["FLT_DATE"])
            if day < today:
                totals[day] = totals.get(day, 0) + count(row["FLT_TOT_1"])
        if totals:
            return latest(totals.items(), today)
    raise ValueError("no published data")


SOURCES = {
    "portwatch": ("PortWatch · عبور کشتی‌های تجاری از هرمز", portwatch),
    "ooni": ("OONI · تعداد آزمون‌های دسترسی وب در ایران", ooni),
    "ripe": ("RIPEstat · تعداد پیشوندهای IPv4 مشاهده‌شده برای ایران", ripe),
    "bbc": ("BBC · خبرهای خاورمیانه در نمونه‌ی RSS", bbc),
    "eurocontrol": (
        "EUROCONTROL · مجموع نشست و برخاست فرودگاه‌های گزارش‌دهنده در ترکیه",
        aviation,
    ),
}


def request(url, **params):
    response = requests.get(
        url,
        params=params,
        headers=HEADERS,
        timeout=(8, 24) if url == PORTWATCH else (4, 10),
    )
    response.raise_for_status()
    return response


def read_one(key, today, folder, get=request):
    label, parser = SOURCES[key]
    path = folder / (key + ".json")
    old = None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        day = date.fromisoformat(record["day"])
        if day < today:
            old = (day, count(record["value"]))
            if record["checked"] == str(today) and (
                day == today - timedelta(days=1) or key == "eurocontrol"
            ):
                return dict(
                    label=label,
                    day=str(day),
                    value=old[1],
                    lag=(today - day).days,
                    state="cached",
                )
    except (OSError, ValueError, TypeError, KeyError):
        pass
    try:
        day, value = parser(get, today)
        if old and day < old[0]:
            raise ValueError("older response")
    except (
        requests.RequestException,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        ElementTree.ParseError,
        OverflowError,
        csv.Error,
    ):
        if not old:
            return dict(label=label, state="missing", day=None, value=None, lag=None)
        day, value = old
        return dict(
            label=label,
            state="previous",
            day=str(day),
            value=value,
            lag=(today - day).days,
        )
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as f:
            json.dump(dict(day=str(day), value=value, checked=str(today)), f)
        Path(f.name).replace(path)
    except OSError:
        pass
    return dict(
        label=label, state="fresh", day=str(day), value=value, lag=(today - day).days
    )


def start(today, cache):
    return {
        key: POOL.submit(read_one, key, today, cache / "context-v1") for key in SOURCES
    }


def finish(jobs):
    if not jobs:
        return []
    ready, _ = wait(jobs.values(), timeout=2)
    result = []
    for key, job in jobs.items():
        if job in ready and not job.exception():
            result.append(job.result())
        else:
            result.append(
                dict(
                    label=SOURCES[key][0],
                    state="missing",
                    day=None,
                    value=None,
                    lag=None,
                )
            )
    return result


def display(row):
    if row["value"] is None:
        return row["label"] + " — نامشخص"
    suffix = {
        "cached": " · ذخیره‌شده",
        "previous": " · دریافت ناموفق، آخرین مشاهده",
    }.get(row["state"], "")
    return f"{row['label']} — {row['value']:,} · {row['day']} · {row['lag']} روز قبل{suffix}"
