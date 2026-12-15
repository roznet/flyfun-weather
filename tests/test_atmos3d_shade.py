"""3D Synoptic cloud shade and ICON condensate rules (#1100).

The shade curve and the condensate path above a level, plus the parity of
the 3D ICON icing (SFIP-paper without ω) with the route's scalar SFIP on the
same inputs, which is how briefings score ICON (``full_no_vv``).
"""

from __future__ import annotations

import numpy as np
import pytest

from weatherbrief.analysis.sounding.sfip import SEVERITY_CODE, compute_sfip_level
from weatherbrief.atmos3d import frame
from weatherbrief.atmos3d.clouds import (
    G0,
    PHASE_ICE,
    PHASE_LIQUID,
    PHASE_MIXED,
    PHASE_NONE,
    SHADE_OWN_LAYER_SHARE,
    SHADE_PATH_KGM2,
    cloud_shade,
    condensate_path_above,
    icing_severity,
    shade_from_path,
)
from weatherbrief.atmos3d.icon import condensate_phase
from weatherbrief.models import IcingRisk


def test_path_above_sums_the_layers_above_plus_half_the_level_itself():
    shape = (1,)
    q = {300: np.full(shape, 1e-4), 500: np.full(shape, 2e-4), 700: np.full(shape, 0.0)}
    path = condensate_path_above(q, shape)
    # Layers: 300 → 200–400 hPa (half spacing outwards at the top), 500 → 400–600.
    assert SHADE_OWN_LAYER_SHARE == 0.5
    assert path[300][0] == pytest.approx(0.5 * 1e-4 * 20000 / G0)
    assert path[500][0] == pytest.approx((1e-4 * 20000 + 0.5 * 2e-4 * 20000) / G0)
    assert path[700][0] == pytest.approx((1e-4 * 20000 + 2e-4 * 20000) / G0)


def test_path_counts_nan_and_negative_condensate_as_none():
    shape = (2,)
    q = {
        300: np.array([np.nan, 1e-4]),
        500: np.array([-1e-4, 0.0]),
        700: np.zeros(shape),
    }
    path = condensate_path_above(q, shape)
    assert path[700][0] == 0.0 and path[700][1] > 0.0


def test_shade_curve_is_saturating_and_starts_lit():
    w = np.array([0.0, 0.05, SHADE_PATH_KGM2, 1.0, 5.0])
    s = shade_from_path(w)
    assert s[0] == 0.0
    assert np.all(np.diff(s) > 0) and s[-1] < 1.0
    assert s[2] == pytest.approx(1 - np.exp(-1))


def test_shade_only_in_drawn_cloud_and_nodata_where_cover_is_unknown():
    shape = (3,)
    clwc = {L: np.full(shape, 3e-4 if L == 700 else 0.0) for L in frame.COLUMN_LEVELS}
    cc = {L: np.array([80.0, 0.0, np.nan]) for L in frame.LEVELS}
    out = cloud_shade(clwc, {}, cc, frame.LEVELS, shape)
    assert set(out) == set(frame.LEVELS)
    assert out[850][0] > 0.0 and out[850][1] == 0.0 and np.isnan(out[850][2])
    assert 0.0 < out[700][0] < out[850][0]   # the deck itself: only half its own layer
    assert cloud_shade({}, {}, cc, frame.LEVELS, shape) == {}


def test_condensate_phase_falls_back_to_temperature_where_there_is_none():
    clwc = np.array([3e-4, 0.0, 1e-4, np.nan])
    ciwc = np.array([0.0, 2e-4, 1e-4, np.nan])
    t_k = np.array([280.0, 240.0, 265.0, 265.0])
    cc = np.array([80.0, 80.0, 80.0, 80.0])
    ph = condensate_phase(clwc, ciwc, t_k, cc)
    assert list(ph) == [PHASE_LIQUID, PHASE_ICE, PHASE_MIXED, PHASE_MIXED]
    # No condensate where both are known zero: none, even in cover.
    assert condensate_phase(np.array([0.0]), np.array([0.0]), np.array([265.0]), np.array([80.0]))[0] == PHASE_NONE


def test_icon_icing_matches_the_route_sfip_without_omega():
    """Cell by cell, ICON's 3D icing (ω = None) equals the scalar SFIP-paper
    the briefing runs for ICON (``full_no_vv``) on the same level inputs."""
    rng = np.random.default_rng(11)
    n = 4000
    t_c = rng.uniform(-30.0, 3.0, n)
    rh = rng.uniform(50.0, 100.0, n)
    clw = rng.choice([0.0, 0.01, 0.05, 0.1, 0.3, 0.6], n) * rng.uniform(0.5, 1.5, n)
    ice = rng.choice([0.0, 0.02, 0.1, 0.4], n)
    gh_m = rng.uniform(200.0, 7000.0, n)
    cc = np.full(n, 90.0)
    grid = icing_severity(t_c + 273.15, rh, clw / 1000.0, ice / 1000.0, None, gh_m, cc)
    for i in range(n):
        _, _, sev, variant = compute_sfip_level(
            temperature_c=float(t_c[i]), rh_pct=float(rh[i]), dewpoint_depression_c=0.5,
            clw_g_kg=float(clw[i]), icmr_g_kg=float(ice[i]), omega_pa_s=None,
            cloud_cover_at_band=90.0, mode="paper", altitude_ft=float(gh_m[i] * 3.28084),
        )
        assert grid[i] == SEVERITY_CODE[IcingRisk(sev.lower())], (i, t_c[i], rh[i], clw[i], ice[i])
    assert {0.0, 1.0, 2.0} <= set(np.unique(grid))
