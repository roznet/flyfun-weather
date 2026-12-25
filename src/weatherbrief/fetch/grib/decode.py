"""GRIB2 decoding and spatial interpolation.

The hot paths (ECMWF a1/a2, ICON-EU/D2 model levels) read messages directly
with eccodes via ``grib_reader`` (#674); the others still use cfgrib + xarray.

Decodes concatenated GRIB2 bytes into xarray Datasets, then interpolates
to specific route point coordinates.

Handles two categories of GFS variables:
1. Pressure-level variables (CLWMR/ICMR) — one value per pressure level per point
2. Cloud diagnostic variables (LCDC, PRES cloud layers, etc.) — one scalar per point
"""

from __future__ import annotations

import logging
import math
import tempfile
import warnings
from pathlib import Path
from typing import NamedTuple

# Silence xarray FutureWarning about combine compat default change (cfgrib trigger)
warnings.filterwarnings(
    "ignore",
    message="In a future version of xarray the default value for compat",
    category=FutureWarning,
)

logger = logging.getLogger(__name__)

# Variable name mapping: GFS shortName → our field names
# GFS uses "clmr" (Cloud Liquid water Mixing Ratio), cfgrib may report
# either the shortName or parameterName depending on version.
_VAR_MAP = {
    "clmr": "cloud_liquid_water_kg_kg",
    "clwmr": "cloud_liquid_water_kg_kg",  # alias
    "icmr": "ice_mixing_ratio_kg_kg",
    "qc": "cloud_liquid_water_kg_kg",     # ICON-EU cloud liquid water
    "qi": "ice_mixing_ratio_kg_kg",       # ICON-EU cloud ice
    "clc": "cloud_area_fraction_pct",     # ICON-EU cloud area fraction (0–100%)
    # PRECIPITATING hydrometeors (#530) — ICON-D2 only on the DWD feed; EU
    # publishes qc/qi/qv and nothing else. Distinct from qc/qi, which are the
    # SUSPENDED cloud species: qr/qs/qg are what is actually falling, which is
    # what precipitation-phase classification and supercooled-rain detection
    # need. Field names are deliberately model-agnostic — Météo-France AROME
    # publishes the same ICE3 species (crwc/cswc/graupel), so #529 can feed
    # these exact fields and every consumer stays unchanged.
    "qr": "rain_water_kg_kg",             # ICON-D2 rain water
    "qs": "snow_water_kg_kg",             # ICON-D2 snow
    "qg": "graupel_water_kg_kg",          # ICON-D2 graupel
    "crwc": "rain_water_kg_kg",           # AROME rain water (#529)
    "cswc": "snow_water_kg_kg",           # AROME snow water (#529)
    "clwc": "cloud_liquid_water_kg_kg",   # ECMWF IFS cloud liquid water content
    "ciwc": "ice_mixing_ratio_kg_kg",     # ECMWF IFS cloud ice water content
    "cc": "cloud_area_fraction_pct",      # ECMWF IFS cloud cover (0–1 fraction, ×100 in decode)
}

# Extended variable map for ECMWF full sounding replacement (Phase 3).
# raw_ prefix indicates unit conversion is needed before building PressureLevelData.
_ECMWF_FULL_VAR_MAP = {
    **_VAR_MAP,
    "t": "raw_temperature_k",
    "r": "raw_relative_humidity_pct",
    "q": "raw_specific_humidity_kg_kg",
    "u": "raw_u_wind_m_s",
    "v": "raw_v_wind_m_s",
    "z": "raw_geopotential_m2_s2",
    "gh": "geopotential_height_m",  # Delivered on every pressure level post-amendment (gpm ≈ m).
    "w": "vertical_velocity_pa_s",
}

# Extended variable map for ICON-EU full sounding replacement.
# ICON uses "qv" for specific humidity (vs ECMWF's "q").
# "fi" (geopotential) is NOT available on model levels from DWD — only pressure levels.
_ICON_FULL_VAR_MAP = {
    **_VAR_MAP,
    "t": "raw_temperature_k",
    "qv": "raw_specific_humidity_kg_kg",
    "u": "raw_u_wind_m_s",
    "v": "raw_v_wind_m_s",
    "w": "raw_w_m_s",  # Physical vertical velocity (m/s, upward positive)
}

# Extended variable map for the HRRR full sounding replacement (#457).
# Everything is direct: DPT (no Magnus derivation), HGT (no hypsometric
# fallback), VVEL already in Pa/s (no omega conversion).
#
# ``unknown`` → ice mixing ratio: HRRR names its pressure-level ice field
# CIMIXR (an NCEP-local parameter), which eccodes has no shortName for —
# cfgrib decodes it as ``unknown`` (verified against the live bucket,
# 2026-07-26 12z). Mapping ``unknown`` is safe ONLY because this map is used
# exclusively on our own byte-ranged downloads, where CIMIXR is the single
# planned variable without an eccodes mapping. The icmr/cimixr aliases keep
# the map working if a future eccodes release learns the parameter.
_HRRR_FULL_VAR_MAP = {
    "clmr": "cloud_liquid_water_kg_kg",
    "clwmr": "cloud_liquid_water_kg_kg",
    # Precipitating species (#411 step 3), optional like the condensates.
    "rwmr": "rain_water_kg_kg",
    "snmr": "snow_water_kg_kg",
    "grle": "graupel_water_kg_kg",
    "unknown": "ice_mixing_ratio_kg_kg",  # CIMIXR — see note above
    "icmr": "ice_mixing_ratio_kg_kg",
    "cimixr": "ice_mixing_ratio_kg_kg",
    "t": "raw_temperature_k",
    "dpt": "raw_dewpoint_k",
    "r": "raw_relative_humidity_pct",
    "u": "raw_u_wind_m_s",
    "v": "raw_v_wind_m_s",
    "w": "vertical_velocity_pa_s",
    "gh": "geopotential_height_m",
}

# Cloud diagnostic field mapping: (cfgrib_shortName, cfgrib_typeOfLevel) → field_name
# cfgrib uses avg_ prefix for time-averaged stepType variables.
# Field names use a flat namespace for build_cloud_diagnostics().
_CLOUD_DIAG_FIELD_MAP: dict[tuple[str, str], str] = {
    # Cloud cover percentages (instant)
    ("lcc", "lowCloudLayer"): "low_cover_pct",
    ("mcc", "middleCloudLayer"): "mid_cover_pct",
    ("hcc", "highCloudLayer"): "high_cover_pct",
    ("tcc", "atmosphere"): "total_cover_pct",
    ("tcc", "convectiveCloudLayer"): "convective_cover_pct",
    ("tcc", "boundaryLayerCloudLayer"): "boundary_cover_pct",
    # Cloud cover percentages (time-averaged fallbacks)
    ("avg_lcc", "lowCloudLayer"): "low_cover_pct",
    ("avg_mcc", "middleCloudLayer"): "mid_cover_pct",
    ("avg_hcc", "highCloudLayer"): "high_cover_pct",
    ("avg_tcc", "atmosphere"): "total_cover_pct",
    ("avg_tcc", "convectiveCloudLayer"): "convective_cover_pct",
    ("avg_tcc", "boundaryLayerCloudLayer"): "boundary_cover_pct",
    # Convective ingredients (#566). `pressureFromGroundLayer` is the same
    # typeOfLevel HRRR's CAPE/CIN already decode under, so the two models now
    # agree on both the parcel and the key.
    ("cape", "pressureFromGroundLayer"): "ml_cape_jkg",
    ("cin", "pressureFromGroundLayer"): "ml_cin_jkg",
    # kg/m2/s, instantaneous — converted to mm/h by _kg_m2_s_to_mm_h.
    #
    # The idx name is CPRAT but cfgrib names the decoded variable `cpr`
    # (paramId 260033, "Convective precipitation rate"), verified by decoding
    # a live gfs.20260930/00z f006 message with eccodes 2.49 (#585). Keyed on
    # `cprat` alone, as #566 shipped it, the field matched nothing and
    # nwp_conv_precip_mm_h stayed NULL for every GFS row. The averaged twin
    # ALSO decodes as `cpr` (stepType=avg, no `avg_` prefix), so the two cannot
    # be told apart here; the idx selection keeping only the instantaneous
    # message is what guarantees which one arrives. `cprat` is kept as an
    # alias for older eccodes tables.
    ("cpr", "surface"): "conv_precip_rate_kg_m2_s",
    ("cprat", "surface"): "conv_precip_rate_kg_m2_s",
    ("avg_cprat", "surface"): "conv_precip_rate_kg_m2_s",
    # Cloud boundary pressures (Pa) — mostly time-averaged in GFS
    ("pres", "convectiveCloudBottom"): "convective_base_pa",
    ("pres", "convectiveCloudTop"): "convective_top_pa",
    ("avg_pres", "lowCloudBottom"): "low_base_pa",
    ("avg_pres", "lowCloudTop"): "low_top_pa",
    ("avg_pres", "middleCloudBottom"): "mid_base_pa",
    ("avg_pres", "middleCloudTop"): "mid_top_pa",
    ("avg_pres", "highCloudBottom"): "high_base_pa",
    ("avg_pres", "highCloudTop"): "high_top_pa",
    # Instantaneous pressure fallbacks
    ("pres", "lowCloudBottom"): "low_base_pa",
    ("pres", "lowCloudTop"): "low_top_pa",
    ("pres", "middleCloudBottom"): "mid_base_pa",
    ("pres", "middleCloudTop"): "mid_top_pa",
    ("pres", "highCloudBottom"): "high_base_pa",
    ("pres", "highCloudTop"): "high_top_pa",
    # Cloud top temperatures (K) — time-averaged
    ("avg_t", "lowCloudTop"): "low_top_temp_k",
    ("avg_t", "middleCloudTop"): "mid_top_temp_k",
    ("avg_t", "highCloudTop"): "high_top_temp_k",
    # Instantaneous temperature fallbacks
    ("t", "lowCloudTop"): "low_top_temp_k",
    ("t", "middleCloudTop"): "mid_top_temp_k",
    ("t", "highCloudTop"): "high_top_temp_k",
    # Cloud ceiling height (gpm)
    ("gh", "cloudCeiling"): "ceiling_gpm",
}

# ICON-EU single-level cloud diagnostic field mapping.
# ICON reports heights in meters (not gpm like GFS).
# cfgrib shortName → internal field name
_ICON_CLOUD_DIAG_FIELD_MAP: dict[str, str] = {
    "ceiling": "ceiling_m",
    "ceil": "ceiling_m",       # cfgrib shortName alias
    "hbas_con": "convective_cloud_base_m",
    "htop_con": "convective_cloud_top_m",
    "clcl": "low_cover_pct",
    "clcm": "mid_cover_pct",
    "clch": "high_cover_pct",
    "clct": "total_cover_pct",
    "cape_ml": "ml_cape_jkg",   # J/kg, mixed-layer CAPE (#283)
    "cin_ml": "ml_cin_jkg",     # J/kg, mixed-layer CIN (#283)
    # Convective rain, kg/m² ≡ mm, ACCUMULATED since init (#421). The near-
    # equivalent of ECMWF `cp`, but already mm (no ×1000). The rate is
    # de-accumulated in the ICON enrichment loop (the only place that knows the
    # previous step), so build_icon_cloud_diagnostics stays unaware of it.
    #
    # DWD's RAIN_CON product decodes under cfgrib shortName `crr` (paramId
    # 228218, "Convective rain rate") — NOT `rain_con`. Despite the "rate" name
    # eccodes attaches, the stored values are the accumulated field (verified
    # against real 20260716_12z GRIB: monotonically increasing across forecast
    # hours), so the de-accumulation is correct. This map is keyed on the
    # lowercased cfgrib var name (see decode_icon_eu_cloud_diag_per_point), so
    # the key MUST be `crr` for the field to be picked up at all.
    "crr": "conv_rain_kg_m2",
    # Parameterized-convection diagnostics, ICON-EU only (#530).
    #
    # SHORTNAME CAVEAT — these two could NOT be verified against a live GRIB
    # message (no eccodes/feed access at implementation time), and DWD's
    # products routinely decode under a name that is not the product name:
    # RAIN_CON arrives as `crr` above, and HRRR's CIMIXR arrives as `unknown`.
    # The product names are mapped (the same spelling that already works for
    # cape_ml/cin_ml, so DWD's local table names do reach cfgrib here) plus one
    # near variant for LPI. Deliberately NO bare `cape`/`lpi` fallback: a
    # generic key risks colliding with cape_ml in the flat raw dict, and a
    # WRONG value silently attributed to the convective scheme is worse than
    # no value. If the live name is none of these the fields stay None —
    # ordinary missing-data semantics, already handled everywhere downstream.
    # Confirm against a real message before anything grades on them.
    "lpi_con_max": "lpi_con_max_j_kg",   # J/kg, max over the output interval
    "lpi_con": "lpi_con_max_j_kg",
    "cape_con": "conv_cape_jkg",         # J/kg, convection scheme's own CAPE
}

# ECMWF single-level (a1) field mapping.
# Combines cloud diagnostics (consumed by build_ecmwf_cloud_diagnostics) and
# the surface variables consumed by build_ecmwf_surface_snapshot for the
# standalone verification pipeline.  Each builder picks only the keys it
# cares about, so adding entries here is non-invasive.
# cfgrib shortName → internal raw field name.
_ECMWF_CLOUD_DIAG_FIELD_MAP: dict[str, str] = {
    # Cloud diagnostics (used by build_ecmwf_cloud_diagnostics).
    # DATUM: ECMWF ceil/cbh/hcct/deg0l/blh are all metres ABOVE GROUND (AGL),
    # confirmed against eccodes names + the ECMWF Parameter DB — NOT MSL. See
    # issue #441 finding #3 (datum normalization for airport-vs-en-route use is
    # a separate follow-up; these are AGL as delivered).
    # "No cloud" is a bitmap-missing (NaN) cell in real a1 data, not a literal
    # 9999 (checked on the 20261004_12z a1, commit 0369671b); the 9999 guard
    # is defensive. See _agl_m in build_ecmwf_cloud_diagnostics.
    "ceil": "ceiling_m",                   # meters AGL (ceil/cbh stay AGL)
    "cbh": "cloud_base_height_m",          # meters AGL
    # hcct feeds convective_top_ft, which is graded on MSL flight-level
    # thresholds (FL120/200/280/380) — normalized to MSL like deg0l (#807).
    "hcct": "convective_cloud_top_m",      # meters AGL as delivered → MSL
    # deg0l is AGL as delivered, but unlike ceil/cbh it feeds a field
    # (NWPCloudDiagnostics.freezing_level_ft) that every OTHER writer fills
    # with MSL. build_ecmwf_cloud_diagnostics normalizes it (#487).
    "deg0l": "freezing_level_m",           # meters AGL (geometric height above ground, not MSL)
    # Native diagnosed boundary-layer height (#540). Metres AGL, bulk-Richardson
    # based — the same normalization story as deg0l, and normalized the same way
    # in build_ecmwf_cloud_diagnostics.
    "blh": "boundary_layer_height_m",      # meters AGL
    # Native convective realization + stability (#283 Phase 2, delivered in a1).
    "cp": "conv_precip_m",                 # m water equiv, ACCUMULATED since init
    "kx": "k_index_c",                     # °C (K-index)
    "totalx": "total_totals_c",            # °C (Total Totals)
    "mlcape100": "ml_cape_jkg",            # J/kg (mixed-layer CAPE, lowest 100 hPa)
    "mlcin100": "ml_cin_jkg",              # J/kg (mixed-layer CIN, lowest 100 hPa)
    "lcc": "low_cover_frac",               # 0–1 fraction, ×100 during build
    "mcc": "mid_cover_frac",               # 0–1 fraction, ×100 during build
    "tcc": "total_cover_frac",             # 0–1 fraction, ×100 during build
    "hcc": "high_cover_frac",              # 0–1 fraction, ×100 during build
    # Surface variables (used by build_ecmwf_surface_snapshot)
    "t2m": "temperature_2m_k",             # K
    "d2m": "dewpoint_2m_k",                # K
    "u10": "u_wind_10m_ms",                # m/s
    "v10": "v_wind_10m_ms",                # m/s
    "fg10": "wind_gust_10m_ms",            # m/s (10-minute max gust)
    "vis": "visibility_m",                 # m
    "tp": "total_precip_m",                # m water equivalent, accumulated since init
    "sf": "snowfall_m_we",                 # m water equivalent, accumulated since init
    "mucape": "mucape_jkg",                # J/kg (most-unstable parcel CAPE)
    "sp": "surface_pressure_pa",           # Pa (used as anchor for sounding analysis)
    # Mean sea-level pressure (#912): the QNH the airport card reads. Was
    # delivered in a1 but undecoded while Open-Meteo supplied pressure_msl.
    "msl": "msl_pa",                       # Pa
    # Precipitation type and freezing rain (#411 step 2, §82): delivered in a1
    # all along, undecoded until now. ``ptype`` is a WMO code-table 4.201
    # category (0 none, 1 rain, 3 freezing rain, 5 snow, 6 wet snow, 7 rain
    # and snow, 8 ice pellets, 12 freezing drizzle) at the step's valid time,
    # gathered from the NEAREST cell (``_ECMWF_CATEGORICAL_FIELDS``), never
    # interpolated. ``fzra`` is accumulated since init like ``tp``.
    "ptype": "precip_type_code",           # code, nearest cell
    "fzra": "freezing_rain_m",             # m water equiv, accumulated since init
    # IFS 50r2 full GRIB2 (#1126): fzra becomes paramId 231001 ``fzrawe`` in
    # kg m-2; grib_reader's ECMWF_LEGACY_UNIT_SCALE brings it back to m.
    "fzrawe": "freezing_rain_m",
    # NOTE: ``kx``/``totalx`` are mapped once above (k_index_c / total_totals_c).
    # The model-native convective indices feeding the convective character
    # advisory (issue #294, nwp_k_index / nwp_total_totals) derive from those
    # same decoded values in build_ecmwf_surface_snapshot — kx normalized from
    # Kelvin via _k_index_to_c (#283 established the unit), totalx offset-immune.
}

# ECMWF a1 fields that are categories: nearest cell, no seam blending (#411).
_ECMWF_CATEGORICAL_FIELDS = frozenset({"ptype"})

# ECMWF a1 fields that IFS 50r2 full GRIB2 delivers with several time windows
# per step (``max_i10fg``: 1h/3h/6h); the shortest is kept (#1126,
# ``_gather_series``). Delivered name -> the name it is read as: ecCodes calls
# the 3h window ``fg10_3`` and the 1h and 6h ones ``fg10``.
_ECMWF_WINDOWED_FIELDS = {"fg10": "fg10", "fg10_3": "fg10"}

# Variables that are 0–1 fractions in ECMWF GRIB and need ×100 to become %.
_ECMWF_FRAC_TO_PCT = {"cc"}

# HRRR single-message diagnostic mapping (#457): (shortName, typeOfLevel) →
# internal raw field name, all instantaneous (HRRR publishes no averaged
# forms). Same keying style as the GFS map, but a separate table: HRRR has no
# per-band base/top/temp geometry — only ceiling + overall cloud base — so
# its NWPCloudDiagnostics shape is closer to ECMWF's than GFS's. Covers are
# already %, heights gpm. CAPE/CIN decode under pressureFromGroundLayer;
# only the 90-0 mb mixed-layer pair is fetched, so the key is unambiguous.
_HRRR_CLOUD_DIAG_FIELD_MAP: dict[tuple[str, str], str] = {
    ("lcc", "lowCloudLayer"): "low_cover_pct",
    ("mcc", "middleCloudLayer"): "mid_cover_pct",
    ("hcc", "highCloudLayer"): "high_cover_pct",
    ("tcc", "atmosphere"): "total_cover_pct",
    ("gh", "cloudCeiling"): "ceiling_gpm",
    ("gh", "cloudBase"): "cloud_base_gpm",
    ("cape", "pressureFromGroundLayer"): "ml_cape_jkg",
    ("cin", "pressureFromGroundLayer"): "ml_cin_jkg",
}


def _frac_grid_indices(
    coord_arr: "np.ndarray",
    targets: "np.ndarray | list[float]",
) -> "tuple[np.ndarray, np.ndarray]":
    """Map target coordinates to fractional indices in a 1-D coord array.

    Handles ascending or descending coords, uniform or non-uniform spacing.
    Out-of-range targets receive NaN — matching xarray's
    ``.interp(method='linear')`` default which fills outside the grid with NaN.

    Returns:
        (frac, in_bounds) — both shape (n,). ``frac`` is the fractional index
        in the original (non-reversed) coord array; ``in_bounds`` masks
        targets strictly outside the grid extent.
    """
    import numpy as np

    n = coord_arr.size
    targets = np.asarray(targets, dtype=np.float64)
    if n < 2:
        return np.full(targets.shape, np.nan), np.zeros(targets.shape, dtype=bool)

    if coord_arr[0] > coord_arr[-1]:
        # Descending: reverse so xp ascends; remap fp to original positions.
        xp = coord_arr[::-1]
        fp = np.arange(n - 1, -1, -1, dtype=np.float64)
    else:
        xp = coord_arr
        fp = np.arange(n, dtype=np.float64)

    frac = np.interp(targets, xp, fp, left=np.nan, right=np.nan)
    return frac, ~np.isnan(frac)


def _align_lons_to_axis(lon_arr, targets_lon) -> "np.ndarray":
    """Express target longitudes in the convention of a dataset's longitude axis.

    Each target is shifted by a whole number of turns into
    ``[min(axis), min(axis) + 360)``, so a target inside the grid always lands
    on the axis whatever the two conventions are. Grids differ even within one
    file: an ECMWF ``a1`` US area carries its GRIB1 messages on −128 … −71 but
    its GRIB2 messages (ceil, CAPE/CIN, KX, TOTALX, ptype) on 232 … 289, so a
    −180/+180 route target missed every GRIB2 field (#673). Applying it per
    dataset is what makes mixed files work; a per-decoder ``lon % 360`` cannot.

    A no-op for targets already in the axis convention, and a target outside a
    regional grid stays outside it (the window is one full turn wide), so the
    out-of-domain → None semantics are unchanged. On a cyclic axis the window
    ends exactly at the seam ``_is_cyclic_longitude`` closes. Single source of
    truth for ``_bilinear_grid_weights`` and ``_interpolate_per_point``.
    """
    import numpy as np

    targets = np.asarray(targets_lon, dtype=np.float64)
    lons = np.asarray(lon_arr, dtype=np.float64)
    if lons.size == 0:
        return targets
    lon_min = float(np.nanmin(lons))
    return targets - 360.0 * np.floor((targets - lon_min) / 360.0)


class _GridWeights(NamedTuple):
    """Bilinear corner indices + weights for target points on a lat/lon grid."""
    i0: np.ndarray
    j0: np.ndarray
    i1: np.ndarray
    j1: np.ndarray
    w00: np.ndarray
    w01: np.ndarray
    w10: np.ndarray
    w11: np.ndarray
    inb_idx: np.ndarray  # indices into the target list that fall in-bounds


def _bilinear_grid_weights(
    lat_arr: np.ndarray,
    lon_arr: np.ndarray,
    targets_lat: np.ndarray,
    targets_lon: np.ndarray,
) -> "_GridWeights | None":
    """Compute bilinear corner indices + weights once per dataset.

    Single source of truth shared by ``_decode_pressure_vars_from_datasets`` and
    ``_decode_icon_eu_single_var`` — the same gather then reuses these across
    every variable/level. Returns None for a degenerate grid (< 2 points on an
    axis); ``inb_idx`` may be empty when no target is inside the grid, which each
    caller handles per its own out-of-bounds semantics.

    On a globe-spanning longitude axis the seam is closed by extending the axis
    one step past its end and wrapping the resulting column index back to 0
    (#484). Without this, targets between the last coordinate and 360° — i.e.
    route points just west of Greenwich, after ``lon % 360`` — fall outside
    ``_frac_grid_indices`` and are dropped as out-of-bounds. The xarray path
    fixes the same seam by appending a duplicate column; this path cannot,
    because the gather indexes the real data array directly, so it wraps the
    index instead. Regional grids are untouched.
    """
    import numpy as np

    H, W = lat_arr.size, lon_arr.size
    if H < 2 or W < 2:
        return None

    # Per-dataset longitude convention (0–360 vs −180/+180, #673).
    targets_lon = _align_lons_to_axis(lon_arr, targets_lon)

    wrap_lon = _is_cyclic_longitude(lon_arr)
    lon_axis = np.append(lon_arr, lon_arr[0] + 360.0) if wrap_lon else lon_arr

    frac_lat, lat_ok = _frac_grid_indices(lat_arr, targets_lat)
    frac_lon, lon_ok = _frac_grid_indices(lon_axis, targets_lon)
    in_bounds = lat_ok & lon_ok
    inb_idx = np.flatnonzero(in_bounds)
    fl = frac_lat[in_bounds]
    fln = frac_lon[in_bounds]
    i0 = np.clip(np.floor(fl).astype(np.intp), 0, H - 2)
    j0 = np.clip(np.floor(fln).astype(np.intp), 0, lon_axis.size - 2)
    i1 = i0 + 1
    j1 = j0 + 1
    ai = fl - i0
    aj = fln - j0
    if wrap_lon:
        # Interpolation weights are already computed from the extended axis;
        # only the gather indices need folding back into the real array, where
        # column W is column 0.
        j0 = j0 % W
        j1 = j1 % W
    return _GridWeights(
        i0, j0, i1, j1,
        (1.0 - ai) * (1.0 - aj), (1.0 - ai) * aj, ai * (1.0 - aj), ai * aj,
        inb_idx,
    )


# ---------------------------------------------------------------------------
# Seams between stacked regional grids (#672)
# ---------------------------------------------------------------------------
#
# ECMWF delivers Europe as two 0.25° sub-grids that do not share a row:
# Europe tops out at 59.5°N and Nordic starts at 60.0°N. No single grid
# brackets a point inside 59.5–60.0°N, so per-grid bilinear interpolation
# drops it (ESSA, ESOW, ESCM, EGPB got no ECMWF data at all). The seam plan
# below fills that strip from the two facing edge rows:
#
# - both grids cover the longitude → linear in latitude between the lower
#   grid's top row and the upper grid's bottom row (each linear in
#   longitude). One 0.5° cell instead of a 0.25° one: coarser, not wrong.
# - only one grid covers the longitude (EGPB, 1.3°W, is west of Nordic's
#   2.5°E edge) → that grid's edge row, held constant across the gap. An
#   approximation, so it is counted separately and logged.
#
# Only a gap between two grids whose longitude ranges overlap counts as a
# seam, and only up to _MAX_SEAM_GAP_DEG wide: an outer domain edge (Azores,
# Iceland) is never extended. Opt-in per decoder (``bridge_seams``) so the
# GFS/ICON/HRRR paths are untouched.

_MAX_SEAM_GAP_DEG = 1.0


class _SeamTerm(NamedTuple):
    """One edge-row contribution to a seam point: lat weight × lon blend."""
    grid_idx: int
    row: int
    j0: int
    j1: int
    w_lat: float
    w_j0: float
    w_j1: float


class _SeamPoint(NamedTuple):
    pt_idx: int
    terms: tuple[_SeamTerm, ...]
    held: bool  # one-sided: a single edge row held constant across the gap


def _regular_latlon_axes(ds) -> "tuple[str, str, np.ndarray, np.ndarray] | None":
    """``(lat_dim, lon_dim, lat_arr, lon_arr)`` for a regular lat/lon dataset.

    None for a projected grid (no 1-D lat/lon dims) or unreadable coords.
    """
    import numpy as np

    lat_dim = lon_dim = None
    for dim in ds.dims:
        dim_lower = str(dim).lower()
        if "lat" in dim_lower:
            lat_dim = dim
        elif "lon" in dim_lower:
            lon_dim = dim
    if lat_dim is None or lon_dim is None:
        return None
    try:
        lat_arr = np.asarray(ds.coords[lat_dim].values, dtype=np.float64)
        lon_arr = np.asarray(ds.coords[lon_dim].values, dtype=np.float64)
    except Exception:
        logger.debug("skip dataset: lat/lon coord extract failed", exc_info=True)
        return None
    if lat_arr.ndim != 1 or lon_arr.ndim != 1 or lat_arr.size < 2 or lon_arr.size < 2:
        return None
    return lat_dim, lon_dim, lat_arr, lon_arr


def _edge_row_term(
    grid_idx: int, lat_arr: np.ndarray, lon_arr: np.ndarray,
    lon: float, *, top: bool, w_lat: float,
) -> "_SeamTerm | None":
    """Term reading ``lon`` off the grid's top (or bottom) row, None if outside."""
    import numpy as np

    frac, ok = _frac_grid_indices(lon_arr, [lon])
    if not ok[0]:
        return None
    f = float(frac[0])
    j0 = int(min(max(np.floor(f), 0), lon_arr.size - 2))
    a = f - j0
    row = int(np.argmax(lat_arr) if top else np.argmin(lat_arr))
    return _SeamTerm(grid_idx, row, j0, j0 + 1, w_lat, 1.0 - a, a)


