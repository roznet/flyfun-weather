"""The turbulence card's windy line: strong wind low down (#1179, §114).

The turbulence card grades shear between layers (Richardson) and leaves the
mixed air near the ground out on purpose (§25, §28). US pilot reports show
that the plain forecast wind at the aircraft's height says a lot there: at
35 kt and more below 3,000 ft above ground, piston aircraft reported moderate
or worse about 40 % of the time. So the card adds one line, with no colour:

    "Mostly smooth ride expected, likely bumpy below 3,500 ft on arrival
    (35 kt wind at 2,500 ft)"

Rule (issue #1179, agreed plan of 2027-01-02):

- The wind is the model's at 2,000 ft above its own ground, at departure and
  at arrival. Where the flight cruises below 3,000 ft above ground on those
  points, also the wind at the cruise level.
- Shown from 30 kt, one step only.
- The height after "below" is the higher of 3,000 ft above ground and the
  mixed layer top, as an altitude rounded to 500 ft.
- Models that disagree follow the profile's aggregation: majority speaks with
  the middle model at each end (the lower of the two middle ones when even),
  worst-case with the strongest wind. Each model's own row keeps its own wind.
- It never changes a grade.

The data is read from ``VerticalMotionAssessment.low_winds``, stored at
analysis time because ``derived_levels`` is not saved, so a regrade of a
stored briefing prints the same line.
"""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING

from weatherbrief.analysis.advisories.strings import adv_t
from weatherbrief.models import (
    AdvisoryAggregation,
    AirportEnd,
    LowWindClause,
    LowWindEnd,
    LowWindLevel,
)

if TYPE_CHECKING:
    from weatherbrief.analysis.advisories import RouteContext

logger = logging.getLogger(__name__)

# The line shows from ``LOW_WIND_SHOW_KT`` (30 kt, rounded as printed; the
# readings decide it in ``LowWindEnd``). One step: the plan rejected a lower
# "some bumps" tier at 20 kt (§114).
# Height of the wind that speaks, above the model's ground.
WIND_HEIGHT_AGL_FT = 2000.0
# The bumpy band reaches at least this far above the ground, higher when the
# mixed layer is deeper; a cruise below it also reads the wind at cruise.
BAND_MIN_AGL_FT = 3000.0


def _round_to(value: float, step: int) -> int:
    """Nearest multiple of ``step``, halves up (not banker's rounding)."""
    return int(step * math.floor(value / step + 0.5))


def wind_at(levels: list[LowWindLevel], altitude_ft: float) -> float | None:
    """The wind at ``altitude_ft``, linear in altitude between stored levels.

    None outside the stored levels: no extrapolation, above or below.
    """
    if not levels:
        return None
    for lo, hi in zip(levels, levels[1:]):
        if lo.altitude_ft <= altitude_ft <= hi.altitude_ft:
            span = hi.altitude_ft - lo.altitude_ft
            if span <= 0:
                return lo.wind_speed_kt
            frac = (altitude_ft - lo.altitude_ft) / span
            return lo.wind_speed_kt + frac * (hi.wind_speed_kt - lo.wind_speed_kt)
    if len(levels) == 1 and levels[0].altitude_ft == altitude_ft:
        return levels[0].wind_speed_kt
    return None


def read_end(
    end: AirportEnd,
    low_winds: list[LowWindLevel],
    ground_ft: float | None,
    mixed_layer_top_ft: float | None,
    cruise_ft: float,
) -> LowWindEnd | None:
    """One model's reading at one end of the route, or None without data.

    Returned whatever the speed: the cross-model step counts every model that
    has a wind, not only the windy ones.
    """
    if ground_ft is None or not low_winds:
        return None
    at_ft = ground_ft + WIND_HEIGHT_AGL_FT
    wind = wind_at(low_winds, at_ft)
    if wind is None:
        return None
    band_top = max(
        ground_ft + BAND_MIN_AGL_FT,
        mixed_layer_top_ft if mixed_layer_top_ft is not None else -math.inf,
    )
    band_top_ft = _round_to(band_top, 500)
    cruise_wind_kt: int | None = None
    cruise_at_ft: int | None = None
    if cruise_ft - ground_ft < BAND_MIN_AGL_FT:
        cw = wind_at(low_winds, cruise_ft)
        if cw is not None:
            cruise_wind_kt = round(cw)
            cruise_at_ft = _round_to(cruise_ft, 100)
        else:
            logger.debug(
                "low wind at %s: no wind at the %.0f ft cruise (stored levels %.0f to %.0f ft)",
                end, cruise_ft, low_winds[0].altitude_ft, low_winds[-1].altitude_ft,
            )
    return LowWindEnd(
        end=end,
        wind_kt=round(wind),
        wind_at_ft=_round_to(at_ft, 100),
        band_top_ft=band_top_ft,
        cruise_wind_kt=cruise_wind_kt,
        cruise_at_ft=cruise_at_ft,
        cruise_in_band=cruise_ft < band_top_ft,
    )


