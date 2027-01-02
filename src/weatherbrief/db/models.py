"""SQLAlchemy ORM models for weather-specific tables.

Shared models (UserRow, ApiTokenRow, UserPreferencesRow, CostLedgerRow) come
from flyfun_common.db.models. All models share the same Base so that cross-table
ForeignKey references work correctly.
"""

from __future__ import annotations

from datetime import date as date_t, datetime, timezone

from sqlalchemy import BigInteger, Boolean, Date, DateTime, Double, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.orm import Mapped, mapped_column, relationship

from weatherbrief.db.types import TZDateTime

# Re-export shared models so existing imports from weatherbrief.db.models still work
from flyfun_common.db.models import (  # noqa: F401
    Base,
    UserRow,
    ApiTokenRow,
    UserPreferencesRow,
    CostLedgerRow,
)
from flyfun_common.oauth import (  # noqa: F401 — register OAuth tables on Base
    OAuthClientRow,
    OAuthAuthorizationCodeRow,
    OAuthRefreshTokenRow,
)

# Register analytics tables on Base so init_shared_db picks them up in dev.
from weatherbrief.analytics.models import (  # noqa: F401
    AnalyticsBriefingDimRow,
    AnalyticsBriefingFeatureDailyRow,
    AnalyticsEventDailyRow,
    AnalyticsEventRow,
    AnalyticsFlightDimRow,
    AnalyticsSessionRow,
)


#: Max length of ``flights.description`` (#587); mirrored by the API validators.
FLIGHT_DESCRIPTION_MAX_LEN = 500


class UserAircraftRow(Base):
    __tablename__ = "user_aircraft"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    icao_type: Mapped[str] = mapped_column(String(4))  # e.g. SR22, C172
    tail_number: Mapped[str | None] = mapped_column(String(10), nullable=True)
    nickname: Mapped[str | None] = mapped_column(String(50), nullable=True)
    is_ifr: Mapped[bool] = mapped_column(Boolean, default=False)
    is_fiki: Mapped[bool] = mapped_column(Boolean, default=False)
    cruise_speed_kt: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ceiling_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Climb / descent overrides for the briefing's flight path (#1005). NULL =
    # the class preset of the ICAO category (analysis/flight_path.py PRESETS).
    is_turbo: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False,
    )
    # The preset the pilot picked in the aircraft form (an id of PRESETS);
    # NULL = follow the ICAO type (preset_for). The overrides apply on top.
    performance_preset: Mapped[str | None] = mapped_column(String(24), nullable=True)
    climb_ias_kt: Mapped[int | None] = mapped_column(Integer, nullable=True)
    climb_rate_fpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    descent_rate_fpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    descent_angle_deg: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    # Synthesised by ensure_default_aircraft / migration 103 for a user who
    # never set one up (#777). Cleared by any PUT; a POST while it is the
    # user's only aircraft replaces it.
    is_placeholder: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    user: Mapped[UserRow] = relationship(UserRow)


class FlightProfileRow(Base):
    __tablename__ = "flight_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100), default="Default")
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    settings_json: Mapped[str] = mapped_column(Text, default="{}")
    system_template_key: Mapped[str | None] = mapped_column(
        String(50), nullable=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    user: Mapped[UserRow] = relationship(UserRow)
    flights: Mapped[list[FlightRow]] = relationship(back_populates="profile")


class FlightTripRow(Base):
    """A pilot-defined group of flights whose viability is conjunctive.

    A trip happens only if **all** its remaining legs work, and the set of legs
    that must work shrinks as the trip is flown. The container carries the
    pilot's naming, the trip-level refresh/notify controls and the persisted AI
    summary; everything else (order, chain status, the binding leg) is *derived*
    from the members at read time — see ``weatherbrief.trips``.

    Deliberately not stored here:

    * **leg position** — order comes from ``departure_time``, so a ``/move``
      that reschedules a leg needs no fixup;
    * **the deterministic chain aggregate** — it is stale the moment any leg
      refreshes, so it is computed per request and never persisted.

    Membership is a single nullable ``FlightRow.trip_id`` (``SET NULL``), not a
    join table: one leg belongs to at most one trip, and the hot flights-list
    query stays join-free. ``SET NULL`` means deleting a trip never deletes
    flights — the flights own the packs, and the packs cost real money.
    """

    __tablename__ = "flight_trips"

    #: Short base62 token, like ``FlightRow.share_code`` — so a later
    #: share-a-trip feature needs no id migration.
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200), default="")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    auto_refresh: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    auto_refresh_hour: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Trip-level briefing-notification override. Precedence when a leg
    #: refreshes: the leg's own non-default ``notify_override`` wins, else this,
    #: else the account-level scope.
    notify_override: Mapped[str] = mapped_column(
        String(16), default="default", server_default="default"
    )
    #: The short ``/t/{code}`` token, mirroring ``FlightRow.share_code``.
    #: Allocated at create and lazily on first read (migration 096 backfilled
    #: the rest). A link shortener, never the permission: whether a non-owner
    #: may read the trip is ``storage.trips.is_shareable``'s answer.
    share_code: Mapped[str | None] = mapped_column(
        String(16), nullable=True, unique=True, index=True
    )
    #: Haiku trip paragraph. Persisted (unlike the deterministic aggregate)
    #: precisely because it costs money: ``ai_summary_key`` is a hash of the
    #: member ``(flight_id, fetch_timestamp)`` tuples, so unchanged inputs never
    #: pay twice.
    ai_summary_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_summary_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ai_summary_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    #: Serial trip-refresh driver state (see ``api/trip_refresh.py``). NULL when
    #: no trip refresh is in flight. The state is deliberately small — the run
    #: id plus the ordered leg list, what is still pending, and per-leg outcomes
    #: — because every leg is an ordinary durable refresh job underneath.
    refresh_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    refresh_state_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    refresh_started_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TZDateTime, default=lambda: datetime.now(timezone.utc)
    )

    user: Mapped[UserRow] = relationship(UserRow)


