#if DEBUG
import Foundation

/// Deterministic, offline `BriefingRepository` for UI tests (`FLYFUN_MOCK=1`).
///
/// Serves canned fixtures so XCUITest journeys run with no backend, no network,
/// and no ~2-minute briefing wait. Endpoints a journey doesn't need yet throw
/// `FixtureError.notProvided` — wire them up as the journeys grow rather than
/// faking a whole briefing up front.
///
/// Flights use far-future departures so they land in the list's "Future" group
/// regardless of when the test runs.
///
/// A `@MainActor final class` (like the real `CachingBriefingRepository`, and
/// matching this project's default main-actor isolation) — the `createdFlights`
/// mutation is serialized by the main actor, and reads of the main-actor
/// `FixtureBriefingData` statics stay in-isolation. Every call arrives via
/// `await` through the `BriefingRepository` protocol.
///
/// `fixture-1` serves a full, coherent briefing (`FixtureBriefingData`) so the
/// advisory drill-down + cross-section journeys have real data; other flights'
/// briefing endpoints throw `notFound`/`notProvided` (they aren't opened by a
/// journey). In `offline` mode (`FLYFUN_MOCK_OFFLINE=1`) the repo reports itself
/// as serving a cached list (`CacheStatusReporting`), so the flight list shows
/// the offline banner + read-only behaviour without a real cache or network.
final class FixtureBriefingRepository: BriefingRepository, CacheStatusReporting {

    enum FixtureError: Error, CustomStringConvertible {
        case notProvided(String)
        var description: String { if case .notProvided(let m) = self { "fixture not provided: \(m)" } else { "" } }
    }

    /// Simulated offline state (`CacheStatusReporting`). `nonisolated let` so the
    /// flight list can read it synchronously, like `CachingBriefingRepository`.
    nonisolated let isServingCachedFlights: Bool

    /// Real briefings for App Store screenshots (`FLYFUN_MOCK_SHOWCASE=<path>`
    /// and `FLYFUN_MOCK_SHOWCASE_LIVE=<path>`, see `FixtureShowcase`). When set
    /// they are the only flights listed, so the screenshots show no test
    /// fixtures.
    let showcases: [FixtureShowcase]

    init(offline: Bool = false) {
        self.isServingCachedFlights = offline
        let env = ProcessInfo.processInfo.environment
        // try! like the fixtures below: a broken file must fail loudly.
        self.showcases = ["FLYFUN_MOCK_SHOWCASE", "FLYFUN_MOCK_SHOWCASE_LIVE"]
            .compactMap { env[$0].flatMap { $0.isEmpty ? nil : $0 } }
            .map { try! FixtureShowcase.load(path: $0) }
        // The live showcase replays a recorded moment: the app's clock reads it.
        if let clock = showcases.compactMap(\.clock).first { AppClock.pin(to: clock) }
    }

    /// The showcase, when `flightId` is one.
    private func showcase(_ flightId: String) -> FixtureShowcase? {
        showcases.first { $0.flight.id == flightId }
    }

    /// The live showcase's cell overlay, if one is loaded.
    private var showcaseCells: (frames: CellFramesResponse, display: CellDisplay)? {
        showcases.lazy.compactMap { s in s.cellFrames.flatMap { f in s.cellDisplay.map { (f, $0) } } }.first
    }

    /// Offline, `fixture-1` is the one flight with a "downloaded" pack, so it
    /// stays tappable while the rest of the list is read-only. Empty when online.
    func offlineReadyFlightIds() async -> Set<String> {
        isServingCachedFlights ? [FixtureBriefingData.flightId] : []
    }

    /// `fixture-1` (briefed) and `fixture-2` (no pack), from the shared
    /// `app/fixtures/api/flights.json`. Decoded loudly (see `FixtureFiles`): a
    /// model change that breaks it must not silently empty the list and fail
    /// every UI journey with a misleading "no flights" message.
    private static func decodeFlights() -> [FlightResponse] {
        FixtureFiles.decode([FlightResponse].self, "flights")
    }

    private let flightsFixture = decodeFlights()
    /// Flights created during a journey via `createFlight`, so the new flight
    /// shows up on the next `flights()` reload.
    private var createdFlights: [FlightResponse] = []
    /// Flights removed during a journey, filtered out of subsequent loads. Two
    /// producers, same need: bulk delete (whose whole assertion is that the
    /// selected rows disappear after the confirmation, so it is served for real
    /// rather than `notProvided`) and `moveFlight`, where the source flight stops
    /// being listed exactly as it does server-side — a move is create-new +
    /// delete-old in one transaction.
    private var deletedFlightIds: Set<String> = []

