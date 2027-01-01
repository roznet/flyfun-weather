"""No realization channel → character UNKNOWN, never "none" (#1175 item 4).

UKV and AROME supply no showers, no native convective precip, no convective
cover, no cell base or top and no explicit method. A loaded point on either
could never read "realized", so before this fix the character card said "No
significant convective character" (GREEN) over air the model had no way to
describe (§51).
"""

from __future__ import annotations

from datetime import datetime

from weatherbrief.analysis.advisories import RouteContext
from weatherbrief.analysis.advisories.convective_character import (
    ConvectiveCharacterEvaluator,
    classify_route_character,
    resolve_character_params,
)
from weatherbrief.analysis.sounding.convective import (
    ConvCharPoint,
    classify_convective_character,
)
from weatherbrief.models import (
    AdvisoryStatus,
    ConvectiveAssessment,
    ConvectiveCharacter,
    ConvectiveRisk,
    NWPCloudDiagnostics,
    RoutePointAnalysis,
    SoundingAnalysis,
)

_MODEL = "ukmo"


def _ctx(soundings: list[SoundingAnalysis]) -> RouteContext:
    analyses = [
        RoutePointAnalysis(
            point_index=i, lat=52.0, lon=-1.0, distance_from_origin_nm=i * 20.0,
            interpolated_time=datetime(2026, 7, 1, 14, 0),
            forecast_hour=datetime(2026, 7, 1, 14, 0), track_deg=90.0,
            sounding={_MODEL: s},
        )
        for i, s in enumerate(soundings)
    ]
    return RouteContext(
        analyses=analyses, cross_sections=[], elevation=None, models=[_MODEL],
        cruise_altitude_ft=8000, flight_ceiling_ft=18000,
        total_distance_nm=(len(soundings) - 1) * 20.0,
    )


def _no_channel_point() -> SoundingAnalysis:
    """UKV shape: CAPE-graded HIGH, nothing that could show it firing."""
    conv = ConvectiveAssessment(
        risk_level=ConvectiveRisk.HIGH, cape_jkg=1500, method="nwp_cape_fallback",
    )
    return SoundingAnalysis(
        convective=conv, convective_thermo=conv, convective_nwp=conv,
        nwp_cloud_diagnostics=NWPCloudDiagnostics(convective_scheme_absent=True),
    )


def _quiet_native_point() -> SoundingAnalysis:
    """ECMWF shape: CAPE-loaded, the model's own convective precip reads 0."""
    conv = ConvectiveAssessment(risk_level=ConvectiveRisk.HIGH, cape_jkg=1500)
    return SoundingAnalysis(
        convective=conv, convective_thermo=conv, convective_nwp=conv,
        nwp_cloud_diagnostics=NWPCloudDiagnostics(convective_precip_mm_h=0.0),
    )


def _evaluate(ctx: RouteContext):
    params = {
        p.key: p.default for p in ConvectiveCharacterEvaluator.catalog_entry().parameters
    }
    return ConvectiveCharacterEvaluator.evaluate(ctx, params).per_model[0]


def test_no_channel_model_reads_unknown():
    ctx = _ctx([_no_channel_point()] * 6)
    band = classify_route_character(ctx, _MODEL, resolve_character_params(ctx))
    assert band is ConvectiveCharacter.UNKNOWN


def test_no_channel_card_abstains_instead_of_green():
    res = _evaluate(_ctx([_no_channel_point()] * 6))
    assert res.status == AdvisoryStatus.UNAVAILABLE
    assert "indeterminate" in res.detail.lower()


def test_quiet_native_channel_still_reads_none():
    ctx = _ctx([_quiet_native_point()] * 6)
    band = classify_route_character(ctx, _MODEL, resolve_character_params(ctx))
    assert band is ConvectiveCharacter.NONE
    assert _evaluate(ctx).status == AdvisoryStatus.GREEN


def test_classifier_needs_one_known_channel_to_say_none():
    def pt(known: bool) -> ConvCharPoint:
        return ConvCharPoint(
            is_convective=True, realized=False, embedded=False,
            k_index=None, total_totals=None, realization_known=known,
        )

    assert classify_convective_character([pt(False)] * 4) is ConvectiveCharacter.UNKNOWN
    assert classify_convective_character(
        [pt(False)] * 3 + [pt(True)]
    ) is ConvectiveCharacter.NONE


def test_non_convective_points_do_not_vote():
    # A quiet ECMWF-like point below the risk floor keeps the default True;
    # only the convective points decide whether any channel exists.
    quiet = ConvCharPoint(
        is_convective=False, realized=False, embedded=False,
        k_index=None, total_totals=None,
    )
    cell = ConvCharPoint(
        is_convective=True, realized=False, embedded=False,
        k_index=None, total_totals=None, realization_known=False,
    )
    assert classify_convective_character([quiet] * 5 + [cell]) is ConvectiveCharacter.UNKNOWN
