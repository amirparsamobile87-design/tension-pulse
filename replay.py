"""بازپخش آفلاین یک اجرای ثبت‌شده: python replay.py [--run RUN_ID] [--list] [--snapshots DIR] [--out DIR]

- فقط از snapshots/ (مانیفست + اشیای content-addressed) می‌خواند؛ به اینترنت وصل نمی‌شود.
- هیچ پیام تلگرامی نمی‌فرستد (notify.py را import نمی‌کند)، به logs/alerts_ledger.csv و
  output/notify_state.json دست نمی‌زند و خروجی منتشرشده (output/summary.json) را بازنویسی نمی‌کند:
  خروجی در output/replays/<run_id>/ نوشته می‌شود و برچسب MODE: REPLAY دارد.
- پیکربندی همان اجرای اصلی (ذخیره‌شده در مانیفست) استفاده می‌شود، مگر --current-config.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import main
import snapshots

BASE = Path(__file__).parent


def replay(run_id=None, snapshot_dir=None, outdir=None, cfg=None, data_dir=None):
    store = snapshots.SnapshotStore(snapshot_dir or snapshots.DEFAULTS["dir"])
    runs = store.list_runs()
    if not runs:
        raise RuntimeError("هیچ اجرای ثبت‌شده‌ای در snapshots/runs نیست")
    rid = run_id or runs[-1]
    manifest = store.load_manifest(rid)
    use_cfg = cfg if cfg is not None else manifest["config"]
    out = Path(outdir) if outdir else BASE / "output" / "replays" / rid
    out.mkdir(parents=True, exist_ok=True)
    report = main.run(use_cfg, fetcher=store.replay_fetcher(manifest), today=manifest["today"], outdir=out,
                      record=False, mode="REPLAY", data_dir=data_dir, prev_summary={})
    sm = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    return {"run_id": rid, "outdir": str(out), "input_hash_original": manifest.get("input_hash"),
            "input_hash_replay": sm.get("input_hash"), "score_all": sm.get("score_all"), "report": report}


def cli():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--run")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--snapshots")
    ap.add_argument("--out")
    ap.add_argument("--current-config", action="store_true")
    a = ap.parse_args()
    if a.list:
        for r in snapshots.SnapshotStore(a.snapshots or snapshots.DEFAULTS["dir"]).list_runs():
            print(r)
        return 0
    res = replay(a.run, a.snapshots, a.out, cfg=main.load_config() if a.current_config else None)
    print(res["report"])
    same = res["input_hash_original"] == res["input_hash_replay"]
    print(f"\nبازپخش {res['run_id']} — هش ورودی {'یکسان' if same else 'متفاوت'} با اجرای اصلی؛ خروجی: {res['outdir']}")
    return 0


if __name__ == "__main__":
    sys.exit(cli())
