# Interpreting model clouds: research and ideas

**Date:** 2026-12-22 · **Status:** research note, nothing implemented.

**Decision (2026-12-22): only ideas 1 and 2 are being pursued for now.**
Idea 1 is to be built as an optional view, with today's view as the default;
idea 2 is an offline test first. The others are recorded here, not planned.

| # | Idea | From | Status |
|---|---|---|---|
| 1 | Corridor cloud on the cross-section (20 / 30 km) | DWD | **#1131, built** ([cloud-corridor.md](../cloud-corridor.md)) |
| 2 | ICON cloud layers from native levels | our own code reading | **#1132**, collecting |
| 3 | Descriptive layer labels | Wang et al. | not planned |
| 4 | Flat deck vs cumulus hint (EIS) | ECMWF IFS | not planned |
| 5 | Chance of a clear gap through several layers | COSP sub-columns | not planned |

## The problem

Models publish physical quantities on a grid (cover, water, ice), not "a layer
of stratocumulus from 3,000 to 5,000 ft". Amount, edges, joining of layers and
type are all interpretation, so apps reading the same run can differ.

A cover of 50 % is an average over a grid box (about 9 km ECMWF, 6.5 km
ICON-EU, 2 km ICON-D2). It can be scattered cumulus or a solid deck over half
the box, and it is not a probability of cloud.

## What we do today

- Layers come from the model's cover per level (`cc` / `clc`), grouped by
  FEW / SCT / BKN / OVC at 12.5 / 25 / 50 / 87.5 %, with interpolated edges
  (`analysis/sounding/clouds.py`). HRRR uses condensate above 1e-7 kg/kg.
  Dewpoint depression is the selectable alternative.
- Values are taken at the route: ICON-EU interpolated, ICON-D2 nearest cell.
- We do not name cloud types. Convection is classified by avoidability
  (isolated, scattered, widespread, organized, embedded).

## What others do

**DWD cross-section** [1] (dated July 2019, may have changed). At each route
point, cloud is the *maximum* on a line 15 km either side of track; icing is
the worst case of about 5 grid points in the same corridor. Not stated: whether
this is done per height, which cloud field is used, or why 30 km. It reduces
misses from small position errors, and overstates broken cloud.

**ECMWF ceiling and base** [2]. Cloud base: first model level with 1 % cover
and 1e-6 kg/kg condensate. Ceiling: 50 % cover. Our values can differ from
theirs for this reason alone.

**ECMWF stratocumulus vs cumulus** [2]. See idea 4.

**ICON `CLC`** [3]. The manual describes the `TQx_DIA` fields as including
sub-grid turbulence and convective detrainment, and as consistent with `CLC`.
`QC` is documented separately from the diagnostic `QC_DIA`.

**Per-box classification**, Hansen et al. [4]. Ice, liquid, drizzle/rain, etc.
from temperature, dewpoint and hydrometeors, 1e-7 kg/kg threshold. Matched
observations 84.6 % for clear sky and 75.3 % for ice. **Withdrawn preprint.**

**Naming layers**, Wang et al. [5]. Base, top, thickness, liquid path, ice path
and precipitation matched to 9 types. **Conference abstract, no accuracy given.**

**Sub-columns**, COSP [6]. Splits a box into many clear-or-cloudy columns that
respect the overlap assumption, for comparison with satellites.

**Machine learning**, Kuma et al. [7]. WMO types from radiation fields at 2.5°,
daily mean: far too coarse for a route.

## Ideas

### 1. Corridor cloud (#1131)

Worst case plus the share of the corridor that is cloudy, drawn behind on-route
cloud. Width in km, not cells: five cells is ~45 km on ECMWF and ~11 km on
ICON-D2. Display only, because a maximum fed to advisories would grade more
flights amber or red. Once pilots have used it, decide whether to change the
default or make it a profile option.

### 2. ICON native levels (#1132)

Drawn layers are built after resampling to 25 hPa levels (~700 ft low down,
lowest 1000 hPa), so thin low stratus could fall between levels. Unmeasured.