    // MARK: Served

    func flights() async throws -> [FlightResponse] { allFlights }

    /// Every fixture + journey-created flight, minus anything deleted or moved.
    /// `FixtureTripData.legs` are merged in so the list groups a real trip
    /// (#607); they are separate rows from `fixture-1`/`fixture-2` precisely so
    /// the older journeys keep asserting against untouched fixtures.
    private var allFlights: [FlightResponse] {
        if !showcases.isEmpty { return showcases.map(\.flight) }
        return (flightsFixture.map(withMockDebrief) + FixtureTripData.legs + createdFlights)
            .filter { !deletedFlightIds.contains($0.id) }
    }

    /// `FLYFUN_MOCK_DEBRIEF=1`: `fixture-1` carries the server's report flags
    /// (#1023) so the briefing opens its Debrief section.
    private func withMockDebrief(_ flight: FlightResponse) -> FlightResponse {
        guard Self.mockDebrief, isBriefed(flight.id) else { return flight }
        var f = flight
        f.debriefReady = true
        f.questionsOpen = FixtureFiles.decode(DebriefReport.self, "debrief-report").questions.count - debriefAnswers.count
        f.debrief = storedDebrief
        return f
    }

    func flight(id: String) async throws -> FlightResponse {
        guard let match = allFlights.first(where: { $0.id == id }) else {
            throw APIError.notFound
        }
        return match
    }

    func createFlight(_ request: CreateFlightRequest) async throws -> FlightResponse {
        let flight = FlightResponse(
            id: "created-\(createdFlights.count + 1)",
            userId: "uitest", profileId: nil, aircraftId: request.aircraftId, aircraft: nil,
            routeName: request.waypoints.joined(separator: " "),
            waypoints: request.waypoints,
            departureTime: request.departureTime,
            targetDate: "2099-07-05", targetTimeUtc: 1000,
            cruiseAltitudeFt: request.cruiseAltitudeFt ?? 8000,
            flightCeilingFt: request.flightCeilingFt ?? 13000,
            flightDurationHours: request.flightDurationHours ?? 2.0,
            private: false, autoRefresh: false, autoRefreshHour: nil,
            createdAt: "2099-06-25T09:00:00Z", latestBriefing: nil, coverage: nil, role: nil,
            flexibility: request.flexibility, altDepartureTime: nil,
            // Stored like the server does, so a create-then-edit journey sees the
            // Field-15 string the edit form now seeds its route input from.
            rawRoute: request.rawRoute
        )
        createdFlights.append(flight)
        return flight
    }
    /// Served (not `notProvided`): the multi-select journey's whole assertion is
    /// that the selected rows are gone after the confirmation, so the fixture has
    /// to actually forget them. Unknown ids come back in `notFound`, like the
    /// server's owner-scoped behaviour.
    func bulkDeleteFlights(ids: [String]) async throws -> BulkDeleteResponse {
        let known = Set(allFlights.map(\.id))
        let deleted = ids.filter { known.contains($0) }
        deletedFlightIds.formUnion(deleted)
        return BulkDeleteResponse(deleted: deleted, notFound: ids.filter { !known.contains($0) })
    }

