"""Which GREEN cards stand out of "All clear" (#1179 part B).

The server decides, in ``RouteAdvisoryResult.stands_out``: a GREEN card shows
in full when at least one model is not GREEN (the web's older rule), or when
it has something to say (the windy line, moderate turbulence over a short
stretch, showers firing, en-route snow, possible frost).
"""

from __future__ import annotations

from datetime import datetime

import pytest

from weatherbrief.analysis.advisories import RouteContext
from weatherbrief.analysis.advisories.convective import ConvectiveEvaluator
from weatherbrief.analysis.advisories.enroute_precip import EnroutePrecipEvaluator
from weatherbrief.analysis.advisories.registry import evaluate_all
from weatherbrief.analysis.advisories.turbulence import TurbulenceEvaluator
from weatherbrief.models import (
    AdvisoryAggregation,
    AdvisoryStatus,
    CATRiskLayer,
    CATRiskLevel,
    ConvectiveRisk,
    ModelAdvisoryResult,
    PrecipIntensity,
    PrecipitationAssessment,
    PrecipPhase,
    RouteAdvisoryResult,
    RoutePointAnalysis,
    SoundingAnalysis,
    ThermodynamicIndices,
)

from .test_convective_nwp_fallback import _ctx as _conv_ctx
from .test_convective_nwp_fallback import _firing_native_track, _quiet_native_track
from .test_turbulence_windy import _calm, _ctx as _turb_ctx, _vm


def _params(evaluator) -> dict[str, float]:
    return {p.key: p.default for p in evaluator.catalog_entry().parameters}


def _row(model: str, status: AdvisoryStatus, notable: bool = False) -> ModelAdvisoryResult:
    r = ModelAdvisoryResult.build(
        model=model, status=status, detail="x", affected=0, total=1,
        total_distance_nm=100,
    )
    r.notable = notable
    return r


class TestRule:

    def test_unanimous_green_stays_in_all_clear(self):
        r = RouteAdvisoryResult.from_per_model("x", [
            _row("ecmwf", AdvisoryStatus.GREEN), _row("gfs", AdvisoryStatus.GREEN),
        ], {})
        assert r.stands_out is False

    @pytest.mark.parametrize("other", [
        AdvisoryStatus.AMBER, AdvisoryStatus.RED, AdvisoryStatus.UNAVAILABLE,
    ])
    def test_a_model_not_green_stands_out(self, other):
        # Exactly the web's older ``green-mixed`` rule: any model not GREEN.
        r = RouteAdvisoryResult.from_per_model("x", [
            _row("ecmwf", AdvisoryStatus.GREEN), _row("gfs", AdvisoryStatus.GREEN),
            _row("icon", other),
        ], {})
        assert r.aggregate_status == AdvisoryStatus.GREEN
        assert r.stands_out is True

    def test_the_representatives_note_stands_out(self):
        r = RouteAdvisoryResult.from_per_model("x", [
            _row("ecmwf", AdvisoryStatus.GREEN, notable=True),
        ], {})
        assert r.stands_out is True

    def test_not_green_is_false(self):
        r = RouteAdvisoryResult.from_per_model("x", [_row("ecmwf", AdvisoryStatus.AMBER)], {})
        assert r.stands_out is False

    def test_old_results_have_none(self):
        r = RouteAdvisoryResult.model_validate({
            "advisory_id": "x", "aggregate_status": "green",
        })
        assert r.stands_out is None

    def test_survives_worst_case_reaggregation(self):
        base = RouteAdvisoryResult.from_per_model("x", [
            _row("ecmwf", AdvisoryStatus.GREEN, notable=True),
        ], {})
        again = RouteAdvisoryResult.from_per_model(
            "x", base.per_model, {}, aggregation=AdvisoryAggregation.WORST,
        )
        assert again.stands_out is True


# --- turbulence -----------------------------------------------------------------


def _cat(risk: CATRiskLevel) -> CATRiskLayer:
    return CATRiskLayer(base_ft=7000, top_ft=9000, risk=risk)


def _turb(ctx: RouteContext) -> RouteAdvisoryResult:
    return TurbulenceEvaluator.evaluate(ctx, _params(TurbulenceEvaluator))


