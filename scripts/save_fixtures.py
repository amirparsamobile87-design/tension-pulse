"""scripts/save_fixtures.py — ذخیره و پایش ساختار پاسخ APIها (GDELT, Wikipedia, Yahoo, IODA)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import requests

BASE = Path(__file__).resolve().parent.parent
FIXTURES_DIR = BASE / "tests" / "fixtures"
HEADERS = {"User-Agent": "tension-index-canary/1.0 (personal research)"}

ENDPOINTS: dict[str, str] = {
    "gdelt": "https://api.gdeltproject.org/api/v2/doc/doc?query=(Iran%20AND%20Israel)&mode=timelinevol&timespan=7d&format=json",
    "wikipedia": "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/Iran/daily/20250101/20250105",
    "yahoo": "https://query1.finance.yahoo.com/v8/finance/chart/BZ=F?range=5d&interval=1d",
    "ioda": "https://api.ioda.inetintel.cc.gatech.edu/v2/signals/raw/country/IR?from=1735689600&until=1735776000&datasource=bgp",
}


def schema_paths(obj: Any, prefix: str = "", depth: int = 0, max_depth: int = 4) -> set[str]:
    out: set[str] = set()
    if depth > max_depth:
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{prefix}.{k}" if prefix else str(k)
            out.add(p)
            out |= schema_paths(v, p, depth + 1, max_depth)
    elif isinstance(obj, list) and obj:
        out |= schema_paths(obj[0], f"{prefix}[]", depth + 1, max_depth)
    return out


def fetch_json(url: str) -> Any:
    r = requests.get(url, headers=HEADERS, timeout=25)
    r.raise_for_status()
    return r.json()


def save_fixtures(fixtures_dir: Path = FIXTURES_DIR, fetcher=fetch_json) -> int:
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    failures = 0
    for name, url in ENDPOINTS.items():
        try:
            data = fetcher(url)
            out = fixtures_dir / f"{name}.json"
            out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[OK] فیکسچر «{name}» ذخیره شد: {out}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"[FAIL] دریافت «{name}» ناموفق بود: {exc}")
    return failures


def check_fixtures(fixtures_dir: Path = FIXTURES_DIR, fetcher=fetch_json) -> int:
    mismatches = 0
    for name, url in ENDPOINTS.items():
        fp = fixtures_dir / f"{name}.json"
        if not fp.exists():
            print(f"[SKIP] فیکسچر «{name}» هنوز ذخیره نشده است ({fp}).")
            continue
        try:
            saved = json.loads(fp.read_text(encoding="utf-8"))
            live = fetcher(url)
            missing = sorted(schema_paths(saved) - schema_paths(live))
            if missing:
                mismatches += 1
                print(f"[FAIL] تغییر ساختار در «{name}»! کلیدهای گم‌شده: {missing}")
            else:
                print(f"[OK] ساختار «{name}» مطابق فیکسچر است.")
        except Exception as exc:  # noqa: BLE001
            mismatches += 1
            print(f"[FAIL] خطا در بررسی «{name}»: {exc}")
    return mismatches


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    if ap.parse_args().check:
        return 1 if check_fixtures() > 0 else 0
    save_fixtures()
    return 0


if __name__ == "__main__":
    sys.exit(main())
