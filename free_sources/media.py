"""Media group: public Telegram channel previews (t.me/s/<channel>) and Google Trends (opt-in).

Telegram: the public preview page is the same HTML any browser gets without login; we read at most
`max_pages_per_channel` pages per run (20 posts/page, `?before=<id>` pagination) with a pause between
requests. If the previous UTC day is not fully covered within the page budget the channel is marked
incomplete and the language signal becomes unknown (never an undercount presented as "calm").
History: older posts are reachable through `?before=` pagination, but a backfill was NOT run/verified
-> has_history=false for now.

Google Trends: no official API; pytrends is an unofficial client and Google rate-limits aggressively, so
it is OFF unless GOOGLE_TRENDS_ENABLED=true. Trends values are 0-100 re-scaled per request, so levels are
not comparable across requests -> explanatory only.
"""
from __future__ import annotations

import html as htmlmod
import json
import re
import time
from pathlib import Path

import pandas as pd

from free_sources.common import (BASE, SignalResult, feature_enabled, http_get, log, skipped, today_utc,
                                 unknown)

TELEGRAM_CONFIG = BASE / "config" / "telegram_channels.json"
TG_URL = "https://t.me/s/{channel}"
TG_SIGNALS = {"fa": "telegram_keyword_posts_fa", "he": "telegram_keyword_posts_he"}

GTRENDS_SIGNAL = "google_trends_conflict_ir"
GTRENDS_KEYWORDS = ["جنگ", "حمله اسرائیل"]
GTRENDS_GEO = "IR"

_POST_RE = re.compile(r'data-post="([^"/]+)/(\d+)"')
_TIME_RE = re.compile(r'<time[^>]*datetime="([^"]+)"')
_TEXT_RE = re.compile(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def load_telegram_config(path: Path | None = None) -> dict:
    with open(path or TELEGRAM_CONFIG, encoding="utf-8") as f:
        return json.load(f)


def parse_telegram_page(page_html: str) -> list[dict]:
    """[{id, channel, time (UTC Timestamp|None), text}] in page order (oldest first)."""
    posts = []
    starts = [m for m in _POST_RE.finditer(page_html)]
    for i, m in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(page_html)
        chunk = page_html[m.start():end]
        tm = _TIME_RE.search(chunk)
        ts = None
        if tm:
            try:
                ts = pd.Timestamp(tm.group(1)).tz_convert("UTC")
            except (ValueError, TypeError):
                ts = None
        txt = _TEXT_RE.search(chunk)
        text = ""
        if txt:
            text = htmlmod.unescape(_TAG_RE.sub(" ", txt.group(1).replace("<br/>", "\n").replace("<br>", "\n")))
        posts.append({"channel": m.group(1), "id": int(m.group(2)), "time": ts, "text": " ".join(text.split())})
    return posts


def matches_keywords(text: str, keywords: list[str]) -> bool:
    return any(k and k in text for k in keywords)


def count_channel_day(channel: str, day: str, keywords: list[str], max_pages: int = 15,
                      pause: float = 2.0) -> tuple[int | None, str]:
    """Keyword posts of `channel` on UTC `day`. (None, reason) if the day could not be fully covered."""
    start = pd.Timestamp(day, tz="UTC")
    end = start + pd.Timedelta(days=1)
    before = None
    seen: set[int] = set()
    count = 0
    for page in range(max_pages):
        params = {"before": before} if before else None
        r = http_get("telegram", TG_URL.format(channel=channel), params=params, headers={"User-Agent": "Mozilla/5.0"})
        posts = parse_telegram_page(r.text)
        if not posts:
            return (None, "no posts parsed (layout change or private channel)") if page == 0 else (count, "end")
        for p in posts:
            if p["id"] in seen or p["time"] is None:
                continue
            seen.add(p["id"])
            if start <= p["time"] < end and matches_keywords(p["text"], keywords):
                count += 1
        oldest = min((p for p in posts if p["time"] is not None), key=lambda p: p["id"], default=None)
        if oldest is None:
            return None, "no timestamps"
        if oldest["time"] < start:
            return count, f"{page + 1} pages"
        before = oldest["id"]
        time.sleep(pause)
    return None, f"incomplete: day not covered within {max_pages} pages"


def collect_telegram(day: str | None = None, config_path: Path | None = None) -> list[SignalResult]:
    cfg = load_telegram_config(config_path)
    day = day or (pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    out = []
    for lang, sig in TG_SIGNALS.items():
        total, notes, failed = 0, [], False
        for ch in cfg.get("channels", {}).get(lang, []):
            try:
                n, why = count_channel_day(ch, day, cfg["keywords"][lang], cfg.get("max_pages_per_channel", 15),
                                           cfg.get("pause_seconds", 2.0))
            except Exception as exc:  # noqa: BLE001
                n, why = None, str(exc)[:120]
            notes.append(f"{ch}={n}")
            if n is None:
                failed = True
                log.warning("telegram %s: %s", ch, why)
            else:
                total += n
        out.append(SignalResult(sig, day, None if failed else total, detail=" ".join(notes)))
    return out


def collect_google_trends() -> list[SignalResult]:
    if not feature_enabled("GOOGLE_TRENDS_ENABLED"):
        return skipped([GTRENDS_SIGNAL], "skipped: GOOGLE_TRENDS_ENABLED is not true")
    try:
        from pytrends.request import TrendReq  # optional dependency
    except ImportError:
        return skipped([GTRENDS_SIGNAL], "skipped: pytrends not installed")
    try:
        tr = TrendReq(hl="fa", tz=210, timeout=(10, 30), retries=1, backoff_factor=2)
        tr.build_payload(GTRENDS_KEYWORDS, timeframe="today 3-m", geo=GTRENDS_GEO)
        df = tr.interest_over_time()
    except Exception as exc:  # noqa: BLE001 — 429s are common
        return [unknown(GTRENDS_SIGNAL, detail=str(exc)[:200])]
    return parse_trends_frame(df)


def parse_trends_frame(df: pd.DataFrame) -> list[SignalResult]:
    if df is None or df.empty:
        return [unknown(GTRENDS_SIGNAL, detail="empty trends frame")]
    df = df.copy()
    if "isPartial" in df.columns:
        df = df[~df["isPartial"].astype(bool)]          # partial (today) buckets are incomplete -> drop
        df = df.drop(columns=["isPartial"])
    if df.empty:
        return [unknown(GTRENDS_SIGNAL, detail="only partial buckets")]
    s = df.max(axis=1)
    return [SignalResult(GTRENDS_SIGNAL, d.strftime("%Y-%m-%d"), v, detail="0-100 rescaled per request")
            for d, v in s.tail(7).items()]


def collect_media() -> list[SignalResult]:
    return collect_telegram() + collect_google_trends()


__all__ = ["collect_telegram", "collect_google_trends", "parse_telegram_page", "parse_trends_frame",
           "count_channel_day", "today_utc"]
