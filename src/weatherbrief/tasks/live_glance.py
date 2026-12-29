"""The Observed tab's nutshell, route ribbon and map focus (#690).

Built once per live tick from the layer's own blocks (route METAR/TAF, route
SIGMETs, observed radar/lightning, radar storms, the change rows) and stored
on ``LiveLayer.glance`` / ``LiveLayer.ribbon``, so iOS, web and the agent
``live`` block show the same text (``designs/future/observed-tab-presentation.md``
§3–5). Clients render; they don't derive.

Rules that hold everywhere here:

- **Observations only.** Observed motion is shown ("moving away 11 kt"); the
  closest-approach estimate (``LiveStorm.estimate``) never appears in a line.
  ETAs from the flight's progress (today the plan: on-time departure,
  constant speed) are the flight, not a projection, and are shown.
- **Missing is "unavailable", never "clear".** A dark cells feed, a missing
  METAR, a SIGMET fetch that never ran: each is said, and listed in
  ``LiveGlanceLine.unavailable``.
- **Counts are storms**, the lineage groups of ``observed/storms.py``, never
  threshold tiers.
- **No verdict.** The headline counts what moved since the briefing, from
  the classifier's own rows; nothing here re-grades or adds a tier.

Pure: no I/O. :func:`build_glance` never raises into the tick (the caller
logs and carries on without the block).
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone

from euro_aip.utils.geometry import haversine_nm

from weatherbrief.analysis.flight_progress import EVENT_TAKEOFF, FlightProgress
from weatherbrief.analysis.route_geometry import RouteTrack
from weatherbrief.analysis.route_locator import RouteLocator, town_name, when_text
from weatherbrief.models.analysis import RouteConfig
from weatherbrief.models.live import (
    ChangeRole,
    LiveChanges,
    LiveDestinationCell,
    FoldSource,
    LiveFocus,
    LiveGlance,
    LiveGlanceDeparture,
    LiveGlanceDestination,
    LiveGlanceFlight,
    LiveGlanceLine,
    LiveLayer,
    LiveRibbon,
    LiveStorm,
    LiveStorms,
    RibbonSegment,
    RibbonSigmet,
    RibbonStation,
    RibbonWaypoint,
)
from weatherbrief.models.observations import AirportObservation, SigmetAlongRoute
from weatherbrief.models.observed import ObservedConditions
from weatherbrief.observed.intensity import classify_dbz, intensity_label
from weatherbrief.tasks.live_significance import briefed_storm_row

logger = logging.getLogger(__name__)

#: Storms and lightning "at" an airport: within this distance of it. The
#: widest radar/lightning ring the sampler draws (``DEFAULT_RADII_NM``), so
#: the storm clause and the lightning clause speak about the same disc.
TERMINAL_NM = 20.0

#: Radar and lightning per ribbon segment: the ring read around each route
#: point. 10 NM is the storm alert band (§41): what is near the track.
RIBBON_RADAR_RADIUS_NM = 10.0

#: Ribbon segments: about this long, at most :data:`RIBBON_MAX_SEGMENTS`
#: (a 600 NM route gets 20 NM stretches).
RIBBON_SEGMENT_NM = 10.0
RIBBON_MAX_SEGMENTS = 30

#: A block older than this at the tick is flagged inline ("METARs as of
#: 13:50Z"): a fetch failed and the layer kept the last good one.
STALE_BLOCK = timedelta(minutes=30)

#: A METAR older than this is flagged with its time ("METAR 12:50Z").
OLD_METAR = timedelta(minutes=75)

#: The departure card folds once the app's Start fix is this old and the
#: flight is past the take-off it implies (#880): the pilot pressed Start,
#: taxied and left, with no take-off entered or seen yet.
FOLD_AFTER_START = timedelta(minutes=15)

#: SIGMETs named in the en-route line; the rest are "+N more".
GLANCE_MAX_SIGMETS = 2

#: Half-width floor of a focus box, NM: a storm or station alone still opens
#: on a readable map, not a one-pixel zoom.
FOCUS_PAD_NM = 10.0

_COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
_COMPASS_DEG = {c: i * 45.0 for i, c in enumerate(_COMPASS)}
_COMPASS_DEG.update({
    "NNE": 22.5, "ENE": 67.5, "ESE": 112.5, "SSE": 157.5,
    "SSW": 202.5, "WSW": 247.5, "WNW": 292.5, "NNW": 337.5,
})
#: SIGMET movement below this component toward/away from the track reads
#: as moving along it (the storms' ``PARALLEL_KT`` is 3 kt; SIGMET MOV
#: speeds are coarse, 5 kt steps).
SIGMET_PARALLEL_KT = 3.0

_STORM_LAYERS = ["route", "radar", "cells", "lightning"]
_SIGMET_LAYERS = ["route", "sigmets"]
_STATION_LAYERS = ["route", "metar"]
_SEGMENT_LAYERS = ["route", "radar", "cells", "lightning", "sigmets"]


# --- Small helpers ------------------------------------------------------------


def _hhmm(t: datetime | None) -> str:
    return t.astimezone(timezone.utc).strftime("%H:%MZ") if t is not None else ""


def _compass(bearing: float) -> str:
    return _COMPASS[int(((bearing % 360.0) + 22.5) // 45.0) % 8]


def _bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def _range(lo: float, hi: float) -> str:
    return f"{lo:.0f}" if round(lo) == round(hi) else f"{lo:.0f}–{hi:.0f}"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _bbox(points: list[tuple[float, float]], pad_nm: float = FOCUS_PAD_NM) -> tuple[float, float, float, float]:
    """(min_lon, min_lat, max_lon, max_lat) around (lat, lon) points, padded
    by ``pad_nm`` on every side."""
    lats = [p[0] for p in points]
    lons = [p[1] for p in points]
    mid = (min(lats) + max(lats)) / 2.0
    dlat = pad_nm / 60.0
    dlon = pad_nm / (60.0 * max(math.cos(math.radians(mid)), 1e-6))
    return (
        round(min(lons) - dlon, 4), round(min(lats) - dlat, 4),
        round(max(lons) + dlon, 4), round(max(lats) + dlat, 4),
    )


class _Flight:
    """The route's ends and the flight's progress the tick measured against
    (``progress.as_of`` is the tick time)."""

    def __init__(self, route: RouteConfig, progress: FlightProgress, locator: RouteLocator | None = None):
        self.route = route
        self.progress = progress
        # Pilot wording for positions (#790); None falls back to NM along.
        self.locator = locator
        self.dep_icao = route.waypoints[0].icao.upper()
        self.dest_icao = route.waypoints[-1].icao.upper()
        self.dep_pos = (route.waypoints[0].lat, route.waypoints[0].lon)
        self.dest_pos = (route.waypoints[-1].lat, route.waypoints[-1].lon)

    @property
    def track(self) -> RouteTrack:
        return self.progress.track

    @property
    def total_nm(self) -> float:
        return self.progress.total_nm

    @property
    def now(self) -> datetime:
        return self.progress.as_of

    def route_points(self, lo_nm: float, hi_nm: float) -> list[tuple[float, float]]:
        """The track between two along-route distances, ends included."""
        pts = [self.track.position_at(lo_nm)]
        pts += [p for p, d in zip(self.track.points, self.track.distances) if lo_nm < d < hi_nm]
        pts.append(self.track.position_at(hi_nm))
        return pts


# --- Focus ------------------------------------------------------------------


def storm_focus(storm: LiveStorm, track: RouteTrack, frame_time: datetime | None) -> LiveFocus:
    """The storm and the track point abeam it, so the map shows the gap."""
    proj = track.project(storm.lat, storm.lon)
    return LiveFocus(
        kind="storm", id=storm.id,
        bbox=_bbox([(storm.lat, storm.lon), (proj.lat, proj.lon)]),
        layers=list(_STORM_LAYERS), time=frame_time,
    )


def _sigmet_focus(key: str, s: SigmetAlongRoute, now: datetime) -> LiveFocus | None:
    if not s.coords:
        return None
    return LiveFocus(
        kind="sigmet", id=key,
        # SIGMET coords are (lon, lat); the area itself frames the map.
        bbox=_bbox([(c[1], c[0]) for c in s.coords], pad_nm=0.0),
        layers=list(_SIGMET_LAYERS),
        # A pending SIGMET opens at its start.
        time=s.valid_from if s.valid_from is not None and s.valid_from > now else None,
    )


def _station_focus(icao: str, lat: float, lon: float, metar_time: datetime | None) -> LiveFocus:
    return LiveFocus(kind="station", id=icao, bbox=_bbox([(lat, lon)]),
                     layers=list(_STATION_LAYERS), time=metar_time)


def _segment_focus(index: int, flight: _Flight, lo: float, hi: float, time: datetime | None) -> LiveFocus:
    return LiveFocus(kind="segment", id=f"seg:{index}", bbox=_bbox(flight.route_points(lo, hi)),
                     layers=list(_SEGMENT_LAYERS), time=time)


def _terminal_focus(flight: _Flight, phase: str) -> LiveFocus:
    """A departure / arrival line opens the map on the airport's disc."""
    icao, (lat, lon) = (flight.dep_icao, flight.dep_pos) if phase == "departure" else (flight.dest_icao, flight.dest_pos)
    return LiveFocus(kind="station", id=icao, bbox=_bbox([(lat, lon)], pad_nm=TERMINAL_NM),
                     layers=list(_SEGMENT_LAYERS), time=None)


