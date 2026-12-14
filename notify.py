"""اعلان تلگرام شاخص تنش (پشتیبانی از change_mode، سیم تله، /ev، /grade و ضربان‌سنج بیرونی).

python notify.py                 اجرای شاخص و ارسال خلاصه به تلگرام
python notify.py --dry-run       فقط متن پیام را چاپ کن، نفرست
python notify.py --test          یک پیام آزمایشی بفرست
python notify.py --find-chat-id  شناسه‌ی چت خودت را از ربات بگیر
python notify.py --no-refresh    شاخص را دوباره حساب نکن، از output/summary.json بخوان
python notify.py --selftest      تست بدون اینترنت
"""
import argparse
import csv
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

import provenance

ALERT_REASONS = {"crossed_enter_threshold", "score_jump", "breadth_jump", "lifecycle_start", "lifecycle_expansion"}

BASE = Path(__file__).parent
API = "https://api.telegram.org/bot{token}/{method}"
DISCLAIMER = "این شاخص «غیرعادی بودن فعالیت» است، نه احتمال جنگ."


def load_cfg(path=None):
    p = Path(path) if path else BASE / "notify_config.json"
    return json.loads(p.read_text(encoding="utf-8"))


def local_now(cfg):
    tz = cfg.get("timezone")
    if tz:
        try:
            from zoneinfo import ZoneInfo
            return datetime.now(ZoneInfo(tz))
        except Exception:  # noqa: BLE001
            pass
    return datetime.now()


def env():
    return (
        os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
        os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
        os.environ.get("TELEGRAM_PROXY", "").strip(),
        os.environ.get("HEARTBEAT_URL", "").strip(),
    )


def clean(text, token="", heartbeat_url=""):
    """توکن تلگرام و آدرس ضربان‌سنج هرگز نباید در خطا، پیام یا لاگ دیده شوند."""
    t = str(text)
    if token:
        t = t.replace(token, "***")
    hb = heartbeat_url or os.environ.get("HEARTBEAT_URL", "").strip()
    if hb:
        t = t.replace(hb.rstrip("/") + "/fail", "***HEARTBEAT***")
        t = t.replace(hb, "***HEARTBEAT***")
    return re.sub(r"bot\d+:[A-Za-z0-9_-]+", "bot***", t)


def tg_call(token, method, payload=None, proxy=None, retries=3, post=None):
    post = post or requests.post
    proxies = {"http": proxy, "https": proxy} if proxy else None
    last = None
    for i in range(retries):
        try:
            r = post(API.format(token=token, method=method), data=payload or {}, timeout=30, proxies=proxies)
            j = r.json()
            if r.status_code == 200 and j.get("ok"):
                return j
            last = f"HTTP {r.status_code}: {j.get('description', '')}"
            if r.status_code in (400, 401, 403, 404):
                break
        except Exception as e:  # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
        time.sleep(3 * (i + 1))
    raise RuntimeError(clean(last, token))


