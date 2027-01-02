"""The turbulence card's windy line (#1179, meteorology-decisions §114).

Strong wind low down at departure or arrival adds one line to the card, with
no colour: "likely bumpy below 3,500 ft on arrival (35 kt wind at 2,500 ft)".
"""

from __future__ import annotations

import dataclasses

import pytest

from weatherbrief.analysis.advisories import RouteContext
from weatherbrief.analysis.advisories._low_wind import read_end, wind_at
from weatherbrief.analysis.advisories.registry import evaluate_all
from weatherbrief.analysis.advisories.turbulence import TurbulenceEvaluator
from weatherbrief.analysis.sounding.vertical_motion import low_level_winds
from weatherbrief.models import (
    AdvisoryAggregation,
    AdvisoryStatus,
    CATRiskLayer,
    CATRiskLevel,
    DerivedLevel,
    LowWindLevel,
    RouteAdvisoryResult,
    RoutePointAnalysis,
    VerticalMotionAssessment,
    VerticalMotionClass,
)

from .conftest import _make_rpa, _make_sounding

N_POINTS = 10
SPACING_NM = 20.0


def _profile(ground_ft: float, wind_kt: float) -> list[LowWindLevel]:
    """Uniform wind from the ground up to 3,500 ft above it."""
    return [
        LowWindLevel(altitude_ft=ground_ft + h, wind_speed_kt=wind_kt)
        for h in (0, 1000, 2000, 3000, 3500)
    ]


def _vm(
    *,
    ground_ft: float | None = 500,
    wind_kt: float | None = None,
    low_winds: list[LowWindLevel] | None = None,
    mixed_layer_top_ft: float | None = None,
    cat_layers: list[CATRiskLayer] | None = None,
) -> VerticalMotionAssessment:
    if low_winds is None:
        low_winds = (
            _profile(ground_ft, wind_kt)
            if wind_kt is not None and ground_ft is not None else []
        )
    return VerticalMotionAssessment(
        classification=VerticalMotionClass.QUIESCENT,
        cat_risk_layers=cat_layers or [],
        mixed_layer_top_ft=mixed_layer_top_ft,
        model_surface_altitude_ft=ground_ft,
        low_winds=low_winds,
    )


def _ctx(
    dep: dict[str, VerticalMotionAssessment],
    arr: dict[str, VerticalMotionAssessment],
    *,
    mid: dict[str, VerticalMotionAssessment] | None = None,
    cruise_ft: int = 8000,
    locale: str | None = None,
) -> RouteContext:
    """A route whose first point is ``dep``, last ``arr``, calm in between."""
    models = list(dep)
    analyses: list[RoutePointAnalysis] = []
    for i in range(N_POINTS):
        if i == 0:
            vms = dep
        elif i == N_POINTS - 1:
            vms = arr
        else:
            vms = mid or {m: _vm(wind_kt=10) for m in models}
        analyses.append(_make_rpa(
            i, i * SPACING_NM,
            # A copy per point: a test may change one point only.
            sounding={
                m: _make_sounding(vertical_motion=vm.model_copy(deep=True))
                for m, vm in vms.items()
            },
        ))
    return RouteContext(
        analyses=analyses,
        cross_sections=[],
        elevation=None,
        models=models,
        cruise_altitude_ft=cruise_ft,
        flight_ceiling_ft=18000,
        total_distance_nm=(N_POINTS - 1) * SPACING_NM,
        locale=locale,
    )


def _params() -> dict[str, float]:
    return {p.key: p.default for p in TurbulenceEvaluator.catalog_entry().parameters}


def _eval(ctx: RouteContext) -> RouteAdvisoryResult:
    return TurbulenceEvaluator.evaluate(ctx, _params())


def _calm(**kw) -> VerticalMotionAssessment:
    return _vm(wind_kt=10, **kw)


# --- the threshold ------------------------------------------------------------


