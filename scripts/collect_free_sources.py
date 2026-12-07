"""Run the free-source collectors and write daily `date,value` CSVs to data/free/.

    python scripts/collect_free_sources.py --all
    python scripts/collect_free_sources.py --group internet --group market
    python scripts/collect_free_sources.py --eval-only          # ACLED + Polymarket -> data/acled, data/polymarket
    python scripts/collect_free_sources.py --list

Every collector is isolated (free_sources.common.run_collector): a failing or credential-less source logs
and continues; the script always exits 0 so the scheduled workflow never fails because of one source.
All signals written here are explanatory / weight 0 (see config.json, docs/NEW_SOURCES.md).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from free_sources import aviation, diplomatic, eval_only, internet, maritime, markets, media  # noqa: E402
from free_sources.common import log, run_collector, write_results  # noqa: E402

GROUPS = {
    "internet": [("ioda", internet.collect_ioda), ("cloudflare_radar", internet.collect_cloudflare)],
    "maritime": [("nga_navarea9", maritime.collect_nga), ("marad", maritime.collect_marad)],
    "aviation": [("faa_notam", aviation.collect_faa_notams), ("opensky", aviation.collect_opensky)],
    "diplomatic": [("travel_advisories", diplomatic.collect_travel), ("official_statements", diplomatic.collect_official)],
    "market": [("yahoo", markets.collect_yahoo), ("tgju", markets.collect_tgju)],
    "media": [("telegram", media.collect_telegram), ("google_trends", media.collect_google_trends)],
}


def check_registry() -> None:
    cfg = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
    eval_only.assert_not_in_signal_pipeline(cfg)


def run_groups(groups: list[str], out_dir: Path | None = None) -> dict[str, int]:
    written: dict[str, int] = {}
    for g in groups:
        for label, fn in GROUPS[g]:
            res = run_collector(fn, label)
            written[label] = len(write_results(res, out_dir))
    return written


def run_eval_only() -> dict:
    out = {}
    for label, fn in (("acled", eval_only.collect_acled), ("polymarket", eval_only.collect_polymarket)):
        try:
            out[label] = fn()
        except Exception as exc:  # noqa: BLE001
            out[label] = {"status": "error", "detail": str(exc)[:200]}
        log.info("eval-only %s: %s", label, out[label])
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--group", action="append", choices=sorted(GROUPS), default=[])
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--eval-only", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--backfill-markets", action="store_true",
                    help="write full history for history-backed market signals (Yahoo 5y, tgju since 2011/2013)")
    args = ap.parse_args()
    if args.list:
        for g, items in GROUPS.items():
            print(g, ", ".join(label for label, _ in items))
        print("eval-only acled, polymarket")
        return 0
    try:
        check_registry()
    except AssertionError as exc:
        log.error("%s", exc)
        return 1      # the one hard failure: target leakage into the signal registry
    if args.backfill_markets:
        res = run_collector(lambda: markets.collect_yahoo(days=2000, range_="5y"), "yahoo_backfill")
        res += run_collector(lambda: markets.collect_tgju(backfill=True), "tgju_backfill")
        # spreads are point-in-time only (no dated-contract history) -> not backfilled
        write_results([r for r in res if not r.name.startswith("brent_spread")])
    groups = sorted(GROUPS) if args.all else args.group
    if groups:
        print(json.dumps(run_groups(groups), indent=1))
    if args.eval_only or args.all:
        run_eval_only()
    return 0


if __name__ == "__main__":
    sys.exit(main())