def _plan_grid_seams(
    grids: "list[tuple[np.ndarray, np.ndarray] | None]",
    targets_lat: "np.ndarray | list[float]",
    targets_lon: "np.ndarray | list[float]",
) -> list[_SeamPoint]:
    """Plan seam fills for points no grid brackets but a seam gap contains.

    ``grids[k]`` is grid k's ``(lat_arr, lon_arr)``, or None when it is not
    a regular lat/lon grid. Pure: returns which edge rows to read and with
    what weights; the decoders do the gather.
    """
    import numpy as np

    lats = np.asarray(targets_lat, dtype=np.float64)
    lons = np.asarray(targets_lon, dtype=np.float64)
    boxes = [
        (k, g[0], g[1], float(g[0].min()), float(g[0].max()),
         float(g[1].min()), float(g[1].max()))
        for k, g in enumerate(grids) if g is not None
    ]
    if len(boxes) < 2 or lats.size == 0:
        return []

    # (lower, upper) pairs stacked in latitude with a narrow gap and a
    # shared longitude span.
    pairs = []
    for lo in boxes:
        for hi in boxes:
            gap = hi[3] - lo[4]
            if not (0.0 < gap <= _MAX_SEAM_GAP_DEG + 1e-9):
                continue
            if min(lo[6], hi[6]) <= max(lo[5], hi[5]):
                continue
            pairs.append((lo, hi))
    if not pairs:
        return []

    inside_any = np.zeros(lats.shape, dtype=bool)
    for _, _, _, la0, la1, lo0, lo1 in boxes:
        inside_any |= (lats >= la0) & (lats <= la1) & (lons >= lo0) & (lons <= lo1)

    plan: list[_SeamPoint] = []
    for p in np.flatnonzero(~inside_any):
        lat, lon = float(lats[p]), float(lons[p])
        best: _SeamPoint | None = None
        for lo, hi in pairs:
            lo_top, hi_bot = lo[4], hi[3]
            if not (lo_top < lat < hi_bot):
                continue
            t = (lat - lo_top) / (hi_bot - lo_top)
            lo_term = _edge_row_term(lo[0], lo[1], lo[2], lon, top=True, w_lat=1.0 - t)
            hi_term = _edge_row_term(hi[0], hi[1], hi[2], lon, top=False, w_lat=t)
            if lo_term is not None and hi_term is not None:
                best = _SeamPoint(int(p), (lo_term, hi_term), False)
                break
            single = lo_term or hi_term
            if single is not None and best is None:
                best = _SeamPoint(int(p), (single._replace(w_lat=1.0),), True)
        if best is not None:
            plan.append(best)
    return plan


class _SeamAccumulator:
    """Collects edge-row values for seam points per dataset, then combines.

    cfgrib splits ONE geographic grid into several datasets (one per level
    type, step type…), so the plan is made per distinct grid geometry and
    each dataset is mapped onto its grid. Each (point, key) needs finite
    values from every grid its terms name; a missing or NaN contribution
    drops the key rather than renormalising, so a field absent from one grid
    is never silently one-sided. Within a grid the first dataset to supply a
    key wins, matching the per-grid decode.

    ``sentinel_keys`` maps a key to its "no value" sentinel (ECMWF's 9999 m
    "no cloud" on ceil/cbh/hcct). Blending a sentinel with a real height
    invents one (500 m and 9999 m → ~5000 m, which then passes the sentinel
    filter downstream), so a mixed set of corners takes the nearest corner's
    value instead — the lower one on a tie, the cloudier reading.
    """

    def __init__(
        self,
        plan: list[_SeamPoint],
        ds_grid: "list[int | None]",
        sentinel_keys: "dict | None" = None,
        fill_held: bool = True,
    ):
        # ``fill_held=False`` drops the one-sided points (#679): a held value
        # comes from the facing edge row up to ~42 km away, mostly over sea,
        # and for surface fields Open-Meteo's ECMWF value is the same model
        # correctly located. Leaving the point unplanned keeps covered[] False,
        # which is what makes the consumers fall back to it.
        self.held_skipped = 0 if fill_held else sum(1 for sp in plan if sp.held)
        if not fill_held:
            plan = [sp for sp in plan if not sp.held]
        self.plan = plan
        self.ds_grid = ds_grid
        self.sentinel_keys = sentinel_keys or {}
        self.by_grid: dict[int, list[tuple[int, _SeamTerm]]] = {}
        for s, sp in enumerate(plan):
            for term in sp.terms:
                self.by_grid.setdefault(term.grid_idx, []).append((s, term))
        # (seam idx, key) -> grid idx -> [(weight, value), …] corners
        self._parts: dict[tuple, dict[int, list[tuple[float, float]]]] = {}

    def has(self, ds_idx: int) -> bool:
        g = self.ds_grid[ds_idx]
        return g is not None and g in self.by_grid

    def add(self, ds_idx: int, key, values) -> None:
        """Record dataset ``ds_idx``'s contribution for ``key``.

        ``values`` is indexable as ``values[row, j]`` in the dataset's own
        (lat, lon) order (any leading axes already selected away).
        """
        import math

        g = self.ds_grid[ds_idx]
        for s, term in self.by_grid.get(g, ()):
            corners = [
                (term.w_lat * w, float(values[term.row, j]))
                for w, j in ((term.w_j0, term.j0), (term.w_j1, term.j1))
                if w > 0.0
            ]
            if any(math.isnan(v) for _, v in corners):
                continue
            self._parts.setdefault((s, key), {}).setdefault(g, corners)

    def _combine(self, key, corners: list[tuple[float, float]]) -> float:
        sentinel = self.sentinel_keys.get(key)
        if sentinel is not None:
            flags = [v >= sentinel for _, v in corners]
            if any(flags) and not all(flags):
                top = max(w for w, _ in corners)
                return min(v for w, v in corners if w >= top - 1e-9)
        return sum(w * v for w, v in corners)

    def results(self):
        """Yield ``(pt_idx, key, value)`` for every fully-contributed key."""
        for (s, key), parts in self._parts.items():
            sp = self.plan[s]
            if all(t.grid_idx in parts for t in sp.terms):
                corners = [c for cs in parts.values() for c in cs]
                yield sp.pt_idx, key, self._combine(key, corners)

    def drain_into(self, results: list[dict], covered: list[bool], label: str) -> None:
        """Write the seam values into a decoder's per-point ``results``.

        Two key shapes: ``(p_hpa, field, scale)`` fills ``results[pt][p_hpa]``
        with ``value * scale`` (pressure levels); a bare field name fills
        ``results[pt]`` (surface). First wins, as in the per-grid decode.
        """
        filled: set[int] = set()
        for pt_idx, key, v in self.results():
            if isinstance(key, tuple):
                p_hpa, field_name, scale = key
                target = results[pt_idx].setdefault(p_hpa, {})
                v = v * scale
            else:
                field_name, target = key, results[pt_idx]
            if field_name in target:
                continue
            target[field_name] = v
            covered[pt_idx] = True
            filled.add(pt_idx)
        self.log_summary(label, filled)

    def log_summary(self, label: str, filled_pts: set[int]) -> None:
        if not filled_pts and not self.held_skipped:
            return
        held = sum(1 for sp in self.plan if sp.held and sp.pt_idx in filled_pts)
        logger.info(
            "%s grid seam: %d point(s) filled across sub-grids (%d interpolated "
            "across the gap, %d held at the nearest edge row — approximate); "
            "%d one-sided point(s) left to Open-Meteo",
            label, len(filled_pts), len(filled_pts) - held, held,
            self.held_skipped,
        )


def _axes_signature(lat_arr: "np.ndarray", lon_arr: "np.ndarray") -> tuple:
    """Identity of a grid's geometry for the seam plan.

    Axes, not the GRIB grid hash: ECMWF writes GRIB1 and GRIB2 messages on the
    same area, which hash differently but share axes, and a field delivered
    only in GRIB2 (``ceil``) must still meet the edge rows of its grid.
    """
    return (lat_arr.size, round(float(lat_arr[0]), 6), round(float(lat_arr[-1]), 6),
            lon_arr.size, round(float(lon_arr[0]), 6), round(float(lon_arr[-1]), 6))


def _near_grid_edge(
    lat_arr: "np.ndarray", lon_arr: "np.ndarray",
    targets_lat: "np.ndarray", targets_lon: "np.ndarray",
) -> bool:
    """True when a target could take a seam term from this grid.

    A seam term reads the grid's top or bottom row, so the target sits within
    ``_MAX_SEAM_GAP_DEG`` past that edge and inside the grid's longitudes.
    Necessary, not sufficient: ``_plan_grid_seams`` decides. Lets the direct
    decoders skip unpacking grids no target is in or next to.
    """
    la0, la1 = float(lat_arr.min()), float(lat_arr.max())
    lo0, lo1 = float(lon_arr.min()), float(lon_arr.max())
    gap = _MAX_SEAM_GAP_DEG + 1e-9
    in_lon = (targets_lon >= lo0) & (targets_lon <= lo1)
    above = (targets_lat > la1) & (targets_lat <= la1 + gap)
    below = (targets_lat < la0) & (targets_lat >= la0 - gap)
    return bool((in_lon & (above | below)).any())


class _EdgeRows:
    """``values[row, j]`` over the edge rows a direct decode kept for a seam."""

    __slots__ = ("rows",)

    def __init__(self, rows: "dict[int, np.ndarray]") -> None:
        self.rows = rows

    def __getitem__(self, idx):
        row, j = idx
        return self.rows[row][j]


def _seam_setup(
    datasets: list,
    latitudes: "np.ndarray | list[float]",
    longitudes: "np.ndarray | list[float]",
    sentinel_keys: "dict | None" = None,
) -> "tuple[_SeamAccumulator | None, list]":
    """Plan seam fills over ``datasets``; returns (accumulator, per-ds axes).

    The accumulator is None when no target falls in a seam (the common case:
    one grid, or a route that stays clear of the gap).
    """
    axes = [_regular_latlon_axes(ds) for ds in datasets]
    if len(datasets) < 2:
        return None, axes
    grids: list[tuple] = []
    sigs: dict[tuple, int] = {}
    ds_grid: list[int | None] = []
    for a in axes:
        if a is None:
            ds_grid.append(None)
            continue
        lat_arr, lon_arr = a[2], a[3]
        sig = _axes_signature(lat_arr, lon_arr)
        if sig not in sigs:
            sigs[sig] = len(grids)
            grids.append((lat_arr, lon_arr))
        ds_grid.append(sigs[sig])
    plan = _plan_grid_seams(grids, latitudes, longitudes)
    return (_SeamAccumulator(plan, ds_grid, sentinel_keys) if plan else None), axes


# ---------------------------------------------------------------------------
# Lambert-projected grids (HRRR, #457)
# ---------------------------------------------------------------------------

# GRIB2 shapeOfTheEarth=6 sphere used by NCEP Lambert products (HRRR). cfgrib
# does not expose the radius as an attribute, so it is pinned here.
_GRIB_SPHERE_RADIUS_M = 6371229.0

_LAMBERT_REQUIRED_ATTRS = (
    "GRIB_LaDInDegrees",
    "GRIB_LoVInDegrees",
    "GRIB_Latin1InDegrees",
    "GRIB_Latin2InDegrees",
    "GRIB_latitudeOfFirstGridPointInDegrees",
    "GRIB_longitudeOfFirstGridPointInDegrees",
    "GRIB_DxInMetres",
    "GRIB_DyInMetres",
)


def _lambert_attrs(attrs: dict) -> dict | None:
    """Return the Lambert grid attributes if ``attrs`` describes one, else None."""
    if attrs.get("GRIB_gridType") != "lambert":
        return None
    if any(attrs.get(k) is None for k in _LAMBERT_REQUIRED_ATTRS):
        return None
    return attrs


def _lambert_proj_from_attrs(attrs: dict):
    """Build the pyproj Lambert conformal projection a GRIB message declares.

    pyproj is already a dependency (same math in ``fetch/chart_cache.py`` /
    ``fetch/metoffice_calibrate.py``); imported at call time so the decode
    module stays importable without it.
    """
    import pyproj

    return pyproj.Proj(
        proj="lcc",
        lat_1=attrs["GRIB_Latin1InDegrees"],
        lat_2=attrs["GRIB_Latin2InDegrees"],
        lat_0=attrs["GRIB_LaDInDegrees"],
        lon_0=attrs["GRIB_LoVInDegrees"],
        R=_GRIB_SPHERE_RADIUS_M,
    )


def _lambert_fractional_indices(
    attrs: dict,
    latitudes,
    longitudes,
) -> "tuple[np.ndarray, np.ndarray]":
    """Map target lat/lon to fractional (row=y, col=x) indices on a Lambert grid.

    The grid is REGULAR in Lambert-projected space (fixed Dx/Dy metre
    spacing), so bilinear interpolation is exact on the projected axes:
    project the targets, difference against the projected first grid point,
    divide by the spacing. Scanning direction attributes flip the sign where
    a product scans negatively (HRRR scans +x/+y).
    """
    import numpy as np

    proj = _lambert_proj_from_attrs(attrs)
    x0, y0 = proj(
        attrs["GRIB_longitudeOfFirstGridPointInDegrees"],
        attrs["GRIB_latitudeOfFirstGridPointInDegrees"],
    )
    xs, ys = proj(
        np.asarray(longitudes, dtype=np.float64),
        np.asarray(latitudes, dtype=np.float64),
    )
    dx = float(attrs["GRIB_DxInMetres"])
    dy = float(attrs["GRIB_DyInMetres"])
    if attrs.get("GRIB_iScansNegatively"):
        dx = -dx
    if not attrs.get("GRIB_jScansPositively", 1):
        dy = -dy
    return (np.asarray(ys) - y0) / dy, (np.asarray(xs) - x0) / dx


def _lambert_grid_weights(
    ds,
    targets_lat: "np.ndarray",
    targets_lon: "np.ndarray",
) -> "tuple[_GridWeights, str, str] | None":
    """Bilinear weights for a Lambert-projected dataset (y, x) grid.

    Returns ``(weights, row_dim, col_dim)`` sharing the :class:`_GridWeights`
    contract with :func:`_bilinear_grid_weights` so the shared gather loop
    works unchanged, or None when the dataset isn't a usable Lambert grid.
    Targets outside the grid are dropped from ``inb_idx`` — the same
    out-of-bounds semantics as the lat/lon path.
    """
    import numpy as np

    attrs = None
    for _name, xr_var in ds.data_vars.items():
        attrs = _lambert_attrs(xr_var.attrs)
        if attrs is not None:
            break
    if attrs is None:
        return None
    row_dim = next((d for d in ds.dims if str(d) == "y"), None)
    col_dim = next((d for d in ds.dims if str(d) == "x"), None)
    if row_dim is None or col_dim is None:
        return None
    H = int(ds.sizes[row_dim])
    W = int(ds.sizes[col_dim])
    if H < 2 or W < 2:
        return None

    frac_i, frac_j = _lambert_fractional_indices(attrs, targets_lat, targets_lon)
    in_bounds = (
        (frac_i >= 0.0) & (frac_i <= H - 1) & (frac_j >= 0.0) & (frac_j <= W - 1)
    )
    inb_idx = np.flatnonzero(in_bounds)
    fi = frac_i[in_bounds]
    fj = frac_j[in_bounds]
    i0 = np.clip(np.floor(fi).astype(np.intp), 0, H - 2)
    j0 = np.clip(np.floor(fj).astype(np.intp), 0, W - 2)
    ai = fi - i0
    aj = fj - j0
    return (
        _GridWeights(
            i0, j0, i0 + 1, j0 + 1,
            (1.0 - ai) * (1.0 - aj), (1.0 - ai) * aj, ai * (1.0 - aj), ai * aj,
            inb_idx,
        ),
        str(row_dim),
        str(col_dim),
    )


def _lambert_wind_rotation(
    attrs: dict,
    latitudes: list[float],
    longitudes: list[float],
) -> list[tuple[float, float]]:
    """Per-point unit vector of TRUE NORTH in grid (x, y) coordinates.

    HRRR winds are grid-relative (``GRIB_uvRelativeToGrid=1``): U/V follow
    the Lambert grid axes, which diverge from true east/north away from the
    central meridian (up to ~±15–20° across CONUS). The rotation is derived
    numerically from the projection itself — project each point and a point
    slightly north of it; the normalized difference IS grid-space north —
    so it cannot drift from whatever projection the decode used.

    Earth-relative components from grid-relative ``(u_g, v_g)`` with
    north vector ``(nx, ny)``::

        u_e = u_g * ny - v_g * nx
        v_e = u_g * nx + v_g * ny
    """
    import math as _math

    proj = _lambert_proj_from_attrs(attrs)
    out: list[tuple[float, float]] = []
    for lat, lon in zip(latitudes, longitudes):
        lat2 = min(lat + 0.01, 89.99)
        x1, y1 = proj(lon, lat)
        x2, y2 = proj(lon, lat2)
        dx, dy = x2 - x1, y2 - y1
        norm = _math.hypot(dx, dy)
        if norm <= 0:
            out.append((0.0, 1.0))
        else:
            out.append((dx / norm, dy / norm))
    return out


def _decode_pressure_vars_from_datasets(
    datasets: list,
    latitudes: list[float],
    longitudes: list[float],
    *,
    var_map: dict[str, str] | None = None,
    frac_vars: set[str] | None = None,
    first_wins: bool = False,
    bridge_seams: bool = False,
) -> tuple[list[dict[int, dict[str, float]]], list[bool]]:
    """Shared decode loop for pressure-level GRIB datasets.

    Vectorised: bilinear corner indices/weights are computed once per
    dataset and the full ``(level, lat, lon)`` array is gathered with
    numpy advanced indexing. The xarray ``.sel`` + ``.interp`` loop it
    replaced was GIL-bound, blocking concurrent decode threads.

    Args:
        datasets: cfgrib-opened xarray Datasets.
        latitudes: Route-point latitudes.
        longitudes: Route-point longitudes (already in the grid's convention).
        var_map: GRIB shortName → field name mapping. Defaults to _VAR_MAP.
        frac_vars: Variable names (lowercase) that are 0–1 fractions needing ×100.
        first_wins: If True, skip a field at a level if already set (multi-grid).
        bridge_seams: If True, fill points in the gap between stacked sub-grids
            from their facing edge rows (see ``_plan_grid_seams``, #672).

    Returns:
        Tuple of (per-point results, coverage mask).
    """
    import numpy as np

    active_map = var_map if var_map is not None else _VAR_MAP
    frac_vars = frac_vars or set()
    n_points = len(latitudes)
    results: list[dict[int, dict[str, float]]] = [{} for _ in range(n_points)]
    covered: list[bool] = [False] * n_points

    if n_points == 0:
        return results, covered

    targets_lat = np.asarray(latitudes, dtype=np.float64)
    targets_lon = np.asarray(longitudes, dtype=np.float64)

    seams: _SeamAccumulator | None = None
    if bridge_seams:
        seams, _ = _seam_setup(datasets, targets_lat, targets_lon)

    for ds_idx, ds in enumerate(datasets):
        regular = _regular_latlon_axes(ds)
        if regular is None:
            # No 1-D lat/lon dimension coords: a projected grid (HRRR is
            # Lambert with (y, x) dims in projected metres and 2-D lat/lon
            # auxiliary arrays, #457). The grid is REGULAR in projected
            # space, so project the targets and reuse the same vectorised
            # bilinear gather on the (y, x) axes.
            lam = _lambert_grid_weights(ds, targets_lat, targets_lon)
            if lam is None:
                continue
            bw, lat_dim, lon_dim = lam
        else:
            lat_dim, lon_dim, lat_arr, lon_arr = regular
            # Bilinear corner indices + weights — computed once per dataset and
            # reused for every variable in that dataset.
            bw = _bilinear_grid_weights(lat_arr, lon_arr, targets_lat, targets_lon)
        ds_in_seam = seams is not None and seams.has(ds_idx)
        if bw is None or (bw.inb_idx.size == 0 and not ds_in_seam):
            continue
        i0, j0, i1, j1 = bw.i0, bw.j0, bw.i1, bw.j1
        w00, w01, w10, w11 = bw.w00, bw.w01, bw.w10, bw.w11
        inb_idx = bw.inb_idx

        for var_name, xr_var in ds.data_vars.items():
            var_lower = str(var_name).lower()
            field_name = active_map.get(var_lower)
            if field_name is None:
                continue

            is_frac = var_lower in frac_vars

            # Determine pressure coordinate + the dim count we expect for this
            # variable. Doing this *before* materialising .values avoids a full
            # numpy allocation for ensemble/time-dim variables we'd just drop.
            pressure_coord = None
            for coord_name in ("isobaricInhPa", "level", "pressure"):
                if coord_name in xr_var.dims:
                    pressure_coord = coord_name
                    break

            if pressure_coord is None:
                level = xr_var.attrs.get("level")
                if level is None:
                    continue
                expected_ndim = 2
            else:
                expected_ndim = 3

            if xr_var.ndim != expected_ndim:
                logger.debug(
                    "skip %s: expected %d-D, got %d-D %s",
                    var_name, expected_ndim, xr_var.ndim, xr_var.dims,
                )
                continue

            try:
                var_dims = list(xr_var.dims)
                lat_axis = var_dims.index(lat_dim)
                lon_axis = var_dims.index(lon_dim)
                values = np.asarray(xr_var.values, dtype=np.float64)
            except (ValueError, KeyError):
                continue

            # Move lat/lon axes to the trailing positions so we can index
            # with values[..., i, j].
            other_axes = [a for a in range(values.ndim) if a not in (lat_axis, lon_axis)]
            values = np.transpose(values, other_axes + [lat_axis, lon_axis])

            if pressure_coord is None:
                p_hpa = int(level)
                if ds_in_seam:
                    seams.add(ds_idx, (p_hpa, field_name, 100.0 if is_frac else 1.0), values)
                interp = (
                    w00 * values[i0, j0]
                    + w01 * values[i0, j1]
                    + w10 * values[i1, j0]
                    + w11 * values[i1, j1]
                )
                # interp shape: (n_inb,)
                for k, pt_idx in enumerate(inb_idx):
                    v = interp[k]
                    if np.isnan(v):
                        continue
                    if first_wins and field_name in results[pt_idx].get(p_hpa, {}):
                        continue
                    if is_frac:
                        v = v * 100.0
                    results[pt_idx].setdefault(p_hpa, {})[field_name] = float(v)
                    covered[pt_idx] = True
                continue

            try:
                pressures = np.asarray(ds.coords[pressure_coord].values)
            except Exception:
                logger.debug(
                    "skip %s: pressure coord %r extract failed",
                    var_name, pressure_coord, exc_info=True,
                )
                continue
            if pressures.shape[0] != values.shape[0]:
                logger.debug(
                    "skip %s: pressure coord len %d != values axis 0 len %d",
                    var_name, pressures.shape[0], values.shape[0],
                )
                continue

            # Batched bilinear across all levels — shape (L, n_inb).
            interp = (
                w00[None, :] * values[:, i0, j0]
                + w01[None, :] * values[:, i0, j1]
                + w10[None, :] * values[:, i1, j0]
                + w11[None, :] * values[:, i1, j1]
            )
            scale = 100.0 if is_frac else 1.0
            for li in range(pressures.shape[0]):
                p_hpa = int(float(pressures[li]))
                if ds_in_seam:
                    seams.add(ds_idx, (p_hpa, field_name, 100.0 if is_frac else 1.0), values[li])
                row = interp[li]
                for k, pt_idx in enumerate(inb_idx):
                    v = row[k]
                    if np.isnan(v):
                        continue
                    if first_wins and field_name in results[pt_idx].get(p_hpa, {}):
                        continue
                    results[pt_idx].setdefault(p_hpa, {})[field_name] = float(v) * scale
                    covered[pt_idx] = True

    if seams is not None:
        seams.drain_into(results, covered, "pressure-level")

    return results, covered


def decode_grib_per_point(
    grib_bytes: bytes,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[int, dict[str, float]]]:
    """Decode GRIB2 and interpolate to each route point individually.

    Returns:
        List of dicts (one per point): [{pressure_hpa: {field: value}}, ...].
    """
    import cfgrib

    if not grib_bytes:
        return [{} for _ in latitudes]

    # Write to temp file for cfgrib
    with tempfile.NamedTemporaryFile(suffix=".grib2", delete=False) as tmp:
        tmp.write(grib_bytes)
        tmp_path = Path(tmp.name)

    try:
        # indexpath="" disables cfgrib's on-disk .idx sidecar. These are
        # one-shot temp files: only the .grib2 gets unlinked, so a written
        # .idx would be orphaned (604 found in the wild). (#441 efficiency)
        datasets = cfgrib.open_datasets(str(tmp_path), backend_kwargs={"indexpath": ""})

        # No lon % 360: the shared interpolators align targets to the GFS
        # 0–360 axis themselves (_align_lons_to_axis, #673).
        target_lons = list(longitudes)

        results, _ = _decode_pressure_vars_from_datasets(
            datasets, latitudes, target_lons,
        )

        for ds in datasets:
            ds.close()

        return results
    except Exception:
        logger.warning("cfgrib failed to decode GRIB2 data", exc_info=True)
        return [{} for _ in latitudes]
    finally:
        tmp_path.unlink(missing_ok=True)


def _is_cyclic_longitude(lon_arr) -> bool:
    """True when a 1-D ascending longitude axis wraps the globe.

    Route targets are shifted onto a global 0–360 axis (``_align_lons_to_axis``),
    but a global 0.25° grid's last coordinate is 359.75 — so a longitude just
    west of Greenwich (−0.25° … 0°) maps to 359.75 … 360.0 and lands PAST the
    end of the axis.
    Neither interpolation path knows the axis is cyclic on its own, so both
    returned NaN for a band that every UK↔continent route crosses (#484).

    Regional grids (ICON-EU, ICON-D2, an ECMWF area subset) are not cyclic and
    must be left alone, so that they keep returning None outside their domain.

    Single source of truth for the two decode paths that need it:
    ``_close_cyclic_longitude`` (xarray) and ``_bilinear_grid_weights``
    (vectorised numpy).
    """
    import numpy as np

    if lon_arr.ndim != 1 or lon_arr.size < 2:
        return False
    step = float(lon_arr[1] - lon_arr[0])
    if step <= 0:
        return False  # descending or degenerate — not our case
    # Cyclic iff one more step past the last coordinate closes the circle.
    span = float(lon_arr[-1] - lon_arr[0]) + step
    return bool(np.isclose(span, 360.0, atol=step / 2.0))


def _close_cyclic_longitude(data_array, lon_dim, targets_lon=None):
    """Append a wrapped column at ``first + 360`` when the grid spans the globe.

    Closing the seam with a duplicate of the first column makes the last cell
    interpolate like any other. Used by the ``xarray.interp`` path; the
    vectorised numpy path closes the same seam in ``_bilinear_grid_weights``.

    ``targets_lon`` short-circuits the work when no target actually lands in
    the seam band. That matters: the concat copies the whole field (~8 MB for
    a global 0.25° grid) and this runs per variable per dataset inside the
    decode workers, which are memory-constrained and run 3-up. Only routes
    crossing the Greenwich meridian need the wrap, so the common case should
    not pay for it. Pass ``None`` to wrap unconditionally.
    """
    import numpy as np
    import xarray as xr

    lons = data_array[lon_dim].values
    if not _is_cyclic_longitude(lons):
        return data_array

    if targets_lon is not None:
        targets = np.asarray(targets_lon, dtype=np.float64)
        # The seam band is (last coordinate, first + 360) — everything else
        # already falls inside a real cell.
        if not np.any((targets > float(lons[-1])) & (targets < float(lons[0]) + 360.0)):
            return data_array

    seam = data_array.isel({lon_dim: 0})
    seam = seam.assign_coords({lon_dim: float(lons[0]) + 360.0})
    return xr.concat([data_array, seam], dim=lon_dim)


def _interpolate_per_point(
    data_array,
    latitudes: list[float],
    longitudes: list[float],
) -> list[float | None]:
    """Bilinear interpolation returning a value for each point."""
    import numpy as np
    import xarray as xr

    n = len(latitudes)
    try:
        lat_dim = lon_dim = None
        for dim in data_array.dims:
            dim_lower = str(dim).lower()
            if "lat" in dim_lower:
                lat_dim = dim
            elif "lon" in dim_lower:
                lon_dim = dim

        if lat_dim is None or lon_dim is None:
            # Projected (Lambert) grid — interpolate on the (y, x) axes via
            # projected fractional indices (#457). cfgrib's y/x dimension
            # coords are integer indices, so the fractional indices ARE the
            # interpolation coordinates.
            attrs = _lambert_attrs(data_array.attrs)
            y_dim = next((d for d in data_array.dims if str(d) == "y"), None)
            x_dim = next((d for d in data_array.dims if str(d) == "x"), None)
            if attrs is None or y_dim is None or x_dim is None:
                return [None] * n
            frac_y, frac_x = _lambert_fractional_indices(
                attrs, latitudes, longitudes,
            )
            interpolated = data_array.interp(
                {
                    y_dim: xr.DataArray(frac_y, dims="points"),
                    x_dim: xr.DataArray(frac_x, dims="points"),
                },
                method="linear",
            )
            return [
                float(v) if not np.isnan(v) else None
                for v in interpolated.values
            ]

        # Per-dataset longitude convention (0–360 vs −180/+180, #673).
        longitudes = _align_lons_to_axis(data_array[lon_dim].values, longitudes)
        data_array = _close_cyclic_longitude(data_array, lon_dim, longitudes)

        lat_arr = xr.DataArray(latitudes, dims="points")
        lon_arr = xr.DataArray(longitudes, dims="points")

        interpolated = data_array.interp(
            {lat_dim: lat_arr, lon_dim: lon_arr},
            method="linear",
        )
        values = interpolated.values
        return [
            float(v) if not np.isnan(v) else None
            for v in values
        ]
    except Exception:
        logger.debug("Per-point interpolation failed", exc_info=True)
        return [None] * n


