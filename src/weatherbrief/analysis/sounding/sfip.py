"""SFIP (Simplified Forecast Icing Potential) icing index.

Fuzzy-logic membership functions combined with weights to produce a 0–100
icing potential index. Two variants: SFIP_O (full, with CLW data from GFS)
and a proxy (dewpoint depression + NWP cloud cover). The legacy code called
the proxy "SFIP_4"; it is not the paper's SFIP4 (which uses real CLW).

References:
  - Belo-Pereira (2015). Comparison of in-flight aircraft icing algorithms
    based on ECMWF forecasts. Meteorol. Appl. 22:705-715.
  - Morcrette et al. (2019). Development and evaluation of in-flight icing
    index forecast for aviation.

Two formulations, picked by ``WB_SFIP`` (#1049, meteorology-decisions §93):

- ``legacy`` (the default until #1154; ``WB_SFIP=legacy`` still selects it): the
  additive form below, ``0.35·M_T + 0.15·M_RH + 0.35·M_CLW + 0.15·M_VV``. Its
  weights, CLW curve and thresholds are not the paper's and call nearly every
  saturated supercooled level SEVERE.
- ``paper`` (the default since #1154): Belo-Pereira (2015) eq. 3, temperature multiplying the rest:
  SFIPO ``M_T × (0.35·M_RH + 0.20·M_ω + 0.45·M_CLW)`` (M_ω = 0 when the model
  has no omega), and SFIP2 ``M_T × M_RH`` (capped at MODERATE) when it has no
  cloud water. M_CLW and M_ω follow the paper's Figure 4, thresholds its
  Table 7. M_T and M_RH stay ours. The paper's SFIP4 (0.55·RH + 0.45·CLW) is
  not used for no-omega models: with its 0.50 severe threshold, saturated air
  alone (0.55) would be SEVERE, the over-call this switch exists to fix.
"""

from __future__ import annotations

import logging
import math
import os

import numpy as np

from weatherbrief.analysis.sounding.icing_common import (
    glaciation_factor_grid,
    group_icing_levels,
    is_in_cloud_layer,
    nwp_cloud_cover_at_altitude,
)
from weatherbrief.analysis.sounding.thin_layers import widen_thin_layer
from weatherbrief.models import (
    DerivedLevel,
    EnhancedCloudLayer,
    IcingRisk,
    IcingType,
    NWPCloudDiagnostics,
    SfipZone,
)

# --- SFIP_O weights (full variant, with CLW) ---
_W_T_FULL = 0.35
_W_RH_FULL = 0.15
_W_CLW_FULL = 0.35
_W_VV_FULL = 0.15

# --- Legacy proxy weights (no CLW; not the paper's SFIP4) ---
_W_T_PROXY = 0.40
_W_RH_PROXY = 0.25
_W_CLW_PROXY = 0.25
_W_VV_PROXY = 0.10

# --- GA-tuned severity thresholds (legacy) ---
_SFIP_NONE = 15.0
_SFIP_LIGHT = 30.0
_SFIP_MODERATE = 55.0

logger = logging.getLogger(__name__)

# ── Formulation switch (#1049) ───────────────────────────────────────

SFIP_MODE_ENV = "WB_SFIP"
SFIP_MODES = ("legacy", "paper")
_warned_sfip_modes: set[str] = set()


def sfip_mode() -> str:
    """``legacy`` or ``paper`` (the default since #1154, and any other value)."""
    mode = os.environ.get(SFIP_MODE_ENV, "").strip().lower()
    if mode in SFIP_MODES:
        return mode
    if mode and mode not in _warned_sfip_modes:
        # Called per level: warn once per bad value, not per call.
        _warned_sfip_modes.add(mode)
        logger.warning("%s=%r is not legacy or paper: using paper", SFIP_MODE_ENV, mode)
    return "paper"


# --- Paper weights (Belo-Pereira 2015, Table 3), applied inside M_T × (...) ---
# SFIPO. Without omega the ω term is 0 (neutral), not re-weighted.
_P_O_RH, _P_O_VV, _P_O_CLW = 0.35, 0.20, 0.45

