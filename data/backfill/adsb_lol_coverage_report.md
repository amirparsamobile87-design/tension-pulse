# adsb.lol archive coverage report (US military airlift backfill)

Generated: 2026-12-07 22:35 UTC by `scripts/backfill_adsb_lol.py`.

Source: GitHub releases `adsblol/globe_history_<year>`, tag `vYYYY.MM.DD-planes-readsb-prod-0` (the `adsb.lol/data/aircraft-YYYY-MM-DD.json.gz` URL pattern returns HTTP 403 and is not an archive).

| window | start | end | days | days with a prod release | ratio | archive size (GB) |
|---|---|---|---|---|---|---|
| W1_baseline_2024_06_to_2025_07 | 2024-06-01 | 2025-07-31 | 426 | 412 | 97% | 1040.6 |
| W2_baseline_2025_12_to_2026_01 | 2025-12-01 | 2026-01-31 | 62 | 61 | 98% | 92.8 |
| war_2025_06 | 2025-06-13 | 2025-06-24 | 12 | 12 | 100% | 40.9 |
| war_2026_02 | 2026-02-28 | 2026-04-08 | 40 | 40 | 100% | 0.0 |

**Rule:** war-window days with data < 70% -> `has_history=false`.

**Decision for all airlift sub-signals:** `has_history = null (pending: archive available but signals not yet computed)`

Signal values for the war windows were NOT computed in this run: each archive day is ~2-3 GB (streamed, US-hex traces only). Run `--process --start .. --end ..` on a machine with bandwidth, then re-evaluate has_history from the processed days.
