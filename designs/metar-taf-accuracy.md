# METAR/TAF Accuracy System

> Dual-track verification: flight-based observation collection during active flights + standalone airport monitoring at fixed UTC hours, with daily digest email and admin dashboard.

## Intent

We already have NWP model forecasts stored in briefing packs (GFS, ECMWF, ICON, etc.) and we fetch METAR/TAF on D-0 for the current observation comparison. But we don't systematically **archive** observations or **score** model accuracy over time.

This system has two verification tracks:
1. **Flight-based**: Collects METAR/TAF observations during flight windows (1h before → flight end + 1h), scores against briefing pack forecasts
2. **Standalone**: Monitors ~690 pan-European watchlist airports via three decoupled loops — METAR ingest (every 30 min), forecast fetch (07/19 UTC), and scoring (06/09/12/15/18 UTC) — covering GFS/ICON/ECMWF out to the forecast map's horizon (gfs 6d, icon 4d, ecmwf 6d — see `tasks/forecast_grid.py`)
3. **Scores** TAF accuracy against METARs (TAF is also a forecast — was it right?)
4. **Archives** everything in a standalone, anonymized verification database
5. **Reports** daily verification digest via email + admin web dashboard

Over time this builds a dataset answering: "How accurate is GFS vs ECMWF at D-3 for ceiling in Alpine regions?"

## Core Design Principle: Observations Are Independent of Flights

The verification database is **not owned by any flight or user**. Observations are keyed by `(icao, observation_time)` — if three users fly through LFPG at 14:00, there's one observation row. A thin mapping table links flights to observations; when a user deletes their account, the mapping disappears but the verification data stays.

This makes the accuracy database a **growing, anonymized, community asset**.

## Architecture

```
scheduler.py
├── run_verification_loop()             ← flight-based, 10-min poll
│   └── _run_verification_once()        ← collect_and_store (+ scoring inside)
├── run_metar_ingest_loop()             ← standalone, every 30 min (:00/:30)
│   └── run_metar_ingest_cycle()        ← fetch METAR/TAF for watchlist → obs
├── run_forecast_fetch_loop()           ← standalone, fires at FORECAST_FETCH_HOURS_UTC=[7,19]
│   └── run_standalone_cycle(fetch=True, score=False)   ← "forecast" cycle
├── run_standalone_verification_loop()  ← standalone, fires at VERIFICATION_HOURS_UTC=[6,9,12,15,18]
│   └── run_standalone_cycle(fetch=False, score=True)   ← "light" cycle (score-only)
├── run_digest_loop()                   ← daily at DIGEST_HOUR_UTC (default 08:00)
│   └── send_verification_digest()

tasks/verification.py                   ← flight-based collection
├── collect_and_store()                 ← orchestrator (gather + fetch + store + score)
├── find_verifiable_flights()
├── gather_airports()                   ← corridor resolution + dedup
├── fetch_observations_batch()
├── store_observations()
└── finalize_completed_flights()

tasks/scoring.py                        ← flight-based scoring (model + TAF)
├── score_flight()
├── score_completed_flights()
├── backfill_scores()
├── _score_model_vs_metar()
└── _score_taf_vs_metar()

tasks/standalone_verification.py        ← standalone airport monitoring
├── run_metar_ingest_cycle()            ← fetch METAR/TAF → verification_observations (source 'metar_ingest')
├── run_standalone_cycle()              ← forecast / light / full (legacy) cycle
├── fetch_model_snapshots()             ← GFS/ICON entry: GRIB cloud diag alongside Open-Meteo, attached before soundings (#635)
├── _fetch_grib_primary_snapshots()     ← ICON (WB_GRIB_SNAPSHOTS): GRIB sounding + surface, Open-Meteo per-airport fallback (#914)
├── _fetch_forecasts_for_model()        ← Open-Meteo multi-point (batches of 100)
├── _enrich_with_sounding()             ← pressure-level sounding analysis
├── _fetch_grib_diagnostics() / _apply_grib_columns()  ← GFS/ICON cloud diagnostics + ceiling columns
└── _record_failed_cycle()              ← error capture on failure

tasks/verification_stats.py             ← shared queries for digest + dashboard
├── get_activity_summary()              ← raw (COUNT DISTINCT obs_id), bounded
├── get_category_accuracy()             ← from verification_daily_stats
├── get_notable_misses()                ← raw (needs individual rows)
├── get_category_bias_stats()           ← from verification_daily_stats (2 buckets)
├── get_wind_advisory_accuracy()        ← from verification_daily_stats
├── get_gust_accuracy()                 ← from verification_daily_stats; TAF raw (#491)
├── get_optimistic_bias_leaderboard()   ← from verification_daily_stats (#154)
├── get_missed_warnings()               ← raw (needs individual rows)
└── get_digest_data()                   ← orchestrator → VerificationDigestData

tasks/verification_gust.py              ← gust definitions + aggregates + backfill (#491)
├── GUST_FLAG_THRESHOLD_KT              ← 10 kt — the METAR gust-group criterion
├── forecast_shows_gust()               ← used by scoring to set model_gust_flag
├── realised_peak_kt()                  ← obs gust if reported, else obs mean wind
├── gust_aggregate_columns()            ← shared SQL aggregates (daily + monthly)
├── backfill_taf_gust_deltas()          ← all history (obs row holds both gusts)
└── backfill_model_gust()               ← un-pruned snapshot window only
    └── _pick_scored_snapshot()          ← identifies the scored snapshot via
                                           the stored wind delta; NULL if ambiguous

tasks/verification_daily_rollup.py      ← daily pre-aggregation (#154, #522)
├── rollup_day()                        ← writes all FOUR daily tables, idempotent
├── completed_days()                    ← UTC dates with un-rolled scores
├── taf_days_out_expr()                 ← portable lead_hours // 24 bucket
├── rollup_all_complete_days()          ← orchestrator
├── rollup_today_and_pending()          ← + partial today, called from scheduler
└── rebuild_all_days()                  ← post-migration re-roll

tasks/verification_rollup.py            ← monthly pre-aggregation (NWP only, #522)
├── completed_months()                  ← months in daily stats, not yet rolled
├── rollup_month()                      ← SQL DELETE + INSERT-SELECT over daily
├── rebuild_all_months()                ← re-derive existing months
├── prune_daily_stats()                 ← Phase 4 follow-up, gated off
├── category_direction()                ← match/optimistic_1-2/pessimistic_1-2
├── advisory_direction()                ← match/optimistic/pessimistic
└── run_monthly_rollup()                ← entry point: find + process all

tasks/verification_tiering.py           ← #522 phase gates (env-var reads)
├── archive_enabled() / archive_root()  ← Phase 2
├── raw_retention_days() / prune_requires_archive()  ← Phase 3
└── monthly_rollup_enabled() / daily_stats_retention_months()  ← Phase 4

tasks/archive.py                        ← row-level Parquet archive (#522)
├── ARCHIVE_SPECS                       ← table → (time column, granularity)
├── archive_period()                    ← keyset SELECT → parquet → verify → manifest
├── pending_periods() / final_periods() ← finality rules
├── run_archive()                       ← scheduled entry point
├── verify_archives()                   ← recheck sha256 + live counts
└── month_archive_ok() / snapshot_day_archived()  ← the gates retention consults

tasks/observed_archive.py               ← observed radar/lightning/cloud tops at the watchlist (#575)
├── run_observed_archive()              ← every pending frame → per-frame part; compact final days
├── frame_rows()                        ← one frame × in-domain airports × {5,10,20} NM
└── verify_observed_archive()           ← recheck sha256 + row counts of compacted days
                                          (rides the METAR ingest tick; see designs/current-conditions.md)

tasks/cache_builder.py                  ← pre-computed API response cache
├── rebuild_stats_cache()               ← stats:{source}:{period} (24h/7d/30d)
├── rebuild_bias_leaderboard_cache()    ← bias_leaderboard:{model}:{d}:{period}
├── rebuild_forecast_map_cache()        ← forecast_map:{day}:{hour}
├── is_stale()                          ← compare source_max_time vs live MAX
├── get_cached()                        ← load JSON blob by cache_key
└── rebuild_all()                       ← entry point: rebuild all 3 cache types

tasks/airport_watchlist.py              ← standalone airport discovery
└── discover_airports()                 ← euro_aip DB + aviationweather.gov

tasks/standalone_grib.py                ← GRIB ceiling adapter for standalone
├── fetch_gfs_cloud_diag()
└── fetch_icon_cloud_diag()

notify/verification_email.py            ← HTML + plaintext digest email
└── send_verification_digest()

models/verification.py                  ← Pydantic models (read-side / digest only;
│                                          scores are written as ORM rows, there is
│                                          no VerificationScore Pydantic model)
├── VerificationObservation, VerificationSummary
├── VerificationDigestData              ← complete digest payload
├── ActivitySummary, CategoryAccuracyRow, NotableMiss
├── CategoryBiasStats, WindAdvisoryStats, MissedWarning
├── GustAccuracyStats, OptimisticBiasLeaderboardRow

db/models.py                            ← SQLAlchemy tables
├── VerificationObservationRow          ← (icao, observation_time)
├── VerificationScoreRow                ← (icao, time, model, init_time, source)
├── TafVerificationScoreRow             ← (icao, obs_time, taf_issue_time, source)
├── FlightVerificationMapRow            ← thin linkage, CASCADE on flight delete
├── VerificationCycleRow                ← performance metrics per cycle
├── AirportForecastSnapshotRow          ← standalone NWP forecasts
├── VerificationDailyStatsRow           ← pre-aggregated daily rollup (#154)
├── VerificationMonthlyStatsRow         ← pre-aggregated monthly rollup
├── VerificationGlobalDailyStatsRow     ← daily rollup, ICAO collapsed (#522)
├── VerificationActivityDailyRow        ← daily COUNT(DISTINCT obs) (#522)
├── TafVerificationDailyRow             ← TAF daily rollup, days_out keyed (#522)
├── ArchiveManifestRow                  ← Parquet archive row counts + sha256 (#522)
├── VerificationCacheRow                ← JSON cache for dashboard/map responses

API: GET /api/admin/verification        ← admin dashboard data (cache-aware; in api/admin.py)
CLI: python -m weatherbrief.verify      ← backfill, manual runs, export
```

## Database Schema

Full column definitions live in `db/models.py` (+ Alembic migrations). This section captures only each table's purpose, its natural key, and the non-obvious design choices — not the column list (read the model for that).

### `verification_observations` — ground-truth archive
METAR + active-TAF fields as fetched. Natural key `UNIQUE(icao, observation_time)` — the same METAR is never stored twice. Indexed on `icao` and `observation_time`.

`report_type` (migration 091) is `'METAR'` (routine) or `'SPECI'` (special, issued off-cycle on significant change), and **NULL on every row written before 091**. NULL reads as routine everywhere — that is what made 091 behaviour-preserving, since pre-091 rows are whatever `latest_metar` returned. Reclassifying history is a deliberate act: `verify backfill-report-type` (`--dry-run` surveys and reports the SPECI rate without writing). Read through `routine_observation_filter()` rather than comparing the column directly, so the NULL case cannot be got wrong.

