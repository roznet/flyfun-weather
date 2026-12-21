# Synoptic Hewson overlay on chart basemaps (DWD + Met Office)

> **Status: SHIPPED and on main** (Phases 0–5). Promoted out of `designs/future/`
> (2026-08-17) because this is now the design record for live code, not a
> proposal. Two items were deliberately deferred, not forgotten: URL state for
> `syn.base`, and gap-based disabling of the basemap picker. Read the phase list
> below as a build record.

Supersedes GitHub issue #164 and folds in the Met Office chart source (merged
into main after #164 was written). #164's architecture stands; this doc records
the deltas and the implementation of the **two-source** version.

## Goal

In the maps page's **Synoptic Forecast** tab, add a basemap picker so the
Hewson gridded overlay (θe / |∇θe| / -∇²θe / TFP / advection / tendency) **and
the gate-detected front polylines** render on top of a surface-analysis / front
chart instead of OSM/Stadia tiles. The chart can come from **DWD** or **Met
Office**, picked whose valid time is closest to the user-selected Hewson valid
time. Grid cells and front lines are re-projected into the chart's
polar-stereographic pixel space so they align with the chart's isobars/fronts.

Route overlay is out of scope (maps page is flight-independent), same as #164.

## State of the world (2026-06)

| Fact | Detail |
|---|---|
| Met Office charts merged | `fetch/metoffice_charts.py`, `tasks/metoffice_charts.py`, API endpoints in `packs.py` — all in main. |
| Met Office **is calibrated** | `metoffice_charts.py` `_CHART_CALIBRATIONS["colour"]` has a real homography (calibrated 2026-05-29 from 8 graticule crossings, max err 1.33 px, rms 0.58 px). `is_calibrated("colour")` → True. |
| Identical projection recipe | Both sources: pyproj polar-stereo + 8-coeff 2D homography. `lonlat_to_chart_pixel` is duplicated near-verbatim in both modules. |
| Three calibration variants | DWD `analysis` (4389×3114, lat_ts=90, lon_0=10); DWD `icon` (800×653, lat_ts=60, lon_0=5); Met Office `colour` (800×540, lat_ts=60, lon_0=0). |
| Front polylines are cheap | `synoptic-map.ts` `setFronts()` draws `L.polyline` from lat/lon. In `L.CRS.Simple` they reproject **natively** once fed chart-pixel coords as latLng — no canvas math. The grid cells are the hard part. |
| Chart-id / offset sets differ | DWD: `ana,036,048,060,084,108`. Met Office: `ana,012,024,036,048,060,072,096,120` (finer + longer → **better time-match basemap**). |
| Extensive Python duplication | `select_default_chart_id`, `cache_root`, `cycle_dir`, `list_cycles`, meta read/write, `_atomic_write_bytes`, `resolve_chart_path`, `chart_meta`, `evict_old_cycles`, `lonlat_to_chart_pixel`, `build_route_overlay`, `ChartFetchResult`, `RefreshReport`, `_fetch_one` — all mirrored. Source-specific only: cycle discovery (Last-Modified vs JSON index), chart-id set, calibrations, native sizes, file extension, keep-count. |

## Enablement model ("if enabled for a user")

There is **no per-user "prefer DWD vs Met Office" preference**. Layered gating:

- **Synoptic tab visible** → user opted into the experimental front-detection
  optional service (existing gate, unchanged).
- **DWD basemap** → available to anyone who can see the tab.
- **Met Office basemap** → additionally requires `admin` OR
  `METOFFICE_CHARTS_PUBLIC=1`. As built the gate lives in
  `api/_chart_serving.py` (`metoffice_charts_allowed()` →
  `metoffice_charts.public_enabled()` or `is_admin_request` (signed-in admin session), wrapped by
  `source_allowed(spec, …)` keyed off `ChartSourceSpec.admin_gated`);
  `packs.py` keeps `_metoffice_charts_allowed` as a delegating shim.

Implementation: the manifest endpoint **only lists sources the caller is
allowed to see**. The picker shows OSM + DWD always; Met Office appears only
when permitted. No new pref column.

