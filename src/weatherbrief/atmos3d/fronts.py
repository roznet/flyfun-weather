"""Fronts in 3D: Hewson lines per level, placed at height, linked, with symbols.

The lines are exactly those of ``GET /api/hewson-map/fronts`` for the same
(init, level, hour, gate): both call ``hewson.fronts.snapshot_front_lines``,
and the ``[lon, lat]`` pairs are the endpoint's ``front_features``. Each vertex
gets the height of its level's ``gh`` (bilinear on the Europe lattice).

**Links** (a sloping band between levels): a segment of a 925 hPa line is
joined to the 850 hPa line (and 850 to 700) when both of its ends lie within
:data:`LINK_MAX_KM` of one same-type line of the next level and the matched
stretch of that line is not more than :data:`LINK_MAX_STRETCH` × longer.
Gaps stay open; nothing is interpolated across them.

**Symbols**: fronts lean over the cold air, so the matched upper line marks
the cold side. Triangles of a cold front point away from it; semicircles of a
warm front point toward it. A segment without a match gets no symbol, and a
quasi-stationary front gets none.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path

import numpy as np

from weatherbrief.atmos3d.centres import haversine_km
from weatherbrief.atmos3d.frame import FRONT_LEVELS, MODEL
from weatherbrief.frontal.contour_fronts import FrontPolyline
from weatherbrief.frontal.gates import get_preset
from weatherbrief.hewson.fronts import (
    DEFAULT_MIN_LENGTH_KM,
    front_features,
    snapshot_front_lines,
)

logger = logging.getLogger(__name__)

DEFAULT_GATE = "default"
LINK_MAX_KM = 300.0
LINK_MAX_STRETCH = 3.0


def _path_km(lat: np.ndarray, lon: np.ndarray, a: int, b: int) -> float:
    lo, hi = min(a, b), max(a, b)
    if hi == lo:
        return 0.0
    return float(np.sum(haversine_km(lat[lo:hi], lon[lo:hi], lat[lo + 1:hi + 1], lon[lo + 1:hi + 1])))


def link_levels(
    lower: list[FrontPolyline], upper: list[FrontPolyline],
) -> list[tuple[list[list[int]], list[list[int]]]]:
    """Per lower line: ``(links, symbols)``.

    ``links``: ``[segment, upper_line, upper_vertex_a, upper_vertex_b]`` —
    the band joins lower vertices ``segment, segment + 1`` to upper vertices
    ``a``, ``b``. ``symbols``: ``[segment, side]``, side +1 = symbols on the
    left of the line's direction, −1 = right.
    """
    up = [
        (np.array([v.lat for v in u.vertices]), np.array([v.lon for v in u.vertices]), u.kind)
        for u in upper
    ]
    out = []
    for line in lower:
        lat = np.array([v.lat for v in line.vertices])
        lon = np.array([v.lon for v in line.vertices])
        links: list[list[int]] = []
        symbols: list[list[int]] = []
        # Distances from every lower vertex to every vertex of each upper line.
        dists = [
            haversine_km(lat[:, None], lon[:, None], ula[None, :], ulo[None, :])
            if kind == line.kind else None
            for ula, ulo, kind in up
        ]
        for s in range(lat.size - 1):
            seg_km = float(haversine_km(lat[s], lon[s], lat[s + 1], lon[s + 1]))
            best = None
            for m, d in enumerate(dists):
                if d is None:
                    continue
                a, b = int(d[s].argmin()), int(d[s + 1].argmin())
                da, db = float(d[s, a]), float(d[s + 1, b])
                if da > LINK_MAX_KM or db > LINK_MAX_KM:
                    continue
                if _path_km(up[m][0], up[m][1], a, b) > LINK_MAX_STRETCH * max(seg_km, 1e-6):
                    continue
                if best is None or da + db < best[0]:
                    best = (da + db, m, a, b)
            if best is None:
                continue
            _, m, a, b = best
            links.append([s, m, a, b])
            side = _upper_side(lat, lon, s, up[m][0], up[m][1], a, b)
            if side and line.kind in ("cold", "warm"):
                symbols.append([s, -side if line.kind == "cold" else side])
        out.append((links, symbols))
    return out


def _upper_side(lat, lon, s, ulat, ulon, a, b) -> int:
    """+1 when the matched upper stretch lies left of segment ``s``, −1 right."""
    lat0 = math.radians(float(lat[s]))
    dx = (lon[s + 1] - lon[s]) * math.cos(lat0)
    dy = lat[s + 1] - lat[s]
    mx = ((ulon[a] + ulon[b]) / 2 - (lon[s] + lon[s + 1]) / 2) * math.cos(lat0)
    my = (ulat[a] + ulat[b]) / 2 - (lat[s] + lat[s + 1]) / 2
    cross = dx * my - dy * mx
    if cross > 0:
        return 1
    if cross < 0:
        return -1
    return 0


def _sample_bilinear(field: np.ndarray, lat_axis: np.ndarray, lon_axis: np.ndarray,
                     lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    fi = np.clip((lat - lat_axis[0]) / (lat_axis[1] - lat_axis[0]), 0, lat_axis.size - 1)
    fj = np.clip((lon - lon_axis[0]) / (lon_axis[1] - lon_axis[0]), 0, lon_axis.size - 1)
    i0 = np.minimum(np.floor(fi).astype(int), lat_axis.size - 2)
    j0 = np.minimum(np.floor(fj).astype(int), lon_axis.size - 2)
    ti, tj = fi - i0, fj - j0
    f = field
    return (
        f[i0, j0] * (1 - ti) * (1 - tj) + f[i0 + 1, j0] * ti * (1 - tj)
        + f[i0, j0 + 1] * (1 - ti) * tj + f[i0 + 1, j0 + 1] * ti * tj
    )


def step_front_lines(
    hewson_path: Path, hours: list[int], *, gate: str = DEFAULT_GATE,
    min_length_km: float = DEFAULT_MIN_LENGTH_KM, hewson_dir: Path | None = None,
    model: str = MODEL,
) -> dict[int, dict[int, list[FrontPolyline]]]:
    """``{hour: {level: polylines}}`` from one Hewson snapshot (no heights yet)."""
    from weatherbrief.frontal.sources import SnapshotFieldSource

    source = SnapshotFieldSource(Path(hewson_path), model_name=model)
    out: dict[int, dict[int, list[FrontPolyline]]] = {}
    for level in FRONT_LEVELS:
        config = get_preset(gate, level_hPa=level)
        for hour in hours:
            got = snapshot_front_lines(
                hewson_path, model, level, hour, config,
                min_length_km=min_length_km, output_dir=hewson_dir, source=source,
            )
            out.setdefault(hour, {})[level] = [] if got is None else got.polylines
    return out


def fronts_payload(
    by_level: dict[int, list[FrontPolyline]],
    gh_by_level: dict[int, np.ndarray],
    lat_axis: np.ndarray,
    lon_axis: np.ndarray,
) -> dict:
    """The header's ``fronts`` block for one step."""
    levels_out: dict[str, list[dict]] = {}
    links_by_level: dict[int, list] = {}
    for lower, upper in zip(FRONT_LEVELS, FRONT_LEVELS[1:]):
        links_by_level[lower] = link_levels(by_level.get(lower, []), by_level.get(upper, []))
    for level in FRONT_LEVELS:
        lines = by_level.get(level, [])
        feats = front_features(lines)
        gh = gh_by_level.get(level)
        level_links = links_by_level.get(level)
        out_lines = []
        for k, (pl, feat) in enumerate(zip(lines, feats)):
            if gh is not None:
                z = _sample_bilinear(
                    gh, lat_axis, lon_axis,
                    np.array([v.lat for v in pl.vertices]), np.array([v.lon for v in pl.vertices]),
                )
                pts = [c + [None if not np.isfinite(h) else round(float(h))] for c, h in zip(feat["coordinates"], z)]
            else:
                pts = [c + [None] for c in feat["coordinates"]]
            links, symbols = level_links[k] if level_links else ([], [])
            out_lines.append({
                "kind": feat["kind"],
                "length_km": feat["length_km"],
                "points": pts,
                "links": links,
                "symbols": symbols,
            })
        levels_out[str(level)] = out_lines
    return {"levels": levels_out}