# --- Observed-conditions readers ------------------------------------------------


def _ring(annuli, radius_nm: float):
    """The annulus at ``radius_nm``, else the nearest smaller, else None."""
    fits = [a for a in annuli if a.radius_nm <= radius_nm + 1e-6]
    return max(fits, key=lambda a: a.radius_nm) if fits else None


def _exact_ring(annuli, radius_nm: float):
    """The annulus at exactly ``radius_nm``, else None: the ribbon states its
    radius (``LiveRibbon.radar_radius_nm``), so it never reads another."""
    return next((a for a in annuli if abs(a.radius_nm - radius_nm) < 1e-6), None)


def _station_along(observed: ObservedConditions | None) -> dict[str, float]:
    if observed is None:
        return {}
    return {s.id: s.enroute_distance_nm for s in observed.stations if s.enroute_distance_nm is not None}


def _terminal_station(observed: ObservedConditions | None, along_nm: float) -> str | None:
    """The sampled route point nearest an airport along track (the route's
    first / last point, normally at 0 / route length)."""
    pos = _station_along(observed)
    if not pos:
        return None
    sid, d = min(pos.items(), key=lambda kv: abs(kv[1] - along_nm))
    return sid if abs(d - along_nm) <= TERMINAL_NM else None


def _lightning_at(observed: ObservedConditions | None, station_id: str | None) -> tuple[str, bool]:
    """The terminal lightning clause, and whether it is unavailable."""
    field = observed.lightning if observed is not None else None
    if field is None or station_id is None:
        return "lightning unavailable", True
    samples = next((s for s in field.stations if s.station_id == station_id), None)
    ring = _ring(samples.annuli, TERMINAL_NM) if samples is not None else None
    if ring is None:
        # Outside the imager's disc: the field leaves the station out.
        return "lightning unavailable", True
    if not ring.flash_count:
        return f"no lightning ≤{ring.radius_nm:.0f} NM", False
    near = f", nearest {ring.nearest_flash_nm:.0f} NM" if ring.nearest_flash_nm is not None else ""
    flashes = f"{ring.flash_count} flash" + ("" if ring.flash_count == 1 else "es")
    return f"lightning ≤{ring.radius_nm:.0f} NM ({flashes}{near})", False


# --- Nutshell clauses ---------------------------------------------------------


#: Convective tags in severity order, for every surface that lists them.
_CONVECTIVE_ORDER = ("TCU", "CB", "VCTS", "TS")


def _convective(obs: AirportObservation) -> list[str]:
    """The METAR's observed convection, mildest first ("CB TS")."""
    from weatherbrief.tasks.live_significance import convective_tags

    return sorted(convective_tags(obs), key=_CONVECTIVE_ORDER.index)


def _metar_clause(
    icao: str, obs: AirportObservation | None, now: datetime, label: str | None = None,
) -> tuple[str, bool, list[str]]:
    """"LPPR VFR TS" (category + observed convection), or unavailable.
    ``label`` names a proxied terminal ("EGTF (via EGLL)", #767)."""
    name = label or icao
    if obs is None or not (obs.has_metar or obs.metar_raw):
        return f"{name} METAR unavailable", True, []
    cat = obs.metar_flight_category or "category unknown"
    tags = _convective(obs)
    text = f"{name} {cat}" + (f" {' '.join(tags)}" if tags else "")
    if obs.metar_time is not None and now - obs.metar_time > OLD_METAR:
        text += f" (METAR {_hhmm(obs.metar_time)})"
    return text, False, [f"metar:{icao}"]


def _taf_text(obs: AirportObservation, at_label: str = "ETA") -> str | None:
    """"TAF at ETA VFR, PROB30 MVFR TS CB" ("TAF at ETD …" for the
    departure), or None when no TAF covers it."""
    if not obs.has_taf and not obs.taf_raw:
        return None
    if obs.taf_valid_at_eta is False or obs.taf_flight_category_at_eta is None:
        return None
    text = f"TAF at {at_label} {obs.taf_prevailing_category_at_eta or obs.taf_flight_category_at_eta}"
    if obs.taf_temporary_category_at_eta:
        text += f", {obs.taf_temporary_type or 'TEMPO'} {obs.taf_temporary_category_at_eta}"
    if obs.taf_significant_weather:
        text += " " + " ".join(obs.taf_significant_weather)
    return text