    /// Mirror the server's move semantics well enough for the structural-edit
    /// journey (#552): the source flight disappears and a *new* flight takes its
    /// place, so the list ends up with the same number of rows and the pilot lands
    /// on the new one. Duplicate needs nothing extra — it goes through
    /// `createFlight`, which already leaves the original in place.
    func moveFlight(flightId: String, request: MoveFlightRequest) async throws -> FlightResponse {
        guard let source = allFlights.first(where: { $0.id == flightId }) else {
            throw APIError.notFound
        }
        let movedWaypoints = request.waypoints ?? source.waypoints
        // The server's three-way `raw_route` rule (`api/flights.py::move_flight`),
        // which the rest of this synthesis already mirrors field for field:
        //   • sent in the body        → store it
        //   • omitted, route changed  → clear it (the old string would lie)
        //   • omitted, route unchanged → keep the source's
        // Hard-coding nil here would give a future raw-route-across-move test a
        // false pass from the fixture rather than exercising the client.
        let movedRawRoute: String?
        if let requested = request.rawRoute {
            movedRawRoute = requested
        } else if movedWaypoints != source.waypoints {
            movedRawRoute = nil
        } else {
            movedRawRoute = source.rawRoute
        }
        let moved = FlightResponse(
            id: "moved-\(flightId)",
            userId: source.userId, profileId: source.profileId,
            aircraftId: source.aircraftId, aircraft: source.aircraft,
            routeName: movedWaypoints.joined(separator: " "),
            waypoints: movedWaypoints,
            departureTime: request.departureTime ?? source.departureTime,
            targetDate: String((request.departureTime ?? source.departureTime).prefix(10)),
            targetTimeUtc: source.targetTimeUtc,
            cruiseAltitudeFt: request.cruiseAltitudeFt ?? source.cruiseAltitudeFt,
            flightCeilingFt: request.flightCeilingFt ?? source.flightCeilingFt,
            flightDurationHours: request.flightDurationHours ?? source.flightDurationHours,
            private: source.private, autoRefresh: source.autoRefresh,
            autoRefreshHour: source.autoRefreshHour,
            createdAt: source.createdAt, latestBriefing: nil, coverage: nil, role: source.role,
            flexibility: source.flexibility, altDepartureTime: source.altDepartureTime,
            rawRoute: movedRawRoute
        )
        deletedFlightIds.insert(flightId)
        createdFlights.append(moved)
        return moved
    }

    func triggerRefresh(flightId: String) async throws {}

    func aircraft() async throws -> [AircraftResponse] { [] }
    func profiles() async throws -> [ProfileResponse] { [] }
    func usageSummary() async throws -> UsageSummaryResponse {
        // No usage in fixtures — report "never scanned" so the explainer shows.
        try JSONDecoder.weatherBrief.decode(UsageSummaryResponse.self, from: Data("{}".utf8))
    }
    func searchAircraftTypes(_ query: String) async throws -> [AircraftTypeResponse] { [] }
    func fetchDebrief(flightId: String) async throws -> DebriefResponse { throw APIError.notFound }
    func upsertDebrief(flightId: String, request: DebriefRequest) async throws -> DebriefResponse {
        guard Self.mockDebrief, isBriefed(flightId) else { throw FixtureError.notProvided("upsertDebrief") }
        let saved = DebriefResponse(flightId: flightId, decision: request.decision, reasons: request.reasons,
                                    outcomes: [:], note: request.note, form: request.form,
                                    createdAt: "2099-07-01T12:00:00Z", updatedAt: "2099-07-01T12:00:00Z")
        storedDebrief = saved
        if request.decision == "cancelled" { debriefAnswers = [:] }
        return saved
    }

    // MARK: Debrief report (#1024) — `FLYFUN_MOCK_DEBRIEF=1`

    /// Serves `fixture-1` as a flown flight whose report is built
    /// (`debrief_ready`), with the shared `debrief-report.json`. Off by default
    /// so the other journeys see `fixture-1` exactly as before.
    private static var mockDebrief: Bool { ProcessInfo.processInfo.environment["FLYFUN_MOCK_DEBRIEF"] == "1" }
    private var debriefAnswers: [String: DebriefReport.Answer] = [:]
    private var storedDebrief: DebriefResponse?

    func debriefReport(flightId: String) async throws -> DebriefReport {
        guard Self.mockDebrief, isBriefed(flightId) else { throw APIError.notFound }
        let base = FixtureFiles.decode(DebriefReport.self, "debrief-report")
        if storedDebrief?.decision == "cancelled" {
            return DebriefReport(flightId: base.flightId, status: base.status, message: base.message,
                                 cancelled: true, summary: base.summary, questions: [])
        }
        let questions = base.questions.map { q in
            DebriefReport.Question(id: q.id, kind: q.kind, text: q.text, options: q.options,
                                   avoidable: q.avoidable, answer: debriefAnswers[q.id])
        }
        return DebriefReport(flightId: base.flightId, status: base.status, message: base.message,
                             cancelled: base.cancelled, summary: base.summary, questions: questions)
    }

