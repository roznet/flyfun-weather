"""Corridor sampler — one primitive, two call sites.

:func:`sample` takes a decoded frame window and a list of stations and returns,
for each station, one entry per requested radius.  The briefing passes a route
bbox and the ~200 stations along it; the pan-European follow-up passes a Europe
window and 620 airports.  Same function, same guarantees.

Three rules the implementation exists to enforce:

**Never per-station file access, never a full-grid read.**  The reader has
already pulled one window off disk.  Everything here is numpy on that window,
per-station sub-boxes sliced out of memory.  The per-airport research scripts
that re-opened the granule for each waypoint extrapolated to ~100–160 s for a
route; this path measures ~42 ms for radar and ~90–130 ms for CTTH.

**Parallax before corridor membership.**  For a frame carrying the satellite's
``delta_latitude``/``delta_longitude`` fields, a detected pixel belongs to the
station whose disc contains its *corrected* ground position, not the position
the image assigns it.  Measured displacement is 52 km median against a 37 km
corridor, so this is the difference between sampling the right place and
sampling a different one.  Clear-sky and no-coverage pixels carry no
displacement and use their nominal position.

**Absence stays three-state.**  Every count is reported: pixels the sensor
never looked at (including any part of the disc that fell outside the window
that was read, or off the product entirely) land in ``nodata_px``; pixels it
looked at and found empty land in ``undetect_px``.  Statistics are computed
over detections only, so an empty radar disc reports "no echo", never a rain
rate of zero averaged out of nothing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

from weatherbrief.models.observed import (
    CLOUD_TOP_FINE_FL_STEP,
    CLOUD_TOP_FL_BINS,
    ObservedAnnulus,
    ObservedFlashAnnulus,
    ObservedTopsAnnulus,
)

from .ctth import metres_to_fl
from .frames import FlashFrame, GridFrame
from .grid import EARTH_RADIUS_KM, GridWindow, haversine_km, km_to_nm, nm_to_km

logger = logging.getLogger(__name__)

# Radii sampled for every station.  All three ship in the payload together so
# the client's corridor selector is a pick, not a re-fetch.
DEFAULT_RADII_NM: tuple[float, ...] = (5.0, 10.0, 20.0)

# Half-width of the "on track" band (#1145): what the aircraft flew through,
# as against the discs, which say what was near.  3 NM: the issue asked for
# 2-3 NM; the wider end so a shower the aircraft clipped is not called
# "near" because the route line and the flown line were a mile apart.
TRACK_BAND_NM = 3.0


@dataclass(frozen=True)
class SampleStation:
    """A point to sample around.  ``id`` is whatever the caller keys on."""

    id: str
    lat: float
    lon: float


def _subbox_indices(frame: GridFrame, station: SampleStation, reach_km: float):
    """Unclipped (row, col) index mesh covering ``reach_km`` around a station.

    Deliberately *unclipped*: indices outside the grid or outside the loaded
    window still take part, because a disc that runs off the edge of what was
    read has genuinely not been looked at and must be counted as ``nodata``
    rather than quietly shrinking the denominator.
    """
    grid = frame.grid
    col_c, row_c = grid.lonlat_to_colrow(station.lon, station.lat)
    if not (np.isfinite(col_c) and np.isfinite(row_c)):
        return None
    reach_m = reach_km * 1000.0
    half_cols = int(np.ceil(reach_m / abs(grid.dx))) + 1
    half_rows = int(np.ceil(reach_m / abs(grid.dy))) + 1
    rows = np.arange(int(np.floor(row_c)) - half_rows, int(np.ceil(row_c)) + half_rows + 1)
    cols = np.arange(int(np.floor(col_c)) - half_cols, int(np.ceil(col_c)) + half_cols + 1)
    return np.meshgrid(cols, rows)


def _gather(array: np.ndarray, local_rows: np.ndarray, local_cols: np.ndarray, inside: np.ndarray):
    """Index ``array`` where ``inside``, returning a safe value elsewhere."""
    safe_rows = np.clip(local_rows, 0, array.shape[0] - 1)
    safe_cols = np.clip(local_cols, 0, array.shape[1] - 1)
    picked = array[safe_rows, safe_cols]
    return picked, inside


def _checked_window(frame: GridFrame, window: GridWindow | None) -> GridWindow:
    """``window`` (default the frame's own), refused unless it is the frame's.

    Compare the full extent, not just the origin: a window with the right
    corner but the wrong size would offset nothing yet describe a different
    block, which is exactly the "silently sampling the wrong pixels" case
    this check exists to prevent."""
    window = window or frame.window
    if (window.row0, window.row1, window.col0, window.col1) != (
        frame.window.row0,
        frame.window.row1,
        frame.window.col0,
        frame.window.col1,
    ):
        raise ValueError(
            f"window {window} does not match the frame's own window {frame.window}"
        )
    return window


def sample(
    frame: GridFrame,
    window: GridWindow | None,
    stations: list[SampleStation],
    radii_nm: tuple[float, ...] | list[float] = DEFAULT_RADII_NM,
) -> dict[str, list[ObservedAnnulus]]:
    """Sample ``frame`` in concentric discs around every station.

    Each returned entry is the *disc* of that radius, not a ring: "within
    10 NM" is the question a pilot asks, and cumulative discs answer it
    without the client having to add rings back together.

    ``window`` defaults to the window the frame was read with.  Pass it
    explicitly when the caller computed the window separately (both call sites
    do) — it is validated against the frame so a mismatched pair fails here
    rather than silently sampling the wrong pixels.

    When the frame carries CTTH's parallax and ``quality_method`` fields the
    entries are :class:`ObservedTopsAnnulus`, with the FL and method
    histograms filled in.
    """
    window = _checked_window(frame, window)

    is_tops = "quality_method" in frame.aux
    has_parallax = "delta_latitude" in frame.aux and "delta_longitude" in frame.aux
    radii = sorted(float(r) for r in radii_nm)
    max_reach_km = nm_to_km(max(radii)) if radii else 0.0
    if has_parallax and stations:
        from .ctth import parallax_pad_km

        # Scaled to the most obliquely-viewed station: displacement grows with
        # the satellite zenith angle, which depends on distance from the
        # sub-satellite point in latitude *and* longitude, so a fixed pad that
        # works over France loses high cloud over Norway — and a latitude-only
        # pad loses it over Poland and the Baltics too.
        max_reach_km += parallax_pad_km(
            [s.lat for s in stations], [s.lon for s in stations]
        )

    grid = frame.grid
    results: dict[str, list[ObservedAnnulus]] = {}

    for station in stations:
        mesh = _subbox_indices(frame, station, max_reach_km)
        if mesh is None:
            results[station.id] = _empty_annuli(radii, is_tops)
            continue
        cc, rr = mesh

        lon, lat = grid.colrow_to_lonlat(cc, rr)
        lon = np.asarray(lon, dtype=float)
        lat = np.asarray(lat, dtype=float)
        finite = np.isfinite(lon) & np.isfinite(lat)

        on_grid = (rr >= 0) & (rr < grid.ny) & (cc >= 0) & (cc < grid.nx)
        in_window = (
            (rr >= frame.window.row0)
            & (rr < frame.window.row1)
            & (cc >= frame.window.col0)
            & (cc < frame.window.col1)
        )
        readable = on_grid & in_window & finite

        local_rows = rr - frame.window.row0
        local_cols = cc - frame.window.col0
        detected_px, _ = _gather(frame.detected, local_rows, local_cols, readable)
        detected_px = detected_px & readable
        undetect_px, _ = _gather(frame.undetect, local_rows, local_cols, readable)
        undetect_px = undetect_px & readable
        values, _ = _gather(np.asarray(frame.values), local_rows, local_cols, readable)

        dist_nominal = haversine_km(station.lat, station.lon, lat, lon)
        dist_nominal = np.where(finite, dist_nominal, np.inf)

        if has_parallax:
            dlat, _ = _gather(frame.aux["delta_latitude"], local_rows, local_cols, readable)
            dlon, _ = _gather(frame.aux["delta_longitude"], local_rows, local_cols, readable)
            corrected = haversine_km(
                station.lat, station.lon, lat + dlat, lon + dlon
            )
            dist_detected = np.where(finite, corrected, np.inf)
        else:
            dist_detected = dist_nominal

        # A detected pixel is placed by its corrected ground position; every
        # other pixel has no cloud to displace, so it keeps its own.
        distance = np.where(detected_px, dist_detected, dist_nominal)

        quality = None
        temperature = cloudiness = aviation = None
        if is_tops:
            quality, _ = _gather(frame.aux["quality_method"], local_rows, local_cols, readable)
            # Optional so a fixture or an older cached frame without them still
            # samples; the fields simply come back None.
            for name, target in (
                ("cloud_top_temperature", "temperature"),
                ("effective_cloudiness", "cloudiness"),
                ("cloud_top_aviation_height", "aviation"),
            ):
                if name in frame.aux:
                    gathered, _ = _gather(frame.aux[name], local_rows, local_cols, readable)
                    if target == "temperature":
                        temperature = gathered
                    elif target == "cloudiness":
                        cloudiness = gathered
                    else:
                        aviation = gathered
            # A pixel can carry a method code and still have no usable height
            # (or no usable parallax), in which case it is `nodata` and must
            # not appear in the histogram — the counts would then exceed
            # `detected_px` and stop adding up.  Clear-sky (code 0) is kept:
            # it is `undetect`, a real observation, and the histogram is where
            # "62% of this disc had no cloud" is legible.
            quality = np.where(detected_px | undetect_px, quality, -1)

        annuli: list[ObservedAnnulus] = []
        for radius_nm in radii:
            radius_km = nm_to_km(radius_nm)
            in_disc = distance <= radius_km
            # Part of the disc that was never looked at: off the product, or
            # outside the window that was read.
            unavailable = int(((dist_nominal <= radius_km) & ~readable).sum())
            counted = in_disc & readable

            n_detected = int((counted & detected_px).sum())
            n_undetect = int((counted & undetect_px).sum())
            n_nodata = int((counted & ~detected_px & ~undetect_px).sum()) + unavailable
            total = n_detected + n_undetect + n_nodata

            sample_values = values[counted & detected_px]
            sample_values = sample_values[np.isfinite(sample_values)]
            stats = _stats(sample_values)

            common = dict(
                radius_nm=radius_nm,
                total_px=total,
                valid_px=n_detected + n_undetect,
                nodata_px=n_nodata,
                undetect_px=n_undetect,
                detected_px=n_detected,
                **stats,
            )
            if is_tops:
                cloudy = counted & detected_px
                # Everything below is reported over DETECTED pixels only: an
                # opacity or a temperature averaged across clear-sky pixels
                # would describe a cloud that is not there.
                annuli.append(
                    ObservedTopsAnnulus(
                        **common,
                        fl_bins=_fl_histogram(sample_values),
                        fl_fine=_fl_fine_histogram(sample_values),
                        quality_method=_quality_histogram(quality, counted),
                        highest_fl=(
                            float(metres_to_fl(sample_values.max()))
                            if sample_values.size
                            else None
                        ),
                        **_tops_extras(
                            cloudy, values, temperature, cloudiness, aviation
                        ),
                    )
                )
            else:
                annuli.append(ObservedAnnulus(
                    **common, **_peak_position(station, values, counted & detected_px, lat, lon),
                ))
        results[station.id] = annuli

    return results


def _local_km(lat0: float, lon0: float, lats, lons):
    """Equirectangular (x east, y north) km around (lat0, lon0): exact
    enough within the ~10 NM a track-band piece spans."""
    k = np.pi / 180.0 * EARTH_RADIUS_KM
    x = (np.asarray(lons, dtype=float) - lon0) * k * np.cos(np.radians(lat0))
    y = (np.asarray(lats, dtype=float) - lat0) * k
    return x, y


def _segment_distance_km(px, py, ax: float, ay: float, bx: float, by: float):
    """Distance from points (px, py) to the segment a-b, all in local km."""
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 <= 0.0:
        return np.hypot(px - ax, py - ay)
    t = np.clip(((px - ax) * dx + (py - ay) * dy) / length2, 0.0, 1.0)
    return np.hypot(px - (ax + t * dx), py - (ay + t * dy))


def sample_track_band(
    frame: GridFrame,
    window: GridWindow | None,
    stations: list[SampleStation],
    band_nm: float = TRACK_BAND_NM,
) -> dict[str, ObservedAnnulus]:
    """The pixels within ``band_nm`` of the route line, one piece per station
    (#1145): from halfway to the previous station to halfway to the next.

    The discs of :func:`sample` answer "what was near this point" (10 NM is
    the storm alert band); this answers "what was on the track", which a
    debrief needs before it says the aircraft flew through a shower.  The
    pieces run along the chords to the halfway points, so a stretch between
    two stations is never left out, which a small disc around each station
    would do.  On a bend the chord cuts the corner by a sliver (the band
    still overlaps the neighbour's piece there); exact on straight legs.

    ``stations`` must be in route order.  Radar only: a frame with parallax
    fields (CTTH) is refused, its pixels are not where the image puts them.
    The entry is an :class:`ObservedAnnulus` whose ``radius_nm`` is the
    band's half-width; counts, coverage and the peak position (from the
    station) mean what they mean on a disc.
    """
    window = _checked_window(frame, window)
    if "delta_latitude" in frame.aux or "quality_method" in frame.aux:
        raise ValueError("sample_track_band is for ground-projected radar frames only")

    grid = frame.grid
    band_km = nm_to_km(band_nm)
    results: dict[str, ObservedAnnulus] = {}
    for i, station in enumerate(stations):
        # The piece of route this station stands for, in local km.
        ends = []
        for j in (i - 1, i + 1):
            if 0 <= j < len(stations):
                other = stations[j]
                ox, oy = _local_km(station.lat, station.lon, other.lat, other.lon)
                ends.append((float(ox) / 2.0, float(oy) / 2.0))
        reach_km = band_km + max((float(np.hypot(x, y)) for x, y in ends), default=0.0)
        mesh = _subbox_indices(frame, station, reach_km)
        if mesh is None:
            results[station.id] = ObservedAnnulus(radius_nm=band_nm)
            continue
        cc, rr = mesh
        lon, lat = grid.colrow_to_lonlat(cc, rr)
        lon = np.asarray(lon, dtype=float)
        lat = np.asarray(lat, dtype=float)
        finite = np.isfinite(lon) & np.isfinite(lat)

        on_grid = (rr >= 0) & (rr < grid.ny) & (cc >= 0) & (cc < grid.nx)
        in_window = (
            (rr >= frame.window.row0)
            & (rr < frame.window.row1)
            & (cc >= frame.window.col0)
            & (cc < frame.window.col1)
        )
        readable = on_grid & in_window & finite
        local_rows = rr - frame.window.row0
        local_cols = cc - frame.window.col0
        detected_px, _ = _gather(frame.detected, local_rows, local_cols, readable)
        detected_px = detected_px & readable
        undetect_px, _ = _gather(frame.undetect, local_rows, local_cols, readable)
        undetect_px = undetect_px & readable
        values, _ = _gather(np.asarray(frame.values), local_rows, local_cols, readable)

        px, py = _local_km(station.lat, station.lon, np.where(finite, lat, station.lat),
                           np.where(finite, lon, station.lon))
        if ends:
            distance = np.minimum.reduce(
                [_segment_distance_km(px, py, 0.0, 0.0, ex, ey) for ex, ey in ends]
            )
        else:
            distance = np.hypot(px, py)
        distance = np.where(finite, distance, np.inf)

        in_band = distance <= band_km
        unavailable = int((in_band & ~readable).sum())
        counted = in_band & readable
        n_detected = int((counted & detected_px).sum())
        n_undetect = int((counted & undetect_px).sum())
        n_nodata = int((counted & ~detected_px & ~undetect_px).sum()) + unavailable
        sample_values = values[counted & detected_px]
        sample_values = sample_values[np.isfinite(sample_values)]
        results[station.id] = ObservedAnnulus(
            radius_nm=band_nm,
            total_px=n_detected + n_undetect + n_nodata,
            valid_px=n_detected + n_undetect,
            nodata_px=n_nodata,
            undetect_px=n_undetect,
            detected_px=n_detected,
            **_stats(sample_values),
            **_peak_position(station, values, counted & detected_px, lat, lon),
        )
    return results


def sample_flashes(
    frame: FlashFrame,
    stations: list[SampleStation],
    radii_nm: tuple[float, ...] | list[float] = DEFAULT_RADII_NM,
) -> dict[str, list[ObservedFlashAnnulus]]:
    """Count flashes in concentric discs around every station.

    No coverage bookkeeping: the imager sees the whole disc, so zero flashes
    is an observation rather than a gap.
    """
    radii = sorted(float(r) for r in radii_nm)
    results: dict[str, list[ObservedFlashAnnulus]] = {}
    has_flashes = frame.lats.size > 0

    for station in stations:
        distances = (
            haversine_km(station.lat, station.lon, frame.lats, frame.lons)
            if has_flashes
            else np.empty(0)
        )
        annuli: list[ObservedFlashAnnulus] = []
        for radius_nm in radii:
            radius_km = nm_to_km(radius_nm)
            inside = distances <= radius_km if has_flashes else np.zeros(0, dtype=bool)
            count = int(inside.sum())
            latest = None
            if count:
                latest_np = frame.times[inside].max()
                latest = _to_datetime(latest_np)
            annuli.append(
                ObservedFlashAnnulus(
                    radius_nm=radius_nm,
                    flash_count=count,
                    area_km2=float(np.pi * radius_km**2),
                    window_minutes=frame.window_minutes,
                    # Scoped to THIS disc, not to the frame. Reporting the
                    # nearest flash anywhere would put a number outside the
                    # annulus on an annulus-scoped field — a 5 NM disc with no
                    # flashes in it reading "nearest 7.6 NM". The widest disc
                    # already answers "how far away is the nearest lightning".
                    nearest_flash_nm=(
                        float(km_to_nm(distances[inside].min())) if count else None
                    ),
                    latest_flash_time=latest,
                )
            )
        results[station.id] = annuli
    return results


# --- helpers ---------------------------------------------------------------


def _to_datetime(value):
    from datetime import timezone

    stamp = np.datetime64(value, "s").astype("datetime64[s]").astype(object)
    return stamp.replace(tzinfo=timezone.utc)


def _peak_position(station: SampleStation, values, mask, lat, lon) -> dict[str, float | None]:
    """Distance (NM) and bearing from the station to the strongest detected
    pixel in ``mask`` (#689), so a summary can say where the peak is.

    Uses the nominal pixel positions: right for radar and rain rate (no
    parallax), wrong for cloud tops, whose pixels are parallax-displaced —
    do not call it on a tops frame."""
    picked = np.where(mask, np.asarray(values, dtype=float), -np.inf)
    picked = np.where(np.isfinite(picked), picked, -np.inf)
    if not picked.size or not np.isfinite(picked.max()):
        return {"max_at_nm": None, "max_bearing_deg": None}
    i = np.unravel_index(int(np.argmax(picked)), picked.shape)
    plat, plon = float(lat[i]), float(lon[i])
    # Lazy: cells.detect pulls in scipy, which the sampler otherwise never needs.
    from .cells.detect import initial_bearing_deg

    dist_km = float(haversine_km(station.lat, station.lon, np.array([plat]), np.array([plon]))[0])
    return {
        "max_at_nm": round(km_to_nm(dist_km), 1),
        "max_bearing_deg": round(initial_bearing_deg(station.lat, station.lon, plat, plon)),
    }


def _stats(values: np.ndarray) -> dict[str, float | None]:
    if values.size == 0:
        return {"max_value": None, "mean_value": None, "p90_value": None}
    return {
        "max_value": float(np.max(values)),
        "mean_value": float(np.mean(values)),
        "p90_value": float(np.percentile(values, 90)),
    }


def _fl_histogram(height_m: np.ndarray) -> dict[str, int]:
    if height_m.size == 0:
        return {label: 0 for label, _lo, _hi in CLOUD_TOP_FL_BINS}
    fls = np.asarray(metres_to_fl(height_m), dtype=float)
    return {
        label: int(((fls >= lo) & (fls < hi)).sum())
        for label, lo, hi in CLOUD_TOP_FL_BINS
    }


def _quality_histogram(quality: np.ndarray | None, counted: np.ndarray) -> dict[str, int]:
    """Per-method pixel counts inside the disc.

    Kept as the full breakdown rather than a single confidence number: ``9``
    is the multi-layer-suspect flag, and ``0`` is a positive observation of
    clear sky.  Codes below zero mark pixels with no method at all (off-disc
    or failed retrieval) and are excluded — those are already in ``nodata_px``.
    """
    if quality is None:
        return {}
    picked = quality[counted]
    picked = picked[picked >= 0]
    if picked.size == 0:
        return {}
    codes, counts = np.unique(picked, return_counts=True)
    return {str(int(code)): int(count) for code, count in zip(codes, counts)}


def _empty_annuli(radii: list[float], is_tops: bool) -> list[ObservedAnnulus]:
    """Annuli for a station that does not project onto the grid at all.

    Everything zero, which makes ``coverage_fraction`` zero and
    ``insufficient_coverage`` true — so the client renders "no coverage"
    rather than a confident clear.
    """
    factory = ObservedTopsAnnulus if is_tops else ObservedAnnulus
    return [factory(radius_nm=r) for r in radii]


def _tops_extras(cloudy, values, temperature, cloudiness, aviation) -> dict:
    """Temperature / opacity / pressure-FL stats over an annulus' cloudy pixels.

    Each is keyed to the *highest* top rather than averaged where the question
    is about that top specifically: the opacity of the highest cloud is what
    decides whether a pilot can get above it, and a disc-wide mean over a low
    stratus deck would report it as solid regardless.
    """
    out: dict[str, float | None] = {
        "coldest_top_k": None,
        "highest_cloudiness": None,
        "median_cloudiness": None,
        "highest_aviation_fl": None,
    }
    if not cloudy.any():
        return out

    heights = np.where(cloudy, values, np.nan)
    if not np.isfinite(heights).any():
        return out
    peak = np.unravel_index(np.nanargmax(heights), heights.shape)

    if temperature is not None:
        temps = temperature[cloudy]
        temps = temps[np.isfinite(temps)]
        if temps.size:
            out["coldest_top_k"] = round(float(temps.min()), 2)
    if cloudiness is not None:
        opac = cloudiness[cloudy]
        opac = opac[np.isfinite(opac)]
        if opac.size:
            out["median_cloudiness"] = round(float(np.median(opac)), 3)
        at_peak = cloudiness[peak]
        if np.isfinite(at_peak):
            out["highest_cloudiness"] = round(float(at_peak), 3)
    if aviation is not None:
        at_peak = aviation[peak]
        if np.isfinite(at_peak):
            # The granule stores FL/10.
            out["highest_aviation_fl"] = round(float(at_peak) * 10.0, 1)
    return out


def _fl_fine_histogram(height_m: np.ndarray) -> dict[str, int]:
    """Sparse fine-resolution histogram of cloud-top flight levels.

    Keyed by the band's lower edge in FL, as a string, with only non-empty
    bands present.  The coarse :data:`CLOUD_TOP_FL_BINS` stay for prose; this
    is what a renderer should draw, because a bar spanning a coarse bucket
    claims cloud through air where none was measured — 68% of the drawn height
    at one sampled station — and erases the clear gaps between decks, which is
    the multi-layer structure the histogram exists to reveal.
    """
    if height_m.size == 0:
        return {}
    fls = np.asarray(metres_to_fl(height_m), dtype=float)
    fls = fls[np.isfinite(fls)]
    if fls.size == 0:
        return {}
    edges = (np.floor(fls / CLOUD_TOP_FINE_FL_STEP) * CLOUD_TOP_FINE_FL_STEP).astype(int)
    out: dict[str, int] = {}
    for edge, count in zip(*np.unique(edges, return_counts=True)):
        out[str(int(edge))] = int(count)
    return out
