from datetime import date, timedelta
from types import SimpleNamespace

import requests
import pytest

import public_data as p

TODAY = date(2026, 12, 14)


def response(data):
    return lambda *a, **kwargs: SimpleNamespace(json=lambda: data, content=data)


def test_portwatch_filter_and_date():
    data = {
        "features": [
            {
                "attributes": dict(
                    portid="chokepoint6", portname=name, date=day, n_total=n
                )
            }
            for name, day, n in [
                ("Other", "2026-12-13", 99),
                ("Strait of Hormuz", "2026-12-14", 3),
                ("Strait of Hormuz", "2026-12-06", 0),
            ]
        ]
    }
    assert p.portwatch(response(data), TODAY) == (date(2026, 12, 6), 0)


def test_aggregate_samples_and_missing():
    sample = {
        "result": [dict(measurement_start_day="2026-12-13", measurement_count=22)]
    }
    assert p.ooni(response(sample), TODAY)[1] == 22
    stats = {
        "data": {"stats": [dict(stats_date="2026-12-13T00:00:00", v4_prefixes_ris=5)]}
    }
    assert p.ripe(response(stats), TODAY)[1] == 5
    with pytest.raises(ValueError):
        p.ooni(response({"result": []}), TODAY)


def test_rss_and_airport():
    item = (
        b"<item><guid>A</guid><pubDate>Sun, 13 Dec 2026 10:00:00 GMT</pubDate></item>"
    )
    assert (
        p.bbc(response(b"<rss><channel>" + 2 * item + b"</channel></rss>"), TODAY)[1]
        == 1
    )
    rows = b"STATE_NAME,FLT_DATE,FLT_TOT_1\nTurkey,2026-12-13,5\nTurkey,2026-12-13,10\nOther,2026-12-13,42\n"
    assert p.aviation(response(rows), TODAY)[1] == 15


def test_cache_honesty(tmp_path):
    def offline(*a, **kw):
        raise requests.Timeout()

    assert p.read_one("ooni", TODAY, tmp_path, offline)["value"] is None
    get = response(
        {"result": [dict(measurement_start_day="2026-12-13", measurement_count=7)]}
    )
    assert p.read_one("ooni", TODAY, tmp_path, get)["state"] == "fresh"
    assert p.read_one("ooni", TODAY, tmp_path, offline)["state"] == "cached"
    previous = p.read_one("ooni", TODAY + timedelta(days=1), tmp_path, offline)
    assert previous["lag"] == 2 and previous["state"] == "previous"
    assert "دریافت ناموفق" in p.display(previous)
