//
//  TestSupport.swift
//  flyfun-weatherTests
//
//  Shared test doubles + fixture factories (#314).
//
//  `MockBriefingRepository` conforms to the full `BriefingRepository` protocol
//  but only the handful of calls a given ViewModel actually makes are stubbable;
//  everything else throws `notStubbed` so an unexpected call fails loudly rather
//  than returning silent garbage. ViewModels inject `any BriefingRepository`, so
//  this is the seam that lets the whole logic layer be tested with no network.
//

import Foundation
@testable import flyfun_weather

enum MockError: Error, CustomStringConvertible {
    case notStubbed(String)
    case injected(String)
    var description: String {
        switch self {
        case .notStubbed(let m): "MockBriefingRepository.\(m) was called but not stubbed"
        case .injected(let m): "injected failure: \(m)"
        }
    }
}

/// In-memory `BriefingRepository`. Configure the few results a test needs; the
/// rest throw `notStubbed`.
///
/// `@unchecked Sendable` is sound here because each test drives a single
/// instance sequentially — configure the result, then `await` one ViewModel
/// call, then read the counter; the `await` establishes the ordering. It stays a
/// `class` (not an `actor`) so tests keep the synchronous `repo.x = …` /
/// `repo.callCount` configuration API.
final class MockBriefingRepository: BriefingRepository, @unchecked Sendable {
    // Configurable results (set per-test).
    var flightsResult: Result<[FlightResponse], Error> = .success([])
    var aircraftResult: Result<[AircraftResponse], Error> = .success([])
    var createFlightResult: Result<FlightResponse, Error> = .failure(MockError.notStubbed("createFlight"))
    var updateFlightResult: Result<UpdateFlightResponse, Error> = .failure(MockError.notStubbed("updateFlight"))
    var moveFlightResult: Result<FlightResponse, Error> = .failure(MockError.notStubbed("moveFlight"))
    /// Queued outcomes for successive `triggerRefresh` calls; empty (the default)
    /// means every call succeeds.
    var triggerRefreshResults: [Result<Void, Error>] = []
    /// Pack history for the edited flight — the Move confirm's "discards N
    /// briefings" count reads this. Empty by default (the no-packs copy).
    var packsResult: Result<[PackMetaResponse], Error> = .success([])
    /// Delete succeeds by default (the common case under test is the happy path);
    /// set a `.failure` to drive the surfaced-error branch.
    var deleteFlightResult: Result<Void, Error> = .success(())
    /// Bulk delete: by default every requested id comes back confirmed-deleted.
    /// Set a closure to model a partial result (`not_found`) or a server failure.
    var bulkDeleteHandler: (@Sendable ([String]) throws -> BulkDeleteResponse)?
    var interpretRouteResult: Result<InterpretRouteResponse, Error> = .failure(MockError.notStubbed("interpretRoute"))
    /// Unstubbed by default, so the forecast map VM falls back to its D+0…D+3 grid.
    var forecastDaysResult: Result<ForecastDaysResponse, Error> = .failure(MockError.notStubbed("forecastDays"))
    /// Queued outcomes for successive `postLivePosition` calls (#761); empty
    /// means the call is not stubbed. Every request is recorded.
    var postLivePositionResults: [Result<LivePositionResult, Error>] = []
    private(set) var postedLivePositions: [LivePositionRequest] = []
    /// Debrief section (#1024): the report served, and every save recorded.
    var debriefReportResult: Result<DebriefReport, Error> = .failure(MockError.notStubbed("debriefReport"))
    private(set) var savedDebriefAnswers: [DebriefAnswersRequest] = []
    private(set) var upsertedDebriefs: [DebriefRequest] = []

    // --- Trips (#607). Stored here because a Swift extension can't declare
    // stored properties; the conformance itself is in the extension below.
    var tripsResult: Result<[TripResponse], Error> = .success([])
    var tripResult: Result<TripResponse, Error> = .failure(MockError.notStubbed("trip"))
    var createTripResult: Result<TripResponse, Error> = .failure(MockError.notStubbed("createTrip"))
    var addTripLegsResult: Result<TripResponse, Error> = .failure(MockError.notStubbed("addTripLegs"))
    var removeTripLegResult: Result<Void, Error> = .success(())
    var updateTripResult: Result<TripResponse, Error> = .failure(MockError.notStubbed("updateTrip"))
    var deleteTripResult: Result<Void, Error> = .success(())
    var refreshTripResult: Result<TripRefreshStatus, Error> = .failure(MockError.notStubbed("refreshTrip"))
    var tripAiSummaryResult: Result<TripAiSummaryResponse, Error> = .failure(MockError.notStubbed("tripAiSummary"))
    var tripByShareCodeResult: Result<TripResponse, Error> = .failure(MockError.notStubbed("tripByShareCode"))
    var subscribeTripResult: Result<TripSubscribeResponse, Error> = .failure(MockError.notStubbed("subscribeTrip"))
    var unsubscribeTripResult: Result<TripSubscribeResponse, Error> = .failure(MockError.notStubbed("unsubscribeTrip"))
    /// Successive `tripRefreshStatus` polls. The final element is returned
    /// repeatedly once the script runs out, so a poll loop settles instead of
    /// throwing when it outruns the test's expectations.
    var tripRefreshStatusQueue: [TripRefreshStatus] = []