# --- Paper thresholds (Table 7, the TSS-maximising ones), 0–100 scale ---
# LIGHT starts at the paper's trace-or-greater, MODERATE at moderate-or-
# greater, SEVERE at severe. ``None`` = the variant never reaches that tier.
_PAPER_THRESHOLDS: dict[str, tuple[float, float, float | None]] = {
    "sfipo": (25.0, 35.0, 55.0),
    # SFIP2 (T and RH only): the paper finds T–RH cannot separate
    # moderate-or-greater icing, so it is capped at MODERATE.
    "sfip2": (45.0, 80.0, None),
}

# Paper M_CLW: linear from 0 to 1 at this mixing ratio (99th percentile of
# moderate-or-greater icing reports in the paper's ECMWF sample).
_PAPER_CLW_FULL_G_KG = 0.4


# ── Membership functions ─────────────────────────────────────────────


def membership_temperature(t_celsius: float) -> float:
    """Temperature membership function for SFIP.

    Piecewise linear ramp to peak 1.0 in [-5, -14]°C, then exponential
    decay below -14°C.  SLW concentration drops roughly exponentially
    with decreasing temperature as ice nucleation dominates.

    Decay constant ``_TEMP_DECAY_K`` controls steepness:
      k=0.4 → -15°C: 0.67, -17°C: 0.30, -20°C: 0.09
    """
    if t_celsius >= 0.0:
        return 0.0
    elif t_celsius >= -2.0:
        return 0.8 * (-t_celsius) / 2.0
    elif t_celsius >= -5.0:
        return 0.8 + 0.2 * (-t_celsius - 2.0) / 3.0
    elif t_celsius >= -14.0:
        return 1.0
    elif t_celsius >= -25.0:
        return math.exp(_TEMP_DECAY_K * (t_celsius + 14.0))
    else:
        return 0.0


# Exponential decay rate for m_T below -14°C.  Higher = steeper drop.
_TEMP_DECAY_K = 0.4


def membership_rh(rh_percent: float) -> float:
    """Relative humidity membership function for SFIP.

    Ramp from 0 at 50% to 1.0 at 100%, with steeper segments near saturation.
    """
    if rh_percent <= 50.0:
        return 0.0
    elif rh_percent <= 60.0:
        return 0.1 * (rh_percent - 50.0) / 10.0
    elif rh_percent <= 90.0:
        return 0.1 + 0.6 * (rh_percent - 60.0) / 30.0
    elif rh_percent <= 95.0:
        return 0.7 + 0.2 * (rh_percent - 90.0) / 5.0
    elif rh_percent <= 100.0:
        return 0.9 + 0.1 * (rh_percent - 95.0) / 5.0
    else:
        return 1.0


def membership_clw(clw_g_kg: float) -> float:
    """Cloud liquid water membership function for SFIP.

    Input in g/kg (GFS CLWMR × 1000). Ramp from 0 to 1.0 over [0, 0.2] g/kg.
    """
    if clw_g_kg <= 0.0:
        return 0.0
    elif clw_g_kg <= 0.01:
        return 0.3 * clw_g_kg / 0.01
    elif clw_g_kg <= 0.05:
        return 0.3 + 0.4 * (clw_g_kg - 0.01) / 0.04
    elif clw_g_kg <= 0.1:
        return 0.7 + 0.2 * (clw_g_kg - 0.05) / 0.05
    elif clw_g_kg <= 0.2:
        return 0.9 + 0.1 * (clw_g_kg - 0.1) / 0.1
    else:
        return 1.0


def membership_clw_proxy(
    dewpoint_depression: float,
    rh_percent: float,
    cloud_cover_at_band: float,
) -> float:
    """Proxy for CLW membership when actual CLW is not available.

    Uses dewpoint depression + NWP cloud cover as proxy for cloud presence.
    """
    # Sounding-based cloud detection
    if dewpoint_depression > 5.0:
        sounding_score = 0.0
    elif dewpoint_depression > 3.0:
        sounding_score = 0.2 * (5.0 - dewpoint_depression) / 2.0
    elif dewpoint_depression > 1.0:
        sounding_score = 0.2 + 0.5 * (3.0 - dewpoint_depression) / 2.0
    else:
        # DD < 1°C: very likely in cloud
        sounding_score = 0.7 + 0.3 * min(1.0, rh_percent / 100.0)

    # NWP cloud cover factor
    if cloud_cover_at_band > 80:
        nwp_score = 1.0
    elif cloud_cover_at_band > 50:
        nwp_score = 0.5 + 0.5 * (cloud_cover_at_band - 50.0) / 30.0
    elif cloud_cover_at_band > 20:
        nwp_score = 0.2 * (cloud_cover_at_band - 20.0) / 30.0
    else:
        nwp_score = 0.0

    # Combine: trust whichever is higher (conservative for safety)
    return max(sounding_score, nwp_score * 0.8)


