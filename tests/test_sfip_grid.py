"""Whole-grid paper SFIP (#1087) against the scalar ``compute_sfip_level``.

The NumPy version feeds the 3D Synoptic icing volume; the scalar grades the
route. They must agree on every cell, including the gates (T around +0.8 / 0 /
−28 °C, CLW = 0, ω sign, altitude around FL50) and the glaciation factor.
"""

import itertools

import numpy as np
import pytest

from weatherbrief.analysis.sounding.icing_common import (
    glaciation_factor,
    glaciation_factor_grid,
)
from weatherbrief.analysis.sounding.sfip import (
    SEVERITY_CODE,
    compute_sfip_level,
    sfip_paper_grid,
)
from weatherbrief.models import IcingRisk

TEMPS = [1.5, 0.8, 0.79, 0.5, 0.0, -0.01, -2.0, -4.5, -8.0, -12.0, -15.0, -20.0,
         -25.0, -27.99, -28.0, -30.0]
RHS = [40.0, 60.0, 75.0, 85.0, 90.0, 93.0, 95.0, 96.0, 97.0, 100.0, 104.0]
CLWS = [0.0, -0.001, 0.0005, 0.01, 0.05, 0.12, 0.3, 0.4, 0.9]
ICES = [None, 0.0, 0.001, 0.05, 0.5]
OMEGAS = [None, -2.0, -0.5, -0.2, 0.0, 0.3, 1.0, 3.0]
ALTS = [None, 1500.0, 4999.0, 5000.0, 5001.0, 12000.0]


def _scalar(t, rh, clw, ice, om, alt):
    _, s100, sev, _ = compute_sfip_level(
        temperature_c=t, rh_pct=rh, dewpoint_depression_c=0.5,
        clw_g_kg=clw, icmr_g_kg=ice, omega_pa_s=om,
        cloud_cover_at_band=90.0, mode="paper", altitude_ft=alt,
    )
    return s100, SEVERITY_CODE[IcingRisk(sev.lower())]


def _nan(v):
    return np.nan if v is None else v


def test_grid_matches_scalar_on_every_cell():
    combos = list(itertools.product(TEMPS, RHS, CLWS, ICES, OMEGAS, ALTS))
    cols = list(zip(*combos))
    t, rh, clw = (np.array(c, np.float64) for c in cols[:3])
    ice, om, alt = (np.array([_nan(v) for v in c], np.float64) for c in cols[3:])
    s100, sev = sfip_paper_grid(t, rh, clw, ice, om, alt)
    assert sev.dtype == np.uint8
    bad = []
    for k, combo in enumerate(combos):
        want_s, want_sev = _scalar(*combo)
        if sev[k] != want_sev or s100[k] != pytest.approx(want_s, abs=1e-9):
            bad.append((combo, (want_s, want_sev), (float(s100[k]), int(sev[k]))))
    assert not bad, f"{len(bad)} of {len(combos)} cells differ, first: {bad[:5]}"
    # The grid spans every severity, so the parity is not vacuous.
    assert set(np.unique(sev)) == {0, 1, 2, 3}


def test_grid_matches_scalar_on_random_cells():
    rng = np.random.default_rng(1087)
    n = 20_000
    t = rng.uniform(-32, 3, n)
    rh = rng.uniform(50, 105, n)
    clw = rng.choice([0.0, 1.0], n) * rng.uniform(0, 0.6, n)
    ice = rng.uniform(0, 0.3, n)
    om = rng.uniform(-3, 3, n)
    alt = rng.uniform(0, 25000, n)
    s100, sev = sfip_paper_grid(t, rh, clw, ice, om, alt)
    for k in range(n):
        want_s, want_sev = _scalar(t[k], rh[k], clw[k], ice[k], om[k], alt[k])
        assert (sev[k], s100[k]) == (want_sev, pytest.approx(want_s)), k


def test_missing_core_inputs_score_none_and_optional_ones_read_as_unknown():
    s100, sev = sfip_paper_grid(
        np.array([np.nan, -8.0, -8.0]), np.array([98.0, np.nan, 98.0]),
        np.array([0.2, 0.2, np.nan]),
    )
    assert sev.tolist() == [0, 0, 0] and s100.tolist() == [0.0, 0.0, 0.0]
    # None for ice/omega/altitude = the scalar's None.
    _, sev_none = sfip_paper_grid(np.array([-8.0]), np.array([98.0]), np.array([0.2]))
    assert sev_none[0] == _scalar(-8.0, 98.0, 0.2, None, None, None)[1]


def test_glaciation_grid_matches_scalar():
    clw = np.array([0.0, 0.0, 0.01, 0.2, 0.05, 0.05, 0.05, 0.05])
    ice = np.array([0.0, 0.1, 0.5, 0.0, 0.2, 0.2, 0.2, 0.2])
    t = np.array([-5.0, -5.0, -5.0, -5.0, -10.0, -15.0, -20.0, -25.0])
    got = glaciation_factor_grid(clw, ice, t)
    want = [glaciation_factor(a, b, c) for a, b, c in zip(clw, ice, t)]
    assert got == pytest.approx(want)
    assert np.isnan(glaciation_factor_grid(np.nan, 0.1, -5.0))
