# Frontal Detection

> Zone-scale frontal presence detection from 850hPa gridded fields for synoptic narrative and route frontal tables.

## Intent

Detect fronts at zone scale (~200-400km) to answer "which fronts are active, where, and when do they clear the route?" — not to pinpoint front location to 50km. Feeds two outputs:
- **Synoptic narrative**: structured frontal data → LLM digest → natural-language briefing
- **Route frontal table**: deterministic per-zone, per-model front presence + clearance timing

Cross-section annotation is explicitly deferred — the cross-section already shows front effects (cloud, icing, wind shifts) at route-point resolution.

**Integration status**: integrated, default on; scored daily against the DWD and Met Office analyses (`/front-review`). The per-leg Hewson direction is wired into the briefing pipeline (`pipeline.py` / `advise.py` call `run_fronts`, gated by the `auto_front_detection` pref, default on) and the Hewson fields are precomputed by `run_hewson_precompute_loop` in `scheduler.py` (08Z/20Z, picking up all three models' 00Z/12Z run) **from each model's own GRIB since #911** — ECMWF a2 in `ECMWF_GRIB_DIR`, GFS pgrb2.0p25 from NOAA S3 by `.idx` byte ranges, ICON-EU pressure-level files from DWD (`hewson/grib_source.py`); 0 Open-Meteo calls on this path. **Compute offload:** when `HEWSON_INBOX_DIR` holds a model dir, the loop first waits up to 30 min for a home node's snapshots (an `rsync --delete` mirror of its `hewson/<model>/*.npz`), copies each fully-validated one into `DATA_DIR/hewson` (`hewson/inbox.py`: every array read for the zip CRC, grid/schema checked, temp name + `os.replace`), and computes locally only the models whose top-of-hour GRIB init (resolved the same way the node does: dir scan / HEAD probes, `_hewson_expected_inits`) never arrived, plus any model outside `HEWSON_INBOX_MODELS` (default all three; e.g. `gfs,icon` when the node has no ECMWF a2 files), which is computed here without the wait. Readers only ever see `DATA_DIR/hewson`; the loop rebuilds `terrain_mask.npz` at startup if the grid changed (`ensure_terrain_cache`), since a fully-offloaded box would otherwise never rewrite it. Expected inits are read once at HH:00, not per poll — a run landing mid-wait would otherwise force a needless local run. The original **zone-aggregation** path (zones.py + tracking.py) remains CLI-only — calibration-first, never wired into a briefing. Baselines for the zone path still pending the ERA5 retrospective set (see Calibration).

## Architecture

```
src/weatherbrief/frontal/
├── grid.py          — grid definition, Open-Meteo fetch, field prep, terrain mask
├── detect.py        — gradient thresholding, dual T850+θe, front type, Hewson diagnostics
│                      (theta_e_gradient_components shared with the snapshot source)
├── zones.py         — 20 European zones, 19 route templates, zone intersection
├── tracking.py      — two-pass anomaly filtering, zone timeseries, persistence + clearance timing
├── gates.py         — FrontGateConfig (one serializable detection recipe) + preset registry
├── sources.py       — HewsonFieldSource: SnapshotFieldSource (precompute NPZ, prod) +
│                      CaseFieldSource (recompute, calibration). One detector, swappable data.
├── route_sampling.py — on-track locator: sample → candidates → decisions (gated by config) +
│                      off-track proximity gating (#168). Takes a source, not a Case.
├── contour_fronts.py — 2-D TFP=0 front-line extractor (contourpy) gated by the same config (#195 §C2)
├── case.py          — calibration Case loader (Open-Meteo + ERA5 sources), field save/load
├── cache.py         — file cache keyed by (model, init_time) for dev iteration
├── cli.py           — analyze/zones/route/score/validate/diagnose/new-case/charts +
│                      plot-hewson/redraw-zones/route-hewson/route-fronts/front-calibrate/clear-cache
└── __main__.py      — python -m weatherbrief.frontal.cli
```

The precomputed Hewson NPZ snapshots that `SnapshotFieldSource` reads are
*produced* by a sibling package, `src/weatherbrief/hewson/` (`precompute.py`
`run_once` — also the CLI entry point, so scheduler and ad-hoc re-runs exercise
identical code; `grib_source.py` for the GRIB reads; `era5_case.py` for the
retrospective set). `scheduler.py` only wraps it in a loop.

### Hewson snapshots from GRIB (#911)

- **Exact lattice, no regrid.** All three products hold the 0.25° lattice:
  ECMWF Europe (35–59.5°N, 17.5°W–39.5°E) and GFS 0.25° are slices, ICON-EU
  0.0625° from 29.5°N/23.5°W is every 4th point. `lattice_indices` matches
  coordinates exactly (1e-4°) after aligning target longitudes to the grid's
  convention (`decode._align_lons_to_axis`, 0–360 for GFS); a grid missing any
  target point is skipped, never nearest-filled. In an ECMWF a2 file the Nordic
  and US sub-grids fail that test and the Europe grid wins.
- **Inputs:** `t`/`r`/`u`/`v` at 925/850/700 hPa (same cfVarNames for all three).
  Td from T + RH by the sounding path's Magnus (17.67 / 243.5 °C, RH ≥ 0.1 %),
  u/v m/s × 3.6 → km/h. Field preparation (NaN fill, terrain fill, θe) is
  `grid.prepare_level_fields`, shared with the Open-Meteo reshape.
- **Run choice:** newest run that is complete for the last wanted step: ECMWF
  newest *ready* run (sentinel) with every a2 step on disk; GFS newest cycle
  whose f117 `.idx` exists; ICON-EU newest **main** run (short runs stop at
  30 h) whose f117 850 hPa T file exists. Up to two older cycles are tried.
- **Time axis:** `init + 0, 3, …, 117 h` (40 steps, `forecast_step_hours`). The
  Open-Meteo series started at 00 Z of the request day, so a 12Z snapshot no
  longer carries the 00–09Z hours before its own init (never used: readers pick
  a snapshot whose init precedes the flight).
- **All or nothing per model.** A step still unreadable after one retry drops
  the model for the cycle (`skipped="incomplete"`; a level over the 5 %
  missing-cell limit gives `"too-many-missing"`), never a snapshot with a hole
  (it would read as "no front" there). No Open-Meteo fallback: it would put the
  ~4.2M billed calls / 30 d back.
- **The current cycle or a failure.** A model whose newest complete run is
  older than `grib_source.expected_init` (00Z/12Z at the 08Z/20Z sample hours;
  per-model cycle and publication lag in `_EXPECTED_CYCLE_HOURS`) is skipped as
  `"stale-init"` at ERROR, never kept as "fresh" or published. This is the
  check for the compute node's dependency on its 07:15/19:15 ECMWF a2 sync: a
  missing or partial sync leaves only the previous run ready. Every model runs
  on its own, so the others still publish; any skip but `"fresh"` makes the CLI
  exit 1 (the node withholds its deadman ping) and the serving box computes
  that model from its own files after the inbox wait. The serving box waits
  for the cycle's init even when its own run is stale, so an old snapshot on
  disk never counts as delivered; its local run then logs the same error.
  `--allow-stale` turns
  the check off for manual runs.
- `--source open-meteo` keeps the old fetch for side-by-side checks, and every
  backdated `--date` run uses it (no GRIB archive). `--init 2026-10-24T00Z`
  pins the GRIB run instead of taking the newest (no purge), so a cycle that
  already has an Open-Meteo snapshot can be recomputed within its 48 h
  retention. Diff two trees with `scripts/compare_hewson_sources.py` (fields,
  with a signed mean θe Δ for a systematic offset, plus route crossings with
  `--route`). ECMWF needs `--b-init`: Open-Meteo labels its ECMWF snapshots
  06/18 Z while the a2 GRIB is 00/12 Z, so no init is in both trees, and B is
  matched to A on valid time instead.

### Front detection: source-agnostic, config-driven (#195)

The per-leg locator (`route_sampling.py`) is split along two seams so one
detection algorithm serves the briefing pipeline, calibration, and the 2-D map:

- **Data source** (`sources.py`): `analyze_route_fronts(source, ...)` takes a
  `HewsonFieldSource`. Production reads the precomputed Hewson NPZ snapshot
  (`SnapshotFieldSource` — zero fetch, derivatives already on the full grid);
  calibration/ERA5 recompute from a `Case` (`CaseFieldSource`). Chosen in code,
  not a user toggle (design `hewson-fields-aviation-advisories.md` §6.2).
- **Gate recipe** (`gates.py`): the ~10 scattered threshold constants collapse
  into one frozen, serializable `FrontGateConfig` (carries the pressure level;
  gates are level-specific). Presets: `default / strict / sensitive /
  gradient-only`, plus the map-only `default-gap75`. Stamped into every `route_fronts.json` for reproducibility.
- **Candidate/decision split**: sample once → `generate_front_candidates`
  (all TFP zero-crossings, ungated) → `apply_gate_config` (`FrontDecision` with
  `accepted` / `rejected_by` / margins). N configs re-score one candidate set
  with zero re-sampling — the basis of the `front-calibrate` sweep CLI.

Pipeline wiring lives in `tasks/fronts.py` (`run_fronts` + `run_fronts_from_pack`),
gated by the `auto_front_detection` preference (default on since 2026-12-25); the
artifact is served at `GET .../packs/{ts}/route-fronts`. The 2-D extractor is
served at `GET /api/hewson-map/fronts` and overlaid on the synoptic map. The extraction lives in `hewson/fronts.py` (`snapshot_front_lines`, `front_features`), shared with the 3D snapshot ([atmos3d.md](./atmos3d.md)) so both draw the same lines.
`extract_front_lines` closes a line at a failing TFP=0 contour point unless
`max_gap_km > 0`, in which case it bridges failing stretches of about that length
before the `min_length_km` check (the gap sums the contour steps up to the last
failing point, so the drawn jump can be one contour step longer, ~28 km at 0.25°) (so a front broken by terrain or θe noise is
drawn as one line). Only the map preset `default-gap75` sets it (75 km, #1028):
the route locator never joins points and ignores it, and `default` stays
unbridged until the calibration review supports a change.

**Two independent per-profile controls (#196, model B).** `auto_front_detection`
is the *master*: it generates `route_fronts.json` and drives the map / cross-section
overlays. The `fronts` advisory toggle (in the per-profile advisory catalog)
*independently* gates whether the GREEN/AMBER/RED card surfaces. The card is
informational (`affects_grade=False`, §107): it never moves the overall assessment. `tasks/advise.py:_front_context` enables the advisory
by default when the artifact is present (discoverable the moment the master is on)
but honors an explicit `advisories.enabled["fronts"] = false` opt-out, so a pilot
can keep the overlays for situational awareness without
the card. The settings UI defaults the `fronts` checkbox to the
master state and disables it while the master is off.

The zone-aggregation path (zones.py + tracking.py) is the original calibration
target; `route_sampling.py` is the newer per-leg Hewson direction (see Key Choices /
the pivot noted under Calibration). Both share the grid + detect primitives.

### Data Flow

```
Open-Meteo 850hPa grid (T, Td, wind) per model
    → prepare_field() — NaN fill, terrain mask
    → compute_theta_e() — equivalent potential temperature
    → [Pass 1] mean gradient across all hours (background)
    → [Pass 2] detect anomalies above background per hour
        → compute_frontal_zones_dual() — T850 OR θe gradient thresholding
        → classify_front_type() — cross-front wind classification
        → find_fronts_in_regions() — aggregate to zone scale
    → zone timeseries → clearance timing → timing spread
```

## Key Components

### Grid (`grid.py`)
- **Domain**: 35–59.5°N, 17.5°W–28°E at **0.25° resolution** (99 × 183 = 18,117 points), trimmed from 35–60°N / 20°W in #911 to the ECMWF Europe delivery sub-grid so ECMWF a2 is a plain slice (the 60°N row and the 20–17.5°W strip are in no single ECMWF grid). Aligned with ERA5's default CDS regridding so ERA5, GRIB and Open-Meteo land on identical grid points (see `designs/future/hewson-fields-aviation-advisories.md` for rationale). Readers take lat/lon from each snapshot, so old-shape snapshots stay readable (terrain masking is skipped for them once the cache has the new shape).
- **Fetch (Open-Meteo, frontal CLI / comparisons only)**: Lightweight `fetch_grid_fields(client, model_key, ...)` module-level helper (takes an `OpenMeteoClient`, not a method on it) — 4 variables per level (T, Td, wind speed/dir), `_GRID_CHUNK_SIZE=500`, returns raw arrays (no WaypointForecast objects). `levels` defaults to `[850]` for single-level detection; pass `[925, 850, 700]` for Hewson multi-level precompute (variable names are level-suffixed, e.g. `temperature_850hPa`)
- **Field prep**: `prepare_field()` — nearest-neighbor NaN fill, rejects fields with >5% missing. Must run before any gradient computation (gaussian_filter silently corrupts NaN neighbors)
- **Terrain**: `build_terrain_mask()` from SRTM3 data (>1500m masked) is the 850-only flat threshold. For multi-level Hewson work use `build_terrain_elevation()` (heights, NaN where SRTM has no data) + `terrain_mask_for_level(elev, level_hPa)` — masks where terrain reaches the level's standard-atmosphere height (925 ≈ 762m, 700 ≈ 3012m), so low-level Alpine artefacts are caught without hiding genuine 700hPa fronts (#216 Fix 3). `fill_terrain()` linearly interpolates across masked cells
- **θe**: `compute_theta_e()` via MetPy from T850 + Td850

### Detection (`detect.py`)
- **`compute_frontal_zones(field)`**: Single-field gradient thresholding
  - Gaussian smooth (σ=0.5) → `np.gradient` with lat-dependent spacing → magnitude in K/100km
  - Default threshold: 2.0 K/100km (captures ~8-10% of domain — the plan's 0.8 was too low, >50% exceeded it)
  - Also computes TFP (thermal front parameter) for plotting only
  - Returns gradient, frontal_mask, front_orientation, TFP

- **`compute_frontal_zones_dual(T850, theta_e)`**: OR-union of T850 and θe masks
  - T850 threshold: 2.0, θe threshold: 4.0 K/100km
  - Tracks detection source via bitmask (bit 0=T850, bit 1=θe)
  - Cold fronts show in both; warm fronts primarily in θe

- **`compute_hewson_diagnostics()`**: Raw θe-based Hewson derivatives (gradient, TFP, −∇²θe, advection) with NO threshold/mask — for visualization, threshold calibration, and the route-sampling path. Consumed by `route_sampling.py`.

- **`classify_front_type()`**: Cross-front wind component
  - Wind projected onto temperature gradient direction (cold→warm vector)
  - Positive = cold front, negative = warm front
  - Threshold: 2.0 km/h (~1 knot) — classifies ~85-90% of frontal points
  - θe-only detections with weak cross-front wind biased toward warm (these are exactly the warm fronts θe catches)
  - Returns: 0=not front, 1=cold, 2=warm, 3=indeterminate

### Zones (`zones.py`)
- **20 zones** covering European GA chokepoints — each ≥3×4°. A bare 3×4° box at 0.25° is 13×17 = 221 points; our smallest real zones (balearics, uk_south) carry 400–700 points.
- **19 route templates** (e.g., `uk_alps`, `germany_med`) — ordered zone lists for common GA corridors
- **`find_fronts_in_regions()`**: Aggregates grid detections to zone scale
  - Threshold: ≥8% coverage AND ≥32 absolute points (4× the old 8-point floor, preserving the same fraction-of-minimum-zone threshold at the 4× denser grid)
  - Computes dominant front type (vote), max intensity, mean orientation (circular mean with axial doubling)

### Anomaly Filtering (`tracking.py`)
Two-pass, per-channel approach that automatically filters persistent orographic/thermal gradients:
1. **Background**: Mean gradient across all forecast hours — computed separately for T850 and θe
2. **Per-channel anomaly check**: Each point is filtered against the background of the channel that detected it (T-detected → T background, θe-detected → θe background). Points detected by both pass if either channel's anomaly check passes.
3. **Thresholds scale per channel**: T850 anomaly ≥ 1.0 K/100km + floor ≥ 2.0; θe anomaly ≥ 2.0 K/100km + floor ≥ 4.0 (2× T, since θe gradients are naturally ~2× larger)

This eliminates Alpine, Pyrenean, and sea-land gradients without per-zone tuning — a front passing through for ~12h out of 72h barely moves the mean. The per-channel design prevents T background from killing θe-detected maritime/warm fronts (the original single-channel approach had POD ~24%).

- **`apply_anomaly_filter()`**: Per-channel anomaly filtering, used by `build_zone_timeseries()` and CLI commands (`score`, `validate`, `diagnose`)
- **`build_zone_timeseries()`**: Full pipeline for one model → `{zone: [{hour, present, type, intensity, orientation}, ...]}`
- **Persistence filter**: `_apply_persistence_filter()` — suppresses zones flagged "present" for too many consecutive hours (catches residual stationary gradients the anomaly check misses). **Currently inert**: `_MAX_PERSISTENCE = 72` and the run must *exceed* it, so nothing trips over a 72h horizon — the per-channel anomaly filter is doing all the work. Lower it (or supply `max_persistence=`) before claiming this filter changed a result.
- **Clearance timing**: `find_frontal_clearance_time()` — earliest hour with 3+ consecutive clear hours (`find_clearance_times_all_models()` runs it across models)
- **Timing spread**: `compute_timing_spread()` — inter-model agreement if spread ≤6h

## Key Choices

1. **Dual T850+θe detection** — OR-union catches both cold fronts (strong T gradient) and warm fronts (primarily θe gradient). The θe threshold (4.0) is higher than T850 (2.0) because θe has a broader range.

2. **Cross-front wind for type classification** (not temperature advection) — more stable because it depends only on wind direction relative to the front, not on wind speed × gradient magnitude.

3. **Per-channel anomaly filtering** — each detection channel (T850, θe) is filtered against its own time-mean background with scaled thresholds. Prevents the T850 background from killing θe-detected fronts (which are often maritime/warm fronts with weak T gradient but strong moisture signal). θe thresholds default to 2× T thresholds.

4. **Zone-scale aggregation** (not grid-point detection) — intentionally coarse. The system says "cold front over northern France" not "front at 48.5°N, 3.0°E". Coverage + absolute point thresholds prevent spurious tiny detections.

5. **Gradient threshold 2.0 K/100km** (not plan's initial 0.8) — calibrated empirically. At 0.8, >50% of domain exceeds threshold due to background European T850 gradients (~1 K/100km in spring).

## CLI Usage

```bash
# Full analysis (auto-downloads DWD charts)
python -m weatherbrief.frontal.cli analyze --model ecmwf --plot

# Zone activity at hour 24
python -m weatherbrief.frontal.cli zones --hour 24

# Route frontal table with clearance timing
python -m weatherbrief.frontal.cli route --template uk_alps

# Create a new calibration case (fetches data + DWD charts + skeleton YAML)
python -m weatherbrief.frontal.cli new-case

# Score against calibration data
python -m weatherbrief.frontal.cli score --case data/calibration/2026-04-17_00Z

# 4-column visual comparison (reference chart, expected, ECMWF, GFS)
python -m weatherbrief.frontal.cli validate --charts ... --times ... --expected ...

# Deep diagnostic: replay pipeline for one zone/hour
python -m weatherbrief.frontal.cli diagnose --case data/calibration/2026-04-17_00Z \
  --model ecmwf --hour 0 --zone uk_south -v --plot

# Download DWD charts with zone overlay
python -m weatherbrief.frontal.cli charts --zones
```

## Calibration

**Reference charts**: DWD Bodenwetterkarte (surface analysis) and ICON forecast charts, downloaded via `charts` subcommand with `If-Modified-Since` HTTP caching. DWD charts have clear color-coded front lines (blue=cold, red=warm, purple=occluded) — preferred over Météo-France carte des fronts.

**Georeferencing**: Both DWD chart templates have fixed polar stereographic projections calibrated from user-provided gridline intersections (~1-3px accuracy). `_dwd_lonlat_to_pixel()` converts geographic coordinates to chart pixel positions for zone overlay rendering.

**Calibration dataset** in `data/calibration/<case>/`:
- `expected.yaml` — ground truth zones annotated from DWD charts with front types
- `raw/` — cached Open-Meteo responses for reproducible scoring
- `reference/` — DWD chart images + zone overlay

**Workflow**: `new-case` creates a complete case directory (fetches model data, downloads DWD charts, generates zone overlay, creates skeleton YAML). The pilot annotates expected zones, then `score` computes POD/FAR/CSI.

**Current baseline**: not re-established at 0.25°. Prior scoring ran at 0.5° with the old `_MIN_FRONTAL_POINTS = 8` threshold on two weak-front cases that have since been deleted as part of the grid-resolution upgrade. Baselines will be re-computed once the ERA5 retrospective dataset (see `designs/future/hewson-fields-aviation-advisories.md`) provides strong-front and synoptically-diverse calibration cases.

Historical reference (0.5°, 8-point floor, the two deleted cases):
- Case 2026-04-16: ECMWF POD=57%, FAR=77%, CSI=19%
- Case 2026-04-17: ECMWF POD=100%, FAR=77%, CSI=23%
- Candidate higher thresholds (T=3.0, θe=6.0): FAR drops to ~57% at cost of missing weak fronts

These informed our pivot away from zone-level detection toward per-leg Hewson advisories — the numbers aren't operational-ready and won't be before the new calibration set lands.

## Gotchas

- **NaN must be resolved before gradient computation** — `gaussian_filter` silently corrupts neighbors (treats NaN as zero), `np.gradient` propagates NaN to ~12+ adjacent cells. Always call `prepare_field()` first.
- **Wind direction is circular** — never interpolate raw direction. Convert to u/v first via `wind_to_uv()`, then fill/smooth u/v components.
- **Terrain mask fills, not removes** — `fill_terrain()` interpolates across terrain cells so gradients at terrain boundaries are smooth, not artificial edges. The mask is applied to results only.
- **`fill_terrain()` caches geometry per mask content** (#627) — the Delaunay triangulation and nearest-neighbour fallback indices depend only on the mask, so they live in a 16-entry LRU keyed by a hash of the mask bytes (`mask_cache_key`), ~4 MB per entry on the 0.25° grid. Output is bit-identical to per-call `griddata`. Never mutate a mask in place expecting the cache to notice mid-call; build a new array (the key is content, so equal rebuilt masks hit). `SnapshotFieldSource` also memoises `dT_dx`/`dT_dy` per `(level, idx, mask key)`, so returned `HewsonGrids` arrays are shared and must be treated as read-only.
- **Grid spacing is lat-dependent** — dlon_km varies with cos(lat). The code handles this per-row.

## References

- Full plan (with future phases): [frontal-detection-plan.md](./archive/frontal-detection-plan.md)
- Calibration workflow: [front-calibration.md](./future/front-calibration.md)
- Tests: `tests/test_frontal_*.py` (11 files: detect, grid, zones, tracking, cache, case, route_sampling, gates, decisions, contour_fronts, sources)
- Key code: `src/weatherbrief/frontal/`, snapshot producer `src/weatherbrief/hewson/precompute.py`
- Advisory grading (GREEN/AMBER/RED from `route_fronts.json`): `src/weatherbrief/analysis/advisories/fronts.py` — gated on weather *on* the boundary (dry / below-flight → GREEN, convective or sharp-wet reaching the band → RED), not on the θe gradient alone
