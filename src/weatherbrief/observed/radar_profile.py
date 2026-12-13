"""Observed reflectivity by altitude along a route, from radar volumes (#1093).

For each route column (1 NM apart, the cross-section's own along-track
distance) and each nearby radar's sweeps, find the bin the beam crosses above
that column, and paint its value over the altitude rows the beam covers.

Geometry is the standard 4/3-earth beam model: for a beam at elevation
``θ`` reaching ground distance ``s`` (``γ = s / kₑa``)::

    h = kₑa · (cos θ / cos(θ + γ) − 1)        beam centre above the antenna
    r = (kₑa + h) · sin γ / cos θ             slant range (the bin)

The beam is ``beamwidth`` wide (1° unless the file says otherwise), so each
sample covers ``h ± r·tan(bw/2)``. Far from a radar that is thousands of feet
(5,700 ft deep at 100 km), so a top read from it can sit up to half a beam
above the real one: the coarse side, never the optimistic one.

Rules (meteorology-decisions §100):

* **Three states per cell.** A dBZ value, *clear* (a beam looked and found
  nothing: ODIM ``undetect``), or *not seen* (no beam covers it: below the
  lowest tilt, above the highest, between tilts, cone of silence, out of
  range, or ``nodata``). Not seen is never drawn as clear.
* **Nearest radar wins** a cell it sees; a farther radar fills only what the
  nearer ones do not (the nearer beam is narrower). Within one radar
  overlapping tilts take the max.
* **Echo top is not a cloud top.** The 18 dBZ echo top and 45 dBZ core top
  are display lines only; nothing reads them for an overfly or clearance.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

import numpy as np

from weatherbrief.models.observed import (
    RADAR_CLEAR,
    RADAR_NOT_SEEN,
    ObservedAttribution,
    ObservedRadarProfile,
    ObservedRadarSite,
)

from .grid import EARTH_RADIUS_KM
from .volumes import Sweep

FT_PER_M = 3.280839895
#: Effective earth radius for standard refraction (4/3 earth), metres.
KE_A_M = 4.0 / 3.0 * EARTH_RADIUS_KM * 1000.0
ALT_STEP_FT = 500
ALT_TOP_FT = 40000
COLUMN_SPACING_NM = 1.0
#: Beyond this a beam is too wide to say anything useful about one column.
MAX_SAMPLE_RANGE_KM = 200.0
ECHO_TOP_DBZ = 18.0
CORE_DBZ = 45.0
DBZ_MIN, DBZ_MAX = -32, 95

ATTRIBUTION = ObservedAttribution(
    producer="EUMETNET Open Radar Data (national weather services)",
    license="CC BY 4.0; Météo-France radars under the Etalab Licence Ouverte",
    url="https://www.eumetnet.eu/activities/observations-programme/current-activities/opera/",
    text="Radar volumes: EUMETNET Open Radar Data, CC BY 4.0 (Météo-France: Licence Ouverte)",
)


@dataclass
class RouteColumns:
    lats: np.ndarray
    lons: np.ndarray
    distances_nm: np.ndarray


def beam_geometry(ground_km, elevation_deg: float):
    """Beam centre height above the antenna (m) and slant range (m) at a
    ground distance, 4/3-earth refraction."""
    s = np.asarray(ground_km, dtype=float) * 1000.0
    theta = math.radians(elevation_deg)
    gamma = s / KE_A_M
    h = KE_A_M * (math.cos(theta) / np.cos(theta + gamma) - 1.0)
    r = (KE_A_M + h) * np.sin(gamma) / math.cos(theta)
    return h, r


def _bearing_deg(lat0: float, lon0: float, lats, lons) -> np.ndarray:
    phi1 = math.radians(lat0)
    phi2 = np.radians(lats)
    dlon = np.radians(np.asarray(lons) - lon0)
    y = np.sin(dlon) * np.cos(phi2)
    x = math.cos(phi1) * np.sin(phi2) - math.sin(phi1) * np.cos(phi2) * np.cos(dlon)
    return np.degrees(np.arctan2(y, x)) % 360.0


def sample_radar(
    sweeps: list[Sweep], columns: RouteColumns, ground_km: np.ndarray, *,
    alt_step_ft: int = ALT_STEP_FT, alt_top_ft: int = ALT_TOP_FT,
) -> tuple[np.ndarray, np.ndarray]:
    """One radar's codes on the (column, row) grid and, per column, the
    oldest scan time (epoch s, NaN where the radar saw nothing there)."""
    ncols = columns.lats.size
    nrows = alt_top_ft // alt_step_ft
    codes = np.full((ncols, nrows), RADAR_NOT_SEEN, dtype=np.int16)
    oldest = np.full(ncols, np.nan)
    if not sweeps:
        return codes, oldest
    first = sweeps[0]
    az = _bearing_deg(first.lat, first.lon, columns.lats, columns.lons)
    row_lo = np.arange(nrows) * alt_step_ft
    row_hi = row_lo + alt_step_ft
    in_range = ground_km <= MAX_SAMPLE_RANGE_KM

    for sweep in sweeps:
        h, r = beam_geometry(ground_km, sweep.elevation_deg)
        bins = np.floor((r - sweep.rstart_m) / sweep.rscale_m).astype(np.int64)
        ray_width = 360.0 / sweep.nrays
        rays = (np.floor(((az - sweep.az_offset_deg) % 360.0) / ray_width).astype(np.int64)) % sweep.nrays
        valid = in_range & (bins >= 0) & (bins < sweep.nbins)
        if not valid.any():
            continue
        b = np.clip(bins, 0, sweep.nbins - 1)
        nodata = sweep.nodata[rays, b]
        undetect = sweep.undetect[rays, b]
        dbz = sweep.dbz[rays, b]
        seen = valid & ~nodata & (undetect | np.isfinite(dbz))
        if not seen.any():
            continue
        code = np.where(
            undetect, RADAR_CLEAR,
            np.clip(np.rint(np.nan_to_num(dbz, nan=DBZ_MIN)), DBZ_MIN, DBZ_MAX),
        ).astype(np.int16)

        centre_ft = (sweep.height_m + h) * FT_PER_M
        half_ft = r * math.tan(math.radians(sweep.beamwidth_deg / 2.0)) * FT_PER_M
        lo = centre_ft - half_ft
        hi = centre_ft + half_ft
        # A row is covered when the beam's vertical extent overlaps it.
        cover = (lo[:, None] < row_hi[None, :]) & (hi[:, None] > row_lo[None, :]) & seen[:, None]
        codes = np.where(cover, np.maximum(codes, code[:, None]), codes)
        stamp = sweep.scan_time.timestamp()
        hit = cover.any(axis=1)
        oldest = np.where(hit, np.fmin(oldest, stamp), oldest)
    return codes, oldest


def _rle(column: np.ndarray) -> list[list[int]]:
    runs: list[list[int]] = []
    for value in column.tolist():
        if runs and runs[-1][0] == value:
            runs[-1][1] += 1
        else:
            runs.append([int(value), 1])
    return runs


def _tops(grid: np.ndarray, threshold: float, alt_step_ft: int) -> tuple[list[int | None], list[bool]]:
    tops: list[int | None] = []
    capped: list[bool] = []
    nrows = grid.shape[1]
    for column in grid:
        rows = np.nonzero(column >= threshold)[0]
        if rows.size == 0:
            tops.append(None)
            capped.append(False)
            continue
        top = int(rows[-1])
        tops.append((top + 1) * alt_step_ft)
        capped.append(top + 1 >= nrows or int(column[top + 1]) == RADAR_NOT_SEEN)
    return tops, capped


def build_profile(
    columns: RouteColumns,
    radars: list[tuple[object, list[Sweep]]],
    now: datetime,
    *,
    alt_step_ft: int = ALT_STEP_FT,
    alt_top_ft: int = ALT_TOP_FT,
) -> ObservedRadarProfile | None:
    """Merge every radar's sweeps into one profile. ``radars`` pairs a site
    (anything with ``node``/``name``/``lat``/``lon``) with its sweeps.
    None when no radar had a usable sweep."""
    from .grid import haversine_km

    ncols = columns.lats.size
    nrows = alt_top_ft // alt_step_ft
    grid = np.full((ncols, nrows), RADAR_NOT_SEEN, dtype=np.int16)
    best = np.full((ncols, nrows), np.inf)
    winner = np.full((ncols, nrows), -1, dtype=np.int32)
    per_radar_oldest: list[np.ndarray] = []
    sites_out: list[ObservedRadarSite] = []

    for site, sweeps in radars:
        if not sweeps:
            continue
        lat, lon = sweeps[0].lat, sweeps[0].lon
        ground = np.asarray(haversine_km(lat, lon, columns.lats, columns.lons), dtype=float)
        codes, oldest = sample_radar(sweeps, columns, ground, alt_step_ft=alt_step_ft, alt_top_ft=alt_top_ft)
        index = len(sites_out)
        seen = codes > RADAR_NOT_SEEN
        better = seen & (ground[:, None] < best)
        grid = np.where(better, codes, grid)
        best = np.where(better, ground[:, None], best)
        winner = np.where(better, index, winner)
        per_radar_oldest.append(oldest)
        times = [s.scan_time for s in sweeps]
        sites_out.append(ObservedRadarSite(
            id=getattr(site, "node", sweeps[0].node),
            name=getattr(site, "name", "") or "",
            lat=lat,
            lon=lon,
            height_m=sweeps[0].height_m,
            newest_scan_time=max(times),
            oldest_scan_time=min(times),
            sweeps=len(sweeps),
            max_elevation_deg=max(s.elevation_deg for s in sweeps),
        ))

    if not sites_out:
        return None

    used = [s for s in sites_out if s.newest_scan_time]
    newest = max(s.newest_scan_time for s in used)
    column_age: list[float | None] = []
    oldest_overall: float | None = None
    now_s = now.timestamp()
    for c in range(ncols):
        winners = set(int(w) for w in winner[c] if w >= 0)
        stamps = [per_radar_oldest[w][c] for w in winners if np.isfinite(per_radar_oldest[w][c])]
        if not stamps:
            column_age.append(None)
            continue
        stamp = min(stamps)
        oldest_overall = stamp if oldest_overall is None else min(oldest_overall, stamp)
        column_age.append(round((now_s - stamp) / 60.0, 1))

    echo_top, echo_capped = _tops(grid, ECHO_TOP_DBZ, alt_step_ft)
    core_top, core_capped = _tops(grid, CORE_DBZ, alt_step_ft)
    seen_cols = (grid > RADAR_NOT_SEEN).any(axis=1)

    return ObservedRadarProfile(
        valid_time=newest,
        oldest_scan_time=(
            datetime.fromtimestamp(oldest_overall, tz=newest.tzinfo) if oldest_overall is not None else None
        ),
        age_minutes=round((now - newest).total_seconds() / 60.0, 1),
        alt_step_ft=alt_step_ft,
        alt_top_ft=alt_top_ft,
        distances_nm=[round(float(d), 2) for d in columns.distances_nm],
        columns=[_rle(col) for col in grid],
        echo_top_dbz=ECHO_TOP_DBZ,
        core_dbz=CORE_DBZ,
        echo_top_ft=echo_top,
        echo_top_capped=echo_capped,
        core_top_ft=core_top,
        core_top_capped=core_capped,
        column_age_minutes=column_age,
        seen_fraction=round(float(seen_cols.mean()) if ncols else 0.0, 3),
        radars=sites_out,
        attribution=ATTRIBUTION,
    )


def route_columns(route, spacing_nm: float = COLUMN_SPACING_NM) -> RouteColumns:
    from weatherbrief.fetch.route_points import interpolate_route

    points = interpolate_route(route, spacing_nm)
    return RouteColumns(
        lats=np.array([p.lat for p in points], dtype=float),
        lons=np.array([p.lon for p in points], dtype=float),
        distances_nm=np.array([p.distance_from_origin_nm for p in points], dtype=float),
    )


def build_route_profile(route, now: datetime, store=None, sites=None) -> tuple[ObservedRadarProfile | None, str | None]:
    """The profile for a route from the volumes on disk, or why there is none.
    No network."""
    from .radar_sites import select_radars
    from .volumes import VolumeStore, skipped_radars

    columns = route_columns(route)
    if columns.lats.size == 0:
        return None, "route has no points"
    chosen = select_radars(columns.lats, columns.lons, sites)
    if not chosen:
        return None, "no open radar within 150 km of the route"
    store = store or VolumeStore()
    skip = skipped_radars()
    radars = [(site, store.sweeps_for(site.node, now)) for site, _ in chosen if site.node not in skip]
    profile = build_profile(columns, radars, now)
    if profile is None:
        return None, "no recent radar volumes on disk"
    return profile, None