def decode_cloud_diag_per_point(
    grib_bytes: bytes,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[str, float]]:
    """Decode cloud diagnostic GRIB2 and interpolate to each route point.

    These are surface-type scalar variables (no pressure dimension).
    Uses _CLOUD_DIAG_FIELD_MAP to identify variables by (shortName, typeOfLevel).

    Returns:
        List of flat dicts (one per point): [{field_name: raw_value, ...}, ...].
        Raw values are in native units (Pa, K, gpm, %).
    """
    import cfgrib
    import numpy as np

    n_points = len(latitudes)
    if not grib_bytes:
        return [{} for _ in range(n_points)]

    with tempfile.NamedTemporaryFile(suffix=".grib2", delete=False) as tmp:
        tmp.write(grib_bytes)
        tmp_path = Path(tmp.name)

    try:
        # indexpath="" disables cfgrib's on-disk .idx sidecar. These are
        # one-shot temp files: only the .grib2 gets unlinked, so a written
        # .idx would be orphaned (604 found in the wild). (#441 efficiency)
        datasets = cfgrib.open_datasets(str(tmp_path), backend_kwargs={"indexpath": ""})
        target_lons = list(longitudes)  # aligned per dataset by the interpolators (#673)
        results: list[dict[str, float]] = [{} for _ in range(n_points)]

        for ds in datasets:
            for var_name, xr_var in ds.data_vars.items():
                short_name = str(var_name)
                type_of_level = xr_var.attrs.get("GRIB_typeOfLevel", "")

                field_name = _CLOUD_DIAG_FIELD_MAP.get(
                    (short_name, type_of_level)
                )
                if field_name is None:
                    continue

                values = _interpolate_per_point(
                    xr_var, latitudes, target_lons,
                )
                for i, val in enumerate(values):
                    if val is not None:
                        # Don't overwrite — first match wins (instant over avg)
                        if field_name not in results[i]:
                            results[i][field_name] = val

        for ds in datasets:
            ds.close()

        return results
    except Exception:
        logger.warning("cfgrib failed to decode cloud diag GRIB2", exc_info=True)
        return [{} for _ in range(n_points)]
    finally:
        tmp_path.unlink(missing_ok=True)


def _decode_icon_eu_single_var(
    grib_bytes: "bytes | Path",
    latitudes: list[float],
    longitudes: list[float],
) -> dict[int, list[float | None]]:
    """Decode a single ICON-EU variable and spatially interpolate to route points.

    Direct eccodes read (#674 phase 1).

    Returns:
        {model_level: [value_for_point_0, value_for_point_1, ...]}.
        Empty dict on failure.
    """
    if not grib_bytes:
        return {}
    if isinstance(grib_bytes, Path):
        # A zarr store converted on write (#705): same output, tiles only.
        from weatherbrief.fetch.grib.icon_zarr import StoreCorrupt, read_model_level_columns

        try:
            return read_model_level_columns(grib_bytes, latitudes, longitudes)
        except StoreCorrupt:
            # The store itself is bad (schema, attributes, codec or shard).
            # The GRIB is gone, so it would otherwise be re-read and re-fail on
            # every briefing until TTL. Drop it: the next prefetch sees the
            # variable missing and downloads it again, and this hour is skipped
            # like any variable that failed to decode.
            import shutil

            logger.error(
                "corrupt ICON-EU zarr store %s, removing it so the next "
                "prefetch re-downloads the variable", grib_bytes, exc_info=True,
            )
            shutil.rmtree(grib_bytes, ignore_errors=True)
            return {}
        except Exception:
            # Transient (I/O pressure, a tight worker, the store vanishing
            # under us) or a bug in the reader: skip this read, keep the store.
            # ERROR, not WARNING: the variable (and so the hour) is lost, and a
            # reader regression must not pass for I/O noise.
            logger.error(
                "ICON-EU zarr read failed (store kept) %s", grib_bytes, exc_info=True,
            )
            return {}
    try:
        return _decode_icon_eu_single_var_direct(grib_bytes, latitudes, longitudes)
    except Exception:
        logger.warning("eccodes failed to decode ICON-EU single-var GRIB2", exc_info=True)
        return {}


def _icon_padded_column(
    col: list[float | None] | None, n_points: int,
) -> list[float | None]:
    """One level's per-point column, cut or None-padded to ``n_points``."""
    if col is None:
        return [None] * n_points
    if len(col) == n_points:
        return col
    return list(col[:n_points]) + [None] * (n_points - len(col))


def _icon_level_matrix(
    level_data: dict[int, list[float | None]],
    model_levels: list[int],
    n_points: int,
) -> "np.ndarray":
    """``(n_points, n_levels)`` float64 of ``level_data``; NaN where missing.

    A level absent from ``level_data``, a ``None`` value and a point past the
    end of a short column all become NaN, which the column interpolation
    drops exactly as the per-point gather dropped them (#704).
    """
    import numpy as np

    cols = [
        _icon_padded_column(level_data.get(lev), n_points) for lev in model_levels
    ]
    if not cols:
        return np.empty((n_points, 0), dtype=np.float64)
    return np.ascontiguousarray(np.array(cols, dtype=np.float64).T)


def _interpolate_icon_field_into(
    results: list[dict[int, dict[str, float]]],
    p_matrix: "np.ndarray",
    field_data: dict[int, list[float | None]],
    model_levels: list[int],
    field_key: str,
    target_pressures_hpa: list[int],
) -> None:
    """Interpolate one ICON field to pressure levels for every point at once.

    Inserts into ``results`` in the same point/target order as the per-point
    loop it replaces, so the nested dicts keep their key order (#704).
    """
    from weatherbrief.fetch.grib.icon_eu_levels import (
        bounds_for_field,
        interpolate_columns_to_pressure_levels,
    )

    v_matrix = _icon_level_matrix(field_data, model_levels, len(results))
    per_point = interpolate_columns_to_pressure_levels(
        p_matrix, v_matrix, target_pressures_hpa, bounds=bounds_for_field(field_key),
    )
    for pt_levels, interp_result in zip(results, per_point):
        for p_hpa, val in interp_result.items():
            level_fields = pt_levels.get(p_hpa)
            if level_fields is None:
                pt_levels[p_hpa] = {field_key: val}
            else:
                level_fields[field_key] = val


def _derive_clc_cloud_layers(
    pressure_data: dict[int, list[float | None]],
    clc_data: dict[int, list[float | None]],
    n_points: int,
    clc_threshold: float = 5.0,
) -> list[dict[str, float]]:
    """Derive ICAO-band cloud base/top from model-level CLC profiles.

    Scans each point's CLC profile (on native model levels, not interpolated)
    to find where cloud fraction exceeds the threshold, then classifies into
    low/mid/high ICAO bands and returns base_ft/top_ft for each.

    ICAO band boundaries (by pressure):
      low:  surface to 800 hPa  (~6500 ft)
      mid:  800 to 400 hPa      (~6500–23000 ft)
      high: above 400 hPa       (~23000 ft)

    Returns:
        List of dicts (one per point), each with keys like
        ``low_base_ft``, ``low_top_ft``, ``mid_base_ft``, etc.
        Only populated for bands where cloud was detected.
    """
    from weatherbrief.models.analysis import pressure_pa_to_altitude_ft

    # ICAO layer boundaries in Pa
    LOW_TOP_PA = 80_000   # 800 hPa
    MID_TOP_PA = 40_000   # 400 hPa

    model_levels = [lev for lev in sorted(pressure_data.keys()) if lev in clc_data]
    results: list[dict[str, float]] = [{} for _ in range(n_points)]
    if not model_levels or n_points == 0:
        return results

    # Transpose the level columns once into per-point rows (#704) instead of
    # two dict lookups per (point, level).
    p_rows = list(zip(*(
        _icon_padded_column(pressure_data[lev], n_points) for lev in model_levels
    )))
    c_rows = list(zip(*(
        _icon_padded_column(clc_data[lev], n_points) for lev in model_levels
    )))

    for pt_idx in range(n_points):
        # Build (pressure_pa, clc%) pairs
        profile: list[tuple[float, float]] = [
            (p_val, c_val)
            for p_val, c_val in zip(p_rows[pt_idx], c_rows[pt_idx])
            if p_val is not None and c_val is not None
        ]

        if not profile:
            continue

        # Sort by pressure descending (surface/high-pressure first)
        profile.sort(key=lambda x: -x[0])

        # Find contiguous cloud layers, then classify into ICAO bands
        cloud_layers: list[tuple[float, float]] = []  # (base_pa, top_pa)
        in_cloud = False
        base_pa = 0.0
        top_pa = 0.0

        for p_pa, clc in profile:
            if clc >= clc_threshold:
                if not in_cloud:
                    base_pa = p_pa
                    in_cloud = True
                top_pa = p_pa  # keep updating top (lower pressure)
            else:
                if in_cloud:
                    cloud_layers.append((base_pa, top_pa))
                    in_cloud = False
        if in_cloud:
            cloud_layers.append((base_pa, top_pa))

        if not cloud_layers:
            continue

        # Classify each cloud layer into ICAO bands.
        # When multiple disjoint clouds overlap a band, pick the lowest
        # (highest base pressure) — most relevant for flight altitude.
        for band_name, band_min_pa, band_max_pa in [
            ("low",  LOW_TOP_PA, float("inf")),
            ("mid",  MID_TOP_PA, LOW_TOP_PA),
            ("high", 0,          MID_TOP_PA),
        ]:
            best_base_pa: float | None = None
            best_top_pa: float | None = None
            for cl_base_pa, cl_top_pa in cloud_layers:
                # Clamp to band boundaries
                clamped_base = min(cl_base_pa, band_max_pa) if band_max_pa != float("inf") else cl_base_pa
                clamped_top = max(cl_top_pa, band_min_pa)
                if clamped_base <= clamped_top:
                    continue  # no overlap with this band
                # Pick the lowest cloud (highest base pressure = lowest altitude)
                if best_base_pa is None or clamped_base > best_base_pa:
                    best_base_pa = clamped_base
                    best_top_pa = clamped_top

            if best_base_pa is not None and best_top_pa is not None:
                results[pt_idx][f"{band_name}_base_ft"] = round(
                    pressure_pa_to_altitude_ft(best_base_pa),
                )
                results[pt_idx][f"{band_name}_top_ft"] = round(
                    pressure_pa_to_altitude_ft(best_top_pa),
                )

    return results


def decode_icon_eu_per_point_chunked(
    var_bytes: "dict[str, bytes | Path]",
    latitudes: list[float],
    longitudes: list[float],
    target_pressures_hpa: list[int] | None = None,
) -> tuple[list[dict[int, dict[str, float]]], list[dict[str, float]]]:
    """See :func:`_decode_icon_chunked_impl`; the route points only."""
    results, clc_layers, _ = _decode_icon_chunked_impl(
        var_bytes, latitudes, longitudes, target_pressures_hpa,
    )
    return results, clc_layers


def decode_icon_eu_per_point_chunked_corridor(
    var_bytes: "dict[str, bytes | Path]",
    latitudes: list[float],
    longitudes: list[float],
    corridor_latitudes: list[float],
    corridor_longitudes: list[float],
    target_pressures_hpa: list[int] | None = None,
) -> tuple[
    list[dict[int, dict[str, float]]],
    list[dict[str, float]],
    "tuple[list[int], np.ndarray] | None",
]:
    """:func:`decode_icon_eu_per_point_chunked` plus cover at corridor samples (#1131).

    Only ``P`` and ``CLC`` are read at the extra samples, from the fields
    already unpacked for the route points, then ``CLC`` is put on the same
    pressure levels as the route. The third item is ``(levels_hpa, cover)``
    with ``cover`` an ``(n_samples, n_levels)`` float array, NaN where a
    sample has no value (outside the grid, below the model ground), or None
    when ``CLC`` could not be read.
    """
    return _decode_icon_chunked_impl(
        var_bytes, latitudes, longitudes, target_pressures_hpa,
        corridor_latitudes=corridor_latitudes,
        corridor_longitudes=corridor_longitudes,
    )


def _split_level_columns(
    data: dict[int, list[float | None]], n_route: int,
) -> tuple[dict[int, list[float | None]], dict[int, list[float | None]]]:
    """Split ``{level: [route..., corridor...]}`` into its two parts."""
    route = {lev: col[:n_route] for lev, col in data.items()}
    extra = {lev: col[n_route:] for lev, col in data.items()}
    return route, extra


def _decode_icon_chunked_impl(
    var_bytes: "dict[str, bytes | Path]",
    latitudes: list[float],
    longitudes: list[float],
    target_pressures_hpa: list[int] | None = None,
    *,
    corridor_latitudes: list[float] | None = None,
    corridor_longitudes: list[float] | None = None,
) -> tuple[
    list[dict[int, dict[str, float]]],
    list[dict[str, float]],
    "tuple[list[int], np.ndarray] | None",
]:
    """Decode ICON-EU model-level GRIB2 per-variable to limit peak memory.

    Instead of decoding all variables at once (~800MB), this processes one
    variable at a time (~270MB peak), keeping only the small interpolated
    point values between steps.

    Args:
        var_bytes: {variable_name: grib_bytes} — one entry per variable
            (e.g. "p", "qc", "qi", "clc"). Each is concatenated GRIB2 for
            all model levels of that variable, or the ``Path`` of its zarr
            store when it was converted on write (#705).
        latitudes: Target latitudes for interpolation.
        longitudes: Target longitudes for interpolation.
        target_pressures_hpa: Target pressure levels in hPa.

    Returns:
        Tuple of:
        - List of dicts (one per point): [{pressure_hpa: {field: value}}, ...]
        - List of dicts (one per point): CLC-derived cloud layer boundaries
          with keys like ``low_base_ft``, ``low_top_ft``, etc.
        - Corridor cover ``(levels_hpa, cover)`` when corridor samples were
          given (see :func:`decode_icon_eu_per_point_chunked_corridor`), else None.
    """
    import gc

    from weatherbrief.fetch.grib.icon_eu_levels import TARGET_PRESSURE_LEVELS_HPA

    if target_pressures_hpa is None:
        target_pressures_hpa = TARGET_PRESSURE_LEVELS_HPA

    n_points = len(latitudes)
    # Corridor samples (#1131) ride along on the P read and the reads of the
    # cover and icing inputs (#1137).
    corr_lats = list(corridor_latitudes or [])
    corr_lons = list(corridor_longitudes or [])
    n_corr = len(corr_lats) if len(corr_lats) == len(corr_lons) else 0
    corridor_pressure: dict[int, list[float | None]] = {}
    # Model-level columns at the samples, per field key (#1137).
    corridor_fields: dict[str, dict[int, list[float | None]]] = {}
    corridor_out: "tuple[list[int], dict[str, np.ndarray]] | None" = None

    def _read(raw, with_corridor: bool) -> dict[int, list[float | None]]:
        if with_corridor and n_corr:
            return _decode_icon_eu_single_var(
                raw, list(latitudes) + corr_lats, list(longitudes) + corr_lons,
            )
        return _decode_icon_eu_single_var(raw, latitudes, longitudes)

    # Step 1: Decode P (pressure) variable — needed for vertical interpolation.
    # pop() (not get()) so the dict releases the compressed bytes as each
    # variable is consumed — otherwise the whole ~260 MB/hour input set stays
    # resident and the later `del` frees nothing. (#441 efficiency)
    p_bytes = var_bytes.pop("p", b"")
    pressure_data = _read(p_bytes, True)
    del p_bytes
    gc.collect()
    if n_corr and pressure_data:
        pressure_data, corridor_pressure = _split_level_columns(pressure_data, n_points)

    empty_clc_layers: list[dict[str, float]] = [{} for _ in range(n_points)]

    if not pressure_data:
        logger.warning("No pressure (P) data found in ICON-EU GRIB — cannot interpolate")
        return [{} for _ in range(n_points)], empty_clc_layers, None

    model_levels = sorted(pressure_data.keys())
    p_matrix = _icon_level_matrix(pressure_data, model_levels, n_points)
    results: list[dict[int, dict[str, float]]] = [{} for _ in range(n_points)]
    clc_cloud_layers = empty_clc_layers

    # Step 2: Decode each variable one at a time, interpolate, discard.
    # Cloud variables use final field names; sounding variables use raw_ prefix
    # for later unit conversion via _convert_raw_sounding().
    for var_name, field_key in (
        ("qc", "cloud_liquid_water_kg_kg"),
        ("qi", "ice_mixing_ratio_kg_kg"),
        # Precipitating species (#530) — ICON-D2 only; absent bytes are simply
        # skipped below, so an ICON-EU column produces None for all three.
        ("qr", "rain_water_kg_kg"),
        ("qs", "snow_water_kg_kg"),
        ("qg", "graupel_water_kg_kg"),
        ("clc", "cloud_area_fraction_pct"),
        ("t", "raw_temperature_k"),
        ("qv", "raw_specific_humidity_kg_kg"),
        ("u", "raw_u_wind_m_s"),
        ("v", "raw_v_wind_m_s"),
        ("w", "raw_w_m_s"),
    ):
        raw = var_bytes.pop(var_name, b"")  # release bytes as consumed (#441)
        if not raw:
            continue
        with_corridor = var_name in _ICON_CORRIDOR_VARS and bool(corridor_pressure)
        field_data = _read(raw, with_corridor)
        del raw
        gc.collect()

        if not field_data:
            continue
        if with_corridor:
            field_data, corridor_fields[field_key] = _split_level_columns(field_data, n_points)

        # All points in one batched log-p interpolation (#704).
        _interpolate_icon_field_into(
            results, p_matrix, field_data, model_levels, field_key,
            target_pressures_hpa,
        )

        # Derive cloud layer boundaries from model-level CLC before discarding
        if var_name == "clc":
            clc_cloud_layers = _derive_clc_cloud_layers(
                pressure_data, field_data, n_points,
            )

        del field_data
        gc.collect()

    if "cloud_area_fraction_pct" in corridor_fields:
        corridor_out = _icon_corridor_fields(
            corridor_pressure, corridor_fields, n_corr, target_pressures_hpa,
        )
    return results, clc_cloud_layers, corridor_out


# ICON variables read at the corridor samples too: cover (#1131) and the
# icing inputs (#1137).
_ICON_CORRIDOR_VARS = frozenset({"clc", "t", "qv", "qc", "qi", "w"})


def _icon_corridor_fields(
    pressure_data: dict[int, list[float | None]],
    fields_data: dict[str, dict[int, list[float | None]]],
    n_samples: int,
    target_pressures_hpa: list[int],
) -> "tuple[list[int], dict[str, np.ndarray]]":
    """Cover and icing inputs at corridor samples on the route's levels.

    Same log-p interpolation and bounds as the route column, so the sample at
    offset 0 reads exactly what the route point reads, then the route's unit
    conversion (``_convert_raw_sample_arrays``).
    """
    import numpy as np

    from weatherbrief.fetch.grib.icon_eu_levels import (
        bounds_for_field,
        interpolate_columns_to_pressure_levels,
    )

    levels = sorted(pressure_data.keys())
    p_matrix = _icon_level_matrix(pressure_data, levels, n_samples)
    targets = sorted({int(t) for t in target_pressures_hpa}, reverse=True)
    col = {p: j for j, p in enumerate(targets)}
    raw: dict[str, np.ndarray] = {}
    for field_key, data in fields_data.items():
        v_matrix = _icon_level_matrix(data, levels, n_samples)
        per_sample = interpolate_columns_to_pressure_levels(
            p_matrix, v_matrix, target_pressures_hpa,
            bounds=bounds_for_field(field_key),
        )
        arr = np.full((n_samples, len(targets)), np.nan, dtype=np.float64)
        for i, d in enumerate(per_sample):
            for p, v in d.items():
                j = col.get(int(p))
                if j is not None and v is not None:
                    arr[i, j] = v
        raw[field_key] = arr
    return targets, _convert_raw_sample_arrays(raw, targets)


def decode_icon_eu_per_point(
    grib_bytes: bytes,
    latitudes: list[float],
    longitudes: list[float],
    target_pressures_hpa: list[int] | None = None,
) -> list[dict[int, dict[str, float]]]:
    """Decode ICON-EU model-level GRIB2 and interpolate to pressure levels per point.

    Legacy interface — decodes all variables from a single concatenated blob.
    Prefer decode_icon_eu_per_point_chunked() for lower peak memory.

    Args:
        grib_bytes: Concatenated GRIB2 messages from ICON-EU.
        latitudes: Target latitudes for interpolation.
        longitudes: Target longitudes for interpolation.
        target_pressures_hpa: Target pressure levels in hPa.

    Returns:
        List of dicts (one per point): [{pressure_hpa: {field: value}}, ...].
    """
    import cfgrib

    from weatherbrief.fetch.grib.icon_eu_levels import TARGET_PRESSURE_LEVELS_HPA

    if target_pressures_hpa is None:
        target_pressures_hpa = TARGET_PRESSURE_LEVELS_HPA

    n_points = len(latitudes)
    if not grib_bytes:
        return [{} for _ in range(n_points)]

    with tempfile.NamedTemporaryFile(suffix=".grib2", delete=False) as tmp:
        tmp.write(grib_bytes)
        tmp_path = Path(tmp.name)

    try:
        # indexpath="" disables cfgrib's on-disk .idx sidecar. These are
        # one-shot temp files: only the .grib2 gets unlinked, so a written
        # .idx would be orphaned (604 found in the wild). (#441 efficiency)
        datasets = cfgrib.open_datasets(str(tmp_path), backend_kwargs={"indexpath": ""})

        # ICON-EU uses -180 to +180 longitude convention (no normalization needed)
        target_lons = list(longitudes)

        # Collect per-point, per-level values for each variable.
        # Structure: {var_name: {level: [val_for_point_0, val_for_point_1, ...]}}
        point_level_data: dict[str, dict[int, list[float | None]]] = {}

        for ds in datasets:
            # Find the vertical coordinate name for model levels
            level_coord = None
            for coord_name in ("generalVerticalLayer", "generalVertical", "level", "hybrid"):
                if coord_name in ds.dims:
                    level_coord = coord_name
                    break

            for var_name, xr_var in ds.data_vars.items():
                name_lower = str(var_name).lower()

                # Map ICON-EU variable names
                # cfgrib may decode the P field as "p" or "pres" depending
                # on the GRIB shortName mapping.
                if name_lower in ("p", "pres"):
                    field_key = "pressure_pa"
                elif name_lower in _ICON_FULL_VAR_MAP:
                    field_key = _ICON_FULL_VAR_MAP[name_lower]
                else:
                    continue

                if field_key not in point_level_data:
                    point_level_data[field_key] = {}

                # Check if this variable has the model-level dimension
                var_level_coord = None
                for coord_name in ("generalVerticalLayer", "generalVertical", "level", "hybrid"):
                    if coord_name in xr_var.dims:
                        var_level_coord = coord_name
                        break

                if var_level_coord is not None:
                    levels = ds.coords[var_level_coord].values
                    for lev_val in levels:
                        lev = int(float(lev_val))
                        level_data = xr_var.sel({var_level_coord: lev_val})
                        values = _interpolate_per_point(
                            level_data, latitudes, target_lons,
                        )
                        point_level_data[field_key][lev] = values
                else:
                    # Single level — use level from attrs if available
                    lev = int(xr_var.attrs.get("level", xr_var.attrs.get("GRIB_level", 0)))
                    values = _interpolate_per_point(
                        xr_var, latitudes, target_lons,
                    )
                    if lev > 0:
                        point_level_data[field_key][lev] = values

            # Close each dataset immediately to free memory (ICON-EU grids are large)
            ds.close()
        del datasets

        # Now interpolate from model levels to pressure levels per point
        pressure_data = point_level_data.get("pressure_pa", {})
        if not pressure_data:
            logger.warning("No pressure (P) data found in ICON-EU GRIB — cannot interpolate")
            return [{} for _ in range(n_points)]

        # Get sorted model levels
        model_levels = sorted(pressure_data.keys())
        p_matrix = _icon_level_matrix(pressure_data, model_levels, n_points)

        results: list[dict[int, dict[str, float]]] = [{} for _ in range(n_points)]

        _ICON_INTERP_FIELDS = (
            "cloud_liquid_water_kg_kg", "ice_mixing_ratio_kg_kg",
            "rain_water_kg_kg", "snow_water_kg_kg", "graupel_water_kg_kg",
            "raw_temperature_k", "raw_specific_humidity_kg_kg",
            "raw_u_wind_m_s", "raw_v_wind_m_s",
            "raw_w_m_s",
        )
        for field_key in _ICON_INTERP_FIELDS:
            field_data = point_level_data.get(field_key, {})
            if not field_data:
                continue

            _interpolate_icon_field_into(
                results, p_matrix, field_data, model_levels, field_key,
                target_pressures_hpa,
            )

        return results
    except Exception:
        logger.warning("cfgrib failed to decode ICON-EU GRIB2 data", exc_info=True)
        return [{} for _ in range(n_points)]
    finally:
        tmp_path.unlink(missing_ok=True)


def _kg_m2_s_to_mm_h(value: float | None) -> float | None:
    """Precipitation rate kg/m2/s -> mm/h (#566).

    1 kg/m2 of water is 1 mm depth, so the conversion is only the time base.
    GFS publishes CPRAT as an instantaneous rate, unlike ECMWF `cp` and ICON
    `crr` which are accumulated since init and need de-accumulation first.
    """
    if value is None:
        return None
    return round(value * 3600.0, 3)


def build_cloud_diagnostics(
    raw: dict[str, float],
) -> "NWPCloudDiagnostics | None":
    """Convert raw decoded values into an NWPCloudDiagnostics model.

    Unit conversions applied:
    - Pressure (Pa) → altitude (ft) via standard atmosphere
    - Temperature (K) → °C
    - Geopotential height (gpm) → ft (× 3.28084); a ceiling ≥ 9,999 gpm is
      the 20,000 gpm "no ceiling" fill → None (#847)
    - Cloud cover (%) → kept as-is

    Returns None if the raw dict is empty.
    """
    from weatherbrief.models.analysis import (
        NWPCloudDiagnostics,
        NWPCloudLayerDiag,
        pressure_pa_to_altitude_ft,
    )

    if not raw:
        return None

    def _pa_to_ft(key: str) -> float | None:
        val = raw.get(key)
        if val is None or val <= 0:
            return None
        return round(pressure_pa_to_altitude_ft(val))

    def _k_to_c(key: str) -> float | None:
        val = raw.get(key)
        if val is None:
            return None
        return round(val - 273.15, 1)

    def _gpm_to_ft(key: str) -> float | None:
        val = _drop_no_ceiling_fill(raw.get(key))
        if val is None:
            return None
        return round(val * 3.28084)

    def _pct(key: str) -> float | None:
        return raw.get(key)

    low = NWPCloudLayerDiag(
        cover_pct=_pct("low_cover_pct"),
        base_ft=_pa_to_ft("low_base_pa"),
        top_ft=_pa_to_ft("low_top_pa"),
        top_temp_c=_k_to_c("low_top_temp_k"),
    )
    mid = NWPCloudLayerDiag(
        cover_pct=_pct("mid_cover_pct"),
        base_ft=_pa_to_ft("mid_base_pa"),
        top_ft=_pa_to_ft("mid_top_pa"),
        top_temp_c=_k_to_c("mid_top_temp_k"),
    )
    high = NWPCloudLayerDiag(
        cover_pct=_pct("high_cover_pct"),
        base_ft=_pa_to_ft("high_base_pa"),
        top_ft=_pa_to_ft("high_top_pa"),
        top_temp_c=_k_to_c("high_top_temp_k"),
    )

    diag = NWPCloudDiagnostics(
        low=low,
        mid=mid,
        high=high,
        convective_cover_pct=_pct("convective_cover_pct"),
        convective_base_ft=_pa_to_ft("convective_base_pa"),
        convective_top_ft=_pa_to_ft("convective_top_pa"),
        convective_precip_mm_h=_kg_m2_s_to_mm_h(
            raw.get("conv_precip_rate_kg_m2_s")
        ),
        ml_cape_jkg=raw.get("ml_cape_jkg"),
        # NOT a raw pass-through: GFS shares HRRR's negative-CIN convention and
        # its packing noise. See _ncep_cin_jkg.
        ml_cin_jkg=_ncep_cin_jkg(raw),
        total_cover_pct=_pct("total_cover_pct"),
        boundary_cover_pct=_pct("boundary_cover_pct"),
        ceiling_ft=_gpm_to_ft("ceiling_gpm"),
        band_definition="ncep",
    )

    return diag


