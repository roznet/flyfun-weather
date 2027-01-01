"""Icing in the corridor across the route (#1137).

The corridor cloud (:mod:`weatherbrief.analysis.cloud_corridor`, #1131) shows
the most cloud on a line across the track. This module does the same for
icing, with the two NWP icing methods the cross-section draws by default:
Ogimet-NWP and SFIP.

How, per route point and model:

1. The decode kept, at every sample of the line, the icing inputs of each
   level where icing is possible (temperature, humidity, cloud water, ice,
   omega, cover; ``cloud_corridor.pack_samples``).
2. Each sample gets its own sounding: the route's column (heights, wind,
   everything else) with the sample's values swapped in
   (:func:`sample_levels`), and the existing functions run on it
   (:func:`sample_icing`) with the route's CAPE, so a formula change applies
   here too. The route point itself is the middle sample; its result is the
   route's own icing, never recomputed.
3. Per level: the worst risk among the samples, and the shares of samples at
   light or more and moderate or more (:func:`build_corridor_icing`). Risks
   are only ever compared level by level, sample by sample, so no value of
   one sample is combined with another's (no icing that exists nowhere).
4. Consecutive levels with icing make one band, as zones do, so a band on
   the route alone is exactly the route's zone.

Display only, like the corridor cloud: the result lives on
``RoutePointAnalysis.corridor_icing``, outside ``SoundingAnalysis``, and no
advisory, grade or digest reads it.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, NamedTuple

import numpy as np

from weatherbrief.analysis.cloud_corridor import MIN_VALID_SHARE, MISSING

if TYPE_CHECKING:
    from weatherbrief.analysis.cloud_corridor import CorridorSampleStore, CorridorStore
    from weatherbrief.analysis.sounding.prepare import PreparedProfile
    from weatherbrief.models.analysis import (
        CorridorIcing,
        CorridorIcingBand,
        DerivedLevel,
        EnhancedCloudLayer,
        HourlyForecast,
        PressureLevelData,
        SoundingAnalysis,
    )

logger = logging.getLogger(__name__)

# Opacity floor of a graded band, by its risk: a light band seen in one sample
# in fifteen is faint, a moderate or severe one stays clearly visible.
GRADED_FLOOR_LIGHT = 0.25
GRADED_FLOOR_MODERATE = 0.6

_RISK_ORDER = ("none", "light", "moderate", "severe")


def _rank(risk) -> int:
    value = getattr(risk, "value", risk)
    return _RISK_ORDER.index(value) if value in _RISK_ORDER else 0


def sample_levels(
    route_levels: Sequence[PressureLevelData],
    samples: CorridorSampleStore,
    hour_index: int,
    point_index: int,
    sample_index: int,
) -> tuple[list[PressureLevelData], set[int]]:
    """The route's column with one sample's icing inputs swapped in.

    Returns the levels and the pressures where the sample is known. A level
    the sample has no value for (outside the model grid, not stored) keeps the
    route's values and is left out of the known set: unknown, never clear. A
    level stored as clear (no cloud, or colder than -40 C) gets the sample's
    cover and no condensate, which no icing method can turn into icing.
    """
    from weatherbrief.fetch.grib.decode import magnus_dewpoint_c

    col = {p: j for j, p in enumerate(samples.levels_hpa)}
    cover = samples.cover_pct[hour_index, point_index, sample_index]
    temp = samples.temperature_c[hour_index, point_index, sample_index]
    rh = samples.rh_pct[hour_index, point_index, sample_index]
    clw = samples.clw_g_kg[hour_index, point_index, sample_index]
    ice = samples.ice_g_kg[hour_index, point_index, sample_index]
    omega = samples.omega_pa_s[hour_index, point_index, sample_index]

    out: list[PressureLevelData] = []
    known: set[int] = set()
    for lv in route_levels:
        j = col.get(int(lv.pressure_hpa))
        if j is None or int(cover[j]) == MISSING:
            out.append(lv)
            continue
        known.add(int(lv.pressure_hpa))
        t = float(temp[j])
        if not math.isfinite(t):
            # Clear here: no condensate, where the model has condensate at all.
            out.append(lv.model_copy(update={
                "cloud_area_fraction_pct": float(cover[j]),
                "cloud_liquid_water_kg_kg": 0.0 if lv.cloud_liquid_water_kg_kg is not None else None,
                "ice_mixing_ratio_kg_kg": 0.0 if lv.ice_mixing_ratio_kg_kg is not None else None,
                "clw_interpolated": False,
            }))
            continue
        rh_v = float(rh[j])
        om = float(omega[j])
        c_w = float(clw[j])
        c_i = float(ice[j])
        out.append(lv.model_copy(update={
            "temperature_c": t,
            "relative_humidity_pct": rh_v,
            "dewpoint_c": magnus_dewpoint_c(t, rh_v),
            "cloud_area_fraction_pct": float(cover[j]),
            "cloud_liquid_water_kg_kg": c_w / 1000.0 if math.isfinite(c_w) else None,
            "ice_mixing_ratio_kg_kg": c_i / 1000.0 if math.isfinite(c_i) else None,
            "vertical_velocity_pa_s": om if math.isfinite(om) else None,
            "clw_interpolated": False,
        }))
    return out, known


class _Column(NamedTuple):
    """One sample's sounding, ready for the icing methods."""

    levels: list[PressureLevelData]
    profile: PreparedProfile
    derived: list[DerivedLevel]
    dd_layers: list[EnhancedCloudLayer]


