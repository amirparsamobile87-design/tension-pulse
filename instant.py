"""Private on-demand rescoring. No published report or snapshot writes."""

import argparse
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pandas as pd
import requests

import collectors
import main
import public_data
import timeutil

POOL = ThreadPoolExecutor(max_workers=12)


def live_series(source, start, end, cache_dir, refresh, baseline):
    kind = source["source"]
    if kind == "ioda":
        # The on-demand score needs recent baseline observations, not the full backtest.
        start = max(start, end - pd.Timedelta(days=max(baseline + 7, 89)))
    signature = hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()[
        :16
    ]
    folder = Path(cache_dir) / signature if cache_dir else None
    return collectors.fetch_with_cache(
        source,
        start,
        end,
        fetcher=collectors.fetch_stream,
        cache_dir=folder,
        refresh_days=refresh,
    )


def failure_code(exc):
    while exc.__cause__ is not None:
        exc = exc.__cause__
    if isinstance(exc, FileNotFoundError):
        return "missing_file"
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return f"http_{exc.response.status_code}"
    if isinstance(exc, (TimeoutError, requests.Timeout)):
        return "timeout"
    if isinstance(exc, requests.ConnectionError):
        return "connection"
    if isinstance(exc, (ValueError, KeyError, IndexError)):
        return "invalid_data"
    return "failed"


def calculate(progress, fetch=None, cfg=None, budget=90, gdelt_interval=10):
    cfg = main.load_config() if cfg is None else cfg.copy()
    options = cfg.get("cache") or {}
    cache_dir = (
        main.BASE / "data" / "hourly-cache" if options.get("enabled", True) else None
    )
    cfg.update(studio={"enabled": False})
    failures = {}
    streams = [s for s in cfg["streams"] if s.get("enabled", True)]
    today = timeutil.utc_now().tz_localize(None).normalize()
    context = (
        public_data.start(today.date(), cache_dir)
        if fetch is None and cache_dir
        else {}
    )
    progress(0, len(streams))
    pending = {}
    ready = {}
    lock = threading.Lock()
    pool = POOL
    deadline = time.monotonic() + budget

    def receive(source, start, end):
        if time.monotonic() >= deadline:
            raise TimeoutError()
        try:
            if fetch is not None:
                return fetch(source, start, end)
            with collectors.fetch_deadline(deadline, gdelt_interval):
                return live_series(
                    source,
                    start,
                    end,
                    cache_dir,
                    int(options.get("refresh_days", 7)),
                    int(cfg["baseline_days"]),
                )
        finally:
            with lock:
                progress(1, len(streams))

    def batch(stream, start, end):
        # main supplies the exact baseline bounds and applies the normal failure policy.
        if not pending:
            for item in streams:
                copy = dict(item)
                pending[item["name"]] = pool.submit(receive, copy, start, end), copy
            done, _ = wait(
                [pair[0] for pair in pending.values()],
                timeout=max(0, deadline - time.monotonic()),
            )
            ready.update({k: v for k, v in pending.items() if v[0] in done})
        if stream["name"] not in ready:
            failures[stream["name"]] = "timeout"
            raise TimeoutError("source deadline")
        future, fetched = ready[stream["name"]]
        stream.update(fetched)
        try:
            return future.result()
        except Exception as exc:
            failures[stream["name"]] = failure_code(exc)
            raise

    try:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            main.run(
                cfg,
                fetcher=batch,
                today=today,
                outdir=out,
                logdir=out,
                record=False,
                mode="SYNTHETIC_TEST" if fetch else "REAL_DATA",
                prev_summary={},
            )
            sm = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    finally:
        for future, _ in pending.values():
            future.cancel()
    state = sm["status"]
    providers = {s["name"]: s["source"] for s in streams}
    diagnostics = {}
    for h in sm["health"]:
        name = h["name"]
        reason = failures.get(name, h["state"])
        if reason == "ok" and h["last_date"] != sm["date"]:
            reason = "prior_day"
        counts = diagnostics.setdefault(providers[name], {})
        counts[reason] = counts.get(reason, 0) + 1
    return dict(
        diagnostics=diagnostics,
        public_context=public_data.finish(context),
        mode=sm["data_mode"],
        finished=timeutil.fmt_tehran(timeutil.utc_now()),
        day=sm["last_day"],
        partial=not state["last_day_complete"],
        coverage=sm["coverage_all"],
        status=state["label"],
        raw_score=sm["score_all"],
        score=sm["score_all"] if state["state"] != "unknown" else None,
        reference=sm["reference_day"],
        reference_score=sm["score_reference_day"],
        failed=len(state["failed_sources"]),
        lag=state["data_lag_days"],
    )


class Jobs:
    def __init__(self, run=calculate):
        self.lock = threading.Lock()
        self.run = run
        self.jobs = {}

    def start(self):
        with self.lock:
            for job in self.jobs.values():
                if job["state"] == "running":
                    return job.copy()
            key = secrets.token_hex(16)
            job = dict(
                id=key,
                state="running",
                received=0,
                total=0,
                requested=timeutil.fmt_tehran(timeutil.utc_now()),
            )
            self.jobs[key] = job
            if len(self.jobs) > 16:
                self.jobs.pop(next(iter(self.jobs)))
            threading.Thread(target=self.worker, args=(job,), daemon=True).start()
            return job.copy()

    def worker(self, job):
        def progress(n, total):
            with self.lock:
                if job["state"] == "running":
                    job.update(received=job["received"] + n, total=total)

        try:
            result = self.run(progress)
        except Exception as exc:
            print("Score unavailable:", type(exc).__name__, flush=True)
            with self.lock:
                job.update(state="failed")
        else:
            with self.lock:
                job.update(state="done", result=result)

    def get(self, key):
        with self.lock:
            return self.jobs.get(key, {}).copy()


class Handler(SimpleHTTPRequestHandler):
    def authorized(self):
        token = self.server.token
        if token:
            return hmac.compare_digest(
                self.headers.get("Authorization", "").encode(),
                ("Bearer " + token).encode(),
            )
        return self.headers.get("X-Pulse") == "1"

    def reply(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/api/score":
            return self.reply(404, {})
        if not self.authorized():
            return self.reply(401, {})
        self.reply(202, self.server.jobs.start())

    def do_GET(self):
        if self.path.startswith("/api/score/"):
            if not self.authorized():
                return self.reply(401, {})
            job = self.server.jobs.get(self.path.removeprefix("/api/score/"))
            return self.reply(200 if job else 404, job)
        if self.path in ("/instant", "/instant.html"):
            self.path = "/instant.html"
        super().do_GET()


def serve():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", default=3000, type=int)
    parser.add_argument("--private-proxy", action="store_true")
    parser.add_argument("--public-dir", type=Path)
    args = parser.parse_args()
    token = os.environ.get("PULSE_TOKEN")
    if not token and not args.private_proxy:
        parser.error(
            "Set PULSE_TOKEN or use --private-proxy behind an authenticated gateway"
        )
    with tempfile.TemporaryDirectory() as tmp:
        folder = args.public_dir or Path(tmp)
        (folder / "instant.html").write_bytes(
            Path(__file__).with_name("instant.html").read_bytes()
        )
        server = ThreadingHTTPServer(
            (args.bind, args.port), partial(Handler, directory=str(folder))
        )
        server.token = token
        server.jobs = Jobs()
        server.serve_forever()


if __name__ == "__main__":
    serve()
