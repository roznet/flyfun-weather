import Foundation

nonisolated struct FlightResponse: Codable, Identifiable, Sendable {
    let id: String
    let userId: String
    let profileId: Int?
    let aircraftId: Int?
    let aircraft: AircraftInfo?
    let routeName: String
    let waypoints: [String]
    let departureTime: String
    let targetDate: String
    let targetTimeUtc: Int
    let cruiseAltitudeFt: Int
    let flightCeilingFt: Int
    let flightDurationHours: Double
    let `private`: Bool
    let autoRefresh: Bool
    let autoRefreshHour: Int?
    let createdAt: String
    /// Latest briefing pack summary (assessment / outlook / advisory chips),
    /// inlined by `/api/flights` so the list card shows a traffic-light tag
    /// without a per-flight round-trip — same payload the web card reads. nil
    /// for a flight that has never been briefed.
    let latestBriefing: BriefingStatusInfo?
    /// Present only when the flight is saved beyond the forecast horizon (no
    /// model data yet). Drives the pending "available dd/mm" list chip and the
    /// pending-coverage card; nil once the flight is within range.
    let coverage: CoveragePending?
    /// Owner vs subscriber. Absent on older servers — treated as owner.
    let role: FlightRole?
    /// Timing-scenario Flexibility mode. Absent on older servers → treated as
    /// `.none`. `.alternate` grades the single `altDepartureTime`; the day modes
    /// run the departure-window scan. See `TimeOptionsResponse`. Placed last so
    /// the memberwise initializer's existing call sites only append two args.
    let flexibility: FlexibilityMode?
    /// The pinned alternate departure (ISO 8601), used when `flexibility` is
    /// `.alternate` or as the "★ your alternate" row of a day scan. nil = none set.
    let altDepartureTime: String?
    /// Per-flight briefing-notification override ("default" | "notify" | "mute").
    /// Stored as a tolerant string (see `notifyOverrideMode`) and defaulted so
    /// the synthesized memberwise init keeps existing call sites unchanged.
    /// Absent on older servers → treated as "default".
    var notifyOverride: String? = nil

    /// Server-assigned logbook bucket ("future" | "recent" | "past"). "recent" is
    /// the debrief-nudge window (recent past flights not yet debriefed). Absent on
    /// older servers → nil; the flight list then falls back to client-side date
    /// bucketing. `var … = nil` (not `let`) so it decodes AND the synthesized
    /// memberwise init keeps existing call sites unchanged.
    var section: String? = nil
    /// The pilot's stored debrief for this flight, inlined by `/api/flights` for
    /// owned past flights only (nil otherwise / older servers). Lets the list show
    /// a "debriefed ✓" glyph and the briefing seed its debrief card without a
    /// per-flight round-trip.
    var debrief: DebriefResponse? = nil
    /// #1023: the server built this flight's debrief report at window close
    /// (owner only). The Debrief section on the Observed tab loads the report
    /// once this is set. Absent on older servers → nil.
    var debriefReady: Bool? = nil
    /// #1023: how many of the report's questions are still unanswered. Drives
    /// the list's "Needs debrief" glyph (#1024). Absent → nil (= 0).
    var questionsOpen: Int? = nil

    /// Short base62 token for the flight's share link (`/s/{shareCode}`). The
    /// server emits `share_code` on every flight created after migration 049; the
    /// app uses it to build the ShareLink URL (owner) and it round-trips through
    /// the by-share resolver (subscriber preview). `var … = nil` so it decodes
    /// AND the synthesized memberwise init keeps existing call sites unchanged;
    /// absent on very old rows → nil (no share affordance).
    var shareCode: String? = nil

    /// The flight owner's display name — set by the server only on the subscriber
    /// view (`role == .subscriber`). Drives the "Shared by …" preview banner; nil
    /// falls back to a generic "Shared flight" label (server never sends the
    /// owner's email). `var … = nil` so it decodes AND keeps memberwise-init call
    /// sites unchanged; absent on older servers / the owner's own view → nil.
    var ownerDisplayName: String? = nil

    /// The original Field-15 route text the pilot typed, when one was captured
    /// (`raw_route`). NULL for flights created without one — distinct from "the
    /// input was empty" — and paired server-side with a `parser_version` stamp
    /// that marks which euro_aip release derived `waypoints` from it. The app
    /// reads it to decide whether a route edit should replace the annotation:
    /// sending `raw_route` on an *untouched* route would re-stamp
    /// `parser_version` to the current release and destroy its value as a
    /// re-derive marker. `var … = nil` so it decodes AND keeps the synthesized
    /// memberwise init's existing call sites unchanged.
    var rawRoute: String? = nil
    /// #1106: level changes along the route, from `WPT/N0120F150` groups in
    /// `raw_route`. nil or empty for a single-level flight (and older servers).
    var levelChanges: [LevelChangeInfo]? = nil
    /// Pilot's free-text description (#587). Owner-only (nil for subscribers).
    var description: String? = nil

    /// Trip membership (#602): which trip this leg belongs to, and where it sits
    /// in the chain. `nil` for an ungrouped flight and on older servers.
    ///
    /// Phase 1 on iOS is deliberately just this — the list shows a "leg 2 of 3"
    /// badge from it, with no new screen. The full trip UI (chain strip,
    /// binding-leg callout, trip refresh) is web-only for now; the field is what
    /// lets the list group later without a redesign.
    /// `var … = nil` so it decodes AND keeps memberwise-init call sites unchanged.
    var trip: TripLegRef? = nil

    /// Whether the viewer has already subscribed to this (someone else's) flight.
    /// Flips the shared-flight preview banner button Subscribe ↔ Unsubscribe.
    /// `var … = nil` so it decodes AND keeps memberwise-init call sites unchanged;
    /// absent on older servers → treated as not-subscribed via `hasSubscribed`.
    var isSubscribed: Bool? = nil

    /// `isSubscribed` folded to a plain Bool so callers never juggle the optional.
    var hasSubscribed: Bool { isSubscribed ?? false }

    /// Whether this flight can be shared: only the owner, and only when it isn't
    /// private (recipients of a private link would 404), and only once the server
    /// has minted a share code. Mirrors the web share-affordance gate.
    var isShareable: Bool {
        isEditable && !`private` && !(shareCode ?? "").isEmpty
    }

    /// Per-flight override folded to an enum, tolerant of unknown/absent values.
    var notifyOverrideMode: FlightNotifyOverride {
        FlightNotifyOverride(rawValue: notifyOverride ?? "default") ?? .default
    }

    /// Logbook section folded to an enum. On a legacy server that omits
    /// `section`, mirror `FlightListView.groupedFlights`' date bucketing exactly
    /// (Future until the flight *ends*, then Recent = departed within 7 days) so
    /// a card's Recent-debrief nudge matches the list's Recent group instead of
    /// never appearing. The Future boundary is duration-aware on both sides —
    /// the server's `_flight_has_ended` — so an in-progress flight stays Future.
    func resolvedSection(now: Date = AppClock.now()) -> FlightSection {
        if let section, let parsed = FlightSection(rawValue: section) { return parsed }
        guard let dep = departureDate else { return .future }
        if !hasEnded(now: now) { return .future }
        if dep >= now.addingTimeInterval(-7 * 24 * 3600) { return .recent }
        return .past
    }

    var flightSection: FlightSection { resolvedSection() }

    /// Whether this flight already has a stored debrief.
    var hasDebrief: Bool { debrief != nil }

    /// #1024: unanswered debrief questions (server count), 0 when absent.
    var openDebriefQuestions: Int { questionsOpen ?? 0 }

    /// The list's "Needs debrief" glyph (#1024): owner only, while the report
    /// has open questions, or on a recent past flight with no debrief yet.
    var needsDebrief: Bool {
        guard isEditable else { return false }
        return openDebriefQuestions > 0 || (flightSection == .recent && !hasDebrief)
    }

    /// The list offers a quick debrief (#1062): owner only; before departure
    /// (cancelled / monitor only), or a recent past flight, or one whose
    /// report still has open questions. Web twin: `flights-ui.ts`.
    var offersQuickDebrief: Bool {
        guard isEditable else { return false }
        return !isPast || flightSection == .recent || openDebriefQuestions > 0
    }

    /// Parsed departure date for display.
    var departureDate: Date? {
        ISO8601DateFormatter().date(from: departureTime)
    }

    /// Whether the flight has already ended (departure + duration in the past).
    /// Mirrors the web `isFlightPast` so past-flight UI gating matches across
    /// clients (e.g. the per-flight notify bell is hidden for flown flights).
    var isPast: Bool { hasEnded() }

    /// Whether the flight has ended by `now` (departure + duration). The single
    /// duration-aware boundary on this type, mirroring the server's
    /// `_flight_has_ended` and the web's `isFlightPast`: a flight that departed
    /// 30 minutes ago on a 3-hour trip is still in progress, not past. A
    /// zero-duration flight (a real case — the add-flight flow confirms it) is
    /// past the instant it departs. `now` is a parameter for deterministic tests.
    func hasEnded(now: Date = AppClock.now()) -> Bool {
        guard let departure = departureDate else { return false }
        return now > departure.addingTimeInterval(flightDurationHours * 3600)
    }

    /// How long after the planned departure the server still accepts a
    /// take-off (`MAX_TAKEOFF_DELAY_H` in `tasks/live_tick.py`, #760): a later
    /// one is a different flight day. Bounds how far a started flight's
    /// windows stretch past the plan (#874). Keep in step with the server.
    static let maxTakeoffDelayHours: Double = 6

    /// Whether `now` falls in the flight's tracking window: departure −2h to
    /// departure + duration + 2h. This is the single source of truth for that
    /// window — the briefing view's Start/Stop uses it instead of reimplementing
    /// the formula, and it mirrors the server's flight window in `storage/pireps.py`.
    ///
    /// `started`: the flight is started and not yet landed on this device
    /// (`LivePositionService.isStartedNotLanded`). Its window then stays open
    /// as late as the server would still take the flight off and fly it
    /// (#874): a leg that takes off after its planned arrival keeps tracking
    /// until it lands. `now` is a parameter for deterministic testing.
    func isInTrackingWindow(now: Date = AppClock.now(), started: Bool = false) -> Bool {
        guard let departure = departureDate, let end = trackingWindowEnd(started: started) else { return false }
        let start = departure.addingTimeInterval(-2 * 3600)
        return now >= start && now <= end
    }

    /// When the tracking window closes (the tracking auto-stop): planned
    /// arrival + 2h, or for a started flight the latest take-off the server
    /// accepts (`maxTakeoffDelayHours`) + duration + 2h (#874).
    func trackingWindowEnd(started: Bool = false) -> Date? {
        guard let departure = departureDate else { return nil }
        let delay = started ? Self.maxTakeoffDelayHours : 0
        return departure.addingTimeInterval((delay + flightDurationHours + 2) * 3600)
    }

    /// Whether `now` falls in the server's live-observation window (#637):
    /// departure −3h to departure + duration + 1h, the span in which the server
    /// refreshes the flight's live layer every ~10 min. Gates the briefing's
    /// D-0 live poll — outside it `/live` only moves on a manual refresh.
    /// `started` stretches the end as `isInTrackingWindow` does (#874): the
    /// server moves its own window with the take-off.
    /// `now` is a parameter for deterministic testing.
    func isInLiveObservationWindow(now: Date = AppClock.now(), started: Bool = false) -> Bool {
        guard let departure = departureDate else { return false }
        let start = departure.addingTimeInterval(-3 * 3600)
        return now >= start && !hasLiveObservationWindowEnded(now: now, started: started)
    }

    /// Whether the live-observation window is over (arrival + 1h has passed;
    /// for a started flight, the latest take-off + duration + 1h, #874), so a
    /// poll loop can stop for good rather than idling.
    func hasLiveObservationWindowEnded(now: Date = AppClock.now(), started: Bool = false) -> Bool {
        guard let departure = departureDate else { return true }
        let delay = started ? Self.maxTakeoffDelayHours : 0
        return now > departure.addingTimeInterval((delay + flightDurationHours + 1) * 3600)
    }

    /// Whether a refresh would take the server's *historical* (admin-only) path.
    ///
    /// Mirrors `_classify_refresh_time` in `api/packs.py`: a flight stays a live
    /// refresh until `departure + min(duration + 3h, 12h)`, and only past that is
    /// it archive-only. Deliberately **not** `isPast` — that fires at
    /// `departure + duration`, so gating refresh on it would kill the button
    /// during the post-arrival grace window, which is precisely the in-progress
    /// period where a pilot most wants to re-pull. Keep the two constants in step
    /// with `_INFLIGHT_GRACE` / `_MAX_INFLIGHT_WINDOW` server-side.
    /// `now` is a parameter for deterministic testing.
    func isHistoricalForRefresh(now: Date = AppClock.now()) -> Bool {
        guard let departure = departureDate else { return false }
        guard departure < now else { return false }
        let grace: TimeInterval = 3 * 3600
        let maxWindow: TimeInterval = 12 * 3600
        let liveWindow = min(flightDurationHours * 3600 + grace, maxWindow)
        return now > departure.addingTimeInterval(liveWindow)
    }

    /// Short title: "ORIGIN → DEST" from waypoints.
    var shortTitle: String {
        guard let origin = waypoints.first, let dest = waypoints.last else {
            return routeName
        }
        return "\(origin.uppercased()) → \(dest.uppercased())"
    }

    /// Whether the current user may edit this flight. Subscribers (shared flights)
    /// are read-only; owners and legacy flights without a role are editable.
    var isEditable: Bool {
        role != .subscriber
    }

    /// `flexibility` with the absent/legacy case folded to `.none`, so callers
    /// never juggle the optional.
    var effectiveFlexibility: FlexibilityMode {
        flexibility ?? .none
    }
}

