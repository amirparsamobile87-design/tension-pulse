"""Offline tests for adsb_airlift.py sub-signals and scripts/backfill_adsb_lol.py helpers."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pandas as pd
import pytest

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import adsb_airlift as al  # noqa: E402

DAY = pd.Timestamp("2026-12-01")


@pytest.fixture(scope="module")
def cfg():
    return al.load_airlift_cfg()


def _row(ts, hx, lat, lon, cls="", typ="", alt=30000, gs=420, track=90):
    return {"ts_utc": ts, "hex": hx, "callsign": "", "type": typ, "cls": cls, "evidence": "hex+type" if cls else "",
            "lat": lat, "lon": lon, "alt_baro": alt, "gs": gs, "track": track}


def _background(n=6, day="2026-12-01"):
    """n distinct US-hex aircraft in every 6-h window -> coverage OK when n >= threshold."""
    return [_row(f"{day}T{h:02d}:30:00Z", f"ae1{i:03d}", 50.0, 10.0) for i in range(n) for h in (1, 7, 13, 19)]


# ----------------------------------------------------------------------------- classification
def test_hex_range(cfg):
    assert al.is_us_mil_hex("AE0000", cfg) and al.is_us_mil_hex("~afffff", cfg)
    assert not al.is_us_mil_hex("adffff", cfg) and not al.is_us_mil_hex("B00000", cfg)
    assert not al.is_us_mil_hex("xyz", cfg) and not al.is_us_mil_hex(None, cfg)


def test_classify_requires_hex_and_type(cfg):
    assert al.classify_airlift({"hex": "ae01ce", "t": "C17"}, cfg) == ("airlift", "hex+type")
    assert al.classify_airlift({"hex": "ae01ce", "t": "KC46", "flight": "IRON12"}, cfg) == ("tanker", "hex+type+callsign")
    assert al.classify_airlift({"hex": "ae01ce", "t": "", "flight": "RCH123"}, cfg) == (None, "callsign_only")
    assert al.classify_airlift({"hex": "4b1234", "t": "C17", "flight": "RCH1"}, cfg)[0] is None   # non-US hex
    assert al.classify_airlift({"hex": "ae01ce", "t": "F16"}, cfg) == (None, "")


def test_geofence_nm(cfg):
    inc = cfg["transit_bases"]["Incirlik"]
    assert al.in_geofence_nm(inc["lat"], inc["lon"], inc)
    assert al.in_geofence_nm(inc["lat"] + 0.4, inc["lon"], inc)        # ~24 nm
    assert not al.in_geofence_nm(inc["lat"] + 0.6, inc["lon"], inc)    # ~36 nm
    assert al.haversine_nm(0, 0, 1, 0) == pytest.approx(60.0, rel=0.01)
    assert al.near_transit_base(inc["lat"], inc["lon"], cfg) == "Incirlik"


def test_sample_rows_keeps_only_us_hex_with_position(cfg):
    ac = [{"hex": "ae01ce", "t": "C17", "lat": 33.0, "lon": 44.0}, {"hex": "ae01cf", "t": "C17"},
          {"hex": "4b1234", "t": "C17", "lat": 33.0, "lon": 44.0}]
    rows = al.sample_rows(ac, cfg, DAY)
    assert [r["hex"] for r in rows] == ["ae01ce"] and rows[0]["cls"] == "airlift"


def test_parse_readsb_trace(cfg):
    obj = {"icao": "ae1234", "timestamp": DAY.timestamp(), "t": "C17",
           "trace": [[0, 33.0, 44.0, 30000, 400, 90, 0, 0, {"flight": "RCH123 "}],
                     [60, 33.1, 44.1, "ground", 10, 90], [120, None, None, 0, 0, 0]]}
    rows = al.parse_readsb_trace(obj, cfg)
    assert len(rows) == 2 and rows[0]["evidence"] == "hex+type+callsign" and rows[1]["callsign"] == "RCH123"
    assert rows[1]["ts_utc"] == "2026-12-01T00:01:00Z"
    assert al.parse_readsb_trace({"icao": "4b1234", "trace": [[0, 1, 1, 0, 0, 0]]}, cfg) == []
    assert al._alt_ft("ground") == 0.0 and al._alt_ft(None) is None


# ----------------------------------------------------------------------------- daily signals
def test_coverage_loss_makes_every_signal_unknown(cfg):
    rows = _background(n=3) + [_row("2026-12-01T10:00:00Z", "ae0001", 33.0, 40.0, cls="airlift", typ="C17")]
    daily = al.compute_daily(al.prepare(pd.DataFrame(rows)), cfg)
    assert bool(daily.loc[DAY, "coverage_loss"]) and daily.loc[DAY, "min_6h_aircraft"] == 3
    assert all(daily.loc[DAY, s] is None for s in al.SIGNALS)


def test_inbound_crossing_and_unique_airframes(cfg):
    rows = _background() + [
        _row("2026-12-01T10:00:00Z", "ae0001", 45.0, 20.0, cls="airlift", typ="C17"),   # outside geofence
        _row("2026-12-01T11:00:00Z", "ae0001", 33.0, 40.0, cls="airlift", typ="C17"),   # inside -> inbound
        _row("2026-12-01T12:00:00Z", "ae0002", 33.5, 41.0, cls="airlift", typ="C5M"),   # first sample inside: no crossing
    ]
    daily = al.compute_daily(al.prepare(pd.DataFrame(rows)), cfg)
    d = daily.loc[DAY]
    assert not bool(d["coverage_loss"])
    assert d["airlift_inbound"] == 1 and d["airlift_unique_airframes"] == 2
    assert d["airlift_direction_imbalance_3d"] is None          # < 3 days of history -> unknown, not 0
    assert d["airlift_unusual_base"] is None                    # no 60-day baseline yet


def test_tanker_orbit_and_coronet(cfg):
    orbit = [_row(f"2026-12-01T14:{m:02d}:00Z", "ae0100", 31.0, 50.0, cls="tanker", typ="K35R", gs=300, track=t)
             for m, t in ((0, 0), (12, 90), (24, 180), (36, 270))]
    coronet = [_row("2026-12-01T03:00:00Z", "ae0200", 45.0, -10.0, cls="tanker", typ="KC46", track=80),
               _row("2026-12-01T04:00:00Z", "ae0200", 46.0, 5.0, cls="tanker", typ="KC46", track=85)]
    daily = al.compute_daily(al.prepare(pd.DataFrame(_background() + orbit + coronet)), cfg)
    assert daily.loc[DAY, "airlift_tanker_orbit"] == 1
    assert daily.loc[DAY, "airlift_tanker_coronet"] == 1


def test_imbalance_needs_full_window(cfg):
    rows = []
    for k in range(3):
        day = (DAY + pd.Timedelta(days=k)).strftime("%Y-%m-%d")
        rows += _background(day=day)
        rows += [_row(f"{day}T10:00:00Z", f"ae00{k}1", 45.0, 20.0, cls="airlift", typ="C17"),
                 _row(f"{day}T11:00:00Z", f"ae00{k}1", 33.0, 40.0, cls="airlift", typ="C17")]
    daily = al.compute_daily(al.prepare(pd.DataFrame(rows)), cfg)
    assert daily["airlift_direction_imbalance_3d"].tolist() == [None, None, 3.0]
    assert all(v is None for v in daily["airlift_direction_imbalance_7d"])


def test_write_daily_leaves_unknown_empty(cfg, tmp_path):
    daily = al.compute_daily(al.prepare(pd.DataFrame(_background(n=2))), cfg)
    al.write_daily(daily, tmp_path)
    lines = (tmp_path / "airlift_inbound.csv").read_text().splitlines()
    assert lines == ["date,value", "2026-12-01,"]


# ----------------------------------------------------------------------------- backfill helpers
def _backfill():
    spec = importlib.util.spec_from_file_location("_t_backfill", BASE / "scripts" / "backfill_adsb_lol.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_availability_from_releases():
    bf = _backfill()
    rel = [{"tag_name": "v2025.06.13-planes-readsb-prod-0",
            "assets": [{"name": "v2025.06.13-planes-readsb-prod-0.tar.aa", "size": 2_000_000_000,
                        "browser_download_url": "u1"},
                       {"name": "v2025.06.13-planes-readsb-prod-0.tar.ab", "size": 500_000_000,
                        "browser_download_url": "u2"}]},
           {"tag_name": "v2025.06.14-planes-readsb-staging-0", "assets": []},
           {"tag_name": "v2025.06.15-planes-readsb-prod-0", "assets": [{"name": "readme.txt", "size": 1}]}]
    av = bf.availability_from_releases(rel)
    assert list(av) == ["2025-06-13"] and av["2025-06-13"]["size_bytes"] == 2_500_000_000


def test_has_history_decision():
    bf = _backfill()
    ok = [{"window": "W1", "ratio": 0.2}, {"window": "war_a", "ratio": 1.0}, {"window": "war_b", "ratio": 0.9}]
    assert bf.has_history_decision(ok) is None                                        # pending until processed
    assert bf.has_history_decision(ok, {"war_a": 0.8, "war_b": 0.75}) is True
    assert bf.has_history_decision(ok, {"war_a": 0.8, "war_b": 0.5}) is False
    assert bf.has_history_decision([{"window": "war_a", "ratio": 0.5}]) is False
    assert bf.has_history_decision([]) is False


def test_war_windows_from_config():
    w = _backfill().war_windows()
    assert w["war_2025_06"][0] == "2025-06-13" and w["war_2026_02"][0] == "2026-02-28"
