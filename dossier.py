"""پرونده‌ی اپیزود (dossier) و صف بازبینی انسانی.

- هر اپیزود شناسه‌ی پایدار دارد (EP-YYYYMMDD روز شروع، از lifecycle).
- بخش محاسبه‌شده (computed) در هر اجرا بازنویسی می‌شود؛ بخش انسانی (notes/reviews) از فایل‌های
  جداگانه‌ی data/reviews.csv و data/analyst_notes.csv ادغام می‌شود و هرگز پاک نمی‌شود.
- شواهد فقط از داده‌ی واقعیِ ثبت‌شده: data/events.csv (ورودی انسانی /ev؛ زمان انتشار = نامعلوم،
  زمان ثبت = تاریخ ردیف) و data/pending_events.csv (اگر باشد؛ ستون source/url). هیچ پیوندی ساخته نمی‌شود.
- رویدادهای هدف بازبینی‌شده (data/target_events.csv) در بازه‌ی [start, end+3] پیوند می‌شوند.
- بازخورد انسانی هرگز وزن‌ها یا آستانه‌ها را تغییر نمی‌دهد (هیچ مسیری از این ماژول به scoring نیست).
- نسخه‌ی عمومی (public_view) شناسه‌ی بازبین و chat_id را حذف می‌کند.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
from pathlib import Path

import pandas as pd

VERDICTS = {
    "data-error": "خطای داده",
    "duplicate-news": "خبر تکراری",
    "valid-but-off-topic": "معتبر ولی بی‌ربط به هدف",
    "confirmed-related-event": "رویداد مرتبط تأییدشده",
    "insufficient-evidence": "شواهد ناکافی",
}
REVIEW_FIELDS = ["episode_id", "verdict", "note", "reviewed_at_utc", "reviewer"]
NOTE_FIELDS = ["episode_id", "kind", "text", "doc", "noted_at_utc", "reviewer"]
NOTE_KINDS = ("analyst_note", "alternative_explanation")
PRIVATE_KEYS = ("reviewer",)
EPISODE_ID_RE = re.compile(r"^EP-\d{8}$")


def _clean(s) -> str:
    return re.sub(r"[\r\n]+", " ", str(s or "")).strip()


def _append(path, fields, row):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists() or p.stat().st_size == 0
    with open(p, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerow({k: _clean(row.get(k, "")) for k in fields})


def _read(path) -> list[dict]:
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        return []
    with open(p, newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if not str(r.get(next(iter(r), ""), "")).startswith("#")]


def add_review(path, episode_id, verdict, note, now_utc, reviewer=""):
    if verdict not in VERDICTS:
        raise ValueError(f"برچسب نامعتبر؛ مجاز: {', '.join(VERDICTS)}")
    if not EPISODE_ID_RE.match(str(episode_id)):
        raise ValueError("شناسه‌ی اپیزود باید به شکل EP-YYYYMMDD باشد")
    _append(path, REVIEW_FIELDS, {"episode_id": episode_id, "verdict": verdict, "note": note,
                                  "reviewed_at_utc": pd.Timestamp(now_utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                  "reviewer": reviewer})


def add_note(path, episode_id, text, now_utc, kind="analyst_note", doc="", reviewer=""):
    if kind not in NOTE_KINDS:
        raise ValueError(f"نوع یادداشت نامعتبر؛ مجاز: {NOTE_KINDS}")
    if not EPISODE_ID_RE.match(str(episode_id)):
        raise ValueError("شناسه‌ی اپیزود باید به شکل EP-YYYYMMDD باشد")
    _append(path, NOTE_FIELDS, {"episode_id": episode_id, "kind": kind, "text": text, "doc": doc,
                                "noted_at_utc": pd.Timestamp(now_utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                "reviewer": reviewer})


def reviews_for(path, episode_id) -> list[dict]:
    return [r for r in _read(path) if r.get("episode_id") == episode_id]


def notes_for(path, episode_id) -> list[dict]:
    out = []
    for r in _read(path):
        if r.get("episode_id") == episode_id:
            out.append({**r, "human_note": True})
    return out


def review_status(reviews: list[dict]) -> dict:
    """وضعیت فعلی = آخرین برچسب؛ تاریخچه‌ی کامل تغییر وضعیت نگه داشته می‌شود."""
    hist = sorted(reviews, key=lambda r: r.get("reviewed_at_utc", ""))
    return {"current": hist[-1]["verdict"] if hist else "pending",
            "history": [{k: r.get(k) for k in REVIEW_FIELDS} for r in hist]}


def load_evidence(events_path, pending_path, start, end) -> list[dict]:
    s, e = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    items = []
    for kind, path in (("events", events_path), ("pending", pending_path)):
        for i, r in enumerate(_read(path) if path else []):
            try:
                d = pd.Timestamp(r.get("date")).normalize()
            except Exception:  # noqa: BLE001
                continue
            if pd.isna(d) or not (s <= d <= e):
                continue
            items.append({"id": f"{kind}:{i + 1}", "date": f"{d:%Y-%m-%d}", "text": r.get("note", ""),
                          "category": r.get("category", ""), "provider": r.get("source", "") or None,
                          "url": r.get("url", "") or None, "origin": f"data/{Path(path).name}",
                          "published_time": r.get("published_utc") or None,
                          "fetched_time": r.get("fetched_utc") or None,
                          "recorded_date": f"{d:%Y-%m-%d}"})
    return items


def _hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def build(episode: dict, computed: dict, paths: dict) -> dict:
    eid = episode["episode_id"]
    reviews = reviews_for(paths["reviews"], eid)
    notes = notes_for(paths["notes"], eid)
    return {"episode_id": eid, "start": episode["start"], "end": episode.get("end"),
            "status": episode.get("status"), "computed": computed,
            "review": review_status(reviews), "notes": notes,
            "schema": "dossier/v1"}


def write(dossier: dict, outdir) -> tuple[Path, bool]:
    """می‌نویسد فقط اگر محتوا عوض شده باشد (اجرای دوباره روی ورودی یکسان فایل را تغییر نمی‌دهد)."""
    d = Path(outdir)
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{dossier['episode_id']}.json"
    body = dict(dossier)
    body["content_hash"] = _hash({k: v for k, v in dossier.items() if k != "content_hash"})
    if p.exists():
        try:
            if json.loads(p.read_text(encoding="utf-8")).get("content_hash") == body["content_hash"]:
                return p, False
        except Exception:  # noqa: BLE001
            pass
    p.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
    return p, True


def public_view(dossier: dict) -> dict:
    """حذف اطلاعات خصوصی بازبین (reviewer/chat_id) برای انتشار عمومی."""
    def strip(x):
        if isinstance(x, dict):
            return {k: strip(v) for k, v in x.items() if k not in PRIVATE_KEYS}
        if isinstance(x, list):
            return [strip(v) for v in x]
        return x
    return strip(dossier)


def pending_queue(dossier_dir) -> list[dict]:
    out = []
    for p in sorted(Path(dossier_dir).glob("EP-*.json")):
        try:
            j = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if (j.get("review") or {}).get("current", "pending") == "pending":
            out.append({"episode_id": j["episode_id"], "start": j.get("start"), "status": j.get("status")})
    return out
