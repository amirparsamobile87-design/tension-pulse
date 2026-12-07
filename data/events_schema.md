# `data/events.csv` schema

Columns: `date,category,level,note` — lines starting with `#` are comments (read with `comment="#"`).

| column | type | meaning |
|---|---|---|
| `date` | `YYYY-MM-DD` | day the event became public (UTC) |
| `category` | string | one of the categories below |
| `level` | 0–3 | 0 = context only (never adds to `civil_events`), 1 = notable, 2 = serious, 3 = very serious |
| `note` | free text | short description; add `source:<domain>` at the end when you have one |

`collectors.events_series` sums `level` over a rolling `window` (14 days) for the disabled `civil_events` stream.
Rows never feed `data/target_events.csv` (that is the human-reviewed *answer*, kept separate on purpose).

## Categories

| category | typical level | automated by (explanatory signals, weight 0) |
|---|---|---|
| `travel_advisory` | 1–3 | `travel_advisory_level_sum`, `travel_advisory_changes` (free_sources/diplomatic.py) |
| `notam` | 2–3 | `faa_notam_closures` (free_sources/aviation.py, needs FAA key) |
| `airline_suspension` | 2 | — (manual) |
| `embassy` / `evacuation` | 2–3 | `embassy_alert_drawdown_flags` (feeds 403 from probe host; manual remains primary) |
| `carrier` | 1 | — (manual / USNI fleet tracker suggestions) |
| **`exercise`** (new) | **0** | — (manual) |

### `exercise` (added in the free-sources PR)

Announced military exercises (e.g. `2025-03-15,exercise,0,Juniper Oak 25 US-Israel bilateral exercise source:centcom.mil`).
Exercises produce exactly the movements the airlift / tanker sub-signals look for (C-17 surges, tanker orbits,
unusual landings), so they are recorded as **context to explain false alarms**, with `level = 0` by convention so
they never raise `civil_events`. When reviewing an alert, check whether an `exercise` row overlaps the window
before treating a military-logistics spike as unusual.

Note: `events_series` treats days without rows as 0 once the file has at least one data row (pre-existing
behaviour of the manual-events design; `civil_events` is disabled).