def _start_column(
    levels: list[PressureLevelData], hourly: HourlyForecast, route: SoundingAnalysis,
) -> _Column | None:
    """The steps before the wet bulb, or None when the column has too few levels."""
    from weatherbrief.analysis.sounding.clouds import detect_cloud_layers
    from weatherbrief.analysis.sounding.prepare import prepare_profile
    from weatherbrief.analysis.sounding.thermodynamics import compute_derived_levels_core

    profile = prepare_profile(levels, hourly)
    if profile is None:
        return None
    derived = compute_derived_levels_core(profile)
    dd_layers = detect_cloud_layers(
        derived, lcl_altitude_ft=route.indices.lcl_altitude_ft if route.indices else None,
    )
    return _Column(levels, profile, derived, dd_layers)


def sample_icing(
    levels: list[PressureLevelData],
    hourly: HourlyForecast,
    route: SoundingAnalysis,
    *,
    on_route: bool,
    icing_severity_enhance: bool = False,
):
    """Ogimet-NWP and SFIP zones of one column, with the route's CAPE.

    The same steps and functions as ``analyze_sounding`` for these two
    methods. ``on_route`` passes the route's own band covers and cloud
    diagnostics; a sample off the route has neither (they are single values
    for the route point's column), so Ogimet-NWP scales by the sample's own
    deck cover there (``icing._level_nwp_cover_pct``). Returns
    ``(ogimet_nwp_zones, sfip_zones)``, or None when the column cannot be
    analysed.
    """
    return samples_icing(
        [levels], hourly, route,
        on_route=on_route, icing_severity_enhance=icing_severity_enhance,
    )[0]


def samples_icing(
    columns: Sequence[list[PressureLevelData]],
    hourly: HourlyForecast,
    route: SoundingAnalysis,
    *,
    on_route: bool,
    icing_severity_enhance: bool = False,
) -> list:
    """:func:`sample_icing` for several columns of one route point.

    The wet bulb and RH of all columns go through MetPy in one call: its cost
    is mostly per call, and one call per sample made this most of the
    analysis time of a briefing.
    """
    from weatherbrief.analysis.sounding.thermodynamics import enrich_icing_levels_batch

    started = [_start_column(levels, hourly, route) for levels in columns]
    enrich_icing_levels_batch([(c.profile, c.derived) for c in started if c is not None])
    return [
        None if c is None else _finish_column(
            c, hourly, route, on_route=on_route, icing_severity_enhance=icing_severity_enhance,
        )
        for c in started
    ]