def decode_icon_eu_cloud_diag_per_point(
    grib_bytes: bytes,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[str, float]]:
    """Decode ICON-EU single-level cloud diagnostic GRIB2 per route point.

    These are single-level variables (CEILING, HBAS_CON, HTOP_CON) with
    no pressure dimension. Uses _ICON_CLOUD_DIAG_FIELD_MAP to identify
    variables by shortName.

    ICON-EU uses -180 to +180 longitude convention (no normalization needed).

    Returns:
        List of flat dicts (one per point): [{field_name: raw_value_m, ...}, ...].
        Raw values are in meters (native ICON-EU units).
    """
    import cfgrib

    n_points = len(latitudes)
    if not grib_bytes:
        return [{} for _ in range(n_points)]
    if _is_native_icon_blob(grib_bytes):
        return _decode_icon_cloud_diag_native(grib_bytes, latitudes, longitudes)

    with tempfile.NamedTemporaryFile(suffix=".grib2", delete=False) as tmp:
        tmp.write(grib_bytes)
        tmp_path = Path(tmp.name)

    try:
        # indexpath="" disables cfgrib's on-disk .idx sidecar. These are
        # one-shot temp files: only the .grib2 gets unlinked, so a written
        # .idx would be orphaned (604 found in the wild). (#441 efficiency)
        datasets = cfgrib.open_datasets(str(tmp_path), backend_kwargs={"indexpath": ""})
        # ICON-EU uses -180 to +180 (same as route points)
        target_lons = list(longitudes)
        results: list[dict[str, float]] = [{} for _ in range(n_points)]

        for ds in datasets:
            for var_name, xr_var in ds.data_vars.items():
                short_name = str(var_name).lower()
                field_name = _ICON_CLOUD_DIAG_FIELD_MAP.get(short_name)
                if field_name is None:
                    continue

                values = _interpolate_per_point(
                    xr_var, latitudes, target_lons,
                )
                for i, val in enumerate(values):
                    if val is not None and field_name not in results[i]:
                        results[i][field_name] = val

        for ds in datasets:
            ds.close()

        return results
    except Exception:
        logger.warning("cfgrib failed to decode ICON-EU cloud diag GRIB2", exc_info=True)
        return [{} for _ in range(n_points)]
    finally:
        tmp_path.unlink(missing_ok=True)


def _is_native_icon_blob(grib_bytes: "bytes | Path") -> bool:
    """True when the blob's first message is on an ICON native grid (#974)."""
    from weatherbrief.fetch.grib.grib_reader import iter_messages

    try:
        for msg in iter_messages(grib_bytes):
            return bool(msg.uuid)
    except Exception:
        # Not readable here: let the cfgrib path try, and fail, with its own error.
        logger.debug("ICON blob header unreadable; treating as lat-lon", exc_info=True)
        return False
    return False


def _decode_icon_cloud_diag_native(
    grib_bytes: bytes,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[str, float]]:
    """Native-grid body of :func:`decode_icon_eu_cloud_diag_per_point` (#974).

    Same field identification as the cfgrib path: the message's cfgrib name
    (``cfVarName``, else ``shortName``) through ``_ICON_CLOUD_DIAG_FIELD_MAP``,
    with the raw ``shortName`` as a second chance. First message per field
    wins, as cfgrib's first dataset did.
    """
    import numpy as np

    from weatherbrief.fetch.grib.grib_reader import iter_messages
    from weatherbrief.fetch.grib.icon_grid import gather_native

    n_points = len(latitudes)
    results: list[dict[str, float]] = [{} for _ in range(n_points)]
    targets_lat = np.asarray(latitudes, dtype=np.float64)
    targets_lon = np.asarray(longitudes, dtype=np.float64)
    weights: dict[str, tuple] = {}
    try:
        for msg in iter_messages(grib_bytes):
            if not msg.uuid:
                continue
            field_name = _ICON_CLOUD_DIAG_FIELD_MAP.get(msg.var.lower())
            if field_name is None:
                field_name = _ICON_CLOUD_DIAG_FIELD_MAP.get(msg.short_name.lower())
            if field_name is None:
                continue
            if msg.uuid not in weights:
                weights[msg.uuid] = _native_grid_weights(
                    msg.uuid, targets_lat, targets_lon, grib_bytes,
                )
            grid, nw = weights[msg.uuid]
            if grid is None or not nw.inb_idx.size:
                continue
            values = msg.native_values()
            if values is None or values.size != grid.n_cells:
                continue
            gathered = gather_native(values, nw)
            for k, idx in enumerate(nw.inb_idx):
                val = float(gathered[k])
                if not math.isnan(val) and field_name not in results[idx]:
                    results[idx][field_name] = val
    except Exception:
        logger.warning("Failed to decode native ICON cloud diag GRIB2", exc_info=True)
    return results


def decode_icon_surface_per_point(
    var_sources: dict[str, "Path | str | bytes"],
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[str, float]]:
    """Decode ICON single-level SURFACE fields, one file per variable (#912).

    ``var_sources`` maps the DWD variable name (``t_2m``, ``pmsl``,
    ``tot_prec`` …) to that variable's own single-message file. The output is
    keyed by that same name, never by the decoded shortName: DWD products
    decode under names that are not the product name (RAIN_CON reads as
    ``crr``, and #530 could not confirm several others), so a file-per-
    variable layout identifies the field by where it came from, like the D2
    explicit-convection blobs (#462).

    Direct eccodes read through ``grib_reader`` and the shared bilinear
    weights (longitude convention aligned per grid, #673; zero-weight edge
    rule, #674). The first regular lat/lon message of each file is used. A
    target outside the grid, or on masked cells, gets no key — missing, not 0.

    Returns one flat dict per target point: ``{variable: native value}``.
    """
    import numpy as np

    n_points = len(latitudes)
    results: list[dict[str, float]] = [{} for _ in range(n_points)]
    targets_lat = np.asarray(latitudes, dtype=np.float64)
    targets_lon = np.asarray(longitudes, dtype=np.float64)

    for var, source in var_sources.items():
        for idx, val in _gather_first_field(
            source, targets_lat, targets_lon, f"ICON surface {var}",
        ).items():
            results[idx][var] = val
    return results


def _gather_first_field(
    source: "Path | str | bytes",
    targets_lat,
    targets_lon,
    label: str,
) -> dict[int, float]:
    """Values of a file's first regular lat/lon (bilinear) or ICON native-grid
    (``icon_grid`` weights, #974) message at the targets.

    ``{target index: value}``; a target outside the grid or on masked cells is
    absent (missing, not 0). Never raises: a decode failure is logged under
    ``label`` and returns what was gathered so far (nothing). Shared by the
    one-field-per-file ICON decoders (surface #912, pressure levels #914).
    """
    from weatherbrief.fetch.grib.grib_reader import gather_bilinear, iter_messages

    out: dict[int, float] = {}
    try:
        for msg in iter_messages(source):
            if msg.uuid:
                # ICON native grid (#974).
                from weatherbrief.fetch.grib.icon_grid import gather_native

                ngrid, nw = _native_grid_weights(msg.uuid, targets_lat, targets_lon, source)
                if ngrid is None or not nw.inb_idx.size:
                    break
                values = msg.native_values()
                if values is None or values.size != ngrid.n_cells:
                    logger.warning("%s: value count disagrees with native grid", label)
                    break
                gathered = gather_native(values, nw)
                for k, idx in enumerate(nw.inb_idx):
                    val = float(gathered[k])
                    if not math.isnan(val):
                        out[int(idx)] = val
                break
            grid = msg.grid()
            if grid is None:
                continue
            bw = _bilinear_grid_weights(grid.lats, grid.lons, targets_lat, targets_lon)
            if bw is None or not bw.inb_idx.size:
                break
            values = msg.values(grid)
            if values is None:
                logger.warning("%s: value count disagrees with grid", label)
                break
            gathered = gather_bilinear(values, bw)
            for k, idx in enumerate(bw.inb_idx):
                val = float(gathered[k])
                if not math.isnan(val):
                    out[int(idx)] = val
            break
    except Exception:
        logger.warning("%s: decode failed", label, exc_info=True)
    return out


# ICON pressure-level file variable → the raw key ``_convert_raw_sounding``
# reads (#914). ``fi`` is geopotential (m²/s²), ``relhum`` RH over water (%).
ICON_PRESSURE_RAW_KEYS: dict[str, str] = {
    "t": "raw_temperature_k",
    "relhum": "raw_relative_humidity_pct",
    "u": "raw_u_wind_m_s",
    "v": "raw_v_wind_m_s",
    "fi": "raw_geopotential_m2_s2",
}


def decode_icon_pressure_per_point(
    level_sources: dict[int, dict[str, "Path | str | bytes"]],
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[int, dict[str, float]]]:
    """Decode ICON pressure-level files, one file per (level, variable) (#914).

    ``level_sources`` is ``{level_hpa: {dwd_variable: file}}`` with the
    variables of :data:`ICON_PRESSURE_RAW_KEYS`. Like the surface decoder, a
    field is identified by its file, not its decoded shortName.

    Returns one ``{level_hpa: {raw_key: value}}`` dict per target point, the
    shape ``build_pressure_levels_from_grib`` takes. A level with no value for
    a point is absent from that point's dict.
    """
    import numpy as np

    n_points = len(latitudes)
    results: list[dict[int, dict[str, float]]] = [{} for _ in range(n_points)]
    targets_lat = np.asarray(latitudes, dtype=np.float64)
    targets_lon = np.asarray(longitudes, dtype=np.float64)

    for level, var_sources in level_sources.items():
        for var, source in var_sources.items():
            raw_key = ICON_PRESSURE_RAW_KEYS.get(var)
            if raw_key is None:
                continue
            for idx, val in _gather_first_field(
                source, targets_lat, targets_lon, f"ICON {var} {level} hPa",
            ).items():
                results[idx].setdefault(int(level), {})[raw_key] = val
    return results


def build_icon_surface_snapshot(raw: dict[str, float]) -> dict[str, float | None]:
    """ICON instantaneous surface fields in ``HourlyForecast`` units (#912).

    ``raw`` is one point from :func:`decode_icon_surface_per_point`. The
    accumulated fields (``tot_prec``, ``rain_*``, ``snow_*``) are NOT handled
    here: they need the previous step and are de-accumulated in the ICON
    enrichment loop.

    - K → °C (``t_2m``, ``td_2m``); RH from ``relhum_2m``, else from T/Td.
    - m/s → kt (wind and the ``vmax_10m`` gust), direction meteorological.
    - Pa → hPa (``pmsl``, ``ps``).
    - ``vis`` already m; ``hzerocl`` already m above MSL — a negative value is
      DWD's "no 0 °C level in the column" fill and reads as None.
    """
    out: dict[str, float | None] = {
        "temperature_2m_c": None,
        "dewpoint_2m_c": None,
        "relative_humidity_2m_pct": None,
        "wind_speed_10m_kt": None,
        "wind_direction_10m_deg": None,
        "wind_gusts_10m_kt": None,
        "pressure_msl_hpa": None,
        "surface_pressure_hpa": None,
        "visibility_m": None,
        "freezing_level_m": None,
    }
    if not raw:
        return out

    t_k = raw.get("t_2m")
    td_k = raw.get("td_2m")
    if t_k is not None:
        out["temperature_2m_c"] = t_k - 273.15
    if td_k is not None:
        out["dewpoint_2m_c"] = td_k - 273.15
    rh = raw.get("relhum_2m")
    if rh is not None:
        out["relative_humidity_2m_pct"] = min(100.0, max(0.0, rh))
    elif t_k is not None and td_k is not None:
        out["relative_humidity_2m_pct"] = relative_humidity_from_dewpoint_pct(
            t_k - 273.15, td_k - 273.15,
        )

    u = raw.get("u_10m")
    v = raw.get("v_10m")
    if u is not None and v is not None:
        speed_ms = math.sqrt(u * u + v * v)
        out["wind_speed_10m_kt"] = speed_ms * _KT_PER_MS
        out["wind_direction_10m_deg"] = (
            (math.atan2(-u, -v) * 180.0 / math.pi) % 360.0 if speed_ms > 0.01 else 0.0
        )
    gust = raw.get("vmax_10m")
    if gust is not None and gust >= 0:
        out["wind_gusts_10m_kt"] = gust * _KT_PER_MS

    pmsl = raw.get("pmsl")
    if pmsl is not None:
        out["pressure_msl_hpa"] = pmsl / 100.0
    ps = raw.get("ps")
    if ps is not None:
        out["surface_pressure_hpa"] = ps / 100.0

    vis = raw.get("vis")
    if vis is not None and vis >= 0:
        out["visibility_m"] = vis
    hzerocl = raw.get("hzerocl")
    if hzerocl is not None and hzerocl >= 0:
        out["freezing_level_m"] = hzerocl
    return out


_M_TO_FT = 3.28084

# One "no ceiling" cut-off for every model (#847). ICON's CEILING (~16 km,
# not a single constant) and the NCEP HGT cloudCeiling (20,000 gpm) report
# "no ceiling" as a large fill value, not missing; ECMWF's 9999 m is already
# dropped in ``build_ecmwf_cloud_diagnostics``. Same rule and rationale: a
# ceiling (or cloud base) at or above 9,999 m (~FL330) is operationally no
# ceiling, so it reads as None. Convective TOPS are not cut: real towers
# exceed it (#807).
_NO_CEILING_FLOOR_M = 9999.0


def _drop_no_ceiling_fill(val: float | None) -> float | None:
    """Height in m / gpm, or None when it is the "no ceiling" fill (#847)."""
    if val is None or val >= _NO_CEILING_FLOOR_M:
        return None
    return val


def _opt_float(raw: dict[str, float], key: str) -> float | None:
    """Pass a raw GRIB value through as a float, or None when absent.

    Shared by the ICON-EU and ECMWF cloud-diagnostic builders for fields that
    need no unit conversion (J/kg, °C). (#283)
    """
    val = raw.get(key)
    return float(val) if val is not None else None


def _normalize_model_cin(
    raw: dict[str, float],
    key: str,
    *,
    drop_at_or_below: float | None = None,
    drop_at_or_above: float | None = None,
) -> float | None:
    """Normalize a model CIN magnitude to the app's internal signed convention.

    Both ECMWF ``mlcin100`` and DWD ICON ``CIN_ML`` report convective
    inhibition as a NON-NEGATIVE magnitude in J/kg (larger = stronger cap;
    verified against cached GRIB — ECMWF values ≥ 0, ICON up to +1585 J/kg).
    The rest of the app — MetPy sounding CIN and the convective suppression
    gate (``eff_cin < -200``) — uses the opposite sign: CIN is NEGATIVE, more
    negative = stronger cap. Passing the raw positive magnitude straight
    through meant genuine strong model caps never suppressed. (#441 finding #2)

    Normalization:
    - Provider "undefined" sentinels are dropped to None: ECMWF ``9999``
      (``drop_at_or_above=9998``; usually already masked to NaN by cfgrib, this
      is a defensive net) and ICON ``-999.9`` (``drop_at_or_below=-900``).
    - Any residual negative (ICON packed-zero ≈ -0.025, or an interpolation
      artifact where a sentinel bled into a neighbour) is floored to 0 — no
      cap — rather than read as an implausibly strong one.
    - The remaining non-negative magnitude is negated to the internal
      convention: ``+1585 → -1585``.
    """
    val = raw.get(key)
    if val is None:
        return None
    if drop_at_or_below is not None and val <= drop_at_or_below:
        return None
    if drop_at_or_above is not None and val >= drop_at_or_above:
        return None
    return -max(0.0, float(val))


def _k_index_to_c(raw: dict[str, float], key: str) -> float | None:
    """K-index normalized to °C.

    ECMWF GRIB2 delivers ``kx`` in Kelvin: the K-index formula
    (T₈₅₀+Td₈₅₀+Td₇₀₀ − T₅₀₀ − T₇₀₀) has 3 positive and 2 negative temperature
    terms, so a Kelvin computation carries a +273.15 offset. A real K-index in °C
    never exceeds ~45, while a Kelvin one is always >100 — so a value above 100 is
    unambiguously Kelvin and is converted. This is robust whether the source emits
    K or °C (Total Totals is immune: its 2 positive / 2 negative terms cancel the
    offset). (#283 review)

    Source unit reference: ECMWF GRIB2 parameter ``kx`` (paramId 260121,
    "K index") is documented in Kelvin in the ECMWF parameter database
    (https://codes.ecmwf.int/grib/param-db/260121). If that encoding ever
    changes, re-verify here rather than relying solely on the >100 heuristic.
    """
    val = raw.get(key)
    if val is None:
        return None
    val = float(val)
    return val - 273.15 if val > 100.0 else val


def build_icon_cloud_diagnostics(
    raw: dict[str, float],
) -> "NWPCloudDiagnostics | None":
    """Convert raw ICON-EU decoded values into an NWPCloudDiagnostics model.

    ICON-EU reports heights in meters (not gpm or Pa like GFS).
    Cloud cover percentages (CLCL/CLCM/CLCH/CLCT) are 0–100 and kept as-is.

    Unit conversions applied:
    - meters → feet (× 3.28084); ceiling / convective base ≥ 9,999 m are the
      ~16 km "no ceiling" fill → None (#847)

    Returns None if the raw dict is empty or no fields are populated.
    """
    from weatherbrief.models.analysis import (
        NWPCloudDiagnostics,
        NWPCloudLayerDiag,
    )

    if not raw:
        return None

    def _m_to_ft(key: str, *, no_ceiling_fill: bool = False) -> float | None:
        val = raw.get(key)
        if no_ceiling_fill:
            val = _drop_no_ceiling_fill(val)
        if val is None or val < 0:
            return None
        return round(val * _M_TO_FT)

    def _pct(key: str) -> float | None:
        return raw.get(key)

    # Ceiling and base drop the ~16 km "no ceiling" fill (#847); the
    # convective top keeps genuine tower heights.
    ceiling_ft = _m_to_ft("ceiling_m", no_ceiling_fill=True)
    convective_base_ft = _m_to_ft("convective_cloud_base_m", no_ceiling_fill=True)
    convective_top_ft = _m_to_ft("convective_cloud_top_m")
    low_cover = _pct("low_cover_pct")
    mid_cover = _pct("mid_cover_pct")
    high_cover = _pct("high_cover_pct")
    total_cover = _pct("total_cover_pct")
    ml_cape = _opt_float(raw, "ml_cape_jkg")  # instantaneous (#283)
    # ICON CIN_ML is a positive magnitude with -999.9 as the undefined
    # sentinel → convert to internal negative convention. (#441 finding #2)
    ml_cin = _normalize_model_cin(raw, "ml_cin_jkg", drop_at_or_below=-900.0)
    # Parameterized-convection extras (#530), ICON-EU only. Both are
    # non-negative energies; DWD uses -999.9 for undefined on this feed, so
    # drop anything negative rather than propagate a sentinel as a value.
    lpi_con_max = _opt_float(raw, "lpi_con_max_j_kg")
    if lpi_con_max is not None and lpi_con_max < 0:
        lpi_con_max = None
    conv_cape = _opt_float(raw, "conv_cape_jkg")
    if conv_cape is not None and conv_cape < 0:
        conv_cape = None

    # Only create diagnostics if at least one field is populated
    has_any = (
        ceiling_ft is not None
        or convective_base_ft is not None
        or convective_top_ft is not None
        or low_cover is not None
        or mid_cover is not None
        or high_cover is not None
        or total_cover is not None
        or ml_cape is not None
        or ml_cin is not None
        or lpi_con_max is not None
        or conv_cape is not None
    )
    if not has_any:
        return None

    return NWPCloudDiagnostics(
        low=NWPCloudLayerDiag(cover_pct=low_cover),
        mid=NWPCloudLayerDiag(cover_pct=mid_cover),
        high=NWPCloudLayerDiag(cover_pct=high_cover),
        total_cover_pct=total_cover,
        ceiling_ft=ceiling_ft,
        convective_base_ft=convective_base_ft,
        convective_top_ft=convective_top_ft,
        ml_cape_jkg=ml_cape,
        ml_cin_jkg=ml_cin,
        lpi_con_max_j_kg=lpi_con_max,
        conv_cape_jkg=conv_cape,
    )


# ---------------------------------------------------------------------------
# ICON-D2 explicit-convection decode (#462) — message-level, corridor extrema
# ---------------------------------------------------------------------------
#
# The D2 explicit storm fields are NOT decoded through the cfgrib cloud-diag
# path above, for two reasons:
# - Sub-hourly message structure: an `echotop` file carries FOUR 15-min
#   `min_pres` messages per forecast hour. cfgrib would either merge them along
#   a step dimension or split datasets unpredictably; the consumer must select
#   messages by their step window explicitly, never trust the merge (#462
#   verified structure).
# - Corridor extrema: per-point bilinear sampling defeats a 2.2 km model — a
#   storm cell between 10 NM route points (or displaced a few km by timing
#   error) vanishes, making D2 LESS likely to fire than coarse models. These
#   fields therefore reduce over a neighbourhood mask (max; min pressure for
#   echo top; signed argmax|uh| for helicity) instead of interpolating. This is
#   deliberately a different code path from `_interpolate_per_point`.

# Route-buffer kernel radius for corridor extrema (NM). v1 starting point per
# #462; values in the payload are corridor maxima over this buffer, not
# centreline point values.
ICON_D2_CORRIDOR_RADIUS_NM = 10.0

# Reflectivity at/below this is "no echo": the D2 encoder floors quiet columns
# at −150 dBZ (a VALID quiet value, not missing data) — normalize to None so a
# physically meaningless floor never shows up as a number. Distinguishing
# quiet-None from unavailable-None is the completeness flags' job.
_D2_DBZ_QUIET_MAX_DBZ = -100.0

# `min_pres` sentinel: −999 Pa means "no 18 dBZ echo in this window".
_D2_ECHOTOP_NO_ECHO_PA = -998.0

# Substitute for bitmap-missing cells during decode (native D2 domain is not a
# lat/lon rectangle; ~17% of the regular-ll grid is masked).
_D2_MISSING_VALUE = -1.0e30

_NM_PER_DEG_LAT = 60.0


def _to_180(lon: float) -> float:
    """0–360 → −180..+180, the convention route points use.

    The D2 regular-lat-lon product spans 3.94°W–20.34°E, so it does not wrap
    the antimeridian once normalized — the axis stays monotonic ascending and
    needs no seam handling.
    """
    return lon - 360.0 if lon > 180.0 else lon


def _d2_read_message_grid(gid) -> "tuple[np.ndarray, np.ndarray, np.ndarray] | None":
    """Read one regular-ll GRIB message into (lats_axis, lons_axis, values).

    Returns ascending-lat/lon axes with the values array reordered to match,
    and NaN where the bitmap marks cells missing. None for a degenerate grid.
    """
    import eccodes
    import numpy as np

    ni = int(eccodes.codes_get(gid, "Ni"))
    nj = int(eccodes.codes_get(gid, "Nj"))
    if ni < 2 or nj < 2:
        return None
    lat_first = float(eccodes.codes_get(gid, "latitudeOfFirstGridPointInDegrees"))
    lat_last = float(eccodes.codes_get(gid, "latitudeOfLastGridPointInDegrees"))
    lon_first = float(eccodes.codes_get(gid, "longitudeOfFirstGridPointInDegrees"))
    lon_last = float(eccodes.codes_get(gid, "longitudeOfLastGridPointInDegrees"))
    # DWD delivers these keys in the 0–360 convention: the D2 domain's western
    # edge (3.94°W) reads 356.06. Route points are −180..+180, so the raw axis
    # matches nothing — and 356.06 > 20.34 also mis-fires the descending-flip
    # below, mirroring the grid east–west. cfgrib normalizes this for us on the
    # other decode paths (verified: its axis reads −3.940 .. 20.340 for the
    # same message), which is exactly why the eccodes path has to do it here.
    lon_first, lon_last = _to_180(lon_first), _to_180(lon_last)

    eccodes.codes_set(gid, "missingValue", _D2_MISSING_VALUE)
    values = np.asarray(eccodes.codes_get_values(gid), dtype=np.float64)
    if values.size != ni * nj:
        return None
    grid = values.reshape(nj, ni)
    grid[grid == _D2_MISSING_VALUE] = np.nan

    lats = np.linspace(lat_first, lat_last, nj)
    lons = np.linspace(lon_first, lon_last, ni)
    if lats[0] > lats[-1]:
        lats = lats[::-1]
        grid = grid[::-1, :]
    if lons[0] > lons[-1]:
        lons = lons[::-1]
        grid = grid[:, ::-1]
    return lats, lons, grid


_KM_PER_NM = 1.852


def _d2_read_field(gid, source=None):
    """One D2 message as a corridor-reducible field, or None.

    ``("ll", lats_axis, lons_axis, grid)`` for the legacy regular lat-lon
    product (:func:`_d2_read_message_grid`), ``("native", IconNativeGrid,
    values)`` for the v1 feed's native grid (#974), values 1-D with
    bitmap-masked cells NaN.
    """
    import eccodes
    import numpy as np

    grid_type = str(eccodes.codes_get(gid, "gridType"))
    if grid_type != "unstructured_grid":
        parsed = _d2_read_message_grid(gid)
        return None if parsed is None else ("ll", *parsed)
    from weatherbrief.fetch.grib.icon_grid import find_grid

    uuid = str(eccodes.codes_get(gid, "uuidOfHGrid", str))
    grid = find_grid(uuid, source)
    if grid is None:
        return None
    eccodes.codes_set(gid, "missingValue", _D2_MISSING_VALUE)
    values = np.asarray(eccodes.codes_get_values(gid), dtype=np.float64)
    if values.size != grid.n_cells:
        return None
    values[values == _D2_MISSING_VALUE] = np.nan
    return ("native", grid, values)


def _d2_field_cells(field, lat: float, lon: float, radius_nm: float, values=None):
    """Valid (non-NaN) cell values within ``radius_nm`` of a point, or None.

    Dispatches on :func:`_d2_read_field`'s kind. ``values`` replaces the
    field's own values (same layout), for the echo-top sentinel pass. None
    when the buffer is not wholly inside the grid, same as the lat-lon rule
    (:func:`_d2_corridor_window`): a native corridor running off the grid's
    edge is unavailable, not smaller.
    """
    if field[0] == "ll":
        _, lats_axis, lons_axis, grid = field
        return _d2_corridor_cells(
            lats_axis, lons_axis, grid if values is None else values, lat, lon, radius_nm,
        )
    import numpy as np

    _, grid, own = field
    vals = own if values is None else values
    radius_km = radius_nm * _KM_PER_NM
    if not grid.buffer_inside(lat, lon, radius_km):
        return None
    cells = vals[grid.cells_within(lat, lon, radius_km)]
    return cells[~np.isnan(cells)]


def _d2_field_values(field):
    """The field's value array (2-D lat-lon grid or 1-D native cells)."""
    return field[3] if field[0] == "ll" else field[2]


def _d2_corridor_window(
    lats_axis: "np.ndarray",
    lons_axis: "np.ndarray",
    lat: float,
    lon: float,
    radius_nm: float,
) -> "tuple[int, int, int, int, float] | None":
    """Index window ``(j0, j1, i0, i1, coslat)`` for a point's corridor buffer.

    Returns None unless the ENTIRE buffer lies inside the grid extent. Testing
    the buffer rather than just the centreline is the point: ``searchsorted``
    silently clips its window at the array bounds, so a point within
    ``radius_nm`` of the outer edge would otherwise reduce over a truncated
    corridor and still report it complete — and it defeats the validity-mask
    gate outright, whose valid-cell and all-cell counts are then truncated
    identically and can never disagree (external #462 review of PR #463).
    An edge corridor is UNAVAILABLE, the same verdict as an all-masked one.
    """
    import numpy as np

    coslat = math.cos(math.radians(lat))
    if coslat <= 0.01:
        return None
    dlat = radius_nm / _NM_PER_DEG_LAT
    dlon = radius_nm / (_NM_PER_DEG_LAT * coslat)

    if not (lats_axis[0] <= lat - dlat and lat + dlat <= lats_axis[-1]):
        return None
    if not (lons_axis[0] <= lon - dlon and lon + dlon <= lons_axis[-1]):
        return None

    j0 = int(np.searchsorted(lats_axis, lat - dlat, side="left"))
    j1 = int(np.searchsorted(lats_axis, lat + dlat, side="right"))
    i0 = int(np.searchsorted(lons_axis, lon - dlon, side="left"))
    i1 = int(np.searchsorted(lons_axis, lon + dlon, side="right"))
    if j1 <= j0 or i1 <= i0:
        return None
    return j0, j1, i0, i1, coslat


def _d2_corridor_cells(
    lats_axis: "np.ndarray",
    lons_axis: "np.ndarray",
    grid: "np.ndarray",
    lat: float,
    lon: float,
    radius_nm: float,
) -> "np.ndarray | None":
    """Return the valid (non-NaN) cell values within ``radius_nm`` of a point.

    None when the point's buffer is not wholly inside the grid extent (see
    :func:`_d2_corridor_window`) — callers treat that as an invalid corridor,
    same as an all-masked one. The kernel is an exact distance test over a
    small bounding-box window, not a lat/lon rectangle, so it is genuinely
    circular.
    """
    import numpy as np

    window = _d2_corridor_window(lats_axis, lons_axis, lat, lon, radius_nm)
    if window is None:
        return None
    j0, j1, i0, i1, coslat = window

    sub = grid[j0:j1, i0:i1]
    sub_lats = lats_axis[j0:j1][:, None]
    sub_lons = lons_axis[i0:i1][None, :]

    # Equirectangular distance is accurate to <0.1% at a 10 NM scale.
    dist_nm = _NM_PER_DEG_LAT * np.sqrt(
        (sub_lats - lat) ** 2 + ((sub_lons - lon) * coslat) ** 2
    )
    cells = sub[dist_nm <= radius_nm]
    return cells[~np.isnan(cells)]


def _d2_reduce(
    cells: "np.ndarray | None", mode: str
) -> tuple[float | None, bool]:
    """Reduce corridor cells → (value, corridor_valid).

    ``corridor_valid`` False = no valid (unmasked, in-grid) cells — the channel
    is UNAVAILABLE here, which is different from a quiet 0/None value.
    """
    import numpy as np

    if cells is None or cells.size == 0:
        return None, False
    if mode == "max":
        return float(np.max(cells)), True
    if mode == "min":
        return float(np.min(cells)), True
    if mode == "absmax":
        # Signed value at the argmax of |x| — keeps the payload's signed
        # promise for updraft helicity (anticyclonic rotation is negative).
        return float(cells[int(np.argmax(np.abs(cells)))]), True
    raise ValueError(f"unknown reduction mode {mode!r}")


