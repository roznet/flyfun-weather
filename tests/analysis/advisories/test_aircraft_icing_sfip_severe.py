"""SFIP-paper as the default icing method, SFIP SEVERE not setting the colour (#1154).

meteorology-decisions §109. Covers the acceptance list of the issue: the card
grades SFIP SEVERE by the moderate rules, Ogimet SEVERE and SLD stay RED, the
solver prices SFIP SEVERE above moderate, the resolver sends a sounding without
model cloud water to Ogimet-NWP, card and digest resolve the same way, and an
unset profile resolves to ``sfip_nwp``.
"""

from __future__ import annotations

import dataclasses
import math
from datetime import datetime, timezone

import pytest

from weatherbrief.analysis.advisories import RouteContext
from weatherbrief.analysis.advisories.aircraft_icing import (
    _MODERATE_COST,
    _SFIP_SEVERE_COST,
    _Stretch,
    grade_aircraft_icing_model,
    grade_stretch,
    icing_cell_cost,
    resolve_aircraft_icing_params,
)
from weatherbrief.analysis.advisories.engine_methods import ENGINE_METHOD_DEFAULTS
from weatherbrief.analysis.advisories.vertical_profile import INF, CostModel, solve
from weatherbrief.analysis.sounding import analyze_sounding
from weatherbrief.digest.prompt_builder import _icing_risk_label
from weatherbrief.models import (
    AdvisoryStatus,
    AircraftEquipage,
    CloudCoverage,
    EnhancedCloudLayer,
    HourlyForecast,
    IcingRisk,
    IcingType,
    IcingZone,
    RoutePointAnalysis,
    SfipZone,
    SoundingAnalysis,
    ThermodynamicIndices,
)
from weatherbrief.models.analysis import PressureLevelData
from weatherbrief.tasks.advise import _resolve_analyses, resolve_waypoint_analyses

from .conftest import _make_elevation, _make_rpa

CRUISE = 8000
N_POINTS = 21  # 0..200 nm every 10 nm
FIKI = AircraftEquipage(known=True, fiki=True, ceiling_ft=20000)
NON_FIKI = AircraftEquipage(known=True, fiki=False, ceiling_ft=20000)

ESCAPE = 5000      # freezing level: escape below 4,500 ft, terrain 500 ft
NO_ESCAPE = 1000   # 500 ft escape is below terrain + 1,000


def _zone(risk=IcingRisk.SEVERE, kind=IcingType.MIXED, base=7000, top=9000, sld=False):
    return IcingZone(base_ft=base, top_ft=top, risk=risk, icing_type=kind, sld_risk=sld)


def _sounding(zones, *, fz=ESCAPE, method="sfip_nwp", fallback=False) -> SoundingAnalysis:
    """A resolved sounding: ``icing_zones`` already hold the graded method's zones."""
    return SoundingAnalysis(
        indices=ThermodynamicIndices(freezing_level_ft=fz),
        icing_zones=zones,
        icing_method_effective=method,
        icing_sfip_fallback=fallback,
    )


def _ctx(iced: dict[int, SoundingAnalysis], equipage) -> RouteContext:
    analyses = []
    for i in range(N_POINTS):
        sounding = iced.get(i) or SoundingAnalysis(
            indices=ThermodynamicIndices(freezing_level_ft=5000),
            icing_method_effective="sfip_nwp",
        )
        analyses.append(_make_rpa(i, i * 10.0, {"gfs": sounding}))
    return RouteContext(
        analyses=analyses, cross_sections=[], elevation=_make_elevation(500, 21, 200),
        models=["gfs"], cruise_altitude_ft=CRUISE, flight_ceiling_ft=18000,
        total_distance_nm=200.0, cruise_speed_ias_kt=120, equipage=equipage,
    )


def _grade(ctx):
    return grade_aircraft_icing_model(ctx, "gfs", resolve_aircraft_icing_params(ctx))


def _long_n(ctx) -> int:
    """Smallest number of 10 nm cells longer than the 5 min short limit."""
    per_cell = 10.0 / ctx.cruise_groundspeed_kt * 60.0
    return math.floor(5 / per_cell) + 1


