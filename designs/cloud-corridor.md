# Corridor cloud and icing on the cross-section (#1131, #1137, #1138)

**Status:** cloud built 2026-12-22, icing built 2026-12-25 (server, web, iOS,
Android). Display only, except for profiles that turn on corridor grading
(#1138, built 2026-12-29, see "Corridor grading" below). The view is a
per-device choice, not a profile setting (considered in #1137 and dropped: no
other cross-section display choice is in the profile).

The cross-section can show, instead of the NWP cloud on the route line, the
most cloud in a line across the track (15 km each side, 30 km in all). Three
views from the same stored values: **Route only** (default, as before),
**30 km: worst case** (Max) and **30 km: graded** (Max with each layer faded by
how much of the corridor is cloudy). Origin: DWD practice, see
[future/cloud-interpretation-research.md](./future/cloud-interpretation-research.md) idea 1.

## Pipeline

1. **Geometry** (`analysis/cloud_corridor.py:corridor_geometry`). At each route
   point (every 10 NM) a line perpendicular to the track (`compute_route_tracks`),
   15 samples evenly spaced from -15 to +15 km (2.14 km apart, the ICON-D2
   spacing). An odd count, so the route point itself is a sample: the corridor
   maximum can never be below the route's own cover.
2. **Sampling during the decode** (opt-in). `run_fetch` wraps
   `enrich_forecasts` in `collecting(geometry)` only when it writes a pack;
   a ContextVar carries the collector. `fetch/grib/__init__.py:_corridor_for`
   switches the decode jobs to the corridor variants when a collector is
   active and its point count matches:
   - ICON-EU / ICON-D2: `decode_icon_chunked_corridor`. `P`, `CLC`, `T`, `QV`,
     `QC`, `QI` and `W` are read at the extra samples, from fields already
     unpacked for the route, through the same log-p interpolation and bounds
     as the route column (`decode.py:_icon_corridor_fields`).
   - ECMWF: `decode_ecmwf_pressure_corridor`, one read of the a2 file with the
     samples appended to the route points; their cover, T, RH, cloud water,
     ice and omega are kept, converted with the route's formulas
     (`_convert_raw_sample_arrays`, vectorised `_convert_raw_sounding`).
   The route part of both is identical to the plain decode (tests pin it).
   Cost: the extra points go through the full per-point interpolation of
   that read (all ECMWF a2 variables, ICON P and CLC), about 16x the points;
   unpacking still dominates (real ECMWF a2 file, 45 points: 133 to
   151 ms).
3. **Reduction in the worker** (`reduce_corridor`). Per point, level and hour:
   max cover, share of samples >= FEW (12.5 %), share >= BKN (50 %), share
   >= OVC (87.5 %, #1137), as uint8, 255 = unknown. A level is unknown when fewer than half its samples decoded
   (off the grid, below model ground): missing is unknown, never clear.
4. **Storage**: `cloud_corridor.npz` in the pack, one array set per model slot
   (`ecmwf`, `icon` with the variant that filled it), width and offsets in
   `meta`. Format version 2 (#1137) adds `<slot>__ovc`; version 3 adds the
   icing samples (`<slot>__s_levels/cover/t/rh/clw/ice/omega`, see "Corridor
   icing"); version 4 (#1138) adds `<slot>__s_sampled` (hour x point, 1 where
   the icing window kept the samples), so a clear corridor reads as clear,
   not unsampled. `load_corridor` still reads versions 1 to 3 (OVC share
   unknown on 1, no icing on 1 and 2, sampled inferred from the samples on 3),
   and rejects any other version. The version read is served as `cloud_corridor.version`.
   ICON-D2 falling back to ICON-EU resets the slot (never half-D2).
   Not written for snapshots or anything without a pack. It is deleted with its
   pack; nothing else keeps it. A collecting fetch
   first deletes any earlier sidecar in the pack (no old-run corridor against
   new soundings); a geometry failure only skips the corridor
   (`tasks/fetch.py:_corridor_context`).
5. **Layers at analysis time** (`point_corridor_layers`, called from
   `analyze_all_route_points`). The route sounding gives the heights; each
   level's cover becomes `max(corridor max, route cover)` (the route's own cover where the corridor level is unknown); the usual
   `build_nwp_cloud_layers_from_fraction` builds layers, extended where they
   would leave part of a route layer out (`_cover_route_layers`); each layer carries
   the mean FEW, BKN and OVC shares of the stored levels inside it
   (`ovc_share_pct` None on a version 1 file) and a `shade`
   (0.25 + 0.75 x share). Stored hour nearest the analysis time, used only
   within 90 min. Output: `RoutePointAnalysis.corridor_cloud_layers[model]`
   and `RouteAnalysesManifest.cloud_corridor` (width, spacing, models).
   Because this runs at analysis, re-analysing an old pack rebuilds them.

## Corridor icing (#1137)

Same 15 samples, same picker. Ogimet-NWP and SFIP only: Ogimet-DD, IENG and
SLD keep drawing the route and the row says so.

1. **What is stored** (`pack_samples`, format v3, v4 adds the sampled mask). Per slot, hour, point,
   sample and level: cover, T, RH, cloud water, ice and omega, kept only where
   icing is possible (cover known and cloudy, cover >= 1 % or condensate > 0,
   T >= -40 C, RH known); everything else is the missing marker. Only hours
   within 3 h (`SAMPLE_HOUR_WINDOW_S`; 2 h before #1138, widened for the time
   scan's ±3 h) of the point's linear-time pass
   (`tasks/fetch.py:_corridor_point_times`; every hour when the flight has no
   duration); cloud stats keep every hour.
   uint8 cover/RH, float16 the rest. An 816 NM briefing with ECMWF and ICON
   was 598 KB at 2 h, so about 880 KB estimated at 3 h (budget 1 MB).
2. **Per sample at analysis** (`corridor_icing.py:point_corridor_icing`,
   called from `analyze_all_route_points`). The middle sample is the route
   point: its zones are the route's own, not recomputed. Each off-route sample
   becomes a column: the route sounding with the sample's values swapped in at
   the stored levels (unknown levels keep the route value and count as
   unknown), then the route's own chain (`prepare_profile`, derived, LWC,
   cloud layers, `assess_sfip_zones`, `assess_icing_zones_ogimet_nwp`) with
   the **route's CAPE** and the same severity-enhance setting. Skipped (no
   icing) when no stored level is between -30 and +1 C with condensate.
3. **Reduction** (`build_corridor_icing`). Per level: the worst risk of any
   sample, and the shares at light+ and moderate+ over known samples (a level
   needs 8 of 15 known, else unknown). Bands are runs of levels at light or
   worse, the band takes its worst risk, shares are the max over its levels.
   Never combines maxima across samples: a band's risk is one sample's risk at
   one level. Route icing is never dropped: a route zone always appears.
4. **Shade** (`graded_icing_shade`): `floor + (1 - floor) * share`, floor
   0.25 for light, 0.6 for moderate and severe (share = moderate+ share), 1.0
   when the share is unknown. Stored on each band; Max draws at full strength.
5. **Output**: `RoutePointAnalysis.corridor_icing[model] = {ogimet_nwp, sfip}`
   (bands with base/top ft and hPa, risk, type, mean T, shares, shade);
   `cloud_corridor.icing_models` in the manifest.

Cost: all off-route samples of a point and model are analysed together
(`samples_icing`), because MetPy's cost is mostly per call: RH and wet bulb go
through it once for all of them (`thermodynamics.enrich_icing_levels_batch`),
and theta-e and w in ft/min, which neither method reads, are not computed.
Before that (one call per sample, 2026-12-25 to the change) it was most of a
briefing's analysis: prod `analyze` median 1.4 s to 7.1 s, max 31 s. On the
Mac, real refreshes with ECMWF + ICON, before and after: LESA to EDFC (84
points, 1,506 samples run) 3.4 s to 0.85 s; Warsaw to Skopje (65 points,
widespread icing) 1.9 s to 0.44 s. Sidecars: 299 KB for Warsaw to Skopje,
149 to 256 KB near icing-free, 612 KB for LESA to EDFC.

## Corridor grading (#1138)

Opt-in per profile (`corridor_grading`, off in code defaults and every
template). Rules and reasons: meteorology-decisions §112.

1. **At analysis, for every briefing** (whatever the profile, so a flight
   moved to another profile is re-graded right from its pack):
   `point_corridor_graded_cloud` stores `RoutePointAnalysis.corridor_cloud_graded[model]`
   (layers + ceiling) only where half the corridor raises a level to BKN/OVC,
   built on the same above-ground levels and ceiling rule as the route's NWP
   layers; `build_corridor_icing_graded` stores `CorridorIcing.graded_ogimet_nwp`
   / `graded_sfip` (bands only where the corridor's half-the-samples risk is
   above the route's) and `CorridorIcing.graded` (the point was sampled at
   that hour).
2. **At grading** (`tasks/advise._resolve_analyses(..., corridor_grading=True)`
   → `_apply_corridor`), points 5 NM or more from both ends: the sounding's
   `cloud_layers` and ceiling become the graded ones when it grades on NWP
   cloud and the model has corridor cloud there; the graded icing bands are
   added to `icing_zones` for Ogimet-NWP and SFIP. Markers
   `cloud_corridor_effective` / `icing_corridor_effective`;
   `models.analysis.route_cloud_layers()` gives the route's deck to readers that
   stay on the route (convective character, freezing precipitation).
3. **Wording** (`label_corridor_grading`): `ModelAdvisoryResult.graded_on` and
   " (within 15 km of track)" / " (on route)" on each model line of the cloud
   and icing cards, and on the headline for its representative model. Clients
   show the text as it comes. With the switch off (#1173) the same cards still
   get `graded_on = "route"`, with no words (texts and grades unchanged), so a
   client can tell a cloud or icing card from one that reads neither.
4. **Manifest**: `corridor_grading` and `corridor_points` (per model, points
   graded on the corridor for cloud and icing). The time scan and the
   multi-model confirm refuse a candidate whose counts drop below the planned
   time's (`corridor_coverage_drops`).
5. **Every path**: briefing, recalculate, settings preview (draft value in the
   body), alternate departure, altitude table, time scan and confirm read the
   profile (`api/packs._profile_corridor_grading`, `BriefingOptions.corridor_grading`);
   the eval re-run reads `resolved_settings.json`. `run_alt_from_pack` loads
   the corridor only for such a profile (its icing samples cost most of the
   analysis).
6. **Replay before offering it**: `scripts/corridor_grading_replay.py` grades
   each stored pack both ways. Needs `cross_section.json` + `forecasts.json`,
   which retention T1 strips 30 days after departure (packs from 26 Dec 2026,
   the first with corridor icing, last until about 25 Jan 2027).

## Clients

All three only swap layers and zones; nothing is computed on the phone.
Icing: in a 30 km view the Ogimet-NWP and SFIP zones are replaced by the
corridor bands (SFIP variant `corridor`, no mean index); Graded multiplies the
band alpha by its shade (matched bands keep the most visible shade). The
picker ("Cloud and icing at") also shows in the icing row; notes say when
Ogimet-DD/IENG stay on the route, when the briefing has no corridor icing,
and that compare shows the route only. Web tooltip and Android readout add the
corridor share.

- Web: `extractVizData(..., {cloudView})` replaces `point.nwpCloudLayers` with
  the corridor layers (Max: full strength; Graded: `corridorShade` multiplies
  the band alpha). Surface obscuration and NWP fallback keep reading the
  route. Picker `data-cloud-view` in the cloud family, shown only when the
  briefing has corridor data for the model and NWP cloud is on; choice saved
  in `vizSettings.cloudView`. Compare mode always uses the route. Tooltip adds
  "n% of corridor cloudy, n% BKN+".
- iOS: `CrossSectionViewModel.cloudView` (persisted, `crossSectionCloudView`),
  menu "Cloud and icing at" in `FamilyPills`; shade applied in natural and soft painters.
- Android: `CrossSectionViewModel.cloudView` (persisted since #1152 in
  SharedPreferences `cross_section_view`, key `crossSectionCloudView`, value
  `CloudView.id`; the screen passes a `CompareStore` to
  `attachCloudViewStore` from a `SideEffect`, which runs before the
  briefing-data `LaunchedEffect`, so the first draw uses it; an
  unknown id means Route only), chips in the CLOUDS row of `LayerBarView`;
  `Color.shaded` in `CrossSectionCanvas`.
- Android: a briefing without corridor data draws the route but
  keeps the saved pick for the next briefing.
- Phone inspector rows: corridor layers appear as "Corridor cloud" rows in
  every view (the inspector lists everything the point has).

### Focused card picks the view (#1173)

While an advisory highlight is on, the view drawn and shown in the picker
follows the card's `graded_on` for the model drawn: `corridor` → 30 km:
graded, `route` → Route only, absent (card reads neither, older briefing) →
the pilot's pick. Derived, never stored: `effective = card's view while
highlighted, else the saved pick`, and Route only without corridor data.
Restores, model switches and a stored highlight then need no extra code.

- The saved pick is never written by a focus. A pick made during the
  highlight wins (in-memory flag naming the card it was made under, cleared by
  the next focus) and is saved as usual; picking the saved value still counts.
- Web: `effectiveCloudView` / `advisoryCloudView` in
  `cross-section/advisory-highlights.ts`, used in `renderVisualization` for both
  the extract and the panel; flag `cloudViewManualFor` in the store (not in
  `vizSettings`, so not persisted).
- iOS: `CrossSectionViewModel.drawnCloudView` (read it for anything on
  screen; `cloudView` is the saved pick); `advisoryCloudViews` comes from the
  manifest through `CrossSectionView` like `gradedMethods`; every highlight
  change goes through `persistLayerConfig`, which re-extracts only when the
  drawn view moved.
- Android: `drawnCloudView` StateFlow feeds the chips and the compare note.
  Android never clears its highlight, so hiding it (the Highlight pill) counts
  as off for the view and showing it again follows the card.
- "30 km: graded" is the closest view, not an exact match: it fades by
  corridor share, while the grade counts a level from half the known samples.

## Choices

- **Display only** (meteorology-decisions §104) unless the profile grades on
  the corridor (§112): advisories, ceiling, icing, digest and soundings never
  read the corridor otherwise. It lives outside
  `SoundingAnalysis` so no advisory can pick it up by accident.
- **Line, not disc**, 30 km, per the issue. Width is a parameter saved with
  the data; the app offers only Route / 30 km.
- **Each model's own interpolation** at the samples (bilinear for ECMWF and
  ICON-EU): a single-cell peak on the 9 km ICON-EU grid is softened, as on the
  route.
- **Layers built on the route's heights**: the corridor's own column heights
  are not stored; at 15 km the height of a pressure level barely changes.
- **Only the active ICON variant and ECMWF** are stored (no ICON-EU when D2
  filled the slot), so a 10 KB sidecar and 86 KB of route-analyses JSON
  (18 KB gzipped) on a real 430 NM briefing with ECMWF and ICON-D2, under the
  issue's 125 KB estimate.

- **Icing per sample, then worst** (#1137): the risk is computed on each
  sample's own column, never from a column of per-level maxima (max cover
  with max cloud water from another sample would invent icing nobody meets).
- **Off-route samples get no band covers or DD diagnostics**: Ogimet-NWP's
  scaling uses the sample's own deck cover; route CAPE because a convective
  index per sample was not stored. meteorology-decisions §106.
- **OVC share recorded from #1137** (no client reads it yet): one overcast
  sample is enough to make a corridor layer OVC in Max, and without the share
  nothing said how much of the corridor was overcast. Added first and alone
  because existing briefings cannot be backfilled.

## Gotchas

- Layers from opposite sides of the track can stack into one tall layer in
  Max: it is the worst case nearby, not a real column. The help text says so.
- A route whose enrichment runs on other points than the corridor's (count
  mismatch) gets no corridor; logged, not an error.
- `MAX_HOUR_GAP_S` stops a far stored hour being shown against a route
  sounding the corridor was not sampled for (e.g. an Open-Meteo-filled hour).
