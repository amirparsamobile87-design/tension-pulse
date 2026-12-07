"""Regression guard: existing weights / registered protocol parameters are unchanged and every new signal
enters as explanatory with weight 0 (PROTOCOL.md Phase Zero). Compares against a snapshot taken before the
free-sources branch — never regenerate the snapshot to make this test pass."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import config_check  # noqa: E402
from free_sources import eval_only  # noqa: E402

SNAP = json.loads((BASE / "tests" / "fixtures" / "signal_weights_snapshot.json").read_text(encoding="utf-8"))
CFG = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
ADSB = json.loads((BASE / "adsb_config.json").read_text(encoding="utf-8"))
STREAMS = {s["name"]: s for s in CFG["streams"]}
NEW = [s for s in CFG["streams"] if s["name"] not in SNAP["streams"]]
# the snapshot stores *effective* values (main.py defaults for keys a stream omits)
DEFAULTS = {"enabled": True, "weight": 1.0, "history": True, "direction": 1}


def eff(stream: dict, key: str):
    return stream.get(key, DEFAULTS.get(key))


NEW_GROUPS = {"internet", "maritime", "aviation", "diplomatic", "market", "media", "military_logistics"}


@pytest.mark.parametrize("name", sorted(SNAP["streams"]))
def test_existing_stream_unchanged(name):
    assert name in STREAMS, f"existing stream {name} was removed"
    cur = STREAMS[name]
    for k, v in SNAP["streams"][name].items():
        assert eff(cur, k) == v, f"{name}.{k} changed: {v!r} -> {eff(cur, k)!r}"


def test_protocol_parameters_unchanged():
    for k, v in SNAP["protocol"].items():
        assert CFG.get(k) == v, f"protocol parameter {k} changed"


def test_adsb_categories_and_params_unchanged():
    for cat, snap in SNAP["adsb_categories"].items():
        for k, v in snap.items():
            assert ADSB["categories"][cat].get(k) == v, f"adsb category {cat}.{k} changed"
    for k, v in SNAP["adsb_params"].items():
        assert ADSB[k] == v


def test_new_streams_are_explanatory_weight_zero():
    assert len(NEW) >= 20
    for s in NEW:
        assert s["weight"] == 0.0, s["name"]
        assert s["role"] == "explanatory", s["name"]
        assert s["enabled"] is False, s["name"]
        assert "has_history" in s and s["has_history"] in (True, False, None), s["name"]
        assert s["history"] is bool(s["has_history"]), s["name"]   # unknown history never counts as history
        assert s["group"] in NEW_GROUPS, s["name"]


def test_airlift_signals_registered_without_history():
    import adsb_airlift
    for name in adsb_airlift.SIGNALS:
        s = STREAMS[name]
        assert s["group"] == "military_logistics" and s["weight"] == 0.0 and s["has_history"] is None


def test_eval_only_sources_not_in_signal_pipeline():
    eval_only.assert_not_in_signal_pipeline(CFG)


def test_config_still_valid():
    assert config_check.validate_config(CFG, check_csv_exists=False) == []
    assert config_check.collect_warnings(CFG) == []


def test_enabled_weight_sum_unchanged():
    before = sum(v["weight"] for v in SNAP["streams"].values() if v["enabled"])
    after = sum(eff(s, "weight") for s in CFG["streams"] if eff(s, "enabled"))
    assert after == pytest.approx(before)
