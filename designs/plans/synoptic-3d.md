# 3D Synoptic view — P1 (server snapshot) and P2 (web 3D mode)

> **Status (2026-12-12): P1 built in #1071's PR, P2 built in #1072's PR (as-built for both: [../atmos3d.md](../atmos3d.md)); P2 frame rates on a Mac and an iPhone still to record.** Parent issue #1070 (decisions, layer table).
> P0 prototype done on the MacBook against ECMWF 2026-12-12 00Z: results in the
> #1070 comment of 2026-12-12. This file is the build plan for P1 and P2 and the
> record of what P0 taught us. Not in INDEX.md (plan, not current design).

## What P0 proved

A throwaway script (`extract.py`, ~450 lines) read one synced ECMWF run plus the
Hewson NPZ of the same init and wrote one JSON per valid time; a three.js page
(~350 lines) drew it. Every mark traced back to our ECMWF a1/a2, our Hewson
fronts or our forecast-map snapshots.

| Measure | P0 value |
|---|---|
| Extract per step (MacBook M5 Max) | 2.2–2.9 s, of which GRIB read 0.2 s |
| Hewson precompute for the init (40 steps × 3 levels) | 6.7 s |
| Step file | ~830 KB gzipped JSON, 5.0 MB raw |
| Same content, int16/uint8 arrays, gzipped | ~510 KB (measured) |
| With quantised heights + cloud only above threshold | ~250–350 KB (estimate) |
| Missing fields | none (all a1 incl. `degm10l`; all 10 levels used of 25) |
| Render | 60 fps in Chromium on the Mac, 1× and 2×, ~37k cloud puffs + 2k wind ribbons |

What read well: fronts at 925/850/700 hPa placed at each level's `gh` and joined
into a band; the paper raised by ECMWF's own orography; warm-front cloud shields
(mid/high cloud 65–70 % on the 925 hPa warm front vs a 31–33 % background at
+12/+24 h); airport dots coloured by ECMWF flight category; wind as fading
ribbons; the pressure dip (labelled as exaggerated).

What did not, and drives this plan:

1. **The parent low is off the frame.** The lowest `msl` sat on the Europe
   grid's north edge (+24 h, 994 hPa at 60°N 2°W) or its NW corner (+48/+72 h,
   981–984 hPa at 60°N 17.5°W). See "Wide pressure frame".
2. **Too many convective columns.** The P0 rule (`hcct` set AND (`cp` ≥ 0.3 OR
   `mlcape100` ≥ 300)) drew 75–154 groups per step, median top FL90–110:
   shallow maritime showers, no more likely near a cold front than chance. It
   also covers only ~half the native firing area (+24 h: 721 cells vs 1,510 with
   tower and `cp` > 0.1, plus 113 `cp`-only cells). CAPE added 0–2 cells.
   8-connected grouping merged up to 110,000 km² into one column.
3. **Icing proxy (cloud at 0 to −20 °C) does not discriminate** in winter: it
   tints nearly all mid-level cloud.
4. **Cloud at ≥ 30 % is a carpet** (32–38k cells per step); 50 % reads better
   but only removes a quarter.
5. **Size:** JSON is 5–8× over the issue's 100–150 KB estimate.
6. **Airport categories exist only at the forecast map's sample hours**
   (06/09/12/15/18Z, coarser later), not at 00Z. The 3D view draws the
   nearest one and labels it (see `designs/atmos3d.md`).

## Architecture

```
mini (08Z/20Z Hewson loop)                         droplet
  ECMWF a1/a2 (ECPDS sync) ─┐
  Hewson NPZ (same init) ───┼─ atmos3d.build ─► <DATA>/atmos3d/ecmwf/<init>/fHHH.a3d
  wide msl (open data) ─────┘        │                     │ (inbox, ro mount, validate, copy)
                                     └─ push via inbox ────┘
                                                           ▼
                              GET /api/atmos3d/manifest · GET /api/atmos3d/step
                                                           ▼
             web Synoptic tab, "3D" view (three.js, lazy chunk) + /api/maps/forecast dots
```

## P1 — atmosphere snapshot on the server

### Code layout

New package `src/weatherbrief/atmos3d/`:

