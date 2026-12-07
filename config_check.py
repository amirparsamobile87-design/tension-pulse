"""اعتبارسنجی فایل پیکربندی (config.json) با پایتون استاندارد و پیام‌های فارسی."""
from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from typing import Any

BASE = Path(__file__).parent
KNOWN_SOURCES = {"gdelt", "wikipedia", "yahoo", "csv", "events", "firms", "ioda", "prediction_market"}
KNOWN_STREAM_KEYS = {
    "name", "group", "source", "direction", "weight", "enabled", "history",
    "symbol", "vs_symbol", "transform", "article", "project", "smooth", "mode",
    "query", "timespan", "use_startdatetime", "country", "datasource", "path",
    "min_scale", "window", "bbox", "days", "key_env", "baseline",
    "market_id", "api_url", "_spread_precomputed", "notes", "description", "calendar", "weekmask", "role",
    "has_history",  # free-sources PR: true/false/null (null = not yet verified)
}
AUTO_LOGGER_CSVS = {
    "data/adsb_logistics.csv", "data/adsb_combat.csv", "data/adsb_tanker_orbit.csv",
    "data/gnss_degraded.csv", "data/airspace_traffic.csv",
    "data/hormuz_traffic.csv", "data/hormuz_tanker_ratio.csv", "data/gulf_hormuz_gap.csv",
}


