import json

import pandas as pd
import pytest

import alerts
import build_dashboard
import decompose
import notify
import observations
import scoring


@pytest.mark.parametrize("extra,label", [({}, "2026-01-01"), ({"reference_day": None}, "روز معتبر در دسترس نیست")])
def test_dashboard(tmp_path, extra, label):
    scores = tmp_path / "scores.csv"
    scores.write_text("date,score_all\n2026-01-01,10\n")
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps(dict(last_day="2026-01-01", **extra)))
    page = build_dashboard.build_dashboard(scores, summary, out_path=tmp_path / "dashboard.html")
    assert f'"reference_day": "{label}"' in page.read_text(encoding="utf-8")


def explain(rows, minimum):
    z = pd.DataFrame(rows, columns=list("abc"), index=pd.date_range("2026-01-01", periods=2))
    w = dict(a=2, b=1, c=1)
    valid = scoring.coverage(z, w) >= minimum
    return decompose.explain_scores(z, w, {n: n for n in w}, scoring.to_score(scoring.composite(z, w)),
                                    z.index[valid], minimum, dict(center=2, steepness=1))


def test_subsets():
    r = explain([[1, 1, None], [4, None, 1]], .5)
    assert r["group_dependency"]["group"] == "a"
    assert r["group_dependency"]["score"] == pytest.approx(scoring.to_score(.5))
    assert r["shared_change"]["delta"] == pytest.approx(scoring.to_score(4) - scoring.to_score(1))
    r["z_all"] = {"a": 4}
    assert "منابع مشترک" in " ".join(notify._why_today_lines(r, {"z_all": {"a": 1}}))
    low = explain([[1, 1, None], [4, None, 1]], .6)
    assert low["shared_change"]["coverage"] == .5 and low["shared_change"]["delta"] is None
    assert low["group_dependency"] is None
    assert explain([[1, None, None]] * 2, .5)["group_dependency"] is None


def test_receipts(tmp_path):
    path = tmp_path / "receipts.sqlite3"
    today = pd.Timestamp("2026-01-01")
    now = pd.Timestamp("2026-01-01T10:15Z")
    streams = [dict(name=n, publication_utc="10:00") for n in "abc"] + [dict(name="d")]
    series = pd.Series([1], index=[today])
    for s, ts in [(streams[0], now), (streams[0], now + pd.Timedelta(hours=1)),
                  (streams[1], now - pd.Timedelta(minutes=15))]:
        observations.record_receipts(path, s, series, ts)
    delay = observations.delays(path, streams, today, now)
    assert delay["sources"]["a"]["minutes"] == 15
    assert delay["counts"] == dict(unknown=1, missing=1, late=1, on_time=1)


def test_flights(tmp_path):
    day = pd.Timestamp("2026-11-01")
    assert observations.cancellations({}, day) is None
    opts = dict(enabled=True, path="demo/synthetic_flights.csv")
    f = observations.cancellations(opts, day)
    assert (f["ratio"], f["baseline"], f["scheduled"]) == (.05, .02, 120)
    assert observations.cancellations(dict(opts, min_weeks=4), day).get("ratio") is None
    path = tmp_path / "data.csv"
    for row in ("0,0", ",120", "1,2", "150,120"):
        path.write_text("date,cancelled,scheduled\n2026-10-19,1,100\n2026-10-26," + row)
        assert observations.cancellations(dict(enabled=True, path=path, min_weeks=1), day).get("ratio") is None


def test_closed_only():
    ev = alerts.evaluate(["2026-01-01", "2026-01-06", "2026-01-09"],
                         ["2026-01-02", "2026-01-10"], "2026-01-10", "issued")
    assert ev["rates"]["hit"] == dict(numerator=1, denominator=2, rate=.5)
    assert "1 از 2 اپیزود واجد شرایط در 10 روز" in alerts.describe(ev)[1]
    ev = alerts.evaluate([], [], "2026-01-10", "reconstructed")
    assert ev["rates"]["hit"]["rate"] is None and "نامشخص" in alerts.describe(ev)[1]


def test_synthetic_demo(tmp_path):
    import demo

    cards = [demo.card(i, tmp_path) for i in range(3)]
    assert all("داده‌ی ساختگی" in c and "120 پرواز" in c for c in cards)
    assert "پوشش 25%" in cards[2] and "در 2026-11-16" in cards[2]
    values = [float(c.split("<b>")[1].split("</b>")[0]) for c in cards]
    assert values[1] > values[0] + 30