    private(set) var tripsCallCount = 0
    private(set) var tripRefreshStatusCallCount = 0
    private(set) var tripAiSummaryCallCount = 0
    private(set) var refreshedTripIds: [String] = []
    private(set) var subscribedTripIds: [String] = []
    private(set) var activeRefreshesCallCount = 0
    /// Legs the server reports as queued/refreshing. Empty by default, matching
    /// the old unconditional `[]`.
    var activeRefreshesResult: [ActiveRefreshResponse] = []
    private(set) var unsubscribedTripIds: [String] = []
    private(set) var deletedTripIds: [String] = []
    private(set) var removedLegs: [(tripId: String, flightId: String)] = []
    private(set) var addedLegs: [(tripId: String, flightIds: [String])] = []
    private(set) var createdTrips: [(flightIds: [String], name: String?)] = []
    private(set) var lastTripUpdate: (tripId: String, request: UpdateTripRequest)?

    /// Optional per-call overrides for the pack-data path (BriefingViewModel
    /// tests). Reassign between `await`s to vary behaviour across sequential loads
    /// — e.g. succeed on the first load, then throw on a quiet reload. Default:
    /// the `notStubbed` throw below.
    var latestPackHandler: (@Sendable () throws -> PackMetaResponse)?
    var advisoriesHandler: (@Sendable () throws -> AdvisoriesResponse)?
    var snapshotHandler: (@Sendable () throws -> SnapshotResponse)?
    /// Live observation layer (#637). nil → `notStubbed` throw (the view model
    /// swallows it, so suites that don't care need not stub it).
    var liveLayerHandler: (@Sendable () throws -> LiveLayerResponse)?
    /// Surface chart bytes (#799). nil → `notStubbed` throw.
    var chartImageHandler: (@Sendable (PackChart) throws -> Data)?
    /// One per `chartImage` call — proves the shared chart cache short-circuits.
    private(set) var chartImageCallCount = 0
    /// One per `liveLayer` call — lets a test prove a sync did (or didn't)
    /// fetch the live layer.
    private(set) var liveLayerCallCount = 0

    // Call counters + captured args for behaviour assertions.
    private(set) var flightsCallCount = 0
    private(set) var interpretRouteCallCount = 0
    /// One per `updateFlight` call — the post-move residual PATCH retries, so a
    /// test needs to see how many attempts a given failure bought.
    private(set) var updateFlightCallCount = 0
    /// One per `packs` call, so the pack-count load can be shown to de-duplicate
    /// across the editor's `.task` and the Save-time await.
    private(set) var packsCallCount = 0
    private(set) var lastUpdateRequest: UpdateFlightRequest?
    private(set) var lastMoveRequest: MoveFlightRequest?
    private(set) var lastMovedFlightId: String?
    private(set) var triggeredRefreshIds: [String] = []
    private(set) var deletedFlightIds: [String] = []
    /// One entry per `bulkDeleteFlights` call. NOT chunk boundaries: this mock
    /// stands in for the *online* layer, which is where chunking happens
    /// (`OnlineBriefingRepository`), so it only ever sees the full id list handed
    /// down by `CachingBriefingRepository`. Chunking is asserted against
    /// `BulkDeleteResponse.sendChunked` directly.
    private(set) var bulkDeleteRequests: [[String]] = []
    private(set) var lastCreateRequest: CreateFlightRequest?
    private(set) var lastInterpretRawRoute: String?

    /// Optional hook awaited *inside* `flights()` before it returns — lets a test
    /// gate the network so it can observe intermediate ViewModel state (e.g. the
    /// cache-seeded list painted before a slow fetch resolves, #359).
    var beforeFlightsReturn: (@Sendable () async -> Void)?

    func flights() async throws -> [FlightResponse] {
        flightsCallCount += 1
        if let hook = beforeFlightsReturn { await hook() }
        return try flightsResult.get()
    }

    /// `X-Past-Total` the capped list reports; the limits it was asked for.
    var pastTotalResult: Int?
    private(set) var flightListPastLimits: [Int] = []

