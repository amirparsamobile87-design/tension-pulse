import pandas as pd
import pytest
import requests

import collectors
import instant
import hourly


def test_incremental(tmp_path, monkeypatch):
    end = pd.Timestamp("2026-12-14")
    stream = dict(source="ioda", name="network", datasource="bgp")
    calls = []

    def fetch(s, start, stop):
        calls.append((start, stop))
        return pd.Series(1.0, index=pd.date_range(start, stop))

    def load(day):
        return instant.live_series(
            stream, end - pd.Timedelta(days=1385), day, tmp_path, 7, 60
        )

    monkeypatch.setattr(collectors, "fetch_stream", fetch)
    assert len(load(end)) == 90
    assert len(load(end + pd.Timedelta(days=1))) == 90
    assert calls[-1][0] == end - pd.Timedelta(days=7)
    stream["datasource"] = "ping-slash24"
    load(end)
    assert calls[-1][0] == end - pd.Timedelta(days=89)

    def offline(*args):
        raise requests.Timeout()

    monkeypatch.setattr(collectors, "fetch_stream", offline)
    with pytest.raises(requests.Timeout):
        load(end)
    monkeypatch.setattr(collectors, "fetch_stream", fetch)
    assert len(load(end)) == 90
    assert calls[-1][0] == end - pd.Timedelta(days=7)


def test_pacing_and_retry(monkeypatch):
    clock = [100.0]
    starts = []
    monkeypatch.setattr(collectors, "_next_gdelt", 0.0)
    monkeypatch.setattr(collectors.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        collectors.time, "sleep", lambda n: clock.__setitem__(0, clock[0] + n)
    )

    def get(*args, **kwargs):
        starts.append(clock[0])
        r = requests.Response()
        r.status_code = 429 if len(starts) == 1 else 200
        r.headers["Retry-After"] = "14"
        r._content = b"{}"
        return r

    monkeypatch.setattr(requests, "get", get)
    for _ in range(2):
        collectors._get_json(collectors.GDELT_API)
    assert starts == [100, 114, 124]
    with collectors.fetch_deadline(128), pytest.raises(TimeoutError):
        collectors._get_json(collectors.GDELT_API)
    assert len(starts) == 3


def test_redacted_error(monkeypatch):
    def get(*args, **kwargs):
        r = requests.Response()
        r.status_code = 503
        raise requests.HTTPError("sensitive URL", response=r)

    monkeypatch.setattr(requests, "get", get)
    with pytest.raises(RuntimeError) as err:
        collectors._get_json("https://example.org", retries=1)
    assert instant.failure_code(err.value) == "http_503"
    result = dict(
        score=None,
        partial=True,
        day="2026-12-14",
        coverage=0.17,
        failed=12,
        status="نامشخص",
        finished="12:30",
        reference=None,
        diagnostics={"gdelt": {"http_503": 5}},
    )
    assert "http_503 (5)" in hourly.report(result)


def test_hourly_spacing_is_scoped(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(collectors, "_next_gdelt", 0.0)
    monkeypatch.setattr(collectors.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        collectors.time, "sleep", lambda n: clock.__setitem__(0, clock[0] + n)
    )
    with collectors.fetch_deadline(520, gdelt_interval=30):
        collectors._pace_gdelt()
        collectors._pace_gdelt()
        assert clock[0] == 130
        collectors._defer_gdelt(50)
        collectors._pace_gdelt()
        assert clock[0] == 180
    collectors._pace_gdelt()
    collectors._pace_gdelt()
    assert clock[0] == 220