def _storm_motion_words(st: LiveStorm) -> str:
    if st.relative_motion == "closing" and st.closing_kt is not None:
        return f"closing {st.closing_kt:.0f} kt"
    if st.relative_motion == "moving_away" and st.closing_kt is not None:
        return f"moving away {-st.closing_kt:.0f} kt"
    if st.relative_motion == "parallel":
        return "moving along the track"
    if st.relative_motion == "stationary":
        return "nearly stationary"
    return "motion not yet measured"


def _storms_unavailable(storms: LiveStorms | None) -> str:
    if storms is not None and storms.status == "stale" and storms.unavailable_since is not None:
        return f"radar cells unavailable since {_hhmm(storms.unavailable_since)}"
    return "radar cells unavailable"


def _storms_around(
    storms: LiveStorms, pos: tuple[float, float],
) -> tuple[list[tuple[float, LiveStorm]], list[tuple[float, LiveStorm]]]:
    """(distance, storm) within ``TERMINAL_NM`` of an airport, and those
    beyond it but inside the corridor before the route's start / past its
    end, each nearest first. The one scan the arrival line and the
    destination block (#816) both read, so they never disagree."""
    near, beyond = [], []
    for st in storms.storms:
        d = haversine_nm(pos[0], pos[1], st.lat, st.lon)
        if d <= TERMINAL_NM:
            near.append((d, st))
        elif st.end is not None and d <= storms.corridor_nm:
            beyond.append((d, st))
    near.sort(key=lambda x: x[0])
    beyond.sort(key=lambda x: x[0])
    return near, beyond


def _terminal_storms(
    storms: LiveStorms | None, pos: tuple[float, float], when: str = "",
) -> tuple[str, bool, list[LiveStorm]]:
    """"nearest cell 9 NM NE, moving away 11 kt" around an airport.

    A cell before the route's start / past its end and beyond ``TERMINAL_NM``
    (but inside the corridor) is on no other line: the en-route line only
    counts cells beside the route. It is named here so the storm rows never
    list a cell the nutshell leaves out."""
    if storms is None or storms.status != "available":
        return _storms_unavailable(storms), True, []
    near, beyond = _storms_around(storms, pos)
    tail = ""
    if beyond:
        d, st = beyond[0]
        at = f"{d:.0f} NM {_compass(_bearing(pos[0], pos[1], st.lat, st.lon))}"
        tail = (f" (1 at {at})" if len(beyond) == 1
                else f" ({len(beyond)} at {TERMINAL_NM:.0f}–{storms.corridor_nm:.0f} NM, nearest {at})")
        if near:
            tail = tail.replace(" (", ", +", 1).rstrip(")")
    if not near:
        return f"no cell within {TERMINAL_NM:.0f} NM{when}{tail}", False, [s for _, s in beyond]
    d, st = near[0]
    where = f"{d:.0f} NM {_compass(_bearing(pos[0], pos[1], st.lat, st.lon))}"
    flash = ", lightning" if st.flashes else ""
    head = "nearest cell" if len(near) == 1 else f"{len(near)} cells ≤{TERMINAL_NM:.0f} NM, nearest"
    return (f"{head} {where} ({st.peak_dbz:.0f} dBZ{flash}), {_storm_motion_words(st)}{when}{tail}",
            False, [s for _, s in near + beyond])


def _enroute_storms(storms: LiveStorms | None, flight: _Flight) -> tuple[str, bool, list[LiveStorm]]:
    """Storms ahead between the terminal discs, counted as storms."""
    if storms is None or storms.status != "available":
        return _storms_unavailable(storms), True, []
    if flight.progress.arrived:
        # A tick after the planned landing: nothing is ahead any more.
        return "flight arrived at plan, no route ahead", False, []

    def terminal(st: LiveStorm) -> bool:
        return (
            haversine_nm(flight.dep_pos[0], flight.dep_pos[1], st.lat, st.lon) <= TERMINAL_NM
            or haversine_nm(flight.dest_pos[0], flight.dest_pos[1], st.lat, st.lon) <= TERMINAL_NM
        )

    ahead = [st for st in storms.storms if st.ahead and st.end is None and not terminal(st)]
    corridor = storms.corridor_nm
    if not ahead:
        return f"no cells within {corridor:.0f} NM of track ahead", False, []
    offs = [st.offtrack_nm for st in ahead]
    sides = {st.side for st in ahead if st.side}
    where = "either side" if len(sides) > 1 else (f"{next(iter(sides))} of track" if sides else "on track")
    text = f"{_plural(len(ahead), 'cell')} {_range(min(offs), max(offs))} NM {where}"
    motions = [st.relative_motion for st in ahead]
    if len(ahead) > 1 and all(m == "moving_away" for m in motions):
        text += ", all moving away"
    else:
        closing = sum(1 for m in motions if m == "closing")
        if closing:
            text += f", {closing} closing"
    lit = sum(1 for st in ahead if st.flashes)
    if lit:
        text += f", {lit} with lightning"
    nearest = min(ahead, key=lambda st: st.offtrack_nm)
    side = f" {nearest.side}" if nearest.side else ""
    if nearest.place is not None:
        when = when_text(nearest.abeam_eta, flight.now, departed=flight.progress.departed)
        eta = f" {when}" if when else ""
        at = f", {nearest.place.short}"
    else:
        eta = f" ~{_hhmm(nearest.abeam_eta)}" if nearest.abeam_eta is not None else ""
        at = f" at {nearest.along_nm:.0f} NM"
    text += (f"; nearest {nearest.offtrack_nm:.0f} NM{side}{at}{eta}"
             f" ({nearest.peak_dbz:.0f} dBZ), {_storm_motion_words(nearest)}")
    return text, False, ahead


def _sigmet_clause(
    layer: LiveLayer, flight: _Flight, ribbon_sigmets: list[RibbonSigmet], stale: bool,
) -> tuple[str, bool, list[str]]:
    if layer.route_sigmets is None:
        return "SIGMETs unavailable", True, []
    listed = list(ribbon_sigmets)
    suffix = f" (SIGMETs as of {_hhmm(layer.sigmets_updated_at)})" if stale else ""
    if not listed:
        return "no SIGMET on route" + suffix, False, []
    listed.sort(key=lambda s: (s.from_nm if s.from_nm is not None else math.inf))
    parts = []
    for s in listed[:GLANCE_MAX_SIGMETS]:
        hazard = " ".join(p for p in (s.qualifier, s.hazard) if p) or "SIGMET"
        name = s.label.split(":")[0]
        if s.from_nm is not None and s.to_nm is not None:
            if s.from_nm <= 1.0 and s.to_nm >= flight.total_nm - 1.0:
                span = "covers the whole route"
            elif s.span_text is not None:
                span = f"covers {s.span_text}"
            elif s.from_nm <= 1.0:
                span = f"covers first {s.to_nm:.0f} NM"
            elif s.to_nm >= flight.total_nm - 1.0:
                span = f"covers last {flight.total_nm - s.from_nm:.0f} NM"
            else:
                span = f"covers {_range(s.from_nm, s.to_nm)} NM"
        elif s.min_distance_nm is not None:
            span = f"{s.min_distance_nm:.0f} NM off route"
        else:
            span = "near route"
        text = f"{hazard} SIGMET {name} {span}"
        if s.pending and s.valid_from is not None:
            text += f" from {_hhmm(s.valid_from)}"
        if s.motion in ("toward", "away"):
            text += f", moving {s.motion}" + (" the route" if s.motion == "toward" else "")
        if s.new is True:
            text += " (new)"
        elif s.new is False:
            text += " (briefed)"
        parts.append(text)
    more = len(listed) - GLANCE_MAX_SIGMETS
    if more > 0:
        parts.append(f"+{_plural(more, 'more SIGMET')}")
    return ", ".join(parts) + suffix, False, [s.id for s in listed]