    func flightList(pastLimit: Int) async throws -> FlightListPage {
        flightListPastLimits.append(pastLimit)
        return FlightListPage(flights: try await flights(), pastTotal: pastTotalResult)
    }
    func flight(id: String) async throws -> FlightResponse {
        guard let match = try flightsResult.get().first(where: { $0.id == id }) else {
            throw APIError.notFound
        }
        return match
    }
    func createFlight(_ request: CreateFlightRequest) async throws -> FlightResponse {
        lastCreateRequest = request
        return try createFlightResult.get()
    }
    func updateFlight(flightId: String, request: UpdateFlightRequest) async throws -> UpdateFlightResponse {
        updateFlightCallCount += 1
        lastUpdateRequest = request
        return try updateFlightResult.get()
    }
    func moveFlight(flightId: String, request: MoveFlightRequest) async throws -> FlightResponse {
        lastMovedFlightId = flightId
        lastMoveRequest = request
        return try moveFlightResult.get()
    }
    /// Awaited *inside* `triggerRefresh` before it returns — lets a test hold the
    /// queued refresh suspended and prove `saveEditedFlight` already returned.
    var beforeTriggerRefreshReturn: (@Sendable () async -> Void)?

    func triggerRefresh(flightId: String) async throws {
        triggeredRefreshIds.append(flightId)
        if let hook = beforeTriggerRefreshReturn { await hook() }
        // Results are consumed in order so a test can drive the 409-then-succeed
        // retry; once exhausted, every further call succeeds.
        if !triggerRefreshResults.isEmpty {
            try triggerRefreshResults.removeFirst().get()
        }
    }
    func deleteFlight(id: String) async throws {
        deletedFlightIds.append(id)
        try deleteFlightResult.get()
    }
    func bulkDeleteFlights(ids: [String]) async throws -> BulkDeleteResponse {
        bulkDeleteRequests.append(ids)
        if let handler = bulkDeleteHandler { return try handler(ids) }
        return BulkDeleteResponse(deleted: ids, notFound: [])
    }
    /// Runs inside `aircraft()` before it returns, to act mid-request.
    var aircraftHook: (() async -> Void)?
    private(set) var aircraftCallCount = 0
    func aircraft() async throws -> [AircraftResponse] {
        aircraftCallCount += 1
        // Read the result before the hook, as a real response would predate it.
        let result = aircraftResult
        if let aircraftHook { await aircraftHook() }
        return try result.get()
    }
    func profiles() async throws -> [ProfileResponse] { [] }
    func usageSummary() async throws -> UsageSummaryResponse {
        try JSONDecoder.weatherBrief.decode(UsageSummaryResponse.self, from: Data("{}".utf8))
    }
    func interpretRoute(rawRoute: String) async throws -> InterpretRouteResponse {
        interpretRouteCallCount += 1
        lastInterpretRawRoute = rawRoute
        return try interpretRouteResult.get()
    }
    var routeDistanceResult: Result<RouteDistanceResponse, Error> = .failure(MockError.notStubbed("routeDistance"))
    private(set) var routeDistanceCallCount = 0
    func routeDistance(waypoints: [String]) async throws -> RouteDistanceResponse {
        routeDistanceCallCount += 1
        return try routeDistanceResult.get()
    }
    var durationEstimateResult: Result<DurationEstimateResponse, Error> = .failure(MockError.notStubbed("durationEstimate"))
    private(set) var lastDurationEstimateRequest: DurationEstimateRequest?
    /// Runs while the estimate is out, to act during the call.
    var durationEstimateHook: (@MainActor () -> Void)?
    func durationEstimate(_ request: DurationEstimateRequest) async throws -> DurationEstimateResponse {
        lastDurationEstimateRequest = request
        if let durationEstimateHook { await durationEstimateHook() }
        return try durationEstimateResult.get()
    }
    var aircraftPresetsResult: Result<AircraftPresetsResponse, Error> = .failure(MockError.notStubbed("aircraftPresets"))
    private(set) var lastAircraftPresetsQuery: (icaoType: String, cruiseSpeedKt: Int?)?
    func aircraftPresets(icaoType: String, cruiseSpeedKt: Int?) async throws -> AircraftPresetsResponse {
        lastAircraftPresetsQuery = (icaoType, cruiseSpeedKt)
        return try aircraftPresetsResult.get()
    }
    var autorouterRoutesResults: [Result<[AutorouterRoute], Error>] = []
    private(set) var autorouterRoutesCallCount = 0
    /// Pops the next stubbed result per call; `[]` once they run out.
    func autorouterRoutes(limit: Int) async throws -> [AutorouterRoute] {
        autorouterRoutesCallCount += 1
        guard !autorouterRoutesResults.isEmpty else { return [] }
        return try autorouterRoutesResults.removeFirst().get()
    }
    var autorouterLinkURLResult: Result<URL, Error> = .failure(MockError.notStubbed("autorouterLinkURL"))
    func autorouterLinkURL(scheme: String) async throws -> URL { try autorouterLinkURLResult.get() }
    private(set) var completedAutorouterLinkCodes: [String] = []
    var completeAutorouterLinkError: Error?
    func completeAutorouterLink(code: String) async throws {
        if let completeAutorouterLinkError { throw completeAutorouterLinkError }
        completedAutorouterLinkCodes.append(code)
    }
    func unlinkAutorouter() async throws {}
    func searchAircraftTypes(_ query: String) async throws -> [AircraftTypeResponse] { throw MockError.notStubbed("searchAircraftTypes") }
    var createAircraftResult: Result<AircraftResponse, Error> = .failure(MockError.notStubbed("createAircraft"))
    private(set) var lastCreateAircraftRequest: CreateAircraftRequest?
    func createAircraft(_ request: CreateAircraftRequest) async throws -> AircraftResponse {
        lastCreateAircraftRequest = request
        return try createAircraftResult.get()
    }
    var updateAircraftResult: Result<AircraftResponse, Error> = .failure(MockError.notStubbed("updateAircraft"))
    private(set) var lastUpdateAircraftId: Int?
    private(set) var lastUpdateAircraftRequest: UpdateAircraftRequest?
    func updateAircraft(id: Int, request: UpdateAircraftRequest) async throws -> AircraftResponse {
        lastUpdateAircraftId = id
        lastUpdateAircraftRequest = request
        return try updateAircraftResult.get()
    }
    /// Thrown by `deleteAircraft` when set (e.g. the last-aircraft 409).
    var deleteAircraftError: Error?
    private(set) var deletedAircraftIds: [Int] = []
    func deleteAircraft(id: Int) async throws {
        if let deleteAircraftError { throw deleteAircraftError }
        deletedAircraftIds.append(id)
    }
    func parseFpl(_ text: String) async throws -> ParseFplResponse { throw MockError.notStubbed("parseFpl") }
    /// Awaited *inside* `packs` before it returns — lets a test hold the pack
    /// count suspended and observe the copy the editor shows meanwhile.
    var beforePacksReturn: (@Sendable () async -> Void)?