def _finish_column(
    column: _Column,
    hourly: HourlyForecast,
    route: SoundingAnalysis,
    *,
    on_route: bool,
    icing_severity_enhance: bool,
):
    """``(ogimet_nwp_zones, sfip_zones)`` of a column with its wet bulb filled in."""
    from weatherbrief.analysis.sounding import _enrich_lwc
    from weatherbrief.analysis.sounding.clouds import (
        build_nwp_cloud_layers,
        enrich_cloud_top_uncertainty,
    )
    from weatherbrief.analysis.sounding.convective import effective_cape
    from weatherbrief.analysis.sounding.icing import (
        SeverityEnhanceInputs,
        assess_icing_zones_ogimet_nwp,
    )
    from weatherbrief.analysis.sounding.prepare import levels_above_ground
    from weatherbrief.analysis.sounding.sfip import assess_sfip_zones

    levels, _, derived, dd_layers = column
    indices = route.indices
    _enrich_lwc(derived, levels)
    eff_cape = effective_cape(indices) if indices else None
    if indices is not None:
        enrich_cloud_top_uncertainty(dd_layers, indices, eff_cape)

    if on_route:
        low, mid, high = hourly.cloud_cover_low_pct, hourly.cloud_cover_mid_pct, hourly.cloud_cover_high_pct
        diag = hourly.nwp_cloud_diagnostics
    else:
        low = mid = high = None
        diag = None
    nwp_layers = build_nwp_cloud_layers(
        nwp_cloud_diagnostics=diag,
        nwp_cloud_low_pct=low, nwp_cloud_mid_pct=mid, nwp_cloud_high_pct=high,
        pressure_levels=levels_above_ground(levels, hourly),
        dd_cloud_layers=list(dd_layers),
    )
    sfip = assess_sfip_zones(
        derived,
        dd_cloud_layers=list(dd_layers),
        nwp_cloud_layers=nwp_layers or [],
        nwp_cloud_low_pct=low, nwp_cloud_mid_pct=mid, nwp_cloud_high_pct=high,
        nwp_cloud_diagnostics=diag,
    )
    enhance = (
        SeverityEnhanceInputs(
            precipitable_water_mm=indices.precipitable_water_mm if indices else None,
            nwp_cloud_low_pct=low, nwp_cloud_mid_pct=mid, nwp_cloud_high_pct=high,
            nwp_cloud_diagnostics=diag,
            nwp_cloud_layers=nwp_layers,
        )
        if icing_severity_enhance else None
    )
    ogimet = assess_icing_zones_ogimet_nwp(
        derived, nwp_layers, cape_jkg=eff_cape,
        nwp_cloud_low_pct=low, nwp_cloud_mid_pct=mid, nwp_cloud_high_pct=high,
        nwp_cloud_diagnostics=diag,
        severity_enhance=enhance,
    )
    return ogimet, sfip


def _level_risks(zones, levels) -> list[tuple[int, str | None]]:
    """``(rank, icing_type)`` per derived level from the zone holding it.

    Membership is by pressure (a zone spans its base to its top level), so a
    level inside a zone whose own index is below light still carries the
    zone's risk, exactly as the zone draws it.
    """
    out: list[tuple[int, str | None]] = [(0, None)] * len(levels)
    for z in zones or []:
        lo_p, hi_p = z.top_pressure_hpa, z.base_pressure_hpa
        for i, lv in enumerate(levels):
            if lo_p is not None and hi_p is not None:
                inside = min(lo_p, hi_p) <= lv.pressure_hpa <= max(lo_p, hi_p)
            else:
                inside = lv.altitude_ft is not None and z.base_ft <= lv.altitude_ft <= z.top_ft
            if inside and _rank(z.risk) > out[i][0]:
                t = getattr(z.icing_type, "value", z.icing_type)
                out[i] = (_rank(z.risk), t)
    return out