def membership_vv(omega_pa_s: float | None) -> float:
    """Vertical velocity membership function for SFIP.

    Negative omega = ascent (favorable). Returns -0.3 to +0.5.
    """
    if omega_pa_s is None:
        return 0.0

    if omega_pa_s < -5.0:
        return 0.5
    elif omega_pa_s < -2.0:
        return 0.3 + 0.2 * (-omega_pa_s - 2.0) / 3.0
    elif omega_pa_s < -0.5:
        return 0.1 + 0.2 * (-omega_pa_s - 0.5) / 1.5
    elif omega_pa_s < 0.5:
        return 0.0
    elif omega_pa_s < 2.0:
        return -0.15 * (omega_pa_s - 0.5) / 1.5
    else:
        return -0.3


#: FL50 split in the paper's M_T and M_RH (Fig. 4): at or below it the M_T
#: plateau runs up to 0 °C and M_RH saturates at 97 % instead of 95 %. Applied
#: to the level's altitude (ft MSL), not pressure altitude.
_PAPER_LOW_FT = 5000.0


def _paper_low(altitude_ft: float | None) -> bool:
    return altitude_ft is not None and altitude_ft <= _PAPER_LOW_FT


def membership_temperature_paper(t_celsius: float, altitude_ft: float | None = None) -> float:
    """Belo-Pereira (2015) Fig. 4 M_T, read off the plot.

    Above FL50: 0 at +0.8 °C, 0.2 at 0 °C, 1 from -4.5 to -12 °C, linear to 0
    at -28 °C. At or below FL50 the plateau runs up to 0 °C (then 0 at +0.8).
    ``altitude_ft`` None means above FL50.
    """
    t = t_celsius
    if t >= 0.8 or t <= -28.0:
        return 0.0
    if t <= -12.0:
        return (t + 28.0) / 16.0
    if _paper_low(altitude_ft):
        return 1.0 if t <= 0.0 else (0.8 - t) / 0.8
    if t <= -4.5:
        return 1.0
    if t <= 0.0:
        return 0.2 + 0.8 * (-t) / 4.5
    return 0.2 * (0.8 - t) / 0.8


#: (RH %, M_RH) breakpoints of the paper's M_RH above FL50; at or below FL50 the
#: last point moves to 97 %.
_PAPER_RH_POINTS = ((60.0, 0.0), (80.0, 0.37), (85.0, 0.53), (90.0, 0.75), (95.0, 1.0))


def membership_rh_paper(rh_percent: float, altitude_ft: float | None = None) -> float:
    """Belo-Pereira (2015) Fig. 4 M_RH, read off the plot (piecewise linear)."""
    pts = list(_PAPER_RH_POINTS)
    if _paper_low(altitude_ft):
        pts[-1] = (97.0, 1.0)
    if rh_percent <= pts[0][0]:
        return 0.0
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if rh_percent <= x1:
            return y0 + (y1 - y0) * (rh_percent - x0) / (x1 - x0)
    return 1.0


def membership_clw_paper(clw_g_kg: float) -> float:
    """Belo-Pereira (2015) Fig. 4d: linear from 0 to 1 at 0.4 g/kg."""
    if clw_g_kg <= 0.0:
        return 0.0
    return min(1.0, clw_g_kg / _PAPER_CLW_FULL_G_KG)


def membership_vv_paper(omega_pa_s: float | None) -> float:
    """Belo-Pereira (2015) Fig. 4c, omega in Pa/s (negative = ascent).

    1 at ω ≤ −0.5, linear to 0 at ω = 0, linear to −0.4 at ω = +1, −0.4 beyond.
    ``None`` (no omega) is 0: neutral, neither ascent nor subsidence.
    """
    if omega_pa_s is None:
        return 0.0
    if omega_pa_s <= -0.5:
        return 1.0
    if omega_pa_s <= 0.0:
        return -omega_pa_s / 0.5
    if omega_pa_s <= 1.0:
        return -0.4 * omega_pa_s
    return -0.4


def paper_formulation(variant: str) -> str:
    """Which paper version a variant uses: ``sfipo`` (CLW) or ``sfip2`` (no CLW)."""
    return "sfip2" if variant.startswith("proxy") else "sfipo"