## Decisions (locked)

1. **Unified, source-parameterized endpoints** — one router, `{source}` path
   param, single place for the per-user gate.
2. **Extract a shared chart base now** — factor the duplicated projection +
   cache + selection logic into a shared chart-cache type both modules reuse.
   Keep existing module-level function names as thin shims so callers
   (`packs.py`, `pipeline.py`, `scheduler.py`, `tasks/*`, `frontal/cli.py`,
   `storage/*`) don't break. (As built: a single composable `ChartCache`
   class each module *instantiates* with declarative config + a
   `chart_type_for` callback — composition, not subclassing.)
3. **Both DWD + Met Office together** — single 3-way picker; the projection
   generalization is the same work either way.

## Plan

Sequenced so the riskiest pieces (shared-base refactor; projection
equivalence) land and get verified before the UI depends on them.

### Phase 0 — Shared chart base (Python)

**New**: `src/weatherbrief/fetch/chart_cache.py`

As built (the base is a *composable* `ChartCache`, not an abstract subclassed
`ChartSource`):

- `ChartCalibration` dataclass: `proj: dict`, `homography: tuple[8] | None`,
  `native_size: (w, h)`.
- `ChartCache.project(lon, lat, chart_type) -> (int, int)` — the shared pyproj +
  homography math (single copy). (`is_calibrated(chart_type)` gates it.)
- `ChartCache(...)` constructor takes declarative config: `slug`
  (`"dwd"`/`"metoffice"`), `display_name`, `subdir`, `extension`
  (`png`/`gif`), `chart_ids`, `forecast_offsets_h`, `calibrations:
  Mapping[chart_type, ChartCalibration]`, `chart_type_for` (callback),
  `keep_cycles`, `user_agent`, `timeout`.
- shared methods on the class: `cache_root`, `cycle_dir`, `list_cycles`,
  `read_meta`, `write_meta`, `atomic_write_bytes`, `resolve_chart_path`,
  `chart_meta`, `evict_old_cycles`, `evict_cycles_older_than`,
  `select_default_chart_id`, `build_route_overlay`, `project`, `fetch_one`,
  `make_session`, `conditional_headers`, `apply_results_to_meta`.
- Source-specific cycle discovery (DWD = Last-Modified probe; Met Office = JSON
  index) lives in each module, not on `ChartCache`.
- `dwd_charts.py` + `metoffice_charts.py` each build a module-level `_cache =
  ChartCache(...)` and keep their current module-level functions as thin
  delegating shims (back-compat).

**Done when**: existing DWD + Met Office tests pass unchanged; both refresh
tasks still produce identical cache layouts.

**Risk**: touches working briefing-chart code. Mitigation: stable public
signatures (shims) + full chart test suite + a refresh smoke run for both.

### Phase 1 — TS projection port + equivalence test

- **New** `scripts/dump_chart_calibrations.py` — imports the calibrations from
  **both** modules, writes:
  - `web/ts/visualization/chart-projection-constants.ts` — 3 keyed entries:
    `dwd-analysis`, `dwd-icon`, `metoffice-colour`.
  - `web/tests/unit/fixtures/chart-projection.json` — ~25 ref (lat,lon)→pixel
    pairs per chart type (corners + dense Hewson grid + edge points).
- **New** `web/ts/visualization/chart-projection.ts` — Snyder polar-stereo
  forward + inverse + 8-coeff homography forward/inverse;
  `makeChartProjection(key)` / `makeChartInverseProjection(key)`.
- **New** `web/tests/unit/chart-projection.test.ts` — forward within 1 px,
  round-trip < 1 px, for all 3 keys.

**Why early**: a global px drift slides the grid off the isobars; far cheaper to
catch standalone than after the renderer exists.

### Phase 2 — Unified backend endpoints

**New**: `src/weatherbrief/api/synoptic_charts.py`

