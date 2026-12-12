"""Precipitation rates from ECMWF accumulations.

``cp`` and ``tp`` are metres of water accumulated since init. A rate is the
difference against the previous AVAILABLE step divided by the real gap: the a1
files are hourly to +90 h, 3-hourly to +144 h, 6-hourly after, so a fixed 1 h
gap (the P0 assumption) overstates the rate three- or six-fold past +90 h.
"""

from __future__ import annotations

from collections.abc import Iterable

import numpy as np


def previous_step(available: Iterable[int], hour: int) -> int | None:
    """The latest available step before ``hour``, or None (step 0)."""
    earlier = [h for h in available if h < hour]
    return max(earlier) if earlier else None


def rate_mm_h(curr_m: np.ndarray, prev_m: np.ndarray, gap_h: float) -> np.ndarray:
    """mm/h over the gap; tiny negative packing noise clamps to 0."""
    if gap_h <= 0:
        raise ValueError(f"gap must be positive, got {gap_h}")
    with np.errstate(invalid="ignore"):
        rate = (np.asarray(curr_m, np.float64) - np.asarray(prev_m, np.float64)) * 1000.0 / gap_h
    return np.where(np.isfinite(rate), np.maximum(rate, 0.0), np.nan)
