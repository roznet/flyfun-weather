"""Cloud cells: phase and the icing proxy.

* **Phase** from ``clwc``/``ciwc``: none below 1e-6 kg/kg total condensate;
  liquid or ice when one share exceeds 90 %; mixed otherwise.
* **Icing proxy**: a cloud cell (``cc`` ≥ :data:`CLOUD_MIN_PCT`) with
  0 ≥ T ≥ −20 °C **and** liquid or mixed phase, i.e. supercooled liquid is
  present. The P0 band on temperature alone tinted almost all December
  mid-level cloud. Still a proxy: the route icing card stays the authority.

Stored per level as one byte: bits 0–1 phase, bit 2 icing proxy.

* **SFIP icing** (#1087, §99): the paper SFIPO severity (0 none, 1 light,
  2 moderate, 3 severe) of ``sfip.sfip_paper_grid``, the route's own
  formulation pinned to ``paper`` whatever ``WB_SFIP`` says, in cells with
  ``cc`` ≥ :data:`CLOUD_MIN_PCT`. Stored as ``icing_<p>`` next to the proxy
  bit, which stays for older readers.
"""

from __future__ import annotations

import logging

import numpy as np

from weatherbrief.analysis.sounding.sfip import sfip_paper_grid

logger = logging.getLogger(__name__)

_FT_PER_M = 3.28084

PHASE_NONE, PHASE_LIQUID, PHASE_ICE, PHASE_MIXED = 0, 1, 2, 3
CONDENSATE_MIN_KGKG = 1e-6
SINGLE_PHASE_SHARE = 0.9
ICING_T_MAX_C = 0.0
ICING_T_MIN_C = -20.0
# Cloud below this cover is not sent (the client draws from 30 % up).
CLOUD_MIN_PCT = 30.0
ICING_BIT = 1 << 2


def cloud_phase(clwc: np.ndarray | None, ciwc: np.ndarray | None) -> np.ndarray:
    """Phase code per cell (``PHASE_*``)."""
    if clwc is None and ciwc is None:
        raise ValueError("need clwc or ciwc")
    liq = np.nan_to_num(np.asarray(clwc if clwc is not None else 0.0, np.float64), nan=0.0)
    ice = np.nan_to_num(np.asarray(ciwc if ciwc is not None else 0.0, np.float64), nan=0.0)
    liq, ice = np.broadcast_arrays(np.maximum(liq, 0.0), np.maximum(ice, 0.0))
    total = liq + ice
    out = np.full(total.shape, PHASE_MIXED, dtype=np.uint8)
    with np.errstate(invalid="ignore", divide="ignore"):
        share = np.where(total > 0, liq / total, 0.0)
    out[share > SINGLE_PHASE_SHARE] = PHASE_LIQUID
    out[share < 1.0 - SINGLE_PHASE_SHARE] = PHASE_ICE
    out[total < CONDENSATE_MIN_KGKG] = PHASE_NONE
    return out


def icing_proxy(phase: np.ndarray, t_k: np.ndarray, cc_pct: np.ndarray) -> np.ndarray:
    """True where the proxy flags the cell."""
    t_c = np.asarray(t_k, np.float64) - 273.15
    with np.errstate(invalid="ignore"):
        return (
            (np.asarray(cc_pct) >= CLOUD_MIN_PCT)
            & (t_c <= ICING_T_MAX_C) & (t_c >= ICING_T_MIN_C)
            & ((phase == PHASE_LIQUID) | (phase == PHASE_MIXED))
        )


def phase_byte(phase: np.ndarray, icing: np.ndarray) -> np.ndarray:
    """The stored byte: phase in bits 0–1, icing in bit 2."""
    return (phase.astype(np.uint8) & 0b11) | np.where(icing, ICING_BIT, 0).astype(np.uint8)


def phase_on_cover(byte: np.ndarray, cc_pct: np.ndarray) -> np.ndarray:
    """The stored phase byte, nodata (NaN) where the cover is unknown.

    A cell with no model data (the Europe lattice's north-west corner, #1086,
    or ICON above 70.5°N) must read as nodata, not as "no cloud".
    """
    return np.where(np.isfinite(cc_pct), byte.astype(np.float64), np.nan)


def cloud_pct_for_scene(cc_frac: np.ndarray) -> np.ndarray:
    """Cover in %, 0 below the scene threshold (so it compresses away)."""
    pct = np.asarray(cc_frac, np.float64) * 100.0
    with np.errstate(invalid="ignore"):
        return np.where(pct >= CLOUD_MIN_PCT, pct, np.where(np.isfinite(pct), 0.0, np.nan))


def icing_severity(
    t_k: np.ndarray,
    rh_pct: np.ndarray | None,
    clwc_kgkg: np.ndarray | None,
    ciwc_kgkg: np.ndarray | None,
    omega_pa_s: np.ndarray | None,
    gh_m: np.ndarray,
    cc_pct: np.ndarray,
) -> np.ndarray:
    """SFIP-paper severity code per cell, NaN where the cover is unknown.

    The cloud gate is the cell's own cover (≥ :data:`CLOUD_MIN_PCT`), not the
    route's model cloud layers, which a grid does not have. Without ``r`` or
    ``clwc`` the level scores nothing (SFIPO needs both).
    """
    cc = np.asarray(cc_pct, np.float64)
    if rh_pct is None or clwc_kgkg is None:
        # Not silent: a level that lost ``r`` or ``clwc`` would otherwise draw
        # exactly like a clear level.
        logger.warning(
            "atmos3d icing: level missing %s, scoring it as no icing",
            " and ".join(n for n, a in (("r", rh_pct), ("clwc", clwc_kgkg)) if a is None),
        )
        return np.where(np.isfinite(cc), 0.0, np.nan)
    _, sev = sfip_paper_grid(
        np.asarray(t_k, np.float64) - 273.15,
        rh_pct,
        np.asarray(clwc_kgkg, np.float64) * 1000.0,
        None if ciwc_kgkg is None else np.asarray(ciwc_kgkg, np.float64) * 1000.0,
        omega_pa_s,
        np.asarray(gh_m, np.float64) * _FT_PER_M,
    )
    with np.errstate(invalid="ignore"):
        in_cloud = cc >= CLOUD_MIN_PCT
    return np.where(np.isfinite(cc), np.where(in_cloud, sev, 0).astype(np.float64), np.nan)