    func saveDebriefAnswers(flightId: String, request: DebriefAnswersRequest) async throws -> DebriefReport {
        guard Self.mockDebrief, isBriefed(flightId) else { throw APIError.notFound }
        for item in request.answers {
            debriefAnswers[item.questionId] = item.answer.map {
                DebriefReport.Answer(answer: $0, avoided: item.avoided, note: item.note,
                                     answeredAt: "2099-07-01T12:00:00Z")
            }
        }
        return try await debriefReport(flightId: flightId)
    }
    func deleteDebrief(flightId: String) async throws {}
    func submitDigestFeedback(_ request: DigestFeedbackRequest) async throws {}
    func submitHighlightFeedback(_ request: HighlightFeedbackRequest) async throws {}
    func submitGeneralFeedback(_ request: GeneralFeedbackRequest) async throws {}
    func postLivePosition(flightId: String, request: LivePositionRequest) async throws -> LivePositionResult {
        LivePositionResult(accepted: request.fixes.count, landedRecorded: request.landed)
    }
    func refreshStream(flightId: String, source: RefreshSource) async -> AsyncThrowingStream<RefreshEvent, Error> {
        AsyncThrowingStream { $0.finish() }
    }

    // MARK: Briefing pack — served for `fixture-1` (#318)

    /// The one fixture flight that carries a full briefing. Endpoints below serve
    /// `FixtureBriefingData` for it and throw `notFound` for anything else — a
    /// created/other flight then follows the normal "no pack yet" path rather
    /// than rendering fixture-1's data under the wrong route.
    private func isBriefed(_ flightId: String) -> Bool { flightId == FixtureBriefingData.flightId }

