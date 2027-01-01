"""Convective RED needs MODERATE+ over the red share of the route (#1175 item 6).

§18: RED is MODERATE+ over 50 % of the route. The gate used the LOW-and-up
extent and capped only an all-LOW route, so 1 MODERATE + 5 LOW points of 10
graded RED. AMBER keeps the LOW-and-up extent; HIGH anywhere stays RED.
"""

from __future__ import annotations

from weatherbrief.models import AdvisoryStatus, ConvectiveRisk, SoundingAnalysis

from .test_convective_nwp_fallback import _ctx, _firing_native_track, _grade


def _quiet() -> SoundingAnalysis:
    return SoundingAnalysis()


def _route(*risks: ConvectiveRisk, n: int = 10) -> list[SoundingAnalysis]:
    pts = [_firing_native_track(r) for r in risks]
    return pts + [_quiet()] * (n - len(pts))


def test_one_moderate_and_five_low_is_amber():
    grade = _grade(_ctx(_route(ConvectiveRisk.MODERATE, *[ConvectiveRisk.LOW] * 5)))
    assert grade.extent.pct > 50
    assert grade.extent_mod.pct < 50
    assert grade.status == AdvisoryStatus.AMBER


def test_moderate_over_half_the_route_is_red():
    grade = _grade(_ctx(_route(*[ConvectiveRisk.MODERATE] * 6)))
    assert grade.status == AdvisoryStatus.RED


def test_all_low_route_stays_amber():
    grade = _grade(_ctx(_route(*[ConvectiveRisk.LOW] * 10)))
    assert grade.status == AdvisoryStatus.AMBER


def test_isolated_high_is_still_red():
    grade = _grade(_ctx(_route(ConvectiveRisk.HIGH, ConvectiveRisk.LOW)))
    assert grade.status == AdvisoryStatus.RED


def test_low_extent_still_sets_amber():
    # No MODERATE at all, LOW over a third of the route: AMBER, not GREEN.
    grade = _grade(_ctx(_route(*[ConvectiveRisk.LOW] * 4)))
    assert grade.status == AdvisoryStatus.AMBER