def build_corridor_icing(
    route_levels,
    route_zones,
    sample_results: Sequence[tuple[list | None, set[int]]],
    n_samples: int,
) -> list[CorridorIcingBand]:
    """Corridor bands of one method from the route's and the samples' zones.

    ``route_levels`` are the route sounding's derived levels (heights,
    pressures, temperatures); ``sample_results`` one ``(zones, known
    pressures)`` per sample off the route (``zones`` None: not analysed, all
    unknown). ``n_samples`` counts every sample, the route included. A level
    whose known samples are fewer than ``MIN_VALID_SHARE`` gets no shares
    (drawn at full strength); its worst risk still counts every known sample.

    A band's shares are the highest of its levels, each taken on its own, so the
    light and moderate shares can come from different levels of the band.
    """
    from weatherbrief.analysis.sounding.icing_common import cap_zone_at_freezing
    from weatherbrief.analysis.sounding.thin_layers import widen_thin_layer
    from weatherbrief.models.analysis import CorridorIcingBand, IcingRisk, IcingType

    levels = [lv for lv in route_levels if lv.altitude_ft is not None]
    levels.sort(key=lambda lv: lv.altitude_ft)
    route_r = _level_risks(route_zones, levels)
    per_sample = [
        (_level_risks(zones, levels), known) for zones, known in sample_results if zones is not None
    ]
    need = max(1, math.ceil(n_samples * MIN_VALID_SHARE))

    rows = []  # per level: (worst rank, type, light share, moderate share)
    for i, lv in enumerate(levels):
        ranks = [route_r[i]]
        for risks, known in per_sample:
            if int(lv.pressure_hpa) in known:
                ranks.append(risks[i])
        worst = max(ranks, key=lambda r: r[0])
        if len(ranks) >= need:
            light = 100.0 * sum(1 for r, _ in ranks if r >= 1) / len(ranks)
            moderate = 100.0 * sum(1 for r, _ in ranks if r >= 2) / len(ranks)
        else:
            light = moderate = None
        rows.append((worst[0], worst[1], light, moderate))

    bands: list[CorridorIcingBand] = []
    i = 0
    while i < len(levels):
        if rows[i][0] < 1:
            i += 1
            continue
        j = i
        while j + 1 < len(levels) and rows[j + 1][0] >= 1:
            j += 1
        group = range(i, j + 1)
        rank = max(rows[k][0] for k in group)
        types = [rows[k][1] for k in group if rows[k][1]]
        # Ties go to the lowest level, as in the route's zones (a set here made
        # the answer change from one process to the next).
        icing_type = max(types, key=types.count) if types else None
        lights = [rows[k][2] for k in group if rows[k][2] is not None]
        mods = [rows[k][3] for k in group if rows[k][3] is not None]
        light = round(max(lights), 1) if lights else None
        moderate = round(max(mods), 1) if mods else None
        temps = [levels[k].temperature_c for k in group if levels[k].temperature_c is not None]
        base_ft, top_ft = (
            round(v) for v in widen_thin_layer(round(levels[i].altitude_ft), round(levels[j].altitude_ft))
        )
        band = CorridorIcingBand(
            base_ft=base_ft,
            top_ft=top_ft,
            base_pressure_hpa=levels[i].pressure_hpa,
            top_pressure_hpa=levels[j].pressure_hpa,
            risk=IcingRisk(_RISK_ORDER[rank]),
            icing_type=IcingType(icing_type) if icing_type else IcingType.NONE,
            mean_temperature_c=round(sum(temps) / len(temps), 1) if temps else None,
            light_share_pct=light,
            moderate_share_pct=moderate,
            shade=graded_icing_shade(rank, light, moderate),
        )
        # Kept inside sub-freezing air like the route's zones (#1013): SFIP
        # paper scores up to +0.8 °C, so a band's lowest level can sit just
        # above 0 °C (#1154, paper became the default).
        bands.append(cap_zone_at_freezing(band, levels[i], levels[j], levels))
        i = j + 1
    return bands


#: Share of the known samples a risk needs at a level to count in corridor
#: grading (#1138), the same "at least half" as the cloud rule.
GRADED_SHARE = 0.5


