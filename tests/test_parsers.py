"""تست پارسرهای collectors.py با فیکسچرهای tests/fixtures/."""
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import collectors

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _run_parser_with_fixture(name: str, fixture_path: Path) -> bool:
    if not fixture_path.exists():
        print(f"  SKIP test_parser_{name} (فیکسچر {fixture_path} وجود ندارد)")
        return False

    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    start, end = pd.Timestamp("2025-01-01"), pd.Timestamp("2025-01-05")

    with patch.object(collectors, "_get_json", return_value=payload), patch.object(time, "sleep", return_value=None):
        if name == "gdelt":
            s = collectors.gdelt_series("(Iran AND Israel)")
        elif name == "wikipedia":
            s = collectors.wikipedia_series("Iran", start, end)
        elif name == "yahoo":
            s = collectors.yahoo_series("BZ=F", start, end)
        elif name == "ioda":
            s = collectors.ioda_series("IR", "bgp", start, end)
        else:
            raise ValueError(name)

    assert isinstance(s, pd.Series) and len(s.dropna()) > 0
    assert isinstance(s.index, pd.DatetimeIndex)
    return True


def test_saved_fixtures(fixtures_dir: Path = FIXTURES_DIR) -> None:
    for name in ("gdelt", "wikipedia", "yahoo", "ioda"):
        _run_parser_with_fixture(name, fixtures_dir / f"{name}.json")


def test_parsers_with_mock_fixtures() -> None:
    samples = {
        "gdelt": {"timeline": [{"data": [{"date": "20250101T000000Z", "value": 1.25}, {"date": "20250102T000000Z", "value": 2.50}]}]},
        "wikipedia": {"items": [{"timestamp": "2025010100", "views": 12000}, {"timestamp": "2025010200", "views": 15500}]},
        "yahoo": {"chart": {"result": [{"timestamp": [1735689600, 1735776000], "indicators": {"quote": [{"close": [74.5, 76.1]}]}}]}},
        "ioda": {"data": [[{"datasource": "bgp", "from": 1735689600, "step": 3600, "values": [100.0, 98.5, None, 97.0]}]]},
    }
    with tempfile.TemporaryDirectory() as tmp:
        td = Path(tmp)
        for name, data in samples.items():
            fp = td / f"{name}.json"
            fp.write_text(json.dumps(data), encoding="utf-8")
            assert _run_parser_with_fixture(name, fp) is True


if __name__ == "__main__":
    test_saved_fixtures()
    test_parsers_with_mock_fixtures()
    print("OK: test_parsers passed.")
