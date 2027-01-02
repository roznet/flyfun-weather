# 3D atmosphere snapshot (server side of the 3D Synoptic view)

> Status: P1 built (#1071, part of #1070); ICON-EU added (#1077). The web 3D
> mode that reads it built in #1072 (§ Web 3D view); it draws the model the
> Synoptic picker names (ICON for `icon`, ECMWF otherwise). Build plan and P0 findings:
> [plans/synoptic-3d.md](./plans/synoptic-3d.md). Meteorology rules:
> [meteorology-decisions.md §96](./meteorology-decisions.md), ICON's §97,
> the SFIP icing volume §99 (#1087), cloud shade and ICON cloud water §101 (#1100).

## Purpose

One compact binary file per model step (0–117 h every 3 h, the Hewson steps;
models `ecmwf` and `icon`, `frame.MODELS`)
holding everything the 3D scene draws: pressure (Europe and a wide frame), H/L
centres, model ground, freezing and −10 °C levels, cloud cover / phase / icing
proxy and cloud shade on 10 levels plus 3 extra cloud levels (950/900/800 hPa, #1162), SFIP icing severity on 7 (+ the 3 extra), wind on 6, precipitation rates and type, 700 hPa omega,
convective towers and Hewson fronts placed at height with level links and
symbols. Nothing is derived on the client (architecture principle: phones and
web draw server-built data only).

## Flow

```
compute node (mini), after `python -m weatherbrief.hewson precompute`:
  python -m weatherbrief.atmos3d build                  (ECMWF)
    ECMWF a1/a2 (ECMWF_GRIB_DIR) + Hewson NPZ (same init) + open-data msl
      → <DATA_DIR>/atmos3d/ecmwf/<init>/fHHH.a3d … manifest.json (written last)
  python -m weatherbrief.atmos3d build --model icon     (ICON-EU, WB_ICON_FEED=v1)
    ICON-EU GRIB cache (<DATA_DIR>/.cache/grib/icon-eu/, downloads what it
    lacks from DWD, incl. the briefing's model-level QC/QI/P columns, #1100)
    + hewson/icon NPZ → <DATA_DIR>/atmos3d/icon/<init>/…
  rsync --delete <DATA_DIR>/atmos3d/ → droplet:$HOST_ATMOS3D_INBOX
droplet: run_atmos3d_ingest_loop (scheduler.py, every 10 min)
  inbox.ingest_inbox → <DATA_DIR>/atmos3d/<model>/<init>/ (whole run, one rename)
  GET /api/atmos3d/manifest?model= · GET /api/atmos3d/step?model=&init=&hour=
  GET /api/atmos3d/terrain?model=  (2D relief basemap, #1080)
```

No droplet fallback build: the scene shows the newest ingested run with its
init stamped. A dev box can run `build` itself (it only needs ECMWF files).

## Code (`src/weatherbrief/atmos3d/`)

| Module | Role |
|---|---|
| `frame.py` | Europe lattice 35–71.5°N × 17.5°W–39.5°E (147 × 229, #1086; the name stays, it is the header key), wide 35–72°N × 45°W–40°E (149 × 341), levels, steps, 48 h retention, `WB_ATMOS3D_KEEP_GB` |
| `fields.py` | a1/a2 on the Europe lattice via `hewson.grib_source.read_lattice_vars(partial=True)` (Europe + Nordic stitched), warns on nodata outside the NW corner |
| `icon.py` | ICON-EU: run choice, file plan + download into the GRIB cache, native fields on the lattices, model-level `QC`/`QI`/`P` → `clwc`/`ciwc` on the column levels (#1100), `degm10l`, phase (condensate, temperature fallback), `WW` → ptype |
| `heights.py` | model ground (`decode.model_surface_height_m_grid`), sentinels, AGL→MSL |
| `rates.py` | `cp`/`tp` rates over the real step gap |
| `clouds.py` | phase, icing proxy, the stored phase byte, `icing_severity` (SFIP-paper on the grid, cell-cover gate), `cloud_shade` (condensate path above, #1100) |
| `centres.py` | H/L finder |
| `convection.py` | towers through the native firing gate; `tower_risk` = the briefing's native tier |
| `fronts.py` | Hewson lines per level (`hewson.fronts.snapshot_front_lines`), heights, links, symbols |
| `wide_msl.py` | wide `msl` from ECMWF open data, ECPDS Europe+Nordic fallback (same `partial=True` read) |
| `encode.py` | the `.a3d` format |
| `build.py` | run discovery, `Scene` (one step, model-agnostic) → `encode_scene`, process pool, manifest, purge (window + optional disk budget) |
| `fixture.py` | static fixture export for talks (`export-fixture`) |
| `inbox.py` | validated ingest |
| `cli.py` | `build`, `ingest`, `list`, `inspect`, `export-fixture` |

Library pieces added for it (reuse them, don't copy): `read_native_field_on_lattice`
(a one-field ICON file at the nearest native cell, optionally partial),
`read_native_levels_on_lattice` (every message of a whole-column model-level blob,
keyed by its GRIB level, never its position, #1100) and
`icon_grid.lattice_nearest_cells` (#1077), `read_lattice_vars`
(any vars, pressure or single level; `read_lattice_fields` is now a call of
it; `partial=True` stitches regular sub-grids point by point, exact match,
first grid wins, NaN where none, #1086; the default, Hewson's, is unchanged), `model_surface_height_m_grid` (parity-tested against the scalar), and
`hewson/fronts.py` (`snapshot_front_lines`, `front_features`,
`load_cached_terrain_mask`), which the 2D `/api/hewson-map/fronts` endpoint
also calls, so the two can never draw different fronts.

## Format (`fHHH.a3d`)

`b"A3D1"`, u32 header length, header JSON (space-padded to 4 bytes), then the
arrays, little-endian, each 4-byte aligned. Physical value = `q * scale + add`,
`q == nodata` is none. Header: model, init, valid, step, frame, levels,
`arrays` specs, `centres`, `towers` (incl. `cp_max_mm_h`, `risk`), `fronts` (`levels → lines` with
`points [lon, lat, z_m]`, `links [seg, upper_line, a, b]`,
`symbols [seg, side]`, side +1 = left of the line's direction), `rules`,
`provenance` (source files, Hewson snapshot, wide-msl source).

| Array | dtype | scale |
|---|---|---|
| `msl`, `wide_msl` | int16 | 0.1 hPa |
| `zs`, `deg0l`, `degm10l`, `gh_<p>` | uint8 | 25 m above the array's own minimum (`add`) |
| `cc_<p>` | uint8 | 1 %, 0 below 30 % |
| `phase_<p>` | uint8 | bits 0–1 phase (0 none, 1 liquid, 2 ice, 3 mixed), bit 2 icing proxy |
| `u_<p>`, `v_<p>` (925/850/700/500/300/250) | int8 | 0.5 m/s, clamps ±63.5 |
| `tp`, `cp` | uint8 | 0.1 mm/h, clamps 25.4; nodata at step 0 |
| `ptype` | uint8 | WMO 4.201 code |
| `w_700` | int8 | 0.05 Pa/s |
| `icing_<p>` (1000–400 hPa, `frame.ICING_LEVELS`; ECMWF, ICON since #1100) | uint8 | SFIP-paper severity 0 none, 1 light, 2 moderate, 3 severe; after the arrays above |
| `shade_<p>` (the 10 drawn levels, #1100) | uint8 | 0.004: cloud shade 0 lit – 1 darkest (codes 0–250), only in cells with `cc` ≥ 30 %, 0 elsewhere |
| `gh_<p>`, `cc_<p>`, `phase_<p>`, `icing_<p>`, `shade_<p>` for 950/900/800 hPa (#1162) | as above | the extra cloud levels, written last and listed under the header's `cloud_levels`, not `levels` |

**Extra cloud levels (#1162, `frame.CLOUD_EXTRA_LEVELS`).** Only 1000/925/850
hPa were drawn below FL100, so low stratus between them was missed (owner's
METAR check on 2026-12-30, one morning of ECMWF: cells drawn over airports with
a ceiling under 1,000 ft 63 → 77 %, false cloud 11 → 15 %, accepted 2027-01-01).
950/900/800 hPa carry `gh`, `cc`, `phase`, `icing` (SFIP, all three are in the
band) and `shade` (from the same column path) like a drawn level. They go under
`cloud_levels`, **not** `levels`: installed apps draw every `levels` entry under
a 40k cap that dropped every 2nd puff, so adding them there would have halved
what old apps show (ECMWF at 50 % from ~30k to ~46k cells). Only the clouds read
them; fronts, wind, precipitation and the rest keep `levels`. ECMWF had the cover
already (read for `COLUMN_LEVELS`); ICON downloads `CLC` at the 3 levels, 3 more
files a step (`icon.step_keys`). An extra level the files lack is left out of the
step and out of `cloud_levels` (a drawn level stays as NaN, as before). 975 hPa is
not in the ECMWF feed. Synthetic run: 2.9 MB raw a step (2.4 MB before, test limit
3.1 MB, inbox cap 4 MiB). Measured on the mini
(2 January 2027 00Z, same run built before and after): 97.5 → 118 MB raw a run, largest
step 2.96 MB raw; gzipped, median step 502 → 580 KB (ECMWF) and 549 → 630 KB (ICON,
largest 666 KB), 23 and 25 MB a run. So 10 GB keeps about 21 days instead of 25.

`icing_<p>` (#1087) comes from `sfip.sfip_paper_grid`, the NumPy twin of the
route's `compute_sfip_level(mode="paper")` (parity-tested cell by cell in
`tests/test_sfip_grid.py`): `t`, `r`, `clwc`/`ciwc` (×1000 → g/kg), `w` and
`gh` (the FL50 branch) on the level, in cells with `cc` ≥ 30 %. Pinned to
`paper` whatever `WB_SFIP` says; the header says `rules.icing: "sfip-paper"`.
The phase byte's proxy bit is still written, so older readers (and phones
until they read the array) keep drawing the proxy. Size not yet measured on a
real run; a smooth synthetic field with 16 % icing cells gzips to ~13 KB for
the 7 arrays, ~3 % of a step. **To record from the first mini run.**

`shade_<p>` (#1100, §101): the condensate path above the level,
W = Σ (`clwc` + `ciwc`) Δp / g over the column levels with lower pressure
(each level stands for the layer between the midpoints to its neighbours)
plus half the level's own layer (`clouds.SHADE_OWN_LAYER_SHARE`, so a thick
deck greys at its own level; decided 12-15 after a look at 12-15 12Z),
shade = 1 − exp(−W / 0.3 kg/m²) (`clouds.SHADE_PATH_KGM2`, a first curve for
Brice to tune on real cases). Header `rules.shade` gives the curve, W0 and
`own_layer_share` (steps built before it counted none of their own layer).
Adds ~0.6 MB raw per step on the synthetic run (2.4 MB, test limit 2.6 MB),
almost all zeros outside cloud. **Gzipped size delta (issue estimate
30–60 KB per step) to record from the first mini run, for both models.**

Size, measured on the first real run (ECMWF 2026-12-12 00Z, Mac mini, 99-row
lattice): ~1.3 MB raw and **308–346 KB gzipped per step** (target ≤ 300 KB),
13.3 MB per run gzipped; build 50–85 s, ~375 MB RSS. The 147-row lattice
(#1086) has +48 % points: ~1.8 MB raw per step (synthetic test run);
expected ~18–19 MB per run, 75–120 s, ~550 MB RSS. **To record from the
first mini run** (the NAS archive grows by the same factor). `python -m weatherbrief.atmos3d
inspect <file>` prints raw and gzip size. Caddy gzips on the wire.

## Format versions

`format` (header and manifest) is the version the file was written in;
`encode.FORMAT_VERSION` is what the builder writes, `encode.READ_FORMATS` every
version the decoder still reads. Runs are archived on the NAS forever
(`backup-atmos3d-archive.sh`, one `tar.gz` per run), each in the format of the
day it was built, so a bump must never orphan them.

- **Adding is not a new version:** a new array, level, header key or vector
  feature; another model, area or grid (the header carries `model` and `frame`);
  a different dtype/scale for one array (each spec carries its own).
  **Readers** (Python and the P2 `DataView` reader) look arrays up by name,
  ignore names and keys they do not know, and treat every array as optional.
- **Changing is a new version:** a new meaning for an existing name (units, the
  `phase_<p>` bit layout, the front `links`/`symbols` shape) or the container
  (magic, alignment, endianness, per-array compression). Bump
  `FORMAT_VERSION`, keep the old one in `READ_FORMATS` and its reading path
  alive, in both readers.
- Size trims that drop arrays stay version 1; repacking one (e.g. phase into
  spare `cc` bits) is version 2.

## Choices

- **Europe lattice reaches 71.5°N (#1086)**: the a1/a2 files carry a Nordic
  sub-grid (60–71.5°N, 2.5–40°E) next to Europe (35–60°N since ECPDS order
  28831), sharing the 60°N row, so the reader stitches them (`partial=True`)
  at no extra download. The **north-west corner** (60–71.5°N west of 2.5°E:
  Norwegian Sea, Faroes, Shetland) is in no ECMWF grid and is **nodata in
  every Europe array**; not filled from open data (no `clwc`/`ciwc`/`cc`,
  it would mix sources). `phase_<p>` is nodata where `cc` is (not "no
  cloud"). ICON-EU stops at 70.5°N: NaN above. `icon._read` passes
  `require_lat_max=70.0` (`ICON_REQUIRED_LAT_MAX`, one row of margin), so
  only the top rows may fall outside the grid; a grid missing anything
  further south is still refused with a warning ("skip, don't shift"), and
  None still means the file is missing or refused for the required-field
  check. The wide frame alone reads ICON fully partial. A Europe grid back at 59.5°N would leave the
  59.75°N row empty: `fields._warn_gaps` logs any nodata outside the corner.
  **No format bump**: readers take the shape from `frame.europe`, so the
  archived 99-row runs read as they are.
- **Hewson stays 35–59.5°N** (decision of #1086): fronts stop at 59.5°N in
  3D. Extending them means an SRTM mask with nothing above 60°N, edge effects
  next to the empty corner, ICON's 70.5°N limit and recalibration.
- **Wide `msl` from ECMWF open data** (decision A, CC-BY-4.0), fetched by
  byte range. Mirrors in order: Google Cloud, `data.ecmwf.int`, AWS, two
  short attempts each (`WB_ATMOS3D_OPEN_DATA_BASE`, comma-separated, replaces
  the list). AWS alone answered 503 SlowDown to most requests on 12-12/13:
  with 5 backed-off AWS attempts a step waited ~30 s and 29/40 steps of the
  12-13 00Z run fell back. Its index entry must name the same date/time/step
  as the ECPDS run, else it is not used. Fallback: a1 Europe + Nordic, nodata
  elsewhere, header says `ecpds-europe+nordic`; the build log and CLI line
  count those steps (`wide-msl fallback`).
- **A run is all or nothing.** A failed step means no manifest, so it is never
  served or shipped; the CLI exits 1 (the node withholds its deadman ping).
- **Fronts missing is not a failure**: without the Hewson NPZ of the same init
  the run is built with empty fronts and `fronts.status = "no-hewson-snapshot"`.
- **Inbox hardening** (audit 12-M13/M14): sizes checked before reading
  (step ≤ 4 MB, manifest ≤ 256 KB), symlinks refused, every step parsed and
  matched to the manifest's init and step; a step not there yet waits, a bad
  one rejects the run (memory skip set keyed on the manifest mtime, so a
  node rebuild is looked at again; cleared on restart). A manifest is capped
  at 128 steps, hours 0–384, JSON integers only.

- **ICON-EU (#1077)** uses the same `Scene` and encoder, so its file is the same
  format with `model: "icon"` (no version bump). Its files are the forecast-map
  snapshot's cache entries (`icon_pressure_cache_key`/`icon_surface_cache_key`)
  plus `CLC` ×10, `OMEGA` 700, `HTOP_CON`, `HBAS_CON`, `WW`: ~88 files a step,
  the predecessor's accumulations included. A pinned `--init` is used if its
  f117 is up (same HEAD probe); otherwise the newest 00Z/12Z run published
  ≥ 5 h ago whose f117 is up (two cycles back). The probe is one file, so a
  run published only in part still builds: a missing required input fails
  its step (no manifest), a missing optional one (`CLC`, `OMEGA`, `HTOP_CON`,
  `HBAS_CON`, `WW`, accumulations) leaves NaN fields, named in the step's
  `provenance.missing` and counted in the manifest's `files_missing`. Only 00Z/12Z, like ECMWF and the ICON
  Hewson snapshots, so fronts exist and the two models share inits. Rules
  that differ (phase from temperature, no icing proxy, partial wide `msl`):
  §97. The header says so (`rules.phase`, `rules.icing_proxy: false`,
  `provenance.source`, `provenance.wide_msl: "icon-eu"`).
- **ICON cloud water (#1100).** Per step up to the model-level horizon
  (`icon_eu_model_level_max_hour`: 120 h on 00/12Z, so all 40 steps), the
  briefing's whole-column blobs `QC`, `QI`, `P` on model levels 35–74 (about
  300–1000 hPa, the briefing slice: Brice's call, nothing higher), under the
  briefing's own cache keys (`icon_model_level_var_legacy_label`,
  `f003_ICON_EU_N_QC.grib2`), so a briefing and the 3D build share hours.
  Fetched with `fetch_icon_eu_per_variable` (all 40 levels or nothing),
  4 columns at a time × 5 level downloads; the CLI log line
  `model-level QC/QI/P n/120 columns (40 levels each), X MB in Ys` gives the
  volume. Read with `read_native_levels_on_lattice` (nearest native cell),
  interpolated per lattice column to the 13 column levels by the briefing's
  `interpolate_columns_to_pressure_levels` (log p, ≥ 0, no extrapolation:
  250/200 hPa are NaN, 300 hPa where level 35 reaches it). Then ECMWF's code:
  `cloud_phase` (temperature where a level has no condensate), the proxy bit,
  SFIP-paper `icing_<p>` **without ω** (as briefings score ICON,
  `full_no_vv`; ICON's `OMEGA` 700 is not used for it) and `shade_<p>`.
  Header: `rules.condensate`, `rules.phase`, `rules.icing`,
  `rules.icing_omega`, `rules.shade` (with the ~300 hPa top). A step without
  the columns keeps the #1077 rules (`rules.condensate: "missing"` and
  `rules.icing_proxy: false`, `provenance.missing` lists `ml_qc`…; counted
  in the manifest's `files_missing`). Rollback:
  `WB_ATMOS3D_ICON_CONDENSATE=0` plans no columns (`condensate: "none"`).
  Estimated cost (issue): ~89 KB per level-hour for `QC`, so 3 vars × 40
  levels × 40 steps ≈ 250–400 MB and 4,800 files per run; reading adds
  120 native decodes per step. **Volume, time and size delta to record
  from Brice's first mini run** (`build --model icon` + `inspect`).
- **ECMWF output did not change** with the `Scene` refactor: the steps of the
  test run hash the same before and after (#1077).

## Gotchas

- A served run never changes: ingest skips any init whose manifest is already
  on the serving box, so a node `--force` rebuild of a served init is not
  shipped. That is what makes the `immutable` cache on `/api/atmos3d/step` safe.
- The open-data path is `…/<YYYYMMDD>/<HH>z/ifs/0p25/oper/…` for 00/12Z,
  `scda` for 06/18Z (which only reach 90 h: those steps fall back).
- `hcct` and `cbh` are not in every cell: "no cloud" is a bitmap-missing NaN.
- Process pool workers re-read GRIB themselves; only fronts are computed in
  the parent (one `SnapshotFieldSource` for all levels and hours).
  Workers are spawned, so a pool initializer copies the parent's root logging
  into them; without it their messages never reach the node's runner log.
- ICON files live in the shared GRIB cache. A file expires 12 h after its
  download, but `purge_old_runs` drops the whole run directory 12 h after its
  **init**, from any process sharing `DATA_DIR` (the node's forecast-eu
  prefetch, a dev server). Its pins are per process, so they don't protect
  the build. Build an ICON run within ~12 h of its init: the node does, right
  after the Hewson precompute. A late build (seen 12-12, 00Z built at 16Z)
  loses its files mid-download and its steps fail. Each worker loads the ICON
  grid (~12 MB) once.
- The inbox walks every model of `frame.MODELS`; a run must name the model of
  the directory it sits in, so an ICON run under `ecmwf/` is rejected.

## Web 3D view (P2, #1072)

The Synoptic tab's `2D | 3D` switch (`maps-main.ts`, `syn.mode`) mounts
`web/ts/visualization/atmos3d/view.ts`, built as its own ESM bundle
(`npm run build:atmos3d` → `dist/atmos3d.js`, ~620 KB minified with three.js)
and loaded by `import('/dist/atmos3d.js')` on the first switch. `maps.js` only
imports its types, so 2D users never download three.js. Bundled, so no CSP change.

The model follows the Synoptic picker (`atmos3dModel`: `icon` → ICON-EU,
anything else → ECMWF); one manifest is cached per model. The legend names the
model and, for ICON, that towers are one grey (and, for an ICON step built
before #1100, that it has no icing).

| File | Role |
|---|---|
| `decode.ts` | `.a3d` reader (`DataView`), checks every spec like `decode_header` |
| `loader.ts` | manifest, `chooseStep`, 4-step LRU of decoded steps |
| `state.ts` | layer defaults and the URL settings (no three.js, imported by `synoptic-url.ts`) |
| `step-data.ts` | fields by name, bilinear, marching squares, projection, preset targets |
| `airports.ts` | forecast-map slot and ECMWF dots |
| `scene.ts` | renderer, orbit / pan / pinch camera, presets, picking, render-on-demand loop |
| `layers/*.ts` | ground (land/sea) + coast/borders, isobars, H/L, fronts, clouds/cells, convection, sheets, precip, airports, wind |
| `legend.ts` | stamp line, run details, one legend line per mark |

Coastlines, borders and a land mask: `web/geo/atmos3d-basemap.json` (Natural Earth
50 m, clipped to the wide frame, built by `scripts/build_atmos3d_basemap.py`). The
mask is a uint8 land fraction on the wide frame's 0.25° lattice (base64, its own
grid geometry in the file, ~54 KB gzipped for the whole file).

Choices:

- **The scene follows the 2D picker** (model, init, time control; no own
  hour control; each step redraws). Step choice: the same ECMWF run at the picker hour; else the
  newest 3D run with a step at the picker's valid time, named in the stamp (other
  models, or an init the Hewson snapshots no longer have); else a message, and the scene is
  cleared (`clearStep`), as on a failed manifest or step load. Never a neighbouring
  hour. A "none" or a step 404 refetches the manifest once first (a run may have
  landed or been pruned since it was read).
- **No +0 h in 3D**: the model's start has no rain rate (no CBs, no precipitation),
  which reads as a broken view, so in 3D mode the shared time control starts at the
  first step after it (`reconfigureHourStepper`); a 3D link or switch at +0 h moves
  to it and the URL follows. 2D keeps +0 h.
- **Airports** come from `/api/maps/forecast` at the hour nearest the valid time
  among those the map offers with ECMWF (`/api/maps/forecast/days`; within 6 h,
  earlier hour on a tie), and the answer's `forecast_time` must match that hour.
  The 3D steps are 3-hourly round the clock but the map samples only
  06/09/12/15/18Z (fewer later), so an exact-hour rule left most steps without
  dots. A borrowed hour is noted over the scene, in the run details and in the
  airport tip; with no hour within 6 h the details say why. Rows with
  all-null ECMWF values are skipped. The map's ECMWF run is stamped when it is not
  the scene's run.
- **Defaults**: terrain, isobars, H/L, fronts, cloud ≥ 50 %, convection, airports,
  wind 850 hPa, precipitation, pressure dip on; cells, 0 °C, −10 °C, icing off. Fronts are
  on, as in 2D (one line in `state.ts`).
- **Icing tint** (`layers/clouds.ts`, `ICING_TINTS`): with `icing_<p>` in the
  step, puffs and cells take one blue scale by SFIP severity (light pale blue,
  moderate mid blue, severe deep indigo, each with a minimum opacity rising
  with severity); a level without the array (300 hPa up) stays untinted. A step
  without any `icing_<p>` (archived runs) falls back to the proxy bit's single
  pale blue. The legend follows `rules.icing` for both models (ICON since
  #1100, its line says "without vertical motion"); an ICON step built without
  cloud water (`rules.icing_proxy: false`) says it has none.
- **Puff grey** (#1100, `puffGrey` in `layers/clouds.ts`): from `shade_<p>`,
  0.97 (lit) down to 0.35 (deep cloud above; 0.5 at first, darkened 12-15
  because the shade hardly showed), one range for both models,
  before the icing tint. A level or cell without shade (steps built before
  it) keeps the height rule `0.76 + 0.24 × min(1, h / 9000)`. The voxel
  ("cells") view keeps its cover grey. Same numbers on iOS / Android
  (`A3DStyle.puffGrey`).
- **URL**: `syn.mode`, `syn.l3d` (overrides of the defaults, "precip,-fronts"),
  `syn.wind3d` (0 = off), `syn.cloud3d`, `syn.vex`. The 3D camera is not in the
  URL; it is linked to the 2D map only on the relief basemap (next section).
- **Nothing derived on the client** beyond drawing: H/L, towers, front links and
  symbols, icing bit, heights are the server's. The client contours `msl`
  (4 hPa, Europe inside its lattice, wide frame outside) and places marks.
- **Colour scheme** (white cloud is the brightest thing): ground muted and
  mid-dark, sea slate `#34505f`, land sage `#5f6b52` → tan → rock grey with model
  height, the pressure-only frame darker; isobars, coasts and borders light.
  Fronts red / blue `#4d8bff` / purple with a pale inverted-hull outline. Convective
  columns are stylised cumulonimbus: one continuous mesh of noise-bumped
  ellipsoid billows (flat bases, cauliflower lumps on the upper half), shaded by a
  fixed light in vertex colours, grey dark at the base to lit at the top, a flatter
  anvil downwind plus overshooting dome, soft grey puffs on the silhouette and a
  ground shadow; solid grey so they never read as the translucent white puffs.
  Shaded by `tower.strength` (server, `tower_strength`): weak (light: group max
  `mucape` < 300 J/kg and no lightning, cold-air winter showers), moderate
  (300–999 J/kg or any ECMWF lightning), strong (≥ 1000 J/kg), on the briefing's
  CAPE ladder (`convective.cape_tier`; the top tier via `native_tower_tier`, both
  public helpers of the briefing's module). Where ECMWF forecasts lightning
  (`litoti`/`litota1`, stored rounded to 0.01, ≥ 0.01 flashes km⁻² day⁻¹ in the group) the column **flickers from inside**
  (`LightningFx`: 1–3 strokes, interval shorter for a higher density, each stroke
  held for at least one frame; steady glow with reduced motion), which keeps the
  render loop running while the convection layer is shown. `tower.risk` (the
  briefing's top-based tier) is carried but not drawn: alone it over-reads winter
  showers. Steps built before these fields get a neutral grey and no flashes.
  Additive header fields, no format bump. Wind is one mint/teal family at every level; the picker names each level by its flight level (pressure altitude on 1013.25 hPa, fixed per level: 925 FL25, 850 FL50, 700 FL100, 500 FL180, 300 FL300, 250 FL340) with the hPa in brackets, `LEVEL_FL` in `state.ts`. Airports
  carry a pale ring.
- **Stamp**: no always-visible line (model, run and valid time are the
  pickers'); a box over the scene only for a note that changes the
  meaning: another model's run drawn, airports from the nearest forecast hour,
  fronts or wide frame missing. Run and valid time, counts, airports and
  fps live in a "Run details" fold-out next to "What each mark is" (open state in
  `localStorage`; on a phone both show when "Layers" is open).
- **Cloud cover**: puff size and opacity by okta band (`COVER_BANDS` in
  `clouds.ts`: FEW / SCT ≥ 38 % / BKN ≥ 63 % / OVC ≥ 88 %), per-point size via a
  `psize` attribute patched into `PointsMaterial`, so OVC fuses into a deck and
  SCT stays separate. **Fronts over cloud**: front meshes are drawn after the
  puffs (which write no depth; `renderOrder` 5–7), so cloud never hides a front
  while terrain and CBs still do; bands at 0.4 opacity with a lighter top rim.
- **Relief**: the pressure dip is 0.7 scene units per hPa (`RELIEF_UNITS_PER_HPA`,
  was 0.13: invisible next to ×60 towers), and both ground lattices are
  hill-shaded in vertex colours (`hillshade`: light from the NW, level ground
  unchanged), since an unlit mesh shows no hollow or mountain otherwise.
- **Navigation** (also in the "How to move around" fold-out): drag rotates;
  shift/right-drag, two-finger drag on touch or arrow keys move the centre;
  double-click / double-tap flies to the ground point (raycast on the paper, else
  the target's plane) one zoom step closer; the wheel zooms towards the pointer
  (the ground under it stays put), proportional to the scroll, at most 6 % per
  event; pinch zooms; +/− buttons and keys zoom ×0.75 eased; `0` = Overview. The
  canvas takes focus on a pointer press so keys work, without a focus ring.
- **Puffs** (#1162, `cloudCandidates` / `mergeBlocks` / `cloudPuffs` in
  `layers/clouds.ts`): one per cell and cloud level (`StepData.cloud`: `levels`
  plus `cloud_levels`, bottom up) with cover ≥ the threshold. A cell whose level
  height is under the model ground (`zs`) is **lifted** to `zs` + 150 m
  (`GROUND_CLEARANCE_M`), one puff per column however many levels are buried
  (largest cover, worst icing, shade of the highest buried level), drawn as
  normal cloud (owner, 2027-01-01: the level alone does not prove fog). Before,
  most 1000 hPa cells sat under the ground and were hidden. Every other puff
  keeps its jitter but at least 150 m above the ground, its lower bound at the
  ground. **Cap 40k, merged, never dropped**: the old rule kept every n-th puff
  (`keepEvery`), so one puff over the cap halved the scene, and 30 % often drew
  fewer puffs than 50 %. Now, over the cap, cells of one level merge into one
  puff per b × b block of lattice cells (b = 2…4, `MAX_MERGE`), at the mean
  position, cover and grey of its cells, size × √(cells), worst icing; puffs at
  or above 3,048 m (FL100, `LOW_KEEP_M`) grow b first, the ones below only once
  the high ones are at 4; if still over, both grow together (5, 6, …) until
  they fit or one block spans the lattice, so the cap is a hard bound. Last, the
  high ones go back to their smallest block that fits: merging low cloud frees far
  more puffs than were missing. ICON at 30 % merges low cloud 2 × 2 on every step
  (its low cells alone pass 40k). A merged puff is moved by a jitter of up to
  ±(b − 1)/2 cells: the mean of its cells' jitter sat on the block centre, so a
  merged sea of cloud drew as a grid of dots (Mac check, 2027-01-02). Lifted
  columns form their own pseudo-level and merge only with each other. The voxel view draws a merged puff's box √(cells) cells wide.
  "Run details" counts cloud **cells** (every merged or lifted cell), not puffs.
  iOS / Android: `A3DClouds.swift` / `A3DClouds.kt`, the same code;
  `web/tests/fixtures/atmos3d/puffs.expected.json` (written by
  `atmos3d-clouds.test.ts`, `UPDATE_A3D_PUFFS=1`) is checked by all three.
- Wind 2,000 particles (1,200 on touch,
  900 with reduced motion). The loop draws only while something moves and stops
  when the tab or the 2D view is shown.
- **Precipitation falls** (`layers/precip.ts`, rules in "Falling precipitation"
  below): `onBeforeCompile` on `LineBasicMaterial` (vertex colours, fog and the
  handover fades kept), a `fall` attribute and a shared `uTime` uniform that
  `PrecipFx` (the group's `userData.fx`, like `LightningFx`) sets each frame.
  `frustumCulled = false`: the geometry's bounds sit on the ground.
- **Seasonal visitor** (#1111): on steps whose valid time is 24 or
  25 December (UTC) a small primitive-built model (`layers/seasonal.ts`, its own
  ambient + directional light touching only its Lambert materials) flies flat,
  2 km above the step's highest weather (`seasonalCruiseM`: top level's `gh`
  anywhere, every tower top) so nothing hides him, about 300 km long at the
  overview, on a random wandering path at a steady 0.6°/s (`seasonal-path.ts`,
  pure, unit-tested; kicks scaled by √dt so the meander is frame-rate free). It
  does not follow the wind: a December jet outran it and pinned it on the
  downwind edge. Over the 8° next to the lattice edge the pull home grows
  smoothly, so there is no line to flicker across. Size follows camera distance;
  hidden while the handover heights ease; parked and still with reduced motion.
  A layer-list button (only on those days) hides it, kept in `localStorage`
  (`a3d.seasonal`), not in the URL; one legend line says it is not weather.
  Other days: nothing drawn, no extra frames. Phones: same rules since #1111 (Phone 3D view).

Tests: `web/tests/unit/atmos3d.test.ts` decodes `web/tests/fixtures/atmos3d/step.a3d`,
written by the server's encoder (`scripts/export_atmos3d_fixture.py`;
`tests/test_atmos3d_web_fixture.py` fails on drift; the iOS and Android readers
read the same file); `web/tests/synoptic-3d.spec.ts`
covers the switch, the lazy chunk and the links without needing WebGL.

## Phone 3D view (#1088)

iOS and Android draw the same scene natively from the same files
(`/api/atmos3d/manifest`, `/api/atmos3d/step`, `/geo/atmos3d-basemap.json`).
Nothing is computed on the phone: the clients port the web's drawing rules only.

**Seasonal visitor** (#1111): `A3DSeasonal.swift` / `A3DSeasonal.kt` port the web's
`seasonal-path.ts` (same constants, path, cruise height and size: change all three together)
and build the model as one indexed triangle batch (three.js-shaped generators, the web's
lights baked into vertex colours) plus reins, a glow and a trail. Like the wind ribbons it
outlives steps: the CPU poses every vertex each frame and bumps `revision`; the renderers
re-upload positions, colours and, for points, sizes (count fixed). Layer key `seasonal`,
visible only on a 24/25 Dec step with the user's switch on (UserDefaults `a3d.seasonal`,
SharedPreferences `atmos3d` / `seasonal`).

**Engine: Metal (iOS) and OpenGL ES 3 (Android)**, not the RealityKit / Filament
named in the issue. The scene is unlit vertex colours, 1 px lines and
size-attenuated textured points with fog, alpha blending in a fixed draw order and
a linear -> sRGB step at output. Both scene-graph engines light and tone-map PBR
materials and have no size-attenuated point sprites, so matching the web there
means fighting the engine; a thin renderer over engine-neutral batches matches it
directly, adds no dependency (Filament is ~5 MB) and keeps one drawing model for
both phones.

Layout, the same on both platforms:

- Reader + loader (`A3DFormat`, `A3DManifest`, `A3DSettings`): arrays by name,
  unknown names ignored, every array optional, every spec checked (numbers out of
  Int32 range throw), every lattice field's length matched to its frame; step
  choice by valid time (newest run with that step after +0 h, so the newest run's
  +0 h is drawn from an older run at that exact hour; only when no run has one
  does +0 h move to its first later step) or by link; 4-step LRU; settings and
  `syn.l3d` overrides as the web.
- Layer rules (`A3DStepData`, `A3DGround`, `A3DGeometry`, `A3DClouds` (#1162), `A3DSceneBuilder`,
  `A3DConvection`, `A3DWind`, `A3DLegend`): step -> engine-neutral `A3DBatch`es
  (positions, linear colours, indices or point sizes, blend / depth / cull, draw
  order) and 2D labels. iOS and Android are line-for-line ports: on the fixture
  they produce identical batches. Puffs are greyed by `shade_<p>`
  (`A3DStyle.puffGrey`, #1100); icing is still the phase byte's proxy bit,
  which ICON steps now carry too (from model-level cloud water). `icing_<p>`
  on phones is the #1087 follow-up, not done.
- Renderer (`A3DMetalRenderer` / `A3DGlRenderer`): uploads batches, draws opaque
  first then transparent by order, steps wind and lightning, renders on demand
  (loops only while a flight, the wind, lightning or falling precipitation moves).
  A batch with `fall` (precipitation) goes through a third vertex program
  (`a3dFallVertex` / `FALL_VS`, the mesh fragment stage) with the fall buffer at
  slot / attribute 2 and `anim` / `uTime`, `uSway` uniforms.
- Screen (`Atmos3DView` / `Atmos3DScreen`): labels as a 2D overlay projected each
  frame; one finger rotates, two pan and pinch, tap picks an airport (24 pt), double
  tap flies in; presets, layers sheet, legend with run details and fps, step picker
  over the run's steps after +0 h.

Entry: a 3D button on the forecast map opens the view at the map's valid time,
with ICON when the map shows ICON and ECMWF otherwise. A Synoptic link in 3D mode
(`maps.html?tab=synoptic&syn.mode=3d&syn.*`) opens the forecast map with the 3D
view over it, at the link's run, hour and settings. No 2D↔3D handover on phones.

**Model switch (#1096).** The top bar's model label is an ECMWF / ICON-EU menu
(`Atmos3DViewModel.selectModel`, same on both phones). A switch keeps the valid
time on screen (`validMs`, kept in the view model, not read back from the scene)
and draws the other model's newest run with a step there through the same
`atValid` chooser as the entry. One manifest per model is cached: a switch
fetches it again once it is over 10 min old (the old list is kept if that fails),
and when the cached one has no step and is over 30 s old it is fetched again
once (the web's `view.ts` rule). The chip names the drawn model (`drawnModel`:
the step's header) until the new step arrives, so it never names a model over
another model's weather; the menu's tick shows the selection. With no step, the chooser's message shows,
nothing is drawn under it (no picker, no other hour), the switch stays usable and
`validMs` is unchanged, so switching back restores the same hour. Layers, camera
and basemap are kept; airport dots reload through `showStep`; the legend's ICON-EU
notes follow the header, or the selected model when nothing is drawn. The +0 h
rule of `atValid` can still move to the run's first later step (only when no run
has a later step at that time); the label shows the new hour. The starting model
is unchanged (the map's or the link's).

Tests: iOS `flyfun-weatherTests/Atmos3DTests.swift` and Android
`app/src/test/.../atmos3d/Atmos3DTest.kt` decode the shared fixture, reject a torn
or forged file, and build every layer; `Atmos3DModelSwitchTests.swift` /
`Atmos3DModelSwitchTest.kt` drive the view model through a model switch with a
fake API. The renderers and screens need a device:
frame rate, gestures and screenshot parity with the web are checked by hand.

## Falling precipitation (#1099)

Same rules and numbers on web (`layers/precip.ts`), iOS and Android
(`A3DSceneBuilder.buildPrecip`, `A3DStyle`). Clients only, no format change.

- **Stateless, in the vertex shader.** One line segment per drop. The builder
  writes the drop's ground point as the position and `fall` = (span, seed,
  speed, tail) in scene units per vertex (tail 0 on the head vertex), once per
  step. The shader: `head = ground + span × (1 − fract(seed + t × speed / span))`,
  tail vertex `min(top, head + tail)`; snow types add `sway × sin(t·1.3 + seed·2π)`
  in x and `sway × sin(t·0.9 + seed·4.7)` in z. Each frame only the time uniform
  changes (wrapped at 3600 s for float precision: one jump an hour). No compute
  shader, so GLES 3.0, Metal and WebGL alike.
- **Column**: lowest level with cloud ≥ 30 % (1500 m fallback, as before), at
  least 300 m above the model ground (`PRECIP_MIN_SPAN_M`; the base can sit at or
  under the ground in the mountains).
- **Density** by rate band: 3 drops per lattice cell below 2.5 mm/h, 6 to 7.6,
  12 above (heavy = 4× light; the old static streaks were `min(5, ceil(rate))` × 3
  segments). Whole-scene cap 30,000 drops, thinned evenly (every n-th, like the
  puffs). Showers are not denser: the step carries no convective rate.
- **Speed and look by `ptype`**, in metres of drawn height per second (× `vs`, so
  a drop crosses a column in the same time at any exaggeration): rain and freezing
  rain 1500 m/s with a 400 m streak; snow and wet snow 300 (1/5) with 120 / 150 m
  dashes and a 0.15-unit sway; rain/snow mix 800, 250 m, sway; ice pellets 1800,
  150 m; freezing drizzle 600, 150 m. Streaks are capped at half the column.
  Colours unchanged (`PTYPE`), opacity 0.75. Steady and swaying types are two
  batches (sway is a per-batch uniform).
- **Reduced motion**: time held at 0, so the same drops stand still (not the old
  three-segment streaks; one code path) and the loop does not run for them.
- **Loop**: runs while the precip layer is shown and has drops (web
  `Atmos3DScene.precip()`, phones `dropCount`), like wind and lightning.

Tests: `web/tests/unit/atmos3d-precip.test.ts` (bands, column, cap, only a
uniform changes) and the same fixture numbers (24 drops, 6 steady, the first
drop's `fall`, the summed spans) in `Atmos3DTests.precipDropsMatchTheWeb` and
`Atmos3DTest` "precip drops match the web".

## Flight route in the 3D view (#1089, Phase A)

The briefing's climb / cruise / descent path (#1005) drawn in the scene, to see
how a flight fits the big pattern. One scene is one moment: the route is never
stitched across steps.

- **Data:** `GET /api/flights/{id}/packs/{ts}/route-3d` (`api/packs.build_route_3d`,
  mtime-keyed LRU) places the stored path on the route points with
  `flight_path.geo_samples`: `[lat, lon, alt_ft, time_s, dist_nm]` at every route
  point and profile sample, times scaled to the planned duration. No stored path
  (packs before #1005): no samples, a `note`. Clients interpolate between samples only.
- **Rules** (web `atmos3d/route.ts`, mirrored on iOS / Android; shared fixture
  `web/tests/fixtures/atmos3d/route.json`, written by
  `scripts/export_atmos3d_route_fixture.py`, drift-tested in `tests/test_route_3d.py`):
  opens on the step nearest departure, **ties go to the earlier step**; aircraft at
  the scene's valid time; samples more than **±1.5 h** from it toned down, but
  readable end to end (opacities under **Drawing**).
- **Drawing** (`layers/route.ts`): tube at true altitude on the same dipped paper as
  the clouds (`ctx.Y`), curtain to `ctx.ground`, and an **x-ray copy without depth
  test** — without it the route vanishes in cloud puffs and ×60 terrain. Tube
  radius scales with the route camera's distance, so short and long routes read
  the same at their own framing. Opacity, same on web (#1147), iOS
  and Android (#1148): near the scene's time tube 100 %, curtain 16 %; beyond
  ±1.5 h tube 65 %, curtain 10 % (was 25 % / 5 %, which lost most of a 5 h route). X-ray
  copy = tube opacity × 0.5 (was × 0.35), so 50 % near, about 33 % far.
- **Camera** (owner choices, 12-14, from a prototype on prod data): default
  "Route: side", square onto the route with departure on the left, **20° above the
  horizon**, the route at **1/3 of the view**, a route under **250 nm framed as a
  250 nm span** centred on it (weather around matters even for 96 nm EGTF→LFAT; no
  length limit). "Route: above" at 50°. Framing uses drawn heights: the pressure
  dip moves the floor ±14 units (a 1033 hPa high is half of FL310 at ×60).
- **Pressure dip off** by default with a route (the link's `syn.l3d` wins); kept on
  for the plain Synoptic view; the chip's × turns it back on (web). ×60 stays the default.
- **Coverage = the run it opens on, any kept run (#1142):** one rule on server
  (`atmos3d.departure_step`) and clients (web `departureStep`, iOS
  `Atmos3DChooser.nearDeparture`, Android `chooseStepNearDeparture`): the newest kept
  run with a step after +0 h within 1.5 h of departure, on its step nearest departure
  (ties earlier). For a past flight that is the last run before it left, so debriefs
  open for as long as the disk budget keeps the run. The shared route fixture's
  `departure` cases (written by the server's function) hold all four to it.
  `/route-3d` answers `atmos3d_kept_covered` (this rule) and keeps `atmos3d_covered`
  on the old rule (newest run only, also without +0 h so it never covers what the new
  field does not), because app versions before #1142 open on the
  newest run: widened, their button would open a past flight on another time. Their
  greyed-out button then says "Update the app…" (`atmos3d_note` fits whichever field
  a client reads: update / no longer kept / not there yet by departure vs now).
  Clients read `atmos3d_kept_covered ?? atmos3d_covered`. 60 s cache of every run's
  step times per model.
- **Web, past flight:** the time control follows the Hewson picker, whose snapshots
  are kept 48 h. When the newest Hewson run does not reach the departure, "Latest"
  becomes the kept run the route opens on (`routeRunSnapshot`): its Hewson snapshot
  if still there, else an entry made from the 3D run (`snapshotFrom3DRun`, labelled
  "· 3D" in the run picker; 2D says it is kept for 3D only). `syn.init` stays out of
  the URL, so a reload works the run out again. Upcoming flights are unchanged.
- **Entry:** "Weather around the route in 3D" on the briefing's cross-section →
  `maps.html?tab=synoptic&syn.mode=3d&syn.route=<flight>/<pack ts>`
  (`route3dMapUrl`). A chip shows "scene 09:00Z · aircraft at +0:40" with × to drop
  the route. `syn.hour` in the link wins over the departure step.
- **Not yet:** Phase B (time-correct wall under the route); a flight picker inside
  the Synoptic 3D view.

## 2D "Model relief" basemap and the linked switch (#1080)

A third 2D basemap (`syn.base=relief`, picker "Model relief"), **the Synoptic
default**, draws this ground flat on this projection, so 2D → 3D opens on the
same picture. The map is built straight in relief mode (`SynopticMap.init` with
`relief`: dark ground until the image and lines land, then one rebuild at the
exact view), never via the tile map, so no tiles are fetched for it; "Map"
(`syn.base=osm`) is one click away. Because every Synoptic visitor is on
relief, the idle 3D warm-up (chunk + one step, ~1 MB) runs for all of them.

- **Projection**: `makeReliefCrs` (`web/ts/visualization/relief-basemap.ts`), a
  Leaflet CRS that is `px` / `pz` in km. Its zoom scale is Web Mercator's at
  47°N, so `syn.view` (tracked on map and relief, not on charts) means about
  the same area on either. Zoom 3–7 (7 ≈ 20 px per 0.25° cell, as far as the Hewson grid is worth reading).
- **Ground**: one image over the wide frame (exact: the projection is linear in
  lat/lon), from node colours as the 3D paper's vertex colours: `ground.ts`
  holds `PAPER`, `groundColour`, `shadeFactor` and the line colours as plain
  functions (no three.js) that `layers/paper.ts` and 2D both use. Hillshade is
  the 3D one at the current `syn.vex` and terrain switch; the pressure dip is
  never drawn in 2D (it changes every hour). Lines (coast, borders, 5°
  graticule) from `atmos3d-basemap.json` as canvas polylines. Fronts take the
  3D colours with a pale halo, so they read on the dark ground.
- **Terrain**: `GET /api/atmos3d/terrain?model=` returns `zs` of the newest
  served run in 25 m steps (~30 KB JSON, cached per model and run in the
  process, `max-age` an hour since the URL names no run; a 404 is retried at the next relief draw), not a static file: building one needs model
  GRIB, and the served runs already carry it. No run → flat ground, said in the
  basemap line.
- **Switch** (`setSynopticMode`): 2D hands `reliefView()` (centre, visible
  width) to `Atmos3DView.enterFromAbove`; the scene opens straight overhead
  (`overheadOrbit`, `TOP_PH`, width from the 42° field of view) with
  `root.scale.y` (and wind) at 0, holds 450 ms once the step is drawn, then
  flies to the overview's angle while the scale eases to 1, so heights and the
  dip rise in one movement. Fog is pushed out while flat and far up. A pointer
  press cancels the tilt (heights still come in). Reduced motion: straight to
  the end state. Tiles and charts keep the old behaviour.
- **Return flight, 3D → 2D** (`returnToAbove`): the reverse of the tilt. The
  layers fade out in the reverse order of the reveal (the 2D map's front level
  stays), the heights ease flat and the camera flies straight over its target,
  north up by the shortest turn, at the width of the 2D map's nearest whole
  zoom level (`snapReliefWidthKm`), so the 2D map then opens on exactly that
  picture (no jump in scale). The switch waits for it (`synModeReturning`;
  mode clicks and camera input ignored meanwhile); at most `RETURN_MAX_MS`
  (4 s: the easing is per frame, ~1.4 s at 60 fps), at once with reduced
  motion or without WebGL. A 3D view opened later other than from above
  (`restoreHeights`) brings the heights and layers back.
- **Screen position, not box position**: the 3D box sits ~53 px higher on the
  page than the 2D map (the 2D-only controls wrap onto a second row), so the
  view is handed over in screen coordinates (`ScreenOffset`: centre offset
  and width of the arriving box, measured once it is shown). Each place keeps
  its spot on screen; only the frame edges move. Same on the way back.
- **Staged layers**: the overhead frame shows what the 2D map shows, the
  ground and the fronts; the other layers fade in as the heights rise
  (`REVEAL` / `revealFraction` in `step-data.ts`: isobars and H/L, then
  clouds, convection and precipitation, then levels, airports and wind), by
  scaling each material's own opacity (`fadeTree`, restored exactly at the
  end; additive lightning glows left alone).
- **Flat-frame z-fighting**: flattened, the Europe ground and the wide frame
  under it share a height; the wide frame's material has a polygon offset so it
  always draws behind (no streaks in the overhead frame).
- **Fronts at the handover**: 2D draws one level's gated fronts, 3D every
  level with the bands between them (which flatten into wide ribbons), so the
  flat frames keep only the 2D map's level (`frontKeep`; none when fronts are
  off) and the other levels and bands come in with the heights
  (`frontsOther` in `REVEAL`). Still different: the gate (2D's picker, 3D's
  server one), and at +0 h 3D shows +3 h (no +0 h in 3D).
- **Linked view on open**: a link naming relief builds the map at the linked
  view (set afterwards, Leaflet pans by whole pixels and the centre drifts).
- **Warm-up**: on relief, an idle callback imports `dist/atmos3d.js` and calls
  its `warm()` (manifest and step into the module-level cache the view uses),
  so the first switch has no pause. Map and chart users still never load it.
- **The empty corner (#1086)**: the Europe ground drops its quads where the
  Europe `msl` is nodata, so the darker pressure-only wide frame shows there,
  as outside the grid; isobars there come from the wide frame
  (`cellDrawnByInner` replaces `cellInside` for the skip); wind particles
  re-draw a seed up to 8 times to land where there is wind; sheets, clouds,
  precipitation and towers already skip NaN. The Overview preset was left as
  it was: 71.5°N projects inside the frame (y ≈ 0.66 at 16:9, ~350 units
  from the camera, inside the fog), so Tromsø shows without re-framing.
- Alignment is tested numerically (`relief-basemap.test.ts`: a three.js camera
  at the handover orbit puts coast points within 2 px of the 2D map). Checked
  once by screenshots (headless SwiftShader, 1440×900): coast lines of the 2D
  map and the held overhead frame match within 1 px in window coordinates.


## Retention budget and talk fixtures

**Retention.** `purge_old_runs` always keeps runs whose init is within
`RETENTION_HOURS` (48 h). With `WB_ATMOS3D_KEEP_GB` set (decimal GB, all models
together, split evenly per model), complete runs older than that are kept newest
first while the model's runs, the window's included, fit its share. The first run
that does not fit and every older one go, so the history has no gaps. Partial runs
never outlive the window. Measured on prod (12-23, before the #1162 cloud levels: 118 MB and ≈ 21 days with them): **98 MB raw a run**, two runs
(00Z, 12Z) a day for each of two models, so ~392 MB a day: 10 GB ≈ 25 days, what
prod keeps (owner's choice, 12-23); 24 GB would be ≈ 61. Set it on
the serving box (the droplet ingests and purges). A builder (mini) without it keeps
48 h. `chooseStep` takes the newest run that covers a valid time; since #1142 the
route view opens past flights on these older runs (see the route section). The NAS archive (`backup-atmos3d-archive.sh`) keeps every run gzipped
regardless.

**Talk fixtures.** `python -m weatherbrief.atmos3d export-fixture --model icon
--init … --hours 9,12,15 [--archive RUN.tar.gz] [--flight ID --pack TS]
[--airports] --out DIR` writes a static directory: `fixture.json`,
`<model>/manifest.json` (the API's manifest answer, this run and these hours),
`<model>/fHHH.a3d` byte for byte, `route-3d.json` (`build_route_3d` on the
pack, no viewer check: operator tool), `airports/HHH.json` (the forecast map at
each valid time, best effort: the snapshot rows are pruned eventually). Run it
where the run, the DB and the pack are: the prod container, or locally after
`import_flight.py` with a run from the NAS archive. `--chart-fronts
dwd:<cycle>/<chart>,metoffice:<cycle>/<chart>` adds `chart-fronts/<source>-<cycle>-<chart>.geojson`
(the API's `/fronts` answer, `served_chart_fronts`, from `DATA_DIR`'s chart cache),
listed under `chart_fronts` in `fixture.json`; a chart not in the cache fails the
export, one more than 3 h from every step only gets a note. The export builds in a
`.<out>.export-<pid>` sibling and swaps it in only once complete, so a failed
export keeps the previous fixture; an existing non-empty `--out` without
`fixture.json` is refused rather than wiped.

The web side reads it through `Atmos3DSource` (`loader.ts`: `apiSource` /
`fixtureSource`): `Atmos3DViewOptions.fixtureBase` switches the manifest, steps
and airports to static paths (manifests are cached per source). The standalone
page `atmos3d-embed.html` (`ts/atmos3d-embed-main.ts`, bundle
`dist/atmos3d-embed.js`) takes `?fixture=<dir>&hour=&layers=&route=0&hud=0&cam=&basemap=` (`hud=0`: no layer bar, hour bar centred, for slides),
draws hour buttons for the fixture's hours, sets the route, and posts
`wb-embed:ready` (with the starting `cam`) / `wb-embed:error`, answering
`wb-embed:hour` (camera kept), `wb-embed:camera` (fly there; jump under reduced
motion) and `wb-embed:camera-get` (answered by `wb-embed:camera`), only from the
parent frame.

**Chart fronts on the talk page (#1128).** `&chartFronts=<url>` (relative to the
page) or the message `wb-embed:chart-fronts {url}` (`null` removes) draws one DWD /
Met Office fronts file through `view.setChartFronts`, as the Maps page does, with no
reload; the last ask wins (token). Read by `parseChartFrontsFile`
(chart-fronts-adapter, shared with `fetchChartFronts`), which keeps only well-formed
lines and accepts the raw saved file too: no `label`/`attribution` there, so the
label is read off the `source` sentence and the sentence is the credit. The credit
line (`chartFrontsCreditLine`, `#a3d-embed-credit`, plain text) stays with `hud=0`
because the licence asks for it. No time gate: the caller picks the chart; a chart
more than `CHART_FRONT_MAX_GAP_H` from the step only warns in the console. A file
that fails clears the layer with a warning and posts `wb-embed:chart-fronts-failed
{url, message}`, never `wb-embed:error`; a failure already superseded by a newer ask
only warns in the console. The file must be on an origin the page's CSP `connect-src`
allows (itself or `*.flyfun.aero` on weather.flyfun.aero). `wb-embed:ready`
carries `chartFronts` (the url drawn, or null). No licence check either: Met Office
lines in a public talk need its permission, the embedder's job (the export prints a
reminder). Parsing needs only a `features` list, not `type`: the Maps e2e mocks send
`{features: []}`.

**Camera strings (#1114, `camera.ts`).** `cam` is a preset name (any case) or
`lat,lon,widthKm,heading,tilt[,altKm]`: the target, the width visible there,
`Orbit.th` and `Orbit.ph` in degrees (0/0 = from the south, straight down), the
target's real height at the page's vertical exaggeration. Chosen over raw
`Orbit` numbers because it holds across window sizes (the width is kept, the
distance follows the aspect) and reads as a place; the projection is fixed, so
it holds across fixtures too. Rounded to 0.001°, 0.1 km, 0.1°, 10 m:
`formatCam(camOrbit(x))` is stable, so copy, reload, copy gives the same string.
A preset this step lacks (`Route: side` with `route=0`) or a bad value keeps the
default camera with a `console.warn`. The URL `cam` is applied after the step
and the route, with a jump, and replaces the fly to "Route: side". `C` in the
embed page (not the app's 3D view) copies `cam=…`, with a toast that shows it
selectable when the clipboard is refused (the iframe needs
`allow="clipboard-write"`). A finished camera flight lands exactly on its goal
(the ease stops within 1e-3) so a value read back is the one asked for, and
turns the short way (`fly` shifts the goal heading by whole turns, since `th`
winds freely). An overhead camera (`TOP_PH`) is written back as tilt `0`.

The embed page's paths are all
relative: a talk copies the page, the bundle, `geo/atmos3d-basemap.json` and
fixtures into one folder and serves them from its own origin, no sign-in.
It must call `view.setActive(true)` (the render loop), as `maps-main` does.