def read_model_ends(ctx: RouteContext, model: str) -> list[LowWindEnd]:
    """This model's readings at departure and arrival (those with data)."""
    if not ctx.analyses:
        return []
    points: list[tuple[AirportEnd, int]] = [("dep", 0)]
    if len(ctx.analyses) > 1:
        points.append(("arr", len(ctx.analyses) - 1))
    out: list[LowWindEnd] = []
    for end, idx in points:
        sounding = ctx.analyses[idx].sounding.get(model)
        vm = sounding.vertical_motion if sounding is not None else None
        if vm is None:
            continue
        reading = read_end(
            end, vm.low_winds, vm.model_surface_altitude_ft,
            vm.mixed_layer_top_ft, ctx.cruise_level_ft(idx),
        )
        if reading is not None:
            out.append(reading)
    return out


def consensus_ends(
    clauses: list[tuple[str, LowWindClause]],
    aggregation: AdvisoryAggregation,
) -> list[LowWindEnd]:
    """One reading per end across models, under the profile's aggregation.

    MAJORITY: the middle model by strength (the lower of the two middle ones
    when even); WORST: the strongest. The whole reading of the chosen model
    goes on, so its wind, heights and cruise agree with each other.
    """
    out: list[LowWindEnd] = []
    for end in ("dep", "arr"):
        readings = [r for _, c in clauses for r in c.ends if r.end == end]
        if not readings:
            continue
        # ``sorted`` is stable: equal strengths keep model order.
        ranked = sorted(readings, key=lambda r: r.strength_kt)
        if aggregation == AdvisoryAggregation.WORST:
            out.append(ranked[-1])
        else:
            out.append(ranked[(len(ranked) - 1) // 2])
    return out


def _place(ends: list[LowWindEnd], locale: str | None) -> str:
    names = {r.end for r in ends}
    if names == {"dep", "arr"}:
        return adv_t("turbulence.windy.place_both", locale)
    if names == {"dep"}:
        return adv_t("turbulence.windy.place_dep", locale)
    return adv_t("turbulence.windy.place_arr", locale)


def windy_part(
    ends: list[LowWindEnd], locale: str | None,
) -> tuple[str, bool] | None:
    """The bumpy part and whether the cruise itself is in it; None if calm."""
    windy = [r for r in ends if r.windy]
    if not windy:
        return None
    cruise = [r for r in windy if r.cruise_case]
    if cruise:
        top = max(cruise, key=lambda r: r.quoted[0])
        wind, at = top.quoted
        return adv_t(
            "turbulence.windy.cruise", locale,
            place=_place(cruise, locale), wind=wind, at=at,
        ), True
    top = max(windy, key=lambda r: r.quoted[0])
    wind, at = top.quoted
    tops = {r.band_top_ft for r in windy}
    if len(tops) == 1:
        return adv_t(
            "turbulence.windy.below", locale,
            top=windy[0].band_top_ft, place=_place(windy, locale), wind=wind, at=at,
        ), False
    by_end = {r.end: r.band_top_ft for r in windy}
    return adv_t(
        "turbulence.windy.below_split", locale,
        top_dep=by_end["dep"], top_arr=by_end["arr"], wind=wind, at=at,
    ), False


def render(clause: LowWindClause, ends: list[LowWindEnd]) -> tuple[str, bool]:
    """The card's sentence with the bumpy part, and whether it has one.

    - smooth base + windy below: "Mostly smooth ride expected, likely bumpy…"
    - the cruise itself in it: "Likely bumpy at cruise…", never "mostly smooth"
    - any other base: "<base>; likely bumpy…"
    """
    part = windy_part(ends, clause.locale)
    if part is None:
        return clause.base_detail, False
    text, at_cruise = part
    if clause.smooth:
        if at_cruise:
            return text[:1].upper() + text[1:], True
        return adv_t("turbulence.windy.smooth_with", clause.locale, part=text), True
    return adv_t(
        "turbulence.windy.with", clause.locale, detail=clause.base_detail, part=text,
    ), True