**Cloud detail** (migration 107, #793): `cloud_layers` (JSON list of `{amount, base_ft, type}`, VV kept as amount `"VV"`), `lowest_cloud_base_ft` (lowest FEW/SCT/BKN/OVC base, VV excluded, as `ceiling_ft` excludes it) and `convective_cloud` (`CB` / `TCU` / NULL). One function derives all three from the observed part of `metar_raw` (`tasks/metar_clouds.metar_cloud_fields`), at ingest and in the backfill alike, so a backfilled row equals an ingested one; CB/TCU is read by the live layer's own rule (`live_significance.observed_cloud_types`, trend and remarks cut off), so calibration and flight-day alerts agree on "a CB was reported". `cloud_layers` is the "derived?" marker: `[]` = no cloud reported, NULL = written before 107 and not backfilled yet. `verify backfill-cloud-layers` fills the DB rows; `--archive` also writes `DATA_DIR/archive/derived/observation_clouds/YYYY-MM.parquet` (keyed by observation `id`) for months already pruned, rather than rewriting archive files the prune gate has hashed. The side files have no refresh or retention path: they are rebuilt on demand by rerunning `--archive` (each is a pure function of its archive month and overwritten whole), and a month whose reports partly fail to parse logs the skipped count. RVR is still only in `metar_raw`.

### `verification_scores` — model vs reality
One row per `(icao, observation_time, model, model_init_time, source)`. The `source` column distinguishes flight-based from standalone scores — **all queries filter by source** to prevent mixing. Only two stored values: `'flight'` and `'standalone'` (the `standalone_full`/`standalone_light`/`standalone_forecast` distinction lives only on `verification_cycles.source`, for per-cycle metrics, never on the scores themselves). Migration 055 adds a composite `(source, days_out, observation_time)` index to keep dashboard queries off full table scans.

Gust is stored as a **raw value plus a delta plus a flag** (`model_wind_gust_kt`, `wind_gust_delta_kt`, `model_gust_flag`), unlike every other scored field which keeps only a delta (#491). Two reasons the delta alone doesn't work: the observed gust is NULL on ~90% of hours (a METAR only carries a gust group when the peak exceeds the mean by ~10 kt), so a delta-only column would silently drop exactly the "model called a gust, the airport wasn't gusting" rows; and the forecast gust is **not** recoverable after the fact the way `wind_speed` is, because the snapshot holding it (`airport_forecast_snapshots`) is pruned at >10 days.

`lowest_base_delta_ft` (#793) is the model's own cloud base (converted to AGL like `cloud_base_delta_ft`) minus the observation's `lowest_cloud_base_ft`. Both paths fill it since #806, through the shared `scoring.model_cloud_base_agl` / `scoring.lowest_base_delta` inside `_score_model_vs_metar`: standalone passes the snapshot's `cloud_base_ft`; the flight path reads the same quantity off the hour, `hourly.nwp_cloud_diagnostics.low.base_ft` (what `standalone_grib._diagnostics_from` persists as `cloud_base_ft`, and ECMWF's `cbh`). `cloud_base_delta_ft` and `lcl_delta_ft` stay standalone only. `cloud_base_delta_ft` differences the same model base against the *ceiling*, so it is NULL on exactly the FEW/SCT days the VFR question is about; the two are kept side by side rather than redefining the old column under its history. Expect a systematic bias in it: a model cloud base is wherever its cloud fraction first crosses the model's threshold, which is not the same quantity as an observed FEW base, so read its trend and per-model spread rather than its zero. **Report its bias per model and compare models against each other, never against zero** — the dashboard-scale numbers for it are in the rollups (`n_lowest_base` and sums, migration 109). Only scores written after the observation has its cloud detail carry it, and scores are never recomputed: run `verify backfill-cloud-layers` right after migration 107, before the next scoring cycle, or the observations collected just before the deploy keep a NULL delta for good (ingest fills the columns itself from then on).

**Derived visibility and fog** (#979, migration 117): `visibility_methods` is JSON on standalone scores, with every method of `analysis/visibility/methods.py` run on the scored snapshot (native, sw99, gultepe06, rh_haze, rap_blend, the fog rules and the LIKELY/POSSIBLE/NONE tier) plus the night flag and `METHODS_VERSION`. It is written by `_score_cycle` and by `verify visibility-backfill` (scores whose snapshot is still in the DB). `verify visibility-report [--promotion MODEL]` scores them per model, method, lead and day/night (`tasks/visibility_verification.py`); the promotion bar is in meteorology-decisions §80.

### `taf_verification_scores` — TAF vs METAR
TAFs are forecasts too, scored per METAR (one TAF scored against multiple METARs across its validity period — shows accuracy over time). Separate table because the key shape differs: `UNIQUE(icao, observation_time, taf_issue_time, source)`.

TAF gust is only a delta (`wind_gust_delta_kt`): the TAF gust itself already lives permanently on `verification_observations.taf_wind_gust_kt`, reachable via `observation_id`. The delta exists for query symmetry and the rollups, and is fully backfillable for all history.

### `verification_cycles` — per-cycle performance metrics
Timing (`phase_*_ms`) and counts for each collection/scoring cycle, plus nullable `peak_rss_mb`/`peak_cgroup_mb` (migration 051 / #137; legacy rows predate sampling). `source` distinguishes `flight` / `metar_ingest` / `standalone_*`. The `error` column stores the last 500 chars of a failure traceback so post-mortems don't need log access.

### `airport_forecast_snapshots` — standalone NWP forecasts
Open-Meteo forecasts at watchlist airports (surface + ceiling estimates + sounding-derived fields), keyed `UNIQUE(icao, model, model_init_time, forecast_hour)`. Standalone needs its own forecast storage since there is no briefing pack to reference. Cloud cover is stored as total, low, mid and high (`cloud_cover_mid_pct` / `cloud_cover_high_pct` from migration 107, #793; NULL before, and not backfillable). Since #805 (deployed from **2026-10-18**) ECMWF feeds mid/high into its sounding pass like GFS/ICON; before that they were recorded only. `build_nwp_cloud_layers` reads the bulk bands only where a model has no per-level `cc` and falls back to the condensate (or GRIB-band) path, so the step change in ECMWF's `nwp_layer_*` columns is confined to those rows — but **any rollup or analysis whose window spans 2026-10-18 mixes two definitions of ECMWF `nwp_layer_*`**; split at the deploy date when comparing ECMWF layer ceilings or bases across it. Migration 108 adds `nwp_conv_risk`, `sounding_lowest_base_ft` and `nwp_layer_lowest_base_ft` (see Sounding Enrichment), equally forward-only. Migration 116 (#979 phase 0) adds the visibility-derivation inputs, also forward-only: `surface_pressure_hpa`, the lowest model level's cloud water / ice / rain / snow mixing ratios and cover (`lowest_level_*`, ICON only; ICON-EU has no rain or snow), and `t850_c` / `td850_c` / `wind_speed_850_kt` (every model, NULL where 850 hPa is not clear of the model's ground). Filled by `analysis/visibility/inputs.py`, recorded only (meteorology-decisions §79); the model's own visibility is the existing `visibility_m` (DWD VIS on ICON GRIB rows until 2026-11-30).

### `verification_daily_stats` / `verification_monthly_stats` — pre-aggregated rollups (#154)
One row per `(period, source, model, days_out, icao)`, NWP scores only (TAF out of scope — different key shape). The daily rollup runs after each standalone cycle (`rollup_today_and_pending` before `cache_builder.rebuild_all`); the monthly rollup processes only completed months and is idempotent (delete + reinsert). Design choices worth preserving:

- **SUMs, not averages** — SUMs are additive across periods; averages aren't. The dashboard computes `ceiling_mae = SUM(sum_abs_ceiling) / SUM(n_ceiling)`. Per-field non-NULL counts (`n_ceiling`, `n_wind`, …) preserve the raw query's "skip NULL deltas" semantics.
- **2 category-direction buckets, not 3** — matches the monthly table's shape; the rare 3-step case (VFR↔LIFR) folds into `_2`. The bias-leaderboard formula `(n_cat_opt_1 + 2 * n_cat_opt_2) / n` weights `_2` accordingly.
- **No observation_id** — counts of *distinct observations* can't be recovered from per-group counts (one obs → N scores). Unfiltered activity reads `verification_activity_daily` (#522, below); a country/airport-filtered `get_activity_summary` still runs `COUNT(DISTINCT observation_id)` on raw `verification_scores`.
- **`category_direction(obs, fcst)`** classifies each score as match / optimistic_1/2 (forecast better than reality — dangerous) / pessimistic_1/2 (too conservative). TAF scores use the same classification via `lead_hours // 24 → days_out` bucketing.
- **Gust columns join the observation row** (#491). The daily rollup's SELECT joins `verification_observations` on the score's FK so it can carry both gust conditionings: magnitude sums (`n_gust`, `sum_abs_gust_delta_kt`, `sum_gust_delta_kt`), the forecast-flagged over-peak sums (`n_gust_flagged_peak`, `sum_gust_flagged_over_peak_kt`), and the occurrence contingency (`n_model_gust_flag`, `n_obs_gust`, `n_gust_flag_hit` — false alarms and misses are derived from those three). The join is inner and can't drop rows: the FK is NOT NULL and retention prunes observations and scores in the same window. Monthly stores the MAE/bias equivalents; its TAF rows leave the occurrence columns NULL (the TAF group key is a `lead_hours` bucket with no SQL expression that truncates identically on SQLite and MySQL — TAF gust occurrence is served at query time by `get_gust_accuracy` instead).

- **Lowest cloud base** (#806, migration 109). `verification_daily_stats` and `verification_global_daily_stats` carry the gust-style additive trio `n_lowest_base`, `sum_abs_lowest_base_delta_ft`, `sum_lowest_base_delta_ft` over `verification_scores.lowest_base_delta_ft`; monthly stores `lowest_base_mae_ft` / `lowest_base_bias_ft` / `n_lowest_base`. MAE = `SUM(sum_abs) / SUM(n)`, bias = `SUM(sum) / SUM(n)` over any window, equal to the raw-score average (`tests/test_verification_lowest_base.py`). The bias is non-zero by construction (model cloud-fraction threshold vs first observed FEW base): compare it across models. No dashboard or digest reads these yet. `cloud_base_delta_ft` (vs the ceiling, standalone only) is still not rolled up. Rows rolled before 109 carry 0/NULL until re-rolled.

### `verification_global_daily_stats` / `verification_activity_daily` / `taf_verification_daily` — #522 rollups

Three tables added so that **no dashboard or digest aggregate reads raw scores**.
All three are written by `rollup_day` alongside the per-airport table, in the
same idempotent DELETE+INSERT idiom.

- **`verification_global_daily_stats`** — key `(date, source, model, days_out)`.
  Identical columns to `verification_daily_stats` minus `icao`, ~40 rows/day
  against ~12K (the model × days_out × source combinations are sparse). Written as a `GROUP BY` over the per-airport table rather than
  a second pass over raw, so the two can never disagree about a day. The
  per-airport table stays: it is the only one that can answer a
  country/airport-filtered request, and it feeds the bias leaderboard.
- **`verification_activity_daily`** — key `(date, source)`, carrying
  `n_scores`, `n_distinct_obs`, `n_airports_day`. `n_distinct_obs` is the one
  activity number no per-group rollup can reproduce (one observation → N
  scores), and it is what kept `get_activity_summary` on raw scores until now.
  It **is** additive across days — an observation has exactly one
  `observation_time` and so belongs to exactly one UTC date — so summing it
  over a window is exact. `n_airports_day` is deliberately *not* additive; a
  windowed distinct-airport count is computed at read time as
  `COUNT(DISTINCT icao)` over `verification_daily_stats`.
- **`taf_verification_daily`** — key `(date, source, days_out)` where
  `days_out = lead_hours // 24`. The bucketing expression has to truncate
  identically on SQLite and MySQL: `(x - x % 24) / 24`, because MySQL's
  `CAST(2.5 AS SIGNED)` rounds *away from zero*, so a naive
  `CAST(lead_hours/24 AS INTEGER)` would bucket 60 h as 2 on SQLite and 3 on
  MySQL. Gust columns join `verification_observations` via `observation_id`
  exactly as the NWP daily rollup does. In practice every row has
  `days_out = 0`: scoring pairs each observation with the TAF current at
  collection time, so `lead_hours` never reaches 24 (max 20) — a missing
  `days_out = 1` is not a gap. "The TAF shows a gust" means the
  applicable trend carried a gust group (`taf_wind_gust_kt` non-NULL), not the
  ~10 kt forecast criterion used for NWP.

### `airport_monthly_summary` / `airport_daily_summary` — observation climatology

Distinct in purpose from every other rollup here: these summarise **what the
weather actually did**, not how well a model predicted it. No `model` or
`days_out` in the key — they aggregate `verification_observations` alone, which
is what makes them survivable when raw scores are pruned, and what lets them
answer "what is Fairoaks like in November?" rather than "how good is ICON?".
They back the Climatology tab (`api/climatology.py`, all routes auth-only).

- **`airport_monthly_summary`** — `UNIQUE(month, icao)`. Category counts
  (`n_vfr`/`n_mvfr`/`n_ifr`/`n_lifr`), obscuration and precipitation counts
  (`n_fg`, `n_br`, `n_haze`, `n_ra`, `n_sn`, `n_ts`, `n_freezing`), ceiling and
  visibility **percentiles** (p10/p25/p50/p75/p90), wind mean/p50/p95 +
  `gust_max_kt`, threshold counts (`n_ceiling_below_500`, `_below_1500`,
  `n_visibility_below_5km`, `n_wind_over_25kt`), temperature min/max,
  `category_changes` (a volatility proxy), and `diurnal_json`.
- **`diurnal_json`** is the one non-obvious column: a per-hour-of-day map keyed
  by zero-padded `"HH"` (`"00".."23"`), each value `{n, n_ifr, n_ts, n_fog,
  n_precip, ceiling_p50}`. **Hours with no observations are omitted rather than
  zero-filled** — a consumer must treat a missing hour as "no data", not "clear",
  or a sparsely-reporting airport reads as reliably-VFR overnight.
- **`airport_daily_summary`** — `UNIQUE(date, icao)`, UTC date. The same
  category/obscuration counts plus `worst_category`, for calendar heatmaps and
  "worst day of the month" leaderboards. Added at the same time as the monthly
  table specifically because **daily granularity cannot be backfilled** once raw
  observations are pruned — the monthly table can be recomputed from dailies, but
  not the reverse.

Percentiles are stored, not recomputed, for the same reason the score rollups
store SUMs: a percentile is not additive, so "last 90 days" cannot be derived by
combining three monthly p50s. Windowed percentile requests go to the daily table
or to raw within the online window. Both rollups run from the same daily
scheduler tick (`rollup_month`/`rollup_day` and their `rollup_all_complete_*`
backfill variants in `tasks/airport_summary.py`), and both are idempotent
DELETE+INSERT. Retention (`tasks/retention.py::prune_raw_observations`) will not
prune a month until its rollup exists.

### `archive_manifest` — what has been safely archived

`UNIQUE(table_name, period)`; `period` is `YYYY-MM` for the monthly tables and
`YYYY-MM-DD` for snapshots. `file_path` is relative to the archive root so the
tree stays relocatable. This is the gate the pruner consults — see "Retention
and its gates" under Data Volume.

### `verification_cache` — pre-computed API responses
Serialized JSON for expensive dashboard/map queries, keyed by `cache_key` (`stats:{source}:{period}`, `bias_leaderboard:{model}:{days_out}:{period}`, `forecast_map:{day}:{hour}`; the `verif_map:*` family was removed in #154). `is_stale()` compares the cached `source_max_time` against live `MAX(observation_time)`/`MAX(fetched_at)` — live > cached means stale, and missing entries are always stale. `rebuild_all()` runs after each standalone cycle, after the daily-rollup refresh.

### `flight_verification_map` — thin flight↔airport linkage
Maps flights to corridor airports; `flight_id` FK with `ON DELETE CASCADE` (flight deletion removes the linkage, not the data). `observation_id` is nullable: the first cycle caches corridor resolution (`flight_id + icao + distance`) from the spatial query, and later cycles read ICAOs from here instead of re-querying. Airports that never produce a METAR get no observation-linked rows.

### `flights.verification_status` (added column)
Lifecycle `NULL → "collecting" → "complete" → "scored"`:
- `NULL` — not yet in the verification window (or no packs); checked for eligibility and promoted on first match.
- `"collecting"` — set on the first cycle that picks up the flight; subsequent cycles skip the spatial query and read cached ICAOs from the map.
- `"complete"` — set when `now > flight_end + 1h`; collection done, ready for scoring.
- `"scored"` — scoring done; no further collection or scoring.

The collection query `WHERE verification_status IS NULL OR verification_status NOT IN ('complete','scored')` picks up both NULL and collecting flights; scoring runs automatically after each collection cycle for flights in `"complete"` status.

## Standalone Verification Pipeline

### Intent

Flight-based verification is limited to airports along active flight routes. Standalone verification monitors ~690 pan-European watchlist airports, building a broader accuracy dataset independent of user activity.

### How It Differs from Flight-Based

| Aspect | Flight-Based | Standalone |
|--------|-------------|-----------|
| **Trigger** | Active flights in observation window | METAR ingest every 30 min; scoring at fixed hours (6, 9, 12, 15, 18 UTC); forecast fetch at 7/19 UTC |
| **Polling** | Every 10 minutes | Sleep until next fire time (no polling) |
| **Airports** | Flight corridor (15nm) | Watchlist (~690 pan-European airports) |
| **Forecast source** | Briefing pack forecasts.json | Independent Open-Meteo fetch + GRIB + sounding (ECMWF prefers direct GRIB) |
| **Models** | All models in briefing pack | GFS, ICON, ECMWF (3 models) |
| **Horizon** | D-0 through D-7 (per pack) | Per-model, from `forecast_grid.MAP_FORECAST_DAYS`: gfs 6d, ecmwf 6d, icon 4d (ICON-EU's ceiling GRIB stops at 120h) |
| **Score source tag** | `source='flight'` | `source='standalone'` |
| **Database** | `verification_observations` + scores | Same + `airport_forecast_snapshots` |

### Decoupled cycle types

`run_standalone_cycle(fetch_forecasts, score_observations)` now drives only forecast/scoring work — **METAR fetch was split out** into its own `run_metar_ingest_cycle` (every 30 min, `source='metar_ingest'`) so observations accumulate independently of model fetches. The flag combination maps to a `cycle_type` that names the `verification_cycles.source` tag:

| `(fetch, score)` | cycle_type | cycle source tag | Who runs it |
|---|---|---|---|
| `(True, False)` | `forecast` | `standalone_forecast` | `run_forecast_fetch_loop` at 07/19 UTC |
| `(False, True)` | `light` | `standalone_light` | `run_standalone_verification_loop` at 06/09/12/15/18 UTC |
| `(True, True)` | `full` | `standalone_full` | legacy combined; CLI/manual only, no longer scheduled |

Forecast cycles do Open-Meteo (+ECMWF GRIB) fetch, sounding enrichment, and GRIB cloud diagnostics, then store snapshots. Light cycles skip all fetching and score the latest stored snapshots against whatever observations the ingest loop has already persisted. **All scores land with `source='standalone'`** regardless of which cycle wrote them.

**Why**: separating METAR ingest (cheap, frequent) from forecast fetch (expensive, twice-daily, timed to fresh model runs) means scoring can run on a clean synoptic cadence without redundant API cost.

### Airport Watchlist

`tasks/airport_watchlist.py` discovers METAR-reporting airports. `DEFAULT_PREFIXES` is now the full pan-European set (33 prefixes: Western Europe, Nordics, Southern Europe, Central/Eastern Europe, Balkans, Baltics — ET/German military excluded), not the original LF/ED/EG/EH/EB/LS/LO seven. Sources: euro_aip DB + aviationweather.gov METAR endpoint (batch queries with `@prefix`, `_AWC_BATCH_SIZE = 400`).

The **committed `configs/airport_watchlist.json` is the operational source of truth**, not `DEFAULT_PREFIXES` — the loop reads the file, `discover` rewrites it. Currently 689 ICAOs (an airport only lands in the file if aviationweather actually returned a METAR for it, so the file is much smaller than the prefix candidate set). **Don't rerun `discover` over it as is**: it asks once, for the current moment, and rewrites the file, so it drops every airport closed at that time. The first list (Sunday 2026-04-05, 06:01Z) missed 110 reporting airports; on 2026-12-28 the 70 that answered in at least 8 of 15 past daytime samples (8-16 December, `date=` on the METAR endpoint) were added, leaving out 13 that rarely report and the ET codes. Quote the file's count, not the prefix list, when reasoning about scale.

**An airport's METAR can be issued under a code it is no longer stored under.** nav.db stores airports under their current ICAO code and keeps a superseded one as `alt_ident` (euro_aip 0.16.0): Logroño is `LERJ` in the Spanish AIP but its METAR/TAF are still issued as `LELO`. `discover_airports` therefore asks aviationweather for both codes and counts a report under `alt_ident` as the airport reporting; `load_watchlist_with_coords` accepts either code and returns the current one, so an older watchlist entry keeps working; and euro_aip's `RouteWeatherService` does the same for the observation fetch. Verification rows for such an airport are keyed by the current code from then on — Logroño's earlier rows sit under `LELO`.

Only the EU region is onboarded. `run_standalone_cycle(region=...)` accepts `eu|us|all`, but `us` raises — a US watchlist and model set would have to be added first (see the US-expansion work).

### Standalone Cycle Flow

```
METAR ingest cycle (run_metar_ingest_cycle, every 30 min):
  - Fetch METAR/TAF for exactly the watchlist airports, last 2 h (_METAR_INGEST_HOURS)
    → UPSERT verification_observations
    (source='metar_ingest' on the cycle row; observations are source-agnostic)

Forecast cycle (fetch_forecasts=True, score=False):
  A. Fetch forecasts per model: ECMWF from local GRIB when its init is fresher
     than Open-Meteo's; ICON from DWD GRIB (GRIB-primary, #914); GFS from
     Open-Meteo (batches of 100, with pressure levels)
  B. Enrich with sounding analysis + GRIB cloud diagnostics, store snapshots
  E. Prune old snapshots (>10 days)

Light cycle (fetch_forecasts=False, score=True):
  D. Score latest stored snapshots vs observations already in DB
     (no aviationweather.gov call — reads obs the ingest loop persisted)
  E. Prune old snapshots (>10 days)
```

### Sounding Enrichment

Forecast cycles fetch pressure-level data alongside surface fields from Open-Meteo. Each snapshot is enriched through `_enrich_with_sounding()`, a thin wrapper over `analysis/sounding/snapshot_fields.compute_snapshot_sounding_fields()` — one code path shared by the inline call and the pooled batch worker. That in turn calls `analyze_sounding_lite()` (the lite path — it does NOT compute Richardson/stability indicators, which is why the inline EDR calibration accumulator collects zero data; see [EDR calibration inert]):

- `sounding_ceiling_ft` — thermodynamic ceiling from pressure levels
- `sounding_cloud_base_ft` — lowest BKN/OVC cloud layer base
- `sounding_lowest_base_ft` / `nwp_layer_lowest_base_ft` — lowest base of any DD / model-native layer, FEW and SCT included (migration 108); the BKN/OVC-only columns drop exactly the bases the METAR `lowest_cloud_base_ft` is compared with, and ICON has no GRIB `cloud_base_ft` at all
- `sounding_convective_risk` — convective risk level (enum), thermo track
- `nwp_conv_risk` — the native track's verdict (`convective_nwp.risk_level`, migration 108), set exactly when `nwp_conv_method` is
- `freezing_level_ft`, `sounding_cape_jkg`, `sounding_cin_jkg`, `sounding_lifted_index`

During scoring (Phase D), `_build_sounding_proxy()` reconstructs a minimal `SoundingAnalysis`-like object from stored fields — avoids re-running analysis. If snapshot has no sounding data (pre-enrichment rows), proxy returns `None` and scoring skips sounding-based comparisons.

### Resilience

- **Chunk-level retry**: Open-Meteo fetch retries up to 3 times per batch of 100 airports with exponential backoff (5s, 10s)
- **Graceful degradation**: Failed chunks are skipped with a warning — partial cycles succeed
- **Error recording**: `_record_failed_cycle()` captures last 500 chars of traceback in the `error` column
- **Sounding fault tolerance**: `_enrich_with_sounding()` fails silently — surface data preserved
- **GRIB fallback**: GRIB failures logged but don't block the cycle

### GRIB-primary ICON and GFS snapshots (#914)

ICON snapshot rows (map cycle and alternates alike, both through
`fetch_model_snapshots`) are built from DWD ICON-EU GRIB, not Open-Meteo:
`standalone_grib.fetch_icon_snapshot_fields` downloads, per sampled step, the
isobaric files `t, relhum, u, v, fi` on 1000-200 hPa
(`ICON_SNAPSHOT_PRESSURE_LEVELS`, ~1 MB each, not the ~189 MB/h model-level
column the briefing reads) plus the #912 single-level surface files and the
predecessor step's accumulated precipitation. Every file is its own cache
entry in the shared `icon-eu` run directory (12 h TTL), so surface files a
briefing pulled are reused. A map cycle is ~25 steps × ~95 files (2,370 on
2026-10-25, ~2.46 GB on disk), retained only until `purge_old_runs` ages the
run out; an alternates ETA hour is ~100 files (~145 MB). Rows record precipitation as the step's mean hourly
rate (`precip_period_h = 1`), not a window total: consumers read the column as
hourly (#415).

- **Coverage per (airport, hour):** required surface fields (#912's
  `_REQUIRED_HOURLY_FIELDS`) and at least `_MIN_GRIB_SNAPSHOT_LEVELS` (8)
  levels. An airport with any uncovered hour is fetched from Open-Meteo and
  only its uncovered hours are kept, so an outage degrades to the old path one
  airport at a time. Off-grid hours (alternates ETA past +78 h) are uncovered
  by construction.
- **Switches:** `WB_GRIB_SNAPSHOTS=0` → Open-Meteo first, as before (a comma
  list limits models); `WB_GRIB_SNAPSHOTS_DRILL=icon` / `icon:half` discards
  GRIB rows after the build to exercise the fallback. Separate from
  `WB_GRIB_PRIMARY` so the map rolls back without touching briefings.
- **Alternates** pass `only_valid_time=eta`, so GRIB (cloud diag included,
  GFS too) is fetched for the ETA hour only. The Open-Meteo window is left
  alone: Open-Meteo bills any window up to 14 days as one.
- **ICON-D2 short range (#928):** an airport inside the D2 domain (bbox +
  validity mask, `_icon_d2_airports`) takes its rows for the D2 run's 48 h
  from ICON-D2, the newest published D2 run under its own init (#936,
  `icon_d2_run`; `WB_GRIB_SNAPSHOTS_D2_RUN=eu` → the run of the EU init, as
  #928). One ICON cycle therefore holds two inits; the map, artifact export
  and historical map pick the newest cycle with `snapshot_runs`. D2 isobaric files
  (`ICON_D2_SNAPSHOT_PRESSURE_LEVELS`, 11 levels), D2 surface files and D2's
  own cloud diagnostics (`fetch_icon_cloud_diag(variant=ICON_D2)`), which
  also give those rows their ceiling columns (the EU diagnostics skip them),
  plus D2's explicit storm fields (#953: the briefing's per-variable blobs and
  payload builder, corridor extrema 10 NM around each airport), so a D2 row's
  native convective grade is `nwp_explicit`, or NULL when the storm fields are
  unavailable, never the scheme path's false NONE. Meteorology: §71.
  A D2 hour short falls to ICON-EU, then Open-Meteo. D2 and EU download side
  by side, EU up front only for steps past 48 h or when some airport is
  outside D2 (EU files are whole-grid: bytes per step, not per airport); a
  D2 shortfall is topped up from EU after. A D2 pass with airports in the
  domain but 0 D2 rows logs WARNING `ICON_D2_SNAPSHOTS_EMPTY`.
  `WB_GRIB_SNAPSHOTS_D2=0` → EU only. Meteorology: §64.
- **Downloads:** `ensure_icon_snapshot_files` (and, for the cloud
  diagnostics, `ensure_icon_cloud_diag_files`) is the download-only half
  (same files and cache keys), for the per-flight pre-warm (#929), which
  plans with the same `icon_snapshot_fetch_plan` as the builder. A DWD 404
  snapshot file is not asked again for 10 min in the same process
  (`_ICON_404_TTL_S`), so a late run doesn't cost a 404 per file on every
  alternates search (the cloud-diag fetch is not memoised). The D2 validity
  mask and each airport's D2 verdict are kept per process.
- Log lines per model: `Model icon GRIB: analyzed N snapshots (D ICON-D2
  <run> from a/A airports, E ICON-EU <run>; …)` and `GRIB-primary icon snapshots: N/M airports
  fully from GRIB … K to Open-Meteo fallback (C calls)`. Airports outside
  ICON-EU (Azores, Svalbard, north of 70.5°N) always fall back: one call per
  cycle is the floor. More than 10 % of ≥ 50 airports on the fallback logs
  WARNING `GRIB_PRIMARY_FALLBACK_HIGH` (a DWD outage costs the old price); a
  builder exception logs ERROR `GRIB_PRIMARY_BUILDER_FAILED`.
- **GFS (#914, §65):** `standalone_grib.fetch_gfs_snapshot_fields` on #913's
  `read_gfs_grib_points`, with the reduced column (the 28 `gfs_sounding_levels()`,
  pgrb2 + pgrb2b, `GFS_SNAPSHOT_VARIABLES` = the mandatory five,
  ~102 MB/h, cached under its own key) and `every_previous_step=True` (each
  map hour's own f−1 / f−3 surface for the precipitation rate). The surface
  blob is the briefing's. Same coverage rule, switch and drill as ICON;
  `WB_GRIB_SNAPSHOTS=icon` rolls GFS back alone.

### Open-Meteo Batching

Standalone fetches surface + pressure-level variables for ~620 airports per forecast cycle. Requests are chunked into batches of 100 airports per Open-Meteo call (`_OPEN_METEO_BATCH_SIZE`). Chunk-level retry: up to 3 attempts with exponential backoff.

**Parse-time hour filtering (#236)**: the fetch passes `hour_filter` (the superset of sample hours, `forecast_grid.all_sample_hours()`) to `OpenMeteoClient.fetch_multi_point`, so only sample-hour slots are materialised as `HourlyForecast`/`PressureLevelData` objects. Without it, ~80% of the 6-day hourly response (28 pressure levels for GFS) was parsed into Pydantic objects only to be discarded — and stayed alive across the chunk's sounding analysis in up to 4 concurrent threads, dominating the fetch phase's transient memory. The wire payload still contains every hour; the filter bounds parse memory, not bandwidth.

### Scheduler Integration

The standalone subsystem now runs as **three independent loops** (disable individually with the matching env flag):

- **METAR ingest** (`run_metar_ingest_loop`, `DISABLE_METAR_INGEST=1`) — fires every 30 min on the half hour (`_METAR_INGEST_INTERVAL_SECONDS = 1800`), 200 s startup delay (lands before the standalone loop's 240 s). Runs `run_metar_ingest_cycle`, fetching METAR/TAF for the watchlist into `verification_observations`.
- **Forecast fetch** (`run_forecast_fetch_loop`, `DISABLE_FORECAST_FETCH=1`) — keyed to `FORECAST_FETCH_HOURS_UTC = [7, 19]` (constants live in `tasks/standalone_verification.py`, not the scheduler). Runs `run_standalone_cycle(fetch_forecasts=True, score_observations=False)`, timed so the ECMWF 00Z/12Z and Open-Meteo GFS deliveries have landed.
- **Verification** (`run_standalone_verification_loop`, `DISABLE_STANDALONE_VERIFICATION=1`) — keyed to `VERIFICATION_HOURS_UTC = [6, 9, 12, 15, 18]`. Runs `run_standalone_cycle(fetch_forecasts=False, score_observations=True)`, scoring stored snapshots against whatever observations the ingest loop has persisted (most recent fetch wins).

**Both hour-keyed loops fire at the hour + 15 min, not on the hour** (`_VERIFICATION_HOUR_OFFSET_SECONDS` / `_FORECAST_FETCH_HOUR_OFFSET_SECONDS` = 900). The offset is load-bearing on each side: verification waits so the HH:00 METAR ingest has fully landed, forecast fetch waits so the model deliveries have. So the real wall-clock schedule is 06:15/09:15/… and 07:15/19:15 — don't reason about cycle timing from the bare hour lists.

The forecast loop has one more step ahead of the cycle: it first calls `_try_ingest_snapshot_artifact()`, and if a home-compute node has delivered this cycle's SQLite artifact, **ingesting it replaces the local cycle entirely** and no fetch runs. Only on a miss does it sleep out the remainder of the offset, wait on marker freshness, and run the fallback cycle locally. That is why some production days have snapshots with no corresponding local forecast cycle row. The wait runs from HH:00 to HH+1:20 (`_ARTIFACT_WAIT_MAX_SECONDS`, 80 min; 50 before 2026-10-28, when the node's GRIB-primary cycle started landing at ~HH:52). The node runs a `standalone --prefetch` pass an hour earlier (06:15/18:15Z) that downloads the cycle's GFS/ICON GRIB into its cache and pulls the ECMWF run as it lands, so the cycle itself is mostly decode.

The hour-keyed loops compute the next fire hour and sleep until then (no polling), retry after 15 min on failure, use a 240 s startup delay, and trigger `cache_builder.rebuild_all` (after `rollup_today_and_pending`) on each successful verification cycle. The legacy combined cycle (`fetch_forecasts=True, score_observations=True`, cycle source `standalone_full`) is still callable from CLI/tests but is no longer scheduled.

### Subprocess isolation (issue #236)

Forecast and verification cycles run in a **short-lived child process**, not in the uvicorn process: `scheduler._run_standalone_cycle_supervised` spawns `python -m weatherbrief.verify standalone --forecast-only|--light --with-rollup --background` and waits on it. Why: the forecast cycle's transient working set (concurrent Open-Meteo chunk parsing + ~46K sounding analyses) ratcheted the uvicorn heap high-water mark; CPython/glibc never return that peak to the OS, so it became ~3 GB of permanent anon that the host swapped. The child returns the entire peak on exit.

Mechanics worth knowing:

- **Same code path as manual debugging** — the child *is* the CLI, so worktree reproduction is literally the production command.
- `--with-rollup` runs `run_post_cycle_tasks` (daily-stats rollup + cache rebuild, shared with the in-process fallback) inside the child, keeping that memory out of the parent too.
- `--background` renices the child and raises its `oom_score_adj`, so a cgroup OOM mid-cycle kills the disposable child, not the web process.
- The child gets `GRIB_DECODE_WORKERS` = `STANDALONE_ANALYSIS_WORKERS` (default 2; `0` restores the old inline behaviour) — a deliberate, bounded second pool in the cgroup (#448 PR B): the cycle's dominant cost is ~56K GIL-bound sounding analyses, now shipped to pool workers in ~100-profile batches (`analyze_sounding_batch_items` in `analysis/sounding/snapshot_fields.py`; the interactive alternates path shares the fetchers but stays inline). The child and its workers are reniced, so interactive work preempts them; a worker OOM kills only the disposable child's pool.
- Supervisor enforces a hard timeout (`STANDALONE_SUBPROCESS_TIMEOUT_S`, default 3 h) and records a failed `verification_cycles` row for children that die without writing one (SIGKILL/timeout never reach the in-cycle exception path); rows the child already wrote are not duplicated.
- **The child owns a process group and the supervisor cleans it up** (#451). Launched with `start_new_session=True`; after the child is gone — clean exit, crash, OOM kill or timeout — the supervisor sends the group a SIGKILL (`_killpg`), because pool workers *survive their parent's death* (a busy one is in a native call, an idle one blocks on `call_queue.get()`). The path that matters is the cgroup OOM killer, which SIGKILLs the child and leaves 2 workers holding 275 MB–1 GB apiece in the cgroup that just ran out of memory, making the next cycle likelier to die the same way; it fired 11 times in the 9 days to 2026-07-27, whereas the 3 h timeout has never fired. `_child_pgid` refuses to signal if the child somehow shares the supervisor's group, and the app-shutdown path sends SIGTERM (not KILL) so workers exit tidily. This bounds the blast radius of an OOM kill — it does not prevent one (see #490).
- **Rollback switch**: `STANDALONE_SUBPROCESS=0` reverts to the old in-process `asyncio.to_thread` path.
- `peak_rss_mb` on cycle rows now measures the child process (clean per-cycle attribution); `peak_cgroup_mb` semantics are unchanged. The 30-min METAR ingest stays in-process — too cheap to justify 48 spawns/day.

## Verification Stats & Digest

### Daily Digest Email

`notify/verification_email.py` sends a daily HTML + plaintext email at 08:00 UTC (configurable via `DIGEST_HOUR_UTC` env var; default chosen to land after the 07Z full-cycle results). Admin-only while testing. Accuracy color thresholds: green ≥80%, amber 60-80%, red <60%.

### Digest Data Model

`VerificationDigestData` contains: `period_label`, `activity` (ActivitySummary), `category_accuracy_today` / `category_accuracy_7d` (CategoryAccuracyRow lists), `notable_misses` (with directional severity — optimistic vs pessimistic), `category_bias` (CategoryBiasStats per model), `wind_advisory` (WindAdvisoryStats), `gust_accuracy` (GustAccuracyStats per model/days_out — the email renders D-0 only, the dashboard every lead time), `missed_warnings` (MissedWarning list).

### Admin Dashboard

`GET /api/admin/verification` (in `api/admin.py`) serves JSON for the web dashboard (`web/verification.html`). Source-filtered: flight and standalone stats are queried independently, never mixed. Dashboard shows category accuracy by model/days_out, notable misses, MAE trends, and the gust tile (both conditionings side by side — `gust_accuracy` is absent from cache entries written before #491, so the client treats it as empty until the next rebuild).

**Cache layer**: Unfiltered requests (no country/airport filter) use `verification_cache` for fast responses. If the cache is stale or missing, falls back to live query. Filtered requests always run live (small result sets). Cache is rebuilt after each standalone verification cycle via `rebuild_all()` in `cache_builder.py`.

### Daily Rollup (issue #154)

`tasks/verification_daily_rollup.py` aggregates raw `verification_scores` into `verification_daily_stats` after each standalone verification cycle. Grouped by (date, source, model, days_out, icao) — ~12K rows/day, ~4.5M/year. Pure SQL `INSERT … SELECT … GROUP BY` with `case()` expressions encoding the category/advisory direction logic; idempotent DELETE+INSERT.

`rollup_today_and_pending()` is what the scheduler calls: it rolls up every completed UTC day not yet summarised, then re-rolls today (partial). Today's rollup is re-done each cycle until the day completes, keeping the dashboard's "last 24h" window live without falling back to raw scans.

**Why this replaces the old query-time aggregation**: the dashboard rebuild that used to take ~32 min (most of it `rebuild_verification_map_cache` aggregating 2.7M raw rows 16 times) now reads ~4.5M small pre-aggregated rows and completes in seconds. Raw `verification_scores` becomes append-only storage for `get_notable_misses` / `get_missed_warnings` (which still need individual rows) and for any future re-derivation.

TAF rollup is out of scope: `taf_verification_scores` has no `model`/`days_out` columns (lead_hours instead), so it doesn't fit the daily key shape. The TAF pseudo-model continues to be aggregated at query time from raw — small volume, no perf concern.

### Monthly Rollup

`tasks/verification_rollup.py` aggregates raw `verification_scores` and `taf_verification_scores` into `verification_monthly_stats` once a month completes. Groups by (source, model, days_out, icao) and computes:
- Category direction counts (match/optimistic_1-2/pessimistic_1-2) — classifies whether forecast was too good (dangerous) or too conservative
- Advisory direction counts (match/optimistic/pessimistic)
- Continuous metrics: ceiling MAE + bias, visibility MAE, wind speed MAE, temperature MAE
- Hit/miss/false-alarm for precipitation and convection (model scores only)

Rollup is idempotent (delete + re-insert per month). Currently triggered manually; designed for offline/retention pipeline integration. The shape mirrors `verification_daily_stats` so a future monthly-roll-of-rollups can be a GROUP BY over the daily table.

### Query Functions

All in `tasks/verification_stats.py`. Every query accepts a `source` parameter ('flight' or 'standalone') to ensure isolation.

Which table a query reads depends only on the request shape (`_use_global()`
is "the request is unfiltered"):

| Request | NWP table | TAF table | Activity |
|---|---|---|---|
| Unfiltered | `verification_global_daily_stats` | `taf_verification_daily` | `verification_activity_daily` |
| Country/airport-filtered | `verification_daily_stats` | raw `taf_verification_scores` | raw `verification_scores` |

The two NWP tables declare identical column names, so the query bodies differ
only in which class `_nwp_daily_table()` hands them. Filtered requests keep the
per-airport table because the global one has no `icao` to filter on — and those
are the requests the dashboard never caches anyway.

The paths agree exactly on NWP numbers (the global table is the per-airport
table with `icao` summed away). Activity and TAF numbers do not: the rollups
are keyed by UTC date, so window edges snap to whole UTC days on every period
— a trailing-24h unfiltered request covers "yesterday all day + today so far".
Accepted by design; pinned by `test_activity_widens_to_utc_days_off_boundary`.
(The rollup path was behind a `VERIFICATION_GLOBAL_ROLLUP_READS` gate from
2026-08-04 until the gate was removed on 2026-10-16.)

NWP queries (post-#154) read from the daily rollup:

- `get_category_accuracy()` — category match rate per model/days_out; TAF added at query time from raw
- `get_category_bias_stats()` — match + 4 directional buckets (`_2` = "2 or more levels off")
- `get_wind_advisory_accuracy()` — advisory match rate; TAF added at query time
- `get_gust_accuracy()` — per model/days_out, both gust conditionings plus the over-warn ratio and hit count (#491). NWP from the rollup's additive sums; TAF joined to the observation at query time
- `get_optimistic_bias_leaderboard()` — `(n_cat_opt_1 + 2 * n_cat_opt_2) / n` per airport, descending. Drives the leaderboard view that replaced the bias map.

Still on raw `verification_scores` (need individual rows):

- `get_notable_misses()` — category busts with severity and direction
- `get_missed_warnings()` — WARNINGs that models failed to predict

Both are bounded by `limit` and scoped to D-0/D-1 over windows of ≤30 days,
comfortably inside the 90-day raw retention #522 introduced.

`get_activity_summary()` reads `verification_activity_daily` +
`COUNT(DISTINCT icao)` over `verification_daily_stats` for an unfiltered
request. A filtered request runs the raw `COUNT(DISTINCT observation_id)` path,
which is where the `FORCE INDEX (ix_verif_scores_source_time)` hint lives —
that index must never be dropped (six live consumers; see the rollout plan's
Phase 1).

### Removed in #154

- **`get_verification_map_data` / `rebuild_verification_map_cache`** — the per-airport accuracy map view was dropped (decided not useful enough to justify ~30 min cache rebuild cost).
- **`/api/maps/verification`** endpoint and `panel-verification` tab on `web/maps.html`.
- **`verif_map:*` cache keys** (16 entries per cycle).
- **`CategoryBiasStats.optimistic_3` / `pessimistic_3`** — collapsed into `_2` to match the daily/monthly rollup shape (the 3-step VFR↔LIFR case is rare and the leaderboard formula already weights `_2` for severity).

## Collection Loop (Flight-Based)

### Scheduler Integration

`scheduler.run_verification_loop` sits alongside the other async loops: 60 s startup delay, then `asyncio.to_thread(_run_verification_once)` → `collect_and_store` every `_VERIF_POLL_SECONDS`, logging and swallowing exceptions so one bad cycle doesn't kill the loop.

**Poll interval**: 10 minutes. METARs update every 30-60 minutes, SPECIs can be more frequent. 10 minutes gives good coverage without hammering aviationweather.gov.

### Finding Active Flights

`find_verifiable_flights(db)` in `tasks/verification.py`. Two-stage on purpose — SQL narrows, Python decides:

- **SQL**: join `BriefingPackRow` (a flight with no pack has nothing to score against), `departure_time <= now + 1h`, and `verification_status IS NULL OR NOT IN ('complete','scored')`. The NULL branch is written explicitly because SQL `NOT IN` is NULL-propagating — `status != 'complete'` alone would silently drop every never-touched flight, which is exactly the set the loop exists to pick up.
- **Python**: recompute `flight_end = departure + flight_duration_hours` and keep the flight while `now <= flight_end + 1h`. Done in Python because the window end is a per-row expression, and because stored datetimes may come back naive — they get stamped UTC here before comparison.

### Collection Flow

The key optimization: **gather all airports across all active flights first, deduplicate, make one batch fetch, then fan out results to flights.**

```
For each verification cycle:

Phase A — Gather & Deduplicate
  1. Find active flights (departure-1h ≤ now ≤ flight_end+1h, has ≥1 pack)
  2. For each flight, resolve corridor airports (15nm) from route waypoints
     - First cycle (verification_status=NULL → set to "collecting"):
       Spatial query via RouteWeatherService → cache (flight_id, icao, distance)
       in flight_verification_map (observation_id=NULL)
     - Subsequent cycles (verification_status="collecting"):
       Read ICAOs from existing map rows (no spatial query)
  3. Build a global dict:  icao → set[flight_id]
     Example: 5 flights through LFPG, 3 through EDDF, 2 through LSZH
     → unique ICAOs = {LFPG, EDDF, LSZH, ...}  (not 10 duplicate fetches)

Phase B — Batch Fetch (chunked if needed)
  4. Batch-fetch METAR/TAF for all unique ICAOs
     aviationweather.gov supports up to 400 ICAOs per request —
     if more, chunk into batches of 400 with a small delay (~1s) between calls
  5. Minimal network calls: ceil(N/400) per cycle, typically just 1

Phase C — Store & Link
  6. For each fetched result:
     a. Skip airports with no METAR data — don't store empty rows
     b. One-per-hour filter: if we already have an observation for this
        (icao, clock_hour), skip unless this one is closer to the top of hour
     c. UPSERT into verification_observations (dedup on icao + observation_time)
        → if METAR already stored from a previous cycle, skip
     d. Parse TAF: find applicable trend at observation_time, extract fields
     e. For each flight_id in icao_to_flights[icao]:
        → INSERT flight_verification_map row with observation_id
        (map rows without observation_id were created in Phase A for caching)

Phase D — Score (can be deferred to Phase 2 or batched separately)
  7. For each NEW observation × each linked flight's briefing packs:
     - Pick ONE pack per days_out: the latest pack for each calendar day
       (if user refreshed D-1 twice, only score against the last refresh)
     - Skip packs whose forecasts.json is missing (log warning)
     For each selected pack:
     a. Load forecasts.json for the pack
     b. Find route point closest to airport
     c. Find HourlyForecast closest to observation_time
     d. Compute deltas → INSERT into verification_scores
     e. Compute TAF vs METAR deltas → INSERT into taf_verification_scores

Phase E — Finalize
  8. For flights where now > flight_end + 1h:
     Mark flight verification_status = "complete"
```

**Why this matters**: On a busy day with 20 concurrent flights across similar European routes, many share LFPG, EDDF, EHAM, etc. Without dedup, we'd fetch the same METAR 10+ times per cycle. With dedup, it's one batch call for ~50-100 unique ICAOs regardless of flight count.

### Corridor Width

**15nm** default (tighter than the 30nm briefing corridor). This balances:
- Enough airports for meaningful coverage
- Not so many that we store noise from distant fields

Set by `_DEFAULT_CORRIDOR_NM = 15.0` in `tasks/verification.py`, threaded through `gather_airports`/`collect_and_store` as a `corridor_nm` parameter (NOT an env var — change the constant or pass the arg).

## Scoring Logic

### Core Principle: Verify What Users See

Verification must score **the same derivations used in advisories** — not independent calculations. If advisories use `reconcile_ceiling()` for ceiling, verification uses `reconcile_ceiling()`. If advisories use `compute_wind_advisory()` with preloaded runway data, verification uses the same function.

This means: if we improve how we derive ceiling or classify flight categories in the advisory pipeline, the verification stats for new observations will naturally reflect that improvement. The verification database becomes a measure of **advisory quality**, not just raw model quality. Over time, we can track whether advisory logic changes actually improved accuracy.

### Model → METAR Comparison

Every derived value must use **the same function the advisory pipeline uses**. The table below maps each scored field to its advisory-pipeline source:

| Scored field | Advisory function | Location | Inputs |
|-------------|-------------------|----------|--------|
| Model ceiling | `reconcile_ceiling(sounding, hourly)` | `analysis/airport_conditions.py` | `SoundingAnalysis` + `HourlyForecast` → min of sounding & NWP ceiling |
| Model visibility | `hourly.visibility_m / 1609.34` (→ statute miles) | `analysis/airport_conditions.py` | Direct from model, converted to SM like advisories do |
| Model flight category | `classify_flight_category(ceiling_ft, visibility_m=)` | `analysis/airport_conditions.py` | FAA ceiling + 1/3 SM edges; VFR from 8000 m (meteorology-decisions §48) |
| Model wind advisory | `compute_wind_advisory(dir, speed, gust, runway_ends)` | `tasks/route_weather.py` | Same thresholds: xw ≥15kt amber, ≥25kt red; gust ≥25/35kt |
| Model lowest cloud base | `model_cloud_base_agl(base, model, elev)` → `lowest_base_delta_ft` | `tasks/scoring.py` | Model's own base (snapshot `cloud_base_ft` / `nwp_cloud_diagnostics.low.base_ft`) vs METAR lowest FEW/SCT/BKN/OVC base (#793, #806) |
| Model gust | `hourly.wind_gusts_10m_kt` (stored raw + delta + flag) | `tasks/verification_gust.py` | `forecast_shows_gust()` applies the METAR ~10 kt criterion to the forecast |
| Model precipitation | `hourly.precipitation_mm > 0 or hourly.snowfall_cm > 0` | `analysis/sounding/precipitation.py` (`assess_precipitation`) | Same check as `assess_precipitation()` |
| Model convection | `sounding.convective.risk_level` from `assess_convective_thermo()` | `analysis/sounding/convective.py` | CAPE thresholds: 50/300/1000/2000 J/kg, CIN suppression |

The real entry point is `_score_model_vs_metar()` in `tasks/scoring.py` (and
`_score_cycle()` on the standalone side). There is **no `VerificationScore`
Pydantic model** — scoring writes `VerificationScoreRow` ORM rows directly, so
read `db/models.py` for the field list rather than looking for a schema class.

Shape of one score: take the observation, the nearest-hour `HourlyForecast` and
the matching `SoundingAnalysis`, run each row of the table above, then store
`obs_*` and `model_*` side by side for the categorical fields (flight category,
wind advisory, precipitation, convection) and a signed `*_delta_*` for the
continuous ones. Sign convention throughout: **`delta = forecast - observed`**.
`lead_hours` is `(observation_time - model_init_time)` in whole hours; wind
direction uses a circular delta, never a plain subtraction.

**Ceiling datum.** Every ceiling that meets a METAR ceiling in a delta is first
converted to **AGL**, because the METAR side always is. `model_ceiling` gets
this from `reconcile_ceiling(..., field_elevation_ft=…, model=…)`; the extra
`cloud_base_delta_ft` on the standalone path and `lowest_base_delta_ft` on both
paths convert the model cloud base with `scoring.model_cloud_base_agl` (the same
`to_agl_ceiling` + `_nwp_ceiling_is_agl` helpers) before differencing.
`lcl_delta_ft` is the exception that looks like a bug: `lcl_ft` is the Espy
surface approximation, a height above the *station*, so it is already AGL and
must not have field elevation subtracted. Field elevations come from
`get_airport_elevations`; when the lookup fails, scoring degrades to the legacy
datum-naive deltas rather than failing the cycle. (#441 finding #3)

### TAF → METAR Comparison

TAF fields are already parsed and stored in `verification_observations`. The TAF-derived flight category uses the same `classify_flight_category()` as advisories.

The implementation is `_score_taf_vs_metar()` in `tasks/scoring.py`, writing
`TafVerificationScoreRow`. Same idea, fewer inputs: everything it needs is
already on the observation row (`taf_*` fields were parsed and stored at
collection time), so it never touches a briefing pack. It returns nothing when
`taf_flight_category` is missing, derives the TAF's wind advisory with the same
`compute_wind_advisory()` + runway ends as the METAR side, and keys
`lead_hours` off `taf_issue_time` rather than a model init.

### Gust: Two Conditionings, Never Blended (#491)

Gust accuracy is the one metric where a single averaged number is actively misleading, so `tasks/verification_gust.py` owns the definitions and everything downstream (scoring, both rollups, `get_gust_accuracy`, the dashboard tile) derives from them:

- **Sign** — `delta = forecast − observed`, like every other delta.
- **Realised peak** — `obs_gust` if the METAR reports a gust group, else `obs_wind`. No gust group means the peak *is* the mean, not that the peak is unknown.
- **"The forecast shows a gust"** — `forecast_gust − forecast_wind ≥ 10 kt`, the same criterion that puts a gust group on a METAR. Persisted per model score as `model_gust_flag`; the TAF equivalent is "the applicable trend carries a gust group".
- **Report both conditionings side by side:**
  - *forecast-flagged* hours — on the hours a model calls a gust, it sits **~+7 kt above** the realised peak, and ~80% of those hours the airport wasn't gusting at all. (This is the "why does the gust layer sit above the TAFs?" view.)
  - *obs-flagged* hours — on the hours a METAR does report a gust, the model gust lands **4–13 kt below** the true peak. (The extreme-day view.)
  - TAF over-flags gust *frequency* ~4× but gets the *size* right (±1 kt).

The two select different, mostly non-overlapping samples. Collapsing them into one average is what made the first ad-hoc pass (EGLL/LFPG/EDDF, Apr–Jul 2026) look self-contradictory.

### What counts as observed convection (#793)

Two observed definitions, used by two different scores; keep them apart.

- **METAR side** (`obs_has_convection` on `verification_scores`, `_has_thunderstorm` in `tasks/scoring.py`): any present-weather group containing `TS`, at any intensity and **including `VCTS`**; recent weather (`RE…`) excluded. The same reading as the live layer's `convective_tags`. Fixed in 72478a5a (bare `TS` only had missed `+TSRA`/`TSRA`/`-TSRA`, about two thirds of thunderstorm METARs); rows scored before keep their old value. VCTS counts because it reports a storm 8–16 km from the field, inside the grid box an airport-point forecast represents and inside the 10/20 NM discs the radar/lightning score uses. CB/TCU alone do not count as convection here; they are on the observation row (`convective_cloud`) for a score that wants them. **Open:** the owner has not yet confirmed VCTS-in for calibration (#793 item 4).
- **Archive side** (`verify convective-score`, `tasks/convective_verification.py`): forecast yes = the `--risk-source` verdict ≥ `moderate`: `thermo` (`sounding_convective_risk`, default), `nwp` (`nwp_conv_risk`, rows from migration 108 on) or `graded` (native where the row has a native assessment, thermo where `nwp_conv_method` is NULL — the grader's fallback, before its grade floors; a pre-108 row with a native assessment drops out rather than scoring thermo; the nine ICON runs that stored a false NONE, `ICON_D2_FALSE_NATIVE_RUNS` in `meteorology-decisions.md` §71, read as having no native assessment); observed yes = radar max ≥ 41 dBZ within 10 NM (adequately covered frame) **or** any flash within 20 NM, in the frames valid `[hour − 30 min, hour + 30 min)` around the forecast hour. Every scored hour needs both sources (≥ 1 covered radar frame **and** ≥ 1 lightning frame in the hour), whatever it observed; otherwise the hour is unknown and dropped, so an outage never scores as a correct negative, and an under-covered hour never enters the sample only because lightning struck. Output: hits / misses / false alarms / correct negatives with POD, FAR, CSI and bias per model and `days_out` (calendar-date difference, as everywhere here); `--pairs-out` writes the per-hour pairs with both verdicts, every convective and stability snapshot column (`PAIR_COLUMNS`; NULL where an older archive file lacks one), max dBZ, flashes and highest top FL for threshold work (#791). Offline, DuckDB over the two Parquet archives (`pip install -e ".[analysis]"`); the server never runs it. The observed archive starts 2026-10-01, so the first convective season in it is summer 2027.

### Observation Frequency: One Routine Report Per 30-Minute Bucket

METARs are issued every 30-60 minutes. To avoid inflating the dataset with near-duplicate observations, **keep at most one routine observation per airport per 30-minute bucket** (`[HH:00, HH:30)` and `[HH:30, HH+1:00)`). The `UNIQUE(icao, observation_time)` constraint handles exact dedup; the bucket filter is applied during collection, before insertion, and keeps the first arrival — a stored observation is never replaced, since scores and FK references may already point at it.

**SPECIs are exempt at both ends** (#562). A SPECI is issued precisely when conditions changed significantly — thunderstorm onset, ceiling collapse, visibility crossing a threshold, CB appearing — so it is the observation class the convective and ceiling verification work most needs. It is never skipped by the bucket filter, and it never *claims* a bucket either; without that second half an early SPECI would block the routine METAR behind it, keeping one report per bucket as before but the wrong one.

Storing SPECIs must not move any existing metric, and three consumers read the observation table directly enough to be affected. Each is handled deliberately:

| consumer | exposure | resolution |
|---|---|---|
| `score_flight` | one score per linked observation | SPECIs are stored but **never linked** into `flight_verification_map` |
| `_score_cycle` (standalone) | keeps the observation *closest* to cycle time from a ±90 min window, so a SPECI can displace the routine report | reads through `routine_observation_filter()` |
| `airport_summary` climatology | percentiles and threshold counts assume a sample regular in time | reads through `routine_observation_filter()` |

Everything reaching observations *through* `verification_scores` or `flight_verification_map` (`verification_stats`, `verification_gust`, the daily rollups) is protected structurally — SPECIs never enter either. `archive` and `retention` deliberately see every row.

`map_queries` shows the most recent observation per airport and **does** now surface a SPECI when one is the latest report. That is a display surface, not a metric, and the freshest actual observation is the correct thing to show.

**Flight linkage is bounded by the flight's own window.** `fetch_observations_batch` is shared by the flight and standalone paths and returns every report in euro_aip's ~3 h window, so `store_observations` links a routine observation to a flight only when its time falls inside `[departure - 1h, departure + duration + 1h]` — the same bounds `find_verifiable_flights` and `finalize_completed_flights` use. Without it a flight's first collection cycle would link METARs from before its window opened, and two flights whose corridors share an airport would each pick up the other's earlier observations; `score_flight` scores one row per linked observation and applies no window filter of its own. Observations outside the window are still **stored** — they are ground truth for the standalone dataset and for offline analysis — just not attributed to a flight.

(The figures here predate euro_aip 0.26 and were held down by aviationweather.gov cutting each answer at 400 reports; expect about 6 per airport since.) Measured, the feed returns a mean of **1.4–1.9 reports per airport per fetch** (400 watchlist airports, 2026-08-20), not the six a 30-minute cadence over a 3 h window would suggest, so the exact-dedup lookup per stored observation grows by roughly half again rather than sixfold. Each is an indexed hit on `uq_verif_obs_icao_time`.

### Scoring Window Limitations

`route_analyses.json` stores soundings for the **flight window hours** only (departure through arrival). Observations collected in the 1h buffer before departure or after arrival may not have a matching sounding hour. In this case:
- **Ceiling/convection**: Fall back to the nearest available sounding hour (first or last hour of the flight window). The error from this approximation is small — ceiling patterns don't change dramatically in 1 hour.
- **Surface fields** (visibility, wind, temperature): `forecasts.json` typically has a wider hourly range and should cover the buffer. If not, skip scoring for that observation.

### Accessing Model Data for Scoring

For each observation the flight-based scorer needs a `SoundingAnalysis` and an
`HourlyForecast` at the nearest route point and nearest hour, both pulled from
the briefing pack's stored artifacts (`_load_pack_data` in `tasks/scoring.py`):

- **Nearest point** — `_find_nearest_route_point()` walks cumulative
  great-circle distance along the route, same logic as
  `run_observation_comparison()`. Route points are ~20 nm apart and the
  corridor is 15 nm, so the off-route error is bounded and small.
- **Ceiling + convection** come from `route_analyses.json` — the
  `RoutePointAnalysis` at that index, its per-model `SoundingAnalysis`.
- **Surface fields** come from `forecasts.json` — the nearest waypoint's
  `WaypointForecast`, resolved to the hour nearest `observation_time`. This is
  a separate lookup because the two artifacts have different spatial and
  temporal grids; see "Scoring Window Limitations" for what happens when only
  one of them covers the observation.
- **Runways** are batch-loaded once per cycle via `get_runway_ends()`
  (`airports.py`) rather than per observation, and field elevations likewise
  via `get_airport_elevations()` for the AGL conversion.

## CLI Interface

```bash
# Manual collection (all active flights, or one via --flight-id; --corridor NM)
python -m weatherbrief.verify collect --flight-id "LFPG-EDDF-2026-04-01-abc123"

# Score completed flights (no flag scores all; --flight-id for one)
python -m weatherbrief.verify score

# Backfill: re-run scoring after code changes (--flight-id optional)
python -m weatherbrief.verify backfill --flight-id "LFPG-EDDF-2026-04-01-abc123"

# Backfill the gust columns from migration 083 (#491). TAF reaches all history;
# model gust only the un-pruned snapshot window (--days, default 10). Model
# rows whose scored snapshot can't be pinned down (several forecast hours in
# the ±90 min window, no stored wind delta to separate them) stay NULL by
# design — see _pick_scored_snapshot.
python -m weatherbrief.verify backfill-gust
python -m weatherbrief.verify backfill-gust --taf-only

# Export accuracy data (--table observations | scores | taf-scores; the score
# tables are exported joined to their observation, so forecast gust and
# observed gust land in the same record)
python -m weatherbrief.verify export --format csv --output accuracy.csv
python -m weatherbrief.verify export --table scores --source standalone \
    --model ecmwf --format csv --output scores.csv

# Cloud layers / lowest base / CB-TCU from metar_raw (migration 107, #793).
# --archive also writes derived side files for archived (pruned) months.
python -m weatherbrief.verify backfill-cloud-layers [--dry-run] [--archive]

# Forecast convective risk vs observed radar/lightning, from the Parquet
# archives (needs duckdb: pip install -e ".[analysis]")
python -m weatherbrief.verify convective-score [--risk moderate] [--dbz 41] \
    [--since 2027-05-01] [--until 2027-10-01] [--pairs-out pairs.parquet]

# Summary statistics (--source flight|standalone, --model, --icao)
python -m weatherbrief.verify stats --source standalone

# Standalone cycle (subprocess entry point): --light | --forecast-only,
# plus --with-rollup / --background as the scheduler invokes it.
# --region eu|us|all — only 'eu' is onboarded, 'us' errors.
python -m weatherbrief.verify standalone --light --with-rollup --background

# Home-compute offload: emit the cycle's fresh snapshots as a portable SQLite
# artifact, then import it on the serving replica (checksum-verified).
# an hour earlier on the node: warm the GRIB cache, store nothing
python -m weatherbrief.verify standalone --prefetch
python -m weatherbrief.verify standalone --forecast-only --emit-artifact eu-YYYYMMDD.sqlite
python -m weatherbrief.verify ingest-artifact <path>

# Preview / send the admin verification digest email
python -m weatherbrief.verify digest --period 24h [--send] [--json]

# Discover watchlist airports (rewrites configs/airport_watchlist.json — the
# operational source of truth); rebuild dashboard cache; climatology rollup
python -m weatherbrief.verify discover --prefixes LF,ED,EG
python -m weatherbrief.verify rebuild-cache
python -m weatherbrief.verify rollup-summary   # airport_monthly/daily_summary

# Daily rollups (all four tables). --rebuild re-rolls every existing day —
# this is the #522 Phase 1 backfill.
python -m weatherbrief.verify rollup-daily-stats [--day YYYY-MM-DD] [--rebuild]

# Monthly stats, rolled from the daily table (#522 Phase 4)
python -m weatherbrief.verify rollup-monthly-stats [--month YYYY-MM] [--rebuild]

# Parquet archive (#522 Phase 2). `run` archives newly-final periods,
# `backfill` walks all completed history filling gaps, `verify` rechecks
# sha256 + live row counts.
python -m weatherbrief.verify archive backfill --dry-run
python -m weatherbrief.verify archive run|backfill|list|verify [--table scores]

# Raw prune (#522 Phase 3). Without --apply this only reports which months
# pass both gates and why the others don't — the safe way to validate a
# retention setting before a single row is deleted.
python -m weatherbrief.verify prune-raw --retain-days 90 [--apply]
```

## Data Volume and Storage Tiers (#522)

The original "negligible at any realistic scale" estimate was written for the
flight-based track alone and was off by ~250×. Standalone monitoring of ~620
airports across three models changed the arithmetic completely. Measured in
production mid-2026 (a snapshot, not a live number — re-measure before sizing
anything on it):

| Table | Rows | Size | Growth |
|---|---|---|---|
| `verification_scores` | 8.8M | ~3 GB (2 GB of it indexes) | ~1.5M rows/month |
| `verification_observations` | 2.3M | ~890 MB | ~800K rows/month |
| `verification_daily_stats` | 1.1M | — | ~12K rows/day |
| `taf_verification_scores` | 330K | — | — |

Against a shared MySQL server with a 1 GB InnoDB buffer pool. Meanwhile every
dashboard/digest read window is ≤90 days, so old raw rows serve no live query:
they are cold data stored in the most expensive format available.

### Three tiers

| Tier | Store | Retention | Serves |
|---|---|---|---|
| **Raw operational** | MySQL (`verification_observations`, `verification_scores`, `taf_verification_scores`, `airport_forecast_snapshots`) | 90 days (snapshots 10, unchanged) | scoring, rollup jobs, notable-misses/missed-warnings, ad-hoc debugging |
| **Aggregates** | MySQL rollup tables (per-airport daily, global daily, TAF daily, activity, monthly) | forever | all dashboard/digest/leaderboard reads |
| **Row-level archive** | Parquet in `DATA_DIR/archive/verification/` | forever | re-scoring, calibration, data science (DuckDB), Historical tab beyond the raw window |

"Keep data forever" survives — it just moves down a tier. The accuracy dataset
still grows without bound; it grows in Parquet rather than in InnoDB.

### Archive layout

```
DATA_DIR/archive/verification/
  observations/YYYY-MM.parquet
  scores/YYYY-MM.parquet
  taf_scores/YYYY-MM.parquet
  snapshots/YYYY-MM-DD.parquet
```

Monthly for the score/observation tables, daily for snapshots — partitioned by
**`fetched_at`** UTC date, not `forecast_hour`, so archive partitions line up
exactly with the existing 10-day prune predicate (DuckDB filters on
`forecast_hour` inside the files fine). zstd compression. Columns are 1:1 with
the ORM tables **including `id`**, so `scores.observation_id → observations.id`
joins work in DuckDB. Datetimes are written as UTC-aware microsecond
timestamps — MySQL hands back naive values, and UTC is stamped explicitly
rather than left as a convention a future reader has to rediscover.

**Why snapshots are archived at all:** they are the only record of what the
forecast actually *said* — scores keep deltas. The gust work (#491) had to
denormalise `model_wind_gust_kt` onto the score row precisely because
snapshots are pruned at 10 days; the archive generalises that lesson and makes
re-scoring history with improved scoring logic possible.

**Source of truth is the database, not the inbox artifacts:** the
droplet-fallback compute path writes snapshots straight to MySQL and never
emits an artifact, so the SQLite inbox has holes on node-failure days.

### Archive finality and the manifest

`archive_manifest(table_name, period, row_count, max_id, file_path, sha256,
created_at)` with `UNIQUE(table_name, period)` records every written file.
Each write is: keyset-paginated SELECT → Parquet temp file → recount live rows
**after** the write and compare → fsync (file and directory) → atomic rename →
upsert the manifest. The recount comes after the write on purpose: a row
landing mid-write is either picked up by the keyset (ids ascend) or caught by
the mismatch, whereas a count taken beforehand would match in both cases and
record a manifest for a file missing a row. Snapshot pages (`seek_first_id`, #1061) start
the keyset at the day's `MIN(id)` over `ix_afs_fetched`. From 0, MySQL served
`ORDER BY id LIMIT` by walking the primary key through every older day still
held (916,600 rows examined for one 50K page); seeded, the page reads ~50K.
Only tables whose time column is indexed opt in: a MIN over
`verification_scores.observation_time` would itself be a full scan. A failed verification discards the
temp file and writes no manifest row, so a broken archive can never authorise
a delete.

`max_id` — the highest source primary key in the file — is what makes the
Phase 3 delete gate exact. Keys are monotonic, so any row inserted after the
archive was written has a higher `id` whatever its timestamp (a backfilled old
METAR included), and the gate asks "is any live row newer than the archive?"
rather than "do the counts still match". Counts cannot answer that once
pruning starts: pruning deliberately leaves `source='flight'` rows behind, so
a pruned month's live count sits permanently below its archived count, and a
count-equality gate would report every pruned month as broken forever.

A period is archived only once it can no longer change: monthly tables at ≥10
days into the following month (late scores can't arrive past the 10-day
snapshot window, and the current month is never archived); snapshots at D+2
(rows are immutable after insert, and the compute-node artifact ingest
restamps `fetched_at` at ingest time).

### Retention and its gates

`tasks/retention.prune_raw_observations` deletes whole months only, and only
months that pass **both** gates: the `airport_monthly_summary` climatology gate
*and*, for all three monthly tables, an `archive_manifest` row whose Parquet
file still exists, still hashes to the recorded sha256, and whose `max_id`
covers every live row in the month. A manifest row alone is not enough — it is
a database fact about a file on a filesystem that can lose or corrupt it, and
the gate authorises deleting the only other copy. No manifest, missing file,
bad checksum, or newer live rows → no delete, logged loudly.

Months with nothing left to delete are skipped *before* the gate runs, which
is what keeps "this month is done" distinguishable from "the archive is
broken" — and keeps the file re-hash off the daily path for every month
already pruned.

Deletes run in 5,000-row batches with a commit per batch, walking a day at a
time — never one multi-month statement on the shared server.

Exemptions, none optional:

- **`source='flight'` scores are never pruned** — tiny volume, pilot/debrief
  context, ERA5 re-analysis value. Mirrors the debriefed-flights T2 exemption.
- **Observations referenced by `flight_verification_map` survive**, as do
  observations that still carry a flight score. Observations are shared between
  tracks and have no source column of their own, so the mapping is what
  identifies flight-linked ground truth; deleting one would cascade into the
  exempt flight scores hanging off it.

The snapshot prune (`_prune_old_snapshots`, 10 days) applies the same gate per
`fetched_at` day — but only once archiving is actually enabled,
because with the archive off there would never be a manifest and a bounded
table would become unbounded.

With the archive on, the gate also changes the snapshot prune's failure mode:
if archiving stalls, snapshots stop being pruned and the table grows without
limit. It warns (`Snapshot prune: N day(s) past retention are not safely
archived`) rather than failing.

Once raw rows are pruned, the Parquet archive is their only online copy, and
one live feature reads it: the Historical tab (#629) loads observations for
months past the raw window from the monthly archive
(`archive.read_archived_rows`). It only looks there when
`VERIFICATION_RAW_RETENTION_DAYS` is set — so set the gate *before* any manual
prune, never after. `read_archived_rows` returns `None` for a requested column
a file predates (`report_type` was added to observations after April–August
were archived); keep that tolerance when adding columns to archived tables.

`max_id` catches rows inserted after archiving, not rows updated in place: a
repair to an already-archived month must re-archive it (`--force`) before it
is pruned. There is no Parquet → MySQL re-import tool.

The `eu-*/us-*.sqlite` transport artifacts in `SNAPSHOT_INBOX_DIR` are not the
app's to clean. The container mounts the inbox read-only, so the Mac mini's
forecast runner prunes it instead, deleting artifacts older than 7 days by
arrival time after each successful push. Nothing re-reads an old artifact.

### Phase gates

`tasks/verification_tiering.py` owns every gate. Defaults are the pre-#522
behaviour, so a fresh deployment archives and prunes nothing until configured;
`designs/plans/verification-data-tiering.md` is the rollout runbook and the
record of how production was switched over.

| Env var | Default | Production | Meaning |
|---|---|---|---|
| `VERIFICATION_ARCHIVE_ENABLED` | `0` | `1` (since 2026-08-19) | Retention loop runs the Parquet archive writer; snapshot prune becomes archive-gated |
| `VERIFICATION_RAW_RETENTION_DAYS` | `9999` (disabled) | `90` (since 2026-10-15) | Online window for raw obs/scores/TAF scores |
| `VERIFICATION_PRUNE_REQUIRE_ARCHIVE` | `1` | `1` | No verified manifest → no delete |
| `VERIFICATION_MONTHLY_ROLLUP_ENABLED` | `0` | off | Retention loop rolls completed months |
| `VERIFICATION_DAILY_STATS_RETENTION_MONTHS` | `0` (keep) | off | Prune daily stats older than N months |

CLI: `python -m weatherbrief.verify archive run|backfill|list|verify`,
`prune-raw [--retain-days N] [--apply]`, `rollup-monthly-stats`. DuckDB query
recipes live in the `tasks/archive.py` module docstring.

## Accuracy Metrics & Queries

Dashboard and digest breakdowns — per-model accuracy at lead time, TAF-vs-model, regional (ICAO prefix), seasonal, and IFR-only — are implemented in the query functions noted under "Query Functions" above (and `db/models.py`). Prefer querying the additive rollup tables (`verification_daily_stats` / `verification_monthly_stats`) over raw `verification_scores` for aggregate metrics; the rollups exist precisely so the dashboard avoids full scans.

## Key Design Choices

| Decision | Rationale |
|----------|-----------|
| Observations independent of flights | Dedup across flights, survives account deletion, anonymized community data |
| Thin mapping table with CASCADE | Flight deletion removes linkage, not data |
| UNIQUE(icao, observation_time) | Natural dedup key — same METAR never stored twice |
| TAF verification as separate table | Different key structure (taf_issue_time), different semantics |
| TAF scored per METAR | Same TAF scored against multiple METARs — shows accuracy across its validity period |
| 15nm corridor (not 30nm) | Tighter = fewer noisy small airfields, still catches alternates |
| 10-min poll interval | METARs update ~30-60min, SPECIs more frequent; good coverage vs API load |
| Pre-computed sounding ceiling | Reuse `sounding_ceiling_ft` from `route_analyses.json` — no recomputation, nearest-hour is close enough |
| Wind advisory with preloaded runways | `get_runway_ends()` batch-loads from cached euro_aip model, no extra DB queries |
| One pack per days_out | Score against the latest briefing pack per calendar day — avoids near-duplicate scores from same-day refreshes |
| Score all packs including stale ones | D-7/D-3 packs scored even without D-0 — builds accuracy stats per lead time independently |
| Score after collection cycle | Scoring is an independent process that runs after each collection cycle; can be re-run via CLI |
| observation_id FK on scores | `verification_scores` has FK to `verification_observations.id` for clean joins and referential integrity |
| UPSERT idempotency for concurrency | INSERT OR IGNORE / ON CONFLICT DO NOTHING — safe if cycles overlap; no explicit locking needed |
| Skip airports without METAR | Don't store empty rows — only airports with actual METAR data enter the database |
| One observation per airport per hour | Avoids inflating dataset with near-duplicate METARs; keep the one closest to top of hour |
| Cache airport resolution | Spatial query runs once per flight (status NULL→"collecting"); subsequent cycles read ICAOs from `flight_verification_map` |
| Batch fetch with chunking | Chunk ICAOs into calls of 400; `euro_aip` ≥ 0.26 splits them further, since aviationweather.gov cuts an answer at 400 *reports* with ~1s delay between calls |
| Skip packs without forecasts.json | Log warning, don't error — shouldn't happen for active flights but safe for backfill |
| CLI for backfill/export | Can run independently of web process, enables data science workflows |
| Store all fields, not just deltas | Raw observations enable future metrics we haven't thought of yet |
| Keep data forever — but tiered (#522) | The growing accuracy dataset is still the point; it grows in Parquet rather than InnoDB. Aggregates and row-level archive are both permanent, only the *online* raw window is bounded |
| Global rollup derived from the per-airport one | A second pass over raw could drift from the per-airport numbers; a `GROUP BY` over them structurally cannot |
| Activity counts get their own table | `COUNT(DISTINCT observation_id)` can't survive a per-group rollup (one obs → N scores) and is exactly the query that went pathological at 7d/30d (#448) |
| Archive by DB, not by inbox artifact | The droplet-fallback compute path writes snapshots straight to MySQL and emits no artifact, so the inbox has holes on node-failure days |
| Archive snapshots at all | They are the only record of what the forecast *said*; #491 had to denormalise the model gust onto scores precisely because they get pruned at 10 days |
| Manifest gate on every delete | After pruning, Parquet is the only copy — "the archive job was silently broken" must never be discoverable only after the rows are gone |
| Flight scores and flight-linked observations exempt from pruning | Tiny volume, pilot/debrief context, ERA5 re-analysis value; and observations are shared between tracks, so deleting one would cascade into an exempt flight score |
| Batched deletes with a commit per batch | Shared MySQL server with a 1 GB buffer pool — one multi-month DELETE would hold a huge transaction and stall every other client |
| Monthly rollup reads the daily table | The daily SUM columns were designed to compose this way; the old load-a-month-of-ORM-rows path derived the month independently and could drift from the days |
| A month waits for its days | A month is the sum of its days, so rolling one with a real gap writes a permanently undercounted aggregate that the "already rolled" set would never revisit. A day with *no* scores isn't a gap — gating on that instead would defer a month forever |
| `rollup_day` invalidates its month | Otherwise "already rolled" is a one-way ratchet and a late backfill could never reach the monthly aggregate |
| `max_id`, not row counts, in the delete gate | Counts stop being comparable the moment pruning starts leaving exempt rows behind; monotonic keys answer "is anything live newer than the archive?" exactly |
| Dual-track (flight + standalone) | Flight-based provides real route context; standalone provides broader coverage independent of user activity |
| Source column in unique constraints | Prevents flight and standalone scores from conflicting; all queries filter by source |
| Decoupled ingest/forecast/score loops | METAR ingest (30 min) separate from forecast fetch (07/19 UTC) and scoring (06/09/12/15/18 UTC) — cheap obs accumulate independently of twice-daily model fetches |
| Sounding enrichment in snapshots | Store derived sounding fields once, reconstruct proxy during scoring — avoids re-running MetPy analysis per observation |
| Error column on cycles | Captures traceback on failure for post-mortem without needing log access |
| Chunk-level retry with backoff | Partial success beats total failure — 600/620 airports scored is better than 0 |
| Verification cycles table | Performance monitoring — track phase timings and counts per cycle for both tracks |
| airport_forecast_snapshots | Standalone needs its own forecast storage since there's no briefing pack to reference |
| Daily digest at 08:00 UTC (DIGEST_HOUR_UTC) | Fixed time avoids multiple sends; lands after the morning forecast/scoring cycles |
| Category bias (directional severity) | Distinguishes optimistic misses (model said VFR, was IFR) from pessimistic — optimistic misses are more dangerous |
| Savepoint for observation inserts | Race condition protection — concurrent cycles may try to insert the same observation |
| Monthly rollup after month ends | Only roll up completed months — avoids partial aggregates; idempotent delete+reinsert allows safe re-runs |
| Category direction classification | Distinguishes optimistic (forecast too good — dangerous) from pessimistic (too conservative) with 1-step vs 2-step severity |
| Dashboard cache with staleness | Expensive queries cached as JSON; staleness checked via MAX(observation_time) comparison; falls back to live on stale |
| Composite index on (source, days_out, observation_time) | Migration 055 — prevents full table scans on dashboard queries that filter by source + days_out + time range |
| Store the raw model gust, not just its delta | The observed gust is NULL ~90% of hours and the snapshot holding the forecast gust is pruned at 10 days — a delta-only column would lose the over-warn signal permanently (#491) |
| Cloud detail derived from `metar_raw` by one function (#793) | Ingest and backfill cannot disagree, and the CB/TCU rule is the live layer's, so a calibration and a flight-day alert read a report the same way |
| Pruned months get a derived side file, not a rewritten archive (#793) | Archive files are hashed into the manifest the prune gate trusts; a derived file keyed by `id` adds the columns without touching that chain |
| Unknown observed hours are dropped from the convective score | A radar outage or an airport outside the MTG disc would otherwise score as "no storm", inflating correct negatives and hiding misses |
| Gust reported under two conditionings | Forecast-flagged and obs-flagged hours are nearly disjoint samples pointing opposite ways (over-warns on average, runs low on the gusty days); one blended number reads as self-contradictory |

## Implementation Status

**Phase 1 (Collection)**: Complete. Flight-based collection loop, CLI, observation archiving.
**Phase 2 (Scoring)**: Complete. Model scoring, TAF scoring, wind advisory comparison.
**Phase 3 (Surfacing)**: Partially complete. Admin dashboard and daily digest email implemented. Per-flight verification report and confidence annotations are future work.
**Standalone pipeline**: Complete. Airport watchlist, Open-Meteo forecasting, GRIB ceiling enrichment, scoring.
**Data tiering (#522)**: Phases 0–3 live in production. Unfiltered aggregates read the global rollups (unconditionally since the read gate was removed 2026-10-16), the Parquet archive has run daily since 2026-08-19, and raw retention has pruned at 90 days since 2026-10-15 — one month per scheduler pass from then on. Phase 4 (monthly stats) is code-complete but off.

## Open Considerations

- **Historical METAR sources**: For backfill, aviationweather.gov has limited history. Iowa State Mesonet or OGIMET could provide deeper archives if needed.
- **SPECI handling**: Special METARs are more interesting for verification but occur irregularly. The 10-min poll should catch most of them.
- **Confidence annotations**: Future — annotate forecasts with "historically X% accurate at D-3" based on verification data.
- **Per-flight verification report**: Future — show per-flight model accuracy in the briefing viewer.

## References

- Existing METAR/TAF: `src/weatherbrief/tasks/route_weather.py`, `src/weatherbrief/models/observations.py`
- Flight category logic: `src/weatherbrief/analysis/airport_conditions.py`
- Sounding analysis: `src/weatherbrief/analysis/sounding/`
- Scheduler: `src/weatherbrief/scheduler.py`
- DB models: `src/weatherbrief/db/models.py`
- Design: `designs/metar-taf-route-weather.md`