def _d2_message_step_minutes(gid) -> tuple[int, int]:
    """(startStep, endStep) of a message in minutes since init.

    Parsed from the ``stepRange`` string, whose delivered forms on the D2 feed
    are ``"705-720m"`` / ``"0-735m"`` (minutes, trailing ``m``) and ``"11-12"``
    / ``"0-12"`` (hours, no suffix) — plus single-value forms for instant
    steps. Reading ``startStep``/``endStep`` as integers is NOT reliable here:
    eccodes converts them to hours (truncating sub-hourly steps), which is
    exactly the merge-blindness #462 warns about.
    """
    import eccodes

    step_range = str(eccodes.codes_get(gid, "stepRange"))
    # The 'm' suffix may sit on the range ("705-720m") or on each part
    # ("705m-720m", eccodes-written form); either way the range is minutes.
    in_minutes = "m" in step_range
    parts = [p.rstrip("m") for p in step_range.split("-")]
    try:
        if len(parts) == 2:
            start, end = int(parts[0]), int(parts[1])
        else:
            start = end = int(parts[0])
    except ValueError:
        raise ValueError(f"unparseable GRIB stepRange {step_range!r}")
    if not in_minutes:
        start, end = start * 60, end * 60
    return start, end


def _d2_iter_messages(grib_bytes: bytes):
    """Yield (gid) for each message in a GRIB byte blob; releases handles."""
    import eccodes

    with tempfile.NamedTemporaryFile(suffix=".grib2", delete=False) as tmp:
        tmp.write(grib_bytes)
        tmp_path = Path(tmp.name)
    try:
        with open(tmp_path, "rb") as f:
            while True:
                gid = eccodes.codes_grib_new_from_file(f)
                if gid is None:
                    break
                try:
                    yield gid
                finally:
                    eccodes.codes_release(gid)
    finally:
        tmp_path.unlink(missing_ok=True)


# Reduction mode per explicit-convection variable (hour-max single-message
# fields). `echotop` has bespoke multi-message handling below.
_D2_HOUR_MAX_MODES = {
    "dbz_ctmax": "max",
    "lpi_max": "max",
    "w_ctmax": "max",
    "uh_max": "absmax",
}


def decode_icon_d2_explicit_conv_per_point(
    var_bytes: dict[str, bytes],
    latitudes: list[float],
    longitudes: list[float],
    radius_nm: float = ICON_D2_CORRIDOR_RADIUS_NM,
) -> list[dict]:
    """Decode ICON-D2 explicit-convection fields to per-point corridor extrema.

    Args:
        var_bytes: {variable_name: raw GRIB2 bytes for ONE forecast hour's
            file}, keyed by the fetch variable names in
            ``ICON_D2_EXPLICIT_CONV_VARIABLES``. Keying by variable (one file
            per variable on the DWD feed) removes any dependence on eccodes
            shortName mappings.
        latitudes / longitudes: route points.
        radius_nm: corridor buffer radius.

    Returns one dict per route point:
        - for dbz_ctmax / lpi_max / w_ctmax / uh_max:
            ``{var: (value | None, corridor_valid)}`` — the hour-max (signed
            argmax|uh| for helicity). ``corridor_valid`` False = channel
            unavailable here. dbz values at/below the −100 dBZ quiet bar
            normalize to None (valid + None = genuinely quiet).
        - ``"echotop_quarters"``: ``{end_minute: (min_pres_pa | None, valid)}``
            one entry per decoded 15-min window; value None with valid True =
            no 18 dBZ echo in that window (sentinel −999). The HOURLY echo top
            is constructed by the enrichment loop from the four windows ending
            in (H−1, H] — three of them live in the PREVIOUS hour's file, so
            it cannot be built here.

    Message selection is explicit by step window (minutes since init):
    hour-max fields take the message ending on the hour with the widest
    window; echotop keeps every quarter window keyed by its end minute.
    """
    n_points = len(latitudes)
    results: list[dict] = [
        {"echotop_quarters": {}} for _ in range(n_points)
    ]
    if not var_bytes:
        return results

    for var, grib_bytes in var_bytes.items():
        if not grib_bytes:
            continue
        try:
            if var in _D2_HOUR_MAX_MODES:
                _d2_decode_hour_field(
                    var, grib_bytes, latitudes, longitudes, radius_nm, results,
                )
            elif var == "echotop":
                _d2_decode_echotop(
                    grib_bytes, latitudes, longitudes, radius_nm, results,
                )
            else:
                logger.debug("Unknown D2 explicit-conv variable %s, skipping", var)
        except Exception:
            logger.warning(
                "Failed to decode ICON-D2 explicit-conv %s", var, exc_info=True,
            )

    return results


def _d2_decode_hour_field(
    var: str,
    grib_bytes: bytes,
    latitudes: list[float],
    longitudes: list[float],
    radius_nm: float,
    results: list[dict],
) -> None:
    """Decode a single-value-per-hour hour-max field to corridor extrema."""
    # Pick the message: end on the hour; among those, the widest window (a
    # defensive tiebreak in case DWD ever adds quarter-hour messages to these
    # hour-max files).
    best: tuple[int, tuple] | None = None  # (window_minutes, grid_tuple)
    for gid in _d2_iter_messages(grib_bytes):
        start_m, end_m = _d2_message_step_minutes(gid)
        if end_m % 60 != 0:
            continue
        parsed = _d2_read_field(gid, grib_bytes)
        if parsed is None:
            continue
        window = end_m - start_m
        if best is None or window > best[0]:
            best = (window, parsed)
    if best is None:
        return
    field = best[1]

    mode = _D2_HOUR_MAX_MODES.get(var, "max")
    for i, (lat, lon) in enumerate(zip(latitudes, longitudes)):
        cells = _d2_field_cells(field, lat, lon, radius_nm)
        value, valid = _d2_reduce(cells, mode)
        if var == "dbz_ctmax" and value is not None and value <= _D2_DBZ_QUIET_MAX_DBZ:
            value = None  # encoder floor → genuinely quiet, not a number
        results[i][var] = (value, valid)


def _d2_decode_echotop(
    grib_bytes: bytes,
    latitudes: list[float],
    longitudes: list[float],
    radius_nm: float,
    results: list[dict],
) -> None:
    """Decode all 15-min `min_pres` echo-top windows, keyed by end minute."""
    import numpy as np

    for gid in _d2_iter_messages(grib_bytes):
        _start_m, end_m = _d2_message_step_minutes(gid)
        field = _d2_read_field(gid, grib_bytes)
        if field is None:
            continue
        # The −999 sentinel means "no echo" — a VALID observation that must
        # not win the min-pressure reduction. NaN it out but remember which
        # cells were genuinely valid so completeness stays honest.
        echo_grid = _d2_field_values(field).copy()
        echo_grid[echo_grid <= _D2_ECHOTOP_NO_ECHO_PA] = np.nan
        for i, (lat, lon) in enumerate(zip(latitudes, longitudes)):
            all_cells = _d2_field_cells(field, lat, lon, radius_nm)
            _value_any, corridor_valid = _d2_reduce(all_cells, "max")
            echo_cells = _d2_field_cells(field, lat, lon, radius_nm, values=echo_grid)
            min_pres, has_echo = _d2_reduce(echo_cells, "min")
            results[i]["echotop_quarters"][end_m] = (
                min_pres if has_echo else None,
                corridor_valid,
            )


# ---------------------------------------------------------------------------
# ICON-D2 domain validity mask (#462 domain-gate hardening)
# ---------------------------------------------------------------------------
#
# The delivered D2 regular-lat-lon files are gridType=regular_ll with NO
# rotated-pole metadata, and ~17% of cells (the corners outside the native
# rotated-pole rectangle) are bitmap-masked. A route can pass the #461 bbox
# gate yet clip masked cells. The mask below is built once from any delivered
# message's bitmap (it tests the actual product, unlike hardcoded rotated-pole
# constants) and cached; the gate requires the route's ENTIRE corridor buffer
# to lie in valid cells.


def build_d2_validity_mask(grib_bytes: bytes) -> dict | None:
    """Build {lats, lons, valid} from the first message's bitmap.

    ``valid`` is a bool grid: True where the cell carries data. Returns None
    when the bytes can't be decoded.
    """
    import numpy as np

    try:
        for gid in _d2_iter_messages(grib_bytes):
            field = _d2_read_field(gid, grib_bytes)
            if field is None:
                continue
            if field[0] == "native":
                # Native grid (#974): the bitmap per cell, keyed by the grid.
                return {"uuid": field[1].uuid, "valid": ~np.isnan(field[2])}
            _, lats_axis, lons_axis, grid = field
            return {
                "lats": lats_axis,
                "lons": lons_axis,
                "valid": ~np.isnan(grid),
            }
    except Exception:
        logger.warning("Failed to build ICON-D2 validity mask", exc_info=True)
    return None


def d2_corridor_fully_valid(
    mask: dict,
    latitudes: list[float],
    longitudes: list[float],
    radius_nm: float = ICON_D2_CORRIDOR_RADIUS_NM,
) -> bool:
    """True when every route point's corridor buffer lies entirely in valid cells.

    All-or-nothing, matching the #456 domain rule: one clipped corner fails
    the whole route (→ ICON-EU), never a per-point mix. Two distinct ways to
    clip, both rejected here:

    - **bitmap-masked cells** inside the buffer (the ~17% corners the native
      rotated-pole domain doesn't cover) — caught by the valid-vs-all count;
    - **the outer grid boundary** truncating the buffer — caught by
      :func:`_d2_corridor_window`, which is what makes the count comparison
      meaningful at all: without it both gathers clip identically at the array
      bounds and can never disagree (external #462 review of PR #463).
    """
    import numpy as np

    if "uuid" in mask:
        return _d2_native_corridor_fully_valid(mask, latitudes, longitudes, radius_nm)
    lats_axis = mask["lats"]
    lons_axis = mask["lons"]
    valid = mask["valid"]
    # Invalid cells become NaN so the corridor gather counts them as missing;
    # completeness of the gather then equals "no masked cell in the buffer".
    grid = np.where(valid, 1.0, np.nan)
    # Hoisted: the all-ones reference grid is per-product, not per-point.
    ones = np.ones_like(grid)

    for lat, lon in zip(latitudes, longitudes):
        cells = _d2_corridor_cells(lats_axis, lons_axis, grid, lat, lon, radius_nm)
        if cells is None:
            return False
        # Count cells inside the buffer INCLUDING masked ones; if any were
        # dropped as NaN the corridor clips the masked corner.
        all_cells = _d2_corridor_cells(
            lats_axis, lons_axis, ones, lat, lon, radius_nm,
        )
        if all_cells is None or cells.size != all_cells.size or cells.size == 0:
            return False
    return True


def _d2_native_corridor_fully_valid(
    mask: dict,
    latitudes: list[float],
    longitudes: list[float],
    radius_nm: float,
) -> bool:
    """Native-grid :func:`d2_corridor_fully_valid` (#974).

    Same two rejections: a buffer running off the grid's edge, and any
    bitmap-masked cell inside the buffer. False when the mask's grid is not
    on disk (the mask is unusable without it; the caller re-fetches it).
    """
    from weatherbrief.fetch.grib.icon_grid import find_grid

    grid = find_grid(str(mask["uuid"]), mask.get("cache_root"))
    valid = mask["valid"]
    if grid is None or valid.size != grid.n_cells:
        return False
    radius_km = radius_nm * _KM_PER_NM
    for lat, lon in zip(latitudes, longitudes):
        if not grid.buffer_inside(lat, lon, radius_km):
            return False
        idx = grid.cells_within(lat, lon, radius_km)
        if idx.size == 0 or not valid[idx].all():
            return False
    return True


# ---------------------------------------------------------------------------
# Météo-France AROME 0.025° sounding, condensate and surface (#529, #940)
# ---------------------------------------------------------------------------

# Standard eccodes shortNames in the IP2 package. clwc/ciwc/cc are the same
# names the ECMWF path decodes; crwc/cswc are ICE3's rain and snow.
# IP1 (#940) carries the sounding under the ECMWF names; the raw_ keys are
# what ``build_pressure_levels_from_grib`` converts (``_ECMWF_FULL_VAR_MAP``).
_AROME_SHORTNAME_MAP: dict[str, str] = {
    "clwc": "cloud_liquid_water_kg_kg",
    "ciwc": "ice_mixing_ratio_kg_kg",
    "crwc": "rain_water_kg_kg",
    "cswc": "snow_water_kg_kg",
    "cc": "cloud_area_fraction_pct",
    "t": "raw_temperature_k",
    "r": "raw_relative_humidity_pct",
    "z": "raw_geopotential_m2_s2",
    "gh": "geopotential_height_m",
    "u": "raw_u_wind_m_s",
    "v": "raw_v_wind_m_s",
}

#: Sounding keys every AROME level must decode for its column to be used.
AROME_SOUNDING_REQUIRED: tuple[str, ...] = (
    "raw_temperature_k", "raw_relative_humidity_pct",
    "raw_u_wind_m_s", "raw_v_wind_m_s",
)

# Météo-France LOCAL parameters, which eccodes reports as ``unknown`` and
# which are therefore selected by (discipline, parameterCategory,
# parameterNumber) — the HRRR CIMIXR technique. (0, 1, 201) is graupel: ICE3
# carries exactly five prognostic condensate species, and IP2 holds exactly
# clwc + ciwc + crwc + cswc + one unknown in category 1 (moisture) —
# confirmed on a real 2026-10-04 06z IP2 file. The
# reflectivity parameters (0, 16, 192/193) live in other packages and are not
# fetched (#529 defers them).
_AROME_LOCAL_PARAM_MAP: dict[tuple[int, int, int], str] = {
    (0, 1, 201): "graupel_water_kg_kg",
}

AROME_CONDENSATE_FIELDS: frozenset[str] = frozenset({
    "cloud_liquid_water_kg_kg",
    "ice_mixing_ratio_kg_kg",
    "rain_water_kg_kg",
    "snow_water_kg_kg",
    "graupel_water_kg_kg",
})

# Upper bound on a believable mixing ratio, kg/kg. Real condensate peaks
# around 5e-3 in deep convection; a field whose domain maximum exceeds this
# is almost certainly in g/kg (or mis-identified), so the message is dropped
# rather than stored 1000× too large. Missing data, not wrong data.
_AROME_CONDENSATE_MAX_KG_KG = 0.02

# MF packs ``cc`` as a 0–1 fraction (units "(0 - 1)", max 1.0 on the real
# 2026-10-04 06z file), so it is always ×100. A message above this is not a
# fraction and is dropped like a mis-scaled condensate field — never guessed
# per file, which would let two groups of one window pick different scales.
_AROME_CC_FRACTION_MAX = 1.5


def _arome_field_for_message(gid) -> str | None:
    import eccodes

    short = str(eccodes.codes_get(gid, "shortName")).lower()
    field = _AROME_SHORTNAME_MAP.get(short)
    if field is not None:
        return field
    try:
        key = (
            int(eccodes.codes_get(gid, "discipline")),
            int(eccodes.codes_get(gid, "parameterCategory")),
            int(eccodes.codes_get(gid, "parameterNumber")),
        )
    except Exception:
        return None
    return _AROME_LOCAL_PARAM_MAP.get(key)


def _arome_message_end_step_h(gid) -> int | None:
    """Forecast hour of an instantaneous AROME message, or None."""
    import eccodes

    try:
        eccodes.codes_set(gid, "stepUnits", 1)  # hours
    except Exception:
        pass
    try:
        return int(eccodes.codes_get(gid, "endStep"))
    except Exception:
        return None


def decode_arome_pressure_per_point(
    file_path: Path,
    fhours: list[int],
    latitudes: list[float],
    longitudes: list[float],
    levels: list[int] | None = None,
) -> dict:
    """Decode an AROME pressure package for the requested hours, per point.

    ``IP2``: the condensate and cloud fraction (#529). ``IP1``: the sounding,
    T / RH / geopotential / u / v (#940), stored under the ``raw_`` keys
    ``build_pressure_levels_from_grib`` converts. The caller merges the two
    packages' dicts per level.

    Reads the group file one message at a time with eccodes (a 146 MB group
    decoded whole through cfgrib would be ~2.8 GB of float arrays). Messages
    for other hours, levels or fields are skipped before their values are
    unpacked.

    A point whose bilinear stencil touches a missing cell gets NO value for
    that message — that is the authoritative domain check behind the band
    table, and the caller fails the slot on it.

    ``cc`` is a 0–1 fraction and is stored ×100 as a percentage; a ``cc``
    message that isn't a fraction is dropped (see ``_AROME_CC_FRACTION_MAX``).

    Returns:
        ``{"points": {fhour: [{pressure_hpa: {field: value}}, ...]},
        "finite_fraction": float | None, "dropped": [str, ...]}``.
    """
    import numpy as np

    wanted_hours = set(int(h) for h in fhours)
    wanted_levels = set(int(lv) for lv in levels) if levels else None
    n_points = len(latitudes)
    points: dict[int, list[dict[int, dict[str, float]]]] = {
        h: [{} for _ in range(n_points)] for h in wanted_hours
    }
    finite_fraction: float | None = None
    dropped: list[str] = []
    weights_cache: dict[tuple, object] = {}
    targets_lat = np.asarray(latitudes, dtype=np.float64)
    targets_lon = np.asarray(longitudes, dtype=np.float64)

    import eccodes

    with open(file_path, "rb") as f:
        while True:
            gid = eccodes.codes_grib_new_from_file(f)
            if gid is None:
                break
            try:
                if str(eccodes.codes_get(gid, "typeOfLevel")) != "isobaricInhPa":
                    continue
                fhour = _arome_message_end_step_h(gid)
                if fhour is None or fhour not in wanted_hours:
                    continue
                level = int(eccodes.codes_get(gid, "level"))
                if wanted_levels is not None and level not in wanted_levels:
                    continue
                field = _arome_field_for_message(gid)
                if field is None:
                    continue
                grid = _d2_read_message_grid(gid)
                if grid is None:
                    continue
                lats_axis, lons_axis, values = grid

                if finite_fraction is None:
                    finite_fraction = float(np.isfinite(values).mean())

                gkey = (
                    values.shape, float(lats_axis[0]), float(lats_axis[-1]),
                    float(lons_axis[0]), float(lons_axis[-1]),
                )
                bw = weights_cache.get(gkey)
                if bw is None:
                    bw = _bilinear_grid_weights(
                        lats_axis, lons_axis, targets_lat, targets_lon,
                    )
                    weights_cache[gkey] = bw
                if bw is None or bw.inb_idx.size == 0:
                    continue

                limit = (
                    _AROME_CC_FRACTION_MAX if field == "cloud_area_fraction_pct"
                    else _AROME_CONDENSATE_MAX_KG_KG
                    if field in AROME_CONDENSATE_FIELDS
                    else None
                )
                if limit is not None:
                    vmax = (
                        float(np.nanmax(values)) if np.isfinite(values).any() else 0.0
                    )
                    if vmax > limit:
                        dropped.append(f"{field}@{level}hPa/f{fhour:03d} max={vmax:.4g}")
                        continue

                interp = (
                    bw.w00 * values[bw.i0, bw.j0]
                    + bw.w01 * values[bw.i0, bw.j1]
                    + bw.w10 * values[bw.i1, bw.j0]
                    + bw.w11 * values[bw.i1, bw.j1]
                )
                hour_points = points[fhour]
                for k, pt_idx in enumerate(bw.inb_idx):
                    v = float(interp[k])
                    if math.isnan(v):
                        continue
                    if field == "cloud_area_fraction_pct":
                        hour_points[int(pt_idx)].setdefault(level, {})[field] = (
                            min(max(v * 100.0, 0.0), 100.0)
                        )
                        continue
                    if field not in AROME_CONDENSATE_FIELDS:
                        # Sounding field (IP1): stored raw, converted when the
                        # column is built.
                        hour_points[int(pt_idx)].setdefault(level, {})[field] = v
                        continue
                    # Interpolation can't create negatives from non-negative
                    # corners, but packing noise can; a mixing ratio is >= 0.
                    hour_points[int(pt_idx)].setdefault(level, {})[field] = max(v, 0.0)
            finally:
                eccodes.codes_release(gid)

    if dropped:
        logger.warning(
            "AROME %s: dropped %d implausible condensate/cc message(s) "
            "(units?), e.g. %s",
            Path(file_path).name, len(dropped), dropped[0],
        )

    return {
        "points": points,
        "finite_fraction": finite_fraction,
        "dropped": dropped,
    }


# AROME surface packages SP1 / SP2 (#940). shortName → our raw key. eccodes'
# names depend on its tables version, so a field has every spelling seen in
# the ECMWF/WMO tables for it, plus its (discipline, category, number) below.
_AROME_SURFACE_SHORTNAMES: dict[str, str] = {
    "2t": "t2m_k",
    "2r": "rh2m_pct",
    "2d": "d2m_k",
    "10u": "u10_m_s",
    "10v": "v10_m_s",
    # Time-max of the instantaneous 10 m gust over the hour before the step.
    "max_i10fg": "gust10_m_s",
    "i10fg": "gust10_m_s",
    "10fg": "gust10_m_s",
    "fg10": "gust10_m_s",
    "max_10fg": "gust10_m_s",
    "gust": "gust10_m_s",
    "tp": "tp_kg_m2",
    "prmsl": "prmsl_pa",
    "msl": "prmsl_pa",
    "sp": "sp_pa",
    "tcc": "tcc",
    "lcc": "lcc",
    "mcc": "mcc",
    "hcc": "hcc",
    "cape": "cape_jkg",
}

# Météo-France local or unnamed parameters, by (discipline, category, number):
# total cloud (0/6/1, the issue's "local 0/6/1"), the gust (0/2/22) and
# CAPE_INS (0/7/6).
_AROME_SURFACE_PARAM_MAP: dict[tuple[int, int, int], str] = {
    (0, 6, 1): "tcc",
    (0, 6, 3): "lcc",
    (0, 6, 4): "mcc",
    (0, 6, 5): "hcc",
    (0, 2, 22): "gust10_m_s",
    (0, 7, 6): "cape_jkg",
    (0, 1, 8): "tp_kg_m2",
}

#: Accumulated since the run start; the hourly amount is a step difference.
AROME_SURFACE_ACCUMULATED: tuple[str, ...] = ("tp_kg_m2",)

_AROME_COVER_KEYS = frozenset({"tcc", "lcc", "mcc", "hcc"})


def _arome_surface_key(gid) -> str | None:
    import eccodes

    short = str(eccodes.codes_get(gid, "shortName")).lower()
    key = _AROME_SURFACE_SHORTNAMES.get(short)
    if key is not None:
        return key
    try:
        param = (
            int(eccodes.codes_get(gid, "discipline")),
            int(eccodes.codes_get(gid, "parameterCategory")),
            int(eccodes.codes_get(gid, "parameterNumber")),
        )
    except Exception:
        return None
    return _AROME_SURFACE_PARAM_MAP.get(param)


def _arome_cover_scale(gid) -> float | None:
    """Factor that puts an AROME cover message in %, from its GRIB ``units``.

    One unit per parameter, never guessed from the values (a nearly clear %
    field and a fraction field look alike). A declared unit wins: ``%`` as
    is, ``(0 - 1)`` ×100. Under MF's local tables eccodes reports total
    cloud (0/6/1) as ``unknown``; such a cover takes the WMO table's unit
    for its number, ``%`` for 0/6/1 and 0/6/3-5. Not yet checked on a real
    SP1/SP2 file: the decode logs each cover's unit and domain maximum once
    so the first real run shows it (a max ≤ 1 under ``%`` would mean a
    fraction). Any other unit returns None and the message is dropped:
    missing, not wrong.
    """
    import eccodes

    try:
        units = str(eccodes.codes_get(gid, "units")).strip().lower()
    except Exception:
        units = "unknown"
    if units == "%" or "percent" in units:
        return 1.0
    if units in ("(0 - 1)", "0-1", "1", "proportion", "fraction"):
        return 100.0
    if units in ("unknown", "", "~"):
        return 1.0  # WMO 0/6/1, 0/6/3-5: %
    return None


def decode_arome_surface_per_point(
    file_path: Path,
    fhours: list[int],
    latitudes: list[float],
    longitudes: list[float],
) -> dict:
    """Decode an AROME surface package (SP1 / SP2) per route point (#940).

    Message by message with eccodes, like the pressure packages; isobaric
    messages are skipped. Values stay in GRIB units (K, %, m/s, Pa,
    kg/m², J/kg) except the covers, which leave here in %: the factor comes
    from each message's declared unit (:func:`_arome_cover_scale`), and a
    cover in an unknown unit is dropped and logged. The first message of an
    unmapped parameter is logged once, so a run on real files lists what the
    package holds.

    Returns ``{"points": {fhour: [{key: value}, ...]}, "unmapped": [str]}``.
    """
    import numpy as np

    wanted_hours = set(int(h) for h in fhours)
    n_points = len(latitudes)
    points: dict[int, list[dict[str, float]]] = {
        h: [{} for _ in range(n_points)] for h in wanted_hours
    }
    unmapped: set[str] = set()
    cover_units_logged: set[str] = set()
    weights_cache: dict[tuple, object] = {}
    targets_lat = np.asarray(latitudes, dtype=np.float64)
    targets_lon = np.asarray(longitudes, dtype=np.float64)

    import eccodes

    with open(file_path, "rb") as f:
        while True:
            gid = eccodes.codes_grib_new_from_file(f)
            if gid is None:
                break
            try:
                if str(eccodes.codes_get(gid, "typeOfLevel")) == "isobaricInhPa":
                    continue
                fhour = _arome_message_end_step_h(gid)
                if fhour is None or fhour not in wanted_hours:
                    continue
                key = _arome_surface_key(gid)
                if key is None:
                    try:
                        unmapped.add(
                            f"{eccodes.codes_get(gid, 'shortName')}"
                            f"({eccodes.codes_get(gid, 'discipline')}/"
                            f"{eccodes.codes_get(gid, 'parameterCategory')}/"
                            f"{eccodes.codes_get(gid, 'parameterNumber')}"
                            f"@{eccodes.codes_get(gid, 'typeOfLevel')})"
                        )
                    except Exception:
                        pass
                    continue
                grid = _d2_read_message_grid(gid)
                if grid is None:
                    continue
                lats_axis, lons_axis, values = grid
                gkey = (
                    values.shape, float(lats_axis[0]), float(lats_axis[-1]),
                    float(lons_axis[0]), float(lons_axis[-1]),
                )
                bw = weights_cache.get(gkey)
                if bw is None:
                    bw = _bilinear_grid_weights(
                        lats_axis, lons_axis, targets_lat, targets_lon,
                    )
                    weights_cache[gkey] = bw
                if bw is None or bw.inb_idx.size == 0:
                    continue
                scale = 1.0
                if key in _AROME_COVER_KEYS:
                    cover_scale = _arome_cover_scale(gid)
                    if key not in cover_units_logged:
                        cover_units_logged.add(key)
                        vmax = (
                            float(np.nanmax(values)) if np.isfinite(values).any() else None
                        )
                        logger.info(
                            "AROME %s: cover %s units=%s domain max=%s -> scale %s",
                            Path(file_path).name, key,
                            eccodes.codes_get(gid, "units"), vmax, cover_scale,
                        )
                        if cover_scale == 1.0 and vmax is not None and 0.0 < vmax <= 1.0:
                            # Read as % yet the whole domain is ≤ 1 %: more
                            # likely a 0–1 fraction under a wrong unit.
                            logger.warning(
                                "AROME %s: cover %s read as %% but the domain max is "
                                "%.3f; check whether it is a 0-1 fraction",
                                Path(file_path).name, key, vmax,
                            )
                    if cover_scale is None:
                        unmapped.add(f"{key}(unknown cover units)")
                        continue
                    scale = cover_scale
                interp = (
                    bw.w00 * values[bw.i0, bw.j0]
                    + bw.w01 * values[bw.i0, bw.j1]
                    + bw.w10 * values[bw.i1, bw.j0]
                    + bw.w11 * values[bw.i1, bw.j1]
                )
                hour_points = points[fhour]
                for k, pt_idx in enumerate(bw.inb_idx):
                    v = float(interp[k])
                    if math.isnan(v):
                        continue
                    hour_points[int(pt_idx)][key] = v * scale
            finally:
                eccodes.codes_release(gid)

    if unmapped:
        logger.info(
            "AROME %s: unmapped surface parameters: %s",
            Path(file_path).name, ", ".join(sorted(unmapped)),
        )
    return {"points": points, "unmapped": sorted(unmapped)}