def glaciation_factor(clw_g_kg: float, icmr_g_kg: float, temperature_c: float | None = None) -> float:
    """Liquid fraction multiplier — delegates to ``icing_common.glaciation_factor``."""
    from weatherbrief.analysis.sounding.icing_common import glaciation_factor as _glac
    return _glac(clw_g_kg, icmr_g_kg, temperature_c)


# ── Per-level computation ────────────────────────────────────────────


def _cloud_cover_for_level(
    altitude_ft: float,
    nwp_cloud_low_pct: float | None,
    nwp_cloud_mid_pct: float | None,
    nwp_cloud_high_pct: float | None,
    nwp_cloud_diagnostics: NWPCloudDiagnostics | None = None,
    *,
    pressure_hpa: float | None = None,
) -> float:
    """Return altitude-aware NWP cloud cover % for a level.

    Delegates to ``icing_common.nwp_cloud_cover_at_altitude`` which checks
    **all** diagnostic layers (not just the ICAO band matching the altitude),
    correctly handling cross-band cloud layers.

    Unknown cover (``None``, #807) becomes 0.0 here, and that is deliberate
    rather than "missing read as clear": the only consumer is the proxy
    variant's ``membership_clw_proxy``, which takes ``max(sounding_score,
    nwp_score)``. A 0 NWP score contributes nothing to a max, so unknown cover
    falls back to the sounding (DD/RH) evidence alone — it neither invents
    cloud nor suppresses the cloud the sounding sees. The full variant ignores
    this value entirely (CLW drives it).
    """
    result = nwp_cloud_cover_at_altitude(
        altitude_ft, nwp_cloud_low_pct, nwp_cloud_mid_pct, nwp_cloud_high_pct,
        nwp_cloud_diagnostics=nwp_cloud_diagnostics,
        pressure_hpa=pressure_hpa,
    )
    return result or 0.0


def compute_sfip_level(
    temperature_c: float,
    rh_pct: float,
    dewpoint_depression_c: float,
    clw_g_kg: float | None,
    icmr_g_kg: float | None,
    omega_pa_s: float | None,
    cloud_cover_at_band: float,
    clw_interpolated: bool = False,
    mode: str | None = None,
    altitude_ft: float | None = None,
) -> tuple[float, float, str, str]:
    """Compute SFIP for a single pressure level.

    ``mode`` is ``legacy`` or ``paper``; ``None`` reads ``WB_SFIP``.
    ``altitude_ft`` (ft MSL) selects the paper curves' FL50 branch; None reads
    as above FL50. Legacy ignores it.

    Returns (sfip_raw, sfip_100, severity_str, variant_str).
    Temperature gating: legacy returns zeros outside [0, -25]°C; paper
    outside the paper's M_T range (+0.8 to -28 °C).

    Variant values:
      - ``"full"``: CLW from GRIB2, omega available
      - ``"full_no_vv"``: CLW from GRIB2 but omega unavailable (e.g. ICON)
      - ``"interp"``: CLW spatially interpolated from neighbors
      - ``"interp_no_vv"``: interpolated CLW, no omega
      - ``"proxy"``: no CLW data, uses DD+cloud proxy
      - ``"proxy_no_vv"``: proxy without omega
    """
    has_vv = omega_pa_s is not None
    if clw_g_kg is not None and clw_interpolated:
        variant = "interp" if has_vv else "interp_no_vv"
    elif clw_g_kg is not None:
        variant = "full" if has_vv else "full_no_vv"
    else:
        variant = "proxy" if has_vv else "proxy_no_vv"

    paper = (mode or sfip_mode()) == "paper"

    # Temperature gating
    if paper:
        if temperature_c >= 0.8 or temperature_c <= -28.0:
            return 0.0, 0.0, "NONE", variant
    elif temperature_c >= 0.0 or temperature_c < -25.0:
        return 0.0, 0.0, "NONE", variant

    # Cloud gating for full variant: no measured liquid water → no icing.
    # NOTE (#807): this is stricter than Ogimet-NWP, whose
    # ``icing_common.glaciation_factor`` floors CLW = 0 with ICMR > 0 at 0.8
    # above −10 °C on the "GFS under-reports grid-scale SLW" argument. Same
    # input, opposite outcome — a documented calibration divergence, not
    # re-tuned here. The glaciation floor below therefore only ever applies to
    # CLW > 0 (thin liquid in an ice-dominant mix).
    if clw_g_kg is not None and clw_g_kg <= 0:
        return 0.0, 0.0, "NONE", variant

    if paper:
        m_t = membership_temperature_paper(temperature_c, altitude_ft)
        m_rh = membership_rh_paper(rh_pct, altitude_ft)
        sfip_value = _paper_value(
            m_t, m_rh, clw_g_kg, icmr_g_kg, omega_pa_s, temperature_c, variant,
        )
        sfip_raw = max(0.0, min(1.0, sfip_value))
        sfip_100 = round(sfip_raw * 100.0, 1)
        severity = sfip_to_risk(sfip_100, variant=variant, mode="paper").value.upper()
        return sfip_raw, sfip_100, severity, variant

    m_t = membership_temperature(temperature_c)
    m_rh = membership_rh(rh_pct)

    # Legacy ω curve. Deliberately separate from ``membership_vv_paper``
    # (used by ``_paper_value``): the two formulations keep their own curves.
    m_vv = membership_vv(omega_pa_s)

    if clw_g_kg is not None:
        # Full variant (SFIP_O)
        m_clw = membership_clw(clw_g_kg)
        # Apply glaciation factor when ice data available
        if icmr_g_kg is not None and icmr_g_kg > 0:
            m_clw *= glaciation_factor(clw_g_kg, icmr_g_kg, temperature_c)
        sfip_value = (
            _W_T_FULL * m_t
            + _W_RH_FULL * m_rh
            + _W_CLW_FULL * m_clw
            + _W_VV_FULL * m_vv
        )
    else:
        # Legacy proxy variant (not the paper's SFIP4)
        m_clw_p = membership_clw_proxy(dewpoint_depression_c, rh_pct, cloud_cover_at_band)
        sfip_value = (
            _W_T_PROXY * m_t
            + _W_RH_PROXY * m_rh
            + _W_CLW_PROXY * m_clw_p
            + _W_VV_PROXY * m_vv
        )

    sfip_raw = max(0.0, min(1.0, sfip_value))
    sfip_100 = round(sfip_raw * 100.0, 1)
    severity = sfip_to_risk(sfip_100, mode="legacy").value.upper()

    return sfip_raw, sfip_100, severity, variant