_PHASE_OF_ROLE: dict[str, str] = {
    "departure": "departure", "destination": "arrival", "alternate": "arrival", "route": "enroute",
}
_PHASE_WORDS = {"departure": "departure", "enroute": "en route", "arrival": "arrival"}
_CELL_PHASE_WORDS = {"departure": "near departure", "enroute": "en route", "arrival": "near arrival"}


def _headline(changes: LiveChanges | None, as_of: datetime) -> tuple[str, str]:
    """"Observed 14:29Z · as briefed, departure improving"."""
    head = f"Observed {_hhmm(as_of)}"
    if changes is None:
        return f"{head} · comparison with the briefing unavailable", "unavailable"
    since = "since the briefing" if changes.baseline_source == "briefing" else "since live tracking began"
    worse: list[str] = []
    better: list[str] = []
    # Storm rows inside the briefing's convective forecast (#792, §110): worse
    # than what radar showed at briefing time, but not worse than the briefing.
    briefed: list[str] = []
    briefed_words: set[str] = set()
    n_worse = 0
    reissued = updated = 0
    for c in changes.changes:
        phase = _PHASE_OF_ROLE.get(c.role, "enroute")
        if c.direction == "worse" and briefed_storm_row(c):
            if phase not in briefed:
                briefed.append(phase)
            briefed_words.add(c.briefing_forecast.words or "as briefed")
            continue
        if c.direction == "worse":
            n_worse += 1
        if c.direction == "worse" and phase not in worse:
            worse.append(phase)
        elif c.direction == "better" and phase not in better:
            better.append(phase)
        elif c.direction == "updated":
            if c.kind == "sigmet_issued":
                reissued += 1
            else:
                updated += 1
    order = ("departure", "enroute", "arrival")
    worse.sort(key=order.index)
    better.sort(key=order.index)
    briefed.sort(key=order.index)
    parts = []
    if worse:
        parts.append(f"{n_worse} worse {since} ({', '.join(_PHASE_WORDS[p] for p in worse)})")
    elif briefed and changes.baseline_source == "briefing":
        pass  # "cells en route as briefed" below says it
    elif not better:
        parts.append("as briefed" if changes.baseline_source == "briefing" else f"no significant change {since}")
    else:
        parts.append("as briefed" if changes.baseline_source == "briefing" else f"nothing worse {since}")
    if briefed:
        # One wording: the majority one when any row had a majority, the
        # rows' own minority wording when they all name the same models.
        words = (
            "as briefed" if "as briefed" in briefed_words
            else next(iter(briefed_words)) if len(briefed_words) == 1
            else "as briefed by some models"
        )
        if changes.baseline_source != "briefing":
            # Measured from live start, not the briefing: say what the
            # forecast had without "as briefed" next to a live-start baseline.
            words = "in the briefing's forecast" if words == "as briefed" else words.replace(
                "as briefed by", "in the forecast of")
        parts.append(f"cells {' and '.join(_CELL_PHASE_WORDS[p] for p in briefed)} {words}")
    if better:
        parts.append(f"{' and '.join(_PHASE_WORDS[p] for p in better)} improving")
    if reissued:
        parts.append(f"{_plural(reissued, 'SIGMET')} reissued")
    if updated:
        parts.append(f"{updated} updated")
    comparison = "mixed" if worse and better else "worse" if worse else "better" if better else "as_briefed"
    return f"{head} · {', '.join(parts)}", comparison


# --- Flight strip and destination at ETA (#816) -------------------------------


def _delay_words(minutes: int | None) -> str:
    """" (+12 min vs plan)"; nothing when on the plan or not measured."""
    return f" ({minutes:+d} min vs plan)" if minutes else ""


def _ago(age_min: float) -> str:
    n = round(age_min)
    return "now" if n < 1 else f"{n} min ago"


def flight_strip(progress: FlightProgress, dep_icao: str, dest_icao: str) -> LiveGlanceFlight | None:
    """The flight strip (#816): where the flight is and when it lands, worded
    by what is known. None when the flight is not timed (no departure).

    - ``planned``: nothing observed. "Planned · departure 09:00Z · ETA LPPT
      10:30Z", then "Planned · 120 of 280 NM · ETA …", then "Planned ·
      arrival LPPT 10:30Z". Never "Landed" from a schedule.
    - ``ground``: an app fix on the ground at the departure, before the
      take-off it implies: "On the ground at LPPR 08:52Z · take-off ~09:02Z ·
      ETA LPPT 10:32Z (+2 min vs plan)". The server has no "Start Flight"
      event; the ground fix is what it knows.
    - ``enroute``: "120 of 280 NM · ETA LPPT 10:32Z (+12 min vs plan) ·
      position 4 min ago", with ", estimated" once the fix is older than
      ``STALE_FIX``, "estimated from take-off HH:MMZ" without a fix.
    - ``landed``: "Landed LPPT 10:35Z", "~" when inferred from a fix.
    """
    from weatherbrief.analysis.flight_progress import SOURCE_APP, SOURCE_PLAN

    if not progress.timed:
        return None
    eta = progress.arrival
    planned_arrival = progress.planned_arrival
    source = progress.source
    delay = None
    if source != SOURCE_PLAN and eta is not None and planned_arrival is not None:
        delay = round((eta - planned_arrival).total_seconds() / 60.0)
    flown, total = progress.flown_nm, progress.total_nm
    dist = f"{flown:.0f} of {total:.0f} NM" if flown is not None and total > 0 else None
    eta_text = f"ETA {dest_icao} {_hhmm(eta)}{_delay_words(delay)}"
    age = progress.fix_age_min
    ground = progress.ground_fix if progress.takeoff_at is None else None
    fresh_app = source == SOURCE_APP and age is not None and not progress.estimated

    if progress.landed_at is not None:
        phase = "landed"
        approx = "" if progress.landing_event_at is not None else "~"
        text = f"Landed {dest_icao} {approx}{_hhmm(progress.landed_at)}{_delay_words(delay)}"
        marker = "Landed"
    elif source == SOURCE_PLAN:
        phase = "planned"
        if not progress.departed:
            text = f"Planned · departure {_hhmm(progress.departed_at)} · {eta_text}"
        elif not progress.arrived and dist is not None:
            text = f"Planned · {dist} · {eta_text}"
        else:
            text = f"Planned · arrival {dest_icao} {_hhmm(eta)}"
        marker = "Planned position"
    elif ground is not None and not progress.departed:
        phase = "ground"
        text = (f"On the ground at {dep_icao} {_hhmm(ground.at)} · take-off ~{_hhmm(progress.departed_at)}"
                f" · {eta_text}")
        marker = f"You · {_ago(age)}" if fresh_app else "Estimated position"
    else:
        phase = "enroute"
        parts = [dist] if dist is not None else []
        parts.append(eta_text)
        if ground is not None:
            # Past the take-off a ground fix implies, with nothing airborne
            # since: the position runs on the plan from it.
            parts.append(f"last fix on the ground {_hhmm(ground.at)}, estimated")
            fresh_app = False
        elif progress.fix is not None and age is not None:
            parts.append(f"position {_ago(age)}" + (", estimated" if progress.estimated else ""))
        elif progress.takeoff_at is not None:
            parts.append(f"estimated from take-off {_hhmm(progress.takeoff_at)}")
        else:
            parts.append("estimated")
        if progress.off_route:
            parts.append("off route")
        text = " · ".join(parts)
        marker = f"You · {_ago(age)}" if fresh_app else "Estimated position"

    return LiveGlanceFlight(
        phase=phase, text=text, source=source, eta=eta, eta_delay_min=delay,
        along_nm=round(flown, 1) if flown is not None else None,
        route_nm=round(total, 1) if total > 0 else None,
        fix_age_min=round(age, 1) if age is not None else None,
        estimated=progress.estimated,
        departed_at=progress.takeoff_at, landed_at=progress.landed_at,
        marker_label=marker,
    )


