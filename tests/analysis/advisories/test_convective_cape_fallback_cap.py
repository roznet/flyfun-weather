"""A model with no convection scheme is capped at AMBER too (#1175 item 3).

UKV and HRRR set ``convective_scheme_absent``, so ``assess_convective_nwp``
returns a CAPE grade (``method="nwp_cape_fallback"``) instead of ``None``. The
#568 marker ``convective_nwp_fallback`` therefore stays False, and before this
fix the §26 AMBER cap was skipped: one point with CAPE >= 1,000 J/kg graded
RED. The cap now keys on the method as well.
"""

from __future__ import annotations

from weatherbrief.analysis.sounding.convective import assess_convective_nwp
from weatherbrief.models import (
    AdvisoryStatus,
    ConvectiveAssessment,
    ConvectiveRisk,
    NWPCloudDiagnostics,
    SoundingAnalysis,
    ThermodynamicIndices,
)

from .test_convective_nwp_fallback import _ctx, _grade


def _ukv_like(cape: float) -> SoundingAnalysis:
    """A UKV-shaped point: no scheme, the NWP track graded on CAPE alone."""
    indices = ThermodynamicIndices(cape_surface_jkg=cape)
    diag = NWPCloudDiagnostics(convective_scheme_absent=True)
    nwp = assess_convective_nwp(indices, diag)
    assert nwp is not None and nwp.method == "nwp_cape_fallback"
    thermo = ConvectiveAssessment(
        risk_level=nwp.risk_level, cape_jkg=cape, base_ft=4000, top_ft=32000,
    )
    return SoundingAnalysis(
        convective=thermo, convective_thermo=thermo, convective_nwp=nwp,
        nwp_cloud_diagnostics=diag, indices=indices,
    )


def _quiet() -> SoundingAnalysis:
    return SoundingAnalysis()


def test_single_high_cape_fallback_point_is_amber_not_red():
    points = [_ukv_like(1400)] + [_quiet()] * 9
    s = points[0]
    assert s.convective_nwp.risk_level == ConvectiveRisk.HIGH
    grade = _grade(_ctx(points))
    assert grade.status == AdvisoryStatus.AMBER
    assert grade.worst_risk == ConvectiveRisk.MODERATE
    assert grade.dd_trigger_count == 1


def test_cape_fallback_over_the_whole_route_is_not_red():
    grade = _grade(_ctx([_ukv_like(1400)] * 6))
    assert grade.status == AdvisoryStatus.AMBER
    assert grade.dd_trigger_count == 6
    reasons = {c.reason_code for _, c in grade.region_cells if c is not None}
    assert reasons == {"dd_fallback"}


def test_cape_fallback_says_so_on_the_card():
    grade = _grade(_ctx([_ukv_like(1400)] * 6))
    assert grade.cross_check is not None
    assert "can never grade red" in grade.cross_check


def test_explicit_thermo_request_stays_uncapped():
    grade = _grade(_ctx([_ukv_like(1400)] * 6, convective_method="thermo"))
    assert grade.status == AdvisoryStatus.RED
    assert grade.worst_risk == ConvectiveRisk.HIGH