def _paper_value(
    m_t: float,
    m_rh: float,
    clw_g_kg: float | None,
    icmr_g_kg: float | None,
    omega_pa_s: float | None,
    temperature_c: float,
    variant: str,
) -> float:
    """Belo-Pereira (2015) eq. 3: M_T multiplies the weighted sum."""
    form = paper_formulation(variant)
    if form == "sfip2":
        return m_t * m_rh
    if clw_g_kg is None:  # sfipo is the CLW formulation; explicit so -O keeps it
        raise ValueError(f"SFIPO variant {variant!r} needs cloud water")
    m_clw = membership_clw_paper(clw_g_kg)
    if icmr_g_kg is not None and icmr_g_kg > 0:
        m_clw *= glaciation_factor(clw_g_kg, icmr_g_kg, temperature_c)
    m_vv = membership_vv_paper(omega_pa_s)
    return m_t * (_P_O_RH * m_rh + _P_O_VV * m_vv + _P_O_CLW * m_clw)


# ── Whole grid, paper SFIPO (#1087) ──────────────────────────────────
#
# The NumPy twin of ``compute_sfip_level(mode="paper")`` for cells that carry
# cloud water (SFIPO), for the 3D Synoptic icing volume. Same curves, gates,
# glaciation factor, rounding and Table 7 thresholds; parity is tested cell by
# cell against the scalar (tests/test_sfip_grid.py). Change both together.

#: Severity codes of :func:`sfip_paper_grid`, in ``IcingRisk`` order.
SEVERITY_CODE: dict[IcingRisk, int] = {
    IcingRisk.NONE: 0, IcingRisk.LIGHT: 1, IcingRisk.MODERATE: 2, IcingRisk.SEVERE: 3,
}

# The curves below repeat the scalar ones operation for operation (not
# ``np.interp``, whose arithmetic differs in the last bit): a level whose
# score lands exactly on a threshold, such as 24.95, must round the same way.