def build_arome_surface_snapshot(raw: dict[str, float]) -> dict[str, float | None]:
    """AROME instantaneous surface fields in ``HourlyForecast`` units (#940).

    ``raw`` is one point of :func:`decode_arome_surface_per_point`, both
    surface packages merged. Precipitation needs the previous hour and is
    :func:`arome_surface_rates`'.

    - K → °C; RH from the 2 m RH, else from T/Td; dewpoint from Td, else
      from T/RH.
    - m/s → kt. The gust is the time-max over the hour ending at the step,
      written on that hour (hourly output: the #441 "hold over its window"
      rule is the hour itself).
    - Pa → hPa (``prmsl``, ``sp``).
    - CAPE as delivered (``CAPE_INS``), floored at 0.
    - Covers already in % (the decode scales fractions).

    AROME publishes no visibility, freezing level, CIN, lifted index or
    precipitation probability: those stay None (§73).
    """
    out: dict[str, float | None] = {
        "temperature_2m_c": None,
        "dewpoint_2m_c": None,
        "relative_humidity_2m_pct": None,
        "wind_speed_10m_kt": None,
        "wind_direction_10m_deg": None,
        "wind_gusts_10m_kt": None,
        "pressure_msl_hpa": None,
        "surface_pressure_hpa": None,
        "cape_jkg": None,
        "cloud_cover_pct": None,
        "cloud_cover_low_pct": None,
        "cloud_cover_mid_pct": None,
        "cloud_cover_high_pct": None,
    }
    if not raw:
        return out

    t_k, td_k, rh = raw.get("t2m_k"), raw.get("d2m_k"), raw.get("rh2m_pct")
    if t_k is not None:
        out["temperature_2m_c"] = t_k - 273.15
    if rh is not None:
        out["relative_humidity_2m_pct"] = min(100.0, max(0.0, rh))
    elif t_k is not None and td_k is not None:
        out["relative_humidity_2m_pct"] = relative_humidity_from_dewpoint_pct(
            t_k - 273.15, td_k - 273.15,
        )
    if td_k is not None:
        out["dewpoint_2m_c"] = td_k - 273.15
    elif t_k is not None and (out["relative_humidity_2m_pct"] or 0.0) > 0.0:
        # RH 0 has no dewpoint (log 0): left None rather than invented.
        out["dewpoint_2m_c"] = magnus_dewpoint_c(
            t_k - 273.15, out["relative_humidity_2m_pct"],
        )

    u, v = raw.get("u10_m_s"), raw.get("v10_m_s")
    if u is not None and v is not None:
        speed_ms = math.sqrt(u * u + v * v)
        out["wind_speed_10m_kt"] = speed_ms * _KT_PER_MS
        out["wind_direction_10m_deg"] = (
            (math.atan2(-u, -v) * 180.0 / math.pi) % 360.0 if speed_ms > 0.01 else 0.0
        )
    gust = raw.get("gust10_m_s")
    if gust is not None and gust >= 0:
        out["wind_gusts_10m_kt"] = gust * _KT_PER_MS

    if raw.get("prmsl_pa") is not None:
        out["pressure_msl_hpa"] = raw["prmsl_pa"] / 100.0
    if raw.get("sp_pa") is not None:
        out["surface_pressure_hpa"] = raw["sp_pa"] / 100.0
    cape = raw.get("cape_jkg")
    if cape is not None:
        out["cape_jkg"] = max(0.0, cape)

    for key, field in (
        ("tcc", "cloud_cover_pct"),
        ("lcc", "cloud_cover_low_pct"),
        ("mcc", "cloud_cover_mid_pct"),
        ("hcc", "cloud_cover_high_pct"),
    ):
        val = raw.get(key)
        if val is not None:
            out[field] = min(100.0, max(0.0, val))
    return out


def arome_surface_rates(
    raw: dict[str, float],
    prev: dict[str, float] | None,
    window_h: float | None,
) -> dict[str, float]:
    """Per-hour precipitation for one point from two AROME steps (#940).

    ``tp`` is the total since the run start (kg/m² ≡ mm), so the hour's
    amount is the difference with the previous step, floored at 0 (packing
    noise). AROME's total has no convective / large-scale or liquid / frozen
    split in these packages, so ``rain_mm``, ``showers_mm`` and
    ``snowfall_cm`` stay None rather than guessed. A missing step leaves the
    hour without precipitation, never a smaller number.
    """
    if prev is None or window_h is None or window_h <= 0:
        return {}
    cur, before = raw.get("tp_kg_m2"), prev.get("tp_kg_m2")
    if cur is None or before is None:
        return {}
    return {"precipitation_mm": max(0.0, (cur - before) / window_h)}


# ---------------------------------------------------------------------------
# ECMWF GRIB decode — local files, multi-grid, per-point coverage
# ---------------------------------------------------------------------------


def decode_ecmwf_pressure_per_point(
    file_path: Path,
    latitudes: list[float],
    longitudes: list[float],
) -> tuple[list[dict[int, dict[str, float]]], list[bool]]:
    """Decode ECMWF pressure-level (a2) GRIB and interpolate per route point.

    Direct eccodes read (#674 phase 1). Expected output is pinned in
    ``tests/test_grib_reader.py`` against committed fixtures.

    Multi-grid files: each geographic sub-grid is decoded on its own and the
    first grid that gives a point a value at a level wins. ``cc`` is ×100.
    A variable delivered on a single pressure level is dropped (the series
    rules in ``_gather_series``): in practice this is ECMWF ``z``, which the
    catalogue only offers at 1 hPa.

    Returns:
        Tuple of:
        - Per-point data: [{pressure_hpa: {field: value, …}, …}, …]
        - Coverage mask: [True if at least one level decoded, …]
    """
    n_points = len(latitudes)
    try:
        return _decode_ecmwf_pressure_direct(file_path, latitudes, longitudes)
    except Exception:
        logger.warning("Failed to decode ECMWF pressure data from %s", file_path, exc_info=True)
        return [{} for _ in range(n_points)], [False] * n_points


def decode_hrrr_pressure_per_point(
    file_path: Path,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[int, dict[str, float]]]:
    """Decode HRRR pressure-level GRIB and interpolate per route point (#457).

    The full-sounding replacement input for the gfs slot: T, DPT, RH, U/V,
    VVEL (already Pa/s), HGT, CLMR and CIMIXR on the 25-hPa-spaced levels.
    Interpolation runs on the Lambert-projected (y, x) axes via the shared
    projected-grid branch of ``_decode_pressure_vars_from_datasets``.

    HRRR winds are GRID-relative (``GRIB_uvRelativeToGrid=1``): the decoded
    U/V are rotated to earth-relative here, before ``_convert_raw_sounding``
    derives speed/direction. No longitude normalization is needed — the
    projection accepts either longitude convention.

    Returns:
        Per-point data: ``[{pressure_hpa: {field: value, …}, …}, …]`` —
        empty dicts for points the grid doesn't cover.
    """
    import cfgrib

    n_points = len(latitudes)
    try:
        datasets = cfgrib.open_datasets(
            str(file_path), backend_kwargs={"indexpath": ""},
        )
    except Exception:
        logger.warning("cfgrib failed to open HRRR file %s", file_path, exc_info=True)
        return [{} for _ in range(n_points)]

    try:
        results, _covered = _decode_pressure_vars_from_datasets(
            datasets, latitudes, longitudes,
            var_map=_HRRR_FULL_VAR_MAP,
        )

        # Grid→earth wind rotation. The flag and projection are read from the
        # file's own u-variable so a future earth-relative product (RRFS?)
        # passes through untouched.
        rot_attrs: dict | None = None
        uv_attrs: dict | None = None
        for ds in datasets:
            for var_name, xr_var in ds.data_vars.items():
                if str(var_name).lower() in ("u", "v"):
                    uv_attrs = xr_var.attrs
                    if uv_attrs.get("GRIB_uvRelativeToGrid"):
                        rot_attrs = _lambert_attrs(uv_attrs)
                    break
            if uv_attrs is not None:
                break
        # Silence is only acceptable when the message EXPLICITLY declares
        # earth-relative winds (uvRelativeToGrid == 0). A missing flag, or a
        # grid-relative flag with unusable Lambert attrs, means winds may
        # carry a latent ±15–20° direction bias — say so loudly rather than
        # skipping rotation with no diagnostic signal (PR #508 round 5).
        if uv_attrs is not None and rot_attrs is None:
            flag = uv_attrs.get("GRIB_uvRelativeToGrid")
            if flag is None:
                logger.warning(
                    "HRRR %s: GRIB_uvRelativeToGrid missing on the wind "
                    "messages — cannot verify wind orientation; leaving "
                    "winds unrotated (possible ±15–20° direction bias)",
                    file_path,
                )
            elif flag:
                logger.warning(
                    "HRRR %s: winds are grid-relative but the Lambert "
                    "projection attrs needed for rotation are missing — "
                    "leaving winds unrotated (±15–20° direction bias)",
                    file_path,
                )
        if rot_attrs is not None:
            north = _lambert_wind_rotation(rot_attrs, latitudes, longitudes)
            for point_data, (nx, ny) in zip(results, north):
                for level_fields in point_data.values():
                    u = level_fields.get("raw_u_wind_m_s")
                    v = level_fields.get("raw_v_wind_m_s")
                    if u is None or v is None:
                        continue
                    level_fields["raw_u_wind_m_s"] = u * ny - v * nx
                    level_fields["raw_v_wind_m_s"] = u * nx + v * ny

        return results
    except Exception:
        logger.warning(
            "Failed to decode HRRR pressure data from %s", file_path, exc_info=True,
        )
        return [{} for _ in range(n_points)]
    finally:
        for ds in datasets:
            ds.close()


# Full GFS sounding for a GRIB-primary gfs slot (#913): eccodes cfVarName →
# raw field, the HRRR map minus its dewpoint and grid-relative winds. GFS
# pgrb2/pgrb2b winds are earth-relative on a regular lat/lon grid, so U/V go
# straight to speed/direction. VVEL is omega (Pa/s) already; HGT is gpm.
_GFS_FULL_VAR_MAP = {
    "t": "raw_temperature_k",
    "r": "raw_relative_humidity_pct",
    "u": "raw_u_wind_m_s",
    "v": "raw_v_wind_m_s",
    "gh": "geopotential_height_m",
    "w": "vertical_velocity_pa_s",
    "clwmr": "cloud_liquid_water_kg_kg",
    "clmr": "cloud_liquid_water_kg_kg",
    "icmr": "ice_mixing_ratio_kg_kg",
    # Precipitating species (#411 step 3): the same fields ICON-D2 qr/qs/qg
    # and AROME crwc fill, so every reader (phase partition, supercooled
    # rain) treats GFS like them.
    "rwmr": "rain_water_kg_kg",
    "snmr": "snow_water_kg_kg",
    "grle": "graupel_water_kg_kg",
}

# GRIB-primary GFS surface (#913): (cfVarName, typeOfLevel) → the .idx
# variable name ``gfs_idx.GFS_SURFACE_FIELDS`` plans, so the snapshot builder
# and the plan speak the same names. Read from a live gfs.20261024/00z f012
# file with eccodes, not assumed.
_GFS_SURFACE_MSG_MAP: dict[tuple[str, str], str] = {
    ("t2m", "heightAboveGround"): "TMP",
    ("d2m", "heightAboveGround"): "DPT",
    ("r2", "heightAboveGround"): "RH",
    ("u10", "heightAboveGround"): "UGRD",
    ("v10", "heightAboveGround"): "VGRD",
    ("gust", "surface"): "GUST",
    ("prmsl", "meanSea"): "PRMSL",
    ("sp", "surface"): "PRES",
    ("vis", "surface"): "VIS",
    ("cape", "surface"): "CAPE",
    ("cin", "surface"): "CIN",
    ("lftx", "surface"): "LFTX",
    ("gh", "isothermZero"): "HGT",
    ("lcc", "lowCloudLayer"): "LCDC",
    ("mcc", "middleCloudLayer"): "MCDC",
    ("hcc", "highCloudLayer"): "HCDC",
    ("tcc", "atmosphere"): "TCDC",
    ("cpofp", "surface"): "CPOFP",
    ("csnow", "surface"): "CSNOW",
    ("cfrzr", "surface"): "CFRZR",
    ("cicep", "surface"): "CICEP",
    ("tp", "surface"): "APCP",
    ("acpcp", "surface"): "ACPCP",
}


def decode_gfs_sounding_per_point(
    file_path: Path,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[int, dict[str, float]]]:
    """Decode a GRIB-primary GFS sounding blob per route point (#913).

    The blob is the pgrb2 + pgrb2b messages for TMP, RH, UGRD, VGRD, HGT, VVEL,
    CLMR and ICMR on the Open-Meteo GFS levels. Direct eccodes read on the
    shared bilinear weights (the global grid's seam closed by
    ``_bilinear_grid_weights``, #484). Same output shape as the ECMWF / HRRR
    decoders: ``[{pressure_hpa: {raw field: value}}]``, which
    ``build_pressure_levels_from_grib`` turns into a column.
    """
    import numpy as np

    n_points = len(latitudes)
    results: list[dict[int, dict[str, float]]] = [{} for _ in range(n_points)]
    if n_points == 0:
        return results

    def select(msg) -> bool:
        return (
            msg.type_of_level == "isobaricInhPa"
            and msg.var.lower() in _GFS_FULL_VAR_MAP
        )

    try:
        series = _gather_series(file_path, latitudes, longitudes, select)
    except Exception:
        logger.warning("Failed to decode GFS sounding from %s", file_path, exc_info=True)
        return [{} for _ in range(n_points)]
    for s in series:
        field_name = _GFS_FULL_VAR_MAP[s.var.lower()]
        inb_idx = s.bw.inb_idx
        for lev in sorted(s.levels, reverse=True):
            row = s.level_values(lev)
            if row is None:
                continue
            p_hpa = int(lev)
            for pt_idx, v in zip(inb_idx.tolist(), np.asarray(row, dtype=np.float64).tolist()):
                if math.isnan(v):
                    continue
                results[pt_idx].setdefault(p_hpa, {}).setdefault(field_name, v)
    return results


def decode_gfs_surface_per_point(
    file_path: Path,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[str, float]]:
    """Decode a GRIB-primary GFS surface blob per route point (#913).

    Returns one flat dict per point keyed by the .idx variable name
    (``TMP``, ``APCP`` …) in native units, the input of
    :func:`build_gfs_surface_snapshot`. A field outside the grid or masked is
    absent, never 0.
    """
    import numpy as np

    n_points = len(latitudes)
    results: list[dict[str, float]] = [{} for _ in range(n_points)]
    if n_points == 0:
        return results

    def select(msg) -> bool:
        return (msg.var.lower(), msg.type_of_level) in _GFS_SURFACE_MSG_MAP

    try:
        series = _gather_series(file_path, latitudes, longitudes, select)
    except Exception:
        logger.warning("Failed to decode GFS surface from %s", file_path, exc_info=True)
        return results
    for s in series:
        name = _GFS_SURFACE_MSG_MAP[(s.var.lower(), s.type_of_level)]
        for lev in s.levels:
            row = s.level_values(lev)
            if row is None:
                continue
            for pt_idx, v in zip(s.bw.inb_idx.tolist(), np.asarray(row, dtype=np.float64).tolist()):
                if not math.isnan(v):
                    results[pt_idx].setdefault(name, v)
    return results


def build_gfs_surface_snapshot(raw: dict[str, float]) -> dict[str, float | None]:
    """GFS instantaneous surface fields in ``HourlyForecast`` units (#913).

    ``raw`` is one point from :func:`decode_gfs_surface_per_point`. The two
    accumulations (``APCP``, ``ACPCP``) need the previous step and are
    handled by :func:`gfs_surface_rates`.

    - K → °C; RH from the 2 m RH, else from T/Td.
    - m/s → kt; GUST is the surface gust.
    - Pa → hPa (PRMSL, surface PRES).
    - VIS m; HGT of the 0 °C isotherm is gpm above MSL (≈ m), the same field
      Open-Meteo calls ``freezing_level_height``.
    - CAPE / CIN are SURFACE-based, what Open-Meteo served for GFS
      (``NWP_CAPE_TYPE["gfs"] = "sb"``); CIN keeps the NCEP negative
      convention through :func:`_ncep_cin_jkg`.
    - Covers are the instantaneous LCDC/MCDC/HCDC/TCDC, already %.
    """
    out: dict[str, float | None] = {
        "temperature_2m_c": None,
        "dewpoint_2m_c": None,
        "relative_humidity_2m_pct": None,
        "wind_speed_10m_kt": None,
        "wind_direction_10m_deg": None,
        "wind_gusts_10m_kt": None,
        "pressure_msl_hpa": None,
        "surface_pressure_hpa": None,
        "visibility_m": None,
        "freezing_level_m": None,
        "cape_jkg": None,
        "convective_inhibition_jkg": None,
        "lifted_index_raw": None,
        "cloud_cover_pct": None,
        "cloud_cover_low_pct": None,
        "cloud_cover_mid_pct": None,
        "cloud_cover_high_pct": None,
        "cat_freezing_rain": None,
        "cat_ice_pellets": None,
    }
    if not raw:
        return out

    # Categorical flags (#411 step 3): 0/1 at the step, recorded only.
    for key, field in (("CFRZR", "cat_freezing_rain"), ("CICEP", "cat_ice_pellets")):
        val = raw.get(key)
        if val is not None and val >= 0:
            out[field] = val >= 0.5

    t_k, td_k = raw.get("TMP"), raw.get("DPT")
    if t_k is not None:
        out["temperature_2m_c"] = t_k - 273.15
    if td_k is not None:
        out["dewpoint_2m_c"] = td_k - 273.15
    rh = raw.get("RH")
    if rh is not None:
        out["relative_humidity_2m_pct"] = min(100.0, max(0.0, rh))
    elif t_k is not None and td_k is not None:
        out["relative_humidity_2m_pct"] = relative_humidity_from_dewpoint_pct(
            t_k - 273.15, td_k - 273.15,
        )

    u, v = raw.get("UGRD"), raw.get("VGRD")
    if u is not None and v is not None:
        speed_ms = math.sqrt(u * u + v * v)
        out["wind_speed_10m_kt"] = speed_ms * _KT_PER_MS
        out["wind_direction_10m_deg"] = (
            (math.atan2(-u, -v) * 180.0 / math.pi) % 360.0 if speed_ms > 0.01 else 0.0
        )
    gust = raw.get("GUST")
    if gust is not None and gust >= 0:
        out["wind_gusts_10m_kt"] = gust * _KT_PER_MS

    if raw.get("PRMSL") is not None:
        out["pressure_msl_hpa"] = raw["PRMSL"] / 100.0
    if raw.get("PRES") is not None:
        out["surface_pressure_hpa"] = raw["PRES"] / 100.0
    vis = raw.get("VIS")
    if vis is not None and vis >= 0:
        out["visibility_m"] = vis
    frz = raw.get("HGT")
    if frz is not None and frz >= 0:
        out["freezing_level_m"] = frz

    cape = raw.get("CAPE")
    if cape is not None:
        out["cape_jkg"] = max(0.0, cape)
    out["convective_inhibition_jkg"] = _ncep_cin_jkg(raw, "CIN")
    out["lifted_index_raw"] = raw.get("LFTX")

    for key, field in (
        ("TCDC", "cloud_cover_pct"),
        ("LCDC", "cloud_cover_low_pct"),
        ("MCDC", "cloud_cover_mid_pct"),
        ("HCDC", "cloud_cover_high_pct"),
    ):
        val = raw.get(key)
        if val is not None:
            out[field] = min(100.0, max(0.0, val))
    return out


def gfs_frozen_fraction(
    raw: dict[str, float], prev: dict[str, float] | None = None,
) -> float | None:
    """Frozen share of the precipitation at this GFS step, 0–1, or None.

    ``CPOFP`` is the percent of frozen precipitation; NCEP writes a negative
    fill (−50) where nothing falls, and packs a real 0 a hair below zero
    (−6e-6 seen on gfs.20261024/00z f012). Where the step has the fill, the
    previous step's ``CPOFP`` (*prev*, the start of the window) is used: a
    shower that stopped before the step still fell in the window, and its
    phase is the one at the start, not the step's dry 0 ``CSNOW``. Without
    either, the categorical ``CSNOW`` (0/1) at the step.
    """
    for source in (raw, prev or {}):
        cpofp = source.get("CPOFP")
        if cpofp is not None and cpofp > -1.0:
            return min(100.0, max(0.0, cpofp)) / 100.0
    csnow = raw.get("CSNOW")
    if csnow is not None and csnow >= 0:
        return 1.0 if csnow >= 0.5 else 0.0
    return None


def gfs_surface_rates(
    raw: dict[str, float],
    prev: dict[str, float] | None,
    window_h: float | None,
) -> dict[str, float]:
    """Per-hour precipitation for one point from two GFS steps (#913).

    ``APCP`` and ``ACPCP`` are running totals since init (kg/m² ≡ mm), so the
    window's amount is their difference, spread evenly over ``window_h``.

    - ``precipitation_mm`` = ΔAPCP
    - ``showers_mm`` = ΔACPCP, the convective precipitation, as Open-Meteo
      defines showers
    - ``snowfall_cm`` = ΔAPCP × frozen share at the step × 0.7 cm/mm
    - ``rain_mm`` = (ΔAPCP − ΔACPCP) × (1 − frozen share), floored at 0: the
      large-scale liquid part. GRIB gives one frozen share for the whole
      column, so it is applied to the large-scale part alone; subtracting the
      whole snow amount would take convective snow off twice. ECMWF uses the
      same rule with its own ``sf / tp`` share (#958).

    The frozen share is the step's instantaneous ``CPOFP`` applied to the
    window ending there, else the previous step's (:func:`gfs_frozen_fraction`;
    *prev* must then carry ``CPOFP``). A missing component makes its field absent (unknown),
    never a smaller number; no precipitation means 0 snow and 0 rain whatever
    the share.
    """
    from weatherbrief.units import SNOW_CM_PER_MM_WATER

    if prev is None or window_h is None or window_h <= 0:
        return {}

    def _rate(var: str) -> float | None:
        cur, before = raw.get(var), prev.get(var)
        if cur is None or before is None:
            return None
        return max(0.0, (cur - before) / window_h)

    out: dict[str, float] = {}
    tot = _rate("APCP")
    conv = _rate("ACPCP")
    if tot is not None:
        out["precipitation_mm"] = tot
    if conv is not None:
        out["showers_mm"] = conv
    if tot is None:
        return out
    frozen = 0.0 if tot == 0.0 else gfs_frozen_fraction(raw, prev)
    if frozen is None:
        return out
    snow_water = tot * frozen
    out["snowfall_cm"] = snow_water * SNOW_CM_PER_MM_WATER
    if conv is not None:
        out["rain_mm"] = max(0.0, tot - conv) * (1.0 - frozen)
    return out


def decode_hrrr_cloud_diag_per_point(
    file_path: Path,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[str, float]]:
    """Decode HRRR cloud diagnostic + CAPE/CIN messages per route point (#457).

    Single-message scalar fields identified by (shortName, typeOfLevel) via
    ``_HRRR_CLOUD_DIAG_FIELD_MAP``. No-cloud cells are bitmap-masked (NaN) in
    HRRR — no 9999-style sentinel — so a cloud-free point simply yields no
    value, which downstream reads as "no ceiling / no cloud base".
    """
    import cfgrib

    n_points = len(latitudes)
    try:
        datasets = cfgrib.open_datasets(
            str(file_path), backend_kwargs={"indexpath": ""},
        )
    except Exception:
        logger.warning(
            "cfgrib failed to open HRRR cloud diag %s", file_path, exc_info=True,
        )
        return [{} for _ in range(n_points)]

    try:
        results: list[dict[str, float]] = [{} for _ in range(n_points)]
        for ds in datasets:
            for var_name, xr_var in ds.data_vars.items():
                field_name = _HRRR_CLOUD_DIAG_FIELD_MAP.get(
                    (str(var_name), xr_var.attrs.get("GRIB_typeOfLevel", ""))
                )
                if field_name is None:
                    continue
                values = _interpolate_per_point(xr_var, latitudes, longitudes)
                for i, val in enumerate(values):
                    if val is not None and field_name not in results[i]:
                        results[i][field_name] = val
        return results
    except Exception:
        logger.warning(
            "Failed to decode HRRR cloud diag from %s", file_path, exc_info=True,
        )
        return [{} for _ in range(n_points)]
    finally:
        for ds in datasets:
            ds.close()


# HRRR CIN above this is not packing noise: the verified convention is
# negative J/kg, so a clearly positive value means the provider flipped to
# magnitude convention and the number is unusable as-is (→ None, unknown).
_HRRR_CIN_POSITIVE_NOISE_JKG = 5.0

#: GFS shares HRRR's convention and its exact GRIB key, so it shares the
#: threshold. Verified live against gfs.20260822/06z f006 CIN at
#: ``180-0 mb above ground``: units J/kg, range **-1027.9 … +0.1**, 33.5% of
#: points negative and 66.5% barely positive — i.e. real inhibition is
#: negative and "no inhibition" packs to a hair above zero. Floor the noise,
#: drop anything clearly positive.
_NCEP_CIN_POSITIVE_NOISE_JKG = _HRRR_CIN_POSITIVE_NOISE_JKG


def _ncep_cin_jkg(raw: dict[str, float], key: str = "ml_cin_jkg") -> float | None:
    """Normalise an NCEP (GFS/HRRR) CIN value to the app's negative convention.

    NCEP delivers CIN already negative, unlike ECMWF and ICON whose magnitudes
    go through :func:`_normalize_model_cin`. Small positives are packing noise
    and floor to 0. A clearly positive value means the provider flipped to
    magnitude convention upstream: return None (unknown) rather than a number,
    because flooring it would turn a strong cap into "no inhibition" — and CIN
    gates the convective assessment (``eff_cin < -200``), so a silent sign flip
    is the most damaging error this field can carry.
    """
    value = raw.get(key)
    if value is None:
        return None
    value = float(value)
    if value > _NCEP_CIN_POSITIVE_NOISE_JKG:
        return None
    return min(0.0, value)


def build_hrrr_cloud_diagnostics(
    raw: dict[str, float],
) -> "NWPCloudDiagnostics | None":
    """Convert raw HRRR diagnostic values into NWPCloudDiagnostics (#457).

    HRRR's shape is closer to ECMWF's than GFS's: per-band covers WITHOUT
    per-band base/top/temp geometry, plus ceiling and one overall cloud base
    (mapped onto ``low.base_ft``, matching the ECMWF ``cbh`` treatment).
    Heights are HGT gpm and convert like the GFS ceiling (gpm → ft, same
    datum treatment as the GFS slot this replaces).

    CAPE/CIN are the 90-0 mb mixed-layer pair — the delivered HRRR
    90-hPa-layer product, comparable in intent (not algorithm) to ECMWF's
    lowest-100-hPa ``mlcape100``. HRRR CIN is already NEGATIVE J/kg
    (verified live 2026-07-26: range −745…0), matching the app's internal
    convention — unlike ECMWF/ICON magnitudes, it must NOT go through
    ``_normalize_model_cin``'s negation. Small residual positives (packing
    noise) are floored to 0; a LARGE positive would mean the sign
    convention changed upstream, and flooring it would turn a strong cap
    into "no inhibition" — it is dropped to None (unknown) instead
    (PR #508 review).

    ``convective_scheme_absent=True``: HRRR runs no parameterized deep
    convection and none of its explicit-realization products (REFC, echo
    tops, LTNG) are ingested yet, so this diag carries NO convective
    channel. Without the marker, ``assess_convective_nwp`` would read the
    generic band covers as "native scheme present but quiet" and grade a
    CAPE-2000 column NONE (PR #508 review); with it, the NWP method uses
    its CAPE fallback.
    """
    from weatherbrief.models.analysis import (
        NWPCloudDiagnostics,
        NWPCloudLayerDiag,
    )

    if not raw:
        return None

    def _gpm_to_ft(key: str) -> float | None:
        # Shares the NCEP HGT cloudCeiling encoding with GFS (#847).
        val = _drop_no_ceiling_fill(raw.get(key))
        if val is None:
            return None
        return round(val * _M_TO_FT)

    ceiling_ft = _gpm_to_ft("ceiling_gpm")
    cloud_base_ft = _gpm_to_ft("cloud_base_gpm")
    low_cover = raw.get("low_cover_pct")
    mid_cover = raw.get("mid_cover_pct")
    high_cover = raw.get("high_cover_pct")
    total_cover = raw.get("total_cover_pct")
    ml_cape = _opt_float(raw, "ml_cape_jkg")
    # Shared with GFS — same NCEP convention, same key, same threshold.
    ml_cin = _ncep_cin_jkg(raw)

    has_any = any(
        v is not None
        for v in (
            ceiling_ft, cloud_base_ft, low_cover, mid_cover, high_cover,
            total_cover, ml_cape, ml_cin,
        )
    )
    if not has_any:
        return None

    return NWPCloudDiagnostics(
        low=NWPCloudLayerDiag(cover_pct=low_cover, base_ft=cloud_base_ft),
        mid=NWPCloudLayerDiag(cover_pct=mid_cover),
        high=NWPCloudLayerDiag(cover_pct=high_cover),
        total_cover_pct=total_cover,
        ceiling_ft=ceiling_ft,
        ml_cape_jkg=ml_cape,
        ml_cin_jkg=ml_cin,
        convective_scheme_absent=True,
        band_definition="ncep",
    )


_G = 9.80665  # gravitational acceleration (m/s²)
_KT_PER_MS = 1.94384  # knots per m/s
_RD_DRY_AIR = 287.05  # specific gas constant for dry air, J/(kg·K)


_MAGNUS_A = 17.67
_MAGNUS_B_C = 243.5
_MAGNUS_RH_FLOOR_PCT = 0.1  # avoid log(0)


def magnus_dewpoint_c(t_c, rh_pct):
    """Dewpoint (°C) from T (°C) and RH (%) by Magnus over water.

    The one definition for every GRIB path: the sounding decode below (floats)
    and the Hewson grid (numpy arrays, ``hewson/grib_source.py``), so a
    briefing Td and a Hewson θe at the same point cannot drift apart. RH is
    floored at 0.1 %; RH above 100 % (model supersaturation) is kept.
    """
    if isinstance(rh_pct, (int, float)):
        log_rh = math.log(max(rh_pct, _MAGNUS_RH_FLOOR_PCT) / 100.0)
    else:
        import numpy as np

        log_rh = np.log(np.maximum(rh_pct, _MAGNUS_RH_FLOOR_PCT) / 100.0)
    gamma = _MAGNUS_A * t_c / (_MAGNUS_B_C + t_c) + log_rh
    return _MAGNUS_B_C * gamma / (_MAGNUS_A - gamma)