| Module | Content | Reuses |
|---|---|---|
| `fields.py` | Read a1/a2 vars on an exact lattice | **Push into the library:** generalise `hewson/grib_source.read_lattice_fields` into `read_lattice_vars(sources, vars, levels, lat, lon)` and make the T/RH/u/v reader a thin call of it (CLAUDE.md: enhance the library, don't wrap it) |
| `heights.py` | Model orography, AGL→MSL, sentinels | `decode.model_surface_height_m` — add a vectorised twin in decode.py (P0 looped it per point; fine at 23k points, but a numpy version belongs next to the scalar one, with a parity test) |
| `centres.py` | H/L finder | new |
| `convection.py` | Tower clusters | the native firing constants in `analysis/sounding/convective.py` (`_FIRING_PRECIP_MM_H` …), imported, not copied |
| `fronts.py` | Front polylines per level + level links | Extract the body of `api/hewson_map.get_fronts` into `frontal/…: front_lines(model, init, level, hour, gate, min_length_km)` used by both the endpoint and the snapshot, so the 3D scene can never drift from the 2D overlay |
| `wide_msl.py` | Wide pressure frame | see below |
| `encode.py` | Binary step file | see "Format" |
| `build.py` | One run: discover (`scan_ecmwf_files` / `filter_ready_runs`, as `_resolve_ecmwf`), loop steps, write | `hewson.precompute` run discovery and retention helpers |

### Fields per step (as P0, with fixes)

- a1: `msl`, `tcc`, `deg0l`, `degm10l`, `hcct`, `cbh`, `mlcape100`, `cp`, `tp`, `ptype`, `sp`.
- a2 on 1000/925/850/700/600/500/400/300/250/200 hPa: `cc`, `t`, `gh`, `u`, `v`, `w`, `clwc`, `ciwc` (+ `r`, 950/900/800 for the orography column only).
- Grid: the **delivered** Europe sub-grid is 35–60°N, 17.5°W–39.5°E, 101 × 229 (not the 99 × 183 Hewson box, which stops at 59.5°N / 28°E). Fronts exist only inside the Hewson box.

### Rules (each goes into `designs/meteorology-decisions.md` when built)

- **Heights:** `deg0l`, `degm10l`, `hcct`, `cbh` are metres AGL on the model's orography → MSL with z at `sp` from the `gh` column, never SRTM. `deg0l`/`degm10l`/`cbh` ≥ 9999 → none; `hcct` only the literal 9999 ± 0.5 (real tops exceed it, #807). A negative `deg0l` is kept (0 °C below model ground).
- **Rates:** `cp`/`tp` are metres since init: difference against the previous **available** step and divide by the real gap (1 h to +90, 3 h to +144, 6 h after). The P0 assumed 1 h.
- **H/L:** Gaussian σ 1.5 cells on the wide `msl`; extremum of a ~500 km window; closed if every point of a 250 km ring is ≥ 1 hPa higher (L) / lower (H), **or** ≥ 2 hPa on a 450 km ring (broad lows; the 997 hPa Baltic low failed the first test). Windows may touch missing data if ≥ 80 % valid. Lows on the frame edge are labelled "centre outside", never invented.
- **Convection (replace the P0 rule):** native firing gate — a cell fires when `cp` > `_FIRING_PRECIP_MM_H` (0.1 mm/h), with or without `hcct` (Phase 3); CAPE is not a firing signal here. Draw a column only for groups whose max top ≥ FL180 (proposal, tune on a summer run) and split groups larger than ~20,000 km² into tiles so one column never stands for a sea of showers. Base `cbh` (median), top max `hcct` MSL; groups with `cp` but no `hcct` get no column, only precipitation.
- **Cloud phase:** none below 1e-6 kg/kg total condensate; liquid / ice when one share > 90 %; else mixed.
- **Icing proxy (replace):** cloud cell with 0 ≥ T ≥ −20 °C **and** phase liquid or mixed (supercooled liquid present). Still a proxy; the route icing card stays the authority.
- **Front links:** a 925→850 (and 850→700) segment is joined when both ends have a same-type line of the next level within 300 km and the matched segment is not > 3× longer; gaps stay open. P0 link rates: 44–93 % and 44–76 %.
- **Front symbols:** the matched upper line gives the cold side (fronts lean over cold air): triangles point away from it on cold fronts, semicircles toward it on warm fronts. No symbol without a match.

### Wide pressure frame (decision needed)

We do have ECMWF `msl`: Europe (35–60°N, 17.5°W–39.5°E) and Nordic (60–71.5°N,
2.5–40°E) sub-grids in every a1 (the Nordic one is 0.25° too, all 29 surface
fields). Nothing covers west of 17.5°W or north of 60°N west of 2.5°E — where
this week's low was. Target frame: **35–72°N × 45°W–40°E** for `msl` only
(~51k points, ~40 KB gzipped as int16); clouds and other volumes stay in the
Europe box.

| Option | For | Against |
|---|---|---|
| **A. ECMWF open data**, IFS 0.25 `msl`, same cycle | Free, global, no order change; byte-range fetch of one param per step | Second source to schedule; open-data step cadence and publication time differ from ECPDS (check before relying on it); must assert same base time |
| **B. Amend the ECPDS order** with a wide `msl`-only area | One feed, same timing as today | Order change and cost review; slower to get |

Recommendation: **A for P1**, behind a check that the open-data base time equals
the ECPDS run; fall back to Europe+Nordic with the "centre outside" label when
it is missing. Revisit B if open data proves late or gappy.

### Format: one binary file per step (`fHHH.a3d`)

```
magic "A3D1" | u32 header_len | header JSON (utf-8) | arrays (little-endian, 4-byte aligned)
```

The header holds model, init, valid, step, grids, levels, and per array
`{name, dtype, shape, offset, scale, add, nodata}`; vector data (centres, towers,
fronts with links and symbols, provenance) stays in the header JSON. Served
gzip-encoded by Caddy (`encode zstd gzip`); the client reads it with
`DataView`. Quantisation:

| Array | dtype | Scale | Note |
|---|---|---|---|
| `msl`, wide `msl` | int16 | 0.1 hPa | |
| `gh` ×10 | uint8 | 25 m above per-level min | min in header; 25 m ≪ 1 px at ×60 |
| `cc` ×10 | uint8 | 1 % | sent as 0 below 30 % (client threshold ≥ 30) |
| `phase`+icing ×10 | uint8 bitfield | — | 2 bits phase, 1 bit icing proxy; replaces `t` |
| `u`/`v` at 925/850/700/500/300/250 | int8 | 0.5 m/s | clamp ±63 m/s; 250 for the jet |
| `zs`, `deg0l`, `degm10l` | uint8 | 25 m | `degm10l` relative to `deg0l` would compress better |
| `tp`, `cp` | uint8 | 0.1 mm/h | |
| `ptype` | uint8 | code | nearest, never blended |
| `w700` | int8 | 0.05 Pa/s | optional; P0 never drew it |

Target ≤ 300 KB per step; measure on the P0 run and record the real number.

### Schedule, storage, transport

- Runs in the **Hewson 08Z/20Z loop on the mini**, right after the Hewson
  precompute of the same init (it needs that NPZ for fronts and the same a2
  files). Every 3 h step to +117 h (40 steps), same as Hewson. P0 timing
  suggests ~100 s single-threaded; a 4-worker pool is enough.
- Output `<DATA_DIR>/atmos3d/ecmwf/<init>/fHHH.a3d` + `manifest.json`;
  retention 48 h by init, like Hewson (~12 MB per run at 300 KB/step).
- Transport: extend the Hewson inbox pattern (`hewson/inbox.py`: validate every
  file in full, temp name + `os.replace`, inbox mounted `:ro`, node `rsync
  --delete` prunes) to an `atmos3d/` tree, or generalise `ingest_inbox` over
  both trees. Droplet local fallback only if cheap; otherwise the scene shows
  the newest ingested run with its init stamped.

### Endpoints

- `GET /api/atmos3d/manifest?model=ecmwf` → inits with their steps and valid times, frame, levels.
- `GET /api/atmos3d/step?model=ecmwf&init=…&hour=…` → the `.a3d` bytes, `Cache-Control: private, max-age=86400, immutable`.
- Auth: the Synoptic tab's `_synoptic_auth` (same opt-in). Path checks as `_resolve_snapshot_path` (resolve + `is_relative_to`).

### Tests (P1)

Lattice reader parity with the old T/RH/u/v path; vectorised orography vs
`model_surface_height_m` on random columns; sentinel handling (`hcct` 9999 vs
10,500); de-accumulation across the 1 h → 3 h → 6 h cadence change; H/L on
synthetic fields (closed / open / edge / broad); convection gate vs the
advisory constants; encode→decode round trip within quantisation; inbox
rejects a torn file; endpoint auth and path traversal.

### Acceptance (P1)

One real ECMWF run produces 40 step files ≤ 300 KB each, a manifest, and
fronts identical to `/api/hewson-map/fronts` for the same (init, level, hour,
gate); the low of the day has an L when it lies inside 35–72°N × 45°W–40°E;
the decisions above are recorded in meteorology-decisions.md.

## P2 — web 3D mode in the Synoptic tab

- **Entry:** a `2D | 3D` switch in the Synoptic tab (`web/ts/maps-main.ts`), URL
  state `syn.view=3d` in `synoptic-url.ts`; same opt-in, same date/time picker
  (`synHour`) — the 3D scene follows it; no own slider.
- **Code:** `web/ts/visualization/atmos3d/` — `scene.ts` (renderer, camera,
  orbit/pan/pinch, presets), `loader.ts` (manifest, step decode, LRU of ~3
  steps), `layers/*.ts` (paper, isobars, centres, fronts, clouds, cells,
  convection, wind, sheets, precip, airports), `legend.ts`. Port from the P0
  `viewer.html`; keep its look.
- **three.js** as an npm dependency, pinned; **loaded as a lazy chunk** only
  when 3D is opened (esbuild splitting / dynamic import) so 2D users do not pay
  ~600 KB. Bundled, so the site's CSP needs no change.
- **Airports:** fetch `/api/maps/forecast?day&hour` for the scene's valid time
  (already cached server-side, `verification_cache`), draw the ECMWF per-model
  `flight_category`. When the map has no sample at that hour, say so in the
  stamp rather than borrowing another hour. Skip airports whose ECMWF values
  are all null (none since fdd93536, see "Found along the way").
- **Defaults:** terrain, isobars, H/L, cloud ≥ 50 %, convection, airports, wind
  850 hPa, pressure dip on; fronts per the open question below. Wind picker
  includes "off".
- **Stamp and legend:** model, run, valid time, vertical factor; one line per
  mark saying its rule (P0 legend text is a good start). "Experimental" tag on
  fronts.
- **Interaction:** tap an airport → ICAO, category, ceiling, visibility; camera
  presets "Overview", "Lowest low", "Longest front near you" (P0 computed both
  from the step data).
- **Performance budget:** 60 fps on a recent Mac; ≥ 30 fps on iPhone 13-class
  Safari; puffs capped (~40k), wind ribbons scale with zoom; render on demand
  when nothing animates.
- **Theme:** the scene is a night scene in both themes; controls follow the site theme.

### Acceptance (P2)

On weather.flyfun.aero, a user with Synoptic enabled can switch to 3D, scrub
through the run's steps with the existing picker, toggle every layer, tap an
airport, and the same valid time in 2D and 3D shows the same fronts. Measured
frame rates on the Mac and one iPhone recorded in the PR.

## Rendering lessons from P0 (keep)

- WebGL lines are always 1 px: borders, coastlines and wind must be **flat
  strips/ribbons** with real width; isobars can stay 1 px (they read fine on
  the paper and stay distinct from borders).
- Ribbon width should scale with camera distance, or close-ups get fat wedges.
- Pre-warm wind particles (~1.5 s of steps) on every reseed so trails start at
  full length.
- `PointsMaterial` with a 4-component colour attribute gives per-puff opacity
  (three r127+); a disc texture with a dark ring makes airport dots read on
  both paper and cloud.
- Projection: equirectangular about 47°N, 1 scene unit = 20 km, vertical ×60
  (3 units/km); fog 380–900 for an overview at radius 250.
- Lattice meshes need `side: DoubleSide` (the winding faces down otherwise).
- Headless screenshots (`--virtual-time-budget`) under-run animations; measure
  fps in a real-time headless session instead.

## Found along the way

- **Forecast map gives VFR for an all-null model entry.** At BIAR (outside the
  ECMWF grids) the ECMWF entry has every value null and `flight_category:
  "VFR"` (`classify_flight_category(None, None)` is VFR). **Fixed in fdd93536:**
  `airport_consensus.has_forecast_data()`; the forecast map, historical map and
  alternates leave such rows out. P2 can rely on it.
- **The a1 US sub-grid appears twice** (0–360° and −180–180° longitude
  conventions, different variable sets). Harmless for Europe readers that take
  the first grid holding the lattice; note for anyone adding US fields.

## Open questions

1. Wide frame: open data (A) or ECPDS amendment (B)? Recommendation A.
2. Fronts on by default in 3D, or off until the front review is happy? (#1070)
3. Column depth floor: FL180 a reasonable start?
4. Other models (ICON-EU, GFS) only after ECMWF earns it — confirm still the case.
   ICON-EU was filed as #1077 and built server-side (`build --model icon`,
   [atmos3d.md](../atmos3d.md), §97); the viewer's model switch is P2 work.