def _paper_t_grid(t: np.ndarray, low: np.ndarray) -> np.ndarray:
    high_branch = np.where(
        t <= -4.5, 1.0, np.where(t <= 0.0, 0.2 + 0.8 * (-t) / 4.5, 0.2 * (0.8 - t) / 0.8),
    )
    low_branch = np.where(t <= 0.0, 1.0, (0.8 - t) / 0.8)
    m = np.where(t <= -12.0, (t + 28.0) / 16.0, np.where(low, low_branch, high_branch))
    return np.where((t >= 0.8) | (t <= -28.0), 0.0, m)


def _paper_rh_grid(rh: np.ndarray, low: np.ndarray) -> np.ndarray:
    def curve(pts):
        out = np.ones(rh.shape)
        # Last segment first, so each cell ends with its lowest matching one.
        for (x0, y0), (x1, y1) in reversed(list(zip(pts, pts[1:]))):
            out = np.where(rh <= x1, y0 + (y1 - y0) * (rh - x0) / (x1 - x0), out)
        return np.where(rh <= pts[0][0], 0.0, out)

    pts = list(_PAPER_RH_POINTS)
    return np.where(low, curve(pts[:-1] + [(97.0, 1.0)]), curve(pts))


def _paper_vv_grid(om: np.ndarray) -> np.ndarray:
    m = np.where(
        om <= -0.5, 1.0,
        np.where(om <= 0.0, -om / 0.5, np.where(om <= 1.0, -0.4 * om, -0.4)),
    )
    return np.where(np.isfinite(om), m, 0.0)


def sfip_paper_grid(
    temperature_c, rh_pct, clw_g_kg, icmr_g_kg=None, omega_pa_s=None, altitude_ft=None,
) -> tuple[np.ndarray, np.ndarray]:
    """Paper SFIPO on whole arrays: ``(sfip_100, severity code 0–3)``.

    Inputs broadcast together: temperature °C, RH %, cloud liquid and ice
    g/kg, omega Pa/s (negative = ascent), level altitude ft MSL (the FL50
    branch). ``None`` or NaN for ice, omega or altitude means "not known",
    as ``None`` does in the scalar (no glaciation factor, M_ω = 0, above FL50).
    NaN temperature, RH or cloud liquid scores 0 / NONE. The caller gates on
    cloud: here, as in the scalar, CLW ≤ 0 is NONE and T must lie in
    (−28, +0.8) °C.
    """

    t = np.asarray(temperature_c, np.float64)
    rh = np.asarray(rh_pct, np.float64)
    clw = np.asarray(clw_g_kg, np.float64)
    nan = np.nan
    ice = np.asarray(nan if icmr_g_kg is None else icmr_g_kg, np.float64)
    om = np.asarray(nan if omega_pa_s is None else omega_pa_s, np.float64)
    alt = np.asarray(nan if altitude_ft is None else altitude_ft, np.float64)
    t, rh, clw, ice, om, alt = np.broadcast_arrays(t, rh, clw, ice, om, alt)

    with np.errstate(invalid="ignore", divide="ignore"):
        low = alt <= _PAPER_LOW_FT  # NaN → False → above FL50
        m_t = _paper_t_grid(t, low)
        m_rh = _paper_rh_grid(rh, low)
        m_clw = np.where(clw <= 0.0, 0.0, np.minimum(1.0, clw / _PAPER_CLW_FULL_G_KG))
        has_ice = np.isfinite(ice) & (ice > 0)
        glac = glaciation_factor_grid(clw, np.where(has_ice, ice, 0.0), t)
        m_clw = np.where(has_ice, m_clw * glac, m_clw)
        m_vv = _paper_vv_grid(om)
        value = m_t * (_P_O_RH * m_rh + _P_O_VV * m_vv + _P_O_CLW * m_clw)
        raw = np.maximum(0.0, np.minimum(1.0, value))
        scored = (
            (t < 0.8) & (t > -28.0) & (clw > 0)
            & np.isfinite(t) & np.isfinite(rh) & np.isfinite(clw)
        )
    # Python's round (correctly rounded), as the scalar does; only on the
    # scored cells, a small share of a grid.
    sfip_100 = np.zeros(t.shape)
    idx = np.nonzero(scored)
    sfip_100[idx] = [round(v * 100.0, 1) for v in raw[idx].tolist()]
    light, moderate, severe = _PAPER_THRESHOLDS["sfipo"]
    severity = np.zeros(sfip_100.shape, dtype=np.uint8)
    severity[sfip_100 >= light] = SEVERITY_CODE[IcingRisk.LIGHT]
    severity[sfip_100 >= moderate] = SEVERITY_CODE[IcingRisk.MODERATE]
    severity[sfip_100 >= severe] = SEVERITY_CODE[IcingRisk.SEVERE]
    return sfip_100, severity