    func packs(flightId: String) async throws -> [PackMetaResponse] {
        packsCallCount += 1
        if let hook = beforePacksReturn { await hook() }
        return try packsResult.get()
    }
    func flightByShareCode(_ code: String) async throws -> FlightResponse { throw MockError.notStubbed("flightByShareCode") }
    func subscribeFlight(id: String) async throws { throw MockError.notStubbed("subscribeFlight") }
    func unsubscribeFlight(id: String) async throws { throw MockError.notStubbed("unsubscribeFlight") }
    func latestPack(flightId: String) async throws -> PackMetaResponse {
        if let h = latestPackHandler { return try h() }
        throw MockError.notStubbed("latestPack")
    }
    func liveLayer(flightId: String) async throws -> LiveLayerResponse {
        liveLayerCallCount += 1
        if let h = liveLayerHandler { return try h() }
        throw MockError.notStubbed("liveLayer")
    }
    func airportWeather(icao: String, day: Int, hour: Int) async throws -> AirportWeatherResponse { throw MockError.notStubbed("airportWeather") }
    func forecastMap(day: Int, hour: Int) async throws -> ForecastMapResponse { throw MockError.notStubbed("forecastMap") }
    func forecastDays() async throws -> ForecastDaysResponse { try forecastDaysResult.get() }
    /// Airport Days view (#1158): every request is recorded.
    var airportDaysResult: Result<AirportDaysResponse, Error> = .failure(MockError.notStubbed("airportDays"))
    private(set) var airportDaysRequests: [String] = []
    func airportDays(icao: String) async throws -> AirportDaysResponse {
        airportDaysRequests.append(icao)
        return try airportDaysResult.get()
    }
    /// 3D Synoptic (#1096): one manifest per model (a missing model throws) and the bytes every
    /// step answers with; every manifest and step request is recorded.
    var atmos3dManifests: [String: Atmos3DManifest] = [:]
    var atmos3dStepBytes: Data?
    private(set) var atmos3dManifestRequests: [String] = []
    private(set) var atmos3dStepRequests: [(model: String, initTime: String, hour: Int)] = []
    func atmos3dManifest(model: String) async throws -> Atmos3DManifest {
        atmos3dManifestRequests.append(model)
        guard let m = atmos3dManifests[model] else { throw MockError.notStubbed("atmos3dManifest(\(model))") }
        return m
    }
    func atmos3dStep(model: String, initTime: String, hour: Int) async throws -> Data {
        atmos3dStepRequests.append((model, initTime, hour))
        guard let d = atmos3dStepBytes else { throw MockError.notStubbed("atmos3dStep") }
        return d
    }
    func atmos3dBasemap() async throws -> Data { throw MockError.notStubbed("atmos3dBasemap") }
    func frequentAirports() async throws -> FrequentAirportsResponse { throw MockError.notStubbed("frequentAirports") }
    /// Stub for the past-flights finder; records every query sent.
    var pastArchiveHandler: (@Sendable ([URLQueryItem]) throws -> PastArchiveResponse)?
    func pastArchive(_ query: [URLQueryItem]) async throws -> PastArchiveResponse {
        guard let handler = pastArchiveHandler else { throw MockError.notStubbed("pastArchive") }
        return try handler(query)
    }
    /// Stub for the historical map VM tests; records every (at, lead) requested.
    var historicalMapHandler: (@Sendable (Date, Int) throws -> HistoricalMapResponse)?
    var historicalRangeHandler: (@Sendable () throws -> HistoricalRangeResponse)?
    private(set) var historicalMapRequests: [(at: Date, lead: Int)] = []
    func historicalMap(at: Date, lead: Int) async throws -> HistoricalMapResponse {
        historicalMapRequests.append((at, lead))
        if let h = historicalMapHandler { return try h(at, lead) }
        throw MockError.notStubbed("historicalMap")
    }
    func historicalRange() async throws -> HistoricalRangeResponse {
        if let h = historicalRangeHandler { return try h() }
        throw MockError.notStubbed("historicalRange")
    }
    /// Stub for the route map's observed imagery model; records each source asked for.
    var nowMapHandler: (@Sendable () throws -> HistoricalMapResponse)?
    private(set) var nowMapCallCount = 0
    func nowMap() async throws -> HistoricalMapResponse {
        nowMapCallCount += 1
        if let h = nowMapHandler { return try h() }
        throw MockError.notStubbed("nowMap")
    }