/// Whether the signed-in user owns this flight or is a read-only subscriber.
nonisolated enum FlightRole: String, Codable, Sendable {
    case owner
    case subscriber
}

/// Server-assigned logbook bucket for the flight list (mirrors the web
/// `section`). `recent` is the debrief-nudge window: recent past flights not yet
/// debriefed (bounded server-side), so a `recent` flight is the one to debrief.
nonisolated enum FlightSection: String, Codable, Sendable {
    case future
    case recent
    case past
}

/// Per-flight briefing-notification override (mirrors the server
/// `Flight.notify_override`). `default` follows the account "Briefing updates"
/// setting; `notify` fires on any update to this flight even if the account is
/// Off; `mute` never notifies. Delivery still uses the global channels.
nonisolated enum FlightNotifyOverride: String, Codable, Sendable, CaseIterable, Identifiable {
    case `default`
    case notify
    case mute

    var id: String { rawValue }

    /// Bell menu label.
    var label: String {
        switch self {
        case .default: "Default"
        case .notify: "Always"
        case .mute: "Mute"
        }
    }

    /// SF Symbol reflecting the state.
    var systemImage: String {
        switch self {
        case .default: "bell"
        case .notify: "bell.fill"
        case .mute: "bell.slash"
        }
    }
}

/// Timing-scenario Flexibility mode (mirrors the server `Flight.flexibility` and
/// the web `FlexibilityMode`). Raw values match the wire format verbatim — they
/// decode from string *values*, which the decoder's snake-case key strategy does
/// not touch, so `sameDay` must carry the explicit `"same_day"` raw value.
nonisolated enum FlexibilityMode: String, Codable, Sendable, CaseIterable {
    case none
    case alternate
    case sameDay = "same_day"
    case prevDay = "prev_day"
    case nextDay = "next_day"

    /// Human label for the flight-editor picker.
    var label: String {
        switch self {
        case .none: "None — just this flight"
        case .alternate: "Alternate time — grade one other departure"
        case .sameDay: "Same day — scan for better windows"
        case .prevDay: "Previous day"
        case .nextDay: "Next day"
        }
    }

    /// Tolerant decode: an unrecognized wire value (e.g. a mode added
    /// server-side before this client knows it) degrades to `.none` instead of
    /// throwing — matching the tolerant-decode contract the rest of the timing
    /// DTOs follow. `FlightResponse` relies on synthesized `Codable` and the
    /// live list decode (`APIClient.request`) is non-tolerant, so without this a
    /// single unknown `flexibility` value would fail the *entire* flights-list
    /// decode, not just that one field. (`effectiveFlexibility` already folds
    /// `.none` to "no scan", so this is a no-op for callers.)
    init(from decoder: any Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self = FlexibilityMode(rawValue: raw) ?? .none
    }
}

