# New free data sources + US military air-logistics sub-signals

Branch: `feature/free-sources-and-airlift`. Probe date: 2026-12-08 (`python scripts/probe_sources.py --free-only`).

> This project is an **unusual-activity index**, not a war-probability predictor (PROTOCOL.md, Phase Zero v13).
> Every signal added here enters as **explanatory, weight = 0, `enabled: false`**. None of them changes the score,
> breadth or any registered protocol parameter. Promotion requires a separate, pre-registered PR (see the end of this file).

## Conventions

- **Registry:** every new signal is a stream in `config.json` with `weight: 0.0`, `role: "explanatory"`, `enabled: false`,
  `source: "csv"`, `path: data/free/<name>.csv`, a domain `group`, and `has_history` (`true` / `false` / `null` = not yet verified).
  The engine's boolean `history` field is `bool(has_history)`, so an unverified history never counts as history.
  `config_check.py` accepts `has_history` as a known key.
- **Missing data = unknown.** Collectors return `None` and write an empty CSV cell, never `0`. `free_sources.common.to_z_input`
  turns None/''/NaN into NaN and rejects booleans before anything reaches the z-score.
- **Credentials** come only from environment variables or GitHub Secrets. If a credential is missing, the collector returns
  status `skipped`, logs `skipped: no credentials`, and writes nothing. It never crashes.
- **Raw responses** are cached under `data/cache/free_sources/<source>/` (git-ignored; persisted in Actions via `actions/cache`).
- **Eval-only sources** (ACLED, Polymarket) write to `data/acled/` and `data/polymarket/`. `free_sources.eval_only.assert_not_in_signal_pipeline`
  raises `EvalLeakError` if any stream references them. The guard runs in the workflow and in the tests.
- **Scheduling (GitHub Actions):** the workflow is at `docs/workflows/collect-free-sources.yml`. It runs every 6 h plus manual dispatch, uses one
  `continue-on-error` step per group, caches raw responses, and commits through `scripts/ci_commit.sh`. **To activate it, copy the file to
  `.github/workflows/`.** The automation token used for this PR lacks GitHub's `workflows` permission, so it could not write there.
  Secrets: `CLOUDFLARE_API_TOKEN`, `FAA_NOTAM_CLIENT_ID`, `FAA_NOTAM_CLIENT_SECRET`, `OPENSKY_USER`, `OPENSKY_PASS`
  (or `OPENSKY_CLIENT_ID/SECRET`), `ACLED_KEY`, `ACLED_EMAIL`. Optional repo variable: `GOOGLE_TRENDS_ENABLED`.
- **Run:** `python scripts/collect_free_sources.py --all` (or `--group internet|maritime|aviation|diplomatic|market|media`,
  `--eval-only`, `--list`, `--backfill-markets`).

## Implemented sources

