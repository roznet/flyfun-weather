# Weather-Based Alternate Airports

> When a destination's forecast is marginal (D-2 inward), surface the closest
> airports a pilot could divert to that **fix the specific problem** (flight
> category, wind, crosswind), classified as reachable **before** or **after** the
> destination along the route.

**Status: Shipped (#210), graduated to default-on.** Gated by the
`compute_alternates` user preference — now **default on** (was experimental /
opt-out) — and `days_out <= 2`. Pilots can opt out in Settings.

> **Graduating a feature (experimental → default-on)** — the recipe here is the
> template: (1) flip the resolution default in `api/packs.py` (`get(key, True)`)
> + the `PipelineOptions` default; (2) ship a one-off backfill data-migration
> flipping existing profiles' `settings_json` (`069_alternates_default_on.py`,
> modelled on 028 — pure Python, dialect-agnostic); (3) drop the "⚠️ Experimental"
> wording and move the toggle out of Settings' **Experimental / Beta** section.
> New profiles need no template change — they omit the key and resolve to the
> new default.

## Intent

NWP + METAR/TAF tell a pilot the destination is IFR with a 22 kt crosswind. They
don't tell the pilot *where to go instead*, or — critically — that the good
alternate is 20 nm **behind** them, so the divert decision has to be made early
or it costs backtracking. This feature answers "where, how much better, and how
early must I decide."

**Non-negotiable consistency rule:** the per-airport prediction MUST be computed
by the **same code path** as the pan-European forecast map, so the same airport
shows the same category / crosswind / consensus in both places. This is enforced
by sharing *functions* (`analysis/airport_consensus.py`), not cached rows — see
"Shared assembly" below.

This is **planning-grade divert candidates**, not an operational alternate-minima
computation. We have no published minima; approach presence + precision tier is a
proxy only.

## Core concepts

### Before vs after (early-decision vs fallback)
Each candidate is projected onto the route polyline (euro_aip's
`find_airports_near_route` gives `enroute_distance_nm` along-track,
`segment_distance_nm` cross-track). A waypoint's cumulative along-track distance
comes from `analysis/route_geometry.py:compute_route_distances(route)` (shared
with route_weather).

- **before** — `enroute_distance_nm < dest_enroute_nm − ALT_POSITION_MARGIN_NM`.
  Bail early, fly *less* total distance, but commit before seeing how the
  destination develops.
- **after** — at/beyond the destination's along-track position.

A quantitative **detour pair** is surfaced rather than the binary alone:
`detour_early_nm` (extra miles committing from the start) and `detour_late_nm`
(extra miles flying toward dest then diverting). Shown as e.g. *"+8 nm early /
+47 nm late"*.

### "Better" is multi-axis, per-axis
A field can be VFR-but-gusty or IFR-but-calm — never collapsed into one score.
Axes: **flight category**, **wind speed**, **best-runway crosswind**. The primary
output is the **nearest-improving alternate per deficient axis**
(`nearest_improving: list[AlternateAxisPick]`), plus a ranked closest-first table
with a `dominates_destination` flag (Pareto: better-or-equal on all axes). The UI
renders that flag as a **"Better"** badge.

### Consensus ("consistently better")
`airport_consensus.consensus(per_model, mode=<aggregation>)` — since PR #346 the
mode is the **user's advisory aggregation preference** (`majority` app-default, or
`worst`), threaded through `run_alternates(aggregation=...)`, NOT a hardcoded
`worst`. One canonical rule per numeric field:
- **flight category** — `worst` mode → `FlightCategory.worst(...)`; `majority`
  mode → modal category, worst as tiebreak.