    var nowAirportCardHandler: (@Sendable (String) throws -> AirportObservation?)?
    private(set) var nowAirportCardRequests: [String] = []
    func nowAirportCard(icao: String) async throws -> AirportObservation? {
        nowAirportCardRequests.append(icao)
        if let h = nowAirportCardHandler { return try h(icao) }
        throw MockError.notStubbed("nowAirportCard")
    }

    var observedFramesHandler: (@Sendable (String) throws -> ObservedFramesResponse)?
    private(set) var observedFramesRequests: [String] = []
    func observedFrames(source: String) async throws -> ObservedFramesResponse {
        observedFramesRequests.append(source)
        if let h = observedFramesHandler { return try h(source) }
        throw MockError.notStubbed("observedFrames")
    }
    func observedImageryStatus() async throws -> ObservedImageryStatusResponse { throw MockError.notStubbed("observedImageryStatus") }
    func observedTile(path: String) async throws -> Data { throw MockError.notStubbed("observedTile") }

    var observedCellFramesHandler: (@Sendable () throws -> CellFramesResponse)?
    private(set) var observedCellFramesCallCount = 0
    func observedCellFrames() async throws -> CellFramesResponse {
        observedCellFramesCallCount += 1
        if let h = observedCellFramesHandler { return try h() }
        throw MockError.notStubbed("observedCellFrames")
    }

    var observedCellDisplayHandler: (@Sendable (String) throws -> CellDisplay)?
    private(set) var observedCellDisplayRequests: [String] = []
    func observedCellDisplay(path: String) async throws -> CellDisplay {
        observedCellDisplayRequests.append(path)
        if let h = observedCellDisplayHandler { return try h(path) }
        throw MockError.notStubbed("observedCellDisplay")
    }