def build_corridor_icing_graded(
    route_levels,
    route_zones,
    sample_results: Sequence[tuple[list | None, set[int]]],
    n_samples: int,
) -> list[CorridorIcingBand]:
    """Where the corridor raises the route's icing, for corridor grading (#1138).

    At each level the corridor's risk is the highest one that at least half
    the known samples (the route included) reach or exceed; a level with fewer
    than ``MIN_VALID_SHARE`` known samples counts as the route alone (missing
    is unknown, never icing nor clear). Returned: bands of the consecutive
    levels where that risk is above the route's own, each at its highest such
    risk. The route's zones always count and are graded as they are; these
    bands are added to them, so nothing the route says is ever dropped.
    """
    from weatherbrief.analysis.sounding.icing_common import cap_zone_at_freezing
    from weatherbrief.analysis.sounding.thin_layers import widen_thin_layer
    from weatherbrief.models.analysis import CorridorIcingBand, IcingRisk, IcingType

    levels = [lv for lv in route_levels if lv.altitude_ft is not None]
    levels.sort(key=lambda lv: lv.altitude_ft)
    route_r = _level_risks(route_zones, levels)
    per_sample = [
        (_level_risks(zones, levels), known) for zones, known in sample_results if zones is not None
    ]
    need = max(1, math.ceil(n_samples * MIN_VALID_SHARE))

    rows: list[tuple[int, str | None]] = []  # per level: (raised rank or 0, type)
    for i, lv in enumerate(levels):
        ranks = [route_r[i]]
        for risks, known in per_sample:
            if int(lv.pressure_hpa) in known:
                ranks.append(risks[i])
        graded = 0
        if len(ranks) >= need:
            for r in (3, 2, 1):
                if sum(1 for k, _ in ranks if k >= r) >= GRADED_SHARE * len(ranks):
                    graded = r
                    break
        if graded <= route_r[i][0]:
            rows.append((0, None))
            continue
        types = [t for k, t in ranks if k >= graded and t]
        rows.append((graded, max(types, key=types.count) if types else None))

    bands: list[CorridorIcingBand] = []
    i = 0
    while i < len(levels):
        if rows[i][0] < 1:
            i += 1
            continue
        j = i
        while j + 1 < len(levels) and rows[j + 1][0] >= 1:
            j += 1
        group = range(i, j + 1)
        rank = max(rows[k][0] for k in group)
        types = [rows[k][1] for k in group if rows[k][1]]
        icing_type = max(types, key=types.count) if types else None
        temps = [levels[k].temperature_c for k in group if levels[k].temperature_c is not None]
        base_ft, top_ft = (
            round(v) for v in widen_thin_layer(round(levels[i].altitude_ft), round(levels[j].altitude_ft))
        )
        band = CorridorIcingBand(
            base_ft=base_ft,
            top_ft=top_ft,
            base_pressure_hpa=levels[i].pressure_hpa,
            top_pressure_hpa=levels[j].pressure_hpa,
            risk=IcingRisk(_RISK_ORDER[rank]),
            icing_type=IcingType(icing_type) if icing_type else IcingType.NONE,
            mean_temperature_c=round(sum(temps) / len(temps), 1) if temps else None,
        )
        bands.append(cap_zone_at_freezing(band, levels[i], levels[j], levels))
        i = j + 1
    return bands


def graded_icing_shade(rank: int, light_share_pct: float | None, moderate_share_pct: float | None) -> float:
    """Opacity factor of a band in the Graded view.

    The share that counts is the one at the band's own level of risk (light
    or more for a light band, moderate or more above). Unknown shares: full
    strength.
    """
    if rank >= 2:
        share, floor = moderate_share_pct, GRADED_FLOOR_MODERATE
    else:
        share, floor = light_share_pct, GRADED_FLOOR_LIGHT
    if share is None:
        return 1.0
    s = min(1.0, max(0.0, share / 100.0))
    return round(floor + (1.0 - floor) * s, 3)