    func latestPack(flightId: String) async throws -> PackMetaResponse {
        if let s = showcase(flightId) { return s.pack }
        guard isBriefed(flightId) else { throw APIError.notFound }
        return FixtureBriefingData.pack
    }
    func packs(flightId: String) async throws -> [PackMetaResponse] {
        if let s = showcase(flightId) { return [s.pack] }
        return isBriefed(flightId) ? FixtureBriefingData.packs : []
    }
    /// A null layer by default (what the server returns before any live data),
    /// so the existing journeys render exactly as before. `FLYFUN_MOCK_LIVE=1`
    /// serves a populated layer instead, so the "Since this briefing" panel,
    /// the observed-as-of row and the row highlights can be exercised in mock
    /// mode (#637). `FLYFUN_MOCK_LIVE_JSON` serves that exact layer (a `/live`
    /// response body) — the live-scenario UI tests feed one tick of a real
    /// flight morning per launch this way.
    func liveLayer(flightId: String) async throws -> LiveLayerResponse {
        if let s = showcase(flightId) { return s.liveLayer }
        guard isBriefed(flightId) else { throw APIError.notFound }
        let env = ProcessInfo.processInfo.environment
        if let json = env["FLYFUN_MOCK_LIVE_JSON"], !json.isEmpty {
            return try JSONDecoder.weatherBrief.decode(LiveLayerResponse.self, from: Data(json.utf8))
        }
        return env["FLYFUN_MOCK_LIVE"] == "1"
            ? FixtureBriefingData.liveLayer
            : FixtureBriefingData.nullLiveLayer
    }
    func airportWeather(icao: String, day: Int, hour: Int) async throws -> AirportWeatherResponse {
        throw FixtureError.notProvided("airportWeather")
    }
    func forecastMap(day: Int, hour: Int) async throws -> ForecastMapResponse {
        throw FixtureError.notProvided("forecastMap")
    }
    func forecastDays() async throws -> ForecastDaysResponse {
        throw FixtureError.notProvided("forecastDays")
    }
    func frequentAirports() async throws -> FrequentAirportsResponse {
        throw FixtureError.notProvided("frequentAirports")
    }
    /// Demo flights have no archive: an empty Past screen, not an error.
    func pastArchive(_ query: [URLQueryItem]) async throws -> PastArchiveResponse {
        PastArchiveResponse(view: "list", total: 0, limit: 0, offset: 0,
                            facets: PastArchiveFacets(source: "forecast", tags: [:], outcomes: [:], notRecorded: 0),
                            rows: [])
    }
    func nowMap() async throws -> HistoricalMapResponse {
        throw FixtureError.notProvided("nowMap")
    }
    func nowAirportCard(icao: String) async throws -> AirportObservation? { nil }
    func historicalMap(at: Date, lead: Int) async throws -> HistoricalMapResponse {
        throw FixtureError.notProvided("historicalMap")
    }
    func historicalRange() async throws -> HistoricalRangeResponse {
        throw FixtureError.notProvided("historicalRange")
    }
    func observedFrames(source: String) async throws -> ObservedFramesResponse {
        throw FixtureError.notProvided("observedFrames")
    }
    func observedImageryStatus() async throws -> ObservedImageryStatusResponse {
        throw FixtureError.notProvided("observedImageryStatus")
    }
    func observedTile(path: String) async throws -> Data {
        throw FixtureError.notProvided("observedTile")
    }
    func observedCellFrames() async throws -> CellFramesResponse {
        if let cells = showcaseCells { return cells.frames }
        throw FixtureError.notProvided("observedCellFrames")
    }
    /// The showcase serves its one frame, already clipped to its route, for
    /// any path: the map asks for that frame's key and the route box.
    func observedCellDisplay(path: String) async throws -> CellDisplay {
        if let cells = showcaseCells { return cells.display }
        throw FixtureError.notProvided("observedCellDisplay")
    }
    func observedFlashes(path: String) async throws -> ObservedFlashesResponse {
        throw FixtureError.notProvided("observedFlashes")
    }
    func advisories(flightId: String, timestamp: String) async throws -> AdvisoriesResponse {
        if let s = showcase(flightId) { return s.advisories }
        guard isBriefed(flightId) else { throw APIError.notFound }
        return FixtureBriefingData.advisories
    }
    func advisoryDetail(flightId: String, timestamp: String, advisoryId: String) async throws -> AdvisoryDetailResponse {
        if let s = showcase(flightId) {
            guard let detail = s.advisoryDetails[advisoryId] else { throw APIError.notFound }
            return detail
        }
        guard isBriefed(flightId), advisoryId == "convective" else { throw FixtureError.notProvided("advisoryDetail(\(advisoryId))") }
        return FixtureBriefingData.convectiveDetail
    }
    func digest(flightId: String, timestamp: String) async throws -> DigestResponse {
        if let s = showcase(flightId) { return s.digest }
        guard isBriefed(flightId) else { throw APIError.notFound }
        return FixtureBriefingData.digest
    }
    func snapshot(flightId: String, timestamp: String) async throws -> SnapshotResponse {
        if let s = showcase(flightId) { return s.snapshot }
        guard isBriefed(flightId) else { throw APIError.notFound }
        return FixtureBriefingData.snapshot
    }
    func routeAnalyses(flightId: String, timestamp: String) async throws -> RouteAnalysesResponse {
        if let s = showcase(flightId) { return s.routeAnalyses }
        guard isBriefed(flightId) else { throw APIError.notFound }
        return FixtureBriefingData.routeAnalyses
    }
    func elevation(flightId: String, timestamp: String) async throws -> ElevationResponse {
        if let s = showcase(flightId) { return s.elevation }
        guard isBriefed(flightId) else { throw APIError.notFound }
        return FixtureBriefingData.elevation
    }
    func routeFronts(flightId: String, timestamp: String) async throws -> RouteFrontsResponse {
        throw APIError.notFound  // no fixture pack has front detection on
    }
    /// Built by the server's own builder from `route-analyses.json`
    /// (`scripts/export_compare_agreement_fixture.py`), over all its models; a
    /// model subset gets the same answer, which is enough for the journeys.
    func compareAgreement(flightId: String, timestamp: String, models: [String]) async throws -> CompareAgreement {
        guard showcase(flightId) == nil, isBriefed(flightId) else { throw APIError.notFound }
        return FixtureBriefingData.compareAgreement
    }
    /// Built by the server's own builder (`scripts/export_inspector_rows_fixture.py`).
    func inspectorRows(flightId: String, timestamp: String) async throws -> InspectorRows {
        guard showcase(flightId) == nil, isBriefed(flightId) else { throw APIError.notFound }
        return FixtureBriefingData.inspectorRows
    }

    // MARK: Not yet needed by a journey