def _stretch(start, n, zones, **kw):
    return {i: _sounding(zones, **kw) for i in range(start, start + n)}


# --- the card --------------------------------------------------------------


def test_severe_of_unknown_method_sets_the_colour():
    """SEVERE with no recorded method is never read as SFIP's: RED."""
    stretch = _Stretch(minutes=1.0, zones=[_zone()])
    assert stretch.severe_sets_colour and not stretch.severe_possible
    assert grade_stretch(stretch, True, {}) == (AdvisoryStatus.RED, "severe_icing")


@pytest.mark.parametrize("equipage", [FIKI, NON_FIKI])
def test_sfip_severe_short_with_escape_is_amber(equipage):
    g = _grade(_ctx(_stretch(5, 1, [_zone()]), equipage))
    assert g.status == AdvisoryStatus.AMBER
    assert g.worst_reason == "short_escape"
    assert "severe icing possible" in g.detail
    assert "cruise" in g.detail


@pytest.mark.parametrize("equipage", [FIKI, NON_FIKI])
def test_sfip_severe_long_without_escape_is_red(equipage):
    probe = _ctx({}, equipage)
    # Tops above the ceiling - 1,000 block the FIKI climb-out too.
    zones = [_zone(top=19500)]
    g = _grade(_ctx(_stretch(5, _long_n(probe), zones, fz=NO_ESCAPE), equipage))
    assert g.status == AdvisoryStatus.RED
    assert g.worst_reason == "long_no_escape"
    assert "severe icing possible" in g.detail


@pytest.mark.parametrize("equipage", [FIKI, NON_FIKI])
@pytest.mark.parametrize("method", ["ogimet_nwp", "ogimet_dd", "ieng_nwp", None])
def test_severe_from_other_methods_is_still_red(equipage, method):
    g = _grade(_ctx(_stretch(5, 1, [_zone()], method=method), equipage))
    assert g.status == AdvisoryStatus.RED
    assert g.worst_reason == "severe_icing"


@pytest.mark.parametrize("equipage", [FIKI, NON_FIKI])
def test_sld_from_sfip_is_still_red(equipage):
    zones = [_zone(risk=IcingRisk.LIGHT, kind=IcingType.RIME, sld=True)]
    g = _grade(_ctx(_stretch(5, 1, zones), equipage))
    assert g.status == AdvisoryStatus.RED
    assert g.worst_reason == "sld"


def test_one_ogimet_severe_point_in_an_sfip_stretch_sets_the_colour():
    iced = _stretch(5, 3, [_zone()])
    iced[6] = _sounding([_zone()], method="ogimet_nwp", fallback=True)
    g = _grade(_ctx(iced, FIKI))
    assert g.status == AdvisoryStatus.RED
    assert g.worst_reason == "severe_icing"


@pytest.mark.parametrize("loc", ["fr", "de", "es"])
def test_severe_possible_is_translated(loc):
    ctx = _ctx(_stretch(5, 1, [_zone()]), FIKI)
    g = _grade(dataclasses.replace(ctx, locale=loc))
    assert {"fr": "sévère possible", "de": "Vereisung möglich", "es": "posible engelamiento severo"}[loc] in g.detail


def test_card_says_where_it_graded_on_ogimet():
    everywhere = {
        i: _sounding([_zone(risk=IcingRisk.MODERATE)] if i == 5 else [], method="ogimet_nwp", fallback=True)
        for i in range(N_POINTS)
    }
    g = _grade(_ctx(everywhere, FIKI))
    assert "graded with Ogimet-NWP: this model gives no cloud water" in g.detail

    some = {5: _sounding([_zone(risk=IcingRisk.MODERATE)], method="ogimet_nwp", fallback=True)}
    g = _grade(_ctx(some, FIKI))
    assert "graded with Ogimet-NWP where this model gives no cloud water" in g.detail

    g = _grade(_ctx({5: _sounding([_zone(risk=IcingRisk.MODERATE)])}, FIKI))
    assert "Ogimet" not in g.detail


# --- the solver --------------------------------------------------------------


