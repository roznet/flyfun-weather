# Flyfun Weather

> Medium-range (D-7 to D-0) aviation weather assessment for cross-country GA flights

Install: `pip install -e ".[dev]"` (local development)

Modules are grouped by area below; the headings are presentational only — discovery
matches on each entry's description and doc link regardless of grouping.

## Core pipeline & data

### architecture
System overview: pipeline, API, web app, storage layout (briefing.json + forecasts.json split), dependencies, phase roadmap.
Key exports: `execute_briefing`, `create_app`, `run_fetch`, `run_analysis`, `run_advisories`
→ Full doc: architecture.md

### data-models
Pydantic v2 models for routes, forecasts, analysis, snapshots, cross-sections, elevation, flights, and briefing packs. Snapshots stored as split files: `briefing.json` (analyses/observations/metadata) + `forecasts.json` (raw forecasts).
Key exports: `ForecastSnapshot`, `RouteConfig`, `RoutePoint`, `RouteCrossSection`, `WaypointForecast`, `SoundingAnalysis`, `VerticalMotionAssessment`, `RoutePointAnalysis`, `ElevationProfile`, `InversionLayer`, `Flight`, `FlightProfile`, `BriefingPackMeta`, `RouteAlternates`, `RouteSunAnalysis`
→ Full doc: data-models.md

### fetch
Weather data retrieval: Open-Meteo multi-point client, route interpolation, route-aware text forecasts (NWS AFD US / DWD Europe), SRTM elevation, model freshness, and GRIB2 enrichment (GFS/HRRR + ICON-EU/D2 + ECMWF IFS) with two-phase sequential decode for memory safety. ECMWF, ICON and GFS slots are GRIB-primary (no Open-Meteo request) when the GRIB gate passes, with a per-point Open-Meteo fallback; the Météo-France slot is AROME GRIB only and the UKMO slot Met Office UKV from AWS NetCDF, both with no fallback, UKMO skipped outside UKV's box or horizon.
Key exports: `OpenMeteoClient`, `interpolate_route`, `fetch_text_forecasts`, `get_elevation_profile`, `enrich_forecasts`, `grib_primary_skip_reason`, `fill_grib_primary_gaps`, `route_in_ukv_domain`, `nc_range.read_chunks`
→ Full doc: fetch.md