    var observedFlashesHandler: (@Sendable (String) throws -> ObservedFlashesResponse)?
    private(set) var observedFlashesRequests: [String] = []
    func observedFlashes(path: String) async throws -> ObservedFlashesResponse {
        observedFlashesRequests.append(path)
        if let h = observedFlashesHandler { return try h(path) }
        throw MockError.notStubbed("observedFlashes")
    }
    func advisories(flightId: String, timestamp: String) async throws -> AdvisoriesResponse {
        if let h = advisoriesHandler { return try h() }
        throw MockError.notStubbed("advisories")
    }
    func advisoryDetail(flightId: String, timestamp: String, advisoryId: String) async throws -> AdvisoryDetailResponse { throw MockError.notStubbed("advisoryDetail") }
    func recalculateAdvisories(flightId: String, timestamp: String, cruiseAltitudeFt: Int?) async throws { throw MockError.notStubbed("recalculateAdvisories") }
    func timeOptions(flightId: String, timestamp: String) async throws -> TimeOptionsResponse { throw MockError.notStubbed("timeOptions") }
    func confirmTimeOption(flightId: String, timestamp: String, departureTime: String) async throws { throw MockError.notStubbed("confirmTimeOption") }
    func rescanTimeOptions(flightId: String, timestamp: String) async throws { throw MockError.notStubbed("rescanTimeOptions") }
    func digest(flightId: String, timestamp: String) async throws -> DigestResponse { throw MockError.notStubbed("digest") }
    func snapshot(flightId: String, timestamp: String) async throws -> SnapshotResponse {
        if let h = snapshotHandler { return try h() }
        throw MockError.notStubbed("snapshot")
    }
    func routeAnalyses(flightId: String, timestamp: String) async throws -> RouteAnalysesResponse { throw MockError.notStubbed("routeAnalyses") }
    func elevation(flightId: String, timestamp: String) async throws -> ElevationResponse { throw MockError.notStubbed("elevation") }
    func routeFronts(flightId: String, timestamp: String) async throws -> RouteFrontsResponse { throw MockError.notStubbed("routeFronts") }
    func skewtImage(flightId: String, timestamp: String, icao: String, model: String) async throws -> Data { throw MockError.notStubbed("skewtImage") }
    func grametImage(flightId: String, timestamp: String) async throws -> Data { throw MockError.notStubbed("grametImage") }
    func chartImage(_ chart: PackChart) async throws -> Data {
        chartImageCallCount += 1
        guard let chartImageHandler else { throw MockError.notStubbed("chartImage") }
        return try chartImageHandler(chart)
    }
    func soundingProfile(flightId: String, timestamp: String, pointIndex: Int, model: String) async throws -> SoundingProfileResponse { throw MockError.notStubbed("soundingProfile") }
    func refreshStream(flightId: String, source: RefreshSource) async -> AsyncThrowingStream<RefreshEvent, Error> {
        AsyncThrowingStream { $0.finish() }
    }
    func refreshStatus(flightId: String) async throws -> RefreshStatusResponse { throw MockError.notStubbed("refreshStatus") }
    func activeRefreshes() async throws -> [ActiveRefreshResponse] {
        activeRefreshesCallCount += 1
        return activeRefreshesResult
    }
    func fetchDebrief(flightId: String) async throws -> DebriefResponse { throw MockError.notStubbed("fetchDebrief") }
    func upsertDebrief(flightId: String, request: DebriefRequest) async throws -> DebriefResponse {
        upsertedDebriefs.append(request)
        return DebriefResponse(flightId: flightId, decision: request.decision, reasons: request.reasons,
                               outcomes: request.outcomes, note: request.note, form: request.form,
                               createdAt: "2026-11-20T12:00:00Z", updatedAt: "2026-11-20T12:00:00Z")
    }
    func debriefReport(flightId: String) async throws -> DebriefReport { try debriefReportResult.get() }
    func saveDebriefAnswers(flightId: String, request: DebriefAnswersRequest) async throws -> DebriefReport {
        savedDebriefAnswers.append(request)
        return try debriefReportResult.get()
    }
    func deleteDebrief(flightId: String) async throws { throw MockError.notStubbed("deleteDebrief") }
    func submitDigestFeedback(_ request: DigestFeedbackRequest) async throws { throw MockError.notStubbed("submitDigestFeedback") }
    func submitHighlightFeedback(_ request: HighlightFeedbackRequest) async throws { throw MockError.notStubbed("submitHighlightFeedback") }
    func submitGeneralFeedback(_ request: GeneralFeedbackRequest) async throws { throw MockError.notStubbed("submitGeneralFeedback") }
    func postLivePosition(flightId: String, request: LivePositionRequest) async throws -> LivePositionResult {
        postedLivePositions.append(request)
        guard !postLivePositionResults.isEmpty else { throw MockError.notStubbed("postLivePosition") }
        return try postLivePositionResults.removeFirst().get()
    }
}

// MARK: - Fixture factories