    func updateFlight(flightId: String, request: UpdateFlightRequest) async throws -> UpdateFlightResponse { throw FixtureError.notProvided("updateFlight") }
    func deleteFlight(id: String) async throws { throw FixtureError.notProvided("deleteFlight") }
    func createAircraft(_ request: CreateAircraftRequest) async throws -> AircraftResponse { throw FixtureError.notProvided("createAircraft") }
    func updateAircraft(id: Int, request: UpdateAircraftRequest) async throws -> AircraftResponse { throw FixtureError.notProvided("updateAircraft") }
    func deleteAircraft(id: Int) async throws { throw FixtureError.notProvided("deleteAircraft") }
    /// Canned FPL parse for the paste-flight-plan journey. The real endpoint
    /// runs `euro_aip.parse_icao_fpl` server-side; a fixture only has to prove
    /// the client half — a successful parse must fill the form and leave the
    /// add-flight sheet standing. Anything that isn't a `(FPL-...)` block comes
    /// back as the server's error string so the failure branch is exercisable too.
    func parseFpl(_ text: String) async throws -> ParseFplResponse {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.hasPrefix("(FPL-") else {
            return ParseFplResponse(
                waypoints: [], date: nil, timeUtc: nil, altitudeFt: nil,
                durationHours: nil, flightRules: nil, aircraftType: nil,
                rawRoute: nil,
                error: "Could not parse flight plan. Expected (FPL-...) format."
            )
        }
        return ParseFplResponse(
            waypoints: ["LSGS", "DJL", "SOMDA", "VATRI", "BILGO", "XORBI",
                        "ABB", "ELDAX", "WAFFU", "GWC", "EGTF"],
            date: Self.fixtureFplDate,
            timeUtc: "08:00",
            altitudeFt: 11000,
            durationHours: 3,
            flightRules: "Z",
            aircraftType: "S22T",
            rawRoute: "SAPRE1D SAPRE/N0189F180 IFR L615 DJL A6 SOMDA T11 VATRI B3 BILGO H20 XORBI H40 ABB N20 ELDAX M8 WAFFU Y8 GWC",
            error: nil
        )
    }

    /// Far-future so the parsed flight lands in the list's "Future" group and
    /// clears the server's past-departure guard, like every other fixture flight.
    private static let fixtureFplDate: String = {
        let d = Calendar(identifier: .gregorian).date(byAdding: .day, value: 30, to: Date()) ?? Date()
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd"
        f.timeZone = TimeZone(identifier: "UTC")
        return f.string(from: d)
    }()
    /// Echo the typed tokens back as a clean interpretation. The create/edit flow
    /// now interprets the route on the server *at submit time* before it will
    /// create (`AddFlightViewModel.interpretRouteForSubmit`), so a fixture that
    /// throws here strands the add-flight journey on the form. Fixtures have no
    /// server to resolve Field-15 syntax, and the journey types plain ICAO idents,
    /// so a verbatim echo (nothing skipped / off-route → `isClean`) resolves to
    /// `.ready` and lets `performCreate` proceed.
    func interpretRoute(rawRoute: String) async throws -> InterpretRouteResponse {
        let tokens = rawRoute
            .split(whereSeparator: { $0 == " " || $0 == "\n" })
            .map { $0.uppercased() }
        let waypoints = tokens.map {
            RouteWaypointInfo(icao: $0, name: $0, lat: 0, lon: 0, timezone: Self.fixtureTimeZone(for: $0))
        }
        return InterpretRouteResponse(
            originalTokens: tokens,
            interpreted: tokens,
            skipped: [],
            offRoute: [],
            waypoints: waypoints
        )
    }
    /// Plausible IANA zone for a fixture waypoint, by ICAO prefix. The real
    /// resolver returns the airport's own zone; a flat "UTC" would leave the
    /// departure timezone picker with a single option and so make the
    /// local-day-vs-UTC-day distinction (#552) untestable in a journey.
    private static func fixtureTimeZone(for icao: String) -> String {
        switch icao.prefix(2) {
        case "LF": return "Europe/Paris"
        case "EG": return "Europe/London"
        case "ED": return "Europe/Berlin"
        default: return "UTC"
        }
    }