def _wind_words(direction: int | None, speed: int | None, gust: int | None) -> str | None:
    if speed is None:
        return None
    if speed == 0:
        return "calm"
    head = "VRB" if direction is None else f"{direction:03d}°"
    return f"{head} {speed}" + (f"G{gust}" if gust else "") + " kt"


def _terminal_wind(obs: AirportObservation | None, at_label: str = "ETA") -> tuple[str | None, str | None]:
    """"Wind at ETA 240° 18G28 kt · RWY 27 crosswind 12 kt" from the TAF at
    the ETA (``at_label`` "ETD" for the departure), else "Wind now …" from
    the METAR; the advisory tier is the server's own
    (``compute_wind_advisory``), never a new threshold."""
    if obs is None:
        return None, None
    taf_ok = (obs.has_taf or bool(obs.taf_raw)) and obs.taf_valid_at_eta is not False
    # Explicit fields (not string-built names): a renamed field fails the type
    # check and the tests, not silently at runtime (#816 review).
    sources = (
        (f"Wind at {at_label}", taf_ok, obs.taf_wind_dir, obs.taf_wind_speed_kt, obs.taf_wind_gust_kt,
         obs.taf_best_runway_id, obs.taf_crosswind_kt, obs.taf_wind_advisory),
        ("Wind now", obs.has_metar or bool(obs.metar_raw), obs.metar_wind_dir, obs.metar_wind_speed_kt,
         obs.metar_wind_gust_kt, obs.metar_best_runway_id, obs.metar_crosswind_kt, obs.metar_wind_advisory),
    )
    for label, ok, wdir, speed, gust, rwy, xw, advisory in sources:
        if not ok:
            continue
        words = _wind_words(wdir, speed, gust)
        if words is None:
            continue
        text = f"{label} {words}"
        if rwy and xw is not None:
            text += f" · RWY {rwy} crosswind {abs(xw):.0f} kt"
        return text, advisory
    return None, None


def _row_alerts(
    changes: LiveChanges | None, role: str, cells: list[LiveDestinationCell],
) -> tuple[bool, bool]:
    """Which of a terminal card's rows an alert-tier change stands behind
    (#881): ``(cells, lightning)``. Cells: a storm or radar alert with this
    terminal's ``role``, or a storm alert naming a cell the card lists (a
    storm row near the field can carry the ``route`` role). Lightning: a
    lightning alert with this role. Routing only: which changes are alerts is
    the significance rules' call, so no new threshold."""
    listed = {c.id for c in cells}
    cells_alert = lightning_alert = False
    for c in (changes.changes if changes else []):
        if c.tier != "alert":
            continue
        if c.kind in ("storm", "radar") and (c.role == role or listed.intersection(c.storm_ids or ())):
            cells_alert = True
        elif c.kind == "lightning" and c.role == role:
            lightning_alert = True
    return cells_alert, lightning_alert


def _terminal_block(
    layer: LiveLayer, flight: _Flight, focus_by_storm: dict[str, LiveFocus], *,
    phase: str, obs_stale: bool,
) -> dict:
    """The fields the departure and destination blocks share, for the
    ``phase`` ("departure" / "arrival") end: METAR now, the TAF at the ETD /
    ETA, the wind on the best runway and the cells within ``TERMINAL_NM``,
    each clause as the phase's line words it (same helpers)."""
    dep = phase == "departure"
    icao = flight.dep_icao if dep else flight.dest_icao
    pos = flight.dep_pos if dep else flight.dest_pos
    at_label = "ETD" if dep else "ETA"
    now = flight.now
    route_obs = layer.route_observations
    term = route_obs.terminal(icao) if route_obs is not None else None
    obs = term.effective() if term is not None else None
    label = term.label if term is not None and term.proxied else None
    unavailable: list[str] = []

    metar_text, missing, _ = _metar_clause(icao, obs, now, label)
    if missing:
        unavailable.append("metar")
    elif obs_stale:
        metar_text += f" (METARs as of {_hhmm(layer.observations_updated_at)})"
    taf_text = _taf_text(obs, at_label) if obs is not None else None
    if taf_text is None:
        taf_text = f"no TAF for {at_label}"
        unavailable.append("taf")
    wind_text, wind_adv = _terminal_wind(obs, at_label)

    storms = layer.storms
    cells_text, missing, _ = _terminal_storms(storms, pos, "" if dep else " now")
    if missing:
        unavailable.append("storms")
    cells: list[LiveDestinationCell] = []
    cells_short: str | None = None
    if storms is not None and storms.status == "available":
        lat, lon = pos
        near = _storms_around(storms, pos)[0]
        # The card shows this count and a map button; each cell is on the map
        # and the Cells section, not listed on the card.
        cells_short = (f"{_plural(len(near), 'cell')} ≤{TERMINAL_NM:.0f} NM" if near
                       else f"no cell within {TERMINAL_NM:.0f} NM")
        for d, st in near:
            flash = ", lightning" if st.flashes else ""
            cells.append(LiveDestinationCell(
                id=st.id,
                text=(f"{d:.0f} NM {_compass(_bearing(lat, lon, st.lat, st.lon))} · "
                      f"{st.peak_dbz:.0f} dBZ{flash} · {_storm_motion_words(st)}"),
                focus=focus_by_storm.get(st.id),
            ))

    lightning_text, missing = _lightning_at(
        layer.observed_conditions, _terminal_station(layer.observed_conditions, 0.0 if dep else flight.total_nm),
    )
    if missing:
        unavailable.append("lightning")
    cells_alert, lightning_alert = _row_alerts(layer.changes, "departure" if dep else "destination", cells)

    field = route_obs.airport(icao) if route_obs is not None else None
    name = (flight.locator.names.get(icao) if flight.locator is not None else None) or (
        town_name(field.municipality) if field is not None else None
    )
    return dict(
        icao=icao, name=name,
        metar_text=metar_text,
        metar_category=obs.metar_flight_category if obs is not None else None,
        metar_time=obs.metar_time if obs is not None else None,
        proxy_caption=term.caption if term is not None else None,
        taf_text=taf_text,
        taf_category=(
            (obs.taf_prevailing_category_at_eta or obs.taf_flight_category_at_eta)
            if obs is not None and "taf" not in unavailable else None
        ),
        wind_text=wind_text, wind_advisory=wind_adv,
        cells_text=cells_text, cells_short=cells_short, cells=cells, lightning_text=lightning_text,
        cells_alert=cells_alert, lightning_alert=lightning_alert,
        unavailable=unavailable, focus=_terminal_focus(flight, phase),
        airport=obs,
    )


