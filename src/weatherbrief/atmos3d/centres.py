"""High and low pressure centres on the wide ``msl`` frame.

Rules (``designs/meteorology-decisions.md`` §96):

1. Smooth ``msl`` with a Gaussian of σ = 1.5 cells, NaN-aware (normalised
   convolution), so a single noisy cell never makes a centre.
2. A candidate is the extremum of a ~500 km window (±250 km) whose cells are
   at least 80 % valid.
3. It is **closed** when every valid point of a 250 km ring is ≥ 1 hPa higher
   (L) / lower (H), or every valid point of a 450 km ring is ≥ 2 hPa
   higher / lower (broad lows: the 997 hPa Baltic low of P0 failed the first
   test). A ring counts only when ≥ 80 % of its points fall on valid data.
4. A candidate on the frame's outer row or column is a centre **outside** the
   frame: kept, labelled ``outside``, never moved inward, and only when the
   valid half of its 450 km ring rises (falls) by ≥ 2 hPa, so a plain gradient
   along the edge is not mistaken for a low.
5. Of two centres of one kind within 500 km, only the deeper is kept.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy import ndimage

EARTH_RADIUS_KM = 6371.0
SMOOTH_SIGMA_CELLS = 1.5
WINDOW_HALF_KM = 250.0
MIN_VALID_SHARE = 0.8
RING_INNER_KM, RING_INNER_HPA = 250.0, 1.0
RING_OUTER_KM, RING_OUTER_HPA = 450.0, 2.0
EDGE_RING_MIN_VALID = 0.4
DEDUP_KM = 500.0
_RING_BEARINGS = 36


@dataclass
class Centre:
    kind: str           # "L" | "H"
    lat: float
    lon: float
    msl_hpa: float      # smoothed value at the centre
    closed_by: str | None  # "250km" | "450km" | None (outside)
    outside: bool

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "lat": round(self.lat, 3),
            "lon": round(self.lon, 3),
            "msl_hpa": round(self.msl_hpa, 1),
            "closed_by": self.closed_by,
            "outside": self.outside,
        }


def smooth_nan(field: np.ndarray, sigma: float = SMOOTH_SIGMA_CELLS) -> np.ndarray:
    """Gaussian smoothing that ignores NaN cells (and keeps them NaN)."""
    f = np.asarray(field, np.float64)
    valid = np.isfinite(f)
    num = ndimage.gaussian_filter(np.where(valid, f, 0.0), sigma, mode="nearest")
    den = ndimage.gaussian_filter(valid.astype(np.float64), sigma, mode="nearest")
    with np.errstate(invalid="ignore", divide="ignore"):
        out = num / den
    out[~valid] = np.nan
    return out


def _destination(lat: float, lon: float, bearing_deg: float, dist_km: float) -> tuple[float, float]:
    d = dist_km / EARTH_RADIUS_KM
    la1, lo1, b = math.radians(lat), math.radians(lon), math.radians(bearing_deg)
    la2 = math.asin(math.sin(la1) * math.cos(d) + math.cos(la1) * math.sin(d) * math.cos(b))
    lo2 = lo1 + math.atan2(
        math.sin(b) * math.sin(d) * math.cos(la1), math.cos(d) - math.sin(la1) * math.sin(la2),
    )
    return math.degrees(la2), math.degrees(lo2)


def haversine_km(lat1, lon1, lat2, lon2):
    la1, la2 = np.radians(lat1), np.radians(lat2)
    dla = la2 - la1
    dlo = np.radians(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dla / 2) ** 2 + np.cos(la1) * np.cos(la2) * np.sin(dlo / 2) ** 2
    return 2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def _ring(sm, lat, lon, i, j, radius_km) -> tuple[np.ndarray, float]:
    """Valid ring values (nearest cell) and the share of the ring on valid data."""
    dlat = lat[1] - lat[0]
    dlon = lon[1] - lon[0]
    vals = []
    for k in range(_RING_BEARINGS):
        la, lo = _destination(float(lat[i]), float(lon[j]), 360.0 * k / _RING_BEARINGS, radius_km)
        ii = int(round((la - lat[0]) / dlat))
        jj = int(round((lo - lon[0]) / dlon))
        if 0 <= ii < lat.size and 0 <= jj < lon.size and np.isfinite(sm[ii, jj]):
            vals.append(sm[ii, jj])
    return np.asarray(vals), len(vals) / _RING_BEARINGS


def _rises(ring: np.ndarray, centre: float, by: float, sign: float) -> bool:
    """Every ring value at least ``by`` above (L, sign +1) / below (H, -1) the centre."""
    return ring.size > 0 and bool(np.all(sign * (ring - centre) >= by))


def find_centres(msl_hpa: np.ndarray, lat: np.ndarray, lon: np.ndarray) -> list[Centre]:
    """H/L centres of one ``msl`` field (hPa) on an ascending regular lattice."""
    sm = smooth_nan(msl_hpa)
    valid = np.isfinite(sm)
    if not valid.any():
        return []
    km_per_cell = (lat[1] - lat[0]) * math.pi / 180.0 * EARTH_RADIUS_KM
    half_rows = max(1, int(round(WINDOW_HALF_KM / km_per_cell)))
    mid_lat = float(np.mean(lat))
    half_cols = max(1, int(round(WINDOW_HALF_KM / (km_per_cell * math.cos(math.radians(mid_lat))))))
    size = (2 * half_rows + 1, 2 * half_cols + 1)
    share = ndimage.uniform_filter(valid.astype(np.float64), size=size, mode="constant")
    n_lat, n_lon = sm.shape
    found: list[Centre] = []
    for kind, sign in (("L", 1.0), ("H", -1.0)):
        filled = np.where(valid, sign * sm, np.inf)
        wmin = ndimage.minimum_filter(filled, size=size, mode="nearest")
        cand = valid & (filled == wmin)
        for i, j in zip(*np.nonzero(cand)):
            edge = i in (0, n_lat - 1) or j in (0, n_lon - 1)
            centre = float(sm[i, j])
            if edge:
                ring, frac = _ring(sm, lat, lon, i, j, RING_OUTER_KM)
                if frac >= EDGE_RING_MIN_VALID and _rises(ring, centre, RING_OUTER_HPA, sign):
                    found.append(Centre(kind, float(lat[i]), float(lon[j]), centre, None, True))
                continue
            if share[i, j] < MIN_VALID_SHARE:
                continue
            closed_by = None
            for radius, by, label in (
                (RING_INNER_KM, RING_INNER_HPA, "250km"),
                (RING_OUTER_KM, RING_OUTER_HPA, "450km"),
            ):
                ring, frac = _ring(sm, lat, lon, i, j, radius)
                if frac >= MIN_VALID_SHARE and _rises(ring, centre, by, sign):
                    closed_by = label
                    break
            if closed_by:
                found.append(Centre(kind, float(lat[i]), float(lon[j]), centre, closed_by, False))
    return _dedupe(found)


def _dedupe(centres: list[Centre]) -> list[Centre]:
    """Keep the deepest centre of each kind within :data:`DEDUP_KM`."""
    kept: list[Centre] = []
    order = sorted(centres, key=lambda c: (c.kind, c.msl_hpa if c.kind == "L" else -c.msl_hpa))
    for c in order:
        if any(
            k.kind == c.kind and haversine_km(k.lat, k.lon, c.lat, c.lon) < DEDUP_KM
            for k in kept
        ):
            continue
        kept.append(c)
    return kept