def relative_humidity_from_dewpoint_pct(t_c: float, td_c: float) -> float:
    """RH (%) from T and Td (°C): the inverse of :func:`magnus_dewpoint_c`.

    Same Magnus-over-water coefficients, so a GRIB T/Td pair turned into RH
    and back gives the Td it came from. Capped at 100 %: a 2 m dewpoint above
    the temperature is interpolation noise, not supersaturation.
    """
    e_td = math.exp(_MAGNUS_A * td_c / (_MAGNUS_B_C + td_c))
    e_t = math.exp(_MAGNUS_A * t_c / (_MAGNUS_B_C + t_c))
    return min(100.0, max(0.0, 100.0 * e_td / e_t))


def _convert_raw_sounding(
    raw: dict[str, float],
    pressure_hpa: int,
) -> dict[str, float]:
    """Convert raw GRIB sounding fields to PressureLevelData units.

    Input keys use raw_ prefix from _ECMWF_FULL_VAR_MAP.
    Output keys match PressureLevelData field names.
    """
    import math

    from weatherbrief.models.analysis import CONDENSATE_LEVEL_FIELDS

    out: dict[str, float] = {}

    # Pass through fields that need no conversion. The hydrometeor species
    # come from the shared inventory rather than a hand-written pair (#530):
    # this is the FULL SOUNDING REPLACEMENT path — the one ICON and ECMWF
    # actually take — so a species missing here is decoded, interpolated, and
    # then silently dropped on the floor before it ever reaches a consumer.
    for key in (*CONDENSATE_LEVEL_FIELDS,
                "cloud_area_fraction_pct", "vertical_velocity_pa_s"):
        if key in raw:
            out[key] = raw[key]

    # Temperature: K → °C
    t_k = raw.get("raw_temperature_k")
    if t_k is not None:
        out["temperature_c"] = t_k - 273.15

    # Relative humidity
    rh = raw.get("raw_relative_humidity_pct")
    if rh is None:
        # Fallback: derive RH from specific humidity + T + P
        q = raw.get("raw_specific_humidity_kg_kg")
        if q is not None and t_k is not None:
            # Saturation vapor pressure (Magnus formula, hPa)
            t_c = t_k - 273.15
            e_sat = 6.112 * math.exp(17.67 * t_c / (t_c + 243.5))
            # Mixing ratio from specific humidity
            w = q / (1.0 - q) if q < 1.0 else q
            # Saturation mixing ratio
            w_sat = 0.622 * e_sat / (pressure_hpa - e_sat) if pressure_hpa > e_sat else 1.0
            rh = min(100.0, max(0.0, (w / w_sat) * 100.0)) if w_sat > 0 else 0.0
    if rh is not None:
        out["relative_humidity_pct"] = rh

    # Dewpoint: prefer the model's own delivered value (HRRR DPT, #457);
    # otherwise derive from T + RH (Magnus formula).
    d_k = raw.get("raw_dewpoint_k")
    if d_k is not None:
        out["dewpoint_c"] = d_k - 273.15
    elif out.get("temperature_c") is not None and out.get("relative_humidity_pct") is not None:
        out["dewpoint_c"] = magnus_dewpoint_c(
            out["temperature_c"], out["relative_humidity_pct"],
        )

    # Geopotential height: prefer delivered gh (gpm ≈ m), fall back to z/g.
    # ECMWF delivers z only at level 1 by catalogue design; for pre-amendment
    # archives or ICON the hypsometric fill below is the final safety net.
    gh_m = raw.get("geopotential_height_m")
    if gh_m is not None:
        out["geopotential_height_m"] = gh_m
    else:
        z = raw.get("raw_geopotential_m2_s2")
        if z is not None:
            out["geopotential_height_m"] = z / _G

    # Wind u, v → speed (kt) and direction (deg)
    u = raw.get("raw_u_wind_m_s")
    v = raw.get("raw_v_wind_m_s")
    if u is not None and v is not None:
        speed_ms = math.sqrt(u * u + v * v)
        out["wind_speed_kt"] = speed_ms * _KT_PER_MS
        if speed_ms > 0.01:
            out["wind_direction_deg"] = (math.atan2(-u, -v) * 180.0 / math.pi) % 360.0
        else:
            out["wind_direction_deg"] = 0.0

    # Physical vertical velocity (m/s, ICON) → omega (Pa/s)
    w_ms = raw.get("raw_w_m_s")
    if w_ms is not None and t_k is not None:
        from weatherbrief.fetch.omega import w_to_omega_pa_s
        out["vertical_velocity_pa_s"] = w_to_omega_pa_s(w_ms, pressure_hpa, t_k)

    return out


def build_pressure_levels_from_grib(
    point_data: dict[int, dict[str, float]],
    reference_heights_m: dict[int, float] | None = None,
    msl_pressure_hpa: float | None = None,
) -> list:
    """Build PressureLevelData objects from decoded ECMWF GRIB data.

    Converts raw GRIB fields (temperature in K, wind in m/s, geopotential
    in m²/s²) to PressureLevelData units and returns a sorted list (highest
    pressure / lowest altitude first).

    Where ``geopotential_height_m`` is missing after ``_convert_raw_sounding``
    (e.g. ICON model levels, which DWD never ships geopotential for, or
    pre-amendment ECMWF archives), it is derived via the hypsometric equation
    from temperature + pressure. Current ECMWF runs deliver ``gh`` on every
    pressure level, so this fill is a no-op for them.

    Args:
        reference_heights_m: Optional ``{pressure_hpa: geopotential height m}``
            from an independent source for the SAME point and valid time —
            in practice the Open-Meteo levels already on the hourly the GRIB
            column is about to replace. Used only to give the reconstruction
            a real datum instead of ISA (#486); see
            ``_fill_missing_geopotential_height``.
        msl_pressure_hpa: The model's own mean sea-level pressure at the
            same point and valid time. The datum when no reference heights
            exist, i.e. when the slot was built from GRIB with no Open-Meteo
            levels underneath (#912).
    """
    from weatherbrief.models.analysis import PressureLevelData

    # First pass: convert each level's raw fields to output units.
    converted_by_p: dict[int, dict[str, float]] = {}
    for p_hpa, raw_fields in point_data.items():
        converted = _convert_raw_sounding(raw_fields, p_hpa)
        if converted:
            converted_by_p[p_hpa] = converted

    _fill_missing_geopotential_height(
        converted_by_p, reference_heights_m=reference_heights_m,
        msl_pressure_hpa=msl_pressure_hpa,
    )

    return [
        PressureLevelData(pressure_hpa=p_hpa, **converted)
        for p_hpa, converted in sorted(converted_by_p.items(), reverse=True)
    ]


def _virtual_temperature_k(
    temperature_c: float,
    relative_humidity_pct: float | None,
    pressure_hpa: float,
) -> float:
    """Virtual temperature (K) from T, RH and p — falls back to T when dry.

    ``Tv = T / (1 − (e/p)(1 − ε))`` with ``ε = R_d/R_v = 0.622`` and vapour
    pressure ``e`` from the Magnus saturation formula (over water, the same
    coefficients ``_convert_raw_sounding`` already uses for dewpoint).

    Tv is what the hypsometric equation actually calls for: moist air is less
    dense than dry air at the same temperature, so using T under-estimates
    layer thickness by ~0.5–1 % in warm moist air (#486).
    """
    import math

    if relative_humidity_pct is None or pressure_hpa <= 0:
        return temperature_c + 273.15
    rh = max(0.0, min(100.0, relative_humidity_pct))
    e_sat = 6.112 * math.exp(17.67 * temperature_c / (temperature_c + 243.5))
    e = (rh / 100.0) * e_sat
    denom = 1.0 - (e / pressure_hpa) * (1.0 - 0.622)
    if denom <= 0:
        return temperature_c + 273.15
    return (temperature_c + 273.15) / denom


def _height_above_msl_m(
    p_hpa: float, msl_hpa: float, temperature_c: float, rh_pct: float | None,
) -> float:
    """Height (m) of the ``p_hpa`` surface above mean sea level, from MSLP.

    Hypsometric thickness of the layer between the model's MSLP and ``p_hpa``,
    with the layer's virtual temperature taken as the level's own, warmed
    towards sea level at the standard 6.5 K/km — the same assumption MSLP
    reduction makes, so this is close to inverting it. Two passes settle the
    mean temperature; a level below sea level comes out negative.
    """
    tv = _virtual_temperature_k(temperature_c, rh_pct, p_hpa)
    log_ratio = math.log(msl_hpa / p_hpa)
    z = (_RD_DRY_AIR * tv / _G) * log_ratio
    for _ in range(2):
        z = (_RD_DRY_AIR * (tv + 0.0065 * z / 2.0) / _G) * log_ratio
    return z


def _fill_missing_geopotential_height(
    converted_by_p: dict[int, dict[str, float]],
    *,
    reference_heights_m: dict[int, float] | None = None,
    msl_pressure_hpa: float | None = None,
) -> None:
    """Derive ``geopotential_height_m`` via the hypsometric equation.

    Mutates the per-level dicts in-place. Picks the surface-most level whose
    height is known, then integrates outward from it in both directions with
    the layer-mean VIRTUAL temperature::

        Δz = (R_d / g) · Tv_mean · ln(p_lower / p_upper)

    Levels that already carry a real ``geopotential_height_m`` are preserved
    (so if the feed starts delivering ``z`` at more levels, those values win)
    and each one re-anchors the integration above it.

    No-op if every level already has geopotential, or if temperature is
    missing anywhere in the column (can't integrate reliably).

    Used as a safety net when the source doesn't deliver geopotential on
    every pressure level — e.g. ICON model levels (DWD never ships it) and
    pre-amendment ECMWF archives (only ``z`` at level 1). For current ECMWF
    full-coverage runs the ``gh`` field is decoded directly and the
    ``all-present`` guard below makes this function a no-op.

    **Datum (#486).** ``reference_heights_m`` supplies real geopotential
    heights for the same point and valid time from an independent source —
    in practice Open-Meteo's own levels for the same model. The surface-most
    matching level becomes the datum, and ONLY that one: the reference sets
    where the column sits, never how thick its layers are. Without a
    reference, ``msl_pressure_hpa`` (the model's own MSLP at the point) puts
    the surface-most level at its hypsometric height above sea level (#912:
    a GRIB-primary ICON slot has no Open-Meteo levels to borrow from). With
    neither, the column falls back to the ISA altitude of its surface-most
    pressure level.

    Note what the ISA fallback does and does not cost. It is *not* a terrain
    error: ``pressure_hpa_to_altitude_m`` maps pressure to height, and the
    anchor level's pressure already encodes terrain (795 hPa → 2000 m, which
    is about the near-surface pressure over 2000 m terrain). The real error
    is that pressure surface's deviation from ISA, driven by MSLP and column
    mean temperature — order 100–300 m in a deep low or a cold column, and a
    *uniform* offset, since the thicknesses come from the integration below
    and are unaffected by the anchor.
    """
    import math

    from weatherbrief.models.analysis import pressure_hpa_to_altitude_m

    if not converted_by_p:
        return

    if all(d.get("geopotential_height_m") is not None for d in converted_by_p.values()):
        return

    if not all(d.get("temperature_c") is not None for d in converted_by_p.values()):
        return

    # Surface (highest pressure) → TOA (lowest pressure).
    sorted_p = sorted(converted_by_p.keys(), reverse=True)

    # Seed ONE datum from the reference: the surface-most level the two
    # sources share. Seeding every match would make the reference dictate the
    # column's thicknesses too, and it comes from a different run of the same
    # model — small disagreements would show up as kinks. One datum keeps the
    # profile's shape entirely GRIB-derived and moves it as a rigid column.
    if reference_heights_m:
        for p_hpa in sorted_p:
            level = converted_by_p[p_hpa]
            if level.get("geopotential_height_m") is not None:
                break  # the column already has a real datum at or below here
            height_m = reference_heights_m.get(p_hpa)
            if height_m is not None:
                level["geopotential_height_m"] = height_m
                break

    def _thickness_m(p_lower: int, p_upper: int) -> float:
        """Hypsometric thickness of the (p_lower, p_upper) layer, metres."""
        lower = converted_by_p[p_lower]
        upper = converted_by_p[p_upper]
        tv_lower = _virtual_temperature_k(
            lower["temperature_c"], lower.get("relative_humidity_pct"), p_lower,
        )
        tv_upper = _virtual_temperature_k(
            upper["temperature_c"], upper.get("relative_humidity_pct"), p_upper,
        )
        tv_mean = 0.5 * (tv_lower + tv_upper)
        return (_RD_DRY_AIR * tv_mean / _G) * math.log(p_lower / p_upper)

    # Datum: the surface-most level that already knows its height (delivered
    # or seeded). Only when nothing in the column does do we fall back to ISA
    # at the surface-most level.
    datum_i = next(
        (
            i for i, p in enumerate(sorted_p)
            if converted_by_p[p].get("geopotential_height_m") is not None
        ),
        None,
    )
    if datum_i is None:
        datum_i = 0
        surface = converted_by_p[sorted_p[0]]
        if msl_pressure_hpa is not None and msl_pressure_hpa > 0:
            surface["geopotential_height_m"] = _height_above_msl_m(
                sorted_p[0], msl_pressure_hpa,
                surface["temperature_c"], surface.get("relative_humidity_pct"),
            )
        else:
            surface["geopotential_height_m"] = pressure_hpa_to_altitude_m(sorted_p[0])

    # Downward from the datum (higher pressure, lower altitude).
    for i in range(datum_i - 1, -1, -1):
        below = converted_by_p[sorted_p[i]]
        if below.get("geopotential_height_m") is not None:
            continue
        above_p = sorted_p[i + 1]
        below["geopotential_height_m"] = (
            converted_by_p[above_p]["geopotential_height_m"]
            - _thickness_m(sorted_p[i], above_p)
        )

    # Upward from the datum (lower pressure, higher altitude).
    for i in range(datum_i + 1, len(sorted_p)):
        upper = converted_by_p[sorted_p[i]]
        if upper.get("geopotential_height_m") is not None:
            continue
        lower_p = sorted_p[i - 1]
        upper["geopotential_height_m"] = (
            converted_by_p[lower_p]["geopotential_height_m"]
            + _thickness_m(lower_p, sorted_p[i])
        )


def decode_ecmwf_surface_per_point(
    file_path: Path,
    latitudes: list[float],
    longitudes: list[float],
) -> tuple[list[dict[str, float]], list[bool]]:
    """Decode ECMWF surface/single-level (a1) GRIB and interpolate per point.

    Direct eccodes read (#674 phase 1); expected output is pinned in
    ``tests/test_grib_reader.py`` against committed fixtures. The zero-weight
    edge rule lives in ``grib_reader.gather_bilinear``. First grid with a
    value wins.

    Returns:
        Tuple of:
        - Per-point raw dicts: [{field_name: value, …}, …]
        - Coverage mask
    """
    n_points = len(latitudes)
    try:
        return _decode_ecmwf_surface_direct(file_path, latitudes, longitudes)
    except Exception:
        logger.warning("Failed to decode ECMWF surface data from %s", file_path, exc_info=True)
        return [{} for _ in range(n_points)], [False] * n_points


def _ecmwf_seam_sentinels() -> dict[str, float]:
    """Surface fields whose 9999 m "no cloud" must not blend at a seam."""
    return {
        _ECMWF_CLOUD_DIAG_FIELD_MAP[k]: _ECMWF_NO_CLOUD_SENTINEL_M - 1.0
        for k in ("ceil", "cbh", "hcct")
    }


def _native_grid_weights(uuid: str, targets_lat, targets_lon, source=None):
    """``(IconNativeGrid, NativeWeights)`` for an ICON native-grid message.

    ``(None, None)`` when the grid's centres are not on disk (the fetch side
    puts them there with ``ensure_icon_native_grid`` before any decode); the
    message is then skipped, so its field is missing rather than wrong, and
    ``icon_grid.find_grid`` logs one error per grid. *source* (the GRIB file's
    path) locates the grid next to the run cache. The sampling is the grid's
    ``default_method`` (per model, #974).
    """
    from weatherbrief.fetch.grib.icon_grid import find_grid

    grid = find_grid(uuid, source)
    if grid is None:
        return None, None
    return grid, grid.weights(targets_lat, targets_lon)


class _Series:
    """One (variable, typeOfLevel, grid) group of gathered messages."""

    __slots__ = ("var", "type_of_level", "param_id", "grid_rank", "bw", "grid", "levels", "edges")

    def __init__(
        self, var: str, type_of_level: str, param_id: int, grid_rank: int, bw, grid,
    ) -> None:
        self.var = var
        self.type_of_level = type_of_level
        self.param_id = param_id
        self.grid_rank = grid_rank
        self.bw = bw
        self.grid = grid
        # level → [(header, gathered values or None when no target is in-bounds)]
        self.levels: dict[float, list[tuple[tuple, "np.ndarray | None"]]] = {}
        # level → {row index: row values}: the grid's top and bottom rows, kept
        # (from the same first message as ``level_values``) only when a target
        # sits next to the grid's edge and seams are bridged (#672).
        self.edges: dict[float, dict[int, "np.ndarray"]] = {}

    def single_header(self) -> bool:
        """False when a level carries more than one step/date/member."""
        return all(
            len({h for h, _ in msgs}) == 1 for msgs in self.levels.values()
        )

    def level_values(self, lev: float) -> "np.ndarray | None":
        return self.levels[lev][0][1]


def _step_window_hours(step_range: str) -> float:
    """Width of a ``stepRange`` such as ``"9-12"`` (3); a bare step is 0."""
    start, sep, end = step_range.partition("-")
    if not sep:
        return 0.0
    try:
        return float(end) - float(start)
    except ValueError:
        return float("inf")


def _gather_series(
    source: Path | bytes,
    latitudes: list[float],
    longitudes: list[float],
    select,
    *,
    bridge_seams: bool = False,
    nearest_vars: frozenset[str] = frozenset(),
    unit_scale: "dict[int, float] | None" = None,
    shortest_window_vars: "dict[str, str] | None" = None,
) -> list[_Series]:
    """Read ``source`` once, gathering each selected message at every target.

    ``select(msg)`` decides from header keys alone whether a message is wanted;
    unwanted messages are never unpacked, nor are messages on a grid that no
    target falls inside. Returns the series in cfgrib's processing order.

    ``bridge_seams``: also unpack a grid a target sits just outside of (see
    ``_near_grid_edge``) and keep its edge rows in ``_Series.edges`` for the
    seam fill (#672, ``_series_seams``).

    ``nearest_vars``: lower-case short names gathered from the nearest cell
    instead of bilinearly (categorical fields, #411). They keep no edge rows,
    so a seam point gets no value rather than a blended category.

    ``unit_scale``: passed to ``iter_messages`` (ECMWF: ``ECMWF_LEGACY_UNIT_SCALE``).

    ``shortest_window_vars``: lower-case delivered name -> common name, for
    statistically processed fields that may arrive with several time windows ending at the step (IFS
    50r2 ``max_i10fg``: 1h, 3h and 6h, #1126). Only the shortest window is kept
    per level, which is the old "since previous post-processing" field. A
    single-window field is unaffected.
    """
    import numpy as np

    from weatherbrief.fetch.grib.grib_reader import (
        HEADER_STEP_RANGE,
        gather_bilinear,
        gather_nearest,
        iter_messages,
    )
    from weatherbrief.fetch.grib.icon_grid import gather_native

    targets_lat = np.asarray(latitudes, dtype=np.float64)
    targets_lon = np.asarray(longitudes, dtype=np.float64)
    # grid key → (rank in file order, grid, weights or None for degenerate,
    # keep edge rows for a seam)
    grids: dict[str, tuple[int, object, object, bool]] = {}
    series: dict[tuple[str, str, str], _Series] = {}

    for msg in iter_messages(source, unit_scale=unit_scale):
        if not select(msg):
            continue
        entry = grids.get(msg.grid_key)
        if entry is None:
            grid = msg.grid()
            bw = None
            near_edge = False
            if grid is None and msg.uuid:
                # ICON native grid (#974): weights from the grid's cell centres.
                grid, bw = _native_grid_weights(msg.uuid, targets_lat, targets_lon, source)
            elif grid is not None:
                bw = _bilinear_grid_weights(grid.lats, grid.lons, targets_lat, targets_lon)
                near_edge = bridge_seams and _near_grid_edge(
                    grid.lats, grid.lons, targets_lat, targets_lon,
                )
            entry = (len(grids), grid, bw, near_edge)
            grids[msg.grid_key] = entry
        rank, grid, bw, near_edge = entry
        if grid is None or bw is None:
            continue
        windowed = (shortest_window_vars or {}).get(msg.var.lower())
        var = windowed or msg.var
        skey = (var, msg.type_of_level, msg.grid_key)
        s = series.get(skey)
        if s is None:
            s = _Series(var, msg.type_of_level, msg.param_id, rank, bw, grid)
            series[skey] = s
        # A narrower window replaces the held one (values and edges), but only
        # once its own values have been read: a corrupt message must not take
        # the good wider window with it.
        replaces = False
        if windowed:
            held = s.levels.get(msg.level)
            if held:
                width = _step_window_hours(msg.header[HEADER_STEP_RANGE])
                if width >= _step_window_hours(held[0][0][HEADER_STEP_RANGE]):
                    continue  # a window at least as narrow is already held
                replaces = True
        gathered = None
        if msg.uuid:
            if bw.inb_idx.size:
                values = msg.native_values()
                if values is None or values.size != grid.n_cells:
                    logger.warning(
                        "GRIB message skipped: %s level %s value count != native grid %s",
                        msg.var, msg.level, grid.uuid,
                    )
                    continue
                gathered = gather_native(values, bw)
            if replaces:
                del s.levels[msg.level]
            s.levels.setdefault(msg.level, []).append((msg.header, gathered))
            continue
        if bw.inb_idx.size or near_edge:
            values = msg.values(grid)
            if values is None:
                # Value count disagrees with the grid header — a corrupt or
                # truncated message. Dropping the level can take a series under
                # the 2-level floor and lose the variable, so say so loudly
                # rather than let it read as a genuinely absent field.
                logger.warning(
                    "GRIB message skipped: %s level %s value count != grid %s (%s)",
                    msg.var, msg.level, grid.shape,
                    source if isinstance(source, (str, Path)) else "bytes",
                )
                continue
            categorical = msg.var.lower() in nearest_vars
            if bw.inb_idx.size:
                gathered = (
                    gather_nearest(values, bw) if categorical
                    else gather_bilinear(values, bw)
                )
            if near_edge and not categorical and (replaces or msg.level not in s.levels):
                top, bot = int(np.argmax(grid.lats)), int(np.argmin(grid.lats))
                # Copies: a row view would keep the whole field alive.
                s.edges[msg.level] = {top: values[top].copy(), bot: values[bot].copy()}
        if replaces:
            del s.levels[msg.level]
        s.levels.setdefault(msg.level, []).append((msg.header, gathered))

    return sorted(
        series.values(),
        key=lambda s: (s.type_of_level, s.grid_rank, s.param_id, s.var),
    )


def _series_seams(
    series: list[_Series],
    latitudes: list[float],
    longitudes: list[float],
    sentinel_keys: "dict | None" = None,
    fill_held: bool = True,
) -> _SeamAccumulator | None:
    """Seam plan over the grids of ``series`` (direct decode, #672).

    The direct counterpart of ``_seam_setup``: series index plays the dataset
    index, grids are identified by ``_axes_signature``. None when no target
    falls in a seam.

    ``fill_held=False`` serves only the two-sided points and leaves the
    one-sided ones to Open-Meteo (#679) — see ``_SeamAccumulator``.
    """
    grids: list[tuple] = []
    sigs: dict[tuple, int] = {}
    s_grid: list[int | None] = []
    for s in series:
        sig = _axes_signature(s.grid.lats, s.grid.lons)
        if sig not in sigs:
            sigs[sig] = len(grids)
            grids.append((s.grid.lats, s.grid.lons))
        s_grid.append(sigs[sig])
    plan = _plan_grid_seams(grids, latitudes, longitudes)
    if not plan:
        return None
    acc = _SeamAccumulator(plan, s_grid, sentinel_keys, fill_held=fill_held)
    return acc if (acc.plan or acc.held_skipped) else None


def _add_seam_level(seams: _SeamAccumulator | None, si: int, s: _Series, lev: float, key) -> None:
    """Feed series ``si``'s edge rows at ``lev`` to the seam fill, if any."""
    if seams is None or not seams.has(si):
        return
    edges = s.edges.get(lev)
    if edges is not None:
        seams.add(si, key, _EdgeRows(edges))


def decode_ecmwf_pressure_per_point_corridor(
    file_path: Path,
    latitudes: list[float],
    longitudes: list[float],
    corridor_latitudes: list[float],
    corridor_longitudes: list[float],
) -> "tuple[list[dict[int, dict[str, float]]], list[bool], tuple[list[int], dict[str, np.ndarray]] | None]":
    """:func:`decode_ecmwf_pressure_per_point` plus corridor samples (#1131, #1137).

    One read of the file for both: the samples are appended to the route
    points. The route part is exactly what
    :func:`decode_ecmwf_pressure_per_point` returns. The third item is
    ``(levels_hpa, fields)``: ``fields`` maps each ``SAMPLE_FIELDS`` name
    (cover, then the icing inputs in route units) to an
    ``(n_samples, n_levels)`` float array, NaN where a sample has no value;
    None when no sample got a cover.
    """
    pl, cov, extra = _decode_with_extra_points(
        file_path, latitudes, longitudes, corridor_latitudes, corridor_longitudes,
    )
    return pl, cov, _corridor_sample_fields(extra) if extra is not None else None


def _decode_with_extra_points(file_path, latitudes, longitudes, extra_lats, extra_lons):
    n = len(latitudes)
    if not extra_lats or len(extra_lats) != len(extra_lons):
        pl, cov = decode_ecmwf_pressure_per_point(file_path, latitudes, longitudes)
        return pl, cov, None
    pl_all, cov_all = decode_ecmwf_pressure_per_point(
        file_path,
        list(latitudes) + list(extra_lats),
        list(longitudes) + list(extra_lons),
    )
    return pl_all[:n], cov_all[:n], pl_all[n:]


# Raw decoded keys the corridor samples need (#1137).
_CORRIDOR_RAW_KEYS = (
    "cloud_area_fraction_pct",
    "raw_temperature_k",
    "raw_relative_humidity_pct",
    "raw_specific_humidity_kg_kg",
    "cloud_liquid_water_kg_kg",
    "ice_mixing_ratio_kg_kg",
    "vertical_velocity_pa_s",
    "raw_w_m_s",
)


def _corridor_sample_fields(
    per_sample: list[dict[int, dict[str, float]]],
) -> "tuple[list[int], dict[str, np.ndarray]] | None":
    """Raw per-sample level dicts -> ``(levels, {field: (n_samples, n_levels)})``.

    Levels are those where some sample has a cover.
    """
    import numpy as np

    levels = sorted(
        {int(p) for d in per_sample for p, f in d.items() if "cloud_area_fraction_pct" in f},
        reverse=True,
    )
    if not levels:
        return None
    col = {p: j for j, p in enumerate(levels)}
    raw = {
        k: np.full((len(per_sample), len(levels)), np.nan, dtype=np.float64)
        for k in _CORRIDOR_RAW_KEYS
    }
    for i, d in enumerate(per_sample):
        for p, f in d.items():
            j = col.get(int(p))
            if j is None:
                continue
            for k in _CORRIDOR_RAW_KEYS:
                v = f.get(k)
                if v is not None:
                    raw[k][i, j] = v
    return levels, _convert_raw_sample_arrays(raw, levels)


def _convert_raw_sample_arrays(
    raw: "dict[str, np.ndarray]", levels: list[int],
) -> "dict[str, np.ndarray]":
    """``_convert_raw_sounding`` on whole ``(n_samples, n_levels)`` arrays (#1137).

    The same formulas, for the fields the corridor icing needs: temperature
    (K -> C), relative humidity (delivered, else from specific humidity with
    the same Magnus fallback), cloud water and ice (kg/kg, unchanged), omega
    (delivered Pa/s, else from ICON's w in m/s) and cover. A test pins the
    two against each other.
    """
    import numpy as np

    from weatherbrief.fetch.omega import G, RD_DRY_AIR

    def _get(k: str) -> "np.ndarray | None":
        return raw.get(k)

    shape = next(iter(raw.values())).shape
    nan = np.full(shape, np.nan)
    p = np.broadcast_to(np.asarray(levels, dtype=np.float64), shape)
    t_k = _get("raw_temperature_k")
    t_k = nan if t_k is None else t_k
    t_c = t_k - 273.15
    rh = _get("raw_relative_humidity_pct")
    rh = nan.copy() if rh is None else rh.copy()
    q = _get("raw_specific_humidity_kg_kg")
    if q is not None:
        with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
            e_sat = 6.112 * np.exp(17.67 * t_c / (t_c + 243.5))
            w = np.where(q < 1.0, q / (1.0 - q), q)
            w_sat = np.where(p > e_sat, 0.622 * e_sat / (p - e_sat), 1.0)
            rh_q = np.where(w_sat > 0, np.clip(w / w_sat * 100.0, 0.0, 100.0), 0.0)
        fill = ~np.isfinite(rh) & np.isfinite(q) & np.isfinite(t_k)
        rh[fill] = rh_q[fill]
    omega = _get("vertical_velocity_pa_s")
    omega = nan.copy() if omega is None else omega.copy()
    w_ms = _get("raw_w_m_s")
    if w_ms is not None:
        # ICON's w overrides, as in ``_convert_raw_sounding``.
        with np.errstate(invalid="ignore", divide="ignore"):
            om = -((p * 100.0) / (RD_DRY_AIR * t_k)) * G * w_ms
        ok = np.isfinite(w_ms) & np.isfinite(t_k)
        omega[ok] = om[ok]

    def _pass(k: str) -> "np.ndarray":
        a = _get(k)
        return nan.copy() if a is None else a

    return {
        "cloud_area_fraction_pct": _pass("cloud_area_fraction_pct"),
        "temperature_c": t_c,
        "relative_humidity_pct": rh,
        "cloud_liquid_water_kg_kg": _pass("cloud_liquid_water_kg_kg"),
        "ice_mixing_ratio_kg_kg": _pass("ice_mixing_ratio_kg_kg"),
        "vertical_velocity_pa_s": omega,
    }