def send_message(text, token, chat_id, proxy=None, post=None):
    return tg_call(token, "sendMessage",
                   {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": "true"},
                   proxy=proxy, post=post)


def find_chat_id(token, proxy=None, post=None):
    j = tg_call(token, "getUpdates", {"limit": 50}, proxy=proxy, post=post)
    seen = {}
    for u in j.get("result", []):
        m = u.get("message") or u.get("edited_message") or u.get("channel_post") or {}
        c = m.get("chat")
        if c:
            name = c.get("title") or " ".join(x for x in (c.get("first_name"), c.get("last_name")) if x) or c.get("username", "")
            seen[c["id"]] = (c.get("type", ""), name)
    return seen


def ping_heartbeat(heartbeat_url, ok=True, get_fn=None):
    """ارسال پینگ به سرویس ضربان‌سنج بیرونی (مثل Healthchecks.io).
    آدرس هیچ‌جا چاپ یا لاگ نمی‌شود و خطای شبکه اجرای برنامه را نمی‌شکند."""
    url = (heartbeat_url or "").strip()
    if not url:
        return False
    target = url if ok else (url.rstrip("/") + "/fail")
    getter = get_fn or requests.get
    try:
        r = getter(target, timeout=10)
        return bool(200 <= getattr(r, "status_code", 200) < 400)
    except Exception:  # noqa: BLE001
        return False


# ---------- مشاهده‌های ADS-B و سیم‌های تله ----------

def recent_sightings(logdir, labels, hours, now_utc, in_region_only=False):
    sp = Path(logdir) / "sightings.csv"
    if not sp.exists():
        return []
    df = pd.read_csv(sp)
    if df.empty:
        return []
    df["ts"] = pd.to_datetime(df["ts_utc"], utc=True, errors="coerce")
    df = df[(df["label"].isin(labels)) & (df["ts"] >= now_utc - pd.Timedelta(hours=hours))]
    if in_region_only and "in_me_box" in df.columns:
        df = df[pd.to_numeric(df["in_me_box"], errors="coerce").fillna(0).astype(int) == 1]
    out = []
    for label, g in df.groupby("label"):
        planes = []
        seen_keys = set()
        for hx, gg in g.sort_values("ts").groupby("hex"):
            last = gg.iloc[-1]
            near = last["near_base"] if isinstance(last["near_base"], str) and last["near_base"] else ""
            in_box = int(pd.to_numeric(last.get("in_me_box", 0), errors="coerce") or 0) == 1
            where = near or ("منطقه" if in_box else "خارج منطقه")
            cs = last["callsign"].strip() if isinstance(last["callsign"], str) and last["callsign"].strip() else str(hx).strip()
            dedup_key = cs if cs else str(hx).strip()
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            planes.append(f"{cs} ({where})")
        out.append({"label": label, "n": len(planes), "planes": planes[:4]})
    return sorted(out, key=lambda x: x["label"])


def evaluate_tripwires(logdir, cfg, state, now_utc):
    """بررسی قوانین سیم تله (tripwires) با رعایت cooldown_hours برای جلوگیری از تکرار."""
    rules = cfg.get("tripwires") or []
    if not rules:
        return [], state

    st = dict(state or {})
    fired_map = dict(st.get("tripwires") or {})
    alerts = []

    for rule in rules:
        rname = str(rule.get("name") or "tripwire")
        labels = list(rule.get("labels") or [])
        if not labels:
            continue
        hours = float(rule.get("hours", 24))
        min_count = int(rule.get("min_count", 1))
        cooldown_h = float(rule.get("cooldown_hours", 12))

        last_iso = fired_map.get(rname)
        if last_iso:
            try:
                elapsed_h = (now_utc - pd.Timestamp(last_iso)).total_seconds() / 3600.0
                if elapsed_h < cooldown_h:
                    continue
            except Exception:  # noqa: BLE001
                pass

        in_region_only = bool(rule.get("in_region_only", cfg.get("tripwire_in_region_only", False)))
        sg = recent_sightings(logdir, labels, hours, now_utc, in_region_only=in_region_only)
        total_n = sum(x["n"] for x in sg)
        if total_n >= min_count:
            details = []
            for x in sg:
                details.append(f"{x['label']} ×{x['n']} ({'، '.join(x['planes'])})")
            alerts.append(
                f"🚨 سیم تله فعال شد [{rname}] — مشاهده‌ی فوری در {hours:g} ساعت اخیر:\n"
                + "\n".join(f"  • {d}" for d in details)
            )
            fired_map[rname] = now_utc.isoformat()

    st["tripwires"] = fired_map
    return alerts, st


# ---------- پردازش دستورات تلگرام (/ev و /grade) ----------

def _reviewer_ref(chat_id):
    """شناسه‌ی بازبین به‌صورت هش کوتاه ذخیره می‌شود (نه chat_id خام) و در پرونده‌ی عمومی کلاً حذف می‌شود."""
    # Keyed HMAC: a plain hash of a numeric chat_id could be brute-forced from the committed CSV.
    # The key (bot token) is never written anywhere; without it the reference is a fixed label.
    import hashlib
    import hmac
    key = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not key:
        return "rv-local"
    return "rv-" + hmac.new(key.encode("utf-8"), str(chat_id).encode("utf-8"), hashlib.sha256).hexdigest()[:12]


def _main_review_cfg():
    """بخش review از config.json (همان مسیرهایی که main.py در پرونده‌ها ادغام می‌کند)."""
    try:
        return json.loads((BASE / "config.json").read_text(encoding="utf-8")).get("review") or {}
    except Exception:  # noqa: BLE001
        return {}


def _valid_date_str(s):
    try:
        datetime.strptime(str(s), "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _append_event_row(events_path, date_str, category, level, note):
    p = Path(events_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    new_file = not p.exists() or p.stat().st_size == 0
    clean_note = re.sub(r"[\r\n,]+", " ", str(note)).strip()
    with open(p, "a", encoding="utf-8", newline="") as f:
        if new_file:
            f.write("date,category,level,note\n")
        w = csv.writer(f)
        w.writerow([date_str, category, int(level), clean_note])


def _append_grade_row(grades_path, date_str, verdict, note, graded_at_utc):
    p = Path(grades_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    new_file = not p.exists() or p.stat().st_size == 0
    clean_note = re.sub(r"[\r\n,]+", " ", str(note or "")).strip()
    with open(p, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(["date", "verdict", "note", "graded_at_utc"])
        w.writerow([date_str, verdict, clean_note, graded_at_utc])


def process_telegram_commands(
    token,
    allowed_chat_id,
    cfg,
    state,
    events_path=None,
    grades_path=None,
    target_path=None,
    proxy=None,
    post=None,
    log_fn=None,
    now_utc=None,
    review_dir=None,
):
    """دریافت پیام‌های جدید با getUpdates و پردازش /ev و /grade فقط از chat_id مجاز."""
    st = dict(state or {})
    if not token or not allowed_chat_id:
        return st

    log_writer = log_fn or log
    ev_file = Path(events_path) if events_path else BASE / "data" / "events.csv"
    gr_file = Path(grades_path) if grades_path else BASE / "data" / "alert_grades.csv"
    tg_file = Path(target_path) if target_path else BASE / "data" / "target_events.csv"
    utc_now = now_utc or pd.Timestamp.now(tz="UTC")

    offset = int(st.get("update_offset", 0))
    payload = {"limit": 50, "timeout": 0}
    if offset > 0:
        payload["offset"] = offset + 1

    try:
        j = tg_call(token, "getUpdates", payload, proxy=proxy, retries=1, post=post)
    except Exception as exc:  # noqa: BLE001
        log_writer(f"دریافت پیام‌های تلگرام ناموفق: {clean(exc, token)}")
        return st

    allowed_types = set(cfg.get("events_types") or ["carrier", "travel_advisory", "airline_suspension", "embassy_evac", "notam", "other"])
    max_note_len = int(cfg.get("event_note_max_len", 160))
    max_uid = offset

    for u in j.get("result", []):
        uid = int(u.get("update_id", 0))
        if uid > max_uid:
            max_uid = uid
        msg = u.get("message") or u.get("edited_message") or {}
        chat = msg.get("chat") or {}
        cid = str(chat.get("id", "")).strip()
        text = str(msg.get("text") or "").strip()
        if not text.startswith("/"):
            continue

        if cid != str(allowed_chat_id).strip():
            log_writer(f"دستور غیرمجاز از chat_id={cid} نادیده گرفته شد.")
            continue

        # دستور /ev <1..3> <type> <note>
        if text.startswith("/ev"):
            parts = text.split(maxsplit=3)
            if len(parts) < 4:
                send_message(
                    f"فرمت دستور:\n/ev <1..3> <نوع> <توضیح>\nانواع مجاز: {', '.join(sorted(allowed_types))}",
                    token, allowed_chat_id, proxy=proxy, post=post,
                )
                continue
            _, lvl_s, ev_type, note = parts
            if lvl_s not in ("1", "2", "3"):
                send_message("❌ سطح رویداد باید ۱، ۲ یا ۳ باشد.", token, allowed_chat_id, proxy=proxy, post=post)
                continue
            if ev_type not in allowed_types:
                send_message(
                    f"❌ نوع «{ev_type}» مجاز نیست. انواع مجاز: {', '.join(sorted(allowed_types))}",
                    token, allowed_chat_id, proxy=proxy, post=post,
                )
                continue
            if not (1 <= len(note.strip()) <= max_note_len):
                send_message(
                    f"❌ طول توضیح باید بین ۱ تا {max_note_len} کاراکتر باشد.",
                    token, allowed_chat_id, proxy=proxy, post=post,
                )
                continue
            today_str = utc_now.strftime("%Y-%m-%d")
            _append_event_row(ev_file, today_str, ev_type, int(lvl_s), note.strip())
            log_writer(f"رویداد از تلگرام ثبت شد: {today_str} {ev_type} سطح {lvl_s}")
            send_message(
                f"✅ رویداد ثبت شد:\nتاریخ: {today_str} | نوع: {ev_type} | سطح: {lvl_s}\nتوضیح: {note.strip()}",
                token, allowed_chat_id, proxy=proxy, post=post,
            )

        # دستور /grade <YYYY-MM-DD> <real|noise> [note]
        elif text.startswith("/grade"):
            parts = text.split(maxsplit=3)
            if len(parts) < 3:
                send_message(
                    "فرمت دستور:\n/grade <YYYY-MM-DD> <real|noise> [توضیح اختیاری]",
                    token, allowed_chat_id, proxy=proxy, post=post,
                )
                continue
            g_date = parts[1].strip()
            verdict = parts[2].strip().lower()
            g_note = parts[3].strip() if len(parts) > 3 else ""
            if not _valid_date_str(g_date) or verdict not in ("real", "noise"):
                send_message(
                    "❌ تاریخ باید YYYY-MM-DD و برچسب باید real یا noise باشد.",
                    token, allowed_chat_id, proxy=proxy, post=post,
                )
                continue
            _append_grade_row(gr_file, g_date, verdict, g_note, utc_now.strftime("%Y-%m-%dT%H:%M:%SZ"))
            log_writer(f"ارزیابی هشدار ثبت شد: {g_date} -> {verdict}")
            send_message(
                f"✅ برچسب ارزیابی ثبت شد: {g_date} = {verdict}" + (f" ({g_note})" if g_note else ""),
                token, allowed_chat_id, proxy=proxy, post=post,
            )

        # دستور /target [YYYY-MM-DD] <توضیح>  — ثبت «تبادل مستقیم آتش تأییدشده» (هدف؛ جدا از events.csv)
        elif text.startswith("/target"):
            parts = text.split(maxsplit=2)
            rest = parts[1:]
            if rest and _valid_date_str(rest[0]):
                t_date, t_note = rest[0], (rest[1] if len(rest) > 1 else "")
            else:
                t_date, t_note = utc_now.strftime("%Y-%m-%d"), " ".join(rest)
            t_note = t_note.strip()
            if not (1 <= len(t_note) <= max_note_len):
                send_message(
                    "فرمت دستور:\n/target [YYYY-MM-DD] <توضیح کوتاه>\nفقط تبادل مستقیم آتش تأییدشده (موشک، پهپاد، هواپیما، درگیری دریایی).",
                    token, allowed_chat_id, proxy=proxy, post=post,
                )
                continue
            import target as _target
            _target.append_target(tg_file, t_date, t_note)
            st_now = _target.active_conflict(_target.load_dates(tg_file), utc_now.tz_localize(None),
                                             int((cfg.get("target") or {}).get("conflict_calm_days", 14)))
            log_writer(f"رویداد هدف ثبت شد: {t_date}")
            send_message(f"✅ رویداد هدف ثبت شد: {t_date}\n{_target.describe(st_now)}",
                         token, allowed_chat_id, proxy=proxy, post=post)

        # v14: صف بازبینی انسانی — /queue ، /review <EP-YYYYMMDD> <برچسب> [توضیح] ، /note <EP-YYYYMMDD> [alt:] <متن>
        # همان کنترل دسترسی بالا (فقط chat_id مجاز). بازخورد هرگز وزن‌ها را تغییر نمی‌دهد.
        elif text.startswith("/queue") or text.startswith("/review") or text.startswith("/note"):
            import dossier as _dossier
            rv = cfg.get("review") or _main_review_cfg()
            if review_dir:
                rv_path, nt_path = Path(review_dir) / "reviews.csv", Path(review_dir) / "analyst_notes.csv"
            else:   # same files main.py merges into dossiers (config.json → review)
                rv_path = BASE / rv.get("reviews_file", "data/reviews.csv")
                nt_path = BASE / rv.get("notes_file", "data/analyst_notes.csv")
            reviewer = _reviewer_ref(cid)
            try:
                if text.startswith("/queue"):
                    q = _dossier.pending_queue(BASE / "output" / Path(rv.get("dossier_dir", "dossiers")).name)
                    body = "\n".join(f"• {x['episode_id']} (شروع {x['start']}، {x['status']})" for x in q[:15])
                    send_message("صف بازبینی:\n" + (body or "اپیزود بازبینی‌نشده‌ای نیست."),
                                 token, allowed_chat_id, proxy=proxy, post=post)
                elif text.startswith("/review"):
                    parts = text.split(maxsplit=3)
                    if len(parts) < 3:
                        raise ValueError("فرمت: /review <EP-YYYYMMDD> <" + "|".join(_dossier.VERDICTS) + "> [توضیح]")
                    _dossier.add_review(rv_path, parts[1], parts[2], parts[3] if len(parts) > 3 else "",
                                        utc_now, reviewer=reviewer)
                    log_writer(f"بازبینی ثبت شد: {parts[1]} -> {parts[2]}")
                    send_message(f"✅ بازبینی ثبت شد: {parts[1]} = {_dossier.VERDICTS[parts[2]]}",
                                 token, allowed_chat_id, proxy=proxy, post=post)
                else:
                    parts = text.split(maxsplit=2)
                    if len(parts) < 3 or not (1 <= len(parts[2].strip()) <= max_note_len * 2):
                        raise ValueError("فرمت: /note <EP-YYYYMMDD> [alt:] <متن> [doc=<نشانی سند>]")
                    body = parts[2].strip()
                    kind = "analyst_note"
                    if body.lower().startswith("alt:"):
                        kind, body = "alternative_explanation", body[4:].strip()
                    doc = ""
                    m = re.search(r"\bdoc=(\S+)", body)
                    if m:
                        doc, body = m.group(1), (body[:m.start()] + body[m.end():]).strip()
                    _dossier.add_note(nt_path, parts[1], body, utc_now, kind=kind, doc=doc, reviewer=reviewer)
                    log_writer(f"یادداشت تحلیلگر ثبت شد: {parts[1]} ({kind})")
                    send_message(f"✅ یادداشت ثبت شد برای {parts[1]}", token, allowed_chat_id, proxy=proxy, post=post)
            except ValueError as exc:
                send_message(f"❌ {exc}", token, allowed_chat_id, proxy=proxy, post=post)

        # دستور /miss <YYYY-MM-DD> <توضیح>  — رویداد مهمی که ربات درباره‌اش ساکت ماند
        elif text.startswith("/miss"):
            parts = text.split(maxsplit=2)
            if len(parts) < 3 or not _valid_date_str(parts[1]) or not parts[2].strip():
                send_message("فرمت دستور:\n/miss <YYYY-MM-DD> <توضیح>", token, allowed_chat_id, proxy=proxy, post=post)
                continue
            _append_grade_row(gr_file, parts[1], "miss", parts[2].strip(), utc_now.strftime("%Y-%m-%dT%H:%M:%SZ"))
            log_writer(f"رویداد ازدست‌رفته ثبت شد: {parts[1]}")
            send_message(f"✅ ثبت شد (ازدست‌رفته): {parts[1]} — {parts[2].strip()}", token, allowed_chat_id, proxy=proxy, post=post)

    st["update_offset"] = max_uid
    return st


# ---------- ساخت پیام و منطق change_mode با hysteresis ----------

def fmt_score(s):
    return "—" if s is None else f"{s:.0f}"


def _why_today_lines(summary, prev, top_k=3):
    """محاسبه ۳ منبع با بیشترین تغییر z-score نسبت به اعلان قبلی."""
    if not prev or not isinstance(prev.get("z_all"), dict):
        return []
    curr_z = summary.get("z_all") or {t["name"]: t["z"] for t in summary.get("top", []) if t.get("z") is not None}
    prev_z = prev["z_all"]
    deltas = []
    for name, z_now in curr_z.items():
        if z_now is None or name not in prev_z or prev_z[name] is None:
            continue
        dz = float(z_now) - float(prev_z[name])
        if abs(dz) >= 0.1:
            deltas.append((abs(dz), dz, name, float(prev_z[name]), float(z_now)))
    deltas.sort(reverse=True)
    if not deltas:
        return []
    lines = ["", "چرا امروز؟ (بیشترین تغییر نسبت به اعلان قبلی):"]
    shared = summary.get("shared_change")
    if shared:
        value = "نامشخص" if shared["delta"] is None else f"{shared['delta']:+.1f}"
        lines.append(f"  منابع مشترک ({shared['start']} تا {shared['end']}) {value}")
    for _, dz, name, z0, z1 in deltas[:top_k]:
        lines.append(f"  • {name}: {dz:+.1f}  ({z0:+.1f} → {z1:+.1f})")
    return lines


def build_message(summary, prev, sightings, cfg, now):
    s = summary
    lines = []
    d = None
    breadth_d = None
    if prev:
        if prev.get("score_all") is not None and s["score_all"] is not None:
            d = s["score_all"] - prev["score_all"]
        if prev.get("breadth_all") is not None and s["breadth_all"] is not None:
            breadth_d = s["breadth_all"] - prev["breadth_all"]
    ja = cfg.get("jump_alert", {})
    jump = (d is not None and d >= ja.get("score_delta", 10)) or \
           (breadth_d is not None and breadth_d >= ja.get("breadth_delta", 1))

    lines.append(("⚠️ جهش نسبت به اعلان قبلی — " if jump else "") +
                 f"شاخص تنش — {now:%Y-%m-%d %H:%M}")
    line = f"امتیاز (همه‌ی منابع): {fmt_score(s['score_all'])}/100 — {s['level_all']}"
    if d is not None:
        d_round = int(round(d))
        d_str = "0" if d_round == 0 else f"{d_round:+d}"
        line += f"  ({d_str} از اعلان قبلی)"
    lines.append(line)
    lines.append(f"امتیاز (منابع دارای سابقه): {fmt_score(s['score_hist'])}/100 — {s['level_hist']}")

    if s["breadth_all"] is not None:
        above = [g for g, v in s["groups"].items() if v is not None and v >= s["threshold"]]
        line = f"گستردگی: {s['breadth_all']:.0f} از {s['n_groups_all']} گروه بالاتر از آستانه"
        if above:
            line += " (" + "، ".join(above) + ")"
        if breadth_d:
            line += f"  [{breadth_d:+.0f}]"
        lines.append(line)

    st_info = s.get("status") or {}
    if st_info:
        cov = st_info.get("coverage_last_day")
        lines.append(f"وضعیت داده: {st_info.get('label', '—')} — پوشش {('—' if cov is None else f'{100 * cov:.0f}٪')}، "
                     f"تأخیر {st_info.get('data_lag_days', '—')} روز (روز داده: {s.get('last_day', '—')})")
    lc = s.get("lifecycle") or {}
    if lc.get("explanation"):
        lines.append(lc["explanation"])

    # بخش «چرا امروز؟» (تغییر سهم هر منبع نسبت به اعلان قبلی)
    lines.extend(_why_today_lines(s, prev, top_k=3))

    top = [t for t in s["top"] if t["z"] is not None and t["z"] > 0][: cfg.get("top_n", 5)]
    if top:
        lines.append("")
        lines.append("بالاترین سیگنال‌ها (z-score):")
        for t in top:
            lines.append(f"  • {t['name']}  {t['z']:+.1f}  [{t['group']}]")

    if sightings:
        lines.append("")
        lines.append(f"هواپیماهای کمیاب در {cfg.get('sightings_hours', 24)} ساعت اخیر:")
        for x in sightings:
            lines.append(f"  • {x['label']} ×{x['n']}: " + "، ".join(x["planes"]))

    eps = [e for e in s["episodes"] if e["pct_of_peak"] is not None]
    if eps:
        lines.append("")
        lines.append("نسبت به اوجِ ۳۰ روز قبل از جنگ‌ها (منابع دارای سابقه):")
        for e in eps:
            lines.append(f"  • {e['name']}: {e['pct_of_peak']:.0f}٪")

    if s["warnings"]:
        names = [m.group(1) for w in s["warnings"] if (m := re.search(r"منبع (\S+) رد شد", w))]
        lines.append("")
        lines.append(f"⚠️ {len(s['warnings'])} منبع داده نداد: " + "، ".join(names[:5]))

    lim = [x["text"] for x in (s.get("interpretation_limits") or [])][:3]
    if lim:
        lines.append("")
        lines.append("محدودیت‌های تفسیر:")
        lines.extend(f"  • {t}" for t in lim)

    lines.append("")
    lines.append(DISCLAIMER)
    return "\n".join(lines)


def evaluate_change_mode(summary, prev_state, cfg, now):
    """تصمیم‌گیری ارسال پیام زمان‌بندی‌شده بر اساس change_mode و hysteresis.
    برمی‌گرداند: (should_send: bool, reason: str, new_above_threshold: bool)."""
    cm = cfg.get("change_mode") or {}
    score = summary.get("score_all")
    breadth = summary.get("breadth_all")

    enter_thr = float(cm.get("enter", 70))
    exit_thr = float(cm.get("exit", 60))
    jump_thr = float(cm.get("jump", 10))
    breadth_jump_thr = float(cm.get("breadth_jump", 2))
    min_interval_h = float(cm.get("min_interval_hours", 12))

    was_above = bool((prev_state or {}).get("above_threshold", False))
    unknown = ((summary.get("status") or {}).get("state") == "unknown")
    if unknown:
        # v14: insufficient coverage/freshness is not calm -> hysteresis state is frozen
        is_above = was_above
    elif score is not None:
        if was_above:
            is_above = bool(score >= exit_thr)
        else:
            is_above = bool(score >= enter_thr)
    else:
        is_above = was_above

    if not cm.get("enabled", False):
        return True, "change_mode_disabled", is_above

    if not prev_state or prev_state.get("score_all") is None:
        return True, "first_notification", is_above

    # v14: same input (same data hashes + config) as the last sent message -> no duplicate
    in_hash = summary.get("input_hash")
    duplicate = bool(in_hash) and in_hash == prev_state.get("last_sent_input_hash")

    # ۱) عبور از آستانه‌ی ورود (hysteresis)
    if not was_above and is_above and not duplicate:
        return True, "crossed_enter_threshold", is_above

    # v14: episode lifecycle (start / expansion / closed subsidence) — same thresholds as change_mode
    lc_key = (summary.get("lifecycle") or {}).get("notification_key")
    if lc_key and lc_key != prev_state.get("lifecycle_key") and not duplicate:
        return True, "lifecycle_" + str(summary["lifecycle"]["state"]), is_above

    if duplicate:
        prev_ts = prev_state.get("ts")
        try:
            dt_prev = datetime.fromisoformat(str(prev_ts))
            if dt_prev.tzinfo is None and now.tzinfo is not None:
                dt_prev = dt_prev.replace(tzinfo=now.tzinfo)
            elif dt_prev.tzinfo is not None and now.tzinfo is None:
                dt_prev = dt_prev.replace(tzinfo=None)
            if (now - dt_prev).total_seconds() / 3600.0 >= min_interval_h:
                return True, "min_interval_heartbeat", is_above
        except Exception:  # noqa: BLE001
            pass
        return False, "duplicate_input", is_above

    # ۲) جهش امتیاز نسبت به اعلان قبلی
    if score is not None and prev_state.get("score_all") is not None:
        if (score - float(prev_state["score_all"])) >= jump_thr:
            return True, "score_jump", is_above

    # ۳) جهش گستردگی نسبت به اعلان قبلی
    if breadth is not None and prev_state.get("breadth_all") is not None:
        if (breadth - float(prev_state["breadth_all"])) >= breadth_jump_thr:
            return True, "breadth_jump", is_above

    # ۴) ضربان زندگی در صورت گذشت min_interval_hours
    prev_ts = prev_state.get("ts")
    if prev_ts:
        try:
            dt_prev = datetime.fromisoformat(str(prev_ts))
            if dt_prev.tzinfo is None and now.tzinfo is not None:
                dt_prev = dt_prev.replace(tzinfo=now.tzinfo)
            elif dt_prev.tzinfo is not None and now.tzinfo is None:
                dt_prev = dt_prev.replace(tzinfo=None)
            elapsed_h = (now - dt_prev).total_seconds() / 3600.0
            if elapsed_h >= min_interval_h:
                return True, "min_interval_heartbeat", is_above
        except Exception:  # noqa: BLE001
            return True, "invalid_prev_ts", is_above

    return False, "suppressed_by_hysteresis", is_above


def load_state(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def save_state(path, summary, now, extra_state=None):
    st = dict(extra_state or {})
    st.update({
        "ts": now.isoformat(),
        "score_all": summary["score_all"],
        "breadth_all": summary["breadth_all"],
        "z_all": summary.get("z_all") or {t["name"]: t["z"] for t in summary.get("top", []) if t.get("z") is not None},
    })
    if summary.get("input_hash"):
        st["last_sent_input_hash"] = summary["input_hash"]
    lc_key = (summary.get("lifecycle") or {}).get("notification_key")
    if lc_key:
        st["lifecycle_key"] = lc_key
    Path(path).write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def _migrate_history_csv(path, fields):
    with open(path, newline="", encoding="utf-8") as f:
        old_header = next(csv.reader(f), None)
        if not old_header or old_header == fields:
            return
    with open(path, newline="", encoding="utf-8") as f:
        old_rows = list(csv.DictReader(f))
    tmp = path.with_suffix(".csv.tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in old_rows:
            w.writerow({k: r.get(k, "") for k in fields})
    os.replace(tmp, path)


def append_history(path, summary, now, main_cfg=None):
    path = Path(path)
    path.parent.mkdir(exist_ok=True)
    prov = summary.get("provenance") or provenance.provenance(main_cfg or {})
    row = {"ts_local": now.isoformat(timespec="seconds"), "score_all": summary.get("score_all"),
           "level_all": summary.get("level_all"), "breadth_all": summary.get("breadth_all"),
           "n_groups_all": summary.get("n_groups_all"), "score_hist": summary.get("score_hist"),
           "groups": json.dumps(summary.get("groups", {}), ensure_ascii=False),
           "top": "; ".join(f"{t['name']}={t['z']:.1f}" for t in summary.get("top", [])[:5] if t.get("z") is not None),
           "warnings": " | ".join(map(str, summary.get("warnings", []))),
           "git_sha": prov.get("git_sha", "unknown"),
           "config_hash": prov.get("config_hash", "")}
    fields = list(row)
    if path.exists() and path.stat().st_size > 0:
        _migrate_history_csv(path, fields)
    new = not path.exists() or path.stat().st_size == 0
    with open(path, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerow(row)


def record_issued_alert(ledger_path, summary, reason, now_utc):
    """فقط پیام‌های هشدار واقعاً ارسال‌شده (نه ضربان/اولین پیام) در دفتر هشدار ثبت می‌شوند.
    replay.py و تست‌ها هرگز این تابع را با مسیر واقعی صدا نمی‌زنند."""
    if reason not in ALERT_REASONS or summary.get("data_mode") not in (None, "REAL_DATA"):
        return False
    import alerts as _alerts
    day = summary.get("last_day") or summary.get("date")
    try:
        return _alerts.append_ledger(ledger_path, {
            "alert_id": f"{day}:{reason}:{summary.get('input_hash', '')}",
            "issued_utc": pd.Timestamp(now_utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "alert_date": day,
            "kind": "issued", "reason": reason, "score_all": summary.get("score_all"),
            "episode_id": (summary.get("lifecycle") or {}).get("episode_id") or "",
            "input_hash": summary.get("input_hash", ""), "run_id": summary.get("run_id", "")})
    except Exception as e:  # noqa: BLE001
        log("ثبت دفتر هشدار ناموفق: " + clean(e))
        return False


def log(line):
    out = BASE / "output"
    out.mkdir(exist_ok=True)
    with open(out / "notify.log", "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {clean(line)}\n")


# ---------- اجرا ----------

def run(args, post=None, get_fn=None):
    cfg = load_cfg()
    token, chat, proxy, heartbeat_url = env()
    outdir = BASE / "output"
    outdir.mkdir(exist_ok=True)
    state_path = outdir / "notify_state.json"

    if not args.dry_run and not (token and chat):
        print("TELEGRAM_BOT_TOKEN و TELEGRAM_CHAT_ID تنظیم نشده‌اند. راهنما: README_TELEGRAM.md")
        return 2

    state = load_state(state_path) or {}
    now_utc = pd.Timestamp.now(tz="UTC")

    # ۱) پردازش دستورات تلگرام (/ev و /grade)
    if not args.dry_run and token and chat:
        state = process_telegram_commands(
            token, chat, cfg, state, proxy=proxy, post=post, now_utc=now_utc
        )

    # ۲) اجرای محاسبه‌ی شاخص
    main_cfg = None
    try:
        import main
        main_cfg = main.load_config()
        if args.no_refresh and (outdir / "summary.json").exists():
            pass
        else:
            main.run(main_cfg)
        summary = json.loads((outdir / "summary.json").read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        msg = f"⚠️ اجرای شاخص تنش خطا داد: {clean(e, token, heartbeat_url)}"
        print(msg)
        log(msg)
        if not args.dry_run:
            try:
                send_message(msg, token, chat, proxy, post)
            except Exception as e2:  # noqa: BLE001
                log("ارسال خطا هم ناموفق بود: " + clean(e2, token, heartbeat_url))
            ping_heartbeat(heartbeat_url, ok=False, get_fn=get_fn)
        return 1

    now = local_now(cfg)
    sightings = recent_sightings(BASE / "logs", cfg.get("watch_labels", []), cfg.get("sightings_hours", 24), now_utc)
    msg = build_message(summary, state if state.get("score_all") is not None else None, sightings, cfg, now)
    print(msg)

    try:
        append_history(BASE / "logs" / "history.csv", summary, now, main_cfg=main_cfg)
    except Exception as e:  # noqa: BLE001
        log("ثبت history ناموفق: " + clean(e, token, heartbeat_url))

    if args.dry_run:
        return 0

    # ۳) بررسی سیم‌های تله (پیام فوری جدا از امتیاز)
    tripwire_msgs, state = evaluate_tripwires(BASE / "logs", cfg, state, now_utc)
    for tw_msg in tripwire_msgs:
        try:
            send_message(tw_msg, token, chat, proxy, post)
            log("سیم تله ارسال شد.")
        except Exception as e:  # noqa: BLE001
            log("ارسال سیم تله ناموفق: " + clean(e, token, heartbeat_url))

    # ۴) بررسی تغییر (change_mode با hysteresis) برای پیام زمان‌بندی‌شده
    should_send, reason, is_above = evaluate_change_mode(summary, state, cfg, now)
    state["above_threshold"] = is_above

    if not should_send:
        Path(state_path).write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        log(f"اعلان زمان‌بندی‌شده ارسال نشد ({reason}، امتیاز {fmt_score(summary['score_all'])})")
        ping_heartbeat(heartbeat_url, ok=True, get_fn=get_fn)
        return 0

    try:
        send_message(msg, token, chat, proxy, post)
    except Exception as e:  # noqa: BLE001
        print("\nارسال به تلگرام ناموفق بود:", clean(e, token, heartbeat_url))
        log("ارسال ناموفق: " + clean(e, token, heartbeat_url))
        ping_heartbeat(heartbeat_url, ok=False, get_fn=get_fn)
        return 3

    save_state(state_path, summary, now, extra_state=state)
    record_issued_alert(BASE / "logs" / "alerts_ledger.csv", summary, reason, now_utc)
    log(f"ارسال شد ({reason}، امتیاز {fmt_score(summary['score_all'])})")
    ping_heartbeat(heartbeat_url, ok=True, get_fn=get_fn)
    return 0


def selftest():
    import main
    import test_offline

    class R:
        def __init__(self, code, body):
            self.status_code, self._b = code, body

        def json(self):
            return self._b

    sent = []

    def ok_post(url, data=None, timeout=None, proxies=None):
        sent.append((url, data, proxies))
        return R(200, {"ok": True})

    def leaky_post(url, data=None, timeout=None, proxies=None):
        raise ConnectionError(f"failed to reach {url}")

    token = "123456:ABC-secret_token"
    hb_secret = "https://hc-ping.com/super-secret-uuid-9999"
    cfg = load_cfg()
    main_cfg = main.load_config()

    with tempfile.TemporaryDirectory() as tmp:
        main.run(main_cfg, fetcher=test_offline.fake_fetcher, outdir=tmp)
        summary = json.loads((Path(tmp) / "summary.json").read_text(encoding="utf-8"))
        for k in ("score_all", "score_hist", "breadth_all", "groups", "top", "episodes", "warnings", "provenance", "health", "reference_day"):
            assert k in summary, k

        hp = Path(tmp) / "history.csv"
        hp.write_text(
            "ts_local,score_all,level_all,breadth_all,n_groups_all,score_hist,groups,top,warnings\n"
            "2026-11-16T10:00:00,45.0,کمی بالاتر از عادی,1,9,44.0,{},oil=1.2,\n",
            encoding="utf-8",
        )
        append_history(hp, summary, datetime.now(), main_cfg=main_cfg)
        hdf = pd.read_csv(hp)
        assert len(hdf) == 2 and "git_sha" in hdf.columns and "config_hash" in hdf.columns

        now_utc = pd.Timestamp.now(tz="UTC")
        pd.DataFrame([
            {"ts_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "hex": "ae01", "callsign": "DENALI01", "label": "E3_AWACS",
             "near_base": "Prince Sultan", "in_me_box": 1},
            {"ts_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "hex": "ae02", "callsign": "", "label": "WC135",
             "near_base": "", "in_me_box": 0},
            {"ts_utc": (now_utc - pd.Timedelta(hours=60)).strftime("%Y-%m-%dT%H:%M:%SZ"), "hex": "ae03",
             "callsign": "OLD1", "label": "U2", "near_base": "", "in_me_box": 1},
        ]).to_csv(Path(tmp) / "sightings.csv", index=False)
        sg = recent_sightings(tmp, cfg["watch_labels"], 24, now_utc)
        assert [x["label"] for x in sg] == ["E3_AWACS", "WC135"], sg

        # تست «چرا امروز؟»
        prev_with_z = {
            "score_all": summary["score_all"] - 5,
            "breadth_all": summary["breadth_all"],
            "z_all": {"oil_brent": 0.5, "gold": 1.0, "adsb_combat": 0.2},
        }
        msg = build_message(summary, prev_with_z, sg, cfg, datetime.now())
        assert "چرا امروز؟" in msg and "DENALI01" in msg and "نه احتمال جنگ" in msg

        # تست (آ): change_mode و hysteresis
        cm_cfg = {
            **cfg,
            "change_mode": {"enabled": True, "enter": 70, "exit": 60, "jump": 10, "breadth_jump": 2, "min_interval_hours": 12},
        }
        t0 = datetime(2026, 11, 17, 10, 0)
        ok1, r1, ab1 = evaluate_change_mode({"score_all": 72.0, "breadth_all": 2}, {"ts": "2026-11-17T09:00:00", "score_all": 55.0, "breadth_all": 2, "above_threshold": False}, cm_cfg, t0)
        assert ok1 is True and ab1 is True, (ok1, r1, ab1)
        # یک ساعت بعد در محدوده‌ی hysteresis (مثلاً ۶۵، بین exit=60 و enter=70): نباید ارسال شود
        ok2, r2, ab2 = evaluate_change_mode({"score_all": 65.0, "breadth_all": 2}, {"ts": "2026-11-17T10:00:00", "score_all": 72.0, "breadth_all": 2, "above_threshold": True}, cm_cfg, datetime(2026, 11, 17, 11, 0))
        assert ok2 is False and ab2 is True, (ok2, r2, ab2)
        # بعد از ۱۳ ساعت (>= min_interval_hours): ضربان زندگی ارسال می‌شود
        ok3, r3, _ = evaluate_change_mode({"score_all": 65.0, "breadth_all": 2}, {"ts": "2026-11-17T10:00:00", "score_all": 72.0, "breadth_all": 2, "above_threshold": True}, cm_cfg, datetime(2026, 11, 17, 23, 0))
        assert ok3 is True and r3 == "min_interval_heartbeat"

        # تست (ب): سیم تله و cooldown
        # Production rules use in_region_only=True and the synthetic WC135 row above is out of region
        # (in_me_box=0): it must NOT fire. (This was the pre-v14 selftest failure: the test expected a
        # fire although notify_config.json restricts tripwires to the region.)
        alerts0, _ = evaluate_tripwires(tmp, cfg, {}, now_utc)
        assert not any("WC135" in a for a in alerts0), alerts0
        cfg_any = {**cfg, "tripwire_in_region_only": False,
                   "tripwires": [{**r, "in_region_only": False} for r in cfg.get("tripwires") or []]}
        alerts1, st_tw = evaluate_tripwires(tmp, cfg_any, {}, now_utc)
        assert len(alerts1) == 1 and "WC135" in alerts1[0], alerts1
        alerts2, _ = evaluate_tripwires(tmp, cfg_any, st_tw, now_utc + pd.Timedelta(hours=2))
        assert alerts2 == [], "سیم تله در بازه cooldown نباید دوباره شلیک کند"

        # تست (پ): دستور /ev و /grade از chat_id غیرمجاز رد و از مجاز ثبت می‌شود
        updates_payload = {
            "ok": True,
            "result": [
                {"update_id": 101, "message": {"chat": {"id": 99999}, "text": "/ev 3 carrier هکر"}},
                {"update_id": 102, "message": {"chat": {"id": 42}, "text": "/ev 2 carrier حرکت ناوگروه آبراهام لینکلن"}},
                {"update_id": 103, "message": {"chat": {"id": 42}, "text": "/grade 2026-11-17 real تایید میدانی"}},
            ],
        }
        cmd_replies = []

        def cmd_post(url, data=None, timeout=None, proxies=None):
            if url.endswith("/getUpdates"):
                return R(200, updates_payload)
            cmd_replies.append(data)
            return R(200, {"ok": True})

        ev_test = Path(tmp) / "events.csv"
        gr_test = Path(tmp) / "alert_grades.csv"
        st_cmd = process_telegram_commands(
            token, "42", cfg, {}, events_path=ev_test, grades_path=gr_test, post=cmd_post, log_fn=lambda _: None, now_utc=now_utc
        )
        assert st_cmd["update_offset"] == 103
        ev_txt = ev_test.read_text(encoding="utf-8")
        assert "حرکت ناوگروه آبراهام لینکلن" in ev_txt and "هکر" not in ev_txt
        gr_txt = gr_test.read_text(encoding="utf-8")
        assert "2026-11-17,real,تایید میدانی" in gr_txt
        assert len(cmd_replies) == 2

        # تست فاز صفر: /target و /miss (فقط chat مجاز)؛ target جدا از events.csv نوشته می‌شود
        upd2 = {"ok": True, "result": [
            {"update_id": 104, "message": {"chat": {"id": 99999}, "text": "/target 2026-11-17 جعلی"}},
            {"update_id": 105, "message": {"chat": {"id": 42}, "text": "/target 2026-11-17 حمله‌ی موشکی تأییدشده"}},
            {"update_id": 106, "message": {"chat": {"id": 42}, "text": "/target"}},
            {"update_id": 107, "message": {"chat": {"id": 42}, "text": "/miss 2026-11-10 پهپاد به پایگاه، ربات ساکت بود"}},
            {"update_id": 108, "message": {"chat": {"id": 42}, "text": "/miss خراب"}},
        ]}
        cmd_replies.clear()

        def cmd_post2(url, data=None, timeout=None, proxies=None):
            if url.endswith("/getUpdates"):
                return R(200, upd2)
            cmd_replies.append(data)
            return R(200, {"ok": True})

        tg_test = Path(tmp) / "target_events.csv"
        st2 = process_telegram_commands(token, "42", cfg, {"update_offset": 103}, events_path=ev_test,
                                        grades_path=gr_test, target_path=tg_test, post=cmd_post2,
                                        log_fn=lambda _: None, now_utc=pd.Timestamp("2026-11-18", tz="UTC"))
        assert st2["update_offset"] == 108
        tg_txt = tg_test.read_text(encoding="utf-8")
        assert "حمله‌ی موشکی تأییدشده" in tg_txt and "جعلی" not in tg_txt
        assert "حمله‌ی موشکی" not in ev_test.read_text(encoding="utf-8")        # هدف هرگز وارد events.csv نمی‌شود
        assert "2026-11-10,miss," in gr_test.read_text(encoding="utf-8")
        assert any("ACTIVE_CONFLICT" in (r or {}).get("text", "") for r in cmd_replies)
        assert len(cmd_replies) == 4        # target موفق + target بی‌توضیح + miss موفق + miss خراب

        # تست (ت) و ضربان‌سنج: عدم افشای توکن و HEARTBEAT_URL
        hb_calls = []

        def fake_hb_get(url, timeout=10):
            hb_calls.append(url)
            if url.endswith("/fail"):
                raise TimeoutError(f"timeout reaching {url}")
            return R(200, {})

        assert ping_heartbeat(hb_secret, ok=True, get_fn=fake_hb_get) is True
        assert ping_heartbeat(hb_secret, ok=False, get_fn=fake_hb_get) is False
        assert hb_calls == [hb_secret, hb_secret + "/fail"]
        cleaned_err = clean(f"Error on {hb_secret}/fail with bot{token}", token=token, heartbeat_url=hb_secret)
        assert hb_secret not in cleaned_err and token not in cleaned_err and "ABC-secret" not in cleaned_err

        send_message(msg, token, "42", "socks5h://127.0.0.1:1080", ok_post)
        assert sent[0][0].endswith("/sendMessage") and sent[0][2]["https"].startswith("socks5h")
        try:
            tg_call(token, "sendMessage", {}, retries=1, post=leaky_post)
            raise AssertionError("باید خطا می‌داد")
        except RuntimeError as e:
            assert token not in str(e) and "ABC-secret" not in str(e), str(e)

        save_state(Path(tmp) / "st.json", summary, datetime.now())
        assert load_state(Path(tmp) / "st.json")["score_all"] == summary["score_all"]

    print("\nتست آفلاین اعلان تلگرام (شامل change_mode، سیم تله، /ev، /grade و ضربان‌سنج) موفق بود.")


def main_cli():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--find-chat-id", action="store_true")
    ap.add_argument("--no-refresh", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        return selftest()
    token, chat, proxy, _ = env()
    if args.find_chat_id:
        if not token:
            print("اول TELEGRAM_BOT_TOKEN را تنظیم کن (README_TELEGRAM.md).")
            return 2
        try:
            seen = find_chat_id(token, proxy)
        except Exception as e:  # noqa: BLE001
            print("خطا:", clean(e, token))
            return 3
        if not seen:
            print("پیامی پیدا نشد. در تلگرام ربات را باز کن، Start بزن و یک پیام برایش بفرست، بعد دوباره امتحان کن.")
            return 1
        for cid, (typ, name) in seen.items():
            print(f"شناسه‌ی چت: {cid}   ({typ}) {name}")
        print('\nبعد بزن:  setx TELEGRAM_CHAT_ID "شناسه"')
        return 0
    if args.test:
        if not (token and chat):
            print("TELEGRAM_BOT_TOKEN و TELEGRAM_CHAT_ID تنظیم نشده‌اند.")
            return 2
        try:
            send_message("✅ آزمایش: ربات شاخص تنش به این چت وصل است.", token, chat, proxy)
        except Exception as e:  # noqa: BLE001
            print("خطا:", clean(e, token))
            return 3
        print("پیام آزمایشی فرستاده شد.")
        return 0
    return run(args)


if __name__ == "__main__":
    sys.exit(main_cli() or 0)