| Source | Endpoint | Free / credential | ToS / rate limit | Group | Signal(s) | has_history | Probe (2026-12-08) | Collector | Notes |
|---|---|---|---|---|---|---|---|---|---|
| IODA (Georgia Tech) | `api.ioda.inetintel.cc.gatech.edu/v2/signals/raw/...` | free, no key | public research API; ~1 req/s | internet | `ioda_ir_telescope`, `ioda_ir_asn_bgp` | true | OK | `free_sources/internet.py` | Telescope (merit-nt) + BGP for AS12880/58224/44244/197207. ASN sum is **unknown if any ASN is missing**. The country-level BGP/ping signals already exist (`iran_internet_bgp/ping`) and were not duplicated. Old host `api.ioda.caida.org` no longer resolves. |
| Cloudflare Radar | `api.cloudflare.com/client/v4/radar/annotations/outages`, `/netflows/timeseries` | free token `CLOUDFLARE_API_TOKEN` | CC BY-NC 4.0 | internet | `cloudflare_ir_outage_annotations`, `cloudflare_ir_traffic` | null | SKIP: no credentials (HTTP 400, reachable) | `free_sources/internet.py` | History length not verifiable without a token. |
| NGA maritime warnings (NAVAREA IX) | `msi.nga.mil/api/publications/broadcast-warn` | free | US Gov public domain | maritime | `nga_navarea9_new_warnings` | false | **FAIL HTTP 503** | `free_sources/maritime.py` | Collector kept: 503 looked temporary, and failures produce unknown. Counts new warnings whose positions/text fall in the Persian Gulf / Hormuz / Red Sea boxes. The API lists active warnings only, so there is no history. |
| US MARAD MSCI advisories | `www.maritime.dot.gov/msci-advisories` | free | US Gov public domain | maritime | `marad_msci_new_advisories` | false | **FAIL HTTP 403** (probe host) | `free_sources/maritime.py` | Collector kept: GitHub runners may not be blocked, and a 403 produces unknown. The first run stores a baseline (no false spike). |
| FAA NOTAM API | `external-api.faa.gov/notamapi/v1/notams` | free key `FAA_NOTAM_CLIENT_ID/SECRET` | FAA API terms | aviation | `faa_notam_closures` | false | SKIP: no credentials (HTTP 401, reachable) | `free_sources/aviation.py` | Closure/restriction Q-codes and keywords for FIRs OIIX, ORBB, OJAC, LLLL. Cancellations are excluded. Covers current NOTAMs only. Automates the manual `notam` event, but the manual event file is left as-is. |
| US State Dept travel advisories | `travel.state.gov/_res/rss/TAsTWs.xml` | free | US Gov public domain | diplomatic | `travel_advisory_level_sum`, `travel_advisory_changes` | true | OK | `free_sources/diplomatic.py` | Iran, Israel, Lebanon, Iraq. Tracks level plus a hash of the description text. History is available through Wayback CDX snapshots (`backfill_us_levels`), **not yet backfilled into `data/free/`**. |
| UK FCDO travel advice | `www.gov.uk/api/content/foreign-travel-advice/<slug>` | free | OGL; 10 req/s | diplomatic | (same two signals) | true | OK | `free_sources/diplomatic.py` | `alert_status` is mapped to a 1–4 scale. `change_history` provides dated history (`fcdo_change_counts`). The first run reports changes as unknown (baseline). |
| Wayback CDX | `web.archive.org/cdx/search/cdx` | free | low rate | diplomatic | (backfill only) | — | OK | `free_sources/diplomatic.py` | Used only for travel-advisory backfill. |
| Yahoo Finance chart API | `query1.finance.yahoo.com/v8/finance/chart/<sym>` | free, unofficial | personal/research use | market | `usd_ils` (ILS=X), `ovx_level` (^OVX), `brent_spread_m3`, `brent_spread_m6` | true / true / false / false | OK | `free_sources/markets.py` | Spread = BZ=F minus the dated contract `BZ<M><YY>.NYM` (front ≈ month+2). Live values: 6.83 / 7.81. Dated-contract history is not reconstructable, hence has_history=false. `ovx_level` is a copy; the existing `ovx_volatility` stream is untouched. `brent_vs_wti` already exists. |
| Tehran open market (tgju) | `api.tgju.org/v1/market/indicator/summary-table-data/<slug>` | free | robots.txt allows | market | `tehran_usd_irr`, `tehran_coin_bahar` | true | OK | `free_sources/markets.py` | Quality checks: a value equal to the previous one (stale), or a log-return more than 3σ from the previous 30 days (outlier), becomes **unknown**. Backfilled since 2011 / 2013. |
| Telegram public previews | `t.me/s/<channel>` | free | public web preview; ≤15 pages/channel, 2 s pause | media | `telegram_keyword_posts_fa`, `telegram_keyword_posts_he` | false | OK | `free_sources/media.py` | Channels and keywords are in `config/telegram_channels.json`. A day not fully covered gives unknown (not a partial count). No history backfill. |
| Google Trends (pytrends) | `trends.google.com` | free, unofficial | no official API; opt-in | media | `google_trends_conflict_ir` | null | OK (page) | `free_sources/media.py` | Runs only when `GOOGLE_TRENDS_ENABLED=true` and `pytrends` is installed (optional; commented in `requirements.txt`). Values are rescaled 0–100 per request. |
| defense.gov news RSS | DoD ArticleCS RSS | free | US Gov | diplomatic | `dod_news_new_items` | false | OK | `free_sources/diplomatic.py` | |
| CENTCOM RSS | `www.centcom.mil/MEDIA/RSS/` | free | US Gov | diplomatic | `centcom_news_new_items` | false | **FAIL HTTP 403** | `free_sources/diplomatic.py` | Kept; a 403 gives unknown. |
| US embassy alert feeds (IL/IQ/LB) | `<cc>.usembassy.gov/category/alert/feed/` | free | US Gov | diplomatic | `embassy_alert_drawdown_flags` | false | **FAIL HTTP 403** (IL) | `free_sources/diplomatic.py` | Ordered departure / drawdown / shelter-in-place regex. If **any** feed fails, the value is unknown. There is no US embassy in Iran. |
| OpenSky Network | `opensky-network.org/api/flights/{arrival,departure}` | free account (`OPENSKY_USER/PASS` or `OPENSKY_CLIENT_ID/SECRET`) | non-commercial research | aviation | `opensky_airport_movements` | false | SKIP: no credentials (HTTP 403) | `free_sources/aviation.py` | OIIE, LLBG, OJAM, ORBI arrivals plus departures for the previous UTC day. Partially overlaps the existing `airspace_traffic`. All-zero results give unknown. |
| ACLED | `acleddata.com/api/acled/read` | free researcher account `ACLED_KEY/EMAIL` | EULA: no raw redistribution | **eval-only** | (none in registry) | — | SKIP: no credentials (HTTP 403) | `free_sources/eval_only.py` | Writes `data/acled/acled_daily_counts.csv`. Raw `acled_events_*.json` is git-ignored. Used only for evaluating episodes. |
| Polymarket Gamma | `gamma-api.polymarket.com/public-search` | free | public read API | **eval-only** | (none in registry) | — | OK | `free_sources/eval_only.py` | Iran markets only. Writes `data/polymarket/snapshot_<day>.json` + `markets_daily.csv`. The existing `polymarket_contract` stream is untouched. |
| adsb.lol history | GitHub releases `adsblol/globe_history_<year>` | free | ODbL | military_logistics | airlift sub-signals (below) | null | OK | `scripts/backfill_adsb_lol.py` | See "Backfill". |

