import json

import pandas as pd
import pytest

import demo
import insights
import studio


def test_studio(tmp_path):
    demo.card(1, tmp_path, studio=True)
    src = tmp_path / "out"
    dest = tmp_path / "dashboard"
    original = (src / "scores.csv").read_bytes()
    days = studio.build(src, dest, pdf=False)
    assert (src / "scores.csv").read_bytes() == original
    assert len(days) == 365
    last = days["2026-11-17"]
    assert last["score"] > 60 and last["jump"] and last["difference"] != 0
    assert last["comparable"] == 361
    assert last["percentile"] > 90
    assert all(0 <= row["quality"] <= 100 for row in days.values())
    assert days["2026-11-13"]["quality"] < last["quality"]
    assert days["2026-11-13"]["lost"]
    assert days["2026-11-14"]["returned"]
    assert days["2026-11-18"]["score"] is None
    assert "2026-11-18" not in (dest / "weekly.html").read_text(encoding="utf-8")
    assert len(pd.read_csv(dest / "comparison.csv")) == 365
    assert json.loads((dest / "app.webmanifest").read_text())["display"] == "standalone"
    assert "weekly.pdf" not in (dest / "sw.js").read_text()
    table = pd.read_csv(src / "scores.csv", index_col="date", parse_dates=True)
    table.loc[pd.Timestamp("2026-11-17"), "score_all"] = 0
    table.to_csv(src / "scores.csv")
    with pytest.raises(ValueError, match="بازسازی"):
        studio.build(src, dest, pdf=False)


def test_revisions_and_late(tmp_path):
    demo.card(1, tmp_path, studio=True)
    src = tmp_path / "out"
    path = src / "analysis.json"
    old = json.loads(path.read_text())
    old["raw"]["2026-11-17"]["demo0"] = 1
    path.write_text(json.dumps(old))
    demo.card(1, tmp_path, studio=True)
    data = json.loads(path.read_text())
    assert data["previous"]
    sm = json.loads((src / "summary.json").read_text(encoding="utf-8"))
    sm["receipt_delay"]["sources"]["demo1"] = dict(day="2026-11-17", state="late")
    table = pd.read_csv(src / "scores.csv", index_col="date", parse_dates=True)
    days = insights.analyze(data, sm, table)
    assert days["2026-11-17"]["late"] == ["demo1"]
    assert days["2026-11-17"]["revised"] == ["demo0"]
    assert "منشأ فنی" in days["2026-11-17"]["description"]