/// Weather-coverage status for a flight saved beyond the forecast horizon.
/// Present on `FlightResponse.coverage` only while no model reaches the flight
/// date yet; the UI shows a neutral pending state instead of an assessment.
/// `Equatable` so `FlightCardView` can diff on it (see its `==`).
nonisolated struct CoveragePending: Codable, Sendable, Equatable {
    /// ISO date (yyyy-MM-dd) — first (early-outlook) briefing appears.
    let availableDate: String
    /// ISO date — full GRIB briefing, if resolved. nil when unresolved.
    let fullBriefingDate: String?
    /// Whole days from today until `availableDate`.
    let daysUntilAvailable: Int

    /// Parsed `availableDate` for display (date-only, UTC).
    var availableDay: Date? { Self.isoDate.date(from: availableDate) }

    /// Parsed `fullBriefingDate` for display (date-only, UTC); nil if unresolved.
    var fullBriefingDay: Date? {
        fullBriefingDate.flatMap { Self.isoDate.date(from: $0) }
    }

    private static let isoDate: DateFormatter = {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.timeZone = TimeZone(identifier: "UTC")
        f.dateFormat = "yyyy-MM-dd"
        return f
    }()
}

/// Aircraft summary embedded in a flight, used for the list card label.
nonisolated struct AircraftInfo: Codable, Hashable, Sendable {
    let id: Int
    let icaoType: String
    let typeName: String
    let tailNumber: String?
    let nickname: String?

    var displayName: String {
        if let nickname, !nickname.isEmpty { return nickname }
        if let tailNumber, !tailNumber.isEmpty { return tailNumber }
        return typeName
    }
}