def destination_block(
    layer: LiveLayer, flight: _Flight, focus_by_storm: dict[str, LiveFocus], *, alert: bool, obs_stale: bool,
) -> LiveGlanceDestination:
    """"Destination at your ETA" (#816): METAR now, TAF at ETA, the wind on
    the best runway and the cells within ``TERMINAL_NM``, each clause as the
    arrival line words it (same helpers), split into fields so a client can
    lay them out without parsing."""
    return LiveGlanceDestination(
        **_terminal_block(layer, flight, focus_by_storm, phase="arrival", obs_stale=obs_stale),
        eta=flight.progress.arrival, alert=alert,
    )


def departure_fold(progress: FlightProgress) -> tuple[datetime | None, FoldSource | None, bool]:
    """When the departure card folds (#880): ``(folded_at, source,
    estimated)``, ``(None, None, False)`` while it stays open.

    By evidence only, never by the plan: a take-off entered (``takeoff``),
    else one the fixes show, else the app's Start fix ``FOLD_AFTER_START``
    old with the flight past the take-off that fix implies (the strip's
    ``enroute``), or a landing (both ``fixes``). A flight whose planned time
    has passed with nothing observed stays open."""
    entered = progress.latest_event(EVENT_TAKEOFF)
    if entered is not None and entered.at is not None:
        return entered.at, "takeoff", False
    if progress.takeoff_at is not None:
        return progress.takeoff_at, "fixes", True
    start = progress.start_fix
    started = (
        start is not None and start.at is not None and progress.as_of - start.at >= FOLD_AFTER_START
        and progress.departed
    )
    if started or progress.landed_at is not None:
        return progress.departed_at, "fixes", True
    return None, None, False


def departure_block(
    layer: LiveLayer, flight: _Flight, focus_by_storm: dict[str, LiveFocus], *, alert: bool, obs_stale: bool,
) -> LiveGlanceDeparture:
    """The departure card's block (#880): the destination block's twin at the
    ETD, plus whether it folds and the folded line."""
    fields = _terminal_block(layer, flight, focus_by_storm, phase="departure", obs_stale=obs_stale)
    folded_at, source, estimated = departure_fold(flight.progress)
    folded_text = None
    if source is not None:
        obs: AirportObservation | None = fields["airport"]
        parts = [flight.dep_icao + (f" {obs.metar_wind_short}" if obs is not None and obs.metar_wind_short else "")]
        if obs is not None and obs.metar_crosswind is not None:
            parts.append(f"RWY {obs.metar_crosswind.runway}")
        if folded_at is not None:
            parts.append(f"departed {'~' if estimated else ''}{_hhmm(folded_at)}")
        folded_text = " · ".join(parts)
    return LiveGlanceDeparture(
        **fields, etd=flight.progress.departed_at, alert=alert,
        folded=source is not None, folded_at=folded_at, folded_source=source, folded_text=folded_text,
    )


# --- Ribbon -------------------------------------------------------------------


def _sigmet_motion(s: SigmetAlongRoute, track: RouteTrack) -> str:
    """The SIGMET's MOV against the track, from its area's centre."""
    if not s.coords:
        return "unknown"
    if not s.direction or not s.speed_kt:
        # euro_aip: direction None = stationary (STNR).
        return "stationary" if s.direction is None else "unknown"
    deg = _COMPASS_DEG.get(s.direction.upper())
    if deg is None:
        return "unknown"
    # coords are (lon, lat).
    lon = sum(c[0] for c in s.coords) / len(s.coords)
    lat = sum(c[1] for c in s.coords) / len(s.coords)
    proj = track.project(lat, lon)
    if proj.offtrack_nm <= 1e-6:
        return "parallel"
    away = math.radians(_bearing(proj.lat, proj.lon, lat, lon))
    closing = -s.speed_kt * math.cos(math.radians(deg) - away)
    if abs(closing) < SIGMET_PARALLEL_KT:
        return "parallel"
    return "toward" if closing > 0 else "away"


def _ribbon_sigmets(layer: LiveLayer, flight: _Flight) -> list[RibbonSigmet]:
    from weatherbrief.tasks.live_significance import _sigmet_key_str, _sigmet_label

    if layer.route_sigmets is None:
        return []
    new_keys = (
        set(layer.changes.new_sigmets)
        if layer.changes is not None and layer.changes.new_sigmets is not None else None
    )
    out = []
    seen: set[str] = set()
    for s in layer.route_sigmets.sigmets:
        key = _sigmet_key_str(s)
        if key in seen:
            continue
        seen.add(key)
        out.append(RibbonSigmet(
            id=key, label=_sigmet_label(s), hazard=s.hazard, qualifier=s.qualifier,
            from_nm=round(s.enroute_distance_from_nm, 1) if s.enroute_distance_from_nm is not None else None,
            to_nm=round(s.enroute_distance_to_nm, 1) if s.enroute_distance_to_nm is not None else None,
            min_distance_nm=round(s.min_distance_nm, 1) if s.min_distance_nm is not None else None,
            valid_from=s.valid_from, valid_to=s.valid_to,
            pending=s.valid_from is not None and s.valid_from > flight.now,
            new=(key in new_keys) if new_keys is not None else None,
            motion=_sigmet_motion(s, flight.track),
            focus=_sigmet_focus(key, s, flight.now),
            span_text=(
                flight.locator.span(s.enroute_distance_from_nm, s.enroute_distance_to_nm)
                if flight.locator is not None and s.enroute_distance_from_nm is not None
                and s.enroute_distance_to_nm is not None else None
            ),
        ))
    return out