- `GET /api/synoptic-charts/manifest` → `{ sources: [ { slug, label,
  attribution_html, run_cycle, issued_at, charts: [ { id, offset_h, chart_type,
  native_size, valid_time, init_time, small_width } ] } ] }` (built by
  `build_source_manifest`; see *DWD forecast chart times* for where the times
  come from). DWD
  always included; Met Office only if `source_allowed`. A source with no cached
  cycle is omitted entirely. Latest cycle per source via `list_cycles`.
- `GET /api/synoptic-charts/{source}/{run_cycle}/{chart_id}` (as built: no
  `.{ext}` suffix on the route) → shared serve helper (`serve_chart_bytes`,
  which lives in `api/_chart_serving.py`, not in `synoptic_charts.py`):
  validate `source` slug, `run_cycle`, `chart_id` allowlist; long immutable
  `Cache-Control`; gate Met Office (404 not 403 so non-admins can't probe).
  Status codes as built: 404 unknown/gated source, 400 bad chart id or
  run-cycle, **410** when the bytes are evicted or the run skipped that offset.
- `?w=1600` on the DWD analysis serves its downscaled copy
  (`serve_small_dwd_analysis`, shared with the `packs.py` endpoint; 400 for any
  other chart, width or source). The manifest flags it with `small_width`; the
  map shows that copy first and swaps to the full 4.8 MB chart (`zoomUrl`) only
  once zoomed past it, i.e. when `nativeW · 2^zoom > small_width` in
  `SynopticMap.chartImageUrl`.
- Refactor the existing flight-scoped chart endpoints in `packs.py` to call the
  same shared serve helper (behavior unchanged). Both `synoptic_charts.py` and
  `packs.py` import `serve_chart_bytes` + `SOURCES` from `_chart_serving.py`.

### Phase 3 — HewsonGridLayer pluggable projector

`web/ts/visualization/hewson-grid-layer.ts`: as built a
`setProjector(p: ChartProjector | null)` method (not a constructor option).
`null` = current Web-Mercator path, untouched. When set: per-cell 4-corner quad fill in chart-pixel space
(via `L.CRS.Simple` latLng swap `L.latLng(py, px)`), viewport cull on projected
center. Perf note from #164: in `CRS.Simple` Leaflet may translate the pane on
pan, so the canvas only redraws on zoom/viewreset/resize/setSlice — quad-fill
cost likely near-free.

### Phase 4 — SynopticMap chart-basemap mode

`web/ts/visualization/synoptic-map.ts`: `setBasemap(mode: 'osm'|'chart',
spec?)` (a third mode, `'relief'`, the 3D view's ground on its own projection,
came with #1080: `designs/atmos3d.md`). OSM↔chart transitions preserve geographic bbox (project/inverse-project
`getBounds()`, `fitBounds`). Chart mode = `L.CRS.Simple` + `L.imageOverlay` at
native dims + grid layer with projector. **Front polylines**: project each
coord and feed as `L.latLng(py, px)` — native reprojection (the priority item,
nearly free). Hover tooltip uses `makeChartInverseProjection` to recover lon/lat.

### Phase 5 — maps-main wiring

`web/ts/maps-main.ts`: basemap picker rebuilt from the manifest — a fixed `Map`
(OSM) button plus one button per allowed source using its manifest `label`
(`repopulateBasemapPicker`), so it is 2- or 3-way depending on the gate rather
than a hardcoded 3-way. Manifest fetched lazily on first chart toggle and
cached for the session; if the active source vanishes (cache evicted) the
picker falls back to OSM. Per-source time-match helper (port of
`select_default_chart_id` semantics: nearest valid time, tie-break earlier
offset). On `synHour` change in chart mode: cheap `updateChartImage(url)` when
the projection key is unchanged, full `setBasemap('chart', …)` rebuild when the
`chart_type` changes (e.g. DWD `ana` ↔ `icon`). Info bar
shows source + chart valid time + gap from Hewson valid ("Met Office +48h from
12Z · 1 h gap"). URL state `syn.base` ∈ `osm|dwd|metoffice`. Per-source
attribution control. Disable a source when its manifest has no cached cycle or
the Hewson valid time is outside its chart horizon.

### Phase 6 — Polish + verification

- Programmatic: EGLL/EDDF/LFPG/LEMD via `makeChartProjection` (each chart type)
  vs `lonlat_to_chart_pixel` Python — match within 1 px.
- Visual: a `frontal/cli.py` baseline frontal case — high-|∇θe| band + gate
  polylines align with the chart's drawn fronts, on **both** DWD and Met Office.
- Hover parity OSM vs chart; mobile tap-hover; theme (charts have no dark
  variant — legend/hover boxes still theme-aware); first-load cost of the heavy
  DWD analysis PNG (immutable cache; consider prefetch on toggle hover).

## Commit plan

1. Extract `ChartSource` base; refactor dwd/metoffice modules onto it (shims).
2. Calibration dump script + generated TS constants + JSON fixture.
3. TS projection port (fwd+inv) + equivalence test.
4. Unified `synoptic_charts` router (manifest + serve); refactor packs.py to
   shared serve helper.
5. HewsonGridLayer pluggable projector.
6. SynopticMap chart-basemap mode (grid + fronts + hover).
7. maps-main 3-way picker, time-match, info bar, URL state, attribution.
8. Polish + edge cases.

## Implementation status (verified 2026-06-13)

Phases 0–5 implemented and **on `main`** (the `chart_cache.py`,
`synoptic_charts.py`, `chart-projection.ts`, etc. files all exist on main; the
`feat/synoptic-chart-basemap` branch itself is *not* an ancestor of main, so the
work landed via separate commits — see `730770b2 refactor(charts): extract
shared ChartCache base`). All unit / integration tests green at the time (314 py
chart/pipeline, 342 web incl. projection equivalence <1px). Phase 6 =
in-browser visual verification (user-driven).

Re-verified 2026-08-15: every claimed file still exists on main and the
as-built details above match the code.

This is effectively built; the remaining content is the durable architecture
note (composable `ChartCache`, two-source gating, projection equivalence
contract) worth folding into a real design doc rather than leaving as a plan.
Note the natural home is ambiguous today: `designs/fetch.md` already redirects
readers of `chart_cache.py` to `frontal-detection.md`, but that doc only covers
charts as *calibration references* (`_dwd_lonlat_to_pixel`, `validate`/`charts`
CLI) and says nothing about `ChartCache`, the `synoptic-charts` endpoints, or
the chart-basemap renderer. Promotion should close that gap rather than leave a
dangling pointer.

Two items deferred from the plan, by choice:
- **URL state `syn.base`** — charts are still not linked (they depend on the
  viewer's access). Since #1080 `syn.base` exists for the map and the "Model
  relief" basemap only (relief is the default); a chart is written as the map.
- **Gap-based disable of far-out charts** — instead of disabling the toggle
  when the Hewson valid time is beyond a source's horizon, we always render the
  closest chart and surface the gap in the info line (`… 36 h gap from Hewson
  valid time`). Simpler and still honest; revisit if the mismatch confuses.

## Briefing consumers beyond the web

iOS reads the pack's charts through a server-built manifest
(`api/_chart_manifest.py`, on `PackMetaResponse.charts`) and takes the DWD
analysis as a 1600 px copy (`ana_w1600.png` in the cycle dir, `?w=1600`). Its
cache keys carry a version token because forecast bytes change within a cycle
(next section). See `briefing-charts-ios.md`.

## DWD forecast chart times

The cycle key (`run_cycle`) is the **analysis** chart's `Last-Modified` floored
to a synoptic hour, and every chart is filed under it. It is not the run the
forecast charts come from: every forecast chart observed (2026-09-09..14) is the
**00Z ICON run**, published ~03:30–06:00 UTC, while the analysis rolls on through
12Z/18Z. `run_cycle + offset` put forecast valid times 0, 12 or 18h late — wrong
label, wrong basemap picked for a Hewson valid time, wrong default tab and
horizon on the briefing.

The chart prints its own timing in the bottom band —
`VT: 12 UTC Fr. 18 Sept. [ICON 2026-09-14 00 UTC + 108 h]` — and
`fetch/dwd_chart_stamp.py` reads it:

- **OCR** the bracket with Tesseract (`pytesseract`). The band needs a 3×
  upscale and a black/white threshold, or `00` reads as `OO`. Valid time = run
  + lead; the `VT:` prefix carries no year and is not parsed.
- **Plausibility gate**: run hour on 00/06/12/18 and at most 48h before the
  chart's `Last-Modified`, so a misread digit falls back instead of landing.
- **Fallback**: the chart's own `Last-Modified` floored to 00Z — agreed with OCR
  on all 40 cached charts checked. Also the path when the tesseract binary is
  absent (a dev machine without it).

`refresh_charts` stores `init_time`, `lead_h`, `valid_time` and `time_source`
(`ocr` | `last_modified`) on each forecast chart's `meta.json` entry, only when
the entry has none — once per downloaded chart; a 304 keeps it. Consumers prefer
the recorded times and fall back to `run_cycle + offset` for unstamped entries
(analysis, Met Office, cycles cached before stamping): the manifest
(`valid_time`, `init_time`), `select_default_chart_id(valid_times=…)`, the
horizon in `run_dwd_charts`, and the pack response's `dwd_charts_times` — read
from the shared cache, not stored on the pack — which the briefing caption shows
as "Valid … · ICON … run +Nh".

## When a briefing asks DWD

`run_dwd_charts` calls `refresh_charts_if_due` (`fetch/dwd_charts.py`), not
`refresh_charts`. Every briefing used to send six conditional GETs to
www.dwd.de; prod (2026-10-15..17) showed the analysis rolling every 6 h
(Last-Modified 1h10-2h20 after its synoptic hour) and the five forecast charts
only once a day, from the 00Z ICON run, published 03:30-06:10 UTC.

- **Only when due** (`check_due_reason`): nothing cached; no recorded check;
  the last check failed; it is over 3 h old (safety net for re-issues);
  the next analysis can be out (cached cycle + 6 h + 1 h); a chart is missing
  from the cached cycle; or it is past 03:00 UTC and any cached forecast is
  from an earlier day's run (DWD publishes the four up to an hour apart). Otherwise the newest cached cycle is used as is.
- **Ten-minute floor** on every reason, failures and an empty cache included:
  between a run being due and DWD publishing it, a briefing burst costs one
  check per ten minutes, and so does a source that is down while nothing is
  cached (the caller then gets `run_cycle=None` with the last check's error).
- **One check at a time** across threads and processes (`flock` on
  `dwd_charts/.refresh.lock`); a briefing that waited re-reads the state
  (`dwd_charts/.check_state.json`) and usually finds nothing due. Lock wait is
  capped at 120 s (in-process thread lock and `flock` together), then the
  cache is served.
- **Cache fallback**: a failed check (timeouts, SSL session errors — 18 of 1,628
  briefings in 30 days, 15 of them on 10-16/17) uses the newest cached cycle
  that has its analysis, so the briefing still records charts; the horizon
  check is unchanged. Only a failed check on an empty cache leaves
  `run_cycle=None`. `RefreshReport.from_cache` marks both cache paths.
- Met Office and Météo-France still refresh on every briefing. The collector
  (next section) uses the Met Office's own due-gate.

## Collector, disk budget and NAS archive (#1116)

The charts are our only hand-drawn front reference (/front-review scores
Hewson against them), and every source serves only its latest chart: a cycle
nobody fetched is lost for good. Before #1116 only briefings fetched them, and
each refresh kept a few cycles (DWD 8, Met Office 6, Météo-France 16), so
history was gappy (34 of 110 DWD analyses missing 11-20..12-17).

- **Collector** (`tasks/chart_collect.py` `collect_once`, run by
  `scheduler.run_chart_collect_loop` every 30 min). `WB_CHART_COLLECT`, on by
  default in production, off in dev. DWD: `refresh_charts_if_due` as for
  briefings. Met Office: its own `refresh_charts_if_due`
  (`metoffice_charts.check_due_reason`): 10-min floor, failed or > 3 h old
  check, next run due (cycle + 12 h + 10 min), or charts missing within 6 h of
  the run (forecasts land 1-4 h after the analysis; the window stops a run
  whose index omits an offset from making every tick a check). Météo-France:
  `refresh_charts` every tick, because AEROWEB offers only 1-2 validities and a
  missed 3 h slot is gone; it costs two CARTES queries, images only when
  `date_run` changes. Skipped without `METEOFRANCE_API_CODE`. A source that
  raises never stops the others. Briefings keep calling the same functions;
  the DWD and Met Office checks share a per-cache `refresh_lock` (flock) and
  `.check_state.json`, both in `chart_cache.py`.
- **Budget** (`WB_CHARTS_KEEP_GB`, decimal GB, prod 10). `enforce_budget`
  (`chart_cache.py`) runs after any collector tick that fetched, and in the
  daily retention loop. Each source first keeps its newest `keep_cycles` (the
  old counts, whatever they weigh); the remaining cycles of all sources are
  kept newest first, interleaved by cycle time, while they fit; the first one
  that doesn't ends the window and every older cycle goes (same rule as
  `atmos3d.build.purge_old_runs`, so the kept set is a contiguous recent
  window). Names that aren't cycle keys and the dot-files are never touched.
  With a budget, refreshes no longer evict by count (`evict_after_refresh`)
  and there is no age limit. Unset or invalid: exactly the old behaviour,
  count eviction on refresh plus the DWD 14-day wipe in the retention loop.
  Sizing is cached per cycle dir, keyed by the dir's mtime (every write is a
  rename into the dir), so a pass costs one `stat` per cycle, not a walk of
  every file. In dev (collector off) with a budget set, refreshes don't evict
  and nothing fetches on a tick, so the cache only shrinks in the daily
  retention pass — bounded, but it can sit over budget for up to a day.
- **Measured** (prod 2026-12-17): DWD 6.8 MB a cycle (`ana.png` 4.8 MB,
  `ana_w1600.png` 0.74 MB, forecasts ~0.36 MB each), 4 a day, ~27 MB/day; Met
  Office 1.2 MB a cycle, 2 a day; Météo-France ~0.7 MB a validity pair, 8 a
  day. ~35 MB/day in all, so 10 GB is ~280 days.
- **Old briefings keep their charts.** Each pack pins its cycle
  (`dwd_charts_run_cycle`, `metoffice_charts_run_cycle`,
  `meteofrance_charts_options`) and `_chart_manifest.py` resolves it on disk,
  so a briefing now shows its charts for the whole budget instead of ~2 days.
  No client change. Serving reads the newest cycle only, so the longer cache
  costs nothing there.
- **Not done, by choice:** the full-size DWD analysis stays on the droplet
  (70 % of the volume; dropping it from cycles over ~30 days, falling back to
  the 1600 px copy, would triple the depth). Each DWD cycle also holds its own
  copy of the day's forecast PNGs (~1.45 MB x 4 a day), not deduplicated.
- **NAS archive** (digitalocean repo `tools/backup-chart-archive.sh`, nightly
  on the mini as `flyfun-backup.sh charts`, healthcheck
  `flyfun-chart-archive`). Pulls the droplet cycles not yet on the NAS (dot
  files excluded), tars each *sealed* cycle (a newer one of the same source
  exists and it is > 24 h old, so late DWD forecasts are in) to
  `chart-archive/<source>/<YYYY>/<cycle>.tar`, written as `.part`, sha256
  checked on the NAS, then renamed. Kept forever (~13 GB/year). **Archive
  only (owner's rule): nothing reads it** — no server, briefing, front-review
  or other code path; it is a backup to restore from by hand. That also keeps
  the TEMSI licence (serving to French-airspace routes only) out of it. Mini
  staging keeps 7 days.
- **/front-review** pulls every analysis prod holds (`fetch.py pull`, no
  `--days` by default). Hewson runs are still kept ~2 days, so older analyses
  come in as charts only and `score-all` skips them; back-scoring them needs
  archived Hewson runs and is a separate step.

## Chart fronts as lines (DWD, Met Office)

The Synoptic map's "Chart fronts" picker (`syn.cfronts`: off / dwd / metoffice,
off by default, 2D and 3D) draws the fronts DWD's or the Met Office's forecasters
drew beside our Hewson ones.

- **Tracing** (`fetch/chart_fronts.py`): each front colour is a mask, and a front
  is the cheapest end-to-end path through its ink that stays one line half-width
  from the edge, so it follows the flat side of the triangles and semicircles
  instead of going round them. Gaps under labels are bridged, fronts that meet
  share one point, and the symbols' side gives `side` (+1 = left of the line's
  direction). On 80 analyses (20 Nov-18 Dec 2026) every front pixel in the
  /front-review domain was within a symbol's reach of a line. Forecast charts are
  800 px (~10 km a pixel). Their occlusion violet is also the cold-air fill, so
  occluded lines wholly over Greenland (north of 62°N) are dropped. Met Office
  charts (800 px, 1-2 px lines) are traced at 4x; a piece must hold some of the
  pure front colour, which keeps out the forecasts' dashed red thickness contours.
  On 91 charts ~94 % of the front pixels are within 7 px (a symbol's height) of a
  line. Dashed, weakening fronts are the weak spot.
- **Met Office is admin-only** until it gives permission: the lines are a
  redrawing of its chart, so both endpoints take the chart's gate
  (`source_allowed`, `METOFFICE_CHARTS_PUBLIC`) and answer 404 otherwise. The
  files are still written for every chart, beside it.
- **Saved, not recomputed**: `<chart_id>_fronts.geojson` beside the chart (~20 KB),
  written by the chart collector (`trace_missing`, up to 12 charts a tick and source) or on
  first request, in the request's thread (~1 s, one at a time). Not in the refresh: briefings wait for that. Redone when
  `TRACE_VERSION` or the chart's sha256 changes. It is evicted with the cycle and
  goes into the NAS archive with it. Dev has no collector, so dev traces on request.
- **Endpoints**: `GET /api/synoptic-charts/{source}/fronts` (one chart per valid time
  and run, newest run first within a time) and
  `GET /api/synoptic-charts/{source}/{run_cycle}/{chart_id}/fronts` (the GeoJSON,
  plus `label` and a plain-text `attribution` added at serving by
  `_chart_serving.served_chart_fronts`, so a copied answer credits itself: the 3D
  talk page reads it, #1128; the saved file's `source` stays a sentence, not a slug).
- **Run rule** (`chartTimesForInit`, follows the map's Init): "Latest" (default) takes the
  analysis, else the newest run that has a chart for the time, so neighbouring times can
  come from different runs (DWD's first forecast is +36 h). A chosen Init shows only that
  run's forecasts, empty where it has none; for DWD that is the day's 00Z run, the only
  one it draws forecasts from. Analyses show under any Init. The caption names the run.
- **Time rule**: drawn within 3 h of the shown time, with the gap in the caption;
  otherwise hidden, with a button to the nearest chart. Never moved between
  charts: that would be our guess under the service's name.
- **Look**: the chart's fronts have symbols, ours stay plain and fade while both show. In 3D the
  chart's line lies on the ground (a surface analysis has no height), under ours.
- The credit says "modified" because the lines are traced.
- `/front-review` still scores against its own colour cells: an A/B over the same
  80 times gave the same gate ranking (boundary +0-1 pt, false +3-5 pts).

## Open (non-blocking) questions

- Met Office `colour` is 800×540 — blurry zoomed in; cap `maxZoom`. Same as DWD
  `icon`. Acceptable (source resolution).
- Should the picker remember the last source per session? Still open — the
  *manifest* is cached per session, but the chosen source is module state and
  resets to OSM on reload (no URL state either, see deferred items above).
- Default chart source: **settled by construction** — the map always opens on
  OSM, and chart buttons follow `SOURCES` insertion order in
  `_chart_serving.py`, i.e. DWD before Met Office. No explicit default needed.