def point_corridor_icing(
    store: CorridorStore,
    point_index: int,
    forecasts_by_model: dict,
    soundings: dict,
    *,
    icing_severity_enhance: bool = False,
) -> dict[str, CorridorIcing]:
    """Corridor icing for one route point, per model with icing samples."""
    from weatherbrief.models.analysis import CorridorIcing

    out: dict[str, CorridorIcing] = {}
    if point_index >= store.n_points:
        return out
    n = len(store.offsets_km)
    middle = n // 2
    for model, hourly in forecasts_by_model.items():
        slot = store.slots.get(model)
        route = soundings.get(model)
        if (slot is None or slot.samples is None or route is None or hourly is None
                or not hourly.pressure_levels or not route.derived_levels):
            continue
        # No model cloud envelope on the route: neither method runs there.
        if route.nwp_cloud_layers is None:
            continue
        t_i = slot.hour_index(hourly.time)
        if t_i is None or slot.samples.cover_pct.shape[2] != n:
            continue
        try:
            results = _off_route_samples(
                hourly, route, slot.samples, t_i, point_index,
                [k for k in range(n) if k != middle],
                icing_severity_enhance=icing_severity_enhance,
            )
            recorded = slot.samples.was_sampled(t_i, point_index)
            sampled = (
                recorded if recorded is not None
                else not all(r[0] is None and r[1] is None for r in results)
            )
            if not sampled:
                # No sample at this hour (e.g. outside the 3 h window around
                # the pass the fetch saved): the bands are the route's own.
                logger.info(
                    "corridor icing: no samples at point %d (%s, %s), route icing only",
                    point_index, model, hourly.time,
                )
            out[model] = CorridorIcing(
                ogimet_nwp=build_corridor_icing(
                    route.derived_levels, route.icing_ogimet_nwp_zones,
                    [(r[0], r[2]) for r in results], n,
                ),
                sfip=build_corridor_icing(
                    route.derived_levels, route.sfip_zones,
                    [(r[1], r[2]) for r in results], n,
                ),
                graded_ogimet_nwp=build_corridor_icing_graded(
                    route.derived_levels, route.icing_ogimet_nwp_zones,
                    [(r[0], r[2]) for r in results], n,
                ),
                graded_sfip=build_corridor_icing_graded(
                    route.derived_levels, route.sfip_zones,
                    [(r[1], r[2]) for r in results], n,
                ),
                graded=sampled,
            )
        except Exception:
            logger.warning("corridor icing failed at point %d (%s)", point_index, model, exc_info=True)
    return out


# Neither method finds icing outside these temperatures (Ogimet-NWP -20 to
# 0 C, SFIP down to -28 C and up to +0.8 C in paper mode); a little margin.
_POSSIBLE_T_RANGE_C = (-30.0, 1.0)


def _icing_possible(samples, t_i: int, point_index: int, k: int) -> bool:
    """Whether some level of the sample could ice: in the temperature range
    with cloud water or ice (or no condensate field at all, where the methods
    fall back to their proxies). A shortcut only: skipping a sample that
    fails it gives the same result as running it."""
    t = samples.temperature_c[t_i, point_index, k].astype(np.float64)
    clw = samples.clw_g_kg[t_i, point_index, k].astype(np.float64)
    ice = samples.ice_g_kg[t_i, point_index, k].astype(np.float64)
    with np.errstate(invalid="ignore"):
        in_range = (t >= _POSSIBLE_T_RANGE_C[0]) & (t <= _POSSIBLE_T_RANGE_C[1])
        wet = (clw > 0) | (ice > 0) | ~np.isfinite(clw) | ~np.isfinite(ice)
    return bool((in_range & wet).any())


def _off_route_samples(
    hourly, route, samples, t_i, point_index, sample_indices, *, icing_severity_enhance,
) -> list[tuple[list | None, list | None, set[int]]]:
    """``(ogimet zones, sfip zones, known pressures)`` of each off-route sample.

    A sample with no level where icing is possible gives no icing without
    running the analysis (most of the corridor, most of the year); the others
    are analysed together.
    """
    out: list[tuple[list | None, list | None, set[int]]] = []
    to_run: list[tuple[int, list[PressureLevelData], set[int]]] = []
    for k in sample_indices:
        if not (samples.cover_pct[t_i, point_index, k] != MISSING).any():
            out.append((None, None, set()))
            continue
        levels, known = sample_levels(hourly.pressure_levels, samples, t_i, point_index, k)
        if _icing_possible(samples, t_i, point_index, k):
            to_run.append((len(out), levels, known))
        out.append(([], [], known))
    zones = samples_icing(
        [levels for _, levels, _ in to_run], hourly, route,
        on_route=False, icing_severity_enhance=icing_severity_enhance,
    )
    for (i, _, known), res in zip(to_run, zones):
        out[i] = (None, None, set()) if res is None else (res[0], res[1], known)
    return out