**Test in progress (2026-12-22).** DWD keeps a run for about a day, so no past
morning can be fetched: `scripts/icon_native_cloud_compare.py` collects
forward (LaunchDaemon on the mini, 10:15 and 14:15Z, 00Z run, valid 06Z and 09Z, ICON-EU levels 45-74 and
ICON-D2 30-65 at the watchlist airports, plus METARs), then `score` builds both
layer sets with `build_nwp_cloud_layers_from_fraction` and scores "ceiling
below 1,500 ft" against the METAR, with DWD's `CEILING` as a third answer.
Heights for both come from HHL, so the only difference is vertical sampling.
Registered in `scripts/ops/experiments.toml` (`icon-native-low-cloud`).
Running `collect` again fills only the missing steps. METARs are asked for by
valid time in small batches, because aviationweather.gov silently cuts every
answer at 400 reports. The score also has a table limited to stations within
60 m of the model terrain, since the two bases have different zero heights.
Clear mornings are counted per country (ICAO prefix, 10+ stations, at most 2 %
low): somewhere in Europe is always low in winter, so the whole area never is.

What the code already shows, before any data:

- Nothing below the 1000 hPa level is seen on pressure levels: at QNH 1036 that
  level is ~950 ft up, so stratus under it is missed or its base reads high.
- Resampling also moves a deck's base: a clear level and a cloudy one 700 ft
  apart put the base halfway, a few hundred feet off either way.
- `_derive_clc_cloud_layers` (decode.py, the native band scan that fills
  missing band base/top) drops cloud found on one level only: base and top
  coincide and the band check skips it. Confirmed by a direct call; not fixed,
  since it only fills gaps and the test decides what replaces it.

### 3. Descriptive layer labels

"Thin, liquid, under an inversion" or "deep, icy, precipitating", from data we
already have. Says what the cloud is like without claiming a genus.

### 4. Flat deck vs cumulus hint

ECMWF uses estimated inversion strength (EIS, Wood & Bretherton 2006 [8])
inside its boundary-layer scheme. When the surface is heating the air and cloud
is present: EIS > 7 K is treated as stratocumulus (well mixed, shallow
convection off), EIS < 7 K as shallow cumulus (shallow convection on).

    EIS = (θ700 − θsurface) − Γm850 × (z700 − LCL)

θ is potential temperature, Γm850 the moist-adiabatic θ gradient at 850 hPa.
The formula is written from general knowledge: [8] could not be opened, so
check it there before implementing. The 7 K rule was read directly in [2].

Cautions before using it:

- 7 K is an internal model switch, not a validated classifier for pilots.
- It applies only to cloud in an unstable boundary layer: not to stable
  night-time stratus, frontal cloud or mid / high cloud.
- It needs care over high ground, where 700 hPa is close to the surface.
- Validate against observations first. The share from idea 1 is a useful
  second signal: patchy suggests cumulus, uniform suggests a deck.

### 5. Chance of a clear gap

Sub-columns across several layers. Two 50 % layers cover 50 % if aligned, 75 %
if random, 100 % if complementary, so the answer depends on the overlap
assumption. Largest effort, hardest to explain.

## Sources

This was a targeted search, not a full review. [7] was read through a summary
and [8] only through search excerpts and its description in [2].

1. DWD, Vertikalschnitte (Cross-Sections), July 2019: https://www.dwd.de/DE/fachnutzer/luftfahrt/download/produkte/cross_section/cross_section_download.pdf?__blob=publicationFile&v=7
2. ECMWF, IFS Documentation Cy47r1 Part IV, 2020 (boundary-layer scheme §3.3.1): https://www.ecmwf.int/sites/default/files/elibrary/2020/81189-ifs-documentation-cy47r1-part-iv-physical-processes_1.pdf
3. DWD, ICON Database Reference 2.5.7, 2026 (§6.1): https://isabel.dwd.de/DWD/forschung/nwv/fepub/icon_database_main.pdf
4. Hansen et al., 2018: https://gmd.copernicus.org/preprints/gmd-2018-259/
5. Wang et al., EGU 2019: https://meetingorganizer.copernicus.org/EGU2019/EGU2019-2837.pdf
6. Bodas-Salcedo et al., BAMS 2011: https://atmos.uw.edu/~roj/nobackup/publications/Bodas-Salcedo_et_al_BAMS_2011_COSP_simulator.pdf
7. Kuma et al., ACP 2023: https://acp.copernicus.org/articles/23/523/2023/
8. Wood & Bretherton, J. Climate 2006: https://www.aoml.noaa.gov/ftp/pub/phod/pub/sklee/articles/ccsm/wood_bretherton_2006_jcl.pdf