## Evaluated but not implemented / skipped

| Source | Reason |
|---|---|
| UKMTO recent incidents (`ukmto.org`) | HTTP 403 with bot protection. Automated scraping is not appropriate, so no collector was written. MARAD MSCI covers the advisory side. |
| IODA country-level BGP / active probing | Redundant: already in the registry as `iran_internet_bgp` / `iran_internet_ping` (group comms). Only telescope and ASN-level signals were added. |
| adsb.lol `adsb.lol/data/aircraft-YYYY-MM-DD.json.gz` URL pattern | HTTP 403. It is not an archive. The real archive is GitHub releases (implemented through `scripts/backfill_adsb_lol.py`). |
| Second OVX / Brent–WTI / Polymarket signal streams | Redundant with existing `ovx_volatility`, `brent_vs_wti`, `polymarket_contract` (all unchanged). Only `ovx_level` was added (plain Yahoo copy, weight 0). |
| Credential-gated sources (Cloudflare, FAA, OpenSky, ACLED) | **Implemented**, but not verified live: no credentials on the build host. The probe confirmed only that each endpoint is reachable and requires auth (HTTP 400/401/403). The collectors skip gracefully until secrets are set. |
| NGA (503), MARAD / CENTCOM / embassy feeds (403) | **Implemented** with unknown-on-failure. Live parsing is unverified because the build host could not fetch them. Parsers are covered by offline fixtures. |

## US military air-logistics sub-signals (`adsb_airlift.py`)

Config: block `us_military_airlift` in `adsb_config.json` (additive; existing categories and params unchanged).

- **Identification:** ICAO hex AE0000–AFFFFF **and** type in airlift {C17, C5M, C130, C130J, C30J} or tanker {K35R, KC46, KC10}.
  Callsigns (RCH/REACH/IRON/JAKE) are **secondary evidence only**. A callsign alone never classifies an aircraft (`callsign_only`).