func makeFlight(
    id: String = "flt-1",
    aircraftId: Int? = nil,
    waypoints: [String] = ["LFMD", "LFML"],
    departureTime: String = "2026-06-24T12:00:00Z",
    cruiseAltitudeFt: Int = 8000,
    flightDurationHours: Double = 2.0,
    private: Bool = false,
    role: FlightRole? = nil,
    shareCode: String? = nil,
    ownerDisplayName: String? = nil,
    isSubscribed: Bool? = nil,
    flexibility: FlexibilityMode? = nil,
    altDepartureTime: String? = nil,
    rawRoute: String? = nil,
    latestBriefing: BriefingStatusInfo? = nil
) -> FlightResponse {
    FlightResponse(
        id: id,
        userId: "user-1",
        profileId: nil,
        aircraftId: aircraftId,
        aircraft: nil,
        routeName: waypoints.joined(separator: " "),
        waypoints: waypoints,
        departureTime: departureTime,
        targetDate: "2026-06-24",
        targetTimeUtc: 1200,
        cruiseAltitudeFt: cruiseAltitudeFt,
        flightCeilingFt: 13000,
        flightDurationHours: flightDurationHours,
        private: `private`,
        autoRefresh: false,
        autoRefreshHour: nil,
        createdAt: "2026-06-20T09:00:00Z",
        latestBriefing: latestBriefing,
        coverage: nil,
        role: role,
        flexibility: flexibility,
        altDepartureTime: altDepartureTime,
        shareCode: shareCode,
        ownerDisplayName: ownerDisplayName,
        rawRoute: rawRoute,
        isSubscribed: isSubscribed
    )
}

/// Build a saved-aircraft fixture for the flight form's picker (#777).
func makeAircraft(
    id: Int = 1,
    icaoType: String = "C172",
    typeName: String = "Cessna 172",
    tailNumber: String? = nil,
    nickname: String? = nil,
    cruiseSpeedKt: Int? = 110,
    ceilingFt: Int? = 14000,
    isDefault: Bool = false,
    isPlaceholder: Bool = false
) -> AircraftResponse {
    AircraftResponse(
        id: id,
        icaoType: icaoType,
        typeName: typeName,
        tailNumber: tailNumber,
        nickname: nickname,
        isIfr: false,
        isFiki: false,
        cruiseSpeedKt: cruiseSpeedKt,
        ceilingFt: ceilingFt,
        isDefault: isDefault,
        createdAt: "2026-06-20T09:00:00Z",
        isPlaceholder: isPlaceholder
    )
}

/// Build a `BriefingStatusInfo` fixture — the latest-pack summary inlined into a
/// flight-list row. Centralizes construction so adding wire fields (e.g.
/// `fetchTimestamp`) touches one call site, not every test.
func makeBriefingStatus(
    assessment: String? = nil,
    assessmentReason: String? = nil,
    outlook: String? = nil,
    outlookReason: String? = nil,
    hasAdvisories: Bool? = nil,
    advisorySummary: AdvisorySummary? = nil,
    fetchTimestamp: String? = nil,
    unseen: Bool? = nil
) -> BriefingStatusInfo {
    BriefingStatusInfo(
        assessment: assessment,
        assessmentReason: assessmentReason,
        outlook: outlook,
        outlookReason: outlookReason,
        hasAdvisories: hasAdvisories,
        advisorySummary: advisorySummary,
        fetchTimestamp: fetchTimestamp,
        unseen: unseen
    )
}

/// Build a minimal `PackMetaResponse` fixture. Decoded from JSON rather than
/// constructed, because the type has no memberwise init in scope and this keeps
/// it honest about the wire shape (snake_case keys, optionals absent).
func makePackMeta(
    flightId: String = "flt-1",
    fetchTimestamp: String = "2026-06-24T09:00:00Z",
    daysOut: Int = 3,
    liveUpdatedAt: String? = nil
) throws -> PackMetaResponse {
    let liveJSON = liveUpdatedAt.map { "\"\($0)\"" } ?? "null"
    let json = """
    {
      "flight_id": "\(flightId)",
      "fetch_timestamp": "\(fetchTimestamp)",
      "days_out": \(daysOut),
      "live_updated_at": \(liveJSON),
      "is_historical": false,
      "has_gramet": true, "has_skewt": true, "has_digest": true, "has_advisories": true,
      "model_init_times": {}, "grib_init_times": {}, "models_skipped_region": []
    }
    """
    return try JSONDecoder.weatherBrief.decode(PackMetaResponse.self, from: Data(json.utf8))
}

/// Build an `UpdateFlightResponse` fixture (Decodable-only, so assembled via
/// JSON) for stubbing `MockBriefingRepository.updateFlightResult`.
func makeUpdateResponse(
    flight: FlightResponse = makeFlight(),
    invalidation: FlightInvalidation = .none
) throws -> UpdateFlightResponse {
    let flightData = try JSONEncoder.weatherBrief.encode(flight)
    var obj = try JSONSerialization.jsonObject(with: flightData) as! [String: Any]
    obj["invalidation"] = invalidation.rawValue
    let data = try JSONSerialization.data(withJSONObject: obj)
    return try JSONDecoder.weatherBrief.decode(UpdateFlightResponse.self, from: data)
}