def _decode_ecmwf_pressure_direct(
    file_path: Path,
    latitudes: list[float],
    longitudes: list[float],
) -> tuple[list[dict[int, dict[str, float]]], list[bool]]:
    """eccodes body of ``decode_ecmwf_pressure_per_point``."""
    import numpy as np

    n_points = len(latitudes)
    results: list[dict[int, dict[str, float]]] = [{} for _ in range(n_points)]
    covered: list[bool] = [False] * n_points
    if n_points == 0:
        return results, covered

    def select(msg) -> bool:
        return (
            msg.type_of_level == "isobaricInhPa"
            and msg.var.lower() in _ECMWF_FULL_VAR_MAP
        )

    from weatherbrief.fetch.grib.grib_reader import ECMWF_LEGACY_UNIT_SCALE

    series = _gather_series(
        file_path, latitudes, longitudes, select, bridge_seams=True,
        unit_scale=ECMWF_LEGACY_UNIT_SCALE,
    )
    seams = _series_seams(series, latitudes, longitudes)
    # (p_hpa, field) → points already holding a value: first grid wins. The
    # NaN / first-wins test and the scale run on whole rows; only the values
    # that land touch a dict, written in the per-value loop's order so every
    # dict keeps its key order (#704).
    held: dict[tuple[int, str], np.ndarray] = {}
    covered_mask = np.zeros(n_points, dtype=bool)
    for si, s in enumerate(series):
        if len(s.levels) < 2:
            logger.debug("skip %s: single pressure level %s", s.var, list(s.levels))
            continue
        if not s.single_header():
            logger.debug("skip %s: more than one step/member per level", s.var)
            continue
        var_lower = s.var.lower()
        field_name = _ECMWF_FULL_VAR_MAP[var_lower]
        scale = 100.0 if var_lower in _ECMWF_FRAC_TO_PCT else 1.0
        inb_idx = s.bw.inb_idx
        for lev in sorted(s.levels, reverse=True):
            p_hpa = int(lev)
            _add_seam_level(seams, si, s, lev, (p_hpa, field_name, scale))
            row = s.level_values(lev)
            if row is None:
                continue
            taken = held.get((p_hpa, field_name))
            if taken is None:
                taken = held[(p_hpa, field_name)] = np.zeros(n_points, dtype=bool)
            ok = ~np.isnan(row) & ~taken[inb_idx]
            pts = inb_idx[ok]
            if not pts.size:
                continue
            taken[pts] = True
            covered_mask[pts] = True
            values = np.asarray(row, dtype=np.float64)[ok] * scale
            for pt_idx, v in zip(pts.tolist(), values.tolist()):
                level_fields = results[pt_idx].get(p_hpa)
                if level_fields is None:
                    results[pt_idx][p_hpa] = {field_name: v}
                else:
                    level_fields[field_name] = v
    covered = covered_mask.tolist()

    # Seam points are outside every grid, so nothing above has filled them;
    # drain_into keeps first-wins explicit all the same.
    if seams is not None:
        seams.drain_into(results, covered, "pressure-level")

    # Mirror the cfgrib path: a level dict is only created when it gets a value.
    return results, covered


def _decode_ecmwf_surface_direct(
    file_path: Path,
    latitudes: list[float],
    longitudes: list[float],
) -> tuple[list[dict[str, float]], list[bool]]:
    """eccodes body of ``decode_ecmwf_surface_per_point``."""
    import numpy as np

    n_points = len(latitudes)
    results: list[dict[str, float]] = [{} for _ in range(n_points)]
    covered: list[bool] = [False] * n_points
    if n_points == 0:
        return results, covered

    def select(msg) -> bool:
        var = msg.var.lower()
        return _ECMWF_WINDOWED_FIELDS.get(var, var) in _ECMWF_CLOUD_DIAG_FIELD_MAP

    from weatherbrief.fetch.grib.grib_reader import ECMWF_LEGACY_UNIT_SCALE

    series = _gather_series(
        file_path, latitudes, longitudes, select, bridge_seams=True,
        nearest_vars=_ECMWF_CATEGORICAL_FIELDS,
        unit_scale=ECMWF_LEGACY_UNIT_SCALE,
        shortest_window_vars=_ECMWF_WINDOWED_FIELDS,
    )
    # Surface fields: two-sided seam points only (#679). A held value would
    # replace Open-Meteo's correctly placed ECMWF surface value with one from
    # the edge row ~42 km south, so it is not served at all.
    seams = _series_seams(
        series, latitudes, longitudes, _ecmwf_seam_sentinels(), fill_held=False,
    )
    # field → points already holding a value: first grid wins. Row-wise like
    # the pressure decoder (#704).
    held: dict[str, np.ndarray] = {}
    covered_mask = np.zeros(n_points, dtype=bool)
    for si, s in enumerate(series):
        # The surface decoder interpolated 2-D fields only: a series with more
        # than one level or step was a 3-D cfgrib variable and yielded nothing.
        if len(s.levels) != 1 or not s.single_header():
            logger.debug("skip %s: not a single 2-D field", s.var)
            continue
        field_name = _ECMWF_CLOUD_DIAG_FIELD_MAP[s.var.lower()]
        lev = next(iter(s.levels))
        _add_seam_level(seams, si, s, lev, field_name)
        row = s.level_values(lev)
        if row is None:
            continue
        inb_idx = s.bw.inb_idx
        taken = held.get(field_name)
        if taken is None:
            taken = held[field_name] = np.zeros(n_points, dtype=bool)
        ok = ~np.isnan(row) & ~taken[inb_idx]
        pts = inb_idx[ok]
        if not pts.size:
            continue
        taken[pts] = True
        covered_mask[pts] = True
        values = np.asarray(row, dtype=np.float64)[ok]
        for pt_idx, v in zip(pts.tolist(), values.tolist()):
            results[pt_idx][field_name] = v
    covered = covered_mask.tolist()

    if seams is not None:
        seams.drain_into(results, covered, "surface")

    return results, covered


# typeOfLevel values the ICON decoder treats as model levels (cfgrib named the
# level dimension after the typeOfLevel). Real ICON-EU/D2 model-level files
# carry ``generalVerticalLayer``. A message with no typeOfLevel ("") is NOT
# accepted: it would let a surface/single-level field through, held back only
# by the ``len(levels) < 2`` rule below.
_ICON_MODEL_LEVEL_TYPES = {"generalVerticalLayer", "generalVertical", "hybrid"}


def _decode_icon_eu_single_var_direct(
    grib_bytes: bytes,
    latitudes: list[float],
    longitudes: list[float],
) -> dict[int, list[float | None]]:
    """eccodes body of ``_decode_icon_eu_single_var``.

    Every variable in the blob is decoded (the blob holds one in practice).
    A level present on more than one grid takes the last grid's column, as
    the cfgrib path did.
    """
    n_points = len(latitudes)
    level_values: dict[int, list[float | None]] = {}

    def select(msg) -> bool:
        return msg.type_of_level in _ICON_MODEL_LEVEL_TYPES

    for s in _gather_series(grib_bytes, latitudes, longitudes, select):
        if len(s.levels) < 2:
            logger.debug("skip %s: single model level %s", s.var, list(s.levels))
            continue
        if not s.single_header():
            logger.debug("skip %s: more than one step/member per level", s.var)
            continue
        inb_idx = s.bw.inb_idx
        for lev in sorted(s.levels):
            row = s.level_values(lev)
            col: list[float | None] = [None] * n_points
            if row is not None:
                for k, pt in enumerate(inb_idx):
                    v = float(row[k])
                    if not math.isnan(v):
                        col[pt] = v
            level_values[int(lev)] = col

    return level_values


_ECMWF_NO_CLOUD_SENTINEL_M = 9999.0  # ECMWF's documented "no cloud" value
# Tolerance for matching the LITERAL sentinel on fields where real heights
# can exceed it (hcct: towers above ~FL330 are 9999 m+ AGL). A float32-packed
# literal 9999 decodes within a fraction of a metre; a genuine height landing
# inside ±0.5 m of it is negligible, and dropping it costs nothing.
_ECMWF_SENTINEL_EXACT_TOL_M = 0.5


def model_surface_height_m(
    pressure_levels: list,
    surface_pressure_hpa: float,
) -> float | None:
    """The model's own orography at a point, in metres MSL (#487).

    Reads the geopotential-height column where surface pressure crosses it:
    ``z(p_surface)``, log-linear in pressure between the two bracketing
    levels. When ``sp`` is higher-pressure than every level (low terrain,
    the usual case at sea level) the surface-most level is extended downward
    hypsometrically with its own temperature.

    Deriving terrain this way rather than from an elevation dataset is
    deliberate: an AGL field is referenced to the MODEL's orography, which
    at ~9 km resolution differs from real terrain by hundreds of metres in
    mountains. Converting AGL→MSL with SRTM would trade one datum error for
    another.

    Returns None when the column carries no usable heights.
    """
    import math

    if surface_pressure_hpa is None or surface_pressure_hpa <= 0:
        return None

    known = sorted(
        (
            (float(pl.pressure_hpa), float(pl.geopotential_height_m))
            for pl in pressure_levels
            if pl.pressure_hpa
            and pl.pressure_hpa > 0
            and pl.geopotential_height_m is not None
        ),
        reverse=True,  # highest pressure (lowest level) first
    )
    if not known:
        return None

    sp = float(surface_pressure_hpa)

    # Below the lowest level: extend downward with the hypsometric equation.
    if sp >= known[0][0]:
        p0, z0 = known[0]
        t_c = next(
            (
                pl.temperature_c for pl in pressure_levels
                if pl.pressure_hpa == int(p0) and pl.temperature_c is not None
            ),
            None,
        )
        if t_c is None:
            return z0
        t_k = _virtual_temperature_k(
            t_c,
            next(
                (
                    pl.relative_humidity_pct for pl in pressure_levels
                    if pl.pressure_hpa == int(p0)
                ),
                None,
            ),
            p0,
        )
        return z0 - (_RD_DRY_AIR * t_k / _G) * math.log(sp / p0)

    # Above the top of the column — nothing sane to say about the surface.
    if sp <= known[-1][0]:
        return None

    for (p_lower, z_lower), (p_upper, z_upper) in zip(known, known[1:]):
        if p_upper <= sp <= p_lower:
            frac = math.log(p_lower / sp) / math.log(p_lower / p_upper)
            return z_lower + (z_upper - z_lower) * frac
    return None


def model_surface_height_m_grid(
    pressures_hpa,
    gh_m,
    surface_pressure_hpa,
    temperature_c=None,
    relative_humidity_pct=None,
):
    """Vectorised twin of :func:`model_surface_height_m` over a whole grid.

    ``gh_m`` (and ``temperature_c`` / ``relative_humidity_pct`` when given)
    are stacks ``(n_level, ...)`` in the order of ``pressures_hpa``;
    ``surface_pressure_hpa`` has the trailing shape. Returns the model's own
    orography in metres MSL with NaN where the scalar function returns None.

    Same rules point by point as the scalar (a parity test pins it): levels
    with no height are skipped, ``sp`` below the surface-most valid level is
    extended down hypsometrically with that level's virtual temperature (its
    height as is when it has no temperature), ``sp`` at or above the top valid
    level is none, otherwise log-linear in pressure between the bracketing
    valid levels.
    """
    import numpy as np

    p = np.asarray(pressures_hpa, dtype=np.float64)
    order = np.argsort(-p, kind="stable")  # highest pressure (lowest level) first
    p = p[order]
    gh = np.asarray(gh_m, dtype=np.float64)[order]
    sp = np.asarray(surface_pressure_hpa, dtype=np.float64)
    t = None if temperature_c is None else np.asarray(temperature_c, dtype=np.float64)[order]
    rh = (
        None if relative_humidity_pct is None
        else np.asarray(relative_humidity_pct, dtype=np.float64)[order]
    )
    shape = sp.shape
    out = np.full(shape, np.nan)
    sp_ok = np.isfinite(sp) & (sp > 0)

    # Surface-most and top-most valid level per point.
    p0 = np.full(shape, np.nan)
    z0 = np.full(shape, np.nan)
    t0 = np.full(shape, np.nan)
    rh0 = np.full(shape, np.nan)
    p_top = np.full(shape, np.nan)
    for k in range(p.size):
        if p[k] <= 0:
            continue
        valid = np.isfinite(gh[k])
        first = valid & np.isnan(p0)
        p0[first] = p[k]
        z0[first] = gh[k][first]
        if t is not None:
            t0[first] = t[k][first]
        if rh is not None:
            rh0[first] = rh[k][first]
        p_top[valid] = p[k]

    has = sp_ok & np.isfinite(p0)
    below = has & (sp >= p0)
    if below.any():
        with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
            tk = t0 + 273.15
            rh_c = np.clip(rh0, 0.0, 100.0)
            e_sat = 6.112 * np.exp(17.67 * t0 / (t0 + 243.5))
            e = rh_c / 100.0 * e_sat
            denom = 1.0 - (e / p0) * (1.0 - 0.622)
            tv = np.where(np.isfinite(rh0) & (denom > 0), tk / denom, tk)
            ext = z0 - (_RD_DRY_AIR * tv / _G) * np.log(sp / p0)
        out[below] = np.where(np.isfinite(t0[below]), ext[below], z0[below])

    inside = has & ~below & (sp > p_top)
    if inside.any():
        prev_p = np.full(shape, np.nan)
        prev_z = np.full(shape, np.nan)
        done = ~inside
        for k in range(p.size):
            if p[k] <= 0:
                continue
            valid = np.isfinite(gh[k])
            hit = valid & ~done & np.isfinite(prev_p) & (sp <= prev_p) & (sp >= p[k])
            if hit.any():
                with np.errstate(invalid="ignore", divide="ignore"):
                    frac = np.log(prev_p / sp) / np.log(prev_p / p[k])
                    val = prev_z + (gh[k] - prev_z) * frac
                out[hit] = val[hit]
                done |= hit
            prev_p = np.where(valid, p[k], prev_p)
            prev_z = np.where(valid, gh[k], prev_z)
    return out


def build_ecmwf_cloud_diagnostics(
    raw: dict[str, float],
    *,
    terrain_elevation_m: float | None = None,
) -> "NWPCloudDiagnostics | None":
    """Convert raw ECMWF surface values into NWPCloudDiagnostics.

    ECMWF reports heights in meters (like ICON-EU), cloud covers as
    0–1 fractions. In real a1 data "no cloud" is a bitmap-missing (NaN)
    cell, already None here. The documented 9999 m sentinel is still guarded
    defensively: ceiling / base / blh / deg0l drop anything ≥ 9999 m (a
    ceiling above FL330 is operationally no ceiling anyway); ``hcct`` drops
    only the literal 9999 because real towers above ~FL330 carry genuine
    heights ≥ 9999 m (#807).

    Unit conversions:
    - meters → feet (× 3.28084)
    - 0–1 fraction → 0–100 % (× 100)

    **Freezing-level datum (#487).** ECMWF ``deg0l`` is metres ABOVE GROUND,
    but ``NWPCloudDiagnostics.freezing_level_ft`` is an MSL field everywhere
    else it is written or read: the sounding's own 0 °C crossing is MSL and
    Open-Meteo's ``freezing_level_height`` is MSL. (No GFS decode fills this
    field — GFS's ``HGT:0C isotherm`` is in its ``.idx`` but not fetched; a
    possible follow-up.) ``terrain_elevation_m`` — the model's own orography
    at this point — is added to bring ``deg0l`` onto that datum.

    Without it the value is **dropped rather than passed through as AGL**.
    ``HourlyForecast.attach_nwp_diagnostics`` mirrors this field onto
    ``freezing_level_m``, which already holds Open-Meteo's MSL value; a
    correctly-referenced Open-Meteo number beats a wrongly-referenced ECMWF
    one, and the mirror is skipped when the field is None.

    **Convective-top datum (#807).** ``hcct`` is AGL too, but
    ``convective_top_ft`` is graded as MSL everywhere it is read (FL
    thresholds in ``_risk_from_conv_top``, the cross-check bands, the
    tops-below-cruise filter, the ``nwp_lcl_top`` LCL envelope) and GFS /
    ICON already deliver it MSL. It is normalized exactly like ``deg0l``:
    ``hcct + terrain``, dropped (not passed through) without terrain.

    ``ceil`` / ``cbh`` stay AGL and are NOT converted here. Ceiling and cloud
    base are conventionally AGL in aviation, so their datum is a separate
    question (the #441 finding #3 follow-up), not this one.

    A NEGATIVE ``deg0l`` is kept and converted: it means the 0 °C isotherm
    sits below the model's ground, which is a real cold-airmass forecast, and
    with terrain in hand it maps to a perfectly ordinary MSL height. Only
    ``deg0l`` gets that latitude — see ``_agl_m``.
    """
    from weatherbrief.models.analysis import (
        NWPCloudDiagnostics,
        NWPCloudLayerDiag,
    )

    if not raw:
        return None

    def _agl_m(
        key: str,
        *,
        allow_below_ground: bool = False,
        exact_sentinel_only: bool = False,
    ) -> float | None:
        """Validated metres-AGL for one field, or None.

        Drops the 9999 m no-value sentinel: by default anything at or above
        it; with ``exact_sentinel_only`` (``hcct``) only the literal value,
        so a genuine tower top ≥ 9999 m AGL survives. ``allow_below_ground`` decides
        whether NEGATIVE values survive, and the two answers genuinely
        differ by field — which is why this floor lives here rather than
        being re-checked at each call site:

        - ``ceil`` / ``cbh`` / ``hcct``: a cloud below ground is
          meaningless, so a negative is a decode artifact → dropped.
        - ``deg0l``: a freezing level below ground is a REAL forecast — the
          0 °C isotherm extrapolated beneath the model surface when the
          whole near-surface column is sub-freezing. Dropping it would
          discard model-native data in exactly the cold-airmass case where
          the freezing level matters most for icing. The repo's own
          real-GRIB sanity bounds record this asymmetry: ``freezing_level_m``
          is bounded ``(-500, 6000)`` where every sibling height is
          ``(0, 25000)`` (``tests/test_ecmwf_sample.py``).

        NaN never reaches here — ``_interpolate_per_point`` maps it to None.
        """
        val = raw.get(key)
        if val is None:
            return None
        if exact_sentinel_only:
            if abs(val - _ECMWF_NO_CLOUD_SENTINEL_M) <= _ECMWF_SENTINEL_EXACT_TOL_M:
                return None
        elif val >= _ECMWF_NO_CLOUD_SENTINEL_M:
            return None
        if val < 0 and not allow_below_ground:
            return None
        return val

    def _m_to_ft(key: str) -> float | None:
        val = _agl_m(key)
        return None if val is None else round(val * _M_TO_FT)

    def _frac_to_pct(key: str) -> float | None:
        val = raw.get(key)
        if val is None:
            return None
        return round(val * 100.0, 1)

    ceiling_ft = _m_to_ft("ceiling_m")
    cloud_base_ft = _m_to_ft("cloud_base_height_m")
    # hcct is AGL; convective_top_ft is MSL for every consumer and every other
    # model. Normalized like deg0l, dropped without terrain (#807).
    conv_top_agl_m = _agl_m("convective_cloud_top_m", exact_sentinel_only=True)
    convective_top_ft: float | None = None
    if conv_top_agl_m is not None and terrain_elevation_m is not None:
        convective_top_ft = round((conv_top_agl_m + terrain_elevation_m) * _M_TO_FT)
    # deg0l is AGL; only usable once referenced to MSL. See the datum note
    # in the docstring for why an unconvertible value is dropped, not passed
    # through. (#487)
    freezing_level_agl_m = _agl_m("freezing_level_m", allow_below_ground=True)
    freezing_level_ft: float | None = None
    if freezing_level_agl_m is not None and terrain_elevation_m is not None:
        freezing_level_ft = round(
            (freezing_level_agl_m + terrain_elevation_m) * _M_TO_FT
        )
    # blh is AGL like deg0l, and normalized to MSL for the same reason (#540):
    # the consumer compares it against `DerivedLevel.altitude_ft`, which is MSL.
    # A boundary layer of negative depth is not a forecast — unlike a
    # below-ground freezing level — so the default no-negatives rule applies.
    bl_agl_m = _agl_m("boundary_layer_height_m")
    boundary_layer_top_ft: float | None = None
    if bl_agl_m is not None and terrain_elevation_m is not None:
        boundary_layer_top_ft = round((bl_agl_m + terrain_elevation_m) * _M_TO_FT)
    low_cover = _frac_to_pct("low_cover_frac")
    mid_cover = _frac_to_pct("mid_cover_frac")
    high_cover = _frac_to_pct("high_cover_frac")
    total_cover = _frac_to_pct("total_cover_frac")
    # Native stability indices (instantaneous — surfaced directly). Convective
    # precip (cp) is accumulated since init, so its per-hour rate is computed by
    # step-difference in the ECMWF merge loop, not here. (#283 Phase 2)
    # kx arrives in Kelvin → normalized to °C (Total Totals is offset-immune).
    k_index = _k_index_to_c(raw, "k_index_c")
    total_totals = _opt_float(raw, "total_totals_c")
    ml_cape = _opt_float(raw, "ml_cape_jkg")
    # ECMWF mlcin100 is a positive magnitude with 9999 as the missing
    # sentinel (usually already NaN-masked by cfgrib) → internal negative. (#441)
    ml_cin = _normalize_model_cin(raw, "ml_cin_jkg", drop_at_or_above=9998.0)

    has_any = (
        ceiling_ft is not None
        or cloud_base_ft is not None
        or convective_top_ft is not None
        or freezing_level_ft is not None
        or low_cover is not None
        or mid_cover is not None
        or high_cover is not None
        or total_cover is not None
        or k_index is not None
        or total_totals is not None
        or ml_cape is not None
        or ml_cin is not None
        or boundary_layer_top_ft is not None
    )
    if not has_any:
        return None

    return NWPCloudDiagnostics(
        low=NWPCloudLayerDiag(cover_pct=low_cover, base_ft=cloud_base_ft),
        mid=NWPCloudLayerDiag(cover_pct=mid_cover),
        high=NWPCloudLayerDiag(cover_pct=high_cover),
        total_cover_pct=total_cover,
        ceiling_ft=ceiling_ft,
        convective_top_ft=convective_top_ft,
        freezing_level_ft=freezing_level_ft,
        k_index=k_index,
        total_totals=total_totals,
        ml_cape_jkg=ml_cape,
        ml_cin_jkg=ml_cin,
        boundary_layer_top_ft=boundary_layer_top_ft,
    )


def build_ecmwf_surface_snapshot(raw: dict[str, float]) -> dict[str, float | None]:
    """Map ECMWF a1 raw fields into the standalone-snapshot schema.

    Input ``raw`` is the per-point dict returned by
    :func:`decode_ecmwf_surface_per_point` (cfgrib short-name → raw value
    in native ECMWF units). Output keys match the snapshot dict columns
    consumed by ``_store_snapshots`` in ``standalone_verification``.

    Unit conversions:
    - K → °C (temperature, dewpoint)
    - m/s u/v → kt speed + meteorological "from" direction
    - m/s gust → kt
    - m water-equivalent → mm water (precip) and cm snow (snowfall: mm
      water × ``SNOW_CM_PER_MM_WATER`` = 0.7, Open-Meteo's ``snowfall``
      convention, so one ``HourlyForecast.snowfall_cm`` series does not mix a
      10:1 ECMWF ratio with Open-Meteo's ~7:1 across the GRIB window — #807)
    - 0–1 cloud fraction → 0–100 %

    ``total_precip_m`` and ``snowfall_m_we`` arrive accumulated since model
    init in ECMWF a1 — callers that need step-of-hour values must compute
    a step-difference upstream.
    """
    import math

    out: dict[str, float | None] = {
        "temperature_2m_c": None,
        "dewpoint_2m_c": None,
        "visibility_m": None,
        "wind_speed_10m_kt": None,
        "wind_direction_10m_deg": None,
        "wind_gusts_10m_kt": None,
        "precipitation_mm": None,
        "snowfall_cm": None,
        "cape_jkg": None,
        "cloud_cover_pct": None,
        "cloud_cover_low_pct": None,
        "cloud_cover_mid_pct": None,
        "cloud_cover_high_pct": None,
        "surface_pressure_hpa": None,
        "pressure_msl_hpa": None,
        "relative_humidity_2m_pct": None,
        "convective_inhibition_jkg": None,
        "nwp_ceiling_ft": None,
        "cloud_base_ft": None,
        "nwp_k_index": None,
        "nwp_total_totals": None,
    }

    if not raw:
        return out

    t_k = raw.get("temperature_2m_k")
    if t_k is not None:
        out["temperature_2m_c"] = t_k - 273.15

    d_k = raw.get("dewpoint_2m_k")
    if d_k is not None:
        out["dewpoint_2m_c"] = d_k - 273.15

    vis = raw.get("visibility_m")
    if vis is not None:
        out["visibility_m"] = vis

    u = raw.get("u_wind_10m_ms")
    v = raw.get("v_wind_10m_ms")
    if u is not None and v is not None:
        speed_ms = math.sqrt(u * u + v * v)
        out["wind_speed_10m_kt"] = speed_ms * _KT_PER_MS
        if speed_ms > 0.01:
            out["wind_direction_10m_deg"] = (math.atan2(-u, -v) * 180.0 / math.pi) % 360.0
        else:
            out["wind_direction_10m_deg"] = 0.0

    fg = raw.get("wind_gust_10m_ms")
    if fg is not None:
        out["wind_gusts_10m_kt"] = fg * _KT_PER_MS

    tp = raw.get("total_precip_m")
    if tp is not None:
        out["precipitation_mm"] = tp * 1000.0

    sf = raw.get("snowfall_m_we")
    if sf is not None:
        from weatherbrief.units import SNOW_CM_PER_MM_WATER

        out["snowfall_cm"] = sf * 1000.0 * SNOW_CM_PER_MM_WATER

    cape = raw.get("mucape_jkg")
    if cape is not None:
        out["cape_jkg"] = cape

    tcc = raw.get("total_cover_frac")
    if tcc is not None:
        out["cloud_cover_pct"] = tcc * 100.0

    lcc = raw.get("low_cover_frac")
    if lcc is not None:
        out["cloud_cover_low_pct"] = lcc * 100.0

    mcc = raw.get("mid_cover_frac")
    if mcc is not None:
        out["cloud_cover_mid_pct"] = mcc * 100.0

    hcc = raw.get("high_cover_frac")
    if hcc is not None:
        out["cloud_cover_high_pct"] = hcc * 100.0

    sp = raw.get("surface_pressure_pa")
    if sp is not None:
        out["surface_pressure_hpa"] = sp / 100.0

    # GRIB-primary surface fields (#912), which Open-Meteo used to supply.
    msl = raw.get("msl_pa")
    if msl is not None:
        out["pressure_msl_hpa"] = msl / 100.0
    if t_k is not None and d_k is not None:
        out["relative_humidity_2m_pct"] = relative_humidity_from_dewpoint_pct(
            t_k - 273.15, d_k - 273.15,
        )
    # Same mixed-layer CIN the diagnostics carry, in the app's negative
    # convention (``_normalize_model_cin``).
    out["convective_inhibition_jkg"] = _normalize_model_cin(
        raw, "ml_cin_jkg", drop_at_or_above=9998.0,
    )

    ceil_m = raw.get("ceiling_m")
    if ceil_m is not None and 0 <= ceil_m < _ECMWF_NO_CLOUD_SENTINEL_M:
        out["nwp_ceiling_ft"] = ceil_m * _M_TO_FT

    cbh_m = raw.get("cloud_base_height_m")
    if cbh_m is not None and 0 <= cbh_m < _ECMWF_NO_CLOUD_SENTINEL_M:
        out["cloud_base_ft"] = cbh_m * _M_TO_FT

    # Native convective indices for the character advisory (#294). Derived from
    # the same decoded kx/totalx as the cloud-diag K/TT (#283): kx is delivered
    # in Kelvin, so normalize to °C via _k_index_to_c — feeding it raw would make
    # the K≥40 character nudge fire unconditionally. Total Totals is offset-immune.
    kx = _k_index_to_c(raw, "k_index_c")
    if kx is not None:
        out["nwp_k_index"] = kx
    totalx = raw.get("total_totals_c")
    if totalx is not None:
        out["nwp_total_totals"] = totalx

    return out