class FlightRow(Base):
    __tablename__ = "flights"

    id: Mapped[str] = mapped_column(String(256), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    profile_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("flight_profiles.id", ondelete="SET NULL"), nullable=True
    )
    aircraft_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user_aircraft.id", ondelete="SET NULL"), nullable=True
    )
    # Trip membership (issue #602). At most one trip per leg — "which legs are
    # still needed" has no multi-trip reading. SET NULL: deleting a trip unlinks
    # its legs, never deletes them.
    trip_id: Mapped[str | None] = mapped_column(
        String(16), ForeignKey("flight_trips.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    # Wide enough for 32 waypoints (``MAX_ROUTE_WAYPOINTS``) that are all inline
    # DMS coordinates: 32 * 15 characters + 31 separators = 511.
    route_name: Mapped[str] = mapped_column(String(512), default="")
    # Free-text purpose / description the pilot gives the flight (#587).
    description: Mapped[str | None] = mapped_column(
        String(FLIGHT_DESCRIPTION_MAX_LEN), nullable=True
    )
    waypoints_json: Mapped[str] = mapped_column(Text, default="[]")
    departure_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cruise_altitude_ft: Mapped[int] = mapped_column(Integer, default=8000)
    flight_ceiling_ft: Mapped[int] = mapped_column(Integer, default=18000)
    flight_duration_hours: Mapped[float] = mapped_column(default=0.0)
    private: Mapped[bool] = mapped_column(Boolean, default=False)
    # What a non-owner viewer sees of the live progress (#760):
    # none | along_route | full (tasks/live_layer.POSITION_SHARING_VALUES).
    position_sharing: Mapped[str] = mapped_column(
        String(16), default="along_route", server_default="along_route"
    )
    # Exempt from every retention tier (tasks/retention.py): flights a talk or
    # write-up links to must keep their full packs. scripts/ops/pin_flight.py.
    retention_pinned: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0"
    )
    auto_refresh: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_refresh_hour: Mapped[int | None] = mapped_column(Integer, nullable=True)
    alt_departure_time: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    # Timing-scenario flexibility mode (timing-scenario-plan.md):
    # none | alternate | same_day | prev_day | next_day. "alternate" grades the
    # single alt_departure_time; the day modes run the departure-window scan.
    flexibility: Mapped[str] = mapped_column(String(16), default="none")
    # Per-flight briefing-notification override (ios-app-briefing-notifications.md):
    # default (follow the global scope) | notify (push/email on ANY completion of
    # this flight) | mute (never notify for this flight). Independent of
    # auto_refresh — a "notify" flight with auto_refresh off is the Siri-loop case.
    notify_override: Mapped[str] = mapped_column(String(16), default="default")
    last_auto_refresh_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    verification_status: Mapped[str | None] = mapped_column(
        String(16), nullable=True, default=None
    )
    # Original Field-15 input the pilot typed (see weatherbrief.models.Flight).
    raw_route: Mapped[str | None] = mapped_column(String(4000), nullable=True)
    parser_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Planned cruise level changes (#1106): JSON list of {"waypoint", "level_ft"}
    # from the route's ICAO speed / level groups. NULL = one level.
    level_changes_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Random 8-char base62 token for short share links (/s/{code}).
    # Nullable for legacy/test rows; create_flight always sets one.
    share_code: Mapped[str | None] = mapped_column(
        String(16), nullable=True, unique=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    user: Mapped[UserRow] = relationship(UserRow)
    profile: Mapped[FlightProfileRow | None] = relationship(back_populates="flights")
    aircraft: Mapped[UserAircraftRow | None] = relationship(UserAircraftRow)
    packs: Mapped[list[BriefingPackRow]] = relationship(
        back_populates="flight", cascade="all, delete-orphan"
    )
    debrief: Mapped["FlightDebriefRow | None"] = relationship(
        back_populates="flight", uselist=False, cascade="all, delete-orphan"
    )


class FlightDebriefRow(Base):
    """Pilot post-flight judgement (cancelled / flown), one per flight.

    Sidecar table — kept independent from FlightRow so the row can be
    upserted without touching the flight definition. Cascade-deletes when
    the flight is removed; the presence of any row exempts all of the
    flight's packs from T2 retention (see tasks/retention.py).
    """

    __tablename__ = "flight_debriefs"

    flight_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("flights.id", ondelete="CASCADE"), primary_key=True
    )
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    reasons_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcomes_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Which form wrote the row (#1023): ``questions`` = the flown outcomes are
    # derived from the debrief answers (``flight_debrief_answers``);
    # ``legacy`` = the old 8-category form, whose "consistent" defaults are
    # biased. NULL only on a row the old form wrote for a cancelled /
    # monitoring flight before migration 121 (backfilled to ``legacy``).
    form: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    flight: Mapped[FlightRow] = relationship(back_populates="debrief")


class FlightDebriefAnswerRow(Base):
    """One answer to one debrief question (#1023).

    The question is stored as it was asked (``question_json``: text, stretch,
    time, flown level and its source) with the forecast it was asked about
    (``forecast_json``: per-model severity, base and top at the stretch), so a
    later change of the rules (``rules_version``) cannot reinterpret it. These
    rows feed verification (#792). Cascade-deletes with the flight.
    """

    __tablename__ = "flight_debrief_answers"
    __table_args__ = (
        UniqueConstraint("flight_id", "question_id", name="uq_flight_debrief_answer"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    flight_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("flights.id", ondelete="CASCADE"), nullable=False, index=True
    )
    question_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    answer: Mapped[str] = mapped_column(String(32), nullable=False)
    avoided: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    answered_at: Mapped[datetime] = mapped_column(TZDateTime(), nullable=False)
    rules_version: Mapped[str] = mapped_column(String(16), nullable=False)
    question_json: Mapped[str] = mapped_column(Text, nullable=False)
    forecast_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class FlightDebriefReportRow(Base):
    """The debrief report as built once at window close (#1023).

    Written by the window-close job (``tasks/debrief_close.py``), one row per
    flight, never rebuilt: its presence is what ``debrief_ready`` means and
    what stops a second push. ``questions_json`` keeps the questions asked
    (id, kind, text) so the flights list and the agents read them without
    rebuilding the report. ``push_outcome``: ``sent`` | ``shadow`` |
    ``skipped:<reason>`` | ``none`` (not interesting enough) | ``failed``.
    """

    __tablename__ = "flight_debrief_reports"

    flight_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("flights.id", ondelete="CASCADE"), primary_key=True
    )
    built_at: Mapped[datetime] = mapped_column(TZDateTime(), nullable=False)
    rules_version: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    headline: Mapped[str | None] = mapped_column(Text, nullable=True)
    differs_from_forecast: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    interesting: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reasons_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    questions_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    push_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    push_outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pushed_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)


class FlightForecastRecordRow(Base):
    """Forecast vs observed along one flight, for calibration (#792).

    One row per route bin (or airport) × domain × model, written once at
    window close from the debrief report (``tasks/debrief_close.py``,
    ``analysis/forecast_compare.records_from_report``). Every flight with a
    report gets rows, cancelled and no-Start ones too (owner, 2026-12-29,
    "for now"): ``time_base`` and ``cancelled`` say which, and the pilot's
    later decision is joined from ``flight_debriefs`` at query time. Kept
    forever (not touched by retention), so it outlives the T1 strip and the
    90-day ``live_snapshots``; cascade-deletes with the flight (the owner's
    data). ``raw_json`` holds the raw values a later ``rules_version`` can
    re-score from. Read by ``verify debrief-score``.
    """

    __tablename__ = "flight_forecast_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    flight_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("flights.id", ondelete="CASCADE"), nullable=False, index=True
    )
    built_at: Mapped[datetime] = mapped_column(TZDateTime(), nullable=False)
    rules_version: Mapped[str] = mapped_column(String(16), nullable=False)
    # convection | airport_category
    domain: Mapped[str] = mapped_column(String(24), nullable=False)
    # a model slot key, "any" (the briefing as a whole) or "taf"
    model: Mapped[str] = mapped_column(String(16), nullable=False)
    from_nm: Mapped[float | None] = mapped_column(Float, nullable=True)
    to_nm: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The airport of an airport row.
    place: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # When the aircraft was there (on ``time_base``).
    at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)
    pack_timestamp: Mapped[str | None] = mapped_column(String(40), nullable=True)
    lead_h: Mapped[float | None] = mapped_column(Float, nullable=True)
    # observed | partial | planned (the recap's time base)
    time_base: Mapped[str | None] = mapped_column(String(16), nullable=True)
    cancelled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    forecast: Mapped[str] = mapped_column(String(32), nullable=False)
    observed: Mapped[str] = mapped_column(String(32), nullable=False)
    # as_forecast | not_forecast | better | worse | unverifiable
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    raw_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class FlightFactsRow(Base):
    """Small durable per-flight record for the past-flights finder (#1031).

    1:1 sidecar to ``flights``, never touched by retention: T2 deletes a
    flight's packs (and with them ``advisory_summary_json`` and
    ``route_advisories.json``), this row keeps what the archive filters,
    map and calendar need. Written by ``storage/flight_facts.py``
    (``update_flight_facts``), which is the only writer.

    ``forecast_tags_json``: worst status per debrief tag, amber or worse
    only (``{"ICE": "red", "TS": "amber"}``), from the pack
    ``default_forecast_pack`` chose (``forecast_pack_ts``). ``tags_recorded``
    False means "not recorded" (no pack could be read), never "no hazard".
    ``forecast_frozen_at`` set once the departure is behind the flight: the
    tags no longer follow new packs.
    """

    __tablename__ = "flight_facts"

    flight_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("flights.id", ondelete="CASCADE"), primary_key=True
    )
    departure_icao: Mapped[str | None] = mapped_column(String(16), nullable=True)
    destination_icao: Mapped[str | None] = mapped_column(String(16), nullable=True)
    departure_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    departure_lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    destination_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    destination_lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    # [[lat, lon], ...] through every resolved waypoint, rounded to 3 dp.
    route_line_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    distance_nm: Mapped[float | None] = mapped_column(Float, nullable=True)
    forecast_tags_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    forecast_pack_ts: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)
    tags_recorded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    forecast_frozen_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)
    # Sorted tag list from the debrief answers and cancel reasons.
    reported_tags_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # flown | cancelled | monitoring; NULL = no debrief.
    decision: Mapped[str | None] = mapped_column(String(16), nullable=True)
    debriefed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    interesting: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    differs_from_forecast: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime(), nullable=False)


class FlightSubscriptionRow(Base):
    """Read-only subscription to another user's flight.

    Owners cannot subscribe to their own flights. Privacy flip on the parent
    flight filters it out of subscriber list queries (see storage/flights.py).
    """

    __tablename__ = "flight_subscriptions"
    __table_args__ = (
        UniqueConstraint("flight_id", "user_id", name="uq_flight_subs_flight_user"),
        Index("ix_flight_subs_flight", "flight_id"),
        Index("ix_flight_subs_user", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    flight_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("flights.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    flight: Mapped[FlightRow] = relationship(FlightRow)
    user: Mapped[UserRow] = relationship(UserRow)


class BriefingPackRow(Base):
    __tablename__ = "briefing_packs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    flight_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("flights.id", ondelete="CASCADE"), index=True
    )
    fetch_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    days_out: Mapped[int] = mapped_column(Integer)
    has_gramet: Mapped[bool] = mapped_column(Boolean, default=False)
    # Why a pack has no GRAMET (#994): not_linked / disabled / historical /
    # daily_limit / failed / expired (retention dropped it). NULL when it has
    # one, and on pre-#994 packs.
    gramet_skip_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    has_skewt: Mapped[bool] = mapped_column(Boolean, default=False)
    has_digest: Mapped[bool] = mapped_column(Boolean, default=False)
    # Profile AI toggle for this pack. server_default="1" so pre-existing rows
    # read as "digest was requested" — preserves the old has_digest semantics
    # for legacy packs (see BriefingPackMeta.llm_digest_requested).
    llm_digest_requested: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1",
    )
    assessment: Mapped[str | None] = mapped_column(String(16), nullable=True)
    assessment_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Compact RED/AMBER advisory breakdown (AdvisorySummary JSON) denormalized
    # at briefing-build time for the flights-list card chips. NULL for packs
    # created before issue #276 / before their next refresh.
    advisory_summary_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Long-range outlook (beyond the GRIB horizon), shown instead of the
    # traffic-light assessment. Mutually exclusive with ``assessment``.
    outlook: Mapped[str | None] = mapped_column(String(32), nullable=True)
    outlook_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Root run id of the digest LLM call (issue #244). NULL for provisional
    # rows (digest not yet run) and packs created before #244. Kept for trace
    # correlation only.
    digest_trace_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    artifact_path: Mapped[str] = mapped_column(Text, default="")
    model_init_times_json: Mapped[str] = mapped_column(Text, default="{}")
    grib_init_times_json: Mapped[str] = mapped_column(Text, default="{}")
    model_sources_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    models_skipped_region_json: Mapped[str] = mapped_column(Text, default="[]")
    diagnostics_json: Mapped[str] = mapped_column(Text, default="[]")
    alt_assessment: Mapped[str | None] = mapped_column(String(16), nullable=True)
    alt_assessment_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    has_alt_advisories: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # DWD Surface Analysis & Forecast section.
    # Bytes live in the shared DATA_DIR/dwd_charts/<run_cycle>/ cache; this
    # row only stores references. NULL run_cycle = section unavailable for
    # this pack (out of coverage, beyond horizon, or refresh failed).
    dwd_charts_run_cycle: Mapped[str | None] = mapped_column(String(32), nullable=True)
    dwd_charts_default_id: Mapped[str | None] = mapped_column(String(8), nullable=True)
    dwd_charts_in_coverage: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0",
    )
    dwd_charts_within_horizon: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0",
    )
    # Met Office surface-pressure charts — second front-chart source.
    # Bytes live in DATA_DIR/metoffice_charts/<run_cycle>/.
    metoffice_charts_run_cycle: Mapped[str | None] = mapped_column(String(32), nullable=True)
    metoffice_charts_default_id: Mapped[str | None] = mapped_column(String(8), nullable=True)
    metoffice_charts_in_coverage: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0",
    )
    metoffice_charts_within_horizon: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0",
    )
    # Météo-France TEMSI. Bytes live in DATA_DIR/meteofrance_charts/<valid>/.
    # A JSON *list* of {zone, run_cycle} picker options rather than the sibling
    # sources' single run_cycle: AEROWEB keys charts by absolute valid time, so
    # a chart is a (zone, validity) pair and the picker lists pairs.
    meteofrance_charts_options_json: Mapped[str] = mapped_column(
        Text, default="[]", server_default="[]",
    )
    meteofrance_charts_default_id: Mapped[str | None] = mapped_column(
        String(48), nullable=True,
    )
    meteofrance_charts_in_coverage: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0",
    )
    meteofrance_charts_within_horizon: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0",
    )
    integrity_hmac: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Hash of the flight parameters this pack was computed for — route,
    # departure time, altitude, ceiling, duration (see
    # ``storage.flights.compute_flight_params_hash``). The refresh gate compares
    # it with the flight's current hash so an edited flight always re-runs the
    # pipeline, even when no new model run has landed yet (#552). NULL for packs
    # written before migration 088; the gate treats NULL as "don't know" and
    # leaves the model-freshness decision alone.
    flight_params_hash: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Hash of what the pack used from the resolved aircraft (climb/descent
    # performance, FIKI, ceiling, cruise IAS; ``storage.flights.
    # compute_aircraft_params_hash``). The gate forces a full refresh when the
    # aircraft the flight resolves to now hashes differently (#1170). NULL for
    # packs written before migration 131: "don't know", never "changed".
    aircraft_params_hash: Mapped[str | None] = mapped_column(String(32), nullable=True)

    flight: Mapped[FlightRow] = relationship(back_populates="packs")


class BriefingUsageRow(Base):
    __tablename__ = "briefing_usage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    flight_id: Mapped[str] = mapped_column(String(256), default="")
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    open_meteo_calls: Mapped[int] = mapped_column(Integer, default=0)
    gramet_fetched: Mapped[bool] = mapped_column(Boolean, default=False)
    gramet_failed: Mapped[bool] = mapped_column(Boolean, default=False)
    llm_digest: Mapped[bool] = mapped_column(Boolean, default=False)
    llm_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    llm_input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    llm_output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Prompt-cache split of llm_input_tokens (subsets of it, not additions):
    # cache reads bill at 0.1x, cache writes at 2x on the 1h tier. NULL on rows
    # written before prompt caching shipped, and 0 when nothing was cached.
    llm_cache_read_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    llm_cache_write_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    result_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    elapsed_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    queue_wait_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    triggered_by: Mapped[str | None] = mapped_column(String(16), nullable=True)

    user: Mapped[UserRow] = relationship(UserRow)


class BriefingRefreshJobRow(Base):
    """Durable mirror of an in-flight briefing refresh (issue #499).

    The in-memory ``_RefreshRegistry`` is the single choke point every refresh
    path goes through; this table is its write-through mirror, so a refresh
    that is killed mid-flight (OOM, deploy, crash) leaves a record instead of
    evaporating. A non-terminal row present at process boot is by definition an
    orphan — the deployment runs a single uvicorn worker, so there is no other
    instance that could still own it, and no lease is needed.

    ``flight_id`` is intentionally not a foreign key: the row must outlive the
    flight so reconciliation can tell "flight deleted, don't resume" apart from
    "no record". See ``weatherbrief.tasks.refresh_resume``.
    """

    __tablename__ = "briefing_refresh_jobs"
    __table_args__ = (
        Index("ix_refresh_jobs_status", "status"),
        Index("ix_refresh_jobs_flight", "flight_id", "created_at"),
        # Account deletion sweeps by user_id; named here rather than via
        # ``index=True`` so dev's create_all and migration 083 agree on the name.
        Index("ix_refresh_jobs_user", "user_id"),
    )

    #: Statuses a job can end in. Anything else means "still in flight" and, at
    #: process boot, means "interrupted". ``skipped`` is distinct from
    #: ``succeeded`` on purpose: the refresh gate declining a full run is the
    #: routine outcome for a flight that already has a recent pack, and folding
    #: it into ``succeeded`` would make the record claim briefings that were
    #: never produced.
    TERMINAL = ("succeeded", "skipped", "failed", "abandoned")

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    flight_id: Mapped[str] = mapped_column(String(256), nullable=False)
    user_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    # Registry queue-cap class: "user" | "scheduler" | "resume".
    triggered_by: Mapped[str] = mapped_column(String(16), default="user")
    # Client-declared attribution ("user" | "siri" | "mcp") of the request that
    # started this refresh, preserved across a resume so the job history still
    # says which surface asked. Note this is the *job* record only: the briefing
    # a resume produces is logged to ``briefing_usage`` as triggered_by="resume",
    # which is the more useful value there.
    source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    as_of_date: Mapped[date_t | None] = mapped_column(Date, nullable=True)
    # queued | running | succeeded | skipped | failed | abandoned
    status: Mapped[str] = mapped_column(String(16), default="queued")
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Last pipeline stage the registry saw — the "where did it die" half of a
    # post-mortem for an interrupted refresh.
    stage: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pack_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class FeedbackRow(Base):
    __tablename__ = "feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    flight_id: Mapped[str | None] = mapped_column(String(256), nullable=True, index=True)
    pack_timestamp: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    category: Mapped[str] = mapped_column(String(32))
    comment: Mapped[str] = mapped_column(Text)
    # 'up'/'down' for quick thumb ratings; NULL for the traditional form
    sentiment: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # 'digest' / 'live_highlight' for thumb ratings; NULL/'general' for the
    # traditional form
    target: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # JSON text. For a live-highlight rating (#697), the rated line as /live
    # served it: {facts_hash, generated_at, model, text}. NULL otherwise.
    context: Mapped[str | None] = mapped_column(Text, nullable=True)
    # User is OK to receive an email reply about this feedback. Default-on:
    # a reply answers feedback the user initiated, and the opt-out exists so
    # a reply in their inbox isn't a surprise. Legacy rows backfill to
    # contactable via server_default.
    contact_ok: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="1", default=True
    )
    # 'ios' / 'web' / 'other', classified from the submitting request's
    # User-Agent (api/client_info.py); the raw agent is kept alongside for the
    # app build and mobile-vs-desktop browser. NULL on rows that predate 097.
    client: Mapped[str | None] = mapped_column(String(16), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    # Workflow / triage columns
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="pending", default="pending"
    )
    classification: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ai_analysis: Mapped[str | None] = mapped_column(Text, nullable=True)
    admin_reply: Mapped[str | None] = mapped_column(Text, nullable=True)
    admin_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    replied_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    triage_prompt: Mapped[str | None] = mapped_column(
        Text().with_variant(MEDIUMTEXT, "mysql"), nullable=True
    )
    triage_raw_response: Mapped[str | None] = mapped_column(
        Text().with_variant(MEDIUMTEXT, "mysql"), nullable=True
    )

    user: Mapped[UserRow] = relationship(UserRow)