# ── Severity mapping ─────────────────────────────────────────────────


def sfip_to_risk(
    sfip_100: float, variant: str = "full", mode: str | None = None,
) -> IcingRisk:
    """Map SFIP 0–100 to IcingRisk.

    ``legacy``: one GA-tuned set (15 / 30 / 55) for every variant. ``paper``:
    the variant's Table 7 thresholds (``_PAPER_THRESHOLDS``). ``mode=None``
    reads ``WB_SFIP``.
    """
    if (mode or sfip_mode()) == "paper":
        light, moderate, severe = _PAPER_THRESHOLDS[paper_formulation(variant)]
        if severe is not None and sfip_100 >= severe:
            return IcingRisk.SEVERE
        if sfip_100 >= moderate:
            return IcingRisk.MODERATE
        if sfip_100 >= light:
            return IcingRisk.LIGHT
        return IcingRisk.NONE
    if sfip_100 >= _SFIP_MODERATE:
        return IcingRisk.SEVERE
    if sfip_100 >= _SFIP_LIGHT:
        return IcingRisk.MODERATE
    if sfip_100 >= _SFIP_NONE:
        return IcingRisk.LIGHT
    return IcingRisk.NONE


def _classify_icing_type(temperature_c: float) -> IcingType:
    """Classify icing type from dry-bulb temperature per SFIP literature.

    Uses dry-bulb thresholds from Belo-Pereira (2015) and Morcrette et al.
    (2019), which differ from the Ogimet wet-bulb thresholds in
    ``icing_common.classify_icing_type``.

    Thresholds (dry-bulb):
        CLEAR:  −3°C to 0°C
        MIXED: −10°C to −3°C
        RIME:  < −10°C
    """
    if -3.0 <= temperature_c < 0.8:  # paper mode scores up to +0.8 °C
        return IcingType.CLEAR
    if -10.0 <= temperature_c < -3.0:
        return IcingType.MIXED
    if temperature_c < -10.0:
        return IcingType.RIME
    return IcingType.NONE


# ── Zone builder ─────────────────────────────────────────────────────


def assess_sfip_zones(
    levels: list[DerivedLevel],
    dd_cloud_layers: list[EnhancedCloudLayer] | None = None,
    nwp_cloud_layers: list[EnhancedCloudLayer] | None = None,
    nwp_cloud_low_pct: float | None = None,
    nwp_cloud_mid_pct: float | None = None,
    nwp_cloud_high_pct: float | None = None,
    nwp_cloud_diagnostics: NWPCloudDiagnostics | None = None,
    mode: str | None = None,
) -> list[SfipZone]:
    """Compute SFIP at each level and group into icing zones.

    ``mode`` is ``legacy`` or ``paper``; ``None`` reads ``WB_SFIP`` once.

    Cloud gating per variant:
      - Full (CLW available): level must be within an NWP cloud layer
        (CLW is model output → gate by model cloud layers).  CLW <= 0
        is additionally gated out in compute_sfip_level.
      - Proxy (no CLW): level must be within a DD cloud layer
        (sounding-derived + NWP-filtered → same gray bands on cross-section).

    Stores per-level SFIP results on DerivedLevel objects.
    Returns list of SfipZone ordered by ascending altitude.
    """
    if not levels:
        return []

    dd_clouds = dd_cloud_layers or []
    nwp_clouds = nwp_cloud_layers or []
    mode = mode or sfip_mode()

    # Compute SFIP for each level
    sfip_levels: list[tuple[DerivedLevel, IcingType, IcingRisk, float]] = []

    for lv in levels:
        if lv.temperature_c is None or lv.altitude_ft is None:
            continue
        if lv.relative_humidity_pct is None or lv.dewpoint_depression_c is None:
            continue

        # Cloud layer gating: full → NWP layers, proxy → DD layers
        is_proxy = lv.cloud_liquid_water_g_kg is None
        if is_proxy and not is_in_cloud_layer(lv, dd_clouds):
            continue
        if not is_proxy and not is_in_cloud_layer(lv, nwp_clouds):
            continue

        cloud_cover = _cloud_cover_for_level(
            lv.altitude_ft, nwp_cloud_low_pct, nwp_cloud_mid_pct, nwp_cloud_high_pct,
            nwp_cloud_diagnostics=nwp_cloud_diagnostics,
            pressure_hpa=lv.pressure_hpa,
        )

        sfip_raw, sfip_100, severity, variant = compute_sfip_level(
            temperature_c=lv.temperature_c,
            rh_pct=lv.relative_humidity_pct,
            dewpoint_depression_c=lv.dewpoint_depression_c,
            clw_g_kg=lv.cloud_liquid_water_g_kg,
            icmr_g_kg=lv.ice_mixing_ratio_g_kg,
            omega_pa_s=lv.omega_pa_s,
            cloud_cover_at_band=cloud_cover,
            clw_interpolated=lv.clw_interpolated,
            mode=mode,
            altitude_ft=lv.altitude_ft,
        )

        # Store on level
        lv.sfip_raw = round(sfip_raw, 4)
        lv.sfip_100 = sfip_100
        lv.sfip_severity = severity
        lv.sfip_variant = variant

        if sfip_100 <= 0:
            continue

        risk = IcingRisk(severity.lower())
        if risk == IcingRisk.NONE:
            continue

        icing_type = _classify_icing_type(lv.temperature_c)
        sfip_levels.append((lv, icing_type, risk, sfip_100))

    if not sfip_levels:
        return []

    return group_icing_levels(sfip_levels, _build_sfip_zone, all_levels=levels)