/// Summary of a flight's latest briefing pack, inlined in the flights list so
/// each card can render a status tag from the single `/api/flights` response
/// (mirrors the web `BriefingStatusInfo`). Scalar fields are optional so a
/// partial/legacy payload decodes rather than failing the whole flight.
/// `Equatable` so `FlightCardView` diffs on the briefing content (the card's
/// only source of truth) rather than `FlightResponse`'s id-only identity, which
/// would otherwise make a same-id/new-briefing update look unchanged (#426).
nonisolated struct BriefingStatusInfo: Codable, Sendable, Equatable {
    /// GREEN / AMBER / RED traffic-light verdict (short-range, within the GRIB
    /// horizon). nil when only a long-range `outlook` is available.
    let assessment: String?
    let assessmentReason: String?
    /// Long-range early outlook (beyond the GRIB horizon), e.g.
    /// TRENDING_SETTLED / MIXED_SIGNALS / TRENDING_UNSETTLED. Mutually
    /// exclusive with `assessment` — a tendency, not a verdict.
    let outlook: String?
    let outlookReason: String?
    let hasAdvisories: Bool?
    let advisorySummary: AdvisorySummary?
    /// The latest pack's fetch timestamp (ISO 8601), as the server sends it in
    /// `latest_briefing.fetch_timestamp`. Used by the flight list's
    /// level-triggered reconcile to detect that a briefing advanced even when
    /// the active-refresh poll never observed the refresh (#426). Optional (no
    /// default — a `let` with a default would be dropped from the synthesized
    /// `Codable`, never decoding the field); absent on older servers → nil.
    let fetchTimestamp: String?
    /// True when this flight has a notify-qualifying briefing update the pilot
    /// hasn't opened yet — the same server predicate that drives the app-icon
    /// badge. Drives the flight-row red "unseen" dot; the dot count matches the
    /// badge. Optional (no default — like `fetchTimestamp`, so it still decodes)
    /// and absent on older servers → nil (treated as not-unseen).
    let unseen: Bool?
    /// The latest pack's live-layer timestamp (#637); nil when there is no live
    /// data. `var … = nil` so the synthesized memberwise init keeps existing call
    /// sites compiling while still decoding.
    var liveUpdatedAt: String? = nil
}