    func flightByShareCode(_ code: String) async throws -> FlightResponse { throw FixtureError.notProvided("flightByShareCode") }
    func subscribeFlight(id: String) async throws { throw FixtureError.notProvided("subscribeFlight") }
    func unsubscribeFlight(id: String) async throws { throw FixtureError.notProvided("unsubscribeFlight") }
    func routeDistance(waypoints: [String]) async throws -> RouteDistanceResponse { throw FixtureError.notProvided("routeDistance") }
    func durationEstimate(_ request: DurationEstimateRequest) async throws -> DurationEstimateResponse { throw FixtureError.notProvided("durationEstimate") }
    func aircraftPresets(icaoType: String, cruiseSpeedKt: Int?) async throws -> AircraftPresetsResponse { FixtureBriefingData.aircraftPresets }
    func autorouterRoutes(limit: Int) async throws -> [AutorouterRoute] { [] }
    func autorouterLinkURL(scheme: String) async throws -> URL { throw FixtureError.notProvided("autorouterLinkURL") }
    func completeAutorouterLink(code: String) async throws { throw FixtureError.notProvided("completeAutorouterLink") }
    func unlinkAutorouter() async throws { throw FixtureError.notProvided("unlinkAutorouter") }
    func recalculateAdvisories(flightId: String, timestamp: String, cruiseAltitudeFt: Int?) async throws { throw FixtureError.notProvided("recalculateAdvisories") }
    func timeOptions(flightId: String, timestamp: String) async throws -> TimeOptionsResponse { throw FixtureError.notProvided("timeOptions") }
    func confirmTimeOption(flightId: String, timestamp: String, departureTime: String) async throws { throw FixtureError.notProvided("confirmTimeOption") }
    func rescanTimeOptions(flightId: String, timestamp: String) async throws { throw FixtureError.notProvided("rescanTimeOptions") }
    func skewtImage(flightId: String, timestamp: String, icao: String, model: String) async throws -> Data { throw FixtureError.notProvided("skewtImage") }
    func grametImage(flightId: String, timestamp: String) async throws -> Data { throw FixtureError.notProvided("grametImage") }
    func soundingProfile(flightId: String, timestamp: String, pointIndex: Int, model: String) async throws -> SoundingProfileResponse {
        guard let profile = showcase(flightId)?.soundingProfiles[pointIndex] else { throw FixtureError.notProvided("soundingProfile") }
        return profile
    }
    func refreshStatus(flightId: String) async throws -> RefreshStatusResponse { throw FixtureError.notProvided("refreshStatus") }
    func activeRefreshes() async throws -> [ActiveRefreshResponse] { [] }
}

// MARK: - Trips (#607)

/// Serves the single canned trip so the trip journeys run with no backend.
/// Mutations a journey doesn't drive throw `notProvided` rather than pretending
/// to succeed — the same rule the flight fixtures follow.
extension FixtureBriefingRepository: TripRepository {
    func trips() async throws -> [TripResponse] {
        // Gone once its legs are deleted, mirroring `prune_empty_trips`.
        let liveLegs = allFlights.filter { $0.trip?.id == FixtureTripData.tripId }
        return liveLegs.isEmpty ? [] : [FixtureTripData.trip]
    }

    func trip(id: String) async throws -> TripResponse {
        guard id == FixtureTripData.tripId else { throw APIError.notFound }
        return FixtureTripData.trip
    }

    func createTrip(flightIds: [String], name: String?) async throws -> TripResponse {
        throw FixtureError.notProvided("createTrip")
    }

    func addTripLegs(tripId: String, flightIds: [String]) async throws -> TripResponse {
        throw FixtureError.notProvided("addTripLegs")
    }

    func removeTripLeg(tripId: String, flightId: String) async throws {
        throw FixtureError.notProvided("removeTripLeg")
    }

    func updateTrip(tripId: String, request: UpdateTripRequest) async throws -> TripResponse {
        throw FixtureError.notProvided("updateTrip")
    }

    func deleteTrip(tripId: String) async throws {
        throw FixtureError.notProvided("deleteTrip")
    }

    func refreshTrip(tripId: String) async throws -> TripRefreshStatus {
        throw FixtureError.notProvided("refreshTrip")
    }

    func tripRefreshStatus(tripId: String) async throws -> TripRefreshStatus {
        // Idle rather than `notProvided`: the trip screen polls this on open, and
        // throwing would surface an error banner in every trip journey.
        TripRefreshStatus(tripId: tripId)
    }

    func tripByShareCode(_ code: String) async throws -> TripResponse {
        throw FixtureError.notProvided("tripByShareCode")
    }

    func subscribeTrip(tripId: String) async throws -> TripSubscribeResponse {
        throw FixtureError.notProvided("subscribeTrip")
    }

    func unsubscribeTrip(tripId: String) async throws -> TripSubscribeResponse {
        throw FixtureError.notProvided("unsubscribeTrip")
    }

    func tripAiSummary(tripId: String) async throws -> TripAiSummaryResponse {
        // The canned trip is never stale, so the screen renders `ai_summary` from
        // the GET and should not reach this. Answer anyway, with the same text.
        TripAiSummaryResponse(
            tripId: tripId,
            text: FixtureTripData.trip.aiSummary,
            generatedAt: FixtureTripData.trip.aiSummaryAt
        )
    }
}
#endif