def _ribbon_stations(layer: LiveLayer, flight: _Flight, roles: dict[str, ChangeRole]) -> list[RibbonStation]:
    obs = layer.route_observations
    if obs is None:
        return []
    out = []
    # A proxied terminal (#767) carries its station's reports at the
    # terminal's place; the station is not listed again as a route airport.
    serving: set[str] = set()
    for t_icao, t_role in roles.items():
        field = obs.airport(t_icao) if t_role in ("departure", "destination") else None
        for proxy in (field.metar_proxy, field.taf_proxy) if field is not None else ():
            if proxy is not None:
                serving.add(proxy.icao.upper())
    for a in obs.airports:
        via = None
        if roles.get(a.icao.upper()) in ("departure", "destination") and (a.metar_proxy or a.taf_proxy):
            via = sorted({p.icao for p in (a.metar_proxy, a.taf_proxy) if p is not None})
            a = obs.terminal(a.icao).effective()
        elif roles.get(a.icao.upper(), "route") == "route" and a.icao.upper() in serving:
            continue
        if not (a.has_metar or a.metar_raw or a.has_taf or a.taf_raw):
            continue
        icao = a.icao.upper()
        # The true projection (#790): an airport behind the departure is at a
        # negative distance, not "29 NM along".
        along, cross = a.along_nm, a.cross_track_nm
        place = None
        if a.lat is not None and a.lon is not None:
            proj = flight.track.project(a.lat, a.lon)
            if cross is None:
                cross = round(proj.cross_nm, 1)
            if along is None:
                along = proj.along_nm
        role = roles.get(icao, "route")
        if role == "departure":
            along, cross = 0.0, 0.0
        elif role == "destination":
            along, cross = flight.total_nm, 0.0
        elif flight.locator is not None and a.lat is not None and a.lon is not None:
            # Against the other anchors, never itself.
            place = flight.locator.locate(a.lat, a.lon, exclude=icao)
        taf_ok = a.taf_valid_at_eta is not False
        out.append(RibbonStation(
            icao=icao, role=role,
            along_nm=round(along, 1) if along is not None else None, cross_nm=cross,
            eta=flight.progress.eta(along),
            metar_category=a.metar_flight_category, metar_time=a.metar_time,
            convective=_convective(a) if (a.has_metar or a.metar_raw) else [],
            taf_category_at_eta=(a.taf_prevailing_category_at_eta or a.taf_flight_category_at_eta) if taf_ok else None,
            taf_temporary_type=a.taf_temporary_type if taf_ok and a.taf_temporary_category_at_eta else None,
            taf_temporary_category=a.taf_temporary_category_at_eta if taf_ok else None,
            taf_weather=list(a.taf_significant_weather) if taf_ok else [],
            focus=_station_focus(icao, a.lat, a.lon, a.metar_time) if a.lat is not None and a.lon is not None else None,
            via=via,
            name=(flight.locator.names.get(icao) if flight.locator is not None else None) or town_name(a.municipality),
            place=place,
        ))
    out.sort(key=lambda s: (s.along_nm if s.along_nm is not None else math.inf))
    return out


def _ribbon_segments(
    layer: LiveLayer, flight: _Flight, sigmets: list[RibbonSigmet],
) -> tuple[list[RibbonSegment], float, datetime | None]:
    n = max(1, min(RIBBON_MAX_SEGMENTS, round(flight.total_nm / RIBBON_SEGMENT_NM)))
    seg = flight.total_nm / n
    observed = layer.observed_conditions
    along = _station_along(observed)
    refl = observed.reflectivity if observed is not None else None
    light = observed.lightning if observed is not None else None
    refl_by = {s.station_id: s for s in refl.stations} if refl is not None else {}
    light_by = {s.station_id: s for s in light.stations} if light is not None else {}
    radar_time = refl.valid_time if refl is not None else None
    storms = layer.storms.storms if layer.storms is not None and layer.storms.status == "available" else []

    out = []
    for i in range(n):
        lo, hi = i * seg, (i + 1) * seg
        last = i == n - 1
        ids = [sid for sid, d in along.items() if lo <= d < hi or (last and d == hi)]
        status, peak, lightning = "no_sample", None, None
        track_status, track_peak = None, None
        if refl is not None:
            rings = [_exact_ring(refl_by[sid].annuli, RIBBON_RADAR_RADIUS_NM) for sid in ids if sid in refl_by]
            rings = [r for r in rings if r is not None]
            if rings:
                covered = [r for r in rings if not r.insufficient_coverage]
                if covered:
                    status = "measured"
                    values = [r.max_value for r in covered if r.max_value is not None and r.detected_px > 0]
                    peak = round(max(values), 1) if values else None
                else:
                    status = "no_coverage"
            # The on-track band (#1145), from the same points.
            bands = [refl_by[sid].track_band for sid in ids if sid in refl_by]
            bands = [b for b in bands if b is not None]
            if bands:
                seen = [b for b in bands if not b.insufficient_coverage]
                if seen:
                    # "partial": an echo on a seen piece is on the track, but
                    # nothing seen does not mean the unseen piece was dry.
                    track_status = "measured" if len(seen) == len(bands) else "partial"
                    values = [b.max_value for b in seen if b.max_value is not None and b.detected_px > 0]
                    track_peak = round(max(values), 1) if values else None
                else:
                    track_status = "no_coverage"
        if light is not None:
            rings = [_exact_ring(light_by[sid].annuli, RIBBON_RADAR_RADIUS_NM) for sid in ids if sid in light_by]
            rings = [r for r in rings if r is not None]
            if rings:
                lightning = any(r.flash_count for r in rings)
        cls = classify_dbz(peak) if peak is not None else None
        out.append(RibbonSegment(
            index=i, from_nm=round(lo, 1), to_nm=round(hi, 1),
            eta_from=flight.progress.eta(lo), eta_to=flight.progress.eta(hi),
            radar_max_dbz=peak, radar_intensity=intensity_label(cls) if cls is not None else None,
            radar_status=status, lightning=lightning,
            radar_track_dbz=track_peak, radar_track_status=track_status,
            sigmet_ids=[
                s.id for s in sigmets
                if s.from_nm is not None and s.to_nm is not None and s.from_nm <= hi and s.to_nm >= lo
            ],
            storm_ids=[st.id for st in storms if lo <= st.along_nm < hi or (last and st.along_nm >= hi)],
            focus=_segment_focus(i, flight, lo, hi, radar_time),
        ))
    return out, round(seg, 1), radar_time


# --- Entry point ----------------------------------------------------------------