- **Coverage proxy:** minimum distinct US-hex aircraft across the four 6-h windows of a UTC day. Below 5 → `coverage_loss=true`, and **every sub-signal is unknown** that day.
- **Geofences:** Middle East box lat 20–42, lon 30–65. Transit bases Ramstein, Rota, Souda Bay, Incirlik, Sigonella (30 nm each). Tanker orbit region Gulf/Iraq lat 28–36, lon 44–56.

| Signal | Definition | Group | Weight | has_history |
|---|---|---|---|---|
| `airlift_inbound` | distinct airlift airframes crossing into the Middle East box | military_logistics | 0 | null |
| `airlift_direction_imbalance_3d` | 3-day rolling sum of (inbound − outbound); unknown if any day is unknown | military_logistics | 0 | null |
| `airlift_direction_imbalance_7d` | 7-day version | military_logistics | 0 | null |
| `airlift_unique_airframes` | distinct airlift airframes seen in the box or near a transit base | military_logistics | 0 | null |
| `airlift_tanker_coronet` | tankers crossing lon 0 eastbound above FL200 (Atlantic → Europe drag) | military_logistics | 0 | null |
| `airlift_tanker_orbit` | tankers ≥30 min in the Gulf/Iraq region with circular track or low speed | military_logistics | 0 | null |
| `airlift_unusual_base` | airlift landings in 0.2° cells with < 2 landings/week over a 60-covered-day baseline; unknown until the baseline exists | military_logistics | 0 | null |

Run: `python adsb_airlift.py --poll` (reuses `adsb_logger.fetch_mil`; nothing in `adsb_logger.py` is modified), then `--summarize`.
The older `adsb_tanker_orbit` stream (disabled, weight 0.5) is unchanged.

## Backfill (adsb.lol)

From `data/backfill/adsb_lol_coverage_report.md` (`scripts/backfill_adsb_lol.py --check-availability`, 2026-12-07):

| Window | Days with a prod release | Archive size |
|---|---|---|
| W1 baseline 2024-06-01 … 2025-07-31 | 412 / 426 (97%) | 1040.6 GB |
| W2 baseline 2025-12-01 … 2026-01-31 | 61 / 62 (98%) | 92.8 GB |
| war_2025_06 (2025-06-13 … 06-24) | 12 / 12 (100%) | 40.9 GB |
| war_2026_02 (2026-02-28 … 04-08) | 40 / 40 (100%), via tag-page probes | unknown |

Archives exist for both war windows. Sub-signals were **not computed** for them, because each day is about 2–3 GB.
Decision: `has_history = null` (pending). The rule: a war window with < 70% computed days → false; ≥ 70% in both → true.
The streaming parser was checked end-to-end on one archive (2025-12-30 mlat-only tar: 57,074 US-hex samples, 251 airframes).

## Reports

`scripts/run_new_source_reports.py` produced `reports/new_sources/<signal>.md` (coverage, missingness, false-alarm rate on
normal days, lead/lag through `lead_lag.first_crossing`). Only the backfilled market series have data so far:

| Signal | Coverage | False-alarm rate (robust z ≥ 1.5, outside episodes ±45 d) | First crossing before Feb-2026 war |
|---|---|---|---|
| `tehran_usd_irr` | 0.681 | 0.171 (high) | 2025-12-30 (60 days early; not a signal by itself) |
| `usd_ils` | 0.712 | 0.003 | never |
| `ovx_level` | 0.687 | — | — |
| `tehran_coin_bahar` | 0.637 | — | — |

No weights were tuned on these results.

## Before any promotion (explanatory → weighted)

1. Collect at least `min_baseline_days` of live data per signal on GitHub Actions. Confirm that the credential-gated collectors run once secrets are set.
2. Settle `has_history` for every `null`. For airlift, process the war-window archives (`--process`) and apply the 70% rule.
3. Fix the `direction` of each signal (currently provisional = +1) **before** looking at backtests.
4. Pre-register the promotion (weight, group, rationale) in PROTOCOL.md as a new version. Only `has_history=true` signals may enter the history-backed score and backtests.
5. Re-check false-alarm rates on normal days (e.g. `tehran_usd_irr` = 0.171 is too noisy as is).
