"""Gated front polylines from a Hewson snapshot, for every surface that draws them.

One function, :func:`snapshot_front_lines`, turns a precomputed NPZ snapshot
into the gated TFP=0 polylines of one (level, hour, gate). The synoptic map's
``GET /api/hewson-map/fronts`` and the 3D atmosphere snapshot (#1071) both call
it, so the 3D scene can never drift from the 2D overlay: same terrain mask,
same anomaly background, same gate, same minimum length.

:func:`front_features` is the JSON shape both serve (``[lon, lat]`` pairs,
rounded the same way).
"""

from __future__ import annotations

import logging
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from weatherbrief.frontal.contour_fronts import FrontPolyline
from weatherbrief.frontal.gates import FrontGateConfig
from weatherbrief.hewson.precompute import resolve_output_dir

logger = logging.getLogger(__name__)

DEFAULT_MIN_LENGTH_KM = 200.0


def load_cached_terrain_mask(
    lat: np.ndarray, lon: np.ndarray, level_hPa: int | None = None,
    output_dir: Path | str | None = None,
) -> np.ndarray | None:
    """Return the precompute's cached terrain mask if it matches this grid.

    The precompute loop writes ``${DATA_DIR}/hewson/terrain_mask.npz`` on first
    run; reuse it so the front extractor rejects orographic θe ridges. When the
    cache carries an elevation grid and a ``level_hPa`` is given, return a
    *level-aware* mask (#216) so the overlay matches the route detector; otherwise
    fall back to the flat mask. Returns ``None`` (no masking) when the cache is
    absent or grid-mismatched rather than rebuilding from SRTM in the request path.
    """
    path = resolve_output_dir(output_dir) / "terrain_mask.npz"
    if not path.exists():
        return None
    try:
        with np.load(path) as npz:
            mask = npz["mask"]
            cached_lat = npz["lat"]
            cached_lon = npz["lon"]
            elevation = npz["elevation"] if "elevation" in npz.files else None
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, EOFError):
        logger.warning("Hewson fronts: unreadable terrain mask at %s", path)
        return None
    if not (
        mask.shape == (len(lat), len(lon))
        and np.allclose(cached_lat, lat)
        and np.allclose(cached_lon, lon)
    ):
        return None
    if level_hPa is not None and elevation is not None and elevation.shape == mask.shape:
        from weatherbrief.frontal.grid import terrain_mask_for_level
        return terrain_mask_for_level(elevation, level_hPa)
    return mask


@dataclass
class SnapshotFronts:
    """The gated polylines of one (level, hour) plus what produced them."""

    level: int
    hour: int
    polylines: list[FrontPolyline]


def snapshot_front_lines(
    path: Path | str,
    model: str,
    level: int,
    hour: int,
    config: FrontGateConfig,
    *,
    min_length_km: float = DEFAULT_MIN_LENGTH_KM,
    output_dir: Path | str | None = None,
    source=None,
) -> SnapshotFronts | None:
    """Gated TFP=0 front polylines of one snapshot hour, or None (no data).

    ``source`` may pass an already-open ``SnapshotFieldSource`` for the same
    file, so a caller looping over levels and hours reads the background
    gradient once per level instead of once per call.
    """
    from weatherbrief.frontal.contour_fronts import extract_front_lines
    from weatherbrief.frontal.sources import SnapshotFieldSource

    if source is None:
        source = SnapshotFieldSource(Path(path), model_name=model)
    terrain_mask = load_cached_terrain_mask(source.lat, source.lon, level, output_dir)
    source.terrain_mask = terrain_mask
    grids = source.grids_at_hour(model, hour, level)
    if grids is None:
        return None
    background = None
    if config.use_anomaly_filter:
        background = source.background_gradient(model, level)
    polylines = extract_front_lines(
        grids, source.lat, source.lon, config,
        min_length_km=min_length_km, background=background,
        terrain_mask=terrain_mask,
    )
    return SnapshotFronts(level=level, hour=hour, polylines=polylines)


def front_features(polylines: list[FrontPolyline]) -> list[dict]:
    """The served shape of each polyline (GeoJSON ``[lon, lat]`` order)."""
    return [
        {
            "kind": pl.kind,
            "length_km": round(pl.length_km, 1),
            "mean_gradient": round(pl.mean_gradient, 2),
            "mean_delta_theta_e": round(pl.mean_delta_theta_e, 2),
            "coordinates": [[round(p[1], 4), round(p[0], 4)] for p in pl.points],
        }
        for pl in polylines
    ]


__all__ = [
    "DEFAULT_MIN_LENGTH_KM",
    "SnapshotFronts",
    "front_features",
    "load_cached_terrain_mask",
    "snapshot_front_lines",
]