def build_glance(
    layer: LiveLayer,
    route: RouteConfig,
    progress: FlightProgress,
    *,
    alternate_icaos: list[str] | None = None,
    cell_frame: dict | None = None,
    locator: RouteLocator | None = None,
) -> tuple[LiveGlance, LiveRibbon]:
    """The nutshell and the ribbon for this tick, and ``focus`` on every
    storm of ``layer.storms`` (set in place, last, so a failure part-way
    leaves the storms untouched). ``progress`` is where the flight is;
    its ``as_of`` is the tick time, the glance's "as of". ``cell_frame`` is
    the cells feed's newest display file, the source of the ribbon's
    rain/core bands (used only while ``layer.storms`` says the feed is
    available). ``locator`` (#790) words positions for the pilot; without
    one they read "N NM along"."""
    from weatherbrief.observed.route_bands import BIN_NM, build_weather_bands
    from weatherbrief.tasks.live_significance import airport_roles

    now = progress.as_of
    flight = _Flight(route, progress, locator)
    roles = airport_roles([wp.icao for wp in route.waypoints], alternate_icaos)

    storms = layer.storms
    focus_by_storm: dict[str, LiveFocus] = {}
    if storms is not None and storms.status == "available":
        focus_by_storm = {st.id: storm_focus(st, flight.track, storms.frame_time) for st in storms.storms}

    sigmets = _ribbon_sigmets(layer, flight)
    stations = _ribbon_stations(layer, flight, roles)
    segments, seg_nm, radar_time = _ribbon_segments(layer, flight, sigmets)
    ribbon = LiveRibbon(
        route_nm=round(flight.total_nm, 1),
        flown_nm=round(flight.progress.flown_nm, 1) if flight.progress.flown_nm is not None else None,
        # The *planned* departure on purpose, not ``progress.departed_at``: an
        # observed take-off (#760 PR 2) goes in a progress block, not here.
        departure_at=flight.progress.planned_departure, arrival_at=flight.progress.arrival,
        segment_nm=seg_nm, radar_radius_nm=RIBBON_RADAR_RADIUS_NM, radar_time=radar_time,
        radar_track_nm=(
            layer.observed_conditions.reflectivity.track_band_nm
            if layer.observed_conditions is not None and layer.observed_conditions.reflectivity is not None
            else None
        ),
        waypoints=[
            RibbonWaypoint(icao=wp.icao, along_nm=round(d, 1), eta=flight.progress.eta(d))
            for wp, d in zip(route.waypoints, flight.track.distances)
        ],
        segments=segments, stations=stations, sigmets=sigmets,
        weather_status=storms.status if storms is not None else None,
        weather_corridor_nm=storms.corridor_nm if storms is not None else None,
        weather_bin_nm=BIN_NM,
        anchors=locator.ladder() if locator is not None else [],
    )
    if storms is not None and storms.status == "available":
        ribbon.weather = build_weather_bands(
            cell_frame, flight.track, storms.storms, corridor_nm=storms.corridor_nm,
        )

    route_obs = layer.route_observations
    obs_stale = (
        layer.observations_updated_at is not None and now - layer.observations_updated_at > STALE_BLOCK
    )
    sig_stale = layer.sigmets_updated_at is not None and now - layer.sigmets_updated_at > STALE_BLOCK
    alert_phases = {
        _PHASE_OF_ROLE.get(c.role, "enroute")
        for c in (layer.changes.changes if layer.changes else []) if c.tier == "alert"
    }

    lines: list[LiveGlanceLine] = []
    for phase, icao, pos, along in (
        ("departure", flight.dep_icao, flight.dep_pos, 0.0),
        ("arrival", flight.dest_icao, flight.dest_pos, flight.total_nm),
    ):
        clauses: list[str] = []
        unavailable: list[str] = []
        sources: list[str] = []
        # Through the terminal accessor: a field with no METAR/TAF of its own
        # reads its proxy station's, labelled as such (#767).
        term = route_obs.terminal(icao) if route_obs is not None else None
        obs = term.effective() if term is not None else None
        label = term.label if term is not None and term.proxied else None
        text, missing, src = _metar_clause(icao, obs, now, label)
        if obs_stale and not missing:
            text += f" (METARs as of {_hhmm(layer.observations_updated_at)})"
        clauses.append(text)
        sources += src
        if missing:
            unavailable.append("metar")
        if phase == "arrival":
            taf = _taf_text(obs) if obs is not None else None
            if taf is not None:
                clauses.append(taf)
                sources.append(f"taf:{icao}")
            else:
                clauses.append("no TAF for ETA")
                unavailable.append("taf")
        text, missing, near = _terminal_storms(storms, pos, "" if phase == "departure" else " now")
        clauses.append(text)
        sources += [f"storm:{st.id}" for st in near]
        if missing:
            unavailable.append("storms")
        text, missing = _lightning_at(layer.observed_conditions, _terminal_station(layer.observed_conditions, along))
        clauses.append(text)
        if missing:
            unavailable.append("lightning")
        lines.append(LiveGlanceLine(
            phase=phase, icao=icao, text=" · ".join(clauses),
            alert=phase in alert_phases,
            # Known to have left (#967), not the schedule estimate: on the ground
            # after Start the estimate passes every TAXI_MARGIN.
            passed=flight.progress.left_departure if phase == "departure" else flight.progress.arrived,
            unavailable=unavailable, sources=sources, focus=_terminal_focus(flight, phase),
            proxy_caption=term.caption if term is not None else None,
        ))

    clauses, unavailable, sources = [], [], []
    text, missing, ahead = _enroute_storms(storms, flight)
    clauses.append(text)
    sources += [f"storm:{st.id}" for st in ahead]
    if missing:
        unavailable.append("storms")
    text, missing, ids = _sigmet_clause(layer, flight, sigmets, sig_stale)
    clauses.append(text)
    sources += ids
    if missing:
        unavailable.append("sigmets")
    enroute_focus = None
    if ahead:
        nearest = min(ahead, key=lambda st: st.offtrack_nm)
        enroute_focus = focus_by_storm.get(nearest.id)
    elif segments:
        lo = flight.progress.flown_nm or 0.0
        enroute_focus = LiveFocus(
            kind="segment", id="seg:ahead", bbox=_bbox(flight.route_points(lo, flight.total_nm)),
            layers=list(_SEGMENT_LAYERS), time=radar_time,
        )
    lines.insert(1, LiveGlanceLine(
        phase="enroute", text=" · ".join(clauses), alert="enroute" in alert_phases,
        passed=flight.progress.arrived, unavailable=unavailable, sources=sources, focus=enroute_focus,
    ))

    headline, comparison = _headline(layer.changes, now)
    # The strip, the destination (#816) and the departure (#880) are
    # additive: a failure in one leaves that block null, never the lines
    # the tab already relied on.
    try:
        strip = flight_strip(progress, flight.dep_icao, flight.dest_icao)
    except Exception:
        logger.exception("LIVE_GLANCE_FLIGHT_FAILED — flight strip null this tick")
        strip = None
    try:
        destination = destination_block(
            layer, flight, focus_by_storm, alert="arrival" in alert_phases, obs_stale=obs_stale,
        )
    except Exception:
        logger.exception("LIVE_GLANCE_DESTINATION_FAILED — destination block null this tick")
        destination = None
    try:
        departure = departure_block(
            layer, flight, focus_by_storm, alert="departure" in alert_phases, obs_stale=obs_stale,
        )
    except Exception:
        logger.exception("LIVE_GLANCE_DEPARTURE_FAILED — departure block null this tick")
        departure = None
    glance = LiveGlance(
        as_of=now, headline=headline, comparison=comparison, lines=lines,
        flight=strip, destination=destination, departure=departure,
    )
    if storms is not None:
        for st in storms.storms:
            st.focus = focus_by_storm.get(st.id)
    return glance, ribbon