class CostConfigRow(Base):
    __tablename__ = "cost_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    active_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
        default=lambda: datetime.now(timezone.utc),
    )
    active_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None,
    )
    config_json: Mapped[str] = mapped_column(Text, nullable=False)


# ---------------------------------------------------------------------------
# PIREP enums (used by validators; stored as VARCHAR, not sa.Enum)
# ---------------------------------------------------------------------------

ICING_INTENSITIES = ("none", "trace", "light", "moderate", "severe")
ICING_TYPES = ("rime", "clear", "mixed")
TURBULENCE_INTENSITIES = ("none", "light", "moderate", "severe")
TOPS_BASES = ("crossed", "estimated_above", "below_min")
PIREP_SOURCES = ("manual", "inflight", "postflight")


class PirepRow(Base):
    __tablename__ = "pireps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    client_uuid: Mapped[str | None] = mapped_column(String(36), unique=True, nullable=True)
    # TZDateTime, not DateTime(timezone=True) (#520): the latter is a no-op on
    # MySQL, so reads came back naive and the API serialised them with no UTC
    # offset. The web reads these as an *age* ("2h ago") and iOS parses them
    # with a strict ISO8601DateFormatter, so an offset-less string made fresh
    # reports look stale on one client and fail to parse on the other. Same DDL,
    # so no migration.
    submitted_at: Mapped[datetime] = mapped_column(
        TZDateTime(), default=lambda: datetime.now(timezone.utc)
    )
    observed_at: Mapped[datetime] = mapped_column(TZDateTime())
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    gps_altitude_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reported_altitude_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    in_cloud: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    icing_intensity: Mapped[str | None] = mapped_column(String(16), nullable=True)
    icing_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    turbulence_intensity: Mapped[str | None] = mapped_column(String(16), nullable=True)
    ceiling_msl_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tops_msl_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tops_basis: Mapped[str | None] = mapped_column(String(16), nullable=True)
    temp_c: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_dir: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wind_speed_kt: Mapped[int | None] = mapped_column(Integer, nullable=True)
    remarks: Mapped[str | None] = mapped_column(Text, nullable=True)
    aircraft_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user_aircraft.id", ondelete="SET NULL"), nullable=True
    )
    pack_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("briefing_packs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source: Mapped[str] = mapped_column(String(16), default="manual")
    user_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    user: Mapped[UserRow | None] = relationship(UserRow, foreign_keys=[user_id])
    aircraft: Mapped[UserAircraftRow | None] = relationship(UserAircraftRow)
    pack: Mapped[BriefingPackRow | None] = relationship(BriefingPackRow)


class DeviceTokenRow(Base):
    __tablename__ = "device_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token: Mapped[str] = mapped_column(String(512), unique=True)
    environment: Mapped[str] = mapped_column(String(16))
    platform: Mapped[str] = mapped_column(
        String(16), nullable=False, default="ios", server_default="ios"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    user: Mapped[UserRow] = relationship(UserRow)


class FlightBriefingSeenRow(Base):
    """Per-(user, flight) briefing seen/notified state for cross-surface badge sync.

    Mirrors the system-message unseen pattern (``messages_last_seen_id``) but
    per-flight and server-derived, so the app badge stays accurate across web ↔
    app ↔ multiple devices (see ios-app-briefing-notifications.md → Badge).

    A flight counts toward the badge at most once: it is **unseen** iff
    ``last_notified_ts`` (the pack ts of the most recent notify-qualifying
    refresh) is strictly newer than ``last_seen_ts`` (set to the flight's
    current latest pack ts when the pilot opens the briefing, on web or app).
    Opening clears the flight no matter how many packs piled up; an unchanged
    later refresh never re-lights a flight already cleared.
    """

    __tablename__ = "flight_briefing_seen"
    __table_args__ = (
        UniqueConstraint("user_id", "flight_id", name="uq_flight_seen_user_flight"),
        Index("ix_flight_seen_user", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    flight_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("flights.id", ondelete="CASCADE"), nullable=False
    )
    # Pack ts of the most recent notify-qualifying refresh (scope + change-filter
    # + not muted). NULL until the flight first qualifies.
    last_notified_ts: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Flight's latest pack ts at the moment the pilot last opened the briefing.
    # NULL until first opened.
    last_seen_ts: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    user: Mapped[UserRow] = relationship(UserRow)


class SystemMessageRow(Base):
    __tablename__ = "system_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[str] = mapped_column(String(10), index=True)  # YYYY-MM-DD
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(20), default="feature")  # feature, change, fix, app_release (iOS), android_release
    # When true, counts toward the unseen badge / notification dot. When false,
    # the message still appears in the stream but never lights the dot.
    highlight: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


# ---------------------------------------------------------------------------
# Verification tables — standalone observation archive + flight linkage
# ---------------------------------------------------------------------------


class VerificationObservationRow(Base):
    """Ground truth METAR/TAF archive, keyed by (icao, observation_time)."""

    __tablename__ = "verification_observations"
    __table_args__ = (
        UniqueConstraint("icao", "observation_time", name="uq_verif_obs_icao_time"),
        Index("ix_verif_obs_icao", "icao"),
        Index("ix_verif_obs_time", "observation_time"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    icao: Mapped[str] = mapped_column(String(4), nullable=False)
    observation_time: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False
    )
    collected_at: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    # METAR fields
    metar_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 'METAR' (routine) or 'SPECI' (special, issued off-cycle on significant
    # change). NULL means "written before this column existed" and is treated
    # as routine everywhere — see `is_routine_observation`.
    report_type: Mapped[str | None] = mapped_column(String(6), nullable=True)
    flight_category: Mapped[str | None] = mapped_column(String(4), nullable=True)
    ceiling_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    visibility_m: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wind_dir: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wind_speed_kt: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wind_gust_kt: Mapped[int | None] = mapped_column(Integer, nullable=True)
    temperature_c: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dewpoint_c: Mapped[int | None] = mapped_column(Integer, nullable=True)
    qnh: Mapped[float | None] = mapped_column(Float, nullable=True)
    weather: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON list
    # Cloud detail beyond the single ceiling (migration 107, #793), all derived
    # from the observed part of ``metar_raw`` by ``tasks/metar_clouds``.
    # ``cloud_layers`` is the "was this derived?" marker: a JSON list of
    # ``{"amount", "base_ft", "type"}`` (``[]`` = no cloud reported, VV kept as
    # amount ``"VV"``), NULL = written before 107 and not yet backfilled
    # (``verify backfill-cloud-layers``). ``lowest_cloud_base_ft`` is the lowest
    # FEW/SCT/BKN/OVC base, VV excluded; ``convective_cloud`` is ``'CB'``,
    # ``'TCU'`` or NULL.
    cloud_layers: Mapped[str | None] = mapped_column(Text, nullable=True)
    lowest_cloud_base_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    convective_cloud: Mapped[str | None] = mapped_column(String(3), nullable=True)

    # TAF fields (active at observation_time)
    taf_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    taf_applicable: Mapped[str | None] = mapped_column(Text, nullable=True)
    taf_issue_time: Mapped[datetime | None] = mapped_column(
        TZDateTime(), nullable=True
    )
    taf_flight_category: Mapped[str | None] = mapped_column(String(4), nullable=True)
    taf_ceiling_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    taf_visibility_m: Mapped[int | None] = mapped_column(Integer, nullable=True)
    taf_wind_dir: Mapped[int | None] = mapped_column(Integer, nullable=True)
    taf_wind_speed_kt: Mapped[int | None] = mapped_column(Integer, nullable=True)
    taf_wind_gust_kt: Mapped[int | None] = mapped_column(Integer, nullable=True)


class VerificationScoreRow(Base):
    """Model-vs-METAR accuracy record."""

    __tablename__ = "verification_scores"
    __table_args__ = (
        UniqueConstraint(
            "icao", "observation_time", "model", "model_init_time", "source",
            name="uq_verif_scores_key",
        ),
        Index("ix_verif_scores_obs", "observation_id"),
        # ix_verif_scores_model / _icao / _lead were dropped in migration 086.
        # Nothing selected them: the only `icao=`/`model=` predicate is the
        # scoring dedup, which uq_verif_scores_key answers as a `const` lookup,
        # and `lead_hours` is written but never filtered, joined or grouped on.
        Index("ix_verif_scores_source_model_days", "source", "model", "days_out"),
        # Created by migration 038; load-bearing since #448 — the activity
        # COUNT(DISTINCT) queries FORCE INDEX it by name (hard SQL error on
        # MySQL if dropped), so the model must declare it. See
        # verification_stats._SCORES_SOURCE_TIME_HINT.
        Index("ix_verif_scores_source_time", "source", "observation_time"),
        Index(
            "ix_verif_scores_source_days_time",
            "source", "days_out", "observation_time",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    observation_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("verification_observations.id", ondelete="CASCADE"), nullable=False
    )
    icao: Mapped[str] = mapped_column(String(4), nullable=False)
    observation_time: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False
    )
    model: Mapped[str] = mapped_column(String(20), nullable=False)
    model_init_time: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False
    )
    lead_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    days_out: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="flight")

    # Flight category comparison
    obs_flight_category: Mapped[str | None] = mapped_column(String(4), nullable=True)
    model_flight_category: Mapped[str | None] = mapped_column(String(4), nullable=True)
    category_match: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    # Quantitative deltas (model - observation)
    ceiling_delta_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    cloud_base_delta_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Model cloud base (AGL) minus the observation's lowest reported base, any
    # amount (#793, migration 107). Both sources since #806 (standalone and
    # flight); cloud_base_delta_ft is still standalone only, and is against
    # the ceiling, so NULL on FEW/SCT-only reports. Biased by construction
    # (model cloud-fraction threshold vs first FEW): read bias per model.
    lowest_base_delta_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    lcl_delta_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    visibility_delta_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_speed_delta_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_dir_delta_deg: Mapped[float | None] = mapped_column(Float, nullable=True)
    temperature_delta_c: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Gust (#491). The raw forecast gust is stored, not just its delta: the
    # observed gust is NULL on ~90% of hours (a METAR only carries a gust
    # group when the peak exceeds the mean by ~10 kt), so a delta alone would
    # drop exactly the "model called a gust, the airport wasn't gusting" rows.
    # It is also unrecoverable after the fact — the snapshot that carries it
    # (airport_forecast_snapshots) is pruned at >10 days.
    model_wind_gust_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_gust_delta_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    # "The forecast shows a gust" by the METAR ~10 kt criterion — stored so
    # rollups can SUM it without carrying model wind speed. See
    # tasks/verification_gust.forecast_shows_gust.
    model_gust_flag: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    # Wind advisory comparison
    obs_wind_advisory: Mapped[str | None] = mapped_column(String(10), nullable=True)
    model_wind_advisory: Mapped[str | None] = mapped_column(String(10), nullable=True)
    advisory_match: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    # Significant weather hit/miss
    obs_has_precipitation: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    model_has_precipitation: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    obs_has_convection: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    model_has_convection: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    # Derived visibility and fog, every method side by side (#979 phase 1,
    # migration 117). JSON ``{"v": methods version, "night": bool, "m":
    # {method: value}}`` from ``tasks/visibility_verification.py``; a method
    # whose inputs the snapshot lacked is absent. Standalone scores only (the
    # flight path has no snapshot). One JSON column rather than a column per
    # method so adding a method needs no migration, and it rides the scores'
    # own Parquet archive and prune.
    visibility_methods: Mapped[str | None] = mapped_column(Text, nullable=True)

    observation: Mapped[VerificationObservationRow] = relationship(
        VerificationObservationRow
    )


class TafVerificationScoreRow(Base):
    """TAF-vs-METAR accuracy record."""

    __tablename__ = "taf_verification_scores"
    __table_args__ = (
        UniqueConstraint(
            "icao", "observation_time", "taf_issue_time", "source",
            name="uq_taf_verif_key",
        ),
        Index("ix_taf_verif_obs", "observation_id"),
        Index("ix_taf_verif_icao", "icao"),
        # TAF pseudo-model stats are aggregated at query time from this table
        # (no rollup — key shape differs); without a (source, observation_time)
        # index every digest/dashboard TAF aggregate was a full scan (#448).
        Index("ix_taf_verif_source_time", "source", "observation_time"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    observation_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("verification_observations.id", ondelete="CASCADE"), nullable=False
    )
    icao: Mapped[str] = mapped_column(String(4), nullable=False)
    observation_time: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False
    )
    taf_issue_time: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False
    )
    lead_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="flight")

    # Flight category
    obs_flight_category: Mapped[str | None] = mapped_column(String(4), nullable=True)
    taf_flight_category: Mapped[str | None] = mapped_column(String(4), nullable=True)
    category_match: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    # Deltas (TAF - observation)
    ceiling_delta_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    visibility_delta_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_speed_delta_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_dir_delta_deg: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Gust delta only (#491) — the TAF gust itself already lives permanently on
    # verification_observations.taf_wind_gust_kt, reachable via observation_id,
    # so there is no raw-value column here. This is for query symmetry with
    # verification_scores and for the rollups.
    wind_gust_delta_kt: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Wind advisory comparison
    obs_wind_advisory: Mapped[str | None] = mapped_column(String(10), nullable=True)
    taf_wind_advisory: Mapped[str | None] = mapped_column(String(10), nullable=True)
    advisory_match: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    observation: Mapped[VerificationObservationRow] = relationship(
        VerificationObservationRow
    )


class FlightVerificationMapRow(Base):
    """Thin linkage between flights and verification observations.

    Populated on first collection cycle to cache corridor airports.
    observation_id is nullable — set when observations arrive.
    CASCADE on flight delete removes linkage but not observations.
    """

    __tablename__ = "flight_verification_map"
    __table_args__ = (
        UniqueConstraint(
            "flight_id", "icao", "observation_id",
            name="uq_fvm_flight_icao_obs",
        ),
        Index("ix_fvm_flight", "flight_id"),
        Index("ix_fvm_icao", "icao"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    flight_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("flights.id", ondelete="CASCADE"), nullable=False
    )
    icao: Mapped[str] = mapped_column(String(4), nullable=False)
    observation_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("verification_observations.id", ondelete="CASCADE"), nullable=True
    )
    distance_from_route_nm: Mapped[float | None] = mapped_column(Float, nullable=True)

    flight: Mapped[FlightRow] = relationship(FlightRow)
    observation: Mapped[VerificationObservationRow | None] = relationship(
        VerificationObservationRow
    )


class AirportForecastSnapshotRow(Base):
    """NWP forecast snapshot for a METAR-reporting airport at a sample hour.

    Stores surface fields from Open-Meteo API and ceiling estimates from GRIB.
    Used by the standalone verification pipeline to score models against METARs.
    """

    __tablename__ = "airport_forecast_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "icao", "model", "model_init_time", "forecast_hour",
            name="uq_afs_key",
        ),
        Index("ix_afs_icao_hour", "icao", "forecast_hour"),
        Index("ix_afs_fetched", "fetched_at"),
        Index("ix_afs_model_init", "model", "model_init_time"),
        # Forecast-hour-leading, for the map's "which hours/models exist per
        # day" scan. Without it that DISTINCT has no usable index and reads the
        # whole table on every map page load (#415).
        Index("ix_afs_hour_model", "forecast_hour", "model"),
        # Region-leading variant: once the map serving query filters by region
        # (EU/US seam), this covers "which hours/models exist per day, in this
        # region" as an index-only scan. Added alongside ix_afs_hour_model;
        # the latter is dropped in a follow-up once serving is region-aware.
        Index("ix_afs_region_hour_model", "region", "forecast_hour", "model"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    icao: Mapped[str] = mapped_column(String(4), nullable=False)
    # Region scope: 'eu' (default, all pre-seam rows) or 'us'. Carried by the
    # snapshot artifact so an off-box region cycle ingests without collision,
    # and used to split the forecast-map cache per region.
    region: Mapped[str] = mapped_column(
        String(2), nullable=False, default="eu", server_default="eu"
    )
    model: Mapped[str] = mapped_column(String(20), nullable=False)
    model_init_time: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False
    )
    forecast_hour: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False
    )
    fetched_at: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    # Surface fields (from Open-Meteo API)
    temperature_2m_c: Mapped[float | None] = mapped_column(Float, nullable=True)
    dewpoint_2m_c: Mapped[float | None] = mapped_column(Float, nullable=True)
    visibility_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_speed_10m_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_direction_10m_deg: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_gusts_10m_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    precipitation_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    snowfall_cm: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Window that precipitation_mm / snowfall_cm accumulate over. Open-Meteo
    # (GFS, ICON) reports hourly, so 1. ECMWF is decoded from accumulated-since-
    # init GRIB fields and thins its step cadence with lead time, so a far-out
    # row covers 3 h or 6 h. NULL on rows written before this was tracked, and
    # on the first delivered step (nothing to diff against).
    precip_period_h: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cape_jkg: Mapped[float | None] = mapped_column(Float, nullable=True)
    cloud_cover_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    cloud_cover_low_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Mid / high bulk cover (migration 107, #793). Already fetched for every
    # model (Convective Character reads them) but not kept until then; NULL on
    # every row written before 107, and not backfillable — the forecast that
    # produced an old row is gone.
    cloud_cover_mid_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    cloud_cover_high_pct: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Ceiling estimates (from GRIB + computed)
    nwp_ceiling_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    cloud_base_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    lcl_ft: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Sounding-derived fields (from analyze_sounding on pressure levels)
    sounding_ceiling_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    sounding_cloud_base_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Model-native cloud-layer ceiling: lowest BKN/OVC base from the model's own
    # cloud field (ECMWF/ICON 3D fraction, GFS GRIB bands, HRRR condensate) —
    # a *third* estimate alongside DD (`sounding_ceiling_ft`) and the model's own
    # ceiling product (`nwp_ceiling_ft`), so the three can be scored against
    # METARs after the fact. See meteorology-decisions.md section 1.
    #
    # The pair is what makes the reconciled ceiling reconstructable offline:
    #   source NULL              -> model has no native layer source; the engine
    #                               falls back to DD, so new ceiling == old
    #   source set, ceiling NULL -> native layers present but no BKN/OVC deck
    #   source set, ceiling set  -> new ceiling = min(this, nwp_ceiling_ft)
    nwp_layer_ceiling_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    nwp_layer_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Lowest base of *any* layer (FEW/SCT/BKN/OVC), DD and model-native, beside
    # the BKN/OVC-only `sounding_cloud_base_ft` / `nwp_layer_ceiling_ft`: the
    # FEW/SCT bases the METAR `lowest_cloud_base_ft` (107) is compared with,
    # and the only base ICON rows carry (its GRIB has no `cloud_base_ft`).
    # Same datum as the two columns they sit beside. NULL before 108, and when
    # the profile has no layer at all.
    sounding_lowest_base_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    nwp_layer_lowest_base_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    freezing_level_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    sounding_cape_jkg: Mapped[float | None] = mapped_column(Float, nullable=True)
    sounding_cin_jkg: Mapped[float | None] = mapped_column(Float, nullable=True)
    sounding_lifted_index: Mapped[float | None] = mapped_column(Float, nullable=True)
    sounding_lfc_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    sounding_el_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    sounding_convective_risk: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # Convective ingredients (#565). One column per physical quantity, shared
    # by every model; `nwp_conv_method` says which pathway produced them, the
    # way `nwp_layer_source` does for the ceiling. Storing the ingredients
    # rather than only the verdict is what lets a *future* grading scheme be
    # scored over this history — a verdict answers only the question already
    # asked, and snapshots prune at 10 days so nothing here is backfillable.
    nwp_conv_method: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # The native track's verdict (`convective_nwp.risk_level`), beside the
    # thermo one in `sounding_convective_risk`. The grader reads this track by
    # default, and the explicit-convection path decides on inputs not stored
    # here, so the verdict cannot be re-derived from the ingredients. Set
    # exactly when `nwp_conv_method` is; NULL on every row before 108.
    nwp_conv_risk: Mapped[str | None] = mapped_column(String(16), nullable=True)
    nwp_conv_cover_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    nwp_conv_base_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    nwp_conv_top_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    nwp_conv_precip_mm_h: Mapped[float | None] = mapped_column(Float, nullable=True)
    nwp_ml_cape_jkg: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Mixed-layer CIN from GRIB. Distinct from `nwp_cin_jkg`, which is the
    # model's raw value via Open-Meteo (surface-based for GFS, absent for
    # ICON) — collapsing the two would repeat the `cape_jkg` mistake of
    # stacking different parcels in one column.
    nwp_ml_cin_jkg: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Which parcel the model's own `cape_jkg` represents — GFS surface-based,
    # ECMWF most-unstable, ICON mixed-layer (`NWP_CAPE_TYPE`). Without it the
    # single cape_jkg column is three different quantities stacked together,
    # and a cross-model comparison compares parcel definitions, not skill.
    nwp_cape_type: Mapped[str | None] = mapped_column(String(8), nullable=True)
    nwp_cin_jkg: Mapped[float | None] = mapped_column(Float, nullable=True)
    nwp_lifted_index: Mapped[float | None] = mapped_column(Float, nullable=True)
    nwp_k_index: Mapped[float | None] = mapped_column(Float, nullable=True)
    nwp_total_totals: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Visibility-derivation inputs (migration 116, #979 phase 0): what the
    # derived-visibility and fog methods read beyond the surface columns
    # above (``analysis/visibility/inputs.py`` fills them, the same columns
    # for every model). Recorded only; nothing grades on them yet. NULL where
    # a model or path does not have the field, never 0.
    surface_pressure_hpa: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Lowest model level (~10 m AGL on ICON): mixing ratios kg/kg, cover %.
    # ICON-EU publishes no rain/snow mixing ratio (ICON-D2 does).
    lowest_level_cloud_water_kg_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    lowest_level_cloud_ice_kg_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    lowest_level_rain_kg_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    lowest_level_snow_kg_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    lowest_level_cloud_cover_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 850 hPa, the Fog Stability Index's upper level; NULL where 850 hPa is
    # not clear above the model's ground (elevated airports).
    t850_c: Mapped[float | None] = mapped_column(Float, nullable=True)
    td850_c: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_speed_850_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Where ``visibility_m`` came from (#974/#979): NULL = the model's own
    # visibility (or none), else the derived method that filled it
    # (analysis/visibility/selection.py), e.g. ``rh_icon`` for ICON on DWD's
    # native-grid feed. The visibility experiment scores ``native`` only on
    # NULL rows, so a derived value is never scored as the model's own.
    visibility_method: Mapped[str | None] = mapped_column(String(16), nullable=True)


def snapshot_natural_key(
    icao: str, model: str, model_init_time: datetime, forecast_hour: datetime,
) -> tuple:
    """Canonical natural key for `airport_forecast_snapshots` (`uq_afs_key`).

    Normalises to naive UTC — the same shape `TZDateTime` binds — so an
    in-memory value and one read back from the DB compare equal regardless of
    tzinfo. Single source of truth for dedup, shared by the standalone cycle's
    inserter and the artifact importer so their idempotency logic can't drift
    apart.

    Converts rather than strips: a non-UTC aware value keyed on its local wall
    time would miss its own stored row (which `TZDateTime` wrote in UTC) and be
    re-inserted every cycle, silently absorbed by the insert-or-ignore path.
    """
    init_naive = _naive_utc(model_init_time)
    fhour_naive = _naive_utc(forecast_hour)
    return (icao, model, init_naive, fhour_naive)


def _naive_utc(value: datetime) -> datetime:
    """UTC-normalised naive form, matching `TZDateTime.process_bind_param`."""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def snapshot_insert_ignore(db, rows: list[dict], *, chunk: int = 1000) -> None:
    """Bulk-insert ``airport_forecast_snapshots`` rows, ignoring ``uq_afs_key`` conflicts.

    Dialect-aware INSERT-OR-IGNORE **scoped to the natural-key conflict only** —
    SQLite ``ON CONFLICT (uq_afs_key) DO NOTHING``, MySQL ``ON DUPLICATE KEY
    UPDATE id=id`` (a no-op that fires solely on a duplicate key). A second writer
    on the same natural key (e.g. a droplet fallback cycle racing an artifact
    ingest) becomes a clean no-op instead of an ``IntegrityError``, so concurrent
    writes are safe and the old single-writer assumption is dropped. Shared by the
    standalone cycle's ``_store_snapshots`` and the importer's ``_idempotent_insert``
    so their write paths can't drift.

    Deliberately NOT MySQL bare ``INSERT IGNORE``: that downgrades *every*
    insert-time error (truncation, out-of-range, NOT NULL) to a warning and skips
    the row, which would let this prod-only hot path silently swallow unrelated
    data bugs that SQLite tests can't catch. ``ON DUPLICATE KEY UPDATE`` narrows it
    to duplicate-key conflicts only, matching the SQLite branch's scope so other
    errors still raise loudly.

    Callers still pre-filter existing keys for an accurate inserted-count and to
    cut write load; this is the last-line safety net against the check-then-insert
    race, not a replacement for that pre-filter.
    """
    if not rows:
        return
    table = AirportForecastSnapshotRow.__table__
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as _ins
        stmt = _ins(table).on_conflict_do_nothing(
            index_elements=["icao", "model", "model_init_time", "forecast_hour"],
        )
    elif dialect == "mysql":
        from sqlalchemy.dialects.mysql import insert as _ins
        # An explicit multi-row VALUES clause per chunk — NOT
        # ``db.execute(stmt, rows)``. Handing execute() a list of dicts makes it
        # an executemany, and SQLAlchemy cannot apply its insertmanyvalues
        # batching while an ON DUPLICATE KEY UPDATE clause is present, so
        # pymysql falls back to one round-trip PER ROW: measured 22 rows/s
        # against 4,400 rows/s here, i.e. ~43 min versus ~13 s to write a
        # 56k-row snapshot artifact. This path is shared by the standalone
        # cycle's store phase and the offload importer, so both paid that cost.
        #
        # No-op self-assign to the EXISTING row's PK (``id = id``): fires ONLY on
        # a duplicate uq_afs_key, so unrelated insert errors still raise (unlike
        # bare INSERT IGNORE). Must reference the table column, not
        # ``stmt.inserted.id`` — ``id`` is auto-increment and absent from the
        # INSERT column list, so ``new.id`` would be an unknown column.
        for i in range(0, len(rows), chunk):
            batch = _ins(table).values(rows[i : i + chunk])
            db.execute(batch.on_duplicate_key_update(id=table.c.id))
        return
    else:  # pragma: no cover - other dialects fall back to a plain insert
        from sqlalchemy import insert as _ins
        stmt = _ins(table)
    # SQLite (and the generic fallback) keep executemany: writes are local, so
    # the per-row round-trip that hurts MySQL costs nothing measurable, and a
    # 27-column multi-row VALUES would crowd SQLITE_MAX_VARIABLE_NUMBER.
    for i in range(0, len(rows), chunk):
        db.execute(stmt, rows[i : i + chunk])


class VerificationMonthlyStatsRow(Base):
    """Pre-aggregated monthly verification accuracy per airport/model/days_out.

    Combines both model (GFS, ICON, ECMWF) and TAF scores into a single table.
    For TAF rows, model='taf' and days_out is derived from lead_hours buckets.
    Generated monthly by the retention/rollup job.
    """

    __tablename__ = "verification_monthly_stats"
    __table_args__ = (
        UniqueConstraint(
            "month", "source", "model", "days_out", "icao",
            name="uq_vms_key",
        ),
        Index("ix_vms_month", "month"),
        Index("ix_vms_model_days", "model", "days_out"),
        Index("ix_vms_icao", "icao"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    month: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )  # first day of month
    source: Mapped[str] = mapped_column(String(16), nullable=False)  # flight / standalone
    model: Mapped[str] = mapped_column(String(20), nullable=False)  # gfs / icon / ecmwf / taf
    days_out: Mapped[int] = mapped_column(Integer, nullable=False)
    icao: Mapped[str] = mapped_column(String(4), nullable=False)

    # Sample size
    n_scores: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Flight category direction counts
    n_cat_match: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_cat_optimistic_1: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_cat_optimistic_2: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_cat_pessimistic_1: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_cat_pessimistic_2: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Wind advisory direction counts
    n_advisory_match: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_advisory_optimistic: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_advisory_pessimistic: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Continuous error metrics (MAE = mean absolute error, bias = signed mean)
    ceiling_mae_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    ceiling_bias_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    visibility_mae_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_speed_mae_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    temperature_mae_c: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Gust (#491). Two conditionings, never blended — see
    # tasks/verification_gust for the definitions.
    #   obs-flagged magnitude: the hours the airport actually gusted
    wind_gust_mae_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_gust_bias_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    n_gust: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #   forecast-flagged magnitude: the hours the forecast called a gust
    gust_over_peak_bias_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    n_gust_flagged_peak: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #   occurrence contingency (NULL on TAF rows — the obs-side join is only
    #   run for the model rollup; the daily table carries TAF-free occurrence
    #   counts and is what the dashboard reads)
    n_model_gust_flag: Mapped[int | None] = mapped_column(Integer, nullable=True)
    n_obs_gust: Mapped[int | None] = mapped_column(Integer, nullable=True)
    n_gust_flag_hit: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Lowest cloud base (#806), from the daily sums. Biased by construction
    # (model cloud-fraction threshold vs the first observed FEW): compare the
    # bias across models, not against zero.
    lowest_base_mae_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    lowest_base_bias_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    n_lowest_base: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Precipitation / convection hit rates (model scores only, NULL for TAF)
    n_precip_hit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    n_precip_miss: Mapped[int | None] = mapped_column(Integer, nullable=True)
    n_precip_false_alarm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    n_convection_hit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    n_convection_miss: Mapped[int | None] = mapped_column(Integer, nullable=True)
    n_convection_false_alarm: Mapped[int | None] = mapped_column(Integer, nullable=True)


class VerificationDailyStatsRow(Base):
    """Daily pre-aggregation of NWP verification scores per airport/model/days_out.

    One row per (date, source, model, days_out, icao). Powers the model
    accuracy dashboard and optimistic-bias leaderboard. Rolled up after
    each standalone verification cycle; idempotent (DELETE+INSERT per day).

    SUM columns (not averages) so periods compose by addition. Per-field
    non-NULL counts (``n_ceiling``, ``n_wind``, ``n_temp``, ``n_vis``) are
    stored so MAE can be computed correctly as ``sum_abs / n_<field>`` —
    same semantics as ``func.avg(...)`` over raw scores, which only counts
    rows with a non-NULL delta.

    TAF rollup is out of scope; TAF queries continue to hit
    ``taf_verification_scores`` directly.
    """

    __tablename__ = "verification_daily_stats"
    __table_args__ = (
        UniqueConstraint(
            "date", "source", "model", "days_out", "icao", name="uq_vds_key",
        ),
        Index("ix_vds_icao_model", "icao", "source", "model", "days_out"),
        # The bias-leaderboard query filters (source, model, days_out) as
        # constants with a date *range*. The date-leading index only works for
        # narrow ranges; at 30d/90d MySQL fell back to full scans (~9.5 s per
        # key × 18 keys per rebuild, #448). Equality columns first, range last.
        Index("ix_vds_source_model_days_date", "source", "model", "days_out", "date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[date_t] = mapped_column(Date, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str] = mapped_column(String(20), nullable=False)
    days_out: Mapped[int] = mapped_column(Integer, nullable=False)
    icao: Mapped[str] = mapped_column(String(4), nullable=False)

    # Sample size: total scores and per-delta-field non-NULL counts
    n: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_ceiling: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_wind: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_temp: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_vis: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Category direction counts
    n_cat_match: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_cat_opt_1: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_cat_opt_2: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_cat_pess_1: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_cat_pess_2: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Continuous delta sums (signed and absolute). NULL when n_<field>=0.
    sum_abs_ceiling_delta_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    sum_ceiling_delta_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    sum_abs_wind_delta_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    sum_abs_temp_delta_c: Mapped[float | None] = mapped_column(Float, nullable=True)
    sum_abs_vis_delta_m: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Gust (#491). Both conditionings are kept separate on purpose — see
    # tasks/verification_gust for the definitions. Rows rolled up before
    # migration 083 carry 0/NULL here until the day is re-rolled.
    #   obs-flagged magnitude: hours the airport actually gusted
    n_gust: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    sum_abs_gust_delta_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    sum_gust_delta_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    #   forecast-flagged magnitude: hours the forecast called a gust, measured
    #   against the realised peak (obs gust if reported, else obs mean wind)
    n_gust_flagged_peak: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    sum_gust_flagged_over_peak_kt: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )
    #   occurrence contingency: hit = flagged & observed, false alarm =
    #   n_model_gust_flag - n_gust_flag_hit, miss = n_obs_gust - n_gust_flag_hit
    n_model_gust_flag: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_obs_gust: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_gust_flag_hit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )

    # Lowest cloud base (#806): verification_scores.lowest_base_delta_ft,
    # model base AGL minus the METAR's lowest FEW/SCT/BKN/OVC base. Biased by
    # construction — compare bias across models, not against zero. Rows
    # rolled up before migration 109 carry 0/NULL until the day is re-rolled.
    n_lowest_base: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    sum_abs_lowest_base_delta_ft: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )
    sum_lowest_base_delta_ft: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )

    # Advisory direction counts
    n_advisory_match: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_advisory_opt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_advisory_pess: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Precipitation / convection contingency counts. Both obs and fcst must
    # be non-NULL for a score to count toward any of these.
    n_precip_hit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_precip_miss: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_precip_false_alarm: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_convection_hit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_convection_miss: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_convection_false_alarm: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class VerificationGlobalDailyStatsRow(Base):
    """Daily pre-aggregation of NWP verification scores, all airports pooled (#522).

    Same additive-SUM design and identical column names as
    :class:`VerificationDailyStatsRow`, minus ``icao`` — one row per
    (date, source, model, days_out), ~90 rows/day against ~12K for the
    per-airport table. Written as a ``GROUP BY`` over the per-airport table in
    the same rollup job, so the two can never disagree about a day.

    Exists because every unfiltered dashboard/digest aggregate re-summed
    ~12K rows/day just to throw the ICAO dimension away. The per-airport table
    stays: it is the only one that can answer a country/airport-filtered
    request, and it feeds the optimistic-bias leaderboard.

    Column names deliberately match the per-airport table so the query bodies
    in ``tasks/verification_stats`` differ only in which class they name.
    """

    __tablename__ = "verification_global_daily_stats"
    __table_args__ = (
        UniqueConstraint(
            "date", "source", "model", "days_out", name="uq_vgds_key",
        ),
        Index("ix_vgds_date", "date"),
        # Equality columns first, range last — same reasoning as
        # ix_vds_source_model_days_date on the per-airport table.
        Index("ix_vgds_source_model_days_date", "source", "model", "days_out", "date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[date_t] = mapped_column(Date, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str] = mapped_column(String(20), nullable=False)
    days_out: Mapped[int] = mapped_column(Integer, nullable=False)

    n: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_ceiling: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_wind: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_temp: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_vis: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )

    n_cat_match: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_cat_opt_1: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_cat_opt_2: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_cat_pess_1: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_cat_pess_2: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )

    sum_abs_ceiling_delta_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    sum_ceiling_delta_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    sum_abs_wind_delta_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    sum_abs_temp_delta_c: Mapped[float | None] = mapped_column(Float, nullable=True)
    sum_abs_vis_delta_m: Mapped[float | None] = mapped_column(Float, nullable=True)

    n_gust: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    sum_abs_gust_delta_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    sum_gust_delta_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    n_gust_flagged_peak: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    sum_gust_flagged_over_peak_kt: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )
    n_model_gust_flag: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_obs_gust: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_gust_flag_hit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )

    n_lowest_base: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    sum_abs_lowest_base_delta_ft: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )
    sum_lowest_base_delta_ft: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )

    n_advisory_match: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_advisory_opt: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_advisory_pess: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )

    n_precip_hit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_precip_miss: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_precip_false_alarm: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_convection_hit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_convection_miss: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_convection_false_alarm: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )


class VerificationActivityDailyRow(Base):
    """Daily activity counters that no per-group rollup can reproduce (#522).

    One row per (date, source). ``n_distinct_obs`` is the one number the
    per-airport rollup structurally cannot carry: one observation produces N
    scores, so ``COUNT(DISTINCT observation_id)`` doesn't survive a GROUP BY
    (see the "No observation_id" note on :class:`VerificationDailyStatsRow`).

    Distinct-observation counts **are** additive across days, because an
    observation has exactly one ``observation_time`` and therefore belongs to
    exactly one UTC date — summing this column over a window is exact, not an
    approximation.

    ``n_airports_day`` is the distinct-airport count *for that single day* and
    is deliberately NOT additive: an airport reporting on both Monday and
    Tuesday would be counted twice. Windowed distinct-airport counts are
    computed at read time as ``COUNT(DISTINCT icao)`` over
    ``verification_daily_stats``, which is cheap on the per-airport table.
    """

    __tablename__ = "verification_activity_daily"
    __table_args__ = (
        UniqueConstraint("date", "source", name="uq_vad_key"),
        Index("ix_vad_source_date", "source", "date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[date_t] = mapped_column(Date, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)

    n_scores: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_distinct_obs: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_airports_day: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )


class TafVerificationDailyRow(Base):
    """Daily pre-aggregation of TAF-vs-METAR scores (#522).

    One row per (date, source, days_out) where ``days_out = lead_hours // 24``.
    TAF was excluded from the #154 daily rollup because
    ``taf_verification_scores`` carries ``lead_hours`` rather than
    ``model``/``days_out``; at 330K rows that was fine to aggregate live, and
    at ~2M it isn't.

    Columns mirror the NWP daily table for the fields TAF actually has. There
    is no temperature column — a TAF doesn't forecast temperature — and the
    gust "flag" is TAF-specific: a TAF is flagged when its applicable trend
    carries a gust group, i.e. ``verification_observations.taf_wind_gust_kt``
    is non-NULL, rather than by the ~10 kt forecast criterion used for NWP.
    Same two conditionings, never blended — see ``tasks/verification_gust``.
    """

    __tablename__ = "taf_verification_daily"
    __table_args__ = (
        UniqueConstraint("date", "source", "days_out", name="uq_tvd_key"),
        Index("ix_tvd_source_days_date", "source", "days_out", "date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[date_t] = mapped_column(Date, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    days_out: Mapped[int] = mapped_column(Integer, nullable=False)

    n: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_ceiling: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_wind: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_vis: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )

    n_cat_match: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_cat_opt_1: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_cat_opt_2: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_cat_pess_1: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_cat_pess_2: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )

    sum_abs_ceiling_delta_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    sum_ceiling_delta_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    sum_abs_wind_delta_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    sum_abs_vis_delta_m: Mapped[float | None] = mapped_column(Float, nullable=True)

    n_advisory_match: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_advisory_opt: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_advisory_pess: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )

    # Gust — the columns join verification_observations via observation_id,
    # exactly as the NWP daily rollup does.
    n_gust: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    sum_abs_gust_delta_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    sum_gust_delta_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    n_gust_flagged_peak: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    sum_gust_flagged_over_peak_kt: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )
    n_taf_gust_flag: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_obs_gust: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    n_gust_flag_hit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )


class ArchiveManifestRow(Base):
    """One row per archived (table, period) Parquet file (#522).

    The manifest is what makes deletion safe: ``tasks/retention`` refuses to
    prune a period without a manifest row whose ``row_count`` still matches a
    live recount. Archiving is write-only and re-runnable, so a row is
    upserted rather than appended — ``UNIQUE(table_name, period)``.

    ``period`` is ``YYYY-MM`` for the monthly tables (observations, scores,
    taf_scores) and ``YYYY-MM-DD`` for daily snapshots. ``file_path`` is
    stored relative to the archive root so the archive stays relocatable.

    ``max_id`` — the highest source-table primary key in the file — is what
    makes the delete gate exact. Keys are monotonic, so any row inserted after
    the archive was written has a higher ``id`` whatever its timestamp, and
    "is anything live newer than the archive?" is a single comparison.
    ``row_count`` cannot answer that once pruning starts: pruning deliberately
    leaves ``source='flight'`` rows behind, so a pruned month's live count
    sits permanently below its archived count.
    """

    __tablename__ = "archive_manifest"
    __table_args__ = (
        UniqueConstraint("table_name", "period", name="uq_archive_manifest_key"),
        Index("ix_archive_manifest_table", "table_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    table_name: Mapped[str] = mapped_column(String(64), nullable=False)
    period: Mapped[str] = mapped_column(String(16), nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0",
    )
    file_path: Mapped[str] = mapped_column(String(512), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # TZDateTime, not DateTime(timezone=True): the latter is a no-op on MySQL,
    # so what a read hands back would depend on dialect and driver. This column
    # records when an archive was written, and the archive outlives the process
    # that wrote it by design — an ambiguous timestamp here is exactly the kind
    # nobody can resolve later. Renders identical DDL, so migration 087 needs no
    # change. All writers already pass aware datetimes (tasks/archive
    # `_upsert_manifest` uses `datetime.now(timezone.utc)`).
    created_at: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class AirportMonthlySummaryRow(Base):
    """Pre-aggregated monthly observation climatology per airport.

    One row per (month, icao). Powers the public Patterns map and Spotlight
    leaderboards. Rolled up nightly from ``verification_observations`` once
    a calendar month is complete; idempotent (DELETE+INSERT per month).

    Generous column set: per-phenomenon counts, multiple percentiles, and
    hours-below-threshold derivations are stored eagerly so leaderboard
    queries are single-table reads against ~830 rows per month.
    """

    __tablename__ = "airport_monthly_summary"
    __table_args__ = (
        UniqueConstraint("month", "icao", name="uq_ams_key"),
        Index("ix_ams_month", "month"),
        Index("ix_ams_icao", "icao"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    month: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )  # first day of month, UTC
    icao: Mapped[str] = mapped_column(String(4), nullable=False)

    # Sample size
    n_obs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Flight category hour counts (drives IR usefulness, VFR rate)
    n_vfr: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_mvfr: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_ifr: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_lifr: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Phenomena hour counts. Each counts METARs whose ``weather`` list
    # contains the relevant code (e.g. n_ts captures TS, +TSRA, VCTS, ...).
    n_obscuration: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_fg: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_br: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_haze: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_precip: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_ra: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_sn: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_ts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_freezing: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Ceiling percentiles (ft). NULL for airports with no METAR ceiling data.
    ceiling_p10_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ceiling_p25_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ceiling_p50_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ceiling_p75_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ceiling_p90_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Visibility percentiles (m).
    visibility_p10_m: Mapped[int | None] = mapped_column(Integer, nullable=True)
    visibility_p25_m: Mapped[int | None] = mapped_column(Integer, nullable=True)
    visibility_p50_m: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Wind aggregates (kt).
    wind_mean_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_p50_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    wind_p95_kt: Mapped[float | None] = mapped_column(Float, nullable=True)
    gust_max_kt: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Hours-below-threshold (handy for "approach minimums" / "low vis"
    # rankings without re-deriving from percentiles).
    n_ceiling_below_500: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_ceiling_below_1500: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_visibility_below_5km: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_wind_over_25kt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Temperature extremes (deg C).
    temp_min_c: Mapped[float | None] = mapped_column(Float, nullable=True)
    temp_max_c: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Volatility — count of category transitions between consecutive
    # observations within the same UTC day, summed across the month.
    category_changes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Per-hour-of-day breakdown stored as JSON. Keys are zero-padded HH
    # strings (00..23); values are dicts {n, n_ifr, n_ts, n_fog, n_precip,
    # ceiling_p50}. Hours with no observations are omitted.
    diurnal_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class AirportDailySummaryRow(Base):
    """Daily observation climatology per airport.

    One row per (date, icao). Powers Spotlight calendar heatmaps and
    "worst day of the month" leaderboards. Rolled up nightly from
    ``verification_observations`` for completed UTC days; idempotent.

    Cannot be backfilled past raw retention — must accumulate from day 1.
    """

    __tablename__ = "airport_daily_summary"
    __table_args__ = (
        UniqueConstraint("date", "icao", name="uq_ads_key"),
        Index("ix_ads_date", "date"),
        Index("ix_ads_icao", "icao"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[date_t] = mapped_column(Date, nullable=False)  # UTC date
    icao: Mapped[str] = mapped_column(String(4), nullable=False)

    n_obs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Worst category seen during the day (VFR/MVFR/IFR/LIFR). Drives the
    # calendar heatmap cell color.
    worst_category: Mapped[str | None] = mapped_column(String(4), nullable=True)

    n_vfr: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_mvfr: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_ifr: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_lifr: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    n_obscuration: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_fg: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_br: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_precip: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_ts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_freezing: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    ceiling_min_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ceiling_p10_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ceiling_p50_ft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    visibility_min_m: Mapped[int | None] = mapped_column(Integer, nullable=True)
    visibility_p50_m: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wind_max_kt: Mapped[int | None] = mapped_column(Integer, nullable=True)
    gust_max_kt: Mapped[int | None] = mapped_column(Integer, nullable=True)
    temp_min_c: Mapped[float | None] = mapped_column(Float, nullable=True)
    temp_max_c: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Volatility — category transitions between consecutive obs within
    # the UTC day. Summed across a month equals the monthly
    # ``category_changes`` column.
    n_category_changes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class VerificationCacheRow(Base):
    """Pre-computed API responses for verification dashboard and maps.

    Rebuilt after each standalone verification cycle. API endpoints serve
    cached JSON directly instead of running expensive aggregation queries.
    A staleness check (source_max_time vs live MAX) guards against stale data.
    """

    __tablename__ = "verification_cache"
    __table_args__ = (
        UniqueConstraint("cache_key", name="uq_vcache_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cache_key: Mapped[str] = mapped_column(String(128), nullable=False)
    computed_at: Mapped[datetime] = mapped_column(TZDateTime(), nullable=False)
    source_max_time: Mapped[datetime | None] = mapped_column(
        TZDateTime(), nullable=True,
    )
    data_json: Mapped[str] = mapped_column(
        Text().with_variant(MEDIUMTEXT, "mysql"), nullable=False,
    )


class ApiUsageRow(Base):
    """Tracks external API calls across all pipelines.

    One row per pipeline run per service. Used for monthly subscription
    limit monitoring (across all users) and per-user usage breakdown.
    """

    __tablename__ = "api_usage_log"
    __table_args__ = (
        Index("ix_api_usage_timestamp", "timestamp"),
        Index("ix_api_usage_service", "service"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    service: Mapped[str] = mapped_column(String(32), nullable=False)  # open_meteo, ecmwf, ...
    pipeline: Mapped[str] = mapped_column(String(32), nullable=False)  # briefing, verification, frontal, ...
    api_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Calls as the provider bills them (Open-Meteo: locations x variables x
    # days, see fetch.open_meteo.request_weight). NULL for rows written before
    # migration 114 and for services billed per request.
    weighted_calls: Mapped[float | None] = mapped_column(Float, nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    flight_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Where the call was made (#922): NULL = by this server itself; a node name
    # (``dev``, ``macmini``) = uploaded by that node's usage push. A node only
    # ever pushes its own NULL rows, so uploaded rows are never forwarded again.
    origin: Mapped[str | None] = mapped_column(String(16), nullable=True)


class NodeUsageIngestRow(Base):
    """One usage row uploaded by a node (dev laptop, compute node) (#922).

    The idempotency key of the upload: ``(node_db, source_table, local_id)``
    is the row's identity on the node, so a re-sent batch inserts nothing.
    ``node_db`` is the node DB's own UUID (``instance_settings``), not the
    origin name, so a wiped and recreated node DB starts a fresh id space
    instead of colliding with its old ids. ``target_id`` is the row created
    here (``api_usage_log.id`` or ``cost_ledger.id``).
    """

    __tablename__ = "node_usage_ingest"
    __table_args__ = (
        UniqueConstraint(
            "node_db", "source_table", "local_id", name="uq_node_usage_ingest_row",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    node_db: Mapped[str] = mapped_column(String(36), nullable=False)
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    source_table: Mapped[str] = mapped_column(String(16), nullable=False)
    local_id: Mapped[int] = mapped_column(Integer, nullable=False)
    target_id: Mapped[int] = mapped_column(Integer, nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False, default=lambda: datetime.now(timezone.utc)
    )


class InstanceSettingRow(Base):
    """Small per-DB key/value facts that must live and die with the DB itself.

    ``node_db_id`` (#922) is the first: a UUID minted on a node's first usage
    push. It sits in the DB rather than a file so deleting the DB also drops
    the id; a file would outlive it and replay the old id over a fresh id space.
    """

    __tablename__ = "instance_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(256), nullable=False)


class VerificationCycleRow(Base):
    """Performance metrics for each verification collection cycle.

    One row per cycle. source='flight' for flight verification,
    source='standalone' for standalone airport verification.
    """

    __tablename__ = "verification_cycles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(24), nullable=False, default="flight")
    phase_finalize_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    phase_find_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    phase_gather_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    phase_fetch_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    phase_store_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    phase_score_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    flights: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    airports: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    observations_stored: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    finalized: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    scored: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Peak parent uvicorn RSS during the cycle. Nullable: legacy rows
    # predate sampling. See migration 051 / issue #137.
    peak_rss_mb: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Peak total cgroup memory (parent + GRIB decode workers). Same caveat.
    peak_cgroup_mb: Mapped[int | None] = mapped_column(Integer, nullable=True)


class EdrCalibrationAccumulatorRow(Base):
    """Streaming ln-moment accumulator for the Sharman & Pearson (2017) EDR remap.

    One row per ``(model, diagnostic, band)``. Holds running two-pass sums
    (n, Σ ln D, Σ (ln D)²) of ``ln(D)`` for a turbulence diagnostic ``D`` (for
    ``diagnostic=richardson``,
    ``D = 1/max(Ri, RI_FLOOR)``), accumulated over standalone-verification
    soundings. The remap coefficients ``a, b`` for ``EDR = exp(a + b·ln D)`` are
    derived offline from these moments plus the published C1/C2 climatology;
    individual samples are never stored. See
    :mod:`weatherbrief.analysis.sounding.edr`.

    ``sum_ln`` / ``sum_ln2`` are DOUBLE (not single-precision FLOAT): these sums
    accumulate across every cycle indefinitely, so they outgrow FLOAT's ~7
    significant digits on MySQL.
    """

    __tablename__ = "edr_calibration_accumulator"
    __table_args__ = (
        UniqueConstraint("model", "diagnostic", "band", name="uq_edr_calib_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    model: Mapped[str] = mapped_column(String(20), nullable=False)  # gfs / icon / ecmwf
    diagnostic: Mapped[str] = mapped_column(String(20), nullable=False)  # richardson (room for e_shear)
    band: Mapped[str] = mapped_column(String(16), nullable=False)  # 0_10kft / 10_20kft / 20_45kft / all
    n: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    sum_ln: Mapped[float] = mapped_column(Double, nullable=False, default=0.0)
    sum_ln2: Mapped[float] = mapped_column(Double, nullable=False, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )




class ModelDeliveryLogRow(Base):
    """One observed model-run delivery, as measured by the freshness loop (issue #515).

    The registry's ``delivery_offset`` constants are the *expected* side of
    "did this run land on time"; this table is the *realised* side. Before it,
    the only durable record was ``MarkerStore``'s in-memory deque of
    ``(cycle_init, arrival_wallclock)`` pairs — lost on restart, and measuring
    our detection time rather than the provider's publish time.

    Write-only in v1: the scheduler appends a row each time a marker advances.
    Nothing reads it yet. Derived quantities are deliberately *not* stored —
    ``drift = published_at − expected_at``, ``poll_lag = detected_at −
    published_at`` and ``cycle_hour = HOUR(cycle_init)`` all follow from the
    columns below.

    Two columns exist for reasons that are easy to undo by accident:

    * ``expected_at`` is the registry's prediction **as it was at observation
      time**, stored rather than recomputed. The whole point of the table is to
      recalibrate those constants; deriving expectation at read time would
      collapse every historical drift to ~0 the moment we did.
    * ``published_at`` is kept distinct from ``detected_at``. Conflating them
      is the bug this table exists to fix: our poll interval quantises
      detection, so folding it into drift buries the provider's real lateness
      under our own polling lag — and makes early arrival unobservable.

    Missed runs are **not** stored. If a provider skips a cycle the marker
    never advances and no row appears; find the hole by joining against the
    expected cycle grid. Store facts about observations, derive facts about
    the schedule.
    """

    __tablename__ = "model_delivery_log"
    __table_args__ = (
        # One row per observed run. The loop can re-observe the same init
        # (restart, re-check) — the write path relies on this to stay
        # idempotent rather than accumulating duplicates.
        UniqueConstraint("source", "cycle_init", name="uq_model_delivery_source_cycle"),
        # Calibration reads are "the last N weeks", optionally per source.
        Index("ix_model_delivery_cycle_init", "cycle_init"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Registry key, e.g. "ecmwf:direct" — matches SOURCE_REGISTRY.
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    # Logical model, e.g. "ecmwf". Denormalised from the key prefix so
    # "all GFS deliveries" is a plain WHERE, not a string split.
    model: Mapped[str] = mapped_column(String(20), nullable=False)
    # The run being measured (aware UTC).
    cycle_init: Mapped[datetime] = mapped_column(TZDateTime(), nullable=False)
    # Registry prediction for this run, frozen at observation time.
    expected_at: Mapped[datetime] = mapped_column(TZDateTime(), nullable=False)
    # Provider-reported publish wallclock — the actual measurement. Null when
    # the instrument didn't yield one (missing Last-Modified, OM availability
    # time of 0); the row is still worth keeping for its detection bracket.
    published_at: Mapped[datetime | None] = mapped_column(
        TZDateTime(), nullable=True
    )
    # When our loop noticed. Quantised by the freshness poll interval.
    detected_at: Mapped[datetime] = mapped_column(TZDateTime(), nullable=False)
    # Last dynamic check that did NOT yet see this run. Brackets the truth as
    # ``(last_absent_at, published_at]`` when published_at is null, and acts as
    # a consistency check when it isn't (published_at < last_absent_at means
    # the provider's timestamp contradicts what we observed).
    last_absent_at: Mapped[datetime | None] = mapped_column(
        TZDateTime(), nullable=True
    )
    # Which instrument produced published_at: "sentinel_mtime" |
    # "http_last_modified" | "om_meta". These are not equivalent — a sentinel
    # mtime is when *our* watcher finished writing, an OM availability time is
    # the provider's own record, an HTTP Last-Modified is the origin file's.
    # Different systematic biases; pooling them silently would be wrong.
    observed_via: Mapped[str] = mapped_column(String(24), nullable=False)


class LiveTickTimingRow(Base):
    """One flight's pass through one live tick (#751): when each hop happened.

    The hops of an observation's way to the pilot's screen, as far as one tick
    sees them: the report's own time (METAR obs, TAF issue, SIGMET valid-from,
    radar/cells frame), when we fetched it, when the tick committed the layer
    (``committed_at`` is the ``live_updated_at`` it wrote, which is what a
    ``/live`` poll serves), and when the highlight landed. The last hop, the
    device, is :class:`LiveDeliveryRow`.

    Durations are derived at read time (``tasks/live_timing.latency_report``),
    never stored. ``new_items_json`` lists what this tick showed for the first
    time (each report with its own time and fetch time, each alert-tier
    ``appeared`` event with its evidence time), so the per-item end-to-end
    chain needs no per-pack history scrape.

    No foreign keys, like ``briefing_refresh_jobs``: account deletion removes
    a user's rows explicitly (``api/app._on_delete_user``), and the retention
    purge bounds the table (``LIVE_LATENCY_RETENTION_DAYS``, 180 d).
    """

    __tablename__ = "live_tick_timing"
    __table_args__ = (
        Index("ix_live_tick_timing_committed_at", "committed_at"),
        Index("ix_live_tick_timing_flight_committed", "flight_id", "committed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    flight_id: Mapped[str] = mapped_column(String(256), nullable=False)
    pack_timestamp: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # fsp=6: committed_at is joined by equality against the served
    # live_updated_at, which carries microseconds.
    tick_started_at: Mapped[datetime] = mapped_column(TZDateTime(fsp=6), nullable=False)
    committed_at: Mapped[datetime] = mapped_column(TZDateTime(fsp=6), nullable=False)
    tick_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    flight_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Newest report of each kind in this tick's blocks, and when we fetched it.
    metar_observed_at: Mapped[datetime | None] = mapped_column(TZDateTime(fsp=6), nullable=True)
    metar_fetched_at: Mapped[datetime | None] = mapped_column(TZDateTime(fsp=6), nullable=True)
    taf_issued_at: Mapped[datetime | None] = mapped_column(TZDateTime(fsp=6), nullable=True)
    taf_fetched_at: Mapped[datetime | None] = mapped_column(TZDateTime(fsp=6), nullable=True)
    sigmet_issued_at: Mapped[datetime | None] = mapped_column(TZDateTime(fsp=6), nullable=True)
    sigmet_fetched_at: Mapped[datetime | None] = mapped_column(TZDateTime(fsp=6), nullable=True)
    # Radar field the observed block sampled; the cells frame the storms came
    # from, when the home node built it and when the droplet ingested it.
    radar_frame_at: Mapped[datetime | None] = mapped_column(TZDateTime(fsp=6), nullable=True)
    cells_frame_at: Mapped[datetime | None] = mapped_column(TZDateTime(fsp=6), nullable=True)
    cells_computed_at: Mapped[datetime | None] = mapped_column(TZDateTime(fsp=6), nullable=True)
    cells_received_at: Mapped[datetime | None] = mapped_column(TZDateTime(fsp=6), nullable=True)
    # written | rejected | call_failed | superseded | skipped | gated (unchanged
    # facts, carried forward) | null (highlights off).
    highlight_outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)
    highlight_requested_at: Mapped[datetime | None] = mapped_column(TZDateTime(fsp=6), nullable=True)
    highlight_written_at: Mapped[datetime | None] = mapped_column(TZDateTime(fsp=6), nullable=True)
    highlight_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    new_reports: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    new_alerts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    new_items_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Where the tick placed the flight (#761): the progress source and the
    # position fix it measured from (age at use = committed_at - fix_at).
    progress_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    fix_at: Mapped[datetime | None] = mapped_column(TZDateTime(fsp=6), nullable=True)


class LiveDeliveryRow(Base):
    """A client receiving a new live version of a flight (#751).

    One row per (flight, user, platform) per ``live_updated_at``: the first
    time that client got that version, not every poll. Delivery delay is
    ``requested_at - committed_at`` of the :class:`LiveTickTimingRow` whose
    ``committed_at`` equals ``served_live_updated_at`` (a ↻ press commits a
    version no tick row describes; those deliveries have no tick to join).

    ``delivered_via`` is ``poll``, or ``push`` (with ``push_sent_at``) for a
    live-alert push on an auto-refresh flight (#754, ``notify/live_alerts.py``).
    """

    __tablename__ = "live_delivery"
    __table_args__ = (
        UniqueConstraint(
            "flight_id", "user_id", "platform", "served_live_updated_at",
            name="uq_live_delivery_version",
        ),
        Index("ix_live_delivery_requested_at", "requested_at"),
        Index("ix_live_delivery_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    flight_id: Mapped[str] = mapped_column(String(256), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # ios | android | web | agent | other (api/client_info.py). iPadOS is not told
    # apart: the app's default URLSession agent is the same on both.
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    served_live_updated_at: Mapped[datetime] = mapped_column(TZDateTime(fsp=6), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(TZDateTime(fsp=6), nullable=False)
    delivered_via: Mapped[str] = mapped_column(String(8), nullable=False, default="poll")
    push_sent_at: Mapped[datetime | None] = mapped_column(TZDateTime(fsp=6), nullable=True)


class McpToolCallRow(Base):
    """One MCP tool call (#873) — the MCP usage signal for admin activity.

    Posted by the MCP server's middleware with the caller's own token after
    each tool returns, so ``user_id`` is the authenticated user. Token
    ``last_used_at`` is not a substitute: the MCP server checks the token on
    every protocol request (session open, tool listing), not only on calls.
    """

    __tablename__ = "mcp_tool_calls"
    __table_args__ = (
        Index("ix_mcp_tool_calls_ts", "ts"),
        Index("ix_mcp_tool_calls_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    ts: Mapped[datetime] = mapped_column(
        TZDateTime(), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    tool: Mapped[str] = mapped_column(String(64), nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    elapsed_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)


class UserPlatformDayRow(Base):
    """A user used a client platform on a UTC day (#879 platform split).

    One row per (day, user, platform): ``ios`` / ``android`` / ``web`` from the
    User-Agent of a session-authenticated request (``api/platform_usage.py``),
    ``mcp`` from a logged MCP tool call. Presence only, no counts — "which
    platforms do people use, and how many days" is the question it answers.
    """

    __tablename__ = "user_platform_days"
    __table_args__ = (
        UniqueConstraint("day", "user_id", "platform", name="uq_user_platform_day"),
        Index("ix_user_platform_days_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    day: Mapped[date_t] = mapped_column(Date, nullable=False)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