def _build_sfip_zone(
    items: list[tuple[DerivedLevel, IcingType, IcingRisk, float]],
) -> SfipZone:
    """Build an SfipZone from a group of adjacent icing levels."""
    levels_in_zone = [lv for lv, _, _, _ in items]
    types = [t for _, t, _, _ in items]
    risks = [r for _, _, r, _ in items]
    sfip_values = [v for _, _, _, v in items]

    base = levels_in_zone[0]
    top = levels_in_zone[-1]

    base_ft = round(base.altitude_ft)
    top_ft = round(top.altitude_ft)

    # Expand thin zones (single pressure level) to minimum thickness — the same
    # treatment ``icing._build_zone_simple`` gives Ogimet zones. A zone spanning
    # one level would otherwise carry base_ft == top_ft, and a zero-height band
    # is invisible: the cross-section fills its polygon and nothing appears, so a
    # genuine MODERATE/SEVERE SFIP signal renders as blank sky. Single-level
    # zones are the common case, not the edge case, at ECMWF/GFS level spacing.
    base_ft, top_ft = (round(v) for v in widen_thin_layer(base_ft, top_ft))

    # Worst risk in zone
    risk_order = [IcingRisk.NONE, IcingRisk.LIGHT, IcingRisk.MODERATE, IcingRisk.SEVERE]
    worst_risk = max(risks, key=lambda r: risk_order.index(r))

    # Dominant icing type
    type_counts: dict[IcingType, int] = {}
    for t in types:
        type_counts[t] = type_counts.get(t, 0) + 1
    dominant_type = max(type_counts, key=type_counts.get)  # type: ignore[arg-type]

    # Mean values
    t_vals = [lv.temperature_c for lv in levels_in_zone if lv.temperature_c is not None]
    wb_vals = [lv.wet_bulb_c for lv in levels_in_zone if lv.wet_bulb_c is not None]
    rh_vals = [lv.relative_humidity_pct for lv in levels_in_zone if lv.relative_humidity_pct is not None]

    # Variant: use first level's variant (all levels in a zone should have same variant)
    variant = levels_in_zone[0].sfip_variant or "full"

    return SfipZone(
        base_ft=base_ft,
        top_ft=top_ft,
        base_pressure_hpa=base.pressure_hpa,
        top_pressure_hpa=top.pressure_hpa,
        risk=worst_risk,
        icing_type=dominant_type,
        mean_sfip_100=round(sum(sfip_values) / len(sfip_values), 1) if sfip_values else None,
        mean_temperature_c=round(sum(t_vals) / len(t_vals), 1) if t_vals else None,
        mean_wet_bulb_c=round(sum(wb_vals) / len(wb_vals), 1) if wb_vals else None,
        mean_rh_pct=round(sum(rh_vals) / len(rh_vals), 0) if rh_vals else None,
        variant=variant,
    )
