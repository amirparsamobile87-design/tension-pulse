"""ثبت شناسنامه اجرا (git_sha و config_hash) و بررسی پیش‌ثبت تگ مرجع."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

BASE = Path(__file__).parent


def git_sha(repo_dir: Path | None = None) -> str:
    cwd = str(repo_dir or BASE)
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=cwd, stderr=subprocess.DEVNULL, text=True
        ).strip()
        if out:
            return out
    except Exception:  # noqa: BLE001
        pass
    env_sha = os.environ.get("GITHUB_SHA", "").strip()
    return env_sha if env_sha else "unknown"


def config_hash(cfg: dict[str, Any]) -> str:
    canonical = json.dumps(cfg, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def provenance(cfg: dict[str, Any], repo_dir: Path | None = None) -> dict[str, str]:
    return {"git_sha": git_sha(repo_dir=repo_dir), "config_hash": config_hash(cfg)}


def check_tag_preregistered(
    tag_name: str | None,
    episodes: list[dict[str, Any]],
    repo_dir: Path | None = None,
) -> tuple[bool, str]:
    """بررسی می‌کند تگ مرجع وجود دارد و تاریخ commit آن قبل از شروع همه‌ی جنگ‌های ارزیابی‌شده است."""
    if not tag_name:
        return False, "تگ مرجع (backtest.reference_tag) در config تنظیم نشده است"
    if not episodes:
        return False, "هیچ جنگی برای مقایسه تعریف نشده است"
    cwd = str(repo_dir or BASE)
    try:
        iso_date = subprocess.check_output(
            ["git", "log", "-1", "--format=%cI", str(tag_name)],
            cwd=cwd, stderr=subprocess.DEVNULL, text=True,
        ).strip()
    except Exception:  # noqa: BLE001
        iso_date = ""
    if not iso_date:
        return False, f"تگ «{tag_name}» در مخزن git پیدا نشد"
    try:
        tag_day = datetime.fromisoformat(iso_date).date()
        earliest_war = min(datetime.fromisoformat(str(ep["start"])).date() for ep in episodes)
    except Exception as exc:  # noqa: BLE001
        return False, f"خطا در تفسیر تاریخ تگ یا جنگ‌ها: {exc}"
    if tag_day < earliest_war:
        return True, f"تأییدشده از روی تگ {tag_name} (تاریخ ثبت {tag_day} < شروع اولین جنگ {earliest_war})"
    return False, f"تگ {tag_name} (تاریخ {tag_day}) قبل از شروع اولین جنگ ({earliest_war}) نیست"
