"""Build the ``ObservedConditions`` payload for one route.

The briefing call site.  Reads the newest local frame for each source, samples
it around the route's own cross-section points, and assembles the inline
payload that sits on ``briefing.json`` beside ``route_observations``.

Two properties this module is responsible for:

* **No network.**  Nothing here fetches; a source with no recent frame simply
  reports why.  The collector is the only thing that talks to a provider.
* **No shared clock.**  Each field carries its own frame's valid time and age.
  A source whose newest frame is older than its display window is dropped
  rather than presented as current — an hour-old radar picture is not "what is
  there now", and there is no honest way to say so with one timestamp across
  four streams.

Stations are the route's interpolated cross-section points, so the sampled
values land on the same X axis the cross-section and route graph already use.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from weatherbrief.models.analysis import RouteConfig
from weatherbrief.models.observed import (
    ObservedConditions,
    ObservedField,
    ObservedFlashField,
    ObservedFlashStationSamples,
    ObservedSourceStatus,
    ObservedStationRef,
    ObservedStationSamples,
    ObservedTopsField,
    ObservedTopsStationSamples,
)

from .frames import (
    SOURCE_EUMETSAT_CTTH,
    SOURCE_EUMETSAT_LI,
    SOURCE_OPERA_DBZH,
    SOURCE_OPERA_RATE,
    SOURCE_SPECS,
    FrameStore,
    StoredFrame,
)
from .coverage import covers, domain_name
from .grid import compute_window, nm_to_km
from .netcdf_io import open_netcdf
from .sampler import (
    DEFAULT_RADII_NM,
    TRACK_BAND_NM,
    SampleStation,
    sample,
    sample_flashes,
    sample_track_band,
)
from .summary import build_summary_entries

logger = logging.getLogger(__name__)

# Spacing of the sampled stations along the route.  Matches the cross-section's
# default point spacing so an observed value and the model column above it
# describe the same place.
DEFAULT_SPACING_NM = 10.0

# Radar composites are ground-projected, so there is no parallax to reach for;
# a couple of pixels of slack just keeps a disc from clipping the window edge.
RADAR_WINDOW_PAD_KM = 5.0


def build_stations(
    route: RouteConfig, spacing_nm: float = DEFAULT_SPACING_NM
) -> tuple[list[ObservedStationRef], list[SampleStation]]:
    """Route cross-section points as sampler stations.

    IDs are positional (``P000``, ``P001``, …) rather than ICAO: a round-trip
    route visits the same airport twice, and the payload keys samples by
    station id.
    """
    from weatherbrief.fetch.route_points import interpolate_route

    refs: list[ObservedStationRef] = []
    stations: list[SampleStation] = []
    for index, point in enumerate(interpolate_route(route, spacing_nm)):
        station_id = f"P{index:03d}"
        refs.append(
            ObservedStationRef(
                id=station_id,
                name=point.waypoint_icao or point.waypoint_name,
                lat=point.lat,
                lon=point.lon,
                enroute_distance_nm=point.distance_from_origin_nm,
                distance_from_route_nm=0.0,
            )
        )
        stations.append(SampleStation(station_id, point.lat, point.lon))
    return refs, stations


def _route_locator(route: RouteConfig):
    """The route locator from the route alone (waypoints + coast, #790): the
    live tick re-words the cards with its ribbon stations too. None when it
    cannot be built: the cards then read by waypoint name / NM along."""
    try:
        from weatherbrief.analysis.route_locator import for_route

        return for_route(route) if len(route.waypoints) >= 2 else None
    except Exception:
        logger.warning("Route locator failed — observed summary in NM along", exc_info=True)
        return None


def _usable_frame(
    store: FrameStore, source: str, now: datetime
) -> tuple[StoredFrame | None, str | None]:
    """Newest frame for ``source``, or the reason there is none to show."""
    spec = SOURCE_SPECS[source]
    frames = store.list_frames(source)
    if not frames:
        return None, "no frames collected"
    newest = frames[0]
    age = timedelta(minutes=newest.age_minutes(now))
    if age > spec.max_display_age:
        return None, (
            f"newest frame is {age.total_seconds() / 60:.0f} min old "
            f"(limit {spec.max_display_age.total_seconds() / 60:.0f} min)"
        )
    return newest, None


def read_grid_frame(
    stored: StoredFrame,
    source: str,
    lats: list[float],
    lons: list[float],
    radius_km: float,
):
    """Read the one window of ``stored`` that covers ``radius_km`` around every point.

    Returns ``(frame, window)`` ready for :func:`~.sampler.sample`.  Shared by
    both call sites — the briefing (a route) and the verification archive (a
    latitude band of watchlist airports) — so the window rules live in one
    place: radar is ground-projected and needs only a few pixels of slack;
    CTTH needs the parallax pad and full-width strips.
    """
    from . import ctth, opera

    spec = SOURCE_SPECS[source]
    if source in (SOURCE_OPERA_DBZH, SOURCE_OPERA_RATE):
        grid = opera.read_grid(stored.path)
        window = compute_window(
            grid, lats, lons, radius_km=radius_km, pad_km=RADAR_WINDOW_PAD_KM
        )
        frame = opera.read_window(
            stored.path, spec.quantity, window, source=source, units=spec.units
        )
        return frame, window

    with open_netcdf(stored.path) as dataset:
        grid = ctth.read_grid(dataset)
    window = compute_window(
        grid,
        lats,
        lons,
        radius_km=radius_km,
        # Parallax first: the pixels that belong over these stations sit
        # tens of km away in the imagery, so the read must reach them.
        # Scaled to the stations' own viewing geometry — the 75 km figure is
        # a 50°N-on-the-meridian measurement, and a Scandinavian or eastern
        # route needs more than that or its high cloud is silently
        # truncated.  Latitude alone under-reads it; longitude counts too.
        pad_km=ctth.parallax_pad_km(lats, lons),
        # Granule chunks are full-width strips; narrowing columns costs a
        # partial-chunk decompression and saves nothing.
        full_width=True,
    )
    frame = ctth.read_window(stored.path, window, source=source)
    return frame, window


def _grid_field(
    stored: StoredFrame,
    source: str,
    stations: list[SampleStation],
    radii_nm: tuple[float, ...],
    now: datetime,
):
    """Sample one gridded source and return its populated field model."""
    frame, window = read_grid_frame(
        stored,
        source,
        [s.lat for s in stations],
        [s.lon for s in stations],
        nm_to_km(max(radii_nm)),
    )
    samples = sample(frame, window, stations, radii_nm)
    # On-track band for reflectivity (#1145): the debrief tells "on the track"
    # from "near it". Never fails the field: the discs are what every reader
    # uses, the band only sharpens one claim.
    bands: dict = {}
    if source == SOURCE_OPERA_DBZH:
        try:
            bands = sample_track_band(frame, window, stations, TRACK_BAND_NM)
        except Exception:
            # Loud on purpose: without the band every debrief of this tick
            # reads "near your route", never "en route" (#1145).
            first, last = stations[0], stations[-1]
            logger.warning(
                "Track-band sampling failed for %s (frame %s, %d points, %.2f,%.2f to %.2f,%.2f): "
                "debriefs of this tick cannot say 'en route'",
                source, frame.valid_time.isoformat(), len(stations),
                first.lat, first.lon, last.lat, last.lon, exc_info=True,
            )
    common = dict(
        source=source,
        quantity=frame.quantity,
        units=frame.units,
        valid_time=frame.valid_time,
        age_minutes=round(frame.age_minutes(now), 1),
        window_minutes=frame.window_minutes,
        attribution=frame.attribution,
    )
    if source == SOURCE_EUMETSAT_CTTH:
        return ObservedTopsField(
            **common,
            stations=[
                ObservedTopsStationSamples(station_id=sid, annuli=annuli)
                for sid, annuli in samples.items()
            ],
        )
    return ObservedField(
        **common,
        stations=[
            ObservedStationSamples(station_id=sid, annuli=annuli, track_band=bands.get(sid))
            for sid, annuli in samples.items()
        ],
        track_band_nm=TRACK_BAND_NM if bands else None,
    )


def _lightning_field(
    stored: StoredFrame,
    stations: list[SampleStation],
    radii_nm: tuple[float, ...],
    now: datetime,
) -> ObservedFlashField:
    from . import lightning

    spec = SOURCE_SPECS[SOURCE_EUMETSAT_LI]
    frame = lightning.read_flashes(
        stored.path, source=SOURCE_EUMETSAT_LI, window_minutes=spec.window_minutes
    )
    samples = sample_flashes(frame, stations, radii_nm)
    return ObservedFlashField(
        source=SOURCE_EUMETSAT_LI,
        quantity="flash",
        units="count",
        valid_time=frame.valid_time,
        age_minutes=round(frame.age_minutes(now), 1),
        window_minutes=frame.window_minutes,
        attribution=frame.attribution,
        stations=[
            ObservedFlashStationSamples(station_id=sid, annuli=annuli)
            for sid, annuli in samples.items()
        ],
    )


def build_observed_conditions(
    route: RouteConfig,
    *,
    store: FrameStore | None = None,
    radii_nm: tuple[float, ...] = DEFAULT_RADII_NM,
    spacing_nm: float = DEFAULT_SPACING_NM,
    now: datetime | None = None,
    sources: tuple[str, ...] | None = None,
    radar_profile: bool = False,
) -> ObservedConditions:
    """Sample every available observed source along ``route``.

    Always returns a payload, even when nothing is available: the ``sources``
    list then says which stream is missing and why, which is information a
    pilot needs (a briefing with no radar is not a briefing with no weather).
    """
    store = store or FrameStore()
    now = now or datetime.now(timezone.utc)
    refs, stations = build_stations(route, spacing_nm)

    wanted = sources if sources is not None else tuple(SOURCE_SPECS)
    statuses: list[ObservedSourceStatus] = []
    fields: dict[str, object] = {}

    lats = [s.lat for s in stations]
    lons = [s.lon for s in stations]

    for source in wanted:
        # Domain first, before any frame is touched: a station the product
        # cannot see must not be sampled at all.  For the grids that would
        # read an empty window; for lightning it would report "no flashes"
        # over a continent the imager has never looked at.
        in_domain = covers(source, lats, lons) if stations else None
        covered_fraction = (
            float(in_domain.mean()) if in_domain is not None else None
        )
        if in_domain is not None and not in_domain.any():
            statuses.append(
                ObservedSourceStatus(
                    source=source,
                    available=False,
                    reason=f"route is outside coverage: {domain_name(source) or source}",
                    covered_fraction=0.0,
                )
            )
            continue
        covered = (
            [s for s, ok in zip(stations, in_domain) if ok]
            if in_domain is not None
            else stations
        )

        stored, reason = _usable_frame(store, source, now)
        if stored is None:
            statuses.append(
                ObservedSourceStatus(
                    source=source,
                    available=False,
                    reason=reason,
                    covered_fraction=covered_fraction,
                )
            )
            continue
        try:
            if source == SOURCE_EUMETSAT_LI:
                fields[source] = _lightning_field(stored, covered, radii_nm, now)
            else:
                fields[source] = _grid_field(stored, source, covered, radii_nm, now)
        except Exception as exc:
            # A malformed frame must not take the other three sources with it.
            logger.warning("Observed sampling failed for %s", source, exc_info=True)
            statuses.append(
                ObservedSourceStatus(
                    source=source,
                    available=False,
                    reason=f"frame unreadable: {exc}",
                    latest_valid_time=stored.valid_time,
                    covered_fraction=covered_fraction,
                )
            )
            continue
        statuses.append(
            ObservedSourceStatus(
                source=source,
                available=True,
                latest_valid_time=stored.valid_time,
                covered_fraction=covered_fraction,
            )
        )

    conditions = ObservedConditions(
        computed_at=now,
        corridor_nm=max(radii_nm) if radii_nm else 0.0,
        radii_nm=list(radii_nm),
        stations=refs,
        reflectivity=fields.get(SOURCE_OPERA_DBZH),
        rain_rate=fields.get(SOURCE_OPERA_RATE),
        cloud_tops=fields.get(SOURCE_EUMETSAT_CTTH),
        lightning=fields.get(SOURCE_EUMETSAT_LI),
        sources=statuses,
    )
    if radar_profile:
        # Reflectivity by altitude from the single-site volumes (#1093): only
        # the live layer asks, for flights in their live window. Local files
        # only, like everything here.
        try:
            from .radar_profile import build_route_profile

            conditions.radar_profile, conditions.radar_profile_reason = build_route_profile(route, now)
        except Exception as exc:
            logger.warning("Radar profile failed", exc_info=True)
            conditions.radar_profile_reason = f"radar volumes unreadable: {exc}"
    conditions.summary_entries = build_summary_entries(conditions, locator=_route_locator(route))
    conditions.summary_lines = [e.text for e in conditions.summary_entries]
    conditions.summary = " ".join(conditions.summary_lines)
    return conditions
