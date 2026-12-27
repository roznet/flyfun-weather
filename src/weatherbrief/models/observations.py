"""METAR/TAF observation models for route weather integration."""

from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel, Field, computed_field

from weatherbrief.models.observed import ObservedConditions
from weatherbrief.models.runway_wind import RunwayWindPicture


def as_utc(dt: datetime) -> datetime:
    """Aware UTC; a naive value (old packs, tests) is taken as UTC."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


_COMPASS8 = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


class ObsProxy(BaseModel):
    """A nearby station standing in for a field with no METAR or TAF (#767).

    Set on the *field's* row (``AirportObservation.metar_proxy`` /
    ``taf_proxy``); the station's own row keeps its report under its own ICAO.
    Chosen by ``analysis/obs_proxy.resolve_obs_proxy``.
    """

    icao: str
    distance_nm: float
    # True bearing from the field to the station, so "8 NM NE" reads from
    # where the pilot is.
    bearing_deg: int | None = None
    # Station elevation minus field elevation (ft). None when either is unknown
    # (only a curated override can pick such a station).
    elevation_diff_ft: int | None = None
    source: str = "auto"  # "auto" | "override"

    @property
    def where(self) -> str:
        """"8 NM NE" (distance rounded, 8-point compass)."""
        text = f"{self.distance_nm:.0f} NM"
        if self.bearing_deg is not None:
            text += f" {_COMPASS8[int(((self.bearing_deg % 360) + 22.5) // 45) % 8]}"
        return text


class TafHour(BaseModel):
    """The TAF read at one whole hour (#880), for the airport card's strip."""

    time: datetime  # the hour's start
    prevailing_category: str | None = None
    # The worst TEMPO/PROB group, only when strictly worse than prevailing
    # (the ``read_taf_at`` rule), with its label ("TEMPO", "PROB30 TEMPO").
    temporary_category: str | None = None
    temporary_type: str | None = None
    # The hour holding the airport's ETA (the ETD for the departure). That
    # hour is read at the ETA itself, so it matches the at-ETA fields.
    is_eta: bool = False


class WeatherWord(BaseModel):
    """One METAR present-weather group in words (#880)."""

    code: str  # "-DZ"
    text: str  # "Light drizzle"
    # The client's icon: thunder, hail, snow, freezing, showers, rain,
    # drizzle, fog, mist, haze, smoke, dust, squall, funnel, other.
    icon: str


class MetarCloudLayer(BaseModel):
    """One cloud group of the METAR's observed part (#1139)."""

    amount: str  # FEW / SCT / BKN / OVC, or VV (vertical visibility)
    # Above the aerodrome, as reported; None for "///" heights.
    base_ft: int | None = None
    type: str | None = None  # CB / TCU / None


class CrosswindReading(BaseModel):
    """The crosswind on the best runway end (#880), as the card shows it."""

    runway: str
    side: str  # where it comes from: "left" / "right" / "" (down the runway)
    kt: int
    gust_kt: int | None = None  # only GUST_DISPLAY_MIN_EXCESS_KT above kt
    text: str  # "10G16 kt"


class TafChange(BaseModel):
    """One BECMG / FM group on the way to the ETA (#1105)."""

    type: str  # "BECMG" / "FM"
    start: datetime
    end: datetime | None = None  # BECMG only: when the change is complete
    # The prevailing category once the change is complete (read at ``end``
    # for a BECMG, at ``start`` for an FM). None when the TAF does not cover
    # that instant or states no category there.
    category: str | None = None


class TafTrend(BaseModel):
    """Where the TAF's prevailing conditions go between the fetch and the
    ETA + 1 h (#1105), so the digest sees an improving BECMG that the
    single at-ETA reading hides. Built by ``analysis/taf_reading.read_taf_trend``.
    """

    # The prevailing category read at the fetch time.
    start_category: str | None = None
    # The prevailing category once the last change below is complete; equals
    # ``start_category`` when there is no change.
    end_category: str | None = None
    # "improving" / "deteriorating" / "steady" (by category, start vs end).
    direction: str = "steady"
    changes: list[TafChange] = Field(default_factory=list)

    def text(self) -> str:
        """``BECMG 08-11Z [VFR], FM 1300Z [MVFR]: improving (MVFR→VFR)``, or
        ``no BECMG/FM: steady [MVFR]``."""
        if not self.changes:
            cat = f" [{self.start_category}]" if self.start_category else ""
            return f"no BECMG/FM before ETA+1h, steady{cat}"
        groups = []
        for c in self.changes:
            start = as_utc(c.start)
            when = (
                f"{start:%H}-{as_utc(c.end):%H}Z" if c.type == "BECMG" and c.end is not None
                else f"{start:%H%M}Z"
            )
            cat = f" [{c.category}]" if c.category else ""
            groups.append(f"{c.type} {when}{cat}")
        span = ""
        if self.start_category and self.end_category:
            span = f" ({self.start_category}→{self.end_category})"
        return f"{', '.join(groups)}: {self.direction}{span}"


class AirportObservation(BaseModel):
    """METAR/TAF data for one airport along the route."""

    icao: str
    name: str | None = None
    distance_from_route_nm: float
    # euro_aip's legacy enroute distance: the closest segment's start plus the
    # straight distance to the airport, not a projection (an airport behind
    # the departure reads positive). Kept for stored packs; read
    # :attr:`along_nm` instead.
    enroute_distance_nm: float | None = None
    # The true projection onto the route (euro_aip ≥ 0.23, #790): negative
    # behind the departure, past the route length beyond the destination;
    # cross-track + right of track. None on packs built before it.
    along_track_nm: float | None = None
    cross_track_nm: float | None = None
    route_end: str | None = None  # "departure" / "destination" when off that end
    # The town nav.db gives the airport ("Middelburg"), for pilot wording.
    municipality: str | None = None
    nearest_waypoint_icao: str
    # Airport position (#688: a station's CB/TCU joins the radar storm near
    # it). None for reports fetched before the field, or an airport the
    # database cannot place.
    lat: float | None = None
    lon: float | None = None
    metar_raw: str | None = None
    metar_time: datetime | None = None
    metar_flight_category: str | None = None  # "VFR"/"MVFR"/"IFR"/"LIFR"
    metar_ceiling_ft: int | None = None
    metar_visibility_m: int | None = None
    metar_wind_dir: int | None = None
    metar_wind_speed_kt: int | None = None
    metar_wind_gust_kt: int | None = None
    # The METAR's dddVddd variable range (#758). A VRB wind is a speed with
    # no direction; calm is 0 kt. None on packs built before #758.
    metar_wind_variable_from: int | None = None
    metar_wind_variable_to: int | None = None
    metar_weather: list[str] = Field(default_factory=list)
    metar_temperature_c: int | None = None
    metar_dewpoint_c: int | None = None
    metar_qnh: float | None = None
    # "METAR" or "SPECI" for the latest report, plus the category and time of
    # the report before it (within the 3 h fetch window). The live layer's
    # significance classifier (#637) needs them for hysteresis: a category
    # crossing counts once two consecutive reports agree, or on a SPECI.
    # None on packs built before #637.
    metar_report_type: str | None = None
    metar_previous_flight_category: str | None = None
    metar_previous_time: datetime | None = None
    taf_raw: str | None = None
    # Issue time of the TAF the at-ETA reading came from (None before #637).
    taf_issue_time: datetime | None = None
    # Validity window of the TAF, and whether it contains this airport's ETA.
    # aviationweather.gov returns the latest TAF however old, so False is common
    # at fields that issue TAFs only in opening hours: the raw text is kept and
    # every at-ETA field stays empty. None on packs built before #610.
    taf_valid_from: datetime | None = None
    taf_valid_to: datetime | None = None
    taf_valid_at_eta: bool | None = None
    # Worse of the prevailing and temporary categories at ETA.
    taf_flight_category_at_eta: str | None = None
    # What sets taf_flight_category_at_eta: the temporary group's label when it
    # is worse ("TEMPO", "PROB30 TEMPO"), else the latest BECMG/FM applied.
    taf_trend_type: str | None = None
    # Main body with completed BECMG / started FM groups applied.
    taf_prevailing_category_at_eta: str | None = None
    # Worst TEMPO/PROB group at ETA — set only when worse than prevailing.
    taf_temporary_category_at_eta: str | None = None
    taf_temporary_type: str | None = None
    # TS, FG, FZ*, SN, GR… and CB/TCU in the prevailing or temporary conditions.
    taf_significant_weather: list[str] = Field(default_factory=list)
    taf_wind_dir: int | None = None
    taf_wind_speed_kt: int | None = None
    taf_wind_gust_kt: int | None = None
    taf_wind_variable_from: int | None = None  # #758, as metar_wind_variable_*
    taf_wind_variable_to: int | None = None
    taf_applicable_lines: list[int] = Field(default_factory=list)
    # The TAF hour by hour (#880): from the fetch hour to ETA + 2 h, the 8
    # hours ending there at most, inside the TAF's validity. Empty without a
    # TAF, when the window misses it, or on packs built before #880. Named
    # ``taf_`` so a proxied terminal (#767) takes its station's.
    taf_hours: list[TafHour] = Field(default_factory=list)
    metar_wind_advisory: str | None = None
    metar_best_runway_id: str | None = None
    metar_crosswind_kt: float | None = None
    metar_headwind_kt: float | None = None
    taf_wind_advisory: str | None = None
    taf_best_runway_id: str | None = None
    taf_crosswind_kt: float | None = None
    taf_headwind_kt: float | None = None
    has_metar: bool = False
    has_taf: bool = False
    eta_hour_offset: int | None = None  # rounded hours after departure
    # Runways + the METAR and TAF-at-ETA winds on them (#758), for the
    # runway + wind widget. Built for every corridor airport so any future
    # placement (table row, alternate) needs no server change. None when the
    # airport has no runway data, the computation failed, or on packs built
    # before #758.
    runway_wind: RunwayWindPicture | None = None
    # Stand-in stations when this field has no METAR / no TAF of its own
    # (#767). Provenance only: the station's report stays on its own row, and
    # ``RouteObservations.terminal`` is how a consumer reads it for the field.
    # ``runway_wind`` then lays the station's winds over *this* field's
    # runways. None for a field with its own report, and on older packs.
    metar_proxy: ObsProxy | None = None
    taf_proxy: ObsProxy | None = None
    # The BECMG/FM changes from the fetch to ETA + 1 h and their direction
    # (#1105). None without a TAF valid then, or on packs built before it.
    taf_trend: TafTrend | None = None

    @property
    def along_nm(self) -> float | None:
        """Where the airport is along the route, NM: the true projection when
        the pack has it (#790), else the legacy enroute distance."""
        return self.along_track_nm if self.along_track_nm is not None else self.enroute_distance_nm

    # --- The airport card's readings (#880, ``analysis/airport_card``) ---------
    # Computed, so stored packs get them too and every client shows the same.

    @computed_field
    @property
    def metar_trend(self) -> str | None:
        """"better" / "worse": the latest METAR's category against the report
        before it (``metar_previous_*``), None when unchanged or unknown."""
        from weatherbrief.analysis.airport_card import metar_trend

        return metar_trend(self.metar_flight_category, self.metar_previous_flight_category)

    @computed_field
    @property
    def metar_ceiling_meter(self) -> float | None:
        """The ceiling on the card's four-band meter, 0..1 (no ceiling = 1)."""
        from weatherbrief.analysis.airport_card import ceiling_meter

        return ceiling_meter(self.metar_ceiling_ft, has_metar=self.has_metar or bool(self.metar_raw))

    @computed_field
    @property
    def metar_visibility_meter(self) -> float | None:
        """The visibility on the card's four-band meter, 0..1."""
        from weatherbrief.analysis.airport_card import visibility_meter

        return visibility_meter(self.metar_visibility_m)

    @computed_field
    @property
    def metar_visibility_text(self) -> str | None:
        """"10 km+", "6 km", "800 m"."""
        from weatherbrief.analysis.airport_card import visibility_text

        return visibility_text(self.metar_visibility_m)

    @computed_field
    @property
    def metar_sky_text(self) -> str | None:
        """"BKN 1,200 ft", "CAVOK", "VV 100 ft": the ceiling row's words."""
        from weatherbrief.analysis.airport_card import sky_text

        return sky_text(self.metar_raw)[0]

    @computed_field
    @property
    def metar_cloud_layers(self) -> list[MetarCloudLayer] | None:
        """The METAR's cloud layers (FEW/SCT/BKN/OVC and VV), for the
        cross-section's airport column (#1139). ``[]`` when it reports no
        cloud (CAVOK, NSC...), None without a METAR or when it cannot be
        parsed. Same parser as the verification rows (``tasks.metar_clouds``),
        so no client reads the raw text."""
        from weatherbrief.tasks.metar_clouds import metar_cloud_layers

        layers = metar_cloud_layers(self.metar_raw, self.metar_time)
        if layers is None:
            return None
        return [MetarCloudLayer.model_validate(layer) for layer in layers]

    @computed_field
    @property
    def metar_cavok(self) -> bool:
        from weatherbrief.analysis.airport_card import sky_text

        return sky_text(self.metar_raw)[1]

    @computed_field
    @property
    def metar_wind_short(self) -> str | None:
        """"290/15G25", "VRB 03", "Calm"."""
        from weatherbrief.analysis.airport_card import wind_short

        return wind_short(self.metar_wind_dir, self.metar_wind_speed_kt, self.metar_wind_gust_kt)

    @computed_field
    @property
    def metar_weather_words(self) -> list[WeatherWord]:
        """The present weather in words with an icon kind ("-DZ" → "Light drizzle")."""
        from weatherbrief.analysis.airport_card import weather_words

        return [WeatherWord(**w) for w in weather_words(self.metar_weather)]

    @computed_field
    @property
    def metar_crosswind(self) -> CrosswindReading | None:
        """The METAR wind's crosswind on its best runway end (``runway_wind``)."""
        from weatherbrief.analysis.airport_card import crosswind_reading

        reading = crosswind_reading(self.runway_wind, "metar")
        return CrosswindReading(**reading) if reading is not None else None

    @computed_field
    @property
    def proxy_caption(self) -> str | None:
        """The gray line clients show under a proxied terminal (#767):
        "using EGLL as proxy · 8 NM NE", or "METAR EGLF (4 NM N) · TAF EGLL
        (12 NM NE)" when the two differ ("TAF EGLK" for the field's own,
        "TAF none" for neither). Server-built so web, iOS and the agents show
        one string. None when the field reports itself."""
        m, t = self.metar_proxy, self.taf_proxy
        if m is None and t is None:
            return None
        if m is not None and t is not None and m.icao == t.icao:
            return f"using {m.icao} as proxy · {m.where}"

        def name(proxy: ObsProxy | None, own: bool) -> str:
            if proxy is not None:
                return f"{proxy.icao} ({proxy.where})"
            return self.icao if own else "none"

        return (
            f"METAR {name(m, self.has_metar or bool(self.metar_raw))}"
            f" · TAF {name(t, self.has_taf or bool(self.taf_raw))}"
        )

    @computed_field
    @property
    def proxy_line(self) -> str | None:
        """The caption named for its field, for the line above an observations
        table (#776), where the field has no row of its own: "EGTF: using EGLL
        as proxy · 8 NM NE". Server-built so the web, iOS and the PDF report
        show one string. None when the field reports itself."""
        caption = self.proxy_caption
        return f"{self.icao}: {caption}" if caption is not None else None

    def taf_at_eta_line(self) -> str:
        """One-line TAF reading at ETA, shared by the LLM context and the text digest.

        ``TAF at ETA [MVFR], TEMPO [IFR] (TSRA CB)`` — prevailing category, the
        worse temporary group if any, significant weather. An expired TAF says
        so with its validity, so the digest cannot quote it as current.
        """
        if self.taf_valid_at_eta is False:
            window = ""
            if self.taf_valid_from is not None and self.taf_valid_to is not None:
                window = (
                    f" (latest TAF valid {self.taf_valid_from:%d/%H}Z"
                    f"-{self.taf_valid_to:%d/%H}Z)"
                )
            return f"TAF: none valid at ETA{window}"
        if self.taf_valid_at_eta is None:
            # Packs built before #610 carry only the single-group reading.
            category = f" [{self.taf_flight_category_at_eta}]" if self.taf_flight_category_at_eta else ""
            trend = f" ({self.taf_trend_type})" if self.taf_trend_type else ""
            return f"TAF at ETA{category}{trend}"

        line = "TAF at ETA"
        if self.taf_prevailing_category_at_eta:
            line += f" [{self.taf_prevailing_category_at_eta}]"
        if self.taf_temporary_category_at_eta:
            line += f", {self.taf_temporary_type or 'TEMPO'} [{self.taf_temporary_category_at_eta}]"
        if self.taf_significant_weather:
            line += f" ({' '.join(self.taf_significant_weather)})"
        if self.taf_trend is not None:
            line += f"; trend: {self.taf_trend.text()}"
        return line


class ObservationComparison(BaseModel):
    """Comparison of one airport's observations vs nearest model prediction.

    Made at the METAR's observation time (#1105): the model hour nearest the
    report, not the airport's ETA, so a morning METAR is weighed against what
    the model had for that morning. ``model_category_at_eta`` says where the
    model goes by the ETA. Packs built before #1105 compared at the ETA and
    carry none of the time fields.
    """

    icao: str
    obs_category: str | None = None
    model_category: str | None = None
    category_match: str  # "CONFIRMING" / "SIGNIFICANT" / "CONFLICTING"
    ceiling_delta_ft: int | None = None
    visibility_delta_m: float | None = None
    wind_speed_delta_kt: float | None = None
    model_wind_dir: float | None = None
    model_wind_speed_kt: float | None = None
    model_wind_gust_kt: float | None = None
    model_wind_advisory: str | None = None
    model_best_runway_id: str | None = None
    model_crosswind_kt: float | None = None
    wind_advisory_match: str | None = None
    detail: str = ""
    # When the comparison was made (#1105). ``obs_time`` is the METAR's
    # observation time; ``model_time`` the model hour compared with it;
    # ``eta`` the airport's ETA; ``hours_before_eta`` = ETA − obs_time
    # (negative once the ETA has passed). ``model_category_at_eta`` is the
    # same model at the ETA, set only when that is a different hour.
    obs_time: datetime | None = None
    model_time: datetime | None = None
    eta: datetime | None = None
    hours_before_eta: float | None = None
    model_category_at_eta: str | None = None

    def context_line(self) -> str:
        """The digest's line for this comparison (LLM context and text
        digest): ``[SIGNIFICANT] EDMA 0550Z (2.4 h before ETA): METAR MVFR vs
        model VFR at 06Z; model VFR at ETA 0815Z``. The observation time and
        its gap to the ETA come first, so a morning report is not read as the
        conditions at departure."""
        head = f"[{self.category_match}] {self.icao}"
        if self.obs_time is not None:
            head += f" {as_utc(self.obs_time):%H%M}Z"
            gap = self.hours_before_eta
            if gap is not None:
                if gap >= 0.5:
                    head += f" ({gap:.1f} h before ETA)"
                elif gap <= -0.5:
                    head += f" ({-gap:.1f} h after ETA)"
                else:
                    head += " (at ETA)"
        return f"{head}: {self.detail}"


class RouteObservations(BaseModel):
    """Complete METAR/TAF picture along the route."""

    corridor_nm: float
    fetch_time: datetime
    airports_found: int
    airports_with_metar: int
    airports_with_taf: int
    airports: list[AirportObservation] = Field(default_factory=list)
    comparisons: list[ObservationComparison] = Field(default_factory=list)
    worst_metar_category: str | None = None
    worst_taf_category: str | None = None
    has_conflicts: bool = False
    phenomena_along_route: list[str] = Field(default_factory=list)
    # Airports whose METAR / TAF request failed in this fetch. Their row holds
    # the report known before it, at its own time, or none if there was none;
    # none then does not mean the airport does not report.
    metar_failed: list[str] = Field(default_factory=list)
    taf_failed: list[str] = Field(default_factory=list)

    @property
    def metars_refreshed(self) -> bool:
        """False when the METAR request failed for every airport."""
        return not self.airports or any(a.icao not in self.metar_failed for a in self.airports)

    def airport(self, icao: str | None) -> AirportObservation | None:
        """The row filed under ``icao`` (case-insensitive), or None."""
        if not icao:
            return None
        icao = icao.upper()
        return next((a for a in self.airports if a.icao.upper() == icao), None)

    def terminal(
        self,
        icao: str | None,
        *,
        metar_station: str | None = None,
        taf_station: str | None = None,
    ) -> "TerminalObservation | None":
        """The weather a terminal (departure, destination) is flown on (#767).

        The field's own METAR/TAF, or its proxy's when ``metar_proxy`` /
        ``taf_proxy`` names one. Every terminal consumer reads through this
        instead of looking the field up by ICAO, so a proxied field is never
        blank on one surface and filled on another. ``metar_station`` /
        ``taf_station`` force the station read (the significance classifier
        compares a station with *itself* across a proxy switch). None when the
        field is not in the corridor list at all.
        """
        field = self.airport(icao)
        if field is None:
            return None
        metar_proxy, taf_proxy = field.metar_proxy, field.taf_proxy
        if metar_station is not None and metar_station.upper() != field.icao.upper():
            if metar_proxy is None or metar_proxy.icao.upper() != metar_station.upper():
                metar_proxy = ObsProxy(icao=metar_station.upper(), distance_nm=0.0)
        elif metar_station is not None:
            metar_proxy = None
        if taf_station is not None and taf_station.upper() != field.icao.upper():
            if taf_proxy is None or taf_proxy.icao.upper() != taf_station.upper():
                taf_proxy = ObsProxy(icao=taf_station.upper(), distance_nm=0.0)
        elif taf_station is not None:
            taf_proxy = None
        metar_row = self.airport(metar_proxy.icao) if metar_proxy else field
        taf_row = self.airport(taf_proxy.icao) if taf_proxy else field
        return TerminalObservation(
            field=field,
            metar_row=metar_row,
            taf_row=taf_row,
            metar_proxy=metar_proxy,
            taf_proxy=taf_proxy,
        )


_METAR_ADVISORY = ("metar_wind_advisory", "metar_best_runway_id", "metar_crosswind_kt", "metar_headwind_kt")
_TAF_ADVISORY = ("taf_wind_advisory", "taf_best_runway_id", "taf_crosswind_kt", "taf_headwind_kt")
# Provenance stays the field's, never the station's.
_PROVENANCE = ("metar_proxy", "taf_proxy")


class TerminalObservation(BaseModel):
    """A terminal's effective METAR/TAF and where each comes from (#767).

    Not serialized: built on demand by :meth:`RouteObservations.terminal`.
    ``metar_row`` / ``taf_row`` are the rows the reports live on (the field
    itself, or the proxy station's own row; None when that station is not in
    the corridor list this time).
    """

    field: AirportObservation
    metar_row: AirportObservation | None = None
    taf_row: AirportObservation | None = None
    metar_proxy: ObsProxy | None = None
    taf_proxy: ObsProxy | None = None
    # The BECMG/FM changes from the fetch to ETA + 1 h and their direction
    # (#1105). None without a TAF valid then, or on packs built before it.
    taf_trend: TafTrend | None = None

    @property
    def icao(self) -> str:
        return self.field.icao

    @property
    def proxied(self) -> bool:
        return self.metar_proxy is not None or self.taf_proxy is not None

    @property
    def metar_station(self) -> str | None:
        """ICAO the METAR comes from, None when there is no METAR."""
        row = self.metar_row
        if row is None or not (row.has_metar or row.metar_raw):
            return None
        return row.icao

    @property
    def taf_station(self) -> str | None:
        row = self.taf_row
        if row is None or not (row.has_taf or row.taf_raw):
            return None
        return row.icao

    @property
    def label(self) -> str:
        """"EGTF (via EGLL)" — the field, and the station when it is proxied.
        Every message about a proxied terminal names both (#767 decision 8)."""
        via = []
        for proxy in (self.metar_proxy, self.taf_proxy):
            if proxy is not None and proxy.icao not in via:
                via.append(proxy.icao)
        return f"{self.icao} (via {', '.join(via)})" if via else self.icao

    @property
    def caption(self) -> str | None:
        """The gray line under the terminal (``AirportObservation.proxy_caption``)."""
        return self.field.proxy_caption

    @property
    def proxy_note(self) -> str | None:
        """For the digests: "EGTF has no METAR or TAF; EGLL (8 NM NE,
        elevation +3 ft) used as proxy". None when unproxied."""
        m, t = self.metar_proxy, self.taf_proxy
        if m is None and t is None:
            return None

        def station(p: ObsProxy) -> str:
            elev = (
                f", elevation {p.elevation_diff_ft:+d} ft" if p.elevation_diff_ft is not None else ""
            )
            return f"{p.icao} ({p.where}{elev})"

        if m is not None and t is not None and m.icao == t.icao:
            return f"{self.icao} has no METAR or TAF; {station(m)} used as proxy"
        notes = []
        if m is not None:
            notes.append(f"{self.icao} has no METAR; {station(m)} used as METAR proxy")
        if t is not None:
            notes.append(f"{self.icao} has no TAF; {station(t)} used as TAF proxy")
        return "; ".join(notes)

    def effective(self) -> AirportObservation:
        """The field's row with the station's METAR and TAF fields laid in.

        For *policy* only (significance, glance categories): it carries the
        station's raw text so convective tags read the same, so never render
        its ``metar_raw`` as the field's — show the station's own row. The
        wind advisories are recomputed on the **field's** runways (the
        picture on ``field.runway_wind``), since that is where the pilot lands.
        """
        if not self.proxied:
            return self.field
        update: dict = {}
        if self.metar_proxy is not None:
            update.update(_fields(self.metar_row, "metar_", _METAR_ADVISORY))
            update["has_metar"] = bool(self.metar_row and self.metar_row.has_metar)
            update.update(_field_advisory(self.field, update, "metar"))
        if self.taf_proxy is not None:
            update.update(_fields(self.taf_row, "taf_", _TAF_ADVISORY))
            update["has_taf"] = bool(self.taf_row and self.taf_row.has_taf)
            update.update(_field_advisory(self.field, update, "taf"))
        return self.field.model_copy(update=update)


def _fields(row: AirportObservation | None, prefix: str, skip: tuple[str, ...]) -> dict:
    """``row``'s report fields (``metar_*`` / ``taf_*``), or all empty."""
    blank = AirportObservation(icao="", distance_from_route_nm=0.0, nearest_waypoint_icao="")
    src = row if row is not None else blank
    return {
        name: getattr(src, name)
        for name in AirportObservation.model_fields
        if name.startswith(prefix) and name not in skip and name not in _PROVENANCE
    }


def _field_advisory(field: AirportObservation, report: dict, kind: str) -> dict:
    """The ``kind`` (metar/taf) wind advisory of ``report``'s wind on the
    field's runways, or all None when the field has no runway data."""
    keys = _METAR_ADVISORY if kind == "metar" else _TAF_ADVISORY
    empty = dict.fromkeys(keys)
    runways = field.runway_wind.runways if field.runway_wind is not None else []
    if not runways:
        return empty
    from weatherbrief.analysis.runway_wind import runway_ends_of
    from weatherbrief.tasks.route_weather import compute_wind_advisory

    adv, rwy, xw, hw = compute_wind_advisory(
        report.get(f"{kind}_wind_dir"), report.get(f"{kind}_wind_speed_kt"),
        report.get(f"{kind}_wind_gust_kt"), runway_ends_of(runways),
    )
    if adv is None:
        return empty
    return dict(zip(keys, (adv, rwy, xw, hw)))


class SigmetAlongRoute(BaseModel):
    """One SIGMET intersecting the route corridor (flat, serializable).

    Retains the polygon outline, the affected enroute span and the vertical
    band so a later cross-section/map overlay of the impacted area can be
    built without re-fetching.
    """

    fir_id: str
    fir_name: str | None = None
    hazard: str | None = None  # TURB / ICE / TS / MTW / VA ...
    qualifier: str | None = None  # SEV / EMBD / ISOL ...
    base_ft: int | None = None
    top_ft: int | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    direction: str | None = None  # movement, e.g. "NE" (None if stationary)
    speed_kt: int | None = None
    raw_text: str = ""
    # Route-intersection metadata from RouteSigmetService.
    matched_firs: list[str] = Field(default_factory=list)
    min_distance_nm: float | None = None
    enroute_distance_from_nm: float | None = None
    enroute_distance_to_nm: float | None = None
    # Polygon outline as (lon, lat) vertices — kept for a future
    # cross-section/map overlay of the affected area.
    coords: list[tuple[float, float]] = Field(default_factory=list)
    # Where coords came from (euro_aip SigmetReport.coords_source): "awc",
    # "text" (parsed from raw_text, AWC sent none, #897) or None (no geometry,
    # so the SIGMET was matched by FIR only).
    coords_source: str | None = None


#: What every surface says for a block whose fetch failed (#734): the empty
#: list means "not checked", never "none". Web (i18n ``sigmets.unavailable``)
#: and iOS (``RouteSigmetsView``) carry their own copy of this wording.
SIGMETS_UNAVAILABLE_TEXT = (
    'SIGMETs unavailable at briefing time (source did not respond). '
    'Not checked, not "none": check SIGMETs before departure.'
)


class RouteSigmets(BaseModel):
    """SIGMETs affecting the route corridor (D-0 real-time info)."""

    corridor_nm: float
    fetch_time: datetime
    altitude_low_ft: int | None = None
    altitude_high_ft: int | None = None
    time_window_from: datetime | None = None
    time_window_to: datetime | None = None
    route_firs: list[str] = Field(default_factory=list)
    sigmets: list[SigmetAlongRoute] = Field(default_factory=list)
    # The SIGMET source's base query succeeded (#686). False: ``sigmets`` is
    # empty because the fetch failed, not because none are listed.
    fetch_ok: bool = True
    # When the source was successfully queried (now, then each lookahead step
    # up to the first failure), so a missing pending SIGMET can be told
    # cancelled from out of reach (euro_aip ``isigmet_covers``). None: unknown
    # (older packs, sources that do not report it).
    queried_at: list[datetime] | None = None

    @computed_field
    @property
    def count(self) -> int:
        return len(self.sigmets)

    @computed_field
    @property
    def hazards(self) -> list[str]:
        """Sorted union of hazard types across the matched SIGMETs."""
        return sorted({s.hazard for s in self.sigmets if s.hazard})

    @computed_field
    @property
    def has_severe(self) -> bool:
        return any(
            s.qualifier and s.qualifier.upper() == "SEV" for s in self.sigmets
        )


class RefreshDelta(BaseModel):
    """What got *worse* between the previous real-time state and this refresh.

    Deterministic (no LLM): drives the "conditions worsened since last update"
    banner. Improvements are intentionally not reported — the banner only warns.
    ``messages`` use language-neutral aviation shorthand (ICAO codes, flight
    categories, FIR/SIGMET ids) so they need no per-locale translation.
    """

    worsened: bool = False
    messages: list[str] = Field(default_factory=list)
    computed_at: datetime | None = None


class RealtimeRefreshResult(BaseModel):
    """Combined output of the cheap D-0 real-time refresh seam: fresh
    METAR/TAF observations plus route SIGMETs (issue #167 seam, #168 SIGMET)
    and re-sampled observed conditions (#574).

    ``observed`` re-reads locally-held radar/lightning/satellite frames rather
    than fetching, which is what lets it ride along on the cheap path.  It is
    ``None`` where the observed collector is not enabled.
    """

    observations: RouteObservations
    sigmets: RouteSigmets | None = None
    delta: RefreshDelta | None = None
    observed: ObservedConditions | None = None
    # Set when the refresh was persisted to the flight's live layer (#637):
    # the stored layer's timestamp and its changes since the briefing.
    live_updated_at: datetime | None = None
    changes: "LiveChanges | None" = None


from weatherbrief.models.live import LiveChanges  # noqa: E402  (cycle: live imports this module)

RealtimeRefreshResult.model_rebuild()