class TestTurbulence:

    def test_windy_line_stands_out(self):
        r = _turb(_turb_ctx({"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=35)}))
        assert r.aggregate_status == AdvisoryStatus.GREEN
        assert r.stands_out is True

    def test_windy_row_of_a_minority_model_does_not(self):
        # 28 and 35 kt: the aggregate prints no line, so nothing stands out.
        r = _turb(_turb_ctx(
            {m: _calm() for m in ("ecmwf", "gfs")},
            {"ecmwf": _vm(wind_kt=28), "gfs": _vm(wind_kt=35)},
        ))
        assert r.stands_out is False

    def test_smooth_stays(self):
        r = _turb(_turb_ctx({"ecmwf": _calm()}, {"ecmwf": _calm()}))
        assert r.stands_out is False

    def _one_point(self, risk: CATRiskLevel) -> RouteAdvisoryResult:
        ctx = _turb_ctx({"ecmwf": _calm()}, {"ecmwf": _calm()})
        ctx.analyses[4].sounding["ecmwf"].vertical_motion.cat_risk_layers = [_cat(risk)]
        return _turb(ctx)

    def test_moderate_over_a_short_stretch_stands_out(self):
        r = self._one_point(CATRiskLevel.MODERATE)
        assert r.aggregate_status == AdvisoryStatus.GREEN
        assert r.stands_out is True

    def test_light_over_a_short_stretch_stays(self):
        r = self._one_point(CATRiskLevel.LIGHT)
        assert r.aggregate_status == AdvisoryStatus.GREEN
        assert r.stands_out is False


# --- convective -----------------------------------------------------------------


class TestConvective:

    def test_showers_firing_stands_out(self):
        pts = [_firing_native_track(ConvectiveRisk.LOW)] + [
            _quiet_native_track(ConvectiveRisk.NONE) for _ in range(29)
        ]
        r = ConvectiveEvaluator.evaluate(_conv_ctx(pts), _params(ConvectiveEvaluator))
        assert r.aggregate_status == AdvisoryStatus.GREEN
        assert "firing" in r.aggregate_detail
        assert r.stands_out is True

    def test_quiet_route_stays(self):
        r = ConvectiveEvaluator.evaluate(
            _conv_ctx([_quiet_native_track(ConvectiveRisk.NONE) for _ in range(10)]), _params(ConvectiveEvaluator),
        )
        assert r.stands_out is False


# --- en-route precipitation ---------------------------------------------------


def _precip_ctx(n: int, wet: dict[int, tuple[PrecipPhase, PrecipIntensity]]) -> RouteContext:
    analyses = []
    for i in range(n):
        phase, intensity = wet.get(i, (PrecipPhase.DRY, PrecipIntensity.NONE))
        analyses.append(RoutePointAnalysis(
            point_index=i, lat=48.0, lon=2.0 + i * 0.1,
            distance_from_origin_nm=i * 5.0,
            interpolated_time=datetime(2026, 3, 1, 10, 0),
            forecast_hour=datetime(2026, 3, 1, 9, 0),
            track_deg=90.0,
            sounding={"gfs": SoundingAnalysis(
                indices=ThermodynamicIndices(),
                precipitation=PrecipitationAssessment(
                    surface_phase=phase, surface_intensity=intensity,
                ),
            )},
        ))
    return RouteContext(
        analyses=analyses, cross_sections=[], elevation=None, models=["gfs"],
        cruise_altitude_ft=8000, flight_ceiling_ft=18000,
        total_distance_nm=(n - 1) * 5.0,
    )


class TestEnroutePrecip:

    def test_a_little_snow_stands_out(self):
        ctx = _precip_ctx(40, {20: (PrecipPhase.SNOW, PrecipIntensity.LIGHT)})
        r = EnroutePrecipEvaluator.evaluate(ctx, _params(EnroutePrecipEvaluator))
        assert r.aggregate_status == AdvisoryStatus.GREEN
        assert "now" in r.aggregate_detail  # "Snow over ..."
        assert r.stands_out is True

    def test_light_rain_stays(self):
        ctx = _precip_ctx(40, {i: (PrecipPhase.RAIN, PrecipIntensity.LIGHT) for i in range(5)})
        r = EnroutePrecipEvaluator.evaluate(ctx, _params(EnroutePrecipEvaluator))
        assert r.aggregate_status == AdvisoryStatus.GREEN
        assert r.stands_out is False

    def test_moderate_rain_over_a_short_stretch_stays(self):
        ctx = _precip_ctx(40, {20: (PrecipPhase.RAIN, PrecipIntensity.MODERATE)})
        r = EnroutePrecipEvaluator.evaluate(ctx, _params(EnroutePrecipEvaluator))
        assert r.aggregate_status == AdvisoryStatus.GREEN
        assert r.stands_out is False


# --- every card gets the field ------------------------------------------------


def test_every_green_card_from_evaluate_all_says_yes_or_no(clear_context):
    for r in evaluate_all(clear_context):
        if r.aggregate_status == AdvisoryStatus.GREEN:
            assert r.stands_out is not None, r.advisory_id