def test_cell_cost_prices_sfip_severe_above_moderate_for_fiki_only():
    sfip = _sounding([_zone()])
    ogimet = _sounding([_zone()], method="ogimet_nwp")
    moderate = _sounding([_zone(risk=IcingRisk.MODERATE)])
    assert icing_cell_cost(sfip, 8000, fiki=True) == _SFIP_SEVERE_COST
    assert _SFIP_SEVERE_COST > _MODERATE_COST == icing_cell_cost(moderate, 8000, fiki=True)
    assert icing_cell_cost(sfip, 8000, fiki=False) == INF  # moderate is a wall for non-FIKI
    assert icing_cell_cost(ogimet, 8000, fiki=True) == INF
    sld = _sounding([_zone(risk=IcingRisk.LIGHT, kind=IcingType.RIME, sld=True)])
    assert icing_cell_cost(sld, 8000, fiki=True) == INF


def test_solver_crosses_sfip_severe_only_when_nothing_cheaper():
    """Two bins: 4,000 ft and 8,000 ft, three points, preferred 8,000 ft."""
    sfip_at_8k = _sounding([_zone(base=7000, top=9000)])
    both = _sounding([_zone(base=7000, top=9000), _zone(risk=IcingRisk.MODERATE, base=3000, top=5000)])
    bins = [4000, 8000]

    def model(soundings):
        return CostModel(
            cost_field=[[icing_cell_cost(s, a, fiki=True) for a in bins] for s in soundings],
            distances_nm=[0.0, 10.0, 20.0], bin_altitudes_ft=bins,
        )

    # Moderate at 4,000 ft exists in the middle: the solver takes it.
    result = solve(model([sfip_at_8k, both, sfip_at_8k]), preferred_alt_ft=8000)
    assert 4000 in {s.alt_ft for s in result.segments}
    assert result.total_cost < _SFIP_SEVERE_COST
    # Only SFIP SEVERE in the middle (4,000 ft walled by an Ogimet SEVERE):
    # crossed, not a blockage.
    walled = _sounding([_zone(base=3000, top=5000)], method="ogimet_nwp")
    middle = SoundingAnalysis(
        indices=ThermodynamicIndices(freezing_level_ft=ESCAPE),
        icing_zones=[_zone(base=7000, top=9000)], icing_method_effective="sfip_nwp",
    )
    cm = CostModel(
        cost_field=[
            [INF, 0.0],
            [icing_cell_cost(walled, 4000, fiki=True), icing_cell_cost(middle, 8000, fiki=True)],
            [INF, 0.0],
        ],
        distances_nm=[0.0, 10.0, 20.0], bin_altitudes_ft=bins,
    )
    result = solve(cm, preferred_alt_ft=8000)
    assert {s.alt_ft for s in result.segments} == {8000}
    assert result.total_cost == _SFIP_SEVERE_COST


# --- the resolver ------------------------------------------------------------


ENVELOPE = [EnhancedCloudLayer(base_ft=4000, top_ft=10000, coverage=CloudCoverage.OVC)]
OGIMET = [IcingZone(base_ft=6000, top_ft=9000, risk=IcingRisk.LIGHT, icing_type=IcingType.RIME)]
SFIP = [SfipZone(base_ft=7000, top_ft=8000, risk=IcingRisk.SEVERE, icing_type=IcingType.MIXED)]


def _stored(cloud_water, envelope=ENVELOPE) -> SoundingAnalysis:
    return SoundingAnalysis(
        indices=ThermodynamicIndices(freezing_level_ft=5000),
        nwp_cloud_layers=envelope,
        icing_ogimet_nwp_zones=OGIMET,
        sfip_zones=SFIP,
        model_cloud_water=cloud_water,
    )


def _rpa(sounding) -> RoutePointAnalysis:
    now = datetime.now(timezone.utc)
    return RoutePointAnalysis(
        point_index=0, lat=48.0, lon=2.0, distance_from_origin_nm=0.0,
        interpolated_time=now, forecast_hour=now, track_deg=90.0,
        sounding={"ukmo": sounding},
    )


def _resolved(sounding, icing_method="sfip_nwp"):
    return _resolve_analyses([_rpa(sounding)], icing_method, None, None)[0].sounding["ukmo"]