/// Build an `InterpretRouteResponse` fixture for stubbing
/// `MockBriefingRepository.interpretRouteResult`. Defaults to a clean 2-point
/// route (nothing skipped / off-route); pass `skipped` / `offRoute` to model a
/// route the resolver dropped tokens from.
func makeInterpretResponse(
    interpreted: [String] = ["LFMD", "LFML"],
    skipped: [String] = [],
    offRoute: [String] = [],
    originalTokens: [String]? = nil
) -> InterpretRouteResponse {
    let waypoints = interpreted.enumerated().map { idx, icao in
        RouteWaypointInfo(
            icao: icao,
            name: icao,
            lat: 43.0 + Double(idx),
            lon: 6.0 + Double(idx),
            timezone: "Europe/Paris"
        )
    }
    return InterpretRouteResponse(
        originalTokens: originalTokens ?? (interpreted + skipped + offRoute),
        interpreted: interpreted,
        skipped: skipped,
        offRoute: offRoute,
        waypoints: waypoints
    )
}

/// A one-shot async gate: `wait()` suspends until another task calls `open()`.
/// Lets a test hold a mocked network call suspended while it inspects the
/// ViewModel state that was painted before the call resolved.
actor TestGate {
    private var continuations: [CheckedContinuation<Void, Never>] = []
    private var isOpen = false

    func wait() async {
        if isOpen { return }
        await withCheckedContinuation { continuations.append($0) }
    }

    func open() {
        isOpen = true
        let pending = continuations
        continuations.removeAll()
        for c in pending { c.resume() }
    }
}

/// A unique temp directory for a test, auto-created. Caller removes it.
func makeTempDir() -> URL {
    let dir = FileManager.default.temporaryDirectory
        .appendingPathComponent("wbtests-\(UUID().uuidString)", isDirectory: true)
    // try! on purpose: if the temp dir can't be created, crash here rather than
    // returning a non-existent URL that makes every downstream write fail with a
    // misleading "no such file" error.
    try! FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    return dir
}

// MARK: - Trips (#607)

/// `TripRepository` conformance for the shared mock.
///
/// Kept in its own extension so the trip surface is visible as an addition
/// rather than buried in the ~40-method flight mock. Only `trips()` and
/// `refreshTrip` are stubbable; the rest throw `notStubbed`, so a test that
/// reaches an unexpected trip call fails loudly instead of seeing empty data.
extension MockBriefingRepository: TripRepository {
    func trips() async throws -> [TripResponse] {
        tripsCallCount += 1
        return try tripsResult.get()
    }

    func trip(id: String) async throws -> TripResponse {
        try tripResult.get()
    }

    func createTrip(flightIds: [String], name: String?) async throws -> TripResponse {
        createdTrips.append((flightIds, name))
        return try createTripResult.get()
    }

    func addTripLegs(tripId: String, flightIds: [String]) async throws -> TripResponse {
        addedLegs.append((tripId, flightIds))
        return try addTripLegsResult.get()
    }

    func removeTripLeg(tripId: String, flightId: String) async throws {
        removedLegs.append((tripId, flightId))
        try removeTripLegResult.get()
    }

    func updateTrip(tripId: String, request: UpdateTripRequest) async throws -> TripResponse {
        lastTripUpdate = (tripId, request)
        return try updateTripResult.get()
    }

    func deleteTrip(tripId: String) async throws {
        deletedTripIds.append(tripId)
        try deleteTripResult.get()
    }

    func refreshTrip(tripId: String) async throws -> TripRefreshStatus {
        refreshedTripIds.append(tripId)
        return try refreshTripResult.get()
    }

    func tripByShareCode(_ code: String) async throws -> TripResponse {
        try tripByShareCodeResult.get()
    }

    func subscribeTrip(tripId: String) async throws -> TripSubscribeResponse {
        subscribedTripIds.append(tripId)
        return try subscribeTripResult.get()
    }

    func unsubscribeTrip(tripId: String) async throws -> TripSubscribeResponse {
        unsubscribedTripIds.append(tripId)
        return try unsubscribeTripResult.get()
    }

    func tripRefreshStatus(tripId: String) async throws -> TripRefreshStatus {
        tripRefreshStatusCallCount += 1
        // A queue lets a test walk a chain forwards (leg 1 → leg 2 → done);
        // falling back to the last element means a poll that outruns the script
        // keeps seeing the terminal state rather than throwing.
        if !tripRefreshStatusQueue.isEmpty {
            return tripRefreshStatusQueue.count == 1
                ? tripRefreshStatusQueue[0]
                : tripRefreshStatusQueue.removeFirst()
        }
        return try refreshTripResult.get()
    }

    func tripAiSummary(tripId: String) async throws -> TripAiSummaryResponse {
        tripAiSummaryCallCount += 1
        return try tripAiSummaryResult.get()
    }
}
