"""Read a TAF at one instant, the way a pilot does.

One reading shared by the route briefing (``tasks/route_weather`` — the TAF at
each airport's ETA) and the historical map (``tasks/historical_map`` — the TAF
at the selected past time), so the same TAF yields the same category and wind
in both views.

The interpretation itself is euro_aip's ``WeatherAnalyzer.taf_conditions_at``:
prevailing conditions with BECMG/FM applied, TEMPO/PROB/INTER groups laid over
them, significant weather. This module only picks the values the two callers
display from that result:

- the category: the worse of prevailing and the worst temporary group;
- the ceiling/visibility of whichever report sets that category, so the
  numbers never contradict the category;
- the strongest wind at the instant (prevailing on ties) — a TEMPO gust is
  what a runway crosswind needs to see.

The stored ``verification_observations.taf_*`` columns are *not* this reading:
they come from ``find_applicable_taf`` (last matching group wins), which the
euro_aip docstring itself says not to use for "what does this TAF say at T".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any


@dataclass
class TafReading:
    """What a TAF forecasts at ``check_time`` (``None`` fields = not stated)."""

    check_time: datetime
    flight_category: str | None = None
    prevailing_category: str | None = None
    # Set only when a temporary group is strictly worse than prevailing.
    temporary_category: str | None = None
    temporary_type: str | None = None  # e.g. "TEMPO", "PROB30 TEMPO"
    # The group behind the reading: the worse temporary group, else the latest
    # BECMG/FM change, else None (main body unchanged).
    trend_type: str | None = None
    ceiling_ft: int | None = None
    visibility_m: int | None = None
    wind_dir: int | None = None
    wind_speed_kt: int | None = None
    wind_gust_kt: int | None = None
    wind_variable_from: int | None = None  # dddVddd of the same group
    wind_variable_to: int | None = None
    significant_weather: list[str] = field(default_factory=list)


def read_taf_at(taf: Any, check_time: datetime) -> TafReading | None:
    """Read a parsed euro_aip TAF ``WeatherReport`` at ``check_time``.

    Returns ``None`` when the TAF's validity does not contain ``check_time``
    (an expired or not-yet-valid TAF says nothing about that instant, #610).
    """
    from euro_aip.briefing.weather.analysis import WeatherAnalyzer

    conditions = WeatherAnalyzer.taf_conditions_at(taf, check_time)
    if conditions is None:
        return None

    reading = TafReading(check_time=check_time)
    prevailing = conditions.prevailing
    governing = prevailing
    if prevailing.flight_category is not None:
        reading.prevailing_category = prevailing.flight_category.value
    # worst_temporary skips groups without a category, so temporary_is_worse
    # implies one; checked anyway so a surprise costs this field, not the
    # caller's whole batch.
    worst = conditions.worst_temporary
    if conditions.temporary_is_worse and worst is not None and worst.flight_category is not None:
        reading.temporary_category = worst.flight_category.value
        reading.temporary_type = WeatherAnalyzer.trend_label(worst)
        reading.trend_type = reading.temporary_type
        governing = worst
    elif conditions.prevailing_change is not None:
        reading.trend_type = conditions.prevailing_change.trend_type
    if conditions.flight_category is not None:
        reading.flight_category = conditions.flight_category.value
    reading.ceiling_ft = governing.ceiling_ft
    reading.visibility_m = governing.visibility_meters
    reading.significant_weather = list(conditions.significant_weather)

    # Strongest wind at the instant (prevailing on ties).
    wind = max(
        [prevailing, *conditions.temporary],
        key=lambda r: max(r.wind_gust or 0, r.wind_speed or 0),
    )
    reading.wind_dir = wind.wind_direction
    reading.wind_speed_kt = wind.wind_speed
    reading.wind_gust_kt = wind.wind_gust
    reading.wind_variable_from = wind.wind_variable_from
    reading.wind_variable_to = wind.wind_variable_to
    return reading


#: The airport card's TAF strip (#880): up to this many hours, ending this
#: long after the ETA.
TAF_HOURS_MAX = 8
TAF_HOURS_AFTER_ETA = timedelta(hours=2)


def read_taf_hours(taf: Any, now: datetime, eta: datetime) -> list:
    """The TAF read hour by hour for the card's strip (#880):
    ``[TafHour, …]`` from ``now``'s hour to the hour holding ``eta`` + 2 h,
    the last ``TAF_HOURS_MAX`` of them when that is longer (so the ETA hour
    stays in a window that starts hours ahead), and only hours the TAF's
    validity covers. Each hour is read at its start, except the one holding
    ``eta``, read at ``eta`` so it matches the at-ETA fields, and marked."""

    def floor(t: datetime) -> datetime:
        return t.replace(minute=0, second=0, microsecond=0)

    last = floor(eta + TAF_HOURS_AFTER_ETA)
    first = max(floor(now), last - timedelta(hours=TAF_HOURS_MAX - 1))
    return _read_hours(taf, first, last, eta)


def read_taf_hours_ahead(taf: Any, now: datetime, hours: int = TAF_HOURS_MAX) -> list:
    """The TAF hour by hour from ``now``'s hour, ``hours`` of them, with no
    hour marked: the strip of a card with no flight (the map's Now tab). The
    first hour is read at ``now`` itself, so it agrees with the TAF read now;
    the others at their start. Only hours the TAF's validity covers."""
    first = now.replace(minute=0, second=0, microsecond=0)
    return _read_hours(taf, first, first + timedelta(hours=hours - 1), None, first_at=now)


def _read_hours(
    taf: Any, first: datetime, last: datetime, eta: datetime | None,
    *, first_at: datetime | None = None,
) -> list:
    """``TafHour`` per whole hour from ``first`` to ``last``; the hour holding
    ``eta`` (if any) read at ``eta`` and marked, ``first`` read at
    ``first_at`` when given."""
    from weatherbrief.models.observations import TafHour

    eta_hour = eta.replace(minute=0, second=0, microsecond=0) if eta is not None else None
    out = []
    hour = first
    while hour <= last:
        is_eta = hour == eta_hour
        at = eta if is_eta else (first_at if hour == first and first_at is not None else hour)
        reading = read_taf_at(taf, at)
        if reading is not None:
            out.append(TafHour(
                time=hour, prevailing_category=reading.prevailing_category,
                temporary_category=reading.temporary_category,
                temporary_type=reading.temporary_type if reading.temporary_category else None,
                is_eta=is_eta,
            ))
        hour += timedelta(hours=1)
    return out


#: The TAF trend (#1105) looks this far past the ETA: a BECMG that starts
#: just after the ETA still tells the pilot which way the weather is going.
TAF_TREND_AFTER_ETA = timedelta(hours=1)

_CATEGORY_RANK = {"VFR": 0, "MVFR": 1, "IFR": 2, "LIFR": 3}


def read_taf_trend(taf: Any, now: datetime, eta: datetime):
    """The TAF's prevailing changes on the way to the ETA (#1105).

    Lists the BECMG and FM groups that start by ``eta`` + 1 h and are not
    complete before ``now`` (a BECMG still in progress counts), each with the
    prevailing category once it is complete, and the direction from the
    prevailing category read at ``now`` to the one after the last change.
    TEMPO/PROB/INTER groups are left out: they are the at-ETA line's business
    and do not change where the weather settles. The single at-ETA reading
    hides a BECMG to VFR that completes after the ETA; this is what shows it.

    Returns a ``TafTrend``, or ``None`` when the TAF covers neither ``now``
    nor any later instant up to the window's end.
    """
    from weatherbrief.models.observations import TafChange, TafTrend

    horizon = eta + TAF_TREND_AFTER_ETA
    start_at = now
    valid_from = getattr(taf, "validity_start", None)
    if valid_from is not None and valid_from > now:
        start_at = valid_from
    if start_at > horizon:
        return None
    first = read_taf_at(taf, start_at)
    if first is None:
        return None

    changes: list = []
    settled: list[tuple[datetime, str]] = []  # (complete at, category then)
    for group in sorted(
        (g for g in getattr(taf, "trends", None) or []
         if (g.trend_type or "").upper() in ("BECMG", "FM") and g.validity_start is not None),
        key=lambda g: g.validity_start,
    ):
        is_fm = (group.trend_type or "").upper() == "FM"
        end = None if is_fm else group.validity_end
        done_at = group.validity_start if is_fm or end is None else end
        if group.validity_start > horizon or done_at <= start_at:
            continue
        after = read_taf_at(taf, done_at)
        if after is not None and after.prevailing_category:
            settled.append((done_at, after.prevailing_category))
        changes.append(TafChange(
            type="FM" if is_fm else "BECMG",
            start=group.validity_start,
            end=end,
            category=after.prevailing_category if after is not None else None,
        ))

    start_cat = first.prevailing_category
    # The last change to complete, not the last to start: BECMGs can overlap.
    end_cat = max(settled, key=lambda s: s[0])[1] if settled else start_cat
    direction = "steady"
    if start_cat in _CATEGORY_RANK and end_cat in _CATEGORY_RANK:
        delta = _CATEGORY_RANK[end_cat] - _CATEGORY_RANK[start_cat]
        direction = "improving" if delta < 0 else "deteriorating" if delta > 0 else "steady"
    return TafTrend(
        start_category=start_cat, end_category=end_cat,
        direction=direction, changes=changes,
    )
