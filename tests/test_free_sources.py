"""Offline tests for free_sources/* collectors: parsing, missing data -> None, credential-less skip, z-input.

No real network: every HTTP call is replaced with a fake via monkeypatch."""
from __future__ import annotations

import importlib.util
import json
import logging
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from free_sources import common, diplomatic, eval_only, internet, maritime, markets, media  # noqa: E402
from free_sources import aviation  # noqa: E402
from free_sources.common import SignalResult  # noqa: E402

CRED_VARS = ["CLOUDFLARE_API_TOKEN", "FAA_NOTAM_CLIENT_ID", "FAA_NOTAM_CLIENT_SECRET", "OPENSKY_USER", "OPENSKY_PASS",
             "OPENSKY_CLIENT_ID", "OPENSKY_CLIENT_SECRET", "ACLED_KEY", "ACLED_EMAIL", "GOOGLE_TRENDS_ENABLED"]


class FakeResp:
    def __init__(self, payload=None, text="", status=200):
        self._payload, self.text, self.status_code = payload, text, status
        self.headers = {"Content-Type": "application/json"}

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """No credentials, cache/state redirected to tmp, no sleeping."""
    for v in CRED_VARS:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(common, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(maritime, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(diplomatic, "STATE_FILE", tmp_path / "state" / "travel.json")
    monkeypatch.setattr(media.time, "sleep", lambda *_: None)
    monkeypatch.setattr(common.time, "sleep", lambda *_: None)


def _no_network(*_a, **_k):
    raise AssertionError("network access attempted in an offline test")


# ----------------------------------------------------------------------------- common
def test_signal_result_none_is_unknown_not_zero():
    r = SignalResult("x", "2026-12-01", None)
    assert r.value is None and r.status == common.STATUS_UNKNOWN
    assert SignalResult("x", "2026-12-01", float("nan")).value is None
    assert SignalResult("x", "2026-12-01", True).value is None
    assert SignalResult("x", "2026-12-01", 0).value == 0.0  # a real zero stays a zero


def test_to_z_input_missing_is_nan_never_zero():
    s = common.to_z_input([1.5, None, "", float("nan"), "abc", 0], ["2026-12-0%d" % i for i in range(1, 7)])
    assert s.dtype == "float64"
    assert s.iloc[0] == 1.5 and s.iloc[5] == 0.0
    assert s.iloc[1:5].isna().all()
    assert (s.fillna(-1) != 0).sum() == 5


def test_to_z_input_rejects_bool_and_length_mismatch():
    with pytest.raises(TypeError):
        common.to_z_input([True], ["2026-12-01"])
    with pytest.raises(ValueError):
        common.to_z_input([1, 2], ["2026-12-01"])


def test_upsert_daily_writes_empty_cell_for_unknown(tmp_path):
    p = tmp_path / "sig.csv"
    common.upsert_daily(p, "2026-12-01", None)
    common.upsert_daily(p, "2026-12-02", 3.0)
    common.upsert_daily(p, "2026-12-02", None)          # later unknown keeps the known value
    lines = p.read_text().splitlines()
    assert lines == ["date,value", "2026-12-01,", "2026-12-02,3.0"]
    s = common.read_daily(p)
    assert math.isnan(s.iloc[0]) and s.iloc[1] == 3.0


def test_write_results_skips_skipped(tmp_path):
    res = common.skipped(["a"]) + [SignalResult("b", "2026-12-01", 2.0)]
    paths = common.write_results(res, tmp_path)
    assert [p.name for p in paths] == ["b.csv"] and not (tmp_path / "a.csv").exists()


def test_run_collector_never_raises(caplog):
    def boom():
        raise RuntimeError("down")
    with caplog.at_level(logging.ERROR):
        assert common.run_collector(boom, "x") == []
    assert "down" in caplog.text


def test_get_credentials_requires_all(monkeypatch):
    monkeypatch.setenv("FAA_NOTAM_CLIENT_ID", "id")
    assert common.get_credentials("FAA_NOTAM_CLIENT_ID", "FAA_NOTAM_CLIENT_SECRET") is None
    monkeypatch.setenv("FAA_NOTAM_CLIENT_SECRET", "s")
    assert common.get_credentials("FAA_NOTAM_CLIENT_ID", "FAA_NOTAM_CLIENT_SECRET") is not None


def test_http_get_raises_runtimeerror_after_retries(monkeypatch):
    monkeypatch.setattr(common.requests, "get", lambda *a, **k: (_ for _ in ()).throw(ConnectionError("x")))
    with pytest.raises(RuntimeError, match="src: request failed"):
        common.http_get("src", "http://example.invalid", retries=2, pause=0)


# ----------------------------------------------------------------------------- credential-less skip
@pytest.mark.parametrize("fn, names", [
    (lambda: internet.collect_cloudflare(), internet.CF_SIGNALS),
    (lambda: aviation.collect_faa_notams(), aviation.NOTAM_SIGNALS),
    (lambda: aviation.collect_opensky(), aviation.OPENSKY_SIGNALS),
])
def test_collectors_skip_without_credentials(monkeypatch, caplog, fn, names):
    monkeypatch.setattr(common.requests, "get", _no_network)
    with caplog.at_level(logging.WARNING):
        res = fn()
    assert [r.name for r in res] == list(names)
    assert all(r.status == "skipped" and r.value is None for r in res)
    assert "skipped: no credentials" in caplog.text


def test_acled_skips_without_credentials(monkeypatch, caplog, tmp_path):
    monkeypatch.setattr(common.requests, "get", _no_network)
    with caplog.at_level(logging.WARNING):
        out = eval_only.collect_acled(out_dir=tmp_path)
    assert out["status"] == "skipped" and "skipped: no credentials" in caplog.text
    assert not any(tmp_path.iterdir())


def test_google_trends_opt_in():
    res = media.collect_google_trends()
    assert res[0].status == "skipped" and res[0].value is None


# ----------------------------------------------------------------------------- internet
def test_parse_ioda_daily_drops_nulls():
    payload = {"data": [[{"datasource": "merit-nt", "from": 1764547200, "step": 3600, "values": [10, None, 20]},
                         {"datasource": "bgp", "from": 1764547200, "step": 300, "values": [99]}]]}
    s = internet.parse_ioda_daily(payload, "merit-nt")
    assert list(s.index.strftime("%Y-%m-%d")) == ["2025-12-01"] and s.iloc[0] == 15.0
    assert internet.parse_ioda_daily({"data": []}, "merit-nt").empty
    assert internet.parse_ioda_daily(None, "bgp").empty


def test_collect_ioda_partial_asn_is_unknown(monkeypatch):
    def fake(path, params):
        ds = params["datasource"]
        if "/asn/58224" in path:
            raise RuntimeError("down")
        return {"data": [[{"datasource": ds, "from": 1764547200, "step": 86400, "values": [5.0]}]]}
    monkeypatch.setattr(internet, "_ioda_get", fake)
    res = internet.collect_ioda(days=1, end=pd.Timestamp("2025-12-02"))
    by = {r.name: r for r in res}
    assert by["ioda_ir_telescope"].value == 5.0
    assert by["ioda_ir_asn_bgp"].value is None and by["ioda_ir_asn_bgp"].status == "unknown"


def test_parse_cf_outages_counts_ir_only():
    payload = {"success": True, "result": {"annotations": [
        {"locations": ["IR"], "startDate": "2026-12-01T05:00:00Z", "endDate": "2026-12-02T03:00:00Z"},
        {"locations": ["US"], "startDate": "2026-12-01T05:00:00Z", "endDate": "2026-12-01T06:00:00Z"}]}}
    dates = ["2026-12-01", "2026-12-02", "2026-12-03"]
    assert internet.parse_cf_outages(payload, dates) == {"2026-12-01": 1.0, "2026-12-02": 1.0, "2026-12-03": 0.0}
    assert internet.parse_cf_outages({"success": False}, dates) == {d: None for d in dates}


def test_parse_cf_timeseries():
    payload = {"success": True, "result": {"serie_0": {"timestamps": ["2026-12-01T00:00:00Z", "2026-12-01T12:00:00Z"],
                                                       "values": ["0.4", "0.6"]}}}
    s = internet.parse_cf_timeseries(payload)
    assert s.iloc[0] == pytest.approx(0.5)
    assert internet.parse_cf_timeseries({"success": True, "result": {}}).empty


# ----------------------------------------------------------------------------- maritime
def test_nga_parse_and_region_count():
    payload = {"broadcast-warn": [
        {"msgYear": 2026, "msgNumber": 101, "navArea": "9", "issueDate": "081200Z DEC 2026",
         "text": "PERSIAN GULF. HAZARD IN 26-30.00N 052-10.00E."},
        {"msgYear": 2026, "msgNumber": 102, "navArea": "9", "issueDate": "081300Z DEC 2026",
         "text": "ARABIAN SEA OFF PAKISTAN 23-00N 064-00E."},
        {"msgYear": 2026, "msgNumber": 7, "navArea": "4", "issueDate": "081300Z DEC 2026", "text": "RED SEA"}]}
    rows = maritime.parse_nga_warnings(payload)
    assert [r["id"] for r in rows] == ["2026-101", "2026-102"]
    assert rows[0]["date"] == "2026-12-08" and "persian_gulf" in rows[0]["regions"]
    assert maritime.count_new_in_regions(rows, "2026-12-08") == 1.0
    assert maritime.parse_nga_warnings({"unexpected": 1}) is None
    assert maritime.parse_nga_issue_date("garbage") is None


def test_collect_nga_unreachable_is_unknown(monkeypatch):
    monkeypatch.setattr(maritime, "http_get", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("nga: 503")))
    res = maritime.collect_nga("2026-12-08")
    assert res[0].value is None and res[0].status == "unknown"


def test_marad_parse_and_first_run_baseline():
    html = ("<html><h1>MSCI Advisories</h1><p>2026-005 Persian Gulf, Strait of Hormuz - Iranian activity</p>"
            "<p>2026-004 West Africa piracy update</p></html>")
    ids = [a["id"] for a in maritime.parse_marad_advisories(html)]
    assert ids == ["2026-005"]
    with pytest.raises(ValueError):
        maritime.parse_marad_advisories("<html>blocked</html>")
    assert maritime.new_ids(["a", "b"], set(), first_run=True) == []
    assert maritime.new_ids(["a", "b"], {"a"}, first_run=False) == ["b"]


# ----------------------------------------------------------------------------- aviation
def test_faa_notam_parse_closure():
    payload = {"items": [
        {"properties": {"coreNOTAMData": {"notam": {"id": "N1", "icaoLocation": "OIIX", "type": "N",
                                                    "text": "AIRSPACE CLSD TO ALL TRAFFIC"},
                                          "notamTranslation": [{"type": "ICAO", "formattedText": "Q) OIIX/QAFLC/IV"}]}}},
        {"properties": {"coreNOTAMData": {"notam": {"id": "N2", "icaoLocation": "OIIX", "type": "N",
                                                    "text": "TWY B LIGHTING U/S"}}}}]}
    rows = aviation.parse_faa_notams(payload)
    assert [r["closure"] for r in rows] == [True, False]
    assert aviation.parse_faa_notams({"error": "x"}) is None


def test_collect_faa_notams_with_mocked_api(monkeypatch):
    monkeypatch.setenv("FAA_NOTAM_CLIENT_ID", "id")
    monkeypatch.setenv("FAA_NOTAM_CLIENT_SECRET", "secret")
    payload = {"items": [{"properties": {"coreNOTAMData": {"notam": {"id": "N1", "type": "N", "text": "AD CLSD"}}}}]}
    monkeypatch.setattr(aviation, "http_get", lambda *a, **k: FakeResp(payload))
    r = aviation.collect_faa_notams()[0]
    assert r.status == "ok" and r.value == float(len(aviation.FIRS))


def test_opensky_parse():
    assert aviation.parse_opensky_flights([{}, {}, {}]) == 3
    assert aviation.parse_opensky_flights(None) is None
    assert aviation.parse_opensky_flights({"error": 1}) is None


# ----------------------------------------------------------------------------- diplomatic
US_XML = """<rss><channel>{}</channel></rss>"""
US_ITEM = ("<item><title>{name} - Level {lv}</title><category domain=\"Country-Tag\">{cc}</category>"
           "<category domain=\"Threat-Level\">Level {lv}: x</category><description>{desc}</description>"
           "<pubDate>Mon, 01 Dec 2026 00:00:00 GMT</pubDate></item>")


def _us_xml(levels: dict[str, int], desc="d") -> str:
    return US_XML.format("".join(US_ITEM.format(name=diplomatic.US_COUNTRIES[c], lv=lv, cc=c, desc=desc)
                                 for c, lv in levels.items()))


def test_parse_us_levels_and_fcdo():
    lv = diplomatic.parse_us_levels(_us_xml({"IR": 4, "IS": 3, "XX": 1} if False else {"IR": 4, "IS": 3}))
    assert lv["IR"]["level"] == 4 and lv["IS"]["level"] == 3 and "IZ" not in lv
    fc = diplomatic.parse_fcdo({"details": {"alert_status": ["avoid_all_but_essential_travel_to_parts",
                                                             "avoid_all_travel_to_parts"], "parts": [{"body": "x"}]}})
    assert fc["level"] == 3
    assert diplomatic.fcdo_level([]) == 1
    with pytest.raises(ValueError):
        diplomatic.parse_fcdo({"details": {}})


def test_collect_travel_first_run_unknown_then_detects_change(monkeypatch):
    levels = {"IR": 4, "IS": 3, "LE": 4, "IZ": 4}
    fcdo = {"details": {"alert_status": ["avoid_all_travel_to_whole_country"], "parts": []}}

    def fake(source, url, **k):
        return FakeResp(fcdo, text=_us_xml(levels)) if source == "travel_uk" else FakeResp(text=_us_xml(levels))
    monkeypatch.setattr(diplomatic, "http_get", fake)
    first = {r.name: r for r in diplomatic.collect_travel("2026-12-01")}
    assert first["travel_advisory_level_sum"].value == 15.0 + 16.0
    assert first["travel_advisory_changes"].value is None          # baseline, not "0 changes"
    levels["IS"] = 4
    second = {r.name: r for r in diplomatic.collect_travel("2026-12-02")}
    assert second["travel_advisory_changes"].value == 1.0


def test_collect_travel_missing_country_is_unknown(monkeypatch):
    monkeypatch.setattr(diplomatic, "http_get", lambda *a, **k: FakeResp(text=_us_xml({"IR": 4})))
    res = diplomatic.collect_travel("2026-12-01")
    assert all(r.value is None and r.status == "unknown" for r in res)


def test_rss_drawdown_and_embassy_failure_unknown(monkeypatch):
    xml = ("<rss><channel><item><title>Security Alert: Ordered Departure of non-emergency staff</title>"
           "<guid>1</guid><pubDate>Tue, 01 Dec 2026 10:00:00 GMT</pubDate></item>"
           "<item><title>Holiday hours</title><guid>2</guid><pubDate>Tue, 01 Dec 2026 11:00:00 GMT</pubDate></item>"
           "</channel></rss>")
    items = diplomatic.parse_rss_items(xml)
    assert [i["drawdown"] for i in items] == [True, False]

    def fake(source, url, **k):
        if source == "embassy_LB":
            raise RuntimeError("403")
        return FakeResp(text=xml)
    monkeypatch.setattr(diplomatic, "http_get", fake)
    by = {r.name: r for r in diplomatic.collect_official("2026-12-01")}
    assert by["dod_news_new_items"].value is not None
    assert by["embassy_alert_drawdown_flags"].value is None


# ----------------------------------------------------------------------------- markets
def test_parse_yahoo_chart_drops_null_close():
    payload = {"chart": {"result": [{"timestamp": [1764547200, 1764633600, 1764720000],
                                     "indicators": {"quote": [{"close": [3.3, None, 3.4]}]}}]}}
    s = markets.parse_yahoo_chart(payload)
    assert list(s.values) == [3.3, 3.4]
    assert markets.parse_yahoo_chart({"chart": {"result": None}}).empty


def test_brent_contract_symbol_and_spread():
    assert markets.brent_contract_symbol(pd.Timestamp("2026-12-08"), 0) == "BZG27.NYM"
    assert markets.brent_contract_symbol(pd.Timestamp("2026-12-08"), 3) == "BZK27.NYM"
    idx = pd.to_datetime(["2026-12-01", "2026-12-02"])
    assert markets.spread(pd.Series([80.0, 81.0], idx), pd.Series([78.0, 79.5], idx)) == 1.5
    assert markets.spread(pd.Series(dtype=float), pd.Series([1.0], idx[:1])) is None


def test_parse_tgju_rows():
    payload = {"data": [["a", "b", "c", "1,050,000", "e", "f", "2026/12/01"],
                        ["a", "b", "c", "-", "e", "f", "2026/12/02"],
                        ["a", "b", "c", "1,060,000", "e", "f", "not-a-date"],
                        ["short"]]}
    s = markets.parse_tgju_rows(payload)
    assert list(s.values) == [1050000.0] and s.index[0] == pd.Timestamp("2026-12-01")
    assert markets.parse_tgju_rows({}).empty


def test_tgju_quality_flags_stale_and_outlier():
    rets = [0.002 * ((-1) ** i) * (1 + (i % 3)) for i in range(30)]   # bounded, deterministic wiggle
    vals = list(1_000_000 * np.exp(np.cumsum(rets)))
    vals.append(vals[-1])            # stale
    vals.append(vals[-1] * 1.5)      # outlier jump
    s = pd.Series(vals, index=pd.date_range("2026-01-01", periods=len(vals)))
    f = markets.quality_flags(s)
    assert bool(f["stale"].iloc[-2]) and bool(f["outlier"].iloc[-1])
    assert not f["outlier"].iloc[:10].any()   # not enough history -> never flagged
    c = markets.clean_tgju(s)
    assert c.iloc[-2:].isna().all() and c.iloc[:-2].notna().all()


# ----------------------------------------------------------------------------- media
def _tg_post(pid, ts, text, ch="bbcpersian"):
    return (f'<div class="tgme_widget_message" data-post="{ch}/{pid}">'
            f'<div class="tgme_widget_message_text js-message_text" dir="auto">{text}</div>'
            f'<a class="tgme_widget_message_date"><time datetime="{ts}" class="time"></time></a></div>')


def test_parse_telegram_page():
    html = _tg_post(10, "2026-12-07T10:00:00+00:00", "حمله <b>اسرائیل</b>") + _tg_post(11, "2026-12-07T11:00:00+00:00", "x")
    posts = media.parse_telegram_page(html)
    assert [p["id"] for p in posts] == [10, 11]
    assert posts[0]["text"] == "حمله اسرائیل" and posts[0]["time"] == pd.Timestamp("2026-12-07T10:00Z")
    assert media.parse_telegram_page("<html>nothing</html>") == []


def test_count_channel_day_paginates(monkeypatch):
    pages = {None: _tg_post(20, "2026-12-08T01:00:00+00:00", "جنگ") + _tg_post(21, "2026-12-07T23:00:00+00:00", "جنگ"),
             20: _tg_post(18, "2026-12-07T09:00:00+00:00", "جنگ") + _tg_post(19, "2026-12-07T12:00:00+00:00", "سلام"),
             18: _tg_post(17, "2026-12-06T20:00:00+00:00", "جنگ")}

    def fake(source, url, params=None, **k):
        return FakeResp(text=pages[(params or {}).get("before")])
    monkeypatch.setattr(media, "http_get", fake)
    n, why = media.count_channel_day("bbcpersian", "2026-12-07", ["جنگ"], max_pages=5, pause=0)
    assert n == 2, why


def test_count_channel_day_incomplete_is_none(monkeypatch):
    monkeypatch.setattr(media, "http_get", lambda *a, **k: FakeResp(text=_tg_post(5, "2026-12-07T22:00:00+00:00", "x")))
    n, _ = media.count_channel_day("c", "2026-12-07", ["x"], max_pages=1, pause=0)
    assert n is None
    monkeypatch.setattr(media, "http_get", lambda *a, **k: FakeResp(text="<html></html>"))
    assert media.count_channel_day("c", "2026-12-07", ["x"], max_pages=1, pause=0)[0] is None


def test_telegram_config_loads():
    cfg = media.load_telegram_config()
    assert set(cfg["channels"]) == {"fa", "he"} and cfg["keywords"]["fa"] and cfg["keywords"]["he"]


def test_parse_trends_frame_drops_partial():
    df = pd.DataFrame({"a": [10, 50, 90], "b": [20, 40, 100], "isPartial": [False, False, True]},
                      index=pd.date_range("2026-12-01", periods=3))
    res = media.parse_trends_frame(df)
    assert [r.value for r in res] == [20.0, 50.0]
    assert media.parse_trends_frame(pd.DataFrame())[0].value is None


# ----------------------------------------------------------------------------- eval-only
def test_parse_acled_and_daily_counts():
    payload = {"success": True, "data": [{"event_date": "2026-12-01", "country": "Iran", "fatalities": "2"},
                                         {"event_date": "2026-12-01", "country": "Iran", "fatalities": "1"},
                                         {"event_date": "2026-12-02", "country": "Iraq", "fatalities": None}]}
    rows = eval_only.parse_acled(payload)
    df = eval_only.acled_daily_counts(rows)
    ir = df[(df["country"] == "Iran")].iloc[0]
    assert ir["events"] == 2 and ir["fatalities"] == 3
    assert eval_only.parse_acled({"success": False}) is None
    assert eval_only.parse_acled({"success": True, "data": []}) == []


def test_parse_polymarket_search():
    payload = {"events": [{"markets": [
        {"id": 1, "question": "US strike Iran by Dec 31?", "outcomes": "[\"Yes\", \"No\"]",
         "outcomePrices": "[\"0.12\", \"0.88\"]", "volume": "1000", "closed": False},
        {"id": 2, "question": "closed one", "outcomes": "[\"Yes\",\"No\"]", "outcomePrices": "[\"1\",\"0\"]", "closed": True},
        {"id": 3, "question": "Iran price?", "outcomes": "bad json", "outcomePrices": "[]", "closed": False}]}]}
    rows = eval_only.parse_polymarket_search(payload)
    assert [r["market_id"] for r in rows] == ["1", "3"]
    assert rows[0]["yes_price"] == 0.12 and rows[0]["volume"] == 1000.0
    assert rows[1]["yes_price"] is None and rows[1]["volume"] is None
    assert eval_only.parse_polymarket_search(None) == []


def test_eval_leak_guard():
    eval_only.assert_not_in_signal_pipeline({"streams": [{"name": "ok", "path": "data/free/x.csv", "source": "csv"}]})
    with pytest.raises(eval_only.EvalLeakError):
        eval_only.assert_not_in_signal_pipeline({"streams": [{"name": "bad", "path": "data/acled/acled_daily_counts.csv"}]})
    with pytest.raises(eval_only.EvalLeakError):
        eval_only.assert_not_in_signal_pipeline({"streams": [{"name": "bad", "source": "polymarket_eval"}]})


# ----------------------------------------------------------------------------- probe
def _load_script(name):
    spec = importlib.util.spec_from_file_location(f"_t_{name}", BASE / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_probe_free_sources_skip_vs_fail():
    probe = _load_script("probe_sources")
    rows = {r["name"]: r for r in probe.probe_free_sources(get_fn=lambda *a, **k: FakeResp(status=401))}
    assert len(rows) == len(probe.FREE_SOURCE_PROBES)
    assert rows["free_cloudflare_radar"]["status"] == "SKIP"
    assert "skipped: no credentials" in rows["free_faa_notam"]["detail"]
    assert rows["free_ioda_v2"]["status"] == "FAIL"   # 401 on a key-less source is a failure, not a skip
    ok = probe.probe_free_sources(get_fn=lambda *a, **k: FakeResp(status=200))
    assert all(r["status"] == "OK" for r in ok)


def test_collect_free_sources_registry_guard_passes():
    cfs = _load_script("collect_free_sources")
    assert set(cfs.GROUPS) >= {"internet", "maritime", "aviation", "diplomatic", "market", "media"}
    cfs.check_registry()