class TestThreshold:

    def test_29_kt_prints_nothing(self):
        r = _eval(_ctx({"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=29)}))
        assert r.aggregate_status == AdvisoryStatus.GREEN
        assert r.aggregate_detail == "Smooth ride expected"

    def test_30_kt_prints_the_line(self):
        r = _eval(_ctx({"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=30)}))
        assert r.aggregate_status == AdvisoryStatus.GREEN
        assert r.aggregate_detail == (
            "Mostly smooth ride expected, likely bumpy below 3,500 ft on arrival "
            "(30 kt wind at 2,500 ft)"
        )

    def test_29_6_rounds_to_30_and_prints(self):
        # The threshold reads the wind as printed, so the card never shows
        # "30 kt" without the line or the line with "29 kt".
        r = _eval(_ctx({"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=29.6)}))
        assert "30 kt wind" in r.aggregate_detail


# --- the place ----------------------------------------------------------------


class TestPlace:

    def test_departure_only(self):
        r = _eval(_ctx({"ecmwf": _vm(wind_kt=35)}, {"ecmwf": _calm()}))
        assert r.aggregate_detail == (
            "Mostly smooth ride expected, likely bumpy below 3,500 ft on departure "
            "(35 kt wind at 2,500 ft)"
        )

    def test_arrival_only(self):
        r = _eval(_ctx({"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=35)}))
        assert "on arrival (35 kt wind at 2,500 ft)" in r.aggregate_detail

    def test_both_same_height_quotes_the_stronger(self):
        r = _eval(_ctx({"ecmwf": _vm(wind_kt=32)}, {"ecmwf": _vm(wind_kt=41)}))
        assert r.aggregate_detail == (
            "Mostly smooth ride expected, likely bumpy below 3,500 ft on departure "
            "and arrival (41 kt wind at 2,500 ft)"
        )

    def test_both_different_heights_names_each(self):
        r = _eval(_ctx(
            {"ecmwf": _vm(wind_kt=32, ground_ft=500)},
            {"ecmwf": _vm(wind_kt=36, ground_ft=1500)},
        ))
        assert r.aggregate_detail == (
            "Mostly smooth ride expected, likely bumpy below 3,500 ft on departure "
            "and below 4,500 ft on arrival (36 kt wind at 3,500 ft)"
        )

    def test_the_middle_of_the_route_is_not_read(self):
        r = _eval(_ctx(
            {"ecmwf": _calm()}, {"ecmwf": _calm()},
            mid={"ecmwf": _vm(wind_kt=50)},
        ))
        assert r.aggregate_detail == "Smooth ride expected"


# --- the height after "below" -------------------------------------------------


class TestBandTop:

    def test_mixed_layer_top_missing_uses_3000_agl(self):
        r = _eval(_ctx({"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=35, mixed_layer_top_ft=None)}))
        assert "below 3,500 ft" in r.aggregate_detail

    def test_mixed_layer_top_below_3000_agl_uses_3000_agl(self):
        r = _eval(_ctx({"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=35, mixed_layer_top_ft=1800)}))
        assert "below 3,500 ft" in r.aggregate_detail

    def test_mixed_layer_top_above_3000_agl_is_used_rounded(self):
        # 5,180 ft rounds to the nearest 500 ft.
        r = _eval(_ctx({"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=35, mixed_layer_top_ft=5180)}))
        assert "below 5,000 ft on arrival" in r.aggregate_detail

    def test_high_elevation_field(self):
        # A 5,200 ft field: wind at 7,200 ft, band to 8,200 rounded 8,000.
        r = _eval(_ctx(
            {"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=35, ground_ft=5200)}, cruise_ft=10000,
        ))
        assert r.aggregate_detail == (
            "Mostly smooth ride expected, likely bumpy below 8,000 ft on arrival "
            "(35 kt wind at 7,200 ft)"
        )

    def test_high_elevation_field_puts_a_normal_cruise_in_it(self):
        # 8,000 ft is only 2,800 ft above that field: the cruise wind speaks.
        r = _eval(_ctx({"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=35, ground_ft=5200)}))
        assert r.aggregate_detail == (
            "Likely bumpy at cruise on arrival (35 kt wind at 8,000 ft)"
        )


# --- the cruise in the windy air ------------------------------------------------


class TestCruiseInIt:

    def test_low_cruise_in_strong_wind_is_never_mostly_smooth(self):
        r = _eval(_ctx({"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=35)}, cruise_ft=3000))
        assert r.aggregate_status == AdvisoryStatus.GREEN
        assert r.aggregate_detail == (
            "Likely bumpy at cruise on arrival (35 kt wind at 3,000 ft)"
        )
        assert "Mostly smooth" not in r.aggregate_detail

    def test_cruise_wind_strong_while_2000_agl_wind_is_not(self):
        # Wind grows with height: 20 kt at 2,000 ft above ground, 34 kt at a
        # 3,000 ft cruise (2,500 ft above the ground). The cruise wind speaks.
        levels = [
            LowWindLevel(altitude_ft=500, wind_speed_kt=10),
            LowWindLevel(altitude_ft=2500, wind_speed_kt=20),
            LowWindLevel(altitude_ft=3500, wind_speed_kt=48),
        ]
        r = _eval(_ctx(
            {"ecmwf": _calm()}, {"ecmwf": _vm(low_winds=levels)}, cruise_ft=3000,
        ))
        assert r.aggregate_detail == (
            "Likely bumpy at cruise on arrival (34 kt wind at 3,000 ft)"
        )

    def test_cruise_under_a_deep_mixed_layer(self):
        # Cruise 4,000 ft, 3,500 ft above ground, so no cruise wind is read,
        # but it sits under a 5,000 ft mixed layer top with 35 kt at 2,500 ft.
        r = _eval(_ctx(
            {"ecmwf": _calm()},
            {"ecmwf": _vm(wind_kt=35, mixed_layer_top_ft=5000)},
            cruise_ft=4000,
        ))
        assert r.aggregate_detail == (
            "Likely bumpy at cruise on arrival (35 kt wind at 2,500 ft)"
        )

    def test_cruise_above_the_band_is_mostly_smooth(self):
        r = _eval(_ctx({"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=35)}, cruise_ft=6000))
        assert r.aggregate_detail.startswith("Mostly smooth ride expected, ")


# --- the sentence with the other cases ----------------------------------------


def _cat(risk: CATRiskLevel) -> CATRiskLayer:
    return CATRiskLayer(base_ft=7000, top_ft=9000, risk=risk)


class TestSentenceCases:

    def test_green_with_a_light_extent_keeps_its_sentence(self):
        # Light CAT at cruise on one point: GREEN (under the 20 % bar).
        ctx = _ctx(
            {"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=35)},
            mid={"ecmwf": _calm()},
        )
        ctx.analyses[4].sounding["ecmwf"].vertical_motion.cat_risk_layers = [
            _cat(CATRiskLevel.LIGHT),
        ]
        r = _eval(ctx)
        assert r.aggregate_status == AdvisoryStatus.GREEN
        assert r.aggregate_detail.startswith("LIGHT over ")
        assert r.aggregate_detail.endswith(
            "; likely bumpy below 3,500 ft on arrival (35 kt wind at 2,500 ft)"
        )

    def test_amber_keeps_its_sentence_then_the_line(self):
        ctx = _ctx(
            {"ecmwf": _calm(cat_layers=[_cat(CATRiskLevel.MODERATE)])},
            {"ecmwf": _vm(wind_kt=35)},
            mid={"ecmwf": _calm(cat_layers=[_cat(CATRiskLevel.MODERATE)])},
        )
        r = _eval(ctx)
        assert r.aggregate_status in (AdvisoryStatus.AMBER, AdvisoryStatus.RED)
        assert r.aggregate_detail.startswith("MODERATE over ")
        assert "; likely bumpy below 3,500 ft on arrival" in r.aggregate_detail

    def test_red_keeps_its_sentence_then_the_line(self):
        ctx = _ctx(
            {"ecmwf": _calm(cat_layers=[_cat(CATRiskLevel.SEVERE)])},
            {"ecmwf": _vm(wind_kt=35)},
        )
        r = _eval(ctx)
        assert r.aggregate_status == AdvisoryStatus.RED
        assert r.aggregate_detail.startswith("Severe CAT over ")
        assert r.aggregate_detail.endswith("(35 kt wind at 2,500 ft)")

    def test_no_data_no_line(self):
        r = _eval(_ctx({"ecmwf": _vm(ground_ft=None)}, {"ecmwf": _vm(ground_ft=None)}))
        assert r.aggregate_detail == "Smooth ride expected"
        assert r.per_model[0].low_wind is not None
        assert r.per_model[0].low_wind.ends == []

    def test_unavailable_model_has_no_line(self):
        ctx = _ctx({"ecmwf": _vm(wind_kt=40)}, {"ecmwf": _vm(wind_kt=40)})
        for rpa in ctx.analyses:
            rpa.sounding["ecmwf"].vertical_motion = None
        r = _eval(ctx)
        assert r.aggregate_status == AdvisoryStatus.UNAVAILABLE
        assert r.aggregate_detail == "No data"

    @pytest.mark.parametrize("locale, expected", [
        ("fr", "Vol plutôt calme prévu, probablement agité sous 3,500 ft à l'arrivée "
               "(vent de 35 kt à 2,500 ft)"),
        ("de", "Überwiegend ruhiger Flug erwartet, wahrscheinlich unruhig unter 3,500 ft "
               "bei der Ankunft (35 kt Wind auf 2,500 ft)"),
        ("es", "Vuelo mayormente tranquilo previsto, probablemente movido por debajo de "
               "3,500 ft en la llegada (viento de 35 kt a 2,500 ft)"),
    ])
    def test_localised(self, locale, expected):
        ctx = _ctx({"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=35)}, locale=locale)
        assert _eval(ctx).aggregate_detail == expected

    @pytest.mark.parametrize("locale", ["fr", "de", "es"])
    def test_cruise_case_localised_and_capitalised(self, locale):
        ctx = _ctx(
            {"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=35)}, cruise_ft=3000, locale=locale,
        )
        detail = _eval(ctx).aggregate_detail
        assert detail[0].isupper()
        assert "35 kt" in detail


# --- models that disagree -------------------------------------------------------


class TestAcrossModels:

    def _three(self) -> RouteContext:
        return _ctx(
            {m: _calm() for m in ("ecmwf", "gfs", "icon_d2")},
            {"ecmwf": _vm(wind_kt=25), "gfs": _vm(wind_kt=32), "icon_d2": _vm(wind_kt=40)},
        )

    def test_majority_uses_the_middle_model(self):
        r = _eval(self._three())
        assert "(32 kt wind at 2,500 ft)" in r.aggregate_detail

    def test_majority_even_uses_the_lower_middle(self):
        ctx = _ctx(
            {m: _calm() for m in ("ecmwf", "gfs")},
            {"ecmwf": _vm(wind_kt=28), "gfs": _vm(wind_kt=35)},
        )
        r = _eval(ctx)
        assert r.aggregate_detail == "Smooth ride expected"
        # Each model's own row states its own wind.
        rows = {m.model: m.detail for m in r.per_model}
        assert rows["ecmwf"] == "Smooth ride expected"
        assert "(35 kt wind at 2,500 ft)" in rows["gfs"]

    def test_worst_case_uses_the_strongest(self):
        results = evaluate_all(
            self._three(), enabled_ids={"turbulence"},
            aggregation=AdvisoryAggregation.WORST,
        )
        (r,) = [x for x in results if x.advisory_id == "turbulence"]
        assert "(40 kt wind at 2,500 ft)" in r.aggregate_detail

    def test_reaggregation_switches_model(self):
        r = _eval(self._three())
        worst = RouteAdvisoryResult.from_per_model(
            r.advisory_id, r.per_model, r.parameters_used,
            aggregation=AdvisoryAggregation.WORST,
        )
        assert "(40 kt" in worst.aggregate_detail
        back = RouteAdvisoryResult.from_per_model(
            r.advisory_id, worst.per_model, r.parameters_used,
        )
        assert back.aggregate_detail == r.aggregate_detail

    def test_each_end_picks_its_own_middle_model(self):
        ctx = _ctx(
            {"ecmwf": _vm(wind_kt=36), "gfs": _vm(wind_kt=10), "icon_d2": _vm(wind_kt=31)},
            {"ecmwf": _vm(wind_kt=12), "gfs": _vm(wind_kt=33), "icon_d2": _vm(wind_kt=20)},
        )
        r = _eval(ctx)
        # dep: 10, 31, 36 -> 31 ; arr: 12, 20, 33 -> 20 (calm).
        assert r.aggregate_detail == (
            "Mostly smooth ride expected, likely bumpy below 3,500 ft on departure "
            "(31 kt wind at 2,500 ft)"
        )


# --- the grade never moves ------------------------------------------------------


def _strip(ctx: RouteContext) -> RouteContext:
    for rpa in ctx.analyses:
        for s in rpa.sounding.values():
            if s.vertical_motion is not None:
                s.vertical_motion.low_winds = []
    return ctx


class TestNoGradeChange:

    @pytest.mark.parametrize("build", [
        lambda: _ctx({"ecmwf": _vm(wind_kt=60)}, {"ecmwf": _vm(wind_kt=60)}),
        lambda: _ctx({"ecmwf": _vm(wind_kt=60)}, {"ecmwf": _vm(wind_kt=60)}, cruise_ft=2000),
        lambda: _ctx(
            {"ecmwf": _calm(cat_layers=[_cat(CATRiskLevel.MODERATE)])},
            {"ecmwf": _vm(wind_kt=45)},
            mid={"ecmwf": _calm(cat_layers=[_cat(CATRiskLevel.MODERATE)])},
        ),
        lambda: _ctx(
            {"ecmwf": _calm(cat_layers=[_cat(CATRiskLevel.SEVERE)])},
            {"ecmwf": _vm(wind_kt=45)},
        ),
    ])
    def test_status_and_extents_are_unchanged(self, build):
        with_line = _eval(build())
        without = _eval(_strip(build()))
        assert with_line.aggregate_detail != without.aggregate_detail
        assert with_line.aggregate_status == without.aggregate_status
        for a, b in zip(with_line.per_model, without.per_model):
            assert a.status == b.status
            assert a.affected_pct == b.affected_pct
            assert a.affected_mod_pct == b.affected_mod_pct


# --- a regrade of a stored briefing ---------------------------------------------


class TestRegrade:

    def test_stored_analyses_keep_the_line(self):
        ctx = _ctx({"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=35)})
        first = _eval(ctx)
        # What route_analyses.json keeps, read back the way a regrade does.
        stored = [
            RoutePointAnalysis.model_validate_json(rpa.model_dump_json())
            for rpa in ctx.analyses
        ]
        assert _eval(dataclasses.replace(ctx, analyses=stored)).aggregate_detail == first.aggregate_detail

    def test_stored_result_reaggregates_with_the_line(self):
        r = _eval(_ctx({"ecmwf": _calm()}, {"ecmwf": _vm(wind_kt=35)}))
        stored = RouteAdvisoryResult.model_validate_json(r.model_dump_json())
        again = RouteAdvisoryResult.from_per_model(
            stored.advisory_id, stored.per_model, stored.parameters_used,
        )
        assert again.aggregate_detail == r.aggregate_detail

    def test_old_briefing_without_low_winds_has_no_line(self):
        vm = VerticalMotionAssessment.model_validate({"classification": "quiescent"})
        assert vm.low_winds == []


# --- reading the wind -----------------------------------------------------------


class TestReading:

    def test_wind_at_interpolates_and_never_extrapolates(self):
        levels = [
            LowWindLevel(altitude_ft=1000, wind_speed_kt=10),
            LowWindLevel(altitude_ft=3000, wind_speed_kt=30),
        ]
        assert wind_at(levels, 2000) == pytest.approx(20)
        assert wind_at(levels, 999) is None
        assert wind_at(levels, 3001) is None
        assert wind_at([], 2000) is None

    def test_read_end_without_ground_is_none(self):
        assert read_end("arr", _profile(500, 40), None, None, 8000) is None

    def test_read_end_rounds_as_printed(self):
        r = read_end("dep", _profile(430, 34.6), 430, None, 8000)
        assert (r.wind_kt, r.wind_at_ft, r.band_top_ft) == (35, 2400, 3500)
        assert r.cruise_wind_kt is None and not r.cruise_in_band


def _level(p: int, alt: float, wind: float | None) -> DerivedLevel:
    return DerivedLevel(pressure_hpa=p, altitude_ft=alt, wind_speed_kt=wind)


class TestLowLevelWinds:

    def test_unknown_ground_stores_nothing(self):
        levels = [_level(1000, 300, 20), _level(925, 2500, 30)]
        assert low_level_winds(levels, None) == []

    def test_from_the_ground_to_3000_ft_above_it(self):
        levels = [
            _level(1000, 300, 10), _level(950, 1700, 20), _level(925, 2500, 25),
            _level(850, 4900, 35), _level(700, 10000, 50),
        ]
        out = low_level_winds(levels, 1200)
        # 1000 hPa is 900 ft under the ground: kept for interpolation. 850 hPa
        # is the first level 3,000 ft above the ground; 700 hPa is not kept.
        assert [lv.altitude_ft for lv in out] == [300, 1700, 2500, 4900]

    def test_a_deep_sub_surface_level_is_dropped(self):
        levels = [_level(1000, 300, 10), _level(850, 4900, 35), _level(700, 10000, 50)]
        out = low_level_winds(levels, 2500)
        assert [lv.altitude_ft for lv in out] == [4900, 10000]

    def test_levels_without_wind_are_skipped(self):
        levels = [_level(1000, 300, None), _level(925, 2500, 30), _level(850, 4900, 35)]
        out = low_level_winds(levels, 200)
        assert [lv.altitude_ft for lv in out] == [2500, 4900]