### weather-engine-specs
GRIB2 enrichment engine and data-source registry: GFS S3 (CLWMR/ICMR + cloud diagnostics patch), HRRR S3 (full-sounding replacement of the gfs slot on CONUS, Lambert grid), ICON-EU/ICON-D2 DWD (model-level sounding replacement, D2 explicit-convection fields, cache-warming economics), ECMWF IFS via ECPDS (pressure-level replacement + a1 surface fields), Météo-France AROME building the whole meteofrance slot from GRIB, no Open-Meteo (#940; kill switch `WB_AROME_ENABLED=0`; data-derived domain band table), plus per-model bucket paths, variable reference tables, gap-filling strategy and implementation gotchas.
Key exports: `plan_byte_ranges`, `find_best_ecmwf_run`, `icon_zarr.cache_model_level_blob`, `IconVariant`, `build_hrrr_cloud_diagnostics`, `build_ecmwf_surface_snapshot`, `propagate_all`, `purge_old_runs`, `precache_icon_d2_flights`, `warm_flights`, `warm_limits`, `cache_write_meter`, `route_in_arome_domain`
→ Full doc: weather-engine-specs.md

### freshness-markers
Marker-based per-(model, source) staleness decision for `/packs/freshness` + auto-refresh: an in-memory `MarkerStore` (5-min refresh loop) feeds a pure-compute, horizon-aware lookup in the HTTP path. Admin endpoint surfaces observed delivery delays vs. registry expectation.
Key exports: `SOURCE_REGISTRY`, `MarkerStore`, `get_store`, `check_source`, `run_freshness_loop`, `_build_data_status`, `gated_data_status`, `decide_refresh`, `catalog.build`
→ Full doc: freshness-markers.md

### time-alignment
Time and spatial alignment in the data pipeline: aware-UTC datetime convention, the `TZDateTime` column type that centralises it (aware-UTC in Python, naive-UTC in the DB, naive writes rejected — read before adding a datetime column), per-hour GRIB enrichment across flight windows, spatial index consistency, hour-matching merge logic, old pack backward compatibility.
Key exports: `TZDateTime`, `compute_flight_window_hours`, `compute_icon_eu_flight_window_hours`, `_forecast_hour_to_utc`, `_merge_cloud_water_into_sections`
→ Full doc: time-alignment-audit.md

## Analysis & meteorology

### analysis
Aviation-specific analysis: wind components, MetPy sounding analysis (thermodynamics, DD/NWP cloud methods, four icing methods, inversions, convective, vertical motion/CAT), altitude advisories, model divergence scoring. Icing gated by `is_in_cloud_layer()`; icing/cloud methods user-selectable. Per-subsystem deep-dive audits (clouds, convective, icing, cross-cutting) and an explicit meteorological-decisions log (reasoning + rejected options) are linked from the doc.
Key exports: `compute_wind_components`, `analyze_sounding`, `compute_altitude_advisories`, `compare_models`, `assess_vertical_motion`, `detect_inversions`
→ Full doc: analysis.md
→ Icing methods: icing-models-analysis.md · severity plan: plans/icing-accretion-severity.md (#1051)

### meteorology-decisions
The rules in force for every weather threshold, calibration and source choice, with why and what was rejected. Starts with a "Current rules" page by theme (clouds, ceiling and visibility; model sources; icing; precipitation type and frost; corridor; convection; radar storms; turbulence and wave; fronts and 3D; wind and flight path; METAR and TAF reading; live alerts; digest and feasibility), then one short section per decision, §1 to §112, with stable numbers that code comments cite. Read before changing any weather calibration or threshold: the choice was likely made deliberately. Full older text (measurements, replays, worked examples), same numbers: archive/meteorology-decisions-history.md. Review of January 2027: meteorology-decisions-review-2027-01.md.
→ Full doc: meteorology-decisions.md

### analysis-metrics
Comprehensive catalog of all ~85 weather metrics across the 6 model slots (plus HRRR/ICON-D2 GRIB sourcing): Open-Meteo API sources, GRIB2 enrichment, MetPy derivations, SFIP/Ogimet icing indices, per-model availability matrix, and known issues.
→ Full doc: analysis-metrics.md

### advisories
Route advisory system: 22 deterministic evaluators across 11 categories (icing: one card graded for the aircraft's FIKI equipage (#827), plus freezing precipitation, cloud, precipitation/en-route visibility, turbulence incl. wave-corroborated mountain wind, convective incl. convective-character, winds-aloft trip impact, airport conditions incl. density altitude, LLWS and terminal convective, feasibility incl. approach and departure feasibility, model-quality, fronts, sun) with per-model severity grading, user-tunable params, registry auto-discovery, worst/majority aggregation, and recalculation without re-fetching.
Key exports: `evaluate_all`, `get_catalog`, `RouteContext`, `RouteAdvisoriesManifest`, `AircraftEquipage`, `grade_aircraft_icing_model`
→ Full doc: advisories.md

### profile-settings
Flight-profile settings as live defaults (#1059): one resolver layering code defaults → the profile's system template (a live link) → stored overrides; server-side pruning on POST/PUT so profiles store overrides only; `advisory_models` presence as the "different models for advisories" toggle; `resolved_settings.json` written per briefing pack; migration 125 (seed-subset conversion, pinning that keeps every other grade identical).
Key exports: `resolve_profile_settings`, `ResolvedSettings`, `code_defaults`, `template_seed_settings`, `materialize_template`, `write_resolved_settings`, `prune_settings`, `migrate_profile_settings`, `plan_profile_migration`
→ Full doc: profile-settings.md

### alternates
Weather-based alternate airports (D-2 inward, gated by `compute_alternates` pref, default-on): for a marginal destination, surface the nearest divert candidates that fix a deficient axis (category, wind, crosswind), classified before/after with a detour pair. Per-airport assessment shares `analysis/airport_consensus.py` with the forecast map (consistency guarantee). Per-candidate approach gate + cross-border operational flags; rendered in web UI, iOS, text digest and via the MCP/agent alternates endpoint (not yet in the LLM prompt).
Key exports: `run_alternates`, `RouteAlternates`, `AlternateAirport`, `AlternateAxisPick`, `OperationalFlag`, `cross_border_flag`, `best_ceiling`, `flight_category`, `enrich_wind`, `consensus`, `compute_route_distances`
→ Full doc: alternates.md

### alternate-requirement
Regulatory "is a filed alternate required?" for the destination, computed two ways — FAA (14 CFR 91.169, binary) and EASA Part-NCO (Likely/Marginal/Unlikely band) — plus per-candidate alternate-minima qualification for each #210 divert candidate. Forecast ceiling/visibility are real (TAF at D-0, NWP consensus otherwise); the unknown plate minima are estimated as a per-approach-class range that sets the Marginal band width. Pure logic in `analysis/alternate_requirement.py`, wired as a pipeline post-step.
Key exports: `run_alternate_requirement`, `compute_faa_trigger`, `compute_easa_trigger`, `compute_faa_qual`, `compute_easa_qual`, `build_window`, `APPROACH_CLASS_PROXY`, `AlternateRequirement`, `AlternateQual`, `BandVerdict`, `TriggerVerdict`
→ Full doc: alternate-requirement.md

### timing-scenarios
"Is there a better departure time?" — opt-in per-flight Flexibility scan (none / alternate time / same day / ±day) that re-grades the route at other departure hours on the full advisory set. ECMWF-anchored coarse-to-fine: free in-window candidates graded multi-model, a background ECMWF-only daylight sweep for provisional ones, and an on-tap multi-model confirm. Enforces a hard honesty invariant — never grade an hour whose fields aren't decoded for the model being claimed (`compute_model_coverage` / `refused_times`), because `at_time()` clamps silently. Scans keyed by (flight, ECMWF run).
Key exports: `run_time_scan`, `compute_model_coverage`, `candidate_valid_times`, `extend_ecmwf_daylight`, `extend_openmeteo_adjacent_day`, `confirm_candidate`, `compute_daylight_window`, `TimeScanStatus`, `TimeCandidate`, `ModelCoverage`
→ Full doc: timing-scenarios.md

### flight-path
Per-aircraft climb / cruise / descent path of a briefing (#1005), with stepped cruise levels from ICAO speed / level groups (#1106, the lower of a forward climb curve and a backward descent curve): class presets from the ICAO category (trainer, high-performance, turbo piston, twin, turboprops, unadvertised light jet with Mach) with pilot overrides on the aircraft, still-air integration with a headwind hook, server-side duration estimate, path stored on the route-analyses manifest, `WB_FLIGHT_PATH` shadow/live/off. Phase-1 consumers: aircraft icing (exposure along the path, non-FIKI iced rate × 0.7), VMC / cloud tops (graded on each cell's flown band, in-cloud stretches on climb and descent), solver `rate_limit`. Every advisory reads the level of its segment via `RouteContext.cruise_level_ft(idx)` (#1106).
Key exports: `compute_flight_path`, `resolve_performance`, `PRESETS`, `recompute_for_cruise`, `route_flight_path`, `analyses_flight_path`, `resolve_level_changes`, `flight_path_mode`, `FlightPath`, `PathLevel`, `LevelChange`, `parse_route_levels`, `AircraftPerformance`, `with_path_shadow`, `flown_band`, `path_rate_limit`
→ Full doc: flight-path.md

### vertical-profile-solver
Shared `(route-distance × altitude)` cost-field path-finder behind altitude-dependent advisories: one solver replaces the per-axis VFR mitigation gates and is reused by icing-escape, superseding the ad-hoc #328/#330 corridor logic. Produces the climb/descent profile a mitigation suggests.
Key exports: `vertical_profile.solve`, `CostModel`, `Profile`, `Blockage`, `floor_reachable_bins`, `build_cost_model`, `MitigationProfile`
→ Full doc: vertical-profile-solver.md

### synoptic-charts
DWD + Met Office surface-analysis charts as the Synoptic Forecast basemap, with the Hewson gridded overlay and gate-detected front polylines drawn on top: shared `ChartCache` disk/projection layer, source-gated manifest + serve endpoints, and a <1px Python↔TS projection-equivalence contract (generated constants + fixture) so the grid and fronts land where the chart says they do. A 30-min collector fetches every cycle and a shared 10 GB budget (`WB_CHARTS_KEEP_GB`) keeps months of them; the mini archives each to the NAS.
Key exports: `ChartCache`, `ChartCalibration`, `enforce_budget`, `collect_once`, `serve_chart_bytes`, `build_source_manifest`, `SOURCES`, `makeChartProjection`, `makeChartInverseProjection`, `HewsonGridLayer.setProjector`, `SynopticMap.setBasemap`
→ Full doc: synoptic-charts.md

### atmos3d
Server side of the 3D Synoptic view (#1071): one binary `.a3d` file per model step (ECMWF; ICON-EU since #1077; 0–117 h) with msl (Europe + wide 35–72°N × 45°W–40°E frame from ECMWF open data), H/L centres, model ground, freezing levels, cloud/phase/icing proxy on 10 levels, winds, precipitation rates, towers through the native firing gate, and Hewson fronts at height with level links and symbols. Built on the compute node after the Hewson precompute, shipped through a validated inbox, served by `/api/atmos3d/manifest` and `/api/atmos3d/step`, drawn by the web Synoptic tab's 3D mode (#1072, lazy three.js chunk; follows the picker's model: ICON-EU or ECMWF) and natively on iOS (Metal) and Android (OpenGL ES) from the forecast map (#1088); the 2D "Model relief" basemap draws the same ground on the same projection and hands its view to 3D, #1080). A briefing's flight path is drawn in the scene from the cross-section (`/route-3d`, #1089). Precipitation falls, animated in a stateless vertex shader (density by rate band, speed and look by type, #1099).
Key exports: `build_run`, `build_step`, `encode_step`, `decode_step`, `decode_header`, `find_centres`, `find_towers`, `link_levels`, `fronts_payload`, `wide_msl`, `ingest_inbox`, `read_lattice_vars`, `model_surface_height_m_grid`, `snapshot_front_lines`
→ Full doc: atmos3d.md

### frontal-detection
Zone-scale frontal presence detection from 850hPa gridded fields. Two-pass anomaly filtering, dual T850+θe gradient thresholding, 20 European zones, cross-front wind classification, clearance timing. Integrated, default on, advisory informational: per-leg Hewson path wired into pipeline/scheduler (gated by `auto_front_detection`); zone-aggregation path is CLI-only. Hewson snapshots are precomputed from each model's GRIB (ECMWF a2, GFS S3, ICON-EU DWD; 0 Open-Meteo calls, #911) on the 99 × 183 grid.
Key exports: `compute_frontal_zones_dual`, `classify_front_type`, `build_zone_timeseries`, `find_fronts_in_regions`, `find_frontal_clearance_time`, `compute_timing_spread`, `hewson.grib_source.resolve_run`, `read_lattice_fields`, `prepare_level_fields`
→ Full doc: frontal-detection.md

## Visualization & briefing UI

### visualization
Four synchronized client visualizations: canvas cross-section (28 registered layers incl. advisory highlight + night shading), canvas route graph (14 scalar metrics), Leaflet route map (16 metrics from the served route catalog shared with iOS/Android, #996 chrome with altitude stepper, front + airport-forecast + observed overlays), and dynamic canvas Skew-T (see skewt-canvas.md). Switchable themes with theme-aware legends; four layout modes (cross-section, compare, split, map); model-availability NWP fallback, shared color scales and hover sync. Compare mode paints server-computed model agreement (texture tiers: all / most / one, `compare-agreement` endpoint), on web, iOS and Android (#1044: entered from the model picker, family chips as a pick-one). Phones add a full-screen Explore view (#963): pinch / pan zoom that redraws a windowed transform, and a point inspector listing server-built rows (`inspector-rows` sidecar + endpoint).
Key exports: `CrossSectionRenderer`, `CompareSectionRenderer`, `build_compare_agreement`, `CompareSectionPainter`, `CompareModeController`, `RouteGraphRenderer`, `RouteMapRenderer`, `SkewTRenderer`, `extractVizData`, `getAllLayers`, `getLayerLegend`, `getActiveTheme`, `setActiveTheme`
→ Full doc: visualization.md

### cloud-corridor
Corridor cloud and icing on the cross-section (#1131, #1137): Route only / 30 km worst case / 30 km graded views. Icing (#1137): where icing is possible the raw samples (cover, T, RH, cloud water, ice, omega) are stored within 2 h of each point's pass (sidecar v3) and Ogimet-NWP + SFIP run per sample at analysis into `RoutePointAnalysis.corridor_icing` (worst per level + light+/moderate+ shares, meteorology-decisions §106). Cloud cover sampled in the GRIB decode workers on a 30 km line across the track (15 samples, ICON P+CLC, ECMWF cc), reduced to max / share >= FEW / share >= BKN per point, level and hour, stored as `cloud_corridor.npz` in the pack; layers built at analysis on the route's heights into `RoutePointAnalysis.corridor_cloud_layers`. Display only (meteorology-decisions §104), except for profiles with `corridor_grading` (#1138, §112): half the corridor at BKN/OVC or at a risk counts, never below the route, en-route only (5 NM from each end), each model line says "within 15 km of track" or "on route", the time scan refuses times with less corridor coverage; sidecar v4 records sampled hours, icing samples within 3 h.
Key exports: `corridor_geometry`, `collecting`, `reduce_corridor`, `load_corridor`, `load_corridor_for`, `point_corridor_layers`, `point_corridor_graded_cloud`, `build_corridor_icing_graded`, `label_corridor_grading`, `corridor_coverage_drops`, `hasCorridorCloud`, `corridorVizLayers`, `pack_samples`, `point_corridor_icing`, `build_corridor_icing`, `hasCorridorIcing`, `corridorIcingZones`
→ Full doc: cloud-corridor.md

### skewt-canvas
Dynamic client-rendered Skew-T log-P diagram (replaces static MetPy PNGs): canvas grid, T/Td/parcel curves, CAPE/CIN shading, overlay bands (clouds/icing/inversions/convective), dual-axis side panel (14 variables, theme-grouped), hover tooltip + cross-section-linked cursor, and a multi-model Compare mode. Sidecar-first: derived variables come from `sounding_profiles.json.gz` written at refresh, recompute only as fallback.
Key exports: `SkewTRenderer`, `SkewTTransform`, `attachSkewTInteraction`, `SkewTCompareRenderer`, `attachSkewTCompareInteraction`, `renderSkewtCompareControls`, `renderCompareSidePanel`, `VARIABLE_REGISTRY`, `VARIABLE_GROUPS`, `SKEWT_OVERLAYS`
→ Full doc: skewt-canvas.md

### route-graph
2D chart below the cross-section for scalar weather values along the route. Dual Y-axes, extensible metric registry (14 metrics incl. the two observed measurements, CIN, region-aware QNH/Altimeter, AGL ceilings with an above-scale state), line and bar render types, hover sync with the cross-section, and metrics driven by advisory presets.
Key exports: `RouteGraphRenderer`, `attachRouteGraphInteraction`, `ROUTE_GRAPH_METRICS`, `sampleMetric`, `getMetricById`, `renderRouteGraphControls`
→ Full doc: route-graph.md

### forecast-page
Pan-European weather overview map with per-airport forecast visualization (10 metrics incl. alternate-required, visibility and runway crosswind/headwind, server-baked consensus modes). Cache layer serves pre-computed JSON with staleness tracking, falling back to live queries. Historical tab (#629) replays METAR / TAF (re-read at T) / model runs fetched before T (lead D-0..D-6) at any past 30-min instant, reading pruned snapshots from the Parquet archive; ported to iOS as `HistoricalMapView` on the forecast map's marker layer. "Now" tab (#656): latest METAR (`/maps/now`, unsnapped), radar + satellite IR tiles, lightning and the experimental cell overlay, each toggleable with its own time on the badge, refreshed every 5 min while visible; on iOS and Android as the map's third mode Forecast | Past | Now (#1074, `NowMapRules` codec shared with the web URL); a tapped airport opens the briefing's airport card with no flight (`/maps/now/airports/{icao}`, built from the map's own stored METAR row, TAF strip for the next 8 h). Share view (#796): every tab deep-links its own prefixed URL slice (`fc.`/`hist.`/`now.`/`syn.`/`clim.`, `UrlStateful` contract) incl. a per-tab map viewport key. Airport panel Days view (#1158, `/maps/airport-days`, all modes server side; Hour | Days on phones).
Key exports: `get_forecast_map_data`, `build_airport_days`, `renderAirportDays`, `assemble_map_airports`, `get_historical_map_data`, `get_now_map_data`, `compute_historical_range`, `read_taf_at`, `WeatherMap`, `HistoricalTab`, `NowTab`, `fetchForecastMap`, `HistoricalMapViewModel`
→ Full doc: forecast-page.md

### briefing-sidebar
The briefing page layout (the only one; classic was removed): fixed left rail (route identity, derived glance summary, scroll-spy nav, freshness, controls) + scrollable main pane, resizable, with per-section focus mode. Main-pane section order matches `NAV_GROUPS` (unit-tested). The rail owns no data — it derives its summary from already-rendered DOM and builds its nav from the `NAV_GROUPS` whitelist of `data-section` keys, so it adds/removes without touching other managers. `?section=<key>` opens the page focused on one section and a framing page switches it with the `wb-frame:section` message (in-memory only, never persisted); the doc also lists the whole `wb-frame:*` protocol.
Key exports: `initBriefingLayout`, `initSectionFocus`, `focusSection`, `exitSectionFocus`, `focusedSection`, `FOCUSABLE_SECTIONS`, `parseSectionParam`, `parseSectionMessage`, `NAV_GROUPS`
→ Full doc: briefing-sidebar.md

## Output & D-0 weather

### digest
Output generation: plain-text digest, enhanced Skew-T plots (CAPE/CIN shading, hodograph, indices panel), LLM-powered weather briefing via LangGraph (short-range traffic-light + long-range outlook regimes), deterministic guardrails.
Key exports: `format_digest`, `generate_all_skewts`, `run_digest`, `WeatherDigest`, `LongRangeDigest`, `run_guardrails`
→ Full doc: digest.md

### metar-taf-route-weather
D-0 METAR/TAF integration: fetch route-corridor observations, compare vs NWP, wind advisory, TAF highlighting, observations refresh. Observation proxy (#767): a departure/destination with no METAR/TAF of its own reads a nearby corridor station's (≤ 10/15 NM, |Δ elev| ≤ 100 ft, curated overrides in `configs/obs_proxy.json`), recorded on the field's row and read by every terminal consumer through `RouteObservations.terminal`. Per-airport runway + wind picture (#758: runways at true heading, METAR and TAF-at-ETA winds, euro_aip components, the table's own best runway) for the clients' runway/wind dials. Sibling D-0 **route SIGMET** integration (area hazards, no model comparison) shares the module + real-time refresh seam, which since #637 writes the per-flight live layer instead of patching the pack; changes since the briefing come from `classify_changes` (live-observation-layer.md).
Key exports: `run_route_weather`, `run_observation_comparison`, `run_realtime_refresh`, `compute_wind_advisory`, `RunwayWindPicture`, `build_runway_wind_picture`, `get_runways`, `RefreshDelta`, `RouteObservations`, `AirportObservation`, `run_route_sigmets`, `RouteSigmets`, `SigmetAlongRoute`, `RealtimeRefreshResult`, `resolve_obs_proxy`, `apply_obs_proxies`, `ObsProxy`, `TerminalObservation`
→ Full doc: metar-taf-route-weather.md

### live-observation-layer
Flight-day live layer over an immutable briefing (#637): per-flight `live.json` beside the packs (newest METAR/TAF, route SIGMETs, observed radar/lightning/tops, each with its own `updated_at`), written by the D-0 ↻ press, the app's Start (#812: the first ground fix at the departure re-times the flight to fix + 10 min, earlier than the plan too, and updates the layer and highlight at once) and a 10-min server tick (departure −3 h … arrival +1 h, 5 min for started flights) that shares one METAR/TAF fetch with the verification loop; served by `GET /api/flights/{id}/live`, overlaid on snapshot/bundle/report, `live_updated_at` on pack meta and the flight list. Separate significance classifier vs the briefing, or vs the layer's own starting point when a D-1 pack has no observations (both directions, no hysteresis; category, convective, significant-weather and wind-advisory triggers tiered by role in `AIRPORT_POLICY`, only while they can still matter; every new route SIGMET alerts, a reissue replaces its predecessor (#682); alert-once memory, airports only when worse than already alerted (§45, #722)) — never re-grades. Append-only per-flight `live_history.jsonl` (#643): change events, raw METAR/TAF/SIGMET once each, radar/lightning evidence, pack switches; rebuildable into a regression scenario. Each change row's trail (#669): on/off spans, "Nth time today", a METAR category strip, and rows that cleared on the weather in the last hour, computed at read time from the history (`live_trail.py`), display only. Regression scenarios replay a real flight morning tick by tick. Radar storms against the route (#688): the newest pushed cell display file → one `LiveStorm` per lineage group (core35 + its core41s) with side, off-track distance, abeam ETA, closing/moving-away, last-30-min off-track history and a logged closest-approach estimate (`observed/storms.py`, `LiveLayer.storms`, `/live`); storm rows replace the radar/lightning ring rows while the feed is up (§41); one gate (`operational_cells`, #696) holds the node's suspect echoes out of rows, alerts, glance and bands together, off by default, and the rain rings the node marks as their own skirt (`suspect_outlines`, #702) leave the bands with them; `scripts/replay_live_history.py` replays prod histories with cells as of each tick and scores the estimates. Against the forecast (#792, §110): each storm and storm row carries `briefing_forecast` from the pack's forecast lane (models whose Convective ribbon is AMBER/RED within ±10 NM, `analysis/forecast_compare.py`); a forecast storm stays a `worse` row with its alerts, but the glance headline, the highlight facts and the agent block read it "as briefed" ("as briefed by GFS" for a minority). Observed-tab nutshell (#690): `LiveLayer.glance` (one line per phase + a briefing comparison, observations only, "unavailable" never "clear"), `ribbon` (binned radar/lightning/SIGMET/station lanes with ETAs) and a tap-to-map `focus` on storms/SIGMETs/stations/segments, built each tick (`tasks/live_glance.py`), on `/live` and the agent block. Observed highlight (#697): Haiku phrases a code-built facts block, shown since 2026-10-09 above the nutshell on iOS and web (alert lines above it, iOS folds the rest under "Details", web leaves it unfolded) with an "AI-written" caption, its written time and a 👍/👎 stored as `highlight_rating` feedback with the rated line (`feedback.context`, migration 100), and quoted in the agent `live` block; regenerated only on a significant change against the state stored with the last generation (#706: METAR interpretation, 25 NM rain bins, cell flags, change rows by identity, passed airports ignored, none after arrival: a landing, or a take-off or fix's estimate + 20 min, never the plan alone, #815); a highlight patched in after its tick moves `highlight_updated_at`, not `live_updated_at` (#815), and the facts never show a figure that gate ignores. Clients: iOS per-flight live cache + D-0 poll, web visibilitychange + poll, "Since this briefing" panel; the nutshell + ribbon render on both from one mirrored pure-rules pair (`ribbon-core.ts` ↔ `RouteRibbonRules.swift`, same-string tests each side), as do the departure/destination runway + wind dials (#758, `runway-wind-core.ts` ↔ `RunwayWindRules.swift`) and the web reads the same exported `/live` ticks as the iOS UI test. Agents (#641): a compact `live` block on MCP / ChatGPT `get_briefing` from one helper, `live_summary` (MCP via `/live/summary`). Flight progress (#759, #760, #761): one `FlightProgress` (the plan, corrected by the owner's manual take-off / landed entries via `POST /flights/{id}/live/progress` and the app's GPS fixes via `POST /flights/{id}/live/position`: sparse corrections to the plan: a fix measures a delay and the plan's speed carries it on, scaled by the speed flown between fixes far enough apart; airborne / on the ground read from the height above the terrain; never backwards; take-off, departure hold and landing inferred; ADS-B to come) is what every consumer measures flown distance, ETAs, passed, arrival, TAF-at-ETA and the live window against; a `progress` block on the layer, `/live` and the agent block; per-flight `position_sharing` (none / along_route / full) redacts it, and in `none` every ETA, for non-owner viewers. Route locator (#790): one server-side `RouteLocator` per tick words every live position against route waypoints, ribbon stations and coast-out/in points ("10 NM before Middelburg (EHMZ)", "29 NM east of departure"), with hysteresis for storms, a structured `RoutePlace` beside the text, and airports placed by euro_aip's signed along-track projection. Observed latency (#751): `live_tick_timing` (one row per flight per tick: report times, fetch, commit, highlight, progress source and fix time for the fix-age-at-use stat, #761) and `live_delivery` (one row per new version a client received) feed an admin p50/p95/max per hop, report time to device (`tasks/live_timing.py`, Performance tab).
Key exports: `LiveLayer`, `LiveChanges`, `LiveChange`, `LiveStorms`, `LiveStorm`, `RouteLocator`, `RoutePlace`, `for_route`, `coast_crossings`, `build_storms`, `operational_cells`, `build_glance`, `LiveGlance`, `facts_and_gate`, `gate_changes`, `LiveRibbon`, `LiveFocus`, `load_cell_frames`, `RouteTrack`, `FlightProgress`, `ProgressEvent`, `FixData`, `flight_progress`, `progress_block`, `record_progress_event`, `record_progress_events`, `live_window_end`, `run_start_update`, `first_landing_at`, `redact_live`, `redact_summary`, `sharing_for_viewer`, `commit_live_update`, `CommitTrace`, `load_live_history`, `overlay_live`, `live_for_pack`, `live_summary`, `change_trails`, `trails_for_pack`, `classify_changes`, `airport_roles`, `LiveTick`, `find_live_flights`, `live_router`, `latency_report`, `record_delivery`
→ Full doc: live-observation-layer.md

### current-conditions
Observed conditions along the route (#574, phase 1): OPERA radar reflectivity + rain rate, EUMETSAT MTG total lightning and satellite cloud tops, collected as local frames and sampled in 5/10/20 NM discs around every route point. Displays observations only — no verdict, no advisory wiring; the cross-check is visual, with `observed-tops` drawn over the NWP cloud bands. Load-bearing invariants: `nodata` (half the OPERA grid) never conflated with `undetect`; parallax applied before corridor membership (52 km median displacement vs a 37 km corridor); one windowed read, never per-station file access; no synthetic shared timestamp; each source gated on its declared geographic domain (OPERA = Europe, MTG disc) before any read. Intensity words (light/moderate/heavy/very heavy/extreme) are one NWS VIP ladder with the mm/h boundaries derived from it via Marshall-Palmer, shared by the summary prose and all three colour ramps — a published class, not a grade (meteorology-decisions §33). Payload inline on `briefing.json`; imagery served from `/api/observed`: radar as stamp-keyed Web Mercator tiles sliced from a per-frame canvas the collector builds once (smoothed, class-anchored paint), a proxied EUMETView satellite IR underlay (display only), cloud tops as a corridor image (#652); lightning drawn as small age-faded bolts on both clients (#665: web one-canvas `FlashGlyphLayer`, iOS `ObservedLightning` + one `LightningOverlay`). Gated on `WB_OBSERVED_ENABLED`. Italy gap (#923): Radar-DPC VMI/SRI written into OPERA `nodata` pixels only, stored beside the frame as `<stamp>.dpc.tif` before its sidecar and applied at read time in the OPERA readers (`observed/dpc.py`, `WB_OBSERVED_DPC`, off by default). Second call site (#575): the same sampler at the ~620 verification watchlist airports, every frame persisted as Parquet under `DATA_DIR/archive/observed/` on the METAR ingest tick (observations only, nothing scored at write time; `WB_OBSERVED_ARCHIVE_ENABLED`); scored offline against the forecast snapshots by `verify convective-score` (#793, metar-taf-accuracy.md).
Key exports: `build_observed_conditions`, `ObservedConditions`, `FrameStore`, `dpc.fill_block`, `dpc.collect_fill`, `sample`, `sample_flashes`, `collect_once`, `run_observed_collect_loop`, `render_overlay`, `write_canvas`, `tile_png`, `build_summary`, `covering_sources`, `has_radar`, `read_grid_frame`, `run_observed_archive`
→ Full doc: current-conditions.md

### radar-volumes
Observed radar heights on the in-flight cross-section (#1093): single-site ODIM volumes from the EUMETNET ORD bucket (same as OPERA), fetched only for radars within 150 km of live routes (demand file written by the live tick, 25-min TTL), listed per radar at most every 2 min, DBZH tilts ≤ 45°, 30-min retention. Plain h5py reader; 4/3-earth beam heights; 1 NM × 500 ft grid to 40,000 ft with three states (dBZ / clear / not seen), nearest radar wins, beam-depth fill; echo top 18 dBZ and core top 45 dBZ with "or higher" caps; RLE columns on `ObservedConditions.radar_profile` in the real-time refresh only. Layer `observed-radar` (default off) on web / iOS / Android. Display only (meteorology-decisions §100). Gated `WB_RADAR_VOLUMES`, `WB_RADAR_VOLUMES_SKIP`.
Key exports: `VolumeCollector`, `VolumeStore`, `read_sweeps`, `note_demand`, `read_demand`, `volumes_enabled`, `build_route_profile`, `build_profile`, `beam_geometry`, `RadarSite`, `load_sites`, `refresh_sites`, `select_radars`, `ObservedRadarProfile`, `radar_profile_rows`
→ Full doc: radar-volumes.md

### observed-cells
Radar cell analysis on a home compute node (#650, slice 1 of observed-motion §10; #656 pushes a per-frame map-ready display file — outlines + reduced cells + 30-min arrow — to the droplet via rsync, `WB_CELLS_PUSH_TARGET`, off by default): an always-on loop (`python -m weatherbrief.observed.cells run`, `WB_CELLS_ROOT`) archives every OPERA DBZH/RATE and MTG LI frame (CTTH opt-in via `WB_CELLS_SOURCES`) with the shared collector (`FrameStore(retain_all=True)`, `collect_once(lookback=, max_fetch=)`) and writes one deterministic gzipped-JSON catalogue per radar frame: rain areas (20 dBZ) and cores (35 and 41 dBZ) with peak, extent, run-length footprint, rain rate (2 km RATE mapped onto the **1 km** DBZH grid), lightning within 5 km, parallax-corrected cloud top, field motion from masked NCC tiles (withheld on split/merge or low support), identity across frames (advect + dominant overlap) and a developing/steady/decaying trend. #662 adds lineage-smoothed and centroid-track velocities plus semi-Lagrangian advection along the tile motion field; self-scores all five projections (raw/smoothed/track/field/field_anchored) vs persistence at 30/60 min side by side (`scores` CLI), the map arrow stays raw (`CellPolicy.display_motion`) until the archive says otherwise; `replay` reproduces catalogues byte for byte; `render` draws review PNGs. #666 cuts frame→droplet latency: no wait for RATE/LI (newest RATE on disk, `rate_age_min`; lightning amended later as display revision `<stamp>.r1`, history flashes filled by (time, id)), 10-s radar poll from +4 min, push right after the display file, 12-FFT masked NCC on a thread pool. All numbers in a versioned `CellPolicy`. Runs on macOS and Linux (numpy/scipy only). Nightly `archive` subcommands (#658): pack a complete day into per-source tars + a cells tar.gz + manifest (gaps, versions, event class), verify against NAS sha256s, prune verified days (frames 48 h, analysis 90 d, never today/yesterday), plan NAS deletions (frames 12 months unless event/pinned), restore into a scratch root. #688: each display cell names the lower-tier cell it sits in (`within`), so the droplet groups a storm's tiers. #696 asks whether an echo is weather at all: per-core clutter evidence (`clutter.py`) on `core35`/`core41`, gated on **isolation** — a genuine core is embedded in its own >=20 dBZ rain, clutter is a bare block in air the radar found empty (0 of 683 lightning-corroborated cores flagged, 0.7-1.4% of all cores, on the 17 reference frames) — with onset/robust-peak/Gabella-continuity corroborating, OPERA `qi_total` and area-to-perimeter recorded at zero weight, lightning and cloud top as vetoes, missing evidence never support, nothing deleted; per-frame and pixel-keyed so replay reproduces it, re-scored from stored features on the lightning amend; the suspect/confirmed levels and `suspect()` are a leaf `levels.py` so both sides read one definition; #702: the display file marks the `rain20` rings that are a suspect echo's own skirt (`suspect_outlines`, `suspect_regions`: holds a core, every core suspect, area ≤ `rain_ratio_thin` × theirs), so suppression reaches the rain tier; `cells clutter` reports flag rate and `weather_lost` over archived catalogues (`clutter_eval.py`), and `scripts/clutter_validate.py` is the gated end-to-end check (fetch frames from a node over ssh, replay locally, pool spans with `--also`, cross-day fixed-site recurrence as the positive evidence).
Key exports: `CellPolicy`, `ClutterPolicy`, `DEFAULT_POLICY`, `MOTION_VARIANTS`, `MotionField`, `project_centroid`, `summarise`, `detect`, `estimate_flow`, `masked_ncc`, `read_catalogue`, `catalogue_path`, `display_path`, `build_display`, `push_pending`, `process_frame`, `run_tick`, `run_forever`, `replay`, `coverage_report`, `render_frame`, `assess`, `assessable`, `rescore`, `suspect`, `suspect_regions`, `rows_over`
→ Full doc: observed-cells.md

### cells-overlay
Droplet side of the cell overlay (#656): the home node's display files land in an rsync inbox (`CELLS_INBOX_DIR`), are validated (schema, policy_version, stamp) and moved into `DATA_DIR/observed/cells/display` (24 h), and served by `/api/observed/cells/frames` (stale state, "unavailable since", each frame's newest revision `key`) and `/api/observed/cells/{stamp}.r<n>.json` (optional bbox, immutable per revision; #666: a frame is re-issued as r1 when its lightning lands, a bare stamp serves the newest uncached). Ingest every 5 s. Gated on `WB_CELLS_INGEST_ENABLED`. Stale after 25 min of the overlay's own age; overlay paired to the drawn radar stamp, else newest at-or-before, labelled with its own time. Web: one shared Leaflet renderer (`CellsLayer`, pure rules in `cells-overlay-core.ts`) on the maps page's "Now" tab and the briefing route map's Cells toggle (off by default, corridor bbox + 50 NM). iOS (#661): the same rules in `CellsOverlay`, `RouteCellsModel` (one for the route map's Cells toggle, one for the Observed tab's cell list). #696: the additive `clutter` block is served unchanged (no schema bump; clients do not read it yet) and may be kept out of the route products via `WB_CELLS_CLUTTER_SUPPRESS`, off by default; #702 adds `suspect_outlines` (rain rings the bands skip under suppression; validated, re-mapped by the bbox filter).
Key exports: `DisplayStore`, `ingest`, `validate`, `frames_status`, `filter_bbox`, `cells_ingest_enabled`, `clutter_suppress_enabled`, `suspect_outlines`, `run_cells_ingest_loop`, `CellsLayer`, `matchCellFrame`, `cellsBadge`, `drawCells`
→ Full doc: cells-overlay.md

## iOS app

### ios-app-overview
iOS/iPad companion app entry point — start here, links to all ios-app-* docs. Phase 1 + Phase 2 complete; Phase 3 M0 (aircraft registry) shipped; the M1 PIREP UI was removed in #1024 (server API kept). Briefing tabs Advisory · Discussion · Cross-Section · Map (#310), plus a flight-day Observed tab appended at the right (#661: live changes, radar/lightning, experimental radar cells, METAR/TAF, SIGMET; opens there once in the live window); also live tracking, flight sharing, post-flight debrief, forecast map + historical map, offline auto-download + eviction, APNs push, App Intents, What's New.
Key exports: `AppState`, `BriefingViewModel`, `BriefingTab`, `ObservedTabView`, `RouteCellsModel`, `CellsOverlay`, `CachingBriefingRepository`, `CrossSectionRenderer`, `HelpCatalogStore`, `WhatsNewStore`
→ Full doc: ios-app-overview.md

### ios-app-architecture
Tech stack (SwiftUI, no SwiftData, MapKit, iOS 26.2+), MVVM + Repository pattern, layer responsibilities, Google OAuth + Apple Sign In via FlyFunCommon, library reuse (FlyFunCommon, RZFlight, RZUtils, RZSkewT).
→ Full doc: ios-app-architecture.md

### ios-app-data-models
No SwiftData. Three plain-struct tiers under `Models/`: Codable API structs, `Viz*` domain structs (`VizData.swift`) for rendering, and the `Assessment` enum. Persistence is JSON-on-disk (`BriefingCacheStore` pack cache, help-catalog and what's-new stores) plus UserDefaults. No observation model (the PIREP structs went with the client UI in #1024).
Key exports: `FlightResponse`, `PackMetaResponse`, `RouteAnalysesResponse`, `AdvisoriesResponse`, `SnapshotResponse`, `VizRouteData`, `VizPoint`, `Assessment`, `BriefingCacheStore`
→ Full doc: ios-app-data-models.md

### ios-app-server-api
Server API contract for the iOS app: auth (Google `?platform=ios` + native Apple), flights CRUD and the PATCH-vs-move structural-edit rule, packs/snapshot/advisories/sounding-profile, queued vs streamed refresh, the gzipped offline `/bundle`, and PIREPs (`/api/pireps`, server kept, no client since #1024) with their row model and lat/lon-box spatial queries.
Key exports: `/api/flights/{id}/move`, `/api/flights/{id}/packs/{ts}/bundle`, `/api/flights/{id}/packs/refresh`, `/api/refresh/active`, `/api/pireps`, `PirepRow`, `list_pireps`
→ Full doc: ios-app-server-api.md

### ios-app-features
End-state feature set + vision, largely NOT as-built — read the status banner first. Briefing sync (offline payload + on-demand artifacts), PIREP filing modes, voice PIREP via Siri, passive collection, observation timeline, community feed, live sharing, post-flight verification. Shipped: pack download, refresh push, Start Flight tracking; PIREPs dropped (briefing-anchored filing shipped, removed in #1024); unbuilt: prompting engine, standalone/community PIREP UI, voice, WebSocket. Authoritative status: ios-app-overview.md
→ Full doc: ios-app-features.md

### briefing-charts-ios
Surface charts (DWD / Met Office / TEMSI) + GRAMET on the iOS Discussion tab (#799): server-built `charts` manifest on pack meta (web gating, versioned immutable cache keys, `available`/`prefetch` flags), downscaled DWD analysis (`?w=1600`), GRAMET PDF + cached `gramet.png`, the iOS shared chart cache (`charts/<cacheKey>.<ext>`, mark-and-sweep + 50 MB LRU cap), offline prefetch subset, Canvas route overlay and zoom viewer.
Key exports: `build_pack_charts_manifest`, `PackChartsManifest`, `resolve_small_analysis_path`, `SurfaceChartsView`, `GrametSectionView`, `ChartRouteOverlay`, `ZoomableScrollView`, `BriefingCacheStore.sweepCharts`, `CachingBriefingRepository.prefetchOptionalArtifacts`
→ Full doc: briefing-charts-ios.md

### ios-app-ui
Cockpit UI design principles (one-handed, large tap targets, high-contrast, non-blocking) and screen layouts. As-built: the tabbed briefing viewer (the manual PIREP sheet that shipped was removed in #1024). The in-flight mode/map and report-card variants are original Phase-3 vision, NOT yet built.
→ Full doc: ios-app-ui.md

### ios-app-sync-prompting
Sync engine + forecast-driven prompting engine — Phase 3a/3b. Built: route-position projection via `FlightTrackingService` (the PIREP offline queue was removed in #1024). Still spec-only: the offline observation queue, WebSocket real-time, forecast look-ahead, 7 trigger types, priority queue, cross-section forecast lookup.
Key exports: `NetworkMonitor`, `FlightTrackingService`, `ProjectedPosition`
→ Full doc: ios-app-sync-prompting.md

### ios-app-roadmap
3-phase roadmap: Phase 1 (online viewer — done), Phase 2 (offline caching + APNs refresh push — done; `/companion` payload and offline map tiles never built), Phase 3 (PIREPs, dropped: the 3a filing + offline queue that shipped was removed in #1024; 3b prompting and 3c live sharing never built). Records which planned designs the shipped code diverged from, plus decisions made and open questions.
→ Full doc: ios-app-roadmap.md

### ios-app-intents [phase-1 shipped]
App Intents / Siri / Apple Intelligence surface for the iOS app — the on-device sibling of the MCP tool catalog. Phase 1 (current iOS 26, shipped in #364): `FlightEntity`/`AirportEntity`, open/refresh/check intents, `AppShortcutsProvider` phrases, `EntityStringQuery` resolver for "the flight tomorrow to Fairoaks", Spotlight indexing. Phase 2 (WWDC26/iOS 27, not yet built): View Annotations ("explain this", "show the cross-section"). No SiriKit to migrate. MCP⇆intent parity table.
Key exports: `FlightEntity`, `AirportEntity`, `OpenFlightListIntent`, `OpenBriefingIntent`, `CheckBriefingIntent`, `FlightsOverviewIntent`, `RefreshBriefingIntent`, `AirportWeatherIntent`, `FlyFunShortcuts`, `FlightResolver`, `IntentDialogs`, `PendingNavigation`
→ Full doc: ios-app-intents.md

### ios-app-briefing-notifications [implemented]
APNs + FCM push when a briefing finishes refreshing — closes the loop for the Siri refresh intent and Android background refreshes. **Server half implemented (#366, Android FCM in migration `110`):** `notify/push.py` (`ApnsPushSender` over httpx HTTP/2 + PyJWT, and `FcmPushSender` over Firebase Cloud Messaging HTTP v1, routed by `DeviceTokenRow.platform`), `notify/dispatch.py` (single notify gate emitted once from `api/packs.py::_notify_refresh_complete`, called after each refresh path commits its pack, covering auto/in-app/Siri/MCP; email moved here from the scheduler), `notify/badge.py` + `api/notifications.py` (server-derived cross-surface badge, `flight_briefing_seen` table, `/flights/badge` + `/flights/{id}/seen`), `api/devices.py` (register/unregister with `platform="ios"|"android"`). Channel + scope + change-only prefs in `app_prefs_json`; per-flight `notify_override`; migrations `075` and `110`. **iOS client (on #364's app-shell):** `Services/PushNotifications.swift` (`AppDelegate` + `UNUserNotificationCenterDelegate` — token upload, foreground suppression, silent badge-sync, tap→`PendingNavigation` deep-link), `AppState` push/badge/mark-seen methods, Settings push toggle, `aps-environment` entitlement + `remote-notification` background mode. **Android client:** `service/PushNotificationManager.kt` (`POST_NOTIFICATIONS` permission, `POST /api/devices` with `platform="android"`, foreground suppression, `PendingNavigation` routing). **Prefs UI + semantics (#371):** full Account › Notifications on web + iOS (Briefing-updates 3-stop folding scope+change-only, Email toggle, device-conditional Push) and a per-flight Default/Always/Mute bell; a clean WHEN/HOW split — one channel-agnostic decision (`notify_qualifies` AND not `present`) then pure-preference delivery per channel — with **presence** ("was the user watching this refresh finish?") recorded server-side in the refresh registry (`touch_watch`/`is_watched`, from SSE keepalive or `/packs/refresh/status` poll, same signal web+iOS, robust to navigate-away-and-back; `/refresh/active` list poll excluded); `?source=` is usage-attribution only; last-device decay fail-safe (`apply_last_device_decay`) + `notify_decay_notice`/`push_device_count` in the prefs response; retired the per-refresh "Email me when done" (`force_email`/`?notify_email=` gone).
Key exports: `send_briefing_push`, `send_silent_badge_push`, `ApnsPushSender`, `FcmPushSender`, `notify_briefing_refresh` (takes `present`), `notify_flight_day` + `send_flight_day_email` / `send_flight_day_push` (T-2h flight-day brief, #753), `notify_qualifies`, `_RefreshRegistry.touch_watch`/`is_watched`, `apply_last_device_decay`, `compute_badge_count`, `mark_flight_seen`; iOS `PushSupport`, `AppDelegate`, `AppState.uploadDeviceToken/reconcileBadge/markBriefingSeen`; Android `PushNotificationManager`
→ Full doc: ios-app-briefing-notifications.md

### rzskewt
Swift package for Skew-T log-P diagrams. Extracted to own repo: `github.com/roznet/rztskew`. Full atmospheric thermodynamics, Canvas rendering, 47 unit tests. Design docs live in that repo's `designs/` directory.
Key exports: `SkewTView`, `SkewTRenderer`, `SoundingProfile`, `Thermodynamics`

## Android app

### android-app-overview
Native Android phone/tablet/foldable companion app (`app/android/`, Kotlin 2.0 + Jetpack Compose Material 3, minSdk 31 / targetSdk 36; 1.0 live on Google Play since 2026-11-12) — start here, links to [android-app-architecture.md](./android-app-architecture.md). Multi-module Gradle project (`:app`, `:flyfun-common`, `:rzflight`, `:rzskewt`) with full feature parity across all 5 briefing tabs (Advisory · Discussion · Cross-Section · Map · flight-day Observed), custom Compose `Canvas` engines (`CrossSectionCanvas`, `RouteGraphCanvas`, `SkewTCanvas`, `SlippyMapCanvas`, `RouteRibbonCanvas`, `RunwayWindDialView`), offline `/bundle` + 50 MB chart cache (`BriefingCacheStore`), in-flight GPS Foreground Service (`FlightTrackingService`), FCM push (`FcmPushSender` + `PushNotificationManager`), trips, aircraft CRUD, and `FLYFUN_MOCK=1` offline fixture mode.
Key exports: `AppStateViewModel`, `BriefingViewModel`, `CrossSectionViewModel`, `BriefingCacheStore`, `CachingBriefingRepository`, `CrossSectionCanvas`, `RouteGraphCanvas`, `SkewTCanvas`, `SlippyMapCanvas`, `ObservedTabScreen`, `FlightTrackingService`, `PushNotificationManager`, `FcmPushSender`
→ Full doc: android-app-overview.md

### android-play-release
Google Play release path for `aero.flyfun.weather`, ported from flyfun-forms: `play.py` from the `quickutils` repo (Play Developer API v3 — upload/promote/rollout/listing/testers inside a Play edit, `--dry-run` validates then discards, production needs `--yes-production`) and `/release-android` (the `/release-ios` counterpart). Upload key + passwords outside the repo in `~/.googleplaystore/`, `bundleRelease` signs via a gitignored `keystore.properties` symlink; first bundle goes through the API too. Owner checklist (create app, grant service account, 12×14-day closed test, App content forms; all done, 1.0 in production 2026-11-12), drafted Data safety answers, the `assetlinks.json` step, and Play-only release notes (no web What's New entry since 2026-11-15; the `android_release` category stays).
Key exports: `release.toml`, `.claude/skills/release-android/SKILL.md`
→ Full doc: android-play-release.md

### flight-captures
Screenshots of any flight on iOS, Android and web for docs, talks and videos: one script per platform (`scripts/capture/{ios,android,web}.py --flight ID`) drives the real app against `/devserver --https`, signed in as the dev user with a short-lived token, and writes the same numbered screens (flights, briefing, advisories, discussion, cross-section, skewt, map, observed) to `build/captures/<flight>/<platform>/…` with a manifest. Prerequisites (devserver, `import_flight.py`), per-platform mechanics, real-data caveat. Store screenshot sets are separate (fixture-based).
Key exports: `scripts/capture/common.py` (`SCREENS`, `preflight`, `mint_token`, `write_manifest`), iOS `FlightCaptureUITests`, Android `FlightCaptureJourney`, `web/scripts/capture-flight.mjs`
→ Full doc: flight-captures.md

### first-run-setup
Once-per-account welcome wizard on web, iOS and Android (#900): welcome → default profile → aircraft (POST over the placeholder, FIKI pre-ticked from the profile) + usual mission → `setup-complete`. Shown while `/auth/me` `setup_completed` is false; Skip also completes. Mobile differences from the web, and the `FLYFUN_MOCK_SETUP=1` journeys.
Key exports: web `showWelcomeWizard`; iOS `SetupWizardView`, `SetupWizardModel`, `SetupRepository`, `AppState.checkSetupNeeded`; Android `SetupWizardScreen`, `SetupWizardViewModel`, `SetupRepository`, `AppStateViewModel.checkSetupNeeded`
→ Full doc: first-run-setup.md

## Verification, evaluation & pilot feedback

### metar-taf-accuracy [project]
Dual-track METAR/TAF verification: flight-based collection (10-min poll during active flights) + standalone pan-European monitoring (~620 airports) via three decoupled loops (METAR ingest, forecast+sounding fetch, scoring). Observations carry cloud layers, lowest base and CB/TCU derived from `metar_raw` (#793); the offline `verify convective-score` scores forecast convective risk against the observed radar/lightning archive, and the doc records what counts as observed convection (VCTS included). Daily/monthly rollups, dashboard cache with staleness tracking, graceful degradation. Storage is tiered (#522): raw rows in MySQL for a 90-day online window, aggregates forever in rollup tables, row-level history forever as Parquet under `DATA_DIR/archive/` — Phases 0–3 live in production, Phase 4 behind an env gate; rollout runbook and record in `plans/verification-data-tiering.md`.
Key exports: `collect_and_store`, `run_standalone_cycle`, `score_completed_flights`, `backfill_scores`, `metar_cloud_fields`, `backfill_cloud_layers`, `score_convective`, `get_digest_data`, `send_verification_digest`, `rollup_day`, `run_monthly_rollup`, `run_archive`, `verify_archives`, `run_observed_archive`, `prune_raw_observations`, `backfill_visibility_methods`, `visibility_report`, `promotion_verdict`, `rebuild_all`, `is_stale`, `VerificationDigestData`, `VerificationObservation`
→ Full doc: metar-taf-accuracy.md
→ Rollout plan: plans/verification-data-tiering.md

### eval-digest-workbench [project]
Dev-only golden-labelling workbench for the LLM digest eval (#254): renders the standard briefing view for a curated corpus of pulled prod packs, with an in-view panel to record golden GREEN/AMBER/RED labels per guidance. File-based corpus in a separate eval-set repo (staging scratch + committed corpus), served through existing endpoints via a "virtual-flight" resolver (`eval-<corpus_id>` ids), runtime-gated by `WEATHERBRIEF_EVAL_WORKBENCH` + admin (never in prod). The labelled corpus is now the eval set `run_digest_eval.py` scores against.
Key exports: `eval_workbench_enabled`, `resolve_eval_flight`, `CorpusMeta`, `CorpusLabel`, `CorpusPack`, `promote`, `coverage_report`, `select_candidates`, `ingest_pack`, `rerun_diff`
→ Full doc: eval-digest-workbench.md

### debrief
Pilot post-flight judgement (flown/cancelled/monitoring) on past flights — Phase 1 of #92. Sidecar `flight_debriefs` table with a shared 8-tag taxonomy served to clients via `/api/help/catalog`, hybrid chips+text entry (web) and a form on iOS, per-user summary stats, three-section flight list (future/recent/past). Debriefed flights' packs are exempt from T2 retention so calibration can re-analyse against ERA5 later.
Key exports: `FlightDebrief`, `Decision`, `ConditionTag`, `OutcomeValue`, `build_taxonomy_catalog`, `compute_stats`, `upsert_debrief`, `list_debriefed_flight_ids`
→ Full doc: debrief.md

### debrief-recap
Debrief slice A1, server (#711), and A2, web (#769): per-tick display snapshots of the live layer (`live_snapshots.jsonl.gz`, ~4-6 KB a tick plus the radar heights line (#1135, up to 1 MB of file), highlight merged on read), single-tick replay in the `/live` shape (`GET /flights/{id}/live/ticks`, `/live/at?tick=`, METAR/TAF rows rebuilt from history reports), and the observed recap computed on request (`/recap[?pack=]`): per ribbon segment the snapshot whose radar frame time is nearest the aircraft's time (`FlightProgress` only, `planned` for a cancelled flight), alert markers from history events, and a per-pack forecast lane (`forecast_lane.json`). Agents get a compact `recap` in `get_briefing`. Live retention split: `live.json` + highlight log at T1, history + snapshots 90 days, forever for kept (debriefed) flights. Web (slice A2, #769): the "Along the route" section opens on the recap after the live window (recap ribbon + seen-at / forecast / alert lanes, a worst-of route-weather forecast row picked from the sidebar pack list), recorded tick chips from the window on, single-tick replay that re-renders the whole Observed group from `/live/at` under a sticky "Viewing HH:MMZ · Back to live / recap" bar while polling continues underneath, and a distance × time grid prototype (`helpers/debrief-replay.ts`, `visualization/observed/recap-view.ts`). Typed `LiveTicksResponse` / `RecapResponse`.
Key exports: `append_snapshot`, `load_snapshots`, `observations_as_of`, `tick_view`, `find_tick`, `build_recap`, `recap_for_flight`, `recap_summary`, `forecast_lane_summary`, `write_forecast_lane`, `kept_flight_ids`, `LiveTickResponse`
→ Full doc: debrief-recap.md

### debrief-report
Post-flight debrief report (#1023): server-built headline judging radar-visible weather only, detail lines (METAR next to TAF, forecast at your level, radar, alerts), airports at actual times, and 1-3 one-tap questions on icing / cloud / turbulence / unseen showers at the flown level. Answers in `flight_debrief_answers` (question as asked + per-model forecast), folded into `flight_debriefs` (`form` questions | legacy) via a fixed mapping onto ICE / IMC / TURB. Report row built once at window close by the verification-cycle job, `debrief_ready` / `questions_open` flags on `/api/flights`, push behind `WB_DEBRIEF_PUSH` (shadow by default), `debrief` block in `get_briefing`. Verification records (#792): at window close the same report becomes `flight_forecast_records` rows (convection per 10 NM bin × model + `any`, airports vs the TAF; cancelled and no-Start flights tagged; kept forever, raw values for re-scoring), read with `verify debrief-score` together with the pilots' answers.
Key exports: `build_report`, `report_for_flight`, `report_and_lane`, `outcomes_from_answers`, `push_text`, `save_answers`, `run_debrief_close`, `debrief_summary`, `records_from_report`, `write_records`, `score`
→ Full doc: debrief-report.md

### past-flights
Past-flights finder, server side (#1031): the durable `flight_facts` record per flight (route ends and line, forecast hazard tags from the last briefing before departure, reported tags, debrief outcome) that outlives T2 retention, its write paths (pack finalize, debrief saves, window-close freeze, retention guard before T2, one-off backfill) and `GET /api/flights/archive` (owned Past flights filtered by route / tags / outcome / aircraft / date as a list, calendar or map, with server-side facet counts).
Key exports: `update_flight_facts`, `update_flight_outcome`, `ARCHIVE_TAG_MAP`, `ARCHIVE_TAGS`, `forecast_tags_from_manifest`, `build_archive`, `FlightFactsRow`, `flight_facts_backfill.backfill`
→ Full doc: past-flights.md

### flight-trips
Grouping flights into a **trip** — a conjunctive feasibility chain whose viability is the AND of its *remaining* legs, with a shrinking scope as legs are flown. Pure `TripSummary` (binding leg, chain status, decision ripeness) computed per read and never persisted; two aggregations kept strictly apart so a beyond-horizon `outlook` is never folded into a traffic light. Serial one-leg-at-a-time server-driven refresh (a fan-out fails outright against `MAX_PER_USER=1` and a 2-worker executor — `"trip"` must never join `UNCAPPED_TRIGGERS`); trip auto-refresh via `_find_due_flights` trip-mates; one coalesced notification per chain; Haiku trip paragraph gated by inherited `llm_digest_enabled` with a binding-leg guardrail. Move inherits membership, Duplicate does not. The trip view never prints a verdict for the trip. Sharing reuses the per-leg `flights.private` switch rather than adding a trip-level one and is **all-or-nothing** — a trip opens for a non-owner only when every leg is public, because a chain summarised over a visible subset would name the wrong binding leg; reads are viewer-aware, every mutation (refresh above all, billed to the owner and admitted against their queue) stays owner-only, `/t/{code}` mirrors `/s/{code}`, and following a shared trip is a loop over `subscribe_flight` with no trip-subscription row.
Key exports: `summarize_trip`, `TripSummary`, `TripLegInput`, `FlightTripRow`, `trip_members`, `prune_empty_trips`, `trip_refresh.start`, `open_scheduler_run`, `ensure_trip_ai_summary`, `check_guardrail`, `bulk_trip_refs`, `shareable_trip_ids`, `load_trip_row_for_viewer`, `shared_trip_refs`
→ Full doc: flight-trips.md
→ iOS port plan: plans/ios-trips.md

### pireps
Crowdsourced pilot weather reports for European airspace, server side (as-built M0/M1; the client UI was removed in #1024 and the feature dropped, server kept): flat `PirepRow` with client UUIDs for idempotent offline submit, optional flight/aircraft links, submit/batch/query API, per-user view/publish flags in `app_prefs_json` (both default-off during beta), burst + daily rate limits where the batch route charges per item, server-enforced European-bounds gate, and anonymise-on-account-deletion. PIREP-linked packs are exempt from *all* retention tiers so the forecast the pilot saw survives with the report.
Key exports: `PirepRow`, `validate_european_bounds`, `create_pirep`, `list_pireps`, `can_view_pireps`, `can_publish_pireps`, `api/pireps.py` router
→ Full doc: pireps.md

## Connectors (agent integrations)

### chatgpt-connector [project]
Native ChatGPT support (Custom GPT + OpenAPI Action) as the sibling of the Claude MCP connector: two thin front-doors over one core. Shared response shaping + meteorological guardrails in `connectors/views.py`; the ChatGPT REST router (`api/agent.py`, mounted `/agent/v1`) reuses upstream logic in-process (read endpoints via the same helpers, write endpoints by calling the existing route handlers directly). Isolated OpenAPI at `/agent/v1/openapi.json`; OAuth reuses the `mcp` scope with a pre-provisioned (DCR-registered) confidential client. No CORS change (server-to-server).
Key exports: `summarize_advisories`, `summarize_altitude_table`, `advisory_detail`, `convective_detail`, `summarize_alternates`, `alternates_hook`, `briefing_freshness_status`, `agent.router`
→ Full doc: chatgpt-connector.md

### area-outlook [project]
Indicative "is a flight worth briefing?" outlook for agents (#836): MCP `area_outlook` / ChatGPT `getAreaOutlook` grade monitored airports around a base (radius, N/E/S/W sectors) or along a route corridor over several days as PROMISING / MARGINAL / UNLIKELY, NIGHT for VFR after dark (guidance, never a go/no-go verdict; VFR or IFR presets, overridable; wind lines from the Airport Wind advisory), from the forecast map's own consensus blocks. Returns best slots, per-day trend, sector/corridor summaries and same-day out-and-back pairs in ~3k tokens. Terminal-only: IFR shows the lowest freezing level for information, icing not graded. Points to `create_flight` for the chosen slot.
Key exports: `build_area_outlook`, `compute_outlook`, `grade_airport`, `project_slot`, `corridor_point`, `select_radius`, `select_corridor`, `minima_for`, `map_url`, `load_forecast_slots` (bounded multi-slot loader: absolute-time cache match, ≤1 live query, projected LRU), `load_forecast_slot`, `forecast_hour_for`, `day_coverage_note`
→ Full doc: area-outlook.md

## Infrastructure & operations

### stage-labels [project]
GitHub stage labels for the owner's in-flight view: each label is a queue named after the owner's next action and sits where they look for that stage (issue: `to-plan` / `to-start` / `implementing`; PR: `working` / `to-review` / `to-land`; flags `mac` / `question` / `blocked`). All transitions are mechanical (Action on issue/PR events, the review workflow flips `to-review`) or made by the skill at that step (`to-land`, `question`, born-staged follow-up issues). `sync` reconciles from state, `status` prints the view plus inconsistencies.
Key exports: `scripts/ops/stage_labels.py` (`event`, `sync`, `status`, `issue`, `pr`, `flag`), `.github/workflows/stage-labels.yml`
→ Full doc: stage-labels.md

### cloud-handoff [project]
How cloud agents and Mac agents pass work to each other on issues and PRs: who does what, the `## Handoff →`, `## Landed`, `## Deployed` comments and their exact format, approval in chat only, how to see what is live.
→ Full doc: cloud-handoff.md

### migrations
Alembic migration rules for the SQLite-dev / MySQL-prod split: `batch_alter_table` for every ALTER (SQLite has no native ALTER), named constraints so downgrades work, `existing_type` on MySQL column renames, dialect branching via `op.get_bind().dialect.name`, canonical patterns (004 create-table+FK, 014/015 dialect-specific), and a pre-merge checklist. Datetime column *type* choice lives in time-alignment-audit.md.
→ Full doc: migrations.md

### grib-decode-dispatcher [project]
Priority-aware, fault-tolerant admission layer in front of the GRIB decode process pool. `DecodePriority` (INTERACTIVE/SCHEDULED/BACKGROUND) propagated via a ContextVar orders jobs and bounds in-flight to worker count; on a pool fault it keeps completed work, reschedules interrupted jobs, and dead-letters poison jobs. Idempotency-only invariant. Bypass via `GRIB_DECODE_WORKERS=0` or `GRIB_DECODE_PRIORITY_ENABLED=0`.
Key exports: `DecodePriority`, `PriorityDecodeDispatcher`, `set_decode_priority`, `enrich_forecasts(priority=...)`, `_dispatch_decode`, `_dispatch_decode_parallel`, `decode_pool_enabled`, `shutdown_decode_pool`, `decode_dead_letter_counts`
→ Full doc: grib-decode-dispatcher.md

### refresh-durability
Durable briefing-refresh tracking (`briefing_refresh_jobs`, migration 082) as a best-effort write-through mirror of the in-memory `_RefreshRegistry`, plus a one-shot boot-time pass that abandons or resumes refreshes interrupted by a container restart (OOM/deploy/crash). Single uvicorn worker ⇒ any non-terminal row at boot is an orphan; `WB_REFRESH_MAX_ATTEMPTS` (default 2) caps retries; `/refresh/status` falls back to the row so a reload reports "interrupted"/"gave up" instead of nothing. A refresh whose flight is moved/deleted mid-run stops at stage gates and closes `abandoned`, removing its pack dir (`tasks/refresh_flight_gone.py`).
Key exports: `BriefingRefreshJobRow`, `record_queued`, `record_running`, `record_heartbeat`, `record_finished`, `list_orphans`, `latest_job_for_flight`, `_RefreshRegistry(durable=True)`, `mark_outcome`, `note_pack_path`, `decide_resume`, `run_refresh_resume`, `resume_max_attempts`, `FlightGoneError`, `check_flight_at_stage`, `discard_refresh_for_gone_flight`
→ Full doc: refresh-durability.md

### multi-user-deployment
Deployment architecture for weather.flyfun.aero: Docker on DigitalOcean, auth via flyfun-common (OAuth, JWT, cross-subdomain SSO, signed-in-session-only routes: admin, token creation, export; API token expiry and revocation; consent-page trusted hosts; report-only Origin check), MySQL/SQLite DB schema, rate limiting, per-user limits (flights, trips, profiles, devices, refresh runs; `api/limits.py`) and the service-wide daily LLM budget, encrypted credentials, account deletion + GDPR data export, admin hub, Resend email, deploy commands, env vars.
→ Full doc: multi-user-deployment.md

### cost-attribution
Per-briefing cost computation in USD (LLM tokens incl. prompt-cache tiers + infrastructure + storage + margin), program-wide cost report, shared cross-app cost_ledger via flyfun-common, versioned admin rate card, public transparency endpoint, and the Stripe donation + impact-framing layer. No credits abstraction — all values in positive USD. Includes the true-cost basis (`usage_footprint` — the ledger over-recovers, so it is recomputed, never de-margined) and the web-only donate nudge on the briefing page (gate + lifecycle in `donate_nudge.py`; the *when do we ask* reasoning is in `plans/donate-nudge.md`). Also the node usage upload (#922): dev laptops and the compute node push their `api_usage_log` / `cost_ledger` rows to prod (`node_usage push`, `usage:ingest` token), landing as `origin` / `category="node"` — in the program total, never in per-briefing figures.
Key exports: `compute_cost`, `compute_call_cost`, `compute_program_cost`, `node_usage.push`, `node_usage.ingest`, `node_usage.record_eval_cost`, `CostBreakdown`, `CostConfig`, `charge_briefing`, `get_active_cost_config`, `build_program_report`, `economics_from_report`, `personal_impact`, `usage_footprint`, `donate_nudge.decide`
→ Full doc: cost-attribution-design.md
