# 3D atmosphere snapshot (server side of the 3D Synoptic view)

> Status: P1 built (#1071, part of #1070); ICON-EU added (#1077). The web 3D
> mode that reads it is P2 (#1072). Build plan and P0 findings:
> [plans/synoptic-3d.md](./plans/synoptic-3d.md). Meteorology rules:
> [meteorology-decisions.md §96](./meteorology-decisions.md), ICON's §97.

## Purpose

One compact binary file per model step (0–117 h every 3 h, the Hewson steps;
models `ecmwf` and `icon`, `frame.MODELS`)
holding everything the 3D scene draws: pressure (Europe and a wide frame), H/L
centres, model ground, freezing and −10 °C levels, cloud cover / phase / icing
proxy on 10 levels, wind on 6, precipitation rates and type, 700 hPa omega,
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
    lacks from DWD) + hewson/icon NPZ → <DATA_DIR>/atmos3d/icon/<init>/…
  rsync --delete <DATA_DIR>/atmos3d/ → droplet:$HOST_ATMOS3D_INBOX
droplet: run_atmos3d_ingest_loop (scheduler.py, every 10 min)
  inbox.ingest_inbox → <DATA_DIR>/atmos3d/<model>/<init>/ (whole run, one rename)
  GET /api/atmos3d/manifest?model= · GET /api/atmos3d/step?model=&init=&hour=
```

No droplet fallback build: the scene shows the newest ingested run with its
init stamped. A dev box can run `build` itself (it only needs ECMWF files).

## Code (`src/weatherbrief/atmos3d/`)

| Module | Role |
|---|---|
| `frame.py` | Europe lattice 35–59.5°N × 17.5°W–39.5°E (99 × 229), wide 35–72°N × 45°W–40°E (149 × 341), levels, steps, 48 h retention |
| `fields.py` | a1/a2 on the Europe lattice via `hewson.grib_source.read_lattice_vars` |
| `icon.py` | ICON-EU: run choice, file plan + download into the GRIB cache, native fields on the lattices, `degm10l`, temperature phase, `WW` → ptype |
| `heights.py` | model ground (`decode.model_surface_height_m_grid`), sentinels, AGL→MSL |
| `rates.py` | `cp`/`tp` rates over the real step gap |
| `clouds.py` | phase, icing proxy, the stored phase byte |
| `centres.py` | H/L finder |
| `convection.py` | towers through the native firing gate |
| `fronts.py` | Hewson lines per level (`hewson.fronts.snapshot_front_lines`), heights, links, symbols |
| `wide_msl.py` | wide `msl` from ECMWF open data, ECPDS Europe+Nordic fallback |
| `encode.py` | the `.a3d` format |
| `build.py` | run discovery, `Scene` (one step, model-agnostic) → `encode_scene`, process pool, manifest, purge |
| `inbox.py` | validated ingest |
| `cli.py` | `build`, `ingest`, `list`, `inspect` |

Library pieces added for it (reuse them, don't copy): `read_native_field_on_lattice`
(a one-field ICON file at the nearest native cell, optionally partial) and
`icon_grid.lattice_nearest_cells` (#1077), `read_lattice_vars`
(any vars, pressure or single level; `read_lattice_fields` is now a call of
it), `model_surface_height_m_grid` (parity-tested against the scalar), and
`hewson/fronts.py` (`snapshot_front_lines`, `front_features`,
`load_cached_terrain_mask`), which the 2D `/api/hewson-map/fronts` endpoint
also calls, so the two can never draw different fronts.

## Format (`fHHH.a3d`)

`b"A3D1"`, u32 header length, header JSON (space-padded to 4 bytes), then the
arrays, little-endian, each 4-byte aligned. Physical value = `q * scale + add`,
`q == nodata` is none. Header: model, init, valid, step, frame, levels,
`arrays` specs, `centres`, `towers`, `fronts` (`levels → lines` with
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

Size, measured on the first real run (ECMWF 2026-12-12 00Z, Mac mini):
~1.3 MB raw and **308–346 KB gzipped per step** (target ≤ 300 KB), 13.3 MB
per run gzipped; build 50–85 s, ~375 MB RSS. `python -m weatherbrief.atmos3d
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

- **Europe lattice stops at 59.5°N** although P0 saw the delivered grid reach
  60°N: #911 found 59.5. 59.5 is inside both, and the reader refuses any grid
  that does not hold every lattice point, so a domain change fails loudly.
- **Wide `msl` from ECMWF open data** (decision A, CC-BY-4.0), fetched by
  byte range from the AWS mirror (`WB_ATMOS3D_OPEN_DATA_BASE` overrides).
  Its index entry must name the same date/time/step as the ECPDS run, else it
  is not used. The bucket answers 503 SlowDown under bursts: 5 attempts with
  backoff. Fallback: a1 Europe + Nordic, nodata elsewhere, header says
  `ecpds-europe+nordic`.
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
  the predecessor's accumulations included. A pinned `--init` is used as
  given; otherwise the newest 00Z/12Z run published ≥ 5 h ago whose f117 is
  up (HEAD probe, two cycles back). Only 00Z/12Z, like ECMWF and the ICON
  Hewson snapshots, so fronts exist and the two models share inits. Rules
  that differ (phase from temperature, no icing proxy, partial wide `msl`):
  §97. The header says so (`rules.phase`, `rules.icing_proxy: false`,
  `provenance.source`, `provenance.wide_msl: "icon-eu"`).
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
- ICON files live in the GRIB cache, whose TTL is 12 h of file age: build a
  run soon after downloading it (the node runs it right after the Hewson
  precompute). Each worker loads the ICON grid (~12 MB) once.
- The inbox walks every model of `frame.MODELS`; a run must name the model of
  the directory it sits in, so an ICON run under `ecmwf/` is rejected.