- **numeric fields** (ceiling, visibility, wind speed, crosswind, headwind, CAPE,
  cloud cover, freezing level since #841)
  — `worst` mode → least-favourable across all models (min ceiling/vis/freezing level, max
  crosswind, min headwind); `majority` mode → **median within the winning-category
  pool** (so the numbers can't contradict the category badge).
- **wind direction** — circular mean of the pool (never a min/max/median).
- agreement via `compare_models`.

This is what makes the alternate card agree with the airport arrival card and the
forecast map for the same airport (all three share this reduction — the Python and
TS implementations are pinned identical by `tests/fixtures/consensus_vectors.json`).

> **Accepted cross-surface differences (PR #346).** Two residual differences are
> deliberate, not bugs: (1) the alternates stage fetches the `gfs/icon/ecmwf`
> trio while the arrival card uses the full pack model set, so the *inputs* can
> differ slightly; (2) the arrival card's summary **wind vector**
> (direction/gust/best-runway) is taken from the representative pool model
> nearest the median wind speed, whereas the map and Python reduce wind
> *direction* via a circular mean — so on a pool that disagrees on heading the
> arrival card can show a slightly different runway/heading than the map for the
> same airport. The parity fixture deliberately excludes `wind_dir_deg` for this
> reason. Category / ceiling / visibility / wind speed / crosswind / headwind are
> pinned identical across all three surfaces.

## Architecture

### Shared assembly — the consistency guarantee
`analysis/airport_consensus.py` holds the pure snapshot→assessment functions,
operating on a **plain snapshot dict** whose keys equal `AirportForecastSnapshotRow`
column names (NOT the ORM row):

- `best_ceiling(snap, *, field_elevation_ft=None)` — `min(sounding_ceiling_ft,
  nwp_ceiling_ft)` when either primary estimate is present (the conservative
  reconciliation shared with `analysis.airport_conditions.reconcile_ceiling`),
  else falls back to `cloud_base_ft`, else `None` (no ceiling → VFR). `lcl_ft`
  is **not** a rung — it turned clear-sky forecasts into IFR and made this card
  disagree with the arrival card (meteorology-decisions §1, Revision 2026-09-27). When `field_elevation_ft` is
  given, each estimate is converted to **AGL** first (sounding/GFS/ICON are MSL
  → subtract elevation; ECMWF and UKV (`ukmo`, #1175 item 2) NWP are already AGL) via the shared
  `to_agl_ceiling` helper, so the ceiling matches the AGL flight-category
  thresholds and METAR — the model for the ECMWF exception is read from
  `snap["model"]`. Callers (`map_queries`, `alternates`) pass the airport's
  published `get_airport_elevations` value. (#441 finding #3)
- `flight_category(snap, *, field_elevation_ft=None)` — `classify_flight_category(ceiling, visibility_mi)`
- `snap_to_dict(snap, *, field_elevation_ft=None)` — column-keyed → lightweight per-model dict
- `enrich_wind(d, runway_ends)` — `compute_runway_winds`, best runway, gusts
- `consensus(per_model, mode=<aggregation>)` — default `"majority"`; the mode is
  the user's advisory aggregation preference (see "Consensus" above)

`tasks/map_queries.py` imports these (aliased `_shared_*`) and wraps them with
row→dict adapters, so the forecast map and alternates run identical math. This is
the realization of the design's "Seam 2".

### Fetch (mirror the forecast map exactly)
`run_alternates` fresh-fetches every candidate at the real ETA hour — it does NOT
read the watchlist `airport_forecast_snapshots` store (5 sample hours only).
Per-model split reuses `tasks/standalone_verification.py`:

| Model | Source |
|-------|--------|
| GFS | NOAA GFS GRIB (28 levels 1000-150 hPa, 5 variables + #913 surface, #914 §65) + GFS GRIB cloud diagnostics attached before the sounding pass (#635), Open-Meteo only for candidates GRIB left short (`WB_GRIB_SNAPSHOTS`) |
| ICON | DWD ICON-D2 GRIB (newest published run, #936) inside the D2 domain within its 48 h, else ICON-EU GRIB: isobaric sounding + surface + cloud diagnostics, Open-Meteo only for candidates GRIB left short (#914/#928, `WB_GRIB_SNAPSHOTS`, `WB_GRIB_SNAPSHOTS_D2`; see `metar-taf-accuracy.md` "GRIB-primary ICON and GFS snapshots") |
| ECMWF | local GRIB a1 (surface incl. **visibility**) + a2 (pressure) (`fetch_ecmwf_grib_snapshots`) |

GFS and ICON pass `only_valid_time=eta`, so their GRIB is fetched for the ETA
hour alone, not that hour on every day of the horizon.

The run follows the map's rule, `resolve_snapshot_run` (#957), applied to
alternates' own 4-day window (`MODEL_FORECAST_DAYS`, not the map's 6 days for
GFS/ECMWF), so it can be newer than the map's run: ECMWF's newest ready run on
disk reaching that horizon, GFS/ICON the newest published on NOAA/DWD
(`select_grib_snapshot_init`). Open-Meteo's `meta.json` is asked
only when that finds no run (or a model is off `WB_GRIB_SNAPSHOTS`); before,
a model missing from it was dropped from alternates altogether.

ECMWF visibility is GRIB-only (Open-Meteo doesn't republish it); when no ready
local ECMWF run exists, `_fetch_eta_snapshots` degrades to the Open-Meteo path
for ECMWF too (no ECMWF visibility, but consensus still runs) rather than
dropping the model. GRIB decode is point-count-insensitive, so a few dozen
alternates is effectively free on decode; the real cost is N×3 lite soundings.
Runway ends and field elevations are fetched per-request via
`weatherbrief.airports.get_runway_ends` / `get_airport_elevations` (the map
caches watchlist runways only).

> **The 3 model passes run concurrently** (#271) — each pass writes only its own
> `model` key per ICAO, so the stage cost collapses toward the slowest single
> model. Two non-obvious constraints: each worker builds its **own**
> `requests.Session` (not thread-safe, must not be shared), and submission goes
> through `copy_context().run` so the **decode-priority ContextVar** propagates —
> a bare `ThreadPoolExecutor` worker starts from the default context and would
> silently demote an interactive briefing's GRIB decode to SCHEDULED. Model
> metadata is fetched once, outside the parallel region. A single model's failure
> is non-fatal.

> **Batched, early-stopping fetch (latency optimisation, #271 follow-up).**
> Because the N×3 lite-sounding fetch is the dominant cost, `run_alternates`
> does **not** fetch the whole `max_candidates` pool up front. It fetches in
> **nearest-to-destination-first batches** of `ALT_BATCH_SIZE` (8) and stops as
> soon as **one non-major candidate qualifies as a "likely" alternate under
> BOTH FAA and EASA** (`_qualifies_both_regimes`, computed from the candidate's
> NWP-consensus ceiling/vis + `best_approach_type` — the same inputs the
> regulatory post-step uses when no TAF is available). Major airports may appear
> (and are flagged `is_major`) but **never** satisfy the stop condition — the
> pilot needs a usable non-major divert. When nothing qualifies, the loop
> exhausts the cap and returns the full set, exactly as before. The destination
> is bundled into the first batch's fetch (one round trip). **Trade-off:** the
> per-axis `nearest_improving` picks are computed over the *fetched* set, so an
> improving-on-one-axis field that lives only in a skipped far batch can be
> missed — deliberate, since the goal is "find a usable divert cheaply", and the
> nearest improver is almost always among the closest (already-fetched) fields.

### Entry point
```python
# tasks/alternates.py
run_alternates(
    route: RouteConfig,
    target_time: datetime,
    airports_db_path: str,
    *,
    corridor_nm=ALT_CORRIDOR_NM,        # 40.0
    radius_nm=ALT_DEST_RADIUS_NM,        # 50.0
    max_candidates=ALT_MAX_CANDIDATES,   # 30
    require_hard_runway=True,
    min_runway_ft=ALT_DEFAULT_MIN_RUNWAY_FT,  # 2000
    aggregation="majority",              # user's advisory aggregation preference
    now=None,
) -> RouteAlternates | None
```
`ALT_POSITION_MARGIN_NM = 10.0`.

Candidate selection runs the funnel tabulated below.

> **No backend preference filtering (changed).** `large_airport` and
> `scheduled_service` are **no longer dropped** server-side — that silently
> excluded good IFR diversions (e.g. EGTE/Exeter: airline service, but a 6811 ft
> ILS runway 3 nm off the corridor). The backend now **returns every reachable
> candidate** and only flags `is_major = (type == "large_airport")`. Hiding
> majors and limiting distance are **view** choices, applied client-side (see
> "List-view controls"). Only genuine reachability/safety gates stay
> server-side: hard runway, `min_runway_ft`, and the sub-VFR-no-approach gate.

### The candidate funnel: "evaluated" vs "shown"
The summary count and the table row count are **two different stages**, and the
gap between them surprised a reader (e.g. *"25 candidates within 50 nm" but only
7 rows*). The full funnel:

| Stage | What it does | Reported as |
|-------|--------------|-------------|
| 1. Geometry | corridor (≤`corridor_nm`) ∪ dest-radius (≤`radius_nm`) | — |
| 2. Drop self | remove departure + destination | — |
| 3. Runway suitability | drop no hard runway, runway `< min_runway_ft`, missing coords (`large_airport` / scheduled service are **kept**, just flagged `is_major`) | — |
| 4. Cap | nearest `max_candidates` (30) by dest distance — bounds the *pool* the batched fetch draws from | — |
| 5. Batched fetch | fetch the pool in nearest-first batches of `ALT_BATCH_SIZE` (8); **stop** once a non-major candidate qualifies under FAA+EASA; drop any candidate with **no model snapshot** at the ETA hour (`_assess` → None) | **`candidates_evaluated`** (= candidates actually fetched, the "N candidates" headline) |
| 6. Approach gate | drop a field that is **itself** MVFR/IFR/LIFR *and* has **no published IAP** (unreachable in those conditions); VFR always kept, any field with an IAP always kept | — |
| → | survivors, ranked closest-first | **`len(alternates)`** (returned to the client) |
| 7. View filters (client) | hide `is_major` (default on) + max-distance-from-dest (default 100 nm) | the **rows the pilot sees** |

So **`candidates_evaluated` is the number actually fetched (stage 5)** — often a
single batch thanks to the early stop, *not* the post-cap pool and *not* the
number returned. For a typical IFR destination the approach gate (stage 6) is the
dominant server-side reducer: most nearby fields are sub-VFR with no published
approach. Majors now reach stage 4 and compete for the 30 nearest-to-dest slots
(minor effect — large_airports are rare in the corridor, and the cap favours
exactly the default-visible set). The distance selector's **"All"** means *all
returned*, still bounded by the stage-4 cap — it does not re-query for a wider net.

The returned list is **not** filtered to "beats the destination" — it shows every
survivor with a per-row `dominates_destination` flag and `vs dest` Δ tags; the
"which is the nearest *improvement*" question is answered separately by
`nearest_improving` (computed over the full returned set, **not** re-filtered by
the view controls). `approach_filter_relaxed` (stage 6 graceful degradation)
suppresses the gate entirely.

### List-view controls
`renderRouteAlternates` (web) renders two controls above the table, defaulting to
a concise near-destination view; both are **session state** (persist across store
re-renders, reset on reload), not user prefs:

- **Hide major airports** (default **on**) — hides `is_major` rows
  (`large_airport`: Heathrow/Gatwick/Manchester). Regional fields with airline
  service (Exeter, Newquay, Bournemouth) are *not* major and stay visible. When
  off, major rows carry a `MAJOR` chip.
- **Within 50 / 100 / All nm** (default **100 nm**) — filters by
  `distance_from_dest_nm`. 100 nm shows near-destination diversions (incl. Exeter
  ≈ 63 nm) while hiding the far en-route/early-divert corridor candidates; "All"
  shows everything returned.

The summary line reports the breakdown (`N evaluated · M shown within Dnm · K
major hidden · …`). The **text digest mirrors this default view** (hide major,
≤ 100 nm; `_format_route_alternates` in `digest/text.py`), appending a
`(+N more … — see web)` line when items are hidden.

### Per-candidate instrument-approach gate
Applied **after** each candidate's own weather is assessed (not at
destination-level as the original design sketched). For each candidate, if its
*own* consensus category needs an approach (MVFR/IFR/LIFR via `_needs_approach`)
and it has no IAP, it is gated out. The record carries `best_approach_type`
(ILS > RNP > RNAV > VOR > NDB) as a minima proxy.

**Graceful degradation:** if no candidate has *any* IAP data at all (procedure
data absent) yet some would be gated out, the filter is relaxed and
`RouteAlternates.approach_filter_relaxed = True` is set instead of going dark.
The UI surfaces a warning when this flag is set.

## Pipeline integration
```python
# pipeline.py, after analysis (dest category known)
if days_out <= 2 and options.compute_alternates \
        and options.airports_db_path and not options.historical_mode:
    result.alternates = run_alternates(route, target_time, options.airports_db_path, ...)
    # BriefingUsage: alternates_computed, alternates_count, alternates_candidates
    # stage_timings["alternates"] tracked via perf_counter()
```
`ForecastSnapshot.alternates: RouteAlternates | None`.

Preference wiring copies the `auto_front_detection` pattern: `compute_alternates`
on the profile-settings model (`api/profiles.py`), read in `api/packs.py`
(`profile_settings.get("compute_alternates", True)` — default-on post-graduation),
set on `BriefingOptions`.

### Regulatory layer — separate co-located subsystem (#249)
`run_alternates` does NOT compute regulatory minima. A **pipeline post-step**
(`tasks/alternate_requirement.py:run_alternate_requirement`, called after
alternates + route weather) mutates `snapshot.alternates` **in place**: it sets
`RouteAlternates.alternate_requirement` (the destination "is a filed alternate
required?" trigger, FAA + EASA) and fills each `AlternateAirport.faa/.easa`
(per-candidate alternate-minima qualification). `run_alternates` only seeds the
NWP fallback inputs (`destination_ceiling_ft/_visibility_m`) it will read when no
destination TAF exists. That whole regime — FAA 14 CFR 91.169 binary + EASA
Part-NCO band, plate-minima proxy, TAF TEMPO/PROB conditional handling — has its
own design: **[alternate-requirement.md](./alternate-requirement.md)**. Keep the
two docs in their lanes: weather-divert-candidate geometry/assessment here,
regulatory minima there.

### Operational-friction flags (#344)
A weather-better, close divert candidate can still carry **non-weather** friction
— chiefly an unplanned international arrival (customs, immigration, GAR, PPR).
`AlternateAirport.operational_flags: list[OperationalFlag]` is a single
**extensible channel** for this: the cross-border flag is the first consumer;
future signals (water crossing #345, military/joint-use, drive-time) reuse the
same shape with no new rendering plumbing.

The cross-border flag (`analysis/operational_flags.py::cross_border_flag(origin_country, destination_country, alt_country, alt_is_poe)`,
called from `_build_alternate`) models **what the pilot is not prepared for**, not
merely "is there a border." Preparedness is the flight you *filed*
(`origin → destination`): if you filed an international arrival you already carry
the documents and made the arrangements, so diverting across a border you planned
for isn't the friction. Membership rules come from
`euro_aip.borders.crossing_requirements` (origin→destination = "planned",
origin→alternate = "alt"); the anchor is the **origin (departure) country** —
strictly the last departure airport, `route.origin` for single-leg briefings.

Three derived reasons, severity = worst that fires (none → no flag):

| Reason | Fires when | Severity |
|---|---|---|
| **Unprepared formality** | alt needs an axis (customs/immigration) that the filed flight didn't | **red** if alt needs *both* axes, else **amber** (absolute grade) |
| **Different country than filed** | alt is a different country than the destination **and** needs a formality, but adds no *new* axis (you're prepared, just wrong country) | **amber** |
| **Facility gap** | alt needs a formality but is **not** a POE | **amber** ("could not verify") |

Consequences worth knowing: a France-departed flight diverting to an EU field
(FR→IT) is silent (no formality); the same flight diverting to the UK is red;
UK→FR diverting to a German POE is **amber** (prepared, different country), not
red. `point_of_entry` only ever *adds* the facility note, never changes severity.
`OperationalFlag` carries `code` / `label` / `detail` / `severity`
(`amber`|`red`, never green).

**Known limitation:** `euro_aip.borders` models Schengen + EU-customs only, so the
**IE↔GB Common Travel Area** is not represented — an Ireland↔UK pair reads as a
full customs+immigration border (red) and over-flags (CTA removes immigration in
practice). Accepted as a conservative over-warn.

## Output data model (`models/alternates.py`)
`AlternateAirport` (geometry: `distance_from_dest_nm`, `enroute_distance_nm`,
`segment_distance_nm`, `position`, `detour_early_nm`, `detour_late_nm`;
assessment: `flight_category`, `wind_speed_kt`, `crosswind_kt`, `headwind_kt`,
`best_runway_id`, `ceiling_ft`, `visibility_m`, `agreement`, `per_model`;
suitability: `has_instrument_approach`, `best_approach_type`, `longest_runway_ft`,
`has_hard_runway`, `point_of_entry`, `iso_country` (ISO-3166-1 alpha-2, from the
euro_aip model — drives the cross-border flag), `is_major` (== `large_airport`;
hidden by default in the UI list controls); operational-friction:
`operational_flags` (see below); vs-dest flags: `better_category`,
`better_wind`, `better_crosswind`, `dominates_destination`; regulatory:
`faa`, `easa` — per-candidate alternate-minima qualification, filled by the
**alternate-requirement post-step**, NOT by `run_alternates` — see below).

`AlternateAxisPick` (`axis`, `icao`, `distance_from_dest_nm`, `position`).
`ALT_AXIS_LABELS` maps axis keys to display labels (used by text digest + UI).

`RouteAlternates` (`destination_icao/_category/_crosswind_kt`,
`destination_ceiling_ft/_visibility_m`, `eta`, `corridor_nm`, `radius_nm`,
`require_approach`, `approach_filter_relaxed`, `candidates_evaluated`,
`alternates`, `nearest_improving`, `computed_at`). All of those come from
`run_alternates`; only `alternate_requirement` is filled later by the post-step
(see "Regulatory layer"). The `destination_ceiling_ft/_visibility_m` pair is
`run_alternates`' own dest consensus, seeded *for* the post-step to read on the
no-TAF path — it is an input to the regulatory layer, not an output of it.

## Presentation
- **Briefing web UI**: `briefing-ui.ts:renderRouteAlternates(snapshot)` mirrors
  `renderRouteObservations`. Wrapper hidden when `snapshot.alternates` is null, so
  the section only appears D-2 inward. Columns: alternate (ICAO + info button) ·
  from-dest dist · before/after (+ detour pair) · category (+ agreement badge) ·
  wind · best-runway crosswind · approach type · vs-dest Δ tags incl. **"Better"**.
  Warns when `approach_filter_relaxed`. Each `operational_flags` entry renders as a
  severity-colored **⚠ chip** next to the ICAO (click → detail popup, reusing the
  per-row popup pattern); the flag detail also appears under "Operational notes" in
  the row's info popup. Call sites guard `operational_flags ?? []` because
  `briefing.json` is a raw passthrough — pre-#344 cached packs omit the key.
- **Plain-text digest**: `digest/text.py:_format_route_alternates` →
  `--- Weather Alternates ---` block with the nearest-improving picks (labelled
  via `ALT_AXIS_LABELS`) + ranked table (top 8). When the post-step populated
  `alternate_requirement`, it also prints the destination "Alternate required?
  FAA/EASA" line and per-candidate FAA/EASA tags (owned by alternate-requirement.md).
- **iOS**: `Views/Briefing/AlternatesView.swift` + `Models/API/AlternatesResponse.swift`.
  Mirrors the web defaults exactly (hide majors `@State` on, ≤ 100 nm, "All" =
  nil) — a hand-copied surface, so a change to the web list controls or the DTO
  must be mirrored here (`/sync-ios-web`). Cards render `operational_flags` chips
  and the FAA/EASA tags.
- **API / connectors**: `GET /api/flights/{id}/packs/{ts}/alternates`
  (`api/packs.py:get_alternates`) extracts just the `alternates` key of
  `briefing.json` — the block lives on the snapshot, **not** a standalone pack
  artifact. Web reads it from the snapshot bundle it already has; iOS / MCP /
  ChatGPT use this endpoint (`api/agent.py:get_alternates`,
  `mcp/server.py:get_alternates`, fetched via `mcp/client.py`). 404 covers all
  three "nothing computed" cases (pre-split pack, no snapshot, alternates off /
  destination not marginal). `get_briefing` carries only a compact hook; the MCP
  tool docstring is the place that repeats the **weather-improvement, not
  operational-suitability** caveat to the model.
- **LLM digest**: intentionally **NOT** fed to the prompt yet — the call in
  `digest/prompt_builder.py` is commented out (`#210`), though
  `_format_alternates_context` is written and ready. Deferred to avoid prompt
  bloat until the feature settles.

## Gotchas
- Consensus `mode` follows the **user's advisory aggregation preference**
  (`run_alternates(aggregation=...)`, threaded from the pipeline) — `majority`
  by default. This is deliberate: it keeps the alternate card in sync with the
  airport arrival card (both honor the same preference). The forecast map's
  own default remains `worst`, but its client recomputes per the user's toggle;
  all three share the one reduction in `airport_consensus.consensus`. Note the
  destination NWP consensus also feeds the regulatory alternate-required trigger
  on the no-TAF path — see `designs/alternate-requirement.md` ("Aggregation mode
  & TAF precedence").
- Fresh-fetch is *method-identical* to the map, not byte-identical (init time /
  hour can drift); the *recipe* matches, which is the guarantee we make.
- Doglegged routes: ambiguous CPA on sharp turns — `find_airports_near_route`
  returns the closest segment only; documented limitation.
- Near-departure "alternates" (`enroute_distance ≈ 0`) are really "turn back".
- No minima: approach presence + precision tier is advisory, never operational.

## References
- Geometry: `euro_aip` `find_airports_near_route`, `NavPoint.haversine_distance`;
  `analysis/route_geometry.py:compute_route_distances`
- Fetch reuse: `tasks/standalone_verification.py` (`fetch_model_snapshots`,
  `_fetch_forecasts_for_model`, `_enrich_with_sounding`, `fetch_ecmwf_grib_snapshots`)
- Shared assembly: `analysis/airport_consensus.py`; consumed by
  `tasks/map_queries.py`
- Pipeline / prefs: `pipeline.py`, `api/profiles.py`, `api/packs.py`
- UI: `web/ts/managers/briefing-ui.ts:renderRouteAlternates`;
  iOS `app/flyfun-weather/flyfun-weather/Views/Briefing/AlternatesView.swift`
- Connector surface: `api/packs.py:get_alternates`, `api/agent.py:get_alternates`,
  `mcp/server.py:get_alternates`
- Operational-friction flags (#344): `analysis/operational_flags.py:cross_border_flag`,
  `euro_aip.borders.crossing_requirements`; water crossing follow-up = #345
- Regulatory post-step: `tasks/alternate_requirement.py`,
  `analysis/alternate_requirement.py` →
  [alternate-requirement.md](./alternate-requirement.md)
- Related: [standalone-verification-plan.md](./archive/standalone-verification-plan.md),
  [advisories.md](./advisories.md)
