# Corridor cloud on the cross-section (#1131)

**Status:** built 2026-12-22 (server, web, iOS, Android). Display only.

The cross-section can show, instead of the NWP cloud on the route line, the
most cloud in a line across the track (15 km each side, 30 km in all). Three
views from the same stored values: **Route only** (default, as before),
**30 km: most cloud** (Max) and **30 km: graded** (Max with each layer faded by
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
   - ICON-EU / ICON-D2: `decode_icon_chunked_corridor`. Only `P` and `CLC` are
     read at the extra samples, from fields already unpacked for the route;
     `CLC` goes through the same log-p interpolation and bounds as the route
     column (`decode.py:_icon_corridor_cover`).
   - ECMWF: `decode_ecmwf_pressure_corridor`, one read of the a2 file with the
     samples appended to the route points; only their `cc` is kept.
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
   `meta`. Format version 2 (#1137) adds `<slot>__ovc`; `load_corridor` still
   reads version 1 files (briefings sampled before it) with the OVC share
   unknown (`CorridorSlot.ovc_share_pct is None`), and rejects any other
   version. The version read is served as `cloud_corridor.version`.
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

## Clients

All three only swap layers; nothing is computed on the phone.

- Web: `extractVizData(..., {cloudView})` replaces `point.nwpCloudLayers` with
  the corridor layers (Max: full strength; Graded: `corridorShade` multiplies
  the band alpha). Surface obscuration and NWP fallback keep reading the
  route. Picker `data-cloud-view` in the cloud family, shown only when the
  briefing has corridor data for the model and NWP cloud is on; choice saved
  in `vizSettings.cloudView`. Compare mode always uses the route. Tooltip adds
  "n% of corridor cloudy, n% BKN+".
- iOS: `CrossSectionViewModel.cloudView` (persisted, `crossSectionCloudView`),
  menu "Cloud at" in `FamilyPills`; shade applied in natural and soft painters.
- Android: `CrossSectionViewModel.cloudView` (not persisted, like the cloud
  style), chips in the CLOUDS row of `LayerBarView`; `Color.shaded` in
  `CrossSectionCanvas`.
- Phone inspector rows: corridor layers appear as "Corridor cloud" rows in
  every view (the inspector lists everything the point has).

## Choices

- **Display only** (meteorology-decisions §104): advisories, ceiling, icing,
  digest and soundings never read the corridor. It lives outside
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