/// Compact RED/AMBER advisory breakdown for the flights-list card chips.
nonisolated struct AdvisorySummary: Codable, Sendable, Equatable {
    let red: Int
    let amber: Int
    /// Severity-ordered named concerns, capped at 3 server-side.
    let top: [AdvisoryChip]
}

/// One named advisory concern for the summary chips.
nonisolated struct AdvisoryChip: Codable, Sendable, Equatable {
    let status: String  // "RED" | "AMBER"
    let name: String
}

/// The `trip` block the server embeds on every member flight.
///
/// Position and total are derived server-side from `departure_time` — there is
/// no stored leg position, so a rescheduled leg needs no client-side fixup.
nonisolated struct TripLegRef: Codable, Sendable, Equatable {
    let id: String
    let name: String
    /// 1-based index in departure-time order.
    let position: Int
    let total: Int
    /// The **trip's** auto-refresh switch, not this leg's.
    ///
    /// The control is split between two owners and the split is the point: for a
    /// member leg the *trip* decides **whether** to refresh (it refreshes the
    /// whole chain or none of it), while the leg keeps its own **hour** —
    /// whichever leg comes due first pulls in the rest, so the earliest leg's
    /// hour is the trip's effective refresh time. A leg's own `autoRefresh` is
    /// what it reverts to on leaving the trip, so it is not what governs it here.
    ///
    /// **Optional, not `Bool = false`.** Swift's synthesized `Decodable` ignores
    /// default values for non-optional properties — only `Optional` gets
    /// `decodeIfPresent` — so `var autoRefresh: Bool = false` would throw
    /// `keyNotFound` against a server that predates this field, failing the
    /// *entire flight list* rather than one value. Same pattern (and same
    /// reasoning) as `FlightResponse.isSubscribed`; read it through
    /// `tripAutoRefresh`.
    var autoRefresh: Bool? = nil

    /// `autoRefresh` folded to a plain Bool so callers never juggle the optional.
    /// Absent (older server) reads as off, which is also the server's default.
    var tripAutoRefresh: Bool { autoRefresh ?? false }
}

/// A level change along the route (#1106): the climb or descent starts at `waypoint`.
nonisolated struct LevelChangeInfo: Codable, Equatable, Sendable {
    let waypoint: String
    let levelFt: Int
}