def test_no_cloud_water_falls_back_to_ogimet_nwp():
    s = _resolved(_stored(False))
    assert s.icing_method_effective == "ogimet_nwp"
    assert s.icing_sfip_fallback is True
    assert [(z.base_ft, z.risk) for z in s.icing_zones] == [(6000, IcingRisk.LIGHT)]


@pytest.mark.parametrize("cloud_water", [True, None])
def test_cloud_water_or_old_pack_keeps_sfip(cloud_water):
    s = _resolved(_stored(cloud_water))
    assert s.icing_method_effective == "sfip_nwp"
    assert s.icing_sfip_fallback is False
    assert [(z.base_ft, z.risk) for z in s.icing_zones] == [(7000, IcingRisk.SEVERE)]


def test_no_cloud_water_and_no_envelope_keeps_sfip():
    s = _resolved(_stored(False, envelope=None))
    assert s.icing_method_effective == "sfip_nwp"
    assert s.icing_sfip_fallback is False


def test_explicit_ogimet_is_kept_and_never_marked_fallback():
    s = _resolved(_stored(False), icing_method="ogimet_nwp")
    assert s.icing_method_effective == "ogimet_nwp"
    assert s.icing_sfip_fallback is False
    s = _resolved(_stored(True), icing_method="ogimet_dd")
    assert s.icing_method_effective == "ogimet_dd"


def test_unset_profile_resolves_to_sfip():
    assert ENGINE_METHOD_DEFAULTS["icing_method"] == "sfip_nwp"
    assert _resolved(_stored(True), icing_method=None).icing_method_effective == "sfip_nwp"
    assert _resolved(_stored(False), icing_method=None).icing_method_effective == "ogimet_nwp"


@pytest.mark.parametrize("cloud_water", [True, False, None])
def test_card_and_digest_resolve_the_same_method(cloud_water):
    stored = _stored(cloud_water)
    card = _resolved(stored, icing_method=None)
    digest = resolve_waypoint_analyses(
        [_rpa(stored)], {"icing_method": "sfip_nwp", "cloud_source": "nwp", "convective_method": "nwp"},
    )[0].sounding["ukmo"]
    assert digest.icing_method_effective == card.icing_method_effective
    assert digest.icing_zones == card.icing_zones


def test_digest_prints_sfip_severe_as_possible():
    sfip = _resolved(_stored(True))
    assert _icing_risk_label(sfip, sfip.icing_zones[0]) == "severe-possible"
    ogimet = _sounding([_zone()], method="ogimet_nwp")
    assert _icing_risk_label(ogimet, ogimet.icing_zones[0]) == "severe"
    moderate = _sounding([_zone(risk=IcingRisk.MODERATE)])
    assert _icing_risk_label(moderate, moderate.icing_zones[0]) == "moderate"


# --- the analysis flag ---------------------------------------------------------


def _column(clw: float | None) -> list[PressureLevelData]:
    out = []
    for p in range(1000, 275, -25):
        h = 44330.8 * (1 - (p / 1013.25) ** 0.190263)
        in_cloud = 600 <= p <= 900
        out.append(PressureLevelData(
            pressure_hpa=p, geopotential_height_m=h, temperature_c=4.0 - 6.5 * h / 1000.0,
            relative_humidity_pct=99.0 if in_cloud else 55.0,
            wind_speed_kt=25.0, wind_direction_deg=260.0,
            cloud_liquid_water_kg_kg=(clw if in_cloud else 0.0) if clw is not None else None,
            cloud_area_fraction_pct=90.0 if in_cloud else 0.0,
        ))
    return out


@pytest.mark.parametrize(("clw", "expected"), [(2e-4, True), (None, False)])
def test_analysis_records_whether_the_model_gave_cloud_water(clw, expected):
    levels = _column(clw)
    hourly = HourlyForecast(
        time=datetime(2026, 12, 24, 12, tzinfo=timezone.utc), pressure_levels=levels,
        cape_jkg=0.0, surface_pressure_hpa=1010.0,
    )
    result = analyze_sounding(levels, hourly, model_key="ukmo")
    assert result.model_cloud_water is expected