def _valid_date(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    try:
        datetime.strptime(val, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def collect_warnings(cfg: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    if not isinstance(cfg, dict) or not isinstance(cfg.get("streams"), list):
        return warnings
    for idx, st in enumerate(cfg["streams"]):
        if not isinstance(st, dict):
            continue
        label = f"منبع «{st['name']}»" if st.get("name") else f"منبع شماره {idx + 1}"
        for k in st:
            if k not in KNOWN_STREAM_KEYS:
                warnings.append(f"هشدار در {label}: کلید ناشناخته «{k}» (احتمال غلط تایپی).")
    return warnings


def validate_config(
    cfg: dict[str, Any],
    base_dir: Path | None = None,
    check_csv_exists: bool = True,
    require_streams: bool = True,
    skip_auto_logger_csvs: bool = False,
) -> list[str]:
    errors: list[str] = []
    root = Path(base_dir) if base_dir else BASE

    if not isinstance(cfg, dict):
        return ["ساختار اصلی config باید یک شیء JSON (dict) باشد."]

    streams = cfg.get("streams")
    if streams is None and not require_streams:
        streams = []
    elif not isinstance(streams, list) or (require_streams and len(streams) == 0):
        errors.append("کلید «streams» باید فهرستی غیرخالی از منابع باشد.")
        streams = []

    seen_names: set[str] = set()
    for idx, st in enumerate(streams):
        if not isinstance(st, dict):
            errors.append(f"منبع شماره {idx + 1}: ساختار منبع باید dict باشد.")
            continue
        raw_name = st.get("name")
        label = f"منبع «{raw_name}»" if raw_name else f"منبع شماره {idx + 1}"

        if not isinstance(raw_name, str) or not raw_name.strip():
            errors.append(f"{label} (کلید «name»): نام منبع باید رشته‌ی غیرخالی باشد.")
        elif raw_name in seen_names:
            errors.append(f"{label} (کلید «name»): نام منبع تکراری است.")
        else:
            seen_names.add(raw_name)

        direction = st.get("direction")
        if isinstance(direction, bool) or direction not in (1, -1):
            errors.append(f"{label} (کلید «direction»): مقدار {direction!r} نامعتبر است؛ فقط 1 یا -1 مجاز است.")

        group = st.get("group")
        if not isinstance(group, str) or not group.strip():
            errors.append(f"{label} (کلید «group»): گروه منبع باید رشته‌ی غیرخالی باشد.")

        src = st.get("source")
        if src not in KNOWN_SOURCES:
            errors.append(
                f"{label} (کلید «source»): نوع منبع {src!r} ناشناخته است. مقادیر مجاز: {sorted(KNOWN_SOURCES)}"
            )

        weight = st.get("weight", 1.0)
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight < 0:
            errors.append(f"{label} (کلید «weight»): وزن باید عدد نامنفی باشد (مقدار فعلی: {weight!r}).")

        enabled = bool(st.get("enabled", True))
        if src == "csv" and enabled:
            p_str = st.get("path")
            if not isinstance(p_str, str) or not p_str.strip():
                errors.append(f"{label} (کلید «path»): برای منبع csv فعال باید مسیر فایل مشخص شود.")
            elif check_csv_exists and not (skip_auto_logger_csvs and p_str in AUTO_LOGGER_CSVS):
                p = Path(p_str)
                if not p.is_absolute():
                    p = root / p
                if not p.exists():
                    errors.append(f"{label} (کلید «path»): فایل CSV در مسیر «{p_str}» وجود ندارد.")

    episodes = cfg.get("episodes", [])
    if not isinstance(episodes, list):
        errors.append("کلید «episodes» باید فهرست باشد.")
    else:
        for idx, ep in enumerate(episodes):
            ep_name = ep.get("name", f"اپیزود {idx + 1}") if isinstance(ep, dict) else f"اپیزود {idx + 1}"
            if not isinstance(ep, dict):
                errors.append(f"{ep_name}: ساختار اپیزود نامعتبر است.")
                continue
            if not _valid_date(ep.get("start")):
                errors.append(f"{ep_name} (کلید «start»): تاریخ شروع نامعتبر است ({ep.get('start')!r}).")
            if ep.get("end") is not None and not _valid_date(ep.get("end")):
                errors.append(f"{ep_name} (کلید «end»): تاریخ پایان نامعتبر است ({ep.get('end')!r}).")

    tgt = cfg.get("target")
    if tgt is not None:
        if not isinstance(tgt, dict):
            errors.append("کلید «target» باید dict باشد.")
        else:
            for k in ("horizon_days", "conflict_calm_days"):
                v = tgt.get(k, 1)
                if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                    errors.append(f"target (کلید «{k}»): باید عدد صحیح ≥ ۱ باشد (مقدار فعلی: {v!r}).")

    extra = cfg.get("extra_events", [])
    if extra is not None:
        if not isinstance(extra, list):
            errors.append("کلید «extra_events» باید فهرست باشد.")
        else:
            for idx, ev in enumerate(extra):
                ev_name = ev.get("name", f"رویداد اضافه {idx + 1}") if isinstance(ev, dict) else f"رویداد اضافه {idx + 1}"
                if not isinstance(ev, dict):
                    errors.append(f"{ev_name}: ساختار رویداد اضافه نامعتبر است.")
                    continue
                d_val = ev.get("date") or ev.get("start")
                if not _valid_date(d_val):
                    errors.append(f"{ev_name} (کلید «date»): تاریخ نامعتبر است ({d_val!r}).")

    return errors


def assert_valid_config(
    cfg: dict[str, Any],
    base_dir: Path | None = None,
    check_csv_exists: bool = True,
    require_streams: bool = True,
    skip_auto_logger_csvs: bool = False,
) -> list[str]:
    warnings = collect_warnings(cfg)
    for w in warnings:
        print(f"⚠️ {w}")
    errors = validate_config(
        cfg,
        base_dir=base_dir,
        check_csv_exists=check_csv_exists,
        require_streams=require_streams,
        skip_auto_logger_csvs=skip_auto_logger_csvs,
    )
    if errors:
        raise ValueError("خطا در پیکربندی (config.json):\n- " + "\n- ".join(errors))
    return warnings


def selftest() -> None:
    cfg_typo = {
        "episodes": [{"name": "w1", "start": "2025-06-13"}],
        "streams": [{"name": "s1", "source": "yahoo", "group": "market", "direction": -1, "directon": -1, "weight": 1.0}],
    }
    assert validate_config(cfg_typo, check_csv_exists=False) == []
    assert any("directon" in w for w in collect_warnings(cfg_typo))

    cfg_bad = {
        "episodes": [{"name": "w1", "start": "2025-06-13"}],
        "streams": [{"name": "s1", "source": "yahoo", "group": "market", "direction": 2, "weight": 1.0}],
    }
    errs = validate_config(cfg_bad, check_csv_exists=False)
    assert any("s1" in e and "direction" in e for e in errs)
    print("OK: config_check selftest passed.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    if ap.parse_args().selftest:
        selftest()
