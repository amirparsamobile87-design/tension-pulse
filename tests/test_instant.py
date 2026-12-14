import threading
import time

import requests

import instant
from tests.test_v14 import synth_fetcher


def test_fresh_score(tmp_path, monkeypatch):
    cfg = instant.main.load_config()
    calls = []

    def fetch(s, start, end):
        calls.append(s["name"])
        return synth_fetcher(s, start, end)

    monkeypatch.setattr(instant.main, "BASE", tmp_path)
    result = instant.calculate(lambda n, t: None, fetch=fetch, cfg=cfg)
    assert result["mode"] == "SYNTHETIC_TEST" and 0 <= result["score"] <= 100
    assert result["partial"] and result["lag"] == 0
    assert len(calls) == len(instant.main.active_sources(cfg))
    assert not list(tmp_path.iterdir())

    def sparse(s, start, end):
        if s["name"] != "gold":
            raise ValueError()
        return synth_fetcher(s, start, end)

    low = instant.calculate(lambda n, t: None, fetch=sparse, cfg=cfg)
    assert low["score"] is None and low["raw_score"] is not None
    assert low["coverage"] < 0.5 and low["failed"] > 0


def test_jobs_and_auth():
    release = threading.Event()

    def work(progress):
        progress(1, 2)
        release.wait(5)
        return {"score": 23}

    server = instant.ThreadingHTTPServer(("127.0.0.1", 0), instant.Handler)
    server.token = "testing"
    server.jobs = instant.Jobs(work)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = "http://127.0.0.1:%s/api/score" % server.server_port
    try:
        assert requests.post(url, timeout=2).status_code == 401
        headers = {"Authorization": "Bearer testing"}

        def start():
            return requests.post(url, headers=headers, timeout=2).json()["id"]

        first = start()
        assert start() == first
        release.set()
        for i in range(100):
            res = requests.get(url + "/" + first, headers=headers, timeout=2)
            if res.json()["state"] == "done":
                break
            time.sleep(0.01)
        assert res.json()["result"]["score"] == 23
        assert res.headers["Cache-Control"] == "no-store" and start() != first
    finally:
        release.set()
        server.shutdown()
        server.server_close()
