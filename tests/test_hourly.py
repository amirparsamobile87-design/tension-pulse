import json

import pytest

import hourly
import lifecycle
import setup_tasks


def test_summary(monkeypatch, tmp_path):
    result = dict(
        mode="REAL_DATA",
        score=None,
        raw_score=11.9,
        day="2026-12-14",
        partial=True,
        coverage=0.177,
        failed=12,
        status="نامشخص",
        reference=None,
        finished="12:30",
    )
    monkeypatch.setattr(hourly.instant, "calculate", lambda _, budget, gdelt_interval: result.copy())
    out, summary = tmp_path / "hourly.json", tmp_path / "summary.md"
    hourly.run(out, summary)
    assert "روز معتبر در دسترس نیست" in summary.read_text(encoding="utf-8")
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["score"] is None and "raw_score" not in saved
    result.update(score=45.2, reference="2026-12-13", reference_score=41.3)
    hourly.run(out, summary)
    assert "41.3 در 2026-12-13" in summary.read_text(encoding="utf-8")
    result.update(mode="SYNTHETIC_TEST")
    with pytest.raises(ValueError):
        hourly.run(out, summary)
    assert json.loads(out.read_text(encoding="utf-8"))["score"] == 45.2


def test_schedule_and_thresholds():
    settings = lifecycle.settings({})
    assert [settings[k] for k in ("enter", "exit", "jump", "breadth_jump")] == [
        65,
        55,
        6,
        1,
    ]
    names, commands = setup_tasks.build(False)
    assert names.count("TI_Hourly") == 1
    assert "hourly" in commands[names.index("TI_Hourly")]
