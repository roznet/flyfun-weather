import Foundation
import OSLog
#if DEBUG
import FlyFunCommon  // only the DEBUG cache-testing factory below needs it
#endif

/// Download state for a pack.
/// `totalBytes <= 0` means the size is unknown (server didn't send the length header).
enum DownloadState: Equatable {
    case notDownloaded
    case downloading(progress: Double, receivedBytes: Int64, totalBytes: Int64)
    case downloaded
    case error(String)
}

/// Repository that serves cached data when available, falls back to network.
/// Caching is explicit — only packs downloaded via `downloadPack()` are cached.
final class CachingBriefingRepository: BriefingRepository, CacheStatusReporting {
    private let client: APIClient
    // Protocol type (not the concrete `OnlineBriefingRepository`) so the online
    // layer can be faulted with a test double — the seam ServiceTests flagged as
    // a follow-up. Production still injects `OnlineBriefingRepository`.
    // Composed with `TripRepository` (#607) rather than stored twice: the trip
    // pass-throughs need the same object, and every call site already passes an
    // `OnlineBriefingRepository`, which conforms to both.
    private let online: any BriefingRepository & TripRepository
    let cache: BriefingCacheStore

    private static let logger = Logger(subsystem: "aero.flyfun.weather", category: "CachingRepo")

    /// Endpoint suffixes used in API paths and cache keys.
    private static let endpointPaths: [String: String] = [
        "advisories": "advisories",
        "digest": "digest/json",
        "snapshot": "snapshot",
        "route-analyses": "route-analyses",
        "elevation": "elevation",
    ]

    /// Whether the last `flights()` call was served from cache (offline).
    private(set) var isServingCachedFlights = false

    /// Whether the last `trips()` call was served from cache (offline). Separate
    /// from `isServingCachedFlights` because the two can legitimately disagree:
    /// a cold cache has flights but no trips document.
    private(set) var isServingCachedTrips = false

    /// Whether the last `latestPack()` / `liveLayer()` call was served from
    /// cache (server unreachable, #882). Set right before each return; a
    /// throw leaves it alone (the caller treats a throw as offline itself).
    private(set) var isServingCachedLive = false

    init(
        client: APIClient,
        online: any BriefingRepository & TripRepository,
        cache: BriefingCacheStore
    ) {
        self.client = client
        self.online = online
        self.cache = cache
    }

    #if DEBUG
    /// Test-only factory: build a repository over an injected cache directory
    /// whose network layer is never exercised (the base URL is intentionally
    /// unreachable). Cache/eviction unit tests drive only the on-disk path
    /// (`pruneStalePacks`, download bookkeeping) and never make a request. This
    /// lives here rather than the test target because the `APIClient` auth types
    /// come from `FlyFunCommon`, which the test target doesn't link.
    static func makeForCacheTesting(cache: BriefingCacheStore) -> CachingBriefingRepository {
        let tokenStore = KeychainBearerTokenStore(service: "aero.flyfun.weather.tests")
        let rollingSession = RollingBearerSession(store: tokenStore, onUnauthorized: {})
        let client = APIClient(
            baseURL: URL(string: "https://tests.invalid")!,
            tokenStore: tokenStore,
            rollingSession: rollingSession
        )
        let online = OnlineBriefingRepository(client: client)
        return CachingBriefingRepository(client: client, online: online, cache: cache)
    }
    #endif

    // MARK: - Flight creation (pass-through, no caching)

    func createFlight(_ request: CreateFlightRequest) async throws -> FlightResponse {
        try await online.createFlight(request)
    }

    func updateFlight(flightId: String, request: UpdateFlightRequest) async throws -> UpdateFlightResponse {
        // Editing is online-only (mode-A default, §4.4).
        try await online.updateFlight(flightId: flightId, request: request)
    }

    /// Move server-side first; only once it confirms do we drop the source
    /// flight's local packs. The server deleted that flight, so its cached packs
    /// can never be refreshed or re-downloaded again — same reasoning (and same
    /// eviction order) as `deleteFlight` below.
    func moveFlight(flightId: String, request: MoveFlightRequest) async throws -> FlightResponse {
        let moved = try await online.moveFlight(flightId: flightId, request: request)
        await evictLocalCopies(of: [flightId])
        return moved
    }

    func triggerRefresh(flightId: String) async throws {
        // Online-only: queuing work on the server has no offline meaning.
        try await online.triggerRefresh(flightId: flightId)
    }

    /// Delete server-side first — only once the server confirms (204) do we drop
    /// the local copy, so a failed delete leaves a flight that still exists with
    /// its downloaded packs intact. After that the packs are unreachable (no
    /// refresh, no re-download), so evict them: index entries first, then the
    /// whole flight directory including the sidecars, matching the order the
    /// eviction sweep in `pruneStalePacks` uses.
    func deleteFlight(id: String) async throws {
        try await online.deleteFlight(id: id)
        await evictLocalCopies(of: [id])
    }

    /// Same contract as `deleteFlight`, for many ids at once: the server decides
    /// what actually went, and only then is the local copy dropped. Eviction is
    /// restricted to the ids the server confirmed in `deleted` — anything it put
    /// in `notFound` still exists (someone else's flight, or already gone), so
    /// its packs must not be touched.
    ///
    /// A long selection is split into chunks, and those chunks are not one
    /// transaction: if one fails, the earlier ones have still deleted flights
    /// server-side. That arrives as `BulkDeletePartialFailure`, whose confirmed
    /// ids are evicted before the error is rethrown — otherwise those packs would
    /// linger unreachable until the departure-date sweep reached them.
    func bulkDeleteFlights(ids: [String]) async throws -> BulkDeleteResponse {
        do {
            let response = try await online.bulkDeleteFlights(ids: ids)
            await evictLocalCopies(of: Set(response.deleted))
            return response
        } catch let failure as BulkDeletePartialFailure {
            await evictLocalCopies(of: Set(failure.partial.deleted))
            throw failure
        }
    }

    /// Drop every local trace of flights the server has confirmed deleted: index
    /// entries first, then each flight directory including its sidecars — the
    /// order the `pruneStalePacks` eviction sweep uses. One `cachedPacks()` read
    /// covers the whole batch.
    private func evictLocalCopies(of ids: Set<String>) async {
        guard !ids.isEmpty else { return }
        for entry in await cache.cachedPacks() where ids.contains(entry.flightId) {
            await cache.deletePack(flightId: entry.flightId, timestamp: entry.timestamp)
        }
        for id in ids {
            await cache.removeFlightDirectory(flightId: id)
        }
    }

    func aircraft() async throws -> [AircraftResponse] {
        try await online.aircraft()
    }

    func profiles() async throws -> [ProfileResponse] {
        try await online.profiles()
    }

    func usageSummary() async throws -> UsageSummaryResponse {
        // Online-only — usage is a live account query, never cached.
        try await online.usageSummary()
    }

    func interpretRoute(rawRoute: String) async throws -> InterpretRouteResponse {
        try await online.interpretRoute(rawRoute: rawRoute)
    }

    func routeDistance(waypoints: [String]) async throws -> RouteDistanceResponse {
        try await online.routeDistance(waypoints: waypoints)
    }

    func durationEstimate(_ request: DurationEstimateRequest) async throws -> DurationEstimateResponse {
        try await online.durationEstimate(request)
    }

    func aircraftPresets(icaoType: String, cruiseSpeedKt: Int?) async throws -> AircraftPresetsResponse {
        try await online.aircraftPresets(icaoType: icaoType, cruiseSpeedKt: cruiseSpeedKt)
    }

    func autorouterRoutes(limit: Int) async throws -> [AutorouterRoute] {
        try await online.autorouterRoutes(limit: limit)
    }

    func autorouterLinkURL(scheme: String) async throws -> URL {
        try await online.autorouterLinkURL(scheme: scheme)
    }

    func completeAutorouterLink(code: String) async throws {
        try await online.completeAutorouterLink(code: code)
    }

    func unlinkAutorouter() async throws {
        try await online.unlinkAutorouter()
    }

    func searchAircraftTypes(_ query: String) async throws -> [AircraftTypeResponse] {
        try await online.searchAircraftTypes(query)
    }

    func createAircraft(_ request: CreateAircraftRequest) async throws -> AircraftResponse {
        try await online.createAircraft(request)
    }

    func updateAircraft(id: Int, request: UpdateAircraftRequest) async throws -> AircraftResponse {
        try await online.updateAircraft(id: id, request: request)
    }

    func deleteAircraft(id: Int) async throws {
        try await online.deleteAircraft(id: id)
    }

    func parseFpl(_ text: String) async throws -> ParseFplResponse {
        try await online.parseFpl(text)
    }

    // MARK: - Metadata with offline fallback

    func flights() async throws -> [FlightResponse] {
        do {
            let flights = try await online.flights()
            await cacheFlightList(flights)
            return flights
        } catch {
            Self.logger.warning("Online flights() failed: \(error)")
            return try await offlineFlights(after: error)
        }
    }

    /// The capped list, cached like `flights()`. Offline, the cache serves
    /// whatever list was stored last (capped or full) with no past total.
    func flightList(pastLimit: Int) async throws -> FlightListPage {
        do {
            let page = try await online.flightList(pastLimit: pastLimit)
            await cacheFlightList(page.flights)
            return page
        } catch {
            Self.logger.warning("Online flightList() failed: \(error)")
            return FlightListPage(flights: try await offlineFlights(after: error), pastTotal: nil)
        }
    }

    private func cacheFlightList(_ flights: [FlightResponse]) async {
        isServingCachedFlights = false
        // Cache for offline use
        if let data = try? JSONEncoder.weatherBrief.encode(flights) {
            try? await cache.writeMetadata(data, name: "flights")
        }
    }

    private func offlineFlights(after error: Error) async throws -> [FlightResponse] {
        isServingCachedFlights = true
        // Fallback 1: cached flights.json
        if let cached = await readCachedFlightsFromDisk() {
            Self.logger.info("Serving \(cached.count) flights from cache (offline)")
            return cached
        }
        // Fallback 2: recover from per-flight cached data (downloaded packs)
        let recovered = await recoverFlightsFromCache()
        if !recovered.isEmpty {
            Self.logger.info("Recovered \(recovered.count) flights from download cache")
            return recovered
        }
        throw error
    }

    /// Online-only single-flight fetch (Universal Link fallback for flights not
    /// in the list).
    ///
    /// Deliberately has no cached fallback. The sole caller reaches here exactly
    /// when the flight is absent from the loaded list — and offline, that list
    /// *is* the cached one — so searching `flights.json` could only ever miss.
    /// Worse, swallowing the error there would report a transient network failure
    /// as "private, deleted, or on a different account". Letting the error through
    /// lets the caller tell a 404 from an offline tap.
    func flight(id: String) async throws -> FlightResponse {
        try await online.flight(id: id)
    }

    /// Cached flight list from `flights.json`, if present. No network — lets the
    /// flight list paint instantly on cold start and revalidate in the
    /// background (#359), instead of only serving as an offline fallback.
    func cachedFlights() async -> [FlightResponse]? {
        await readCachedFlightsFromDisk()
    }

    /// Read + decode `flights.json` from disk. No network. Shared by the
    /// cold-start seed (`cachedFlights()`) and the offline fallback in
    /// `flights()`. Returns nil when absent or undecodable.
    private func readCachedFlightsFromDisk() async -> [FlightResponse]? {
        guard let data = await cache.readMetadata(name: "flights"),
              let cached = try? JSONDecoder.weatherBrief.decode([FlightResponse].self, from: data)
        else { return nil }
        return cached
    }

    func packs(flightId: String) async throws -> [PackMetaResponse] {
        do {
            let packs = try await online.packs(flightId: flightId)
            if let data = try? JSONEncoder.weatherBrief.encode(packs) {
                try? await cache.writeFlightMetadata(data, flightId: flightId, name: "packs")
            }
            return packs
        } catch {
            if let data = await cache.readFlightMetadata(flightId: flightId, name: "packs"),
               let cached = try? JSONDecoder.weatherBrief.decode([PackMetaResponse].self, from: data) {
                Self.logger.info("Serving pack history from cache for \(flightId) (offline)")
                return cached
            }
            throw error
        }
    }

    func latestPack(flightId: String) async throws -> PackMetaResponse {
        do {
            let pack = try await online.latestPack(flightId: flightId)
            if let data = try? JSONEncoder.weatherBrief.encode(pack) {
                try? await cache.writeFlightMetadata(data, flightId: flightId, name: "latest-pack")
            }
            // Set right before each return, after the last await, so an
            // overlapping read cannot overwrite it before the caller reads it.
            isServingCachedLive = false
            return pack
        } catch {
            // Fallback 1: cached latest-pack metadata
            if let data = await cache.readFlightMetadata(flightId: flightId, name: "latest-pack"),
               let cached = try? JSONDecoder.weatherBrief.decode(PackMetaResponse.self, from: data) {
                Self.logger.info("Serving latest pack from cache for \(flightId) (offline)")
                isServingCachedLive = true
                return cached
            }
            // Fallback 2: pack metadata saved during download
            if let data = await cache.readFlightMetadata(flightId: flightId, name: "pack-meta"),
               let cached = try? JSONDecoder.weatherBrief.decode(PackMetaResponse.self, from: data) {
                Self.logger.info("Serving pack meta from download cache for \(flightId)")
                isServingCachedLive = true
                return cached
            }
            throw error
        }
    }

    // MARK: - Live observation layer (#637)

    /// Network-first, unlike the pack endpoints: the whole point of the layer
    /// is that it moves on an unchanged pack, so a cache-first read would freeze
    /// it exactly like the bug this fixes. A successful fetch is persisted
    /// (newest wins — see `BriefingCacheStore.writeLiveLayer`); on a network
    /// failure the last cached layer is served so an offline cockpit keeps the
    /// newest observations it ever saw. The caller still checks the layer's
    /// `packTimestamp` against the pack on screen before applying it.
    func liveLayer(flightId: String) async throws -> LiveLayerResponse {
        try await liveLayer(flightId: flightId, source: nil)
    }

    func liveLayer(flightId: String, source: String?) async throws -> LiveLayerResponse {
        do {
            let layer = try await online.liveLayer(flightId: flightId, source: source)
            await storeLiveLayer(layer, flightId: flightId)
            isServingCachedLive = false
            return layer
        } catch {
            // Auth failures and a deleted flight are answers, not "offline":
            // serving stale observations there would hide them.
            if let apiError = error as? APIError {
                switch apiError {
                case .unauthorized, .forbidden, .notFound: throw error
                default: break
                }
            }
            if let cached = await cache.readLiveLayer(flightId: flightId) {
                Self.logger.info("Serving live layer from cache for \(flightId) (offline)")
                isServingCachedLive = true
                return cached
            }
            throw error
        }
    }

    /// The cached live layer, disk only (no network) — applied instantly when a
    /// briefing opens, before the network fetch, and the offline fallback.
    func cachedLiveLayer(flightId: String) async -> LiveLayerResponse? {
        await cache.readLiveLayer(flightId: flightId)
    }

    /// Write a layer through to the live cache, newest wins. Used by the
    /// network path above and by the ↻ realtime refresh, whose SSE `complete`
    /// event carries the same data. A null layer (no live data yet) is not
    /// worth a file and never supersedes real data, so it is skipped.
    @discardableResult
    func storeLiveLayer(_ layer: LiveLayerResponse, flightId: String) async -> Bool {
        guard layer.hasData else { return false }
        do {
            return try await cache.writeLiveLayer(layer, flightId: flightId)
        } catch {
            Self.logger.warning("Failed to cache live layer for \(flightId): \(error)")
            return false
        }
    }

    func airportWeather(icao: String, day: Int, hour: Int) async throws -> AirportWeatherResponse {
        // Online-only — airport weather isn't part of the offline pack bundle.
        try await online.airportWeather(icao: icao, day: day, hour: hour)
    }

    // Forecast map (#420) — all online-only; the map VM keeps its own in-memory
    // (day, hour) LRU, so there's nothing for the disk cache to add here.
    func forecastMap(day: Int, hour: Int) async throws -> ForecastMapResponse {
        try await online.forecastMap(day: day, hour: hour)
    }

    func forecastDays() async throws -> ForecastDaysResponse {
        try await online.forecastDays()
    }

    func airportDays(icao: String) async throws -> AirportDaysResponse {
        try await online.airportDays(icao: icao)
    }

    // 3D Synoptic (#1088): online-only; the 3D view keeps its own small step cache.
    func atmos3dManifest(model: String) async throws -> Atmos3DManifest {
        try await online.atmos3dManifest(model: model)
    }

    func atmos3dStep(model: String, initTime: String, hour: Int) async throws -> Data {
        try await online.atmos3dStep(model: model, initTime: initTime, hour: hour)
    }

    func atmos3dBasemap() async throws -> Data {
        try await online.atmos3dBasemap()
    }

    func route3d(flightId: String, timestamp: String) async throws -> A3DRoute3D {
        try await online.route3d(flightId: flightId, timestamp: timestamp)
    }

    func frequentAirports() async throws -> FrequentAirportsResponse {
        try await online.frequentAirports()
    }

    func pastArchive(_ query: [URLQueryItem]) async throws -> PastArchiveResponse {
        try await online.pastArchive(query)
    }

    // Historical map (#629) — online-only. A final past instant is sent with
    // `Cache-Control: immutable` and the VM keeps its own small LRU.
    func historicalMap(at: Date, lead: Int) async throws -> HistoricalMapResponse {
        try await online.historicalMap(at: at, lead: lead)
    }

    func historicalRange() async throws -> HistoricalRangeResponse {
        try await online.historicalRange()
    }

    /// The map's Now mode (#1074): online-only, never cached.
    func nowMap() async throws -> HistoricalMapResponse {
        try await online.nowMap()
    }

    func nowAirportCard(icao: String) async throws -> AirportObservation? {
        try await online.nowAirportCard(icao: icao)
    }

    // Observed map imagery (#654) — online-only: live imagery has no offline
    // meaning, and the tiles are immutable per stamp, so there is nothing to add.
    func observedFrames(source: String) async throws -> ObservedFramesResponse {
        try await online.observedFrames(source: source)
    }

    func observedImageryStatus() async throws -> ObservedImageryStatusResponse {
        try await online.observedImageryStatus()
    }

    func observedTile(path: String) async throws -> Data {
        try await online.observedTile(path: path)
    }

    func observedCellFrames() async throws -> CellFramesResponse {
        try await online.observedCellFrames()
    }

    func observedCellDisplay(path: String) async throws -> CellDisplay {
        try await online.observedCellDisplay(path: path)
    }

    func observedFlashes(path: String) async throws -> ObservedFlashesResponse {
        try await online.observedFlashes(path: path)
    }

    // Flight sharing (#446) — always online: resolving a code, subscribing, and
    // unsubscribing are live account actions, never part of the offline bundle.
    func flightByShareCode(_ code: String) async throws -> FlightResponse {
        try await online.flightByShareCode(code)
    }

    func subscribeFlight(id: String) async throws {
        try await online.subscribeFlight(id: id)
    }

    func unsubscribeFlight(id: String) async throws {
        try await online.unsubscribeFlight(id: id)
    }

    func refreshStream(flightId: String, source: RefreshSource) async -> AsyncThrowingStream<RefreshEvent, Error> {
        await online.refreshStream(flightId: flightId, source: source)
    }

    func refreshStatus(flightId: String) async throws -> RefreshStatusResponse {
        try await online.refreshStatus(flightId: flightId)
    }

    func activeRefreshes() async throws -> [ActiveRefreshResponse] {
        // Online-only — a live "which briefings are refreshing" query is never cached.
        try await online.activeRefreshes()
    }

    // Debrief + digest feedback are always online (post-flight, on-the-ground
    // actions — not part of the offline briefing bundle).
    func fetchDebrief(flightId: String) async throws -> DebriefResponse {
        try await online.fetchDebrief(flightId: flightId)
    }

    func upsertDebrief(flightId: String, request: DebriefRequest) async throws -> DebriefResponse {
        try await online.upsertDebrief(flightId: flightId, request: request)
    }

    func deleteDebrief(flightId: String) async throws {
        try await online.deleteDebrief(flightId: flightId)
    }

    func debriefReport(flightId: String) async throws -> DebriefReport {
        try await online.debriefReport(flightId: flightId)
    }

    func saveDebriefAnswers(flightId: String, request: DebriefAnswersRequest) async throws -> DebriefReport {
        try await online.saveDebriefAnswers(flightId: flightId, request: request)
    }

    func submitDigestFeedback(_ request: DigestFeedbackRequest) async throws {
        try await online.submitDigestFeedback(request)
    }

    func submitHighlightFeedback(_ request: HighlightFeedbackRequest) async throws {
        try await online.submitHighlightFeedback(request)
    }

    /// Online-only: a fix is worth sending now or never (#761).
    func postLivePosition(flightId: String, request: LivePositionRequest) async throws -> LivePositionResult {
        try await online.postLivePosition(flightId: flightId, request: request)
    }

    func submitGeneralFeedback(_ request: GeneralFeedbackRequest) async throws {
        try await online.submitGeneralFeedback(request)
    }

    // MARK: - Cache-aware data endpoints

    func advisories(flightId: String, timestamp: String) async throws -> AdvisoriesResponse {
        try await cachedOrFetch(flightId: flightId, timestamp: timestamp, endpoint: "advisories")
    }

    func advisoryDetail(flightId: String, timestamp: String, advisoryId: String) async throws -> AdvisoryDetailResponse {
        try await cachedOrFetch(
            flightId: flightId, timestamp: timestamp,
            endpoint: "advisory-detail-\(advisoryId)",
            pathSuffix: "advisories/\(advisoryId)/detail",
            writeThrough: true
        )
    }

    func recalculateAdvisories(flightId: String, timestamp: String, cruiseAltitudeFt: Int?) async throws {
        try await online.recalculateAdvisories(
            flightId: flightId,
            timestamp: timestamp,
            cruiseAltitudeFt: cruiseAltitudeFt
        )
    }

    // Timing scenarios (#357) are online-only (v1): the timing artifact is not
    // part of the offline bundle, so these always hit the network.
    func timeOptions(flightId: String, timestamp: String) async throws -> TimeOptionsResponse {
        try await online.timeOptions(flightId: flightId, timestamp: timestamp)
    }

    func confirmTimeOption(flightId: String, timestamp: String, departureTime: String) async throws {
        try await online.confirmTimeOption(flightId: flightId, timestamp: timestamp, departureTime: departureTime)
    }

    func rescanTimeOptions(flightId: String, timestamp: String) async throws {
        try await online.rescanTimeOptions(flightId: flightId, timestamp: timestamp)
    }

    func digest(flightId: String, timestamp: String) async throws -> DigestResponse {
        try await cachedOrFetch(flightId: flightId, timestamp: timestamp, endpoint: "digest")
    }

    func snapshot(flightId: String, timestamp: String) async throws -> SnapshotResponse {
        try await cachedOrFetch(flightId: flightId, timestamp: timestamp, endpoint: "snapshot")
    }

    func routeAnalyses(flightId: String, timestamp: String) async throws -> RouteAnalysesResponse {
        try await cachedOrFetch(flightId: flightId, timestamp: timestamp, endpoint: "route-analyses")
    }

    func elevation(flightId: String, timestamp: String) async throws -> ElevationResponse {
        try await cachedOrFetch(flightId: flightId, timestamp: timestamp, endpoint: "elevation")
    }

    /// Cached for this exact pack only. Most packs have no fronts artifact, so a
    /// miss is the normal answer: falling back to another pack's copy, as
    /// `cachedOrFetch` does offline, would draw boundaries from a different run.
    func routeFronts(flightId: String, timestamp: String) async throws -> RouteFrontsResponse {
        let endpoint = "route-fronts"
        if let data = await cache.readData(flightId: flightId, timestamp: timestamp, endpoint: endpoint),
           let decoded = try? JSONDecoder.weatherBrief.decode(RouteFrontsResponse.self, from: data) {
            return decoded
        }
        let data = try await client.requestData("/api/flights/\(flightId)/packs/\(timestamp)/route-fronts")
        try? await cache.writeData(data, flightId: flightId, timestamp: timestamp, endpoint: endpoint)
        return try JSONDecoder.weatherBrief.decode(RouteFrontsResponse.self, from: data)
    }

    /// Cached for this exact pack and model set, written through on every
    /// fetch, so a compare view opened once online still draws offline. Never
    /// served from another pack: agreement from a different run would mislead.
    func compareAgreement(flightId: String, timestamp: String, models: [String]) async throws -> CompareAgreement {
        let endpoint = CompareAgreement.cacheEndpoint(models: models)
        do {
            let data = try await client.requestDataURL(
                CompareAgreement.path(flightId: flightId, timestamp: timestamp, models: models))
            let decoded = try CompareAgreement.decode(from: data)
            try? await cache.writeData(data, flightId: flightId, timestamp: timestamp, endpoint: endpoint)
            return decoded
        } catch {
            if let data = await cache.readData(flightId: flightId, timestamp: timestamp, endpoint: endpoint),
               let decoded = try? CompareAgreement.decode(from: data) {
                return decoded
            }
            throw error
        }
    }

    /// Network first (the observed rows follow the live layer), written through
    /// so an Explore view opened once online still lists offline; the offline
    /// bundle carries the same entry (`inspector-rows`). Never served from
    /// another pack.
    func inspectorRows(flightId: String, timestamp: String) async throws -> InspectorRows {
        let endpoint = InspectorRows.cacheEndpoint
        do {
            let data = try await client.requestDataURL(
                InspectorRows.path(flightId: flightId, timestamp: timestamp))
            let decoded = try InspectorRows.decode(from: data)
            try? await cache.writeData(data, flightId: flightId, timestamp: timestamp, endpoint: endpoint)
            return decoded
        } catch {
            if let data = await cache.readData(flightId: flightId, timestamp: timestamp, endpoint: endpoint),
               let decoded = try? InspectorRows.decode(from: data) {
                return decoded
            }
            throw error
        }
    }

    func soundingProfile(flightId: String, timestamp: String, pointIndex: Int, model: String) async throws -> SoundingProfileResponse {
        try await cachedOrFetch(
            flightId: flightId, timestamp: timestamp,
            endpoint: "sounding-\(pointIndex)-\(model)",
            pathSuffix: "sounding-profile/\(pointIndex)/\(model)",
            writeThrough: true
        )
    }

    func skewtImage(flightId: String, timestamp: String, icao: String, model: String) async throws -> Data {
        try await online.skewtImage(flightId: flightId, timestamp: timestamp, icao: icao, model: model)
    }

    func grametImage(flightId: String, timestamp: String) async throws -> Data {
        try await online.grametImage(flightId: flightId, timestamp: timestamp)
    }

    // MARK: - Charts + GRAMET (#799)

    /// GRAMET file names in the pack dir, by format. Route-specific, so it
    /// lives with the pack rather than in the shared chart cache.
    private static let grametPDFName = "gramet.pdf"
    private static let grametPNGName = "gramet.png"

    /// Pack-dir first (an offline download put it there), then the network,
    /// writing through so a second open — or airplane mode — needs no fetch.
    func grametDocument(flightId: String, timestamp: String) async throws -> Data {
        for name in [Self.grametPDFName, Self.grametPNGName] {
            if let data = await cache.readPackFile(flightId: flightId, timestamp: timestamp, fileName: name) {
                return data
            }
        }
        let data = try await online.grametDocument(flightId: flightId, timestamp: timestamp)
        let name: String
        if data.starts(with: Array("%PDF".utf8)) {
            name = Self.grametPDFName
        } else if PackChart.looksLikeImage(data) {
            name = Self.grametPNGName
        } else {
            // Neither a PDF nor an image (an error page behind a 200): don't
            // cache it, or every later open would read it back.
            throw APIError.decodingError(CocoaError(.fileReadCorruptFile))
        }
        try? await cache.writePackFile(data, flightId: flightId, timestamp: timestamp, fileName: name)
        return data
    }

    /// Shared chart cache first, keyed by the manifest's immutable cache key —
    /// so a second leg or a refresh on the same run never re-downloads.
    func chartImage(_ chart: PackChart) async throws -> Data {
        if let data = await cache.readChart(cachePath: chart.cachePath) {
            return data
        }
        let data = try await online.chartImage(chart)
        // The key is immutable and never revalidated, so only real image
        // bytes may be written under it.
        guard PackChart.looksLikeImage(data) else {
            Self.logger.warning("Chart \(chart.cachePath) is not an image (\(data.count) bytes); not cached")
            throw APIError.decodingError(CocoaError(.fileReadCorruptFile))
        }
        do {
            try await cache.writeChart(data, cachePath: chart.cachePath)
        } catch {
            Self.logger.warning("Could not cache chart \(chart.cachePath): \(error)")
        }
        return data
    }

    /// Route overlay: route-specific, so cached per pack (`chart-overlay-<source>.json`).
    func chartOverlay(flightId: String, timestamp: String, source: PackChartSource) async throws -> ChartOverlay {
        let endpoint = "chart-overlay-\(source.source)"
        if let data = await cache.readData(flightId: flightId, timestamp: timestamp, endpoint: endpoint),
           let overlay = try? JSONDecoder().decode(ChartOverlay.self, from: data) {
            return overlay
        }
        let overlay = try await online.chartOverlay(flightId: flightId, timestamp: timestamp, source: source)
        if let data = try? JSONEncoder().encode(overlay) {
            try? await cache.writeData(data, flightId: flightId, timestamp: timestamp, endpoint: endpoint)
        }
        return overlay
    }

    /// Optional offline artifacts fetched after the bundle (#799): the charts
    /// the server flagged `prefetch` (around the ETD), their sources' route
    /// overlays, and the GRAMET. Never part of `requiredEndpoints` — each
    /// failure (a 410 for an evicted chart, a dropped connection) is logged and
    /// skipped, and the download still succeeds. Charts already in the shared
    /// cache are not fetched again.
    func prefetchOptionalArtifacts(flightId: String, timestamp: String, packMeta: PackMetaResponse) async {
        var fetched = 0
        var failed = 0
        for source in packMeta.charts?.sources ?? [] {
            let charts = source.charts.filter(\.prefetch)
            guard !charts.isEmpty else { continue }
            if (try? await chartOverlay(flightId: flightId, timestamp: timestamp, source: source)) == nil {
                failed += 1
            }
            for chart in charts {
                if await cache.hasChart(cachePath: chart.cachePath) { continue }
                do {
                    _ = try await chartImage(chart)
                    fetched += 1
                } catch {
                    failed += 1
                    Self.logger.info("Optional chart \(chart.cachePath) not prefetched: \(error)")
                }
            }
        }
        if packMeta.hasGramet {
            do {
                _ = try await grametDocument(flightId: flightId, timestamp: timestamp)
            } catch {
                failed += 1
                Self.logger.info("GRAMET not prefetched for \(flightId)/\(timestamp): \(error)")
            }
        }
        Self.logger.info("Prefetched \(fetched) chart(s) for \(flightId)/\(timestamp), \(failed) optional artifact(s) skipped")
    }

    /// Mark-and-sweep the shared chart cache (#799): keep only charts some
    /// pack still on disk refers to — every indexed pack's own manifest plus
    /// the flight-level sidecars (latest pack, pack history, last download),
    /// which cover packs viewed but never downloaded — then apply the size cap
    /// (least recently read first). Runs after pack pruning, so charts of
    /// evicted packs go with them.
    ///
    /// A sidecar that exists but won't decode (a model change, a partial
    /// write) can't say which charts it needs, so the sweep is skipped rather
    /// than treating it as "needs none" and emptying an offline pack's charts.
    /// The size cap still applies.
    func sweepChartCache() async {
        var referenced: Set<String> = []
        var undecodable = 0
        func collect(_ data: Data?) {
            guard let data else { return }
            if let pack = try? JSONDecoder.weatherBrief.decode(PackMetaResponse.self, from: data) {
                referenced.formUnion(pack.charts?.cachePaths ?? [])
            } else if let packs = try? JSONDecoder.weatherBrief.decode([PackMetaResponse].self, from: data) {
                for pack in packs { referenced.formUnion(pack.charts?.cachePaths ?? []) }
            } else {
                undecodable += 1
            }
        }
        for entry in await cache.cachedPacks() {
            collect(await cache.readData(flightId: entry.flightId, timestamp: entry.timestamp, endpoint: Self.packMetaEndpoint))
        }
        for flightId in await cache.flightDirectoryIDs() {
            for name in ["latest-pack", "pack-meta", "packs"] {
                collect(await cache.readFlightMetadata(flightId: flightId, name: name))
            }
        }
        if undecodable > 0 {
            Self.logger.warning("Chart cache: \(undecodable) pack-meta file(s) unreadable; skipping the sweep")
        }
        let (swept, capped) = await cache.pruneCharts(keeping: undecodable == 0 ? referenced : nil)
        if swept > 0 || capped > 0 {
            Self.logger.info("Chart cache: swept \(swept) unreferenced, \(capped) over the size cap")
        }
    }

    /// Per-pack copy of the pack meta written at download, so the chart sweep
    /// knows which charts each downloaded pack needs (the flight-level
    /// `pack-meta` only holds the last download).
    static let packMetaEndpoint = "pack-meta"

    // MARK: - Offline recovery

    /// Cache flight data for offline recovery (called when navigating to a flight).
    func cacheFlightData(_ flight: FlightResponse) async {
        if let data = try? JSONEncoder.weatherBrief.encode(flight) {
            try? await cache.writeFlightMetadata(data, flightId: flight.id, name: "flight")
        }
    }

    // MARK: - Explicit download / delete

    /// Download all pack data to disk for offline access via a single bundle request.
    func downloadPack(
        flightId: String,
        timestamp: String,
        flightTitle: String,
        assessment: String?,
        packMeta: PackMetaResponse? = nil,
        departureTime: String? = nil,
        progress: @Sendable @escaping (_ fraction: Double, _ receivedBytes: Int64, _ totalBytes: Int64) -> Void
    ) async throws {
        progress(0, 0, 0)

        // Single streaming request fetches everything (gzip-compressed by server).
        // The network transfer is the slow part on poor connections; the percentage
        // tracks bytes received. The local disk writes below are near-instant.
        let path = "/api/flights/\(flightId)/packs/\(timestamp)/bundle"
        let data = try await client.requestDataStreaming(path) { received, total in
            let fraction = total > 0 ? min(Double(received) / Double(total), 1.0) : 0
            progress(fraction, received, total)
        }

        // Parse the bundle: { "endpoint-name": { ... }, ... }
        guard let bundle = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw APIError.decodingError(NSError(domain: "BundleDownload", code: 0, userInfo: [NSLocalizedDescriptionKey: "Invalid bundle format"]))
        }

        var diskBytes: Int64 = 0
        var downloaded: Set<String> = []

        for (endpoint, value) in bundle {
            do {
                let entryData = try JSONSerialization.data(withJSONObject: value)
                try await cache.writeData(entryData, flightId: flightId, timestamp: timestamp, endpoint: endpoint)
                diskBytes += Int64(entryData.count)
                downloaded.insert(endpoint)
            } catch {
                Self.logger.warning("Failed to cache \(endpoint): \(error)")
            }
        }

        await cache.registerDownload(
            flightId: flightId,
            timestamp: timestamp,
            flightTitle: flightTitle,
            assessment: assessment,
            endpoints: downloaded,
            totalBytes: diskBytes,
            departureTime: departureTime
        )
        // Cache pack metadata for offline latestPack() recovery
        if let packMeta, let metaData = try? JSONEncoder.weatherBrief.encode(packMeta) {
            try? await cache.writeFlightMetadata(metaData, flightId: flightId, name: "pack-meta")
            try? await cache.writeData(metaData, flightId: flightId, timestamp: timestamp, endpoint: Self.packMetaEndpoint)
        }
        Self.logger.info("Downloaded pack \(flightId)/\(timestamp): \(downloaded.count) endpoints, \(diskBytes) bytes")
        // After registration: the pack is already usable offline, and nothing
        // here can fail the download.
        if let packMeta {
            await prefetchOptionalArtifacts(flightId: flightId, timestamp: timestamp, packMeta: packMeta)
        }
    }

    func deletePack(flightId: String, timestamp: String) async {
        await cache.deletePack(flightId: flightId, timestamp: timestamp)
    }

    func isPackCached(flightId: String, timestamp: String) async -> Bool {
        await cache.isPackCached(flightId: flightId, timestamp: timestamp)
    }

    func cachedPacks() async -> [CachedPackEntry] {
        await cache.cachedPacks()
    }

    /// `CacheStatusReporting`: a flight is offline-ready once it has a downloaded
    /// pack in the on-disk index.
    func offlineReadyFlightIds() async -> Set<String> {
        Set(await cachedPacks().map(\.flightId))
    }

    // MARK: - Cache eviction

    /// Evict cached packs whose flight departed more than `days` ago, then sweep
    /// any leftover flight-level sidecar directories on the same cutoff.
    ///
    /// Departure date comes from the value captured at download time, falling
    /// back to the cached flight record for legacy entries. Packs whose
    /// departure can't be determined are kept (conservative — we never delete
    /// data we can't prove is stale). The trailing directory sweep reclaims
    /// sidecars written by *viewing* a flight (which never enter the pack index),
    /// applying the identical departure-based cutoff and safety invariants.
    /// Returns the number of packs removed (the sidecar sweep is logged separately).
    @discardableResult
    func pruneStalePacks(olderThanDays days: Int) async -> Int {
        let cutoff = Date().addingTimeInterval(-Double(days) * 86_400)
        var removed = 0
        var touchedFlights: Set<String> = []
        for entry in await cache.cachedPacks() {
            let fallback = await cachedFlightDeparture(forFlightId: entry.flightId)
            guard let stale = Self.isPackStale(
                entryDepartureTime: entry.departureTime,
                fallbackDeparture: fallback,
                cutoff: cutoff
            ), stale else { continue }
            await cache.deletePack(flightId: entry.flightId, timestamp: entry.timestamp)
            touchedFlights.insert(entry.flightId)
            removed += 1
        }
        // A flight's departure is shared across all its packs, so evicting any
        // one aged-out pack evicts them all in the same run. Once none remain,
        // the flight-level sidecar metadata (flight.json, packs.json,
        // latest-pack.json, pack-meta.json) is orphaned — offline recovery only
        // walks index entries, so nothing references it — so drop the directory
        // instead of leaking it forever.
        for flightId in touchedFlights where await !cache.hasCachedPacks(flightId: flightId) {
            await cache.removeFlightDirectory(flightId: flightId)
        }
        // Second sweep: flight-level sidecars are written just by *viewing* a
        // flight online (flight.json, packs.json, latest-pack.json), independent
        // of any download. Those flights never enter the index, so the pack loop
        // above never reaches them and their directories would leak forever. Walk
        // the cache directory on disk and age out any flight with no live packs on
        // the same departure-based cutoff. Same safety invariants as pack eviction:
        // today/future flights survive; an indeterminate departure (no readable
        // flight.json) is kept — never delete blind.
        var sweptDirs = 0
        for flightId in await cache.flightDirectoryIDs() {
            if await cache.hasCachedPacks(flightId: flightId) { continue }
            guard let departure = await cachedFlightDeparture(forFlightId: flightId) else { continue }
            if departure < cutoff {
                await cache.removeFlightDirectory(flightId: flightId)
                sweptDirs += 1
            }
        }
        if removed > 0 || sweptDirs > 0 {
            Self.logger.info("Pruned \(removed) stale pack(s) and \(sweptDirs) viewed-only flight dir(s) older than \(days)d")
        }
        await sweepChartCache()
        return removed
    }

    /// Resolve a cached pack's departure and decide whether it's older than the
    /// cutoff. Pure (no I/O) so the cutoff comparison and the legacy fallback
    /// from `entry.departureTime` to the cached flight record are unit-testable.
    /// Returns nil when no departure can be determined — the caller keeps the
    /// pack (conservative: never delete data we can't prove is stale).
    static func isPackStale(entryDepartureTime: String?, fallbackDeparture: Date?, cutoff: Date) -> Bool? {
        let departure: Date?
        if let ts = entryDepartureTime, let parsed = Date.parseISO8601(ts) {
            departure = parsed
        } else {
            departure = fallbackDeparture
        }
        guard let departure else { return nil }
        return departure < cutoff
    }

    /// The cached flight record's departure, read from `flight.json`. Used both
    /// as the legacy fallback for index entries written before
    /// `CachedPackEntry.departureTime` existed, and to age out viewed-only flights
    /// that have a `flight.json` sidecar but no index entry at all.
    private func cachedFlightDeparture(forFlightId flightId: String) async -> Date? {
        guard let data = await cache.readFlightMetadata(flightId: flightId, name: "flight"),
              let flight = try? JSONDecoder.weatherBrief.decode(FlightResponse.self, from: data) else {
            return nil
        }
        // Parse via the shared fractional-tolerant helper rather than
        // FlightResponse.departureDate (plain ISO8601DateFormatter, rejects
        // fractional seconds) so this legacy fallback stays consistent with
        // every other timestamp parse in the eviction path.
        return Date.parseISO8601(flight.departureTime)
    }

    // MARK: - Private

    /// Recover flight list from per-flight cached data when flights.json is unavailable.
    private func recoverFlightsFromCache() async -> [FlightResponse] {
        let entries = await cache.cachedPacks()
        let flightIds = Set(entries.map(\.flightId))
        var flights: [FlightResponse] = []
        for id in flightIds {
            if let data = await cache.readFlightMetadata(flightId: id, name: "flight"),
               let flight = try? JSONDecoder.weatherBrief.decode(FlightResponse.self, from: data) {
                flights.append(flight)
            }
        }
        return flights
    }

    private func cachedOrFetch<T: Decodable>(flightId: String, timestamp: String, endpoint: String) async throws -> T {
        let pathSuffix = Self.endpointPaths[endpoint]!
        return try await cachedOrFetch(flightId: flightId, timestamp: timestamp, endpoint: endpoint, pathSuffix: pathSuffix)
    }

    private func cachedOrFetch<T: Decodable>(
        flightId: String, timestamp: String, endpoint: String, pathSuffix: String, writeThrough: Bool = false
    ) async throws -> T {
        // Check cache first (exact timestamp)
        if let data = await cache.readData(flightId: flightId, timestamp: timestamp, endpoint: endpoint) {
            do {
                return try JSONDecoder.weatherBrief.decode(T.self, from: data)
            } catch {
                Self.logger.warning("Cache decode failed for \(endpoint), fetching online: \(error)")
            }
        }

        // Try network
        do {
            let path = "/api/flights/\(flightId)/packs/\(timestamp)/\(pathSuffix)"
            let data = try await client.requestData(path)
            if writeThrough {
                try? await cache.writeData(data, flightId: flightId, timestamp: timestamp, endpoint: endpoint)
            }
            return try JSONDecoder.weatherBrief.decode(T.self, from: data)
        } catch {
            // Network failed — try any other cached timestamp for this flight
            let entries = await cache.cachedPacks()
            for entry in entries where entry.flightId == flightId && entry.timestamp != timestamp {
                if let data = await cache.readData(flightId: entry.flightId, timestamp: entry.timestamp, endpoint: endpoint),
                   let decoded = try? JSONDecoder.weatherBrief.decode(T.self, from: data) {
                    Self.logger.info("Serving \(endpoint) from cached pack \(entry.timestamp) (offline fallback)")
                    return decoded
                }
            }
            throw error
        }
    }
}

// MARK: - Trips (#602, iOS port #607)

/// In this file, not `TripRepository.swift`, because `online` and
/// `isServingCachedTrips` are `private` and Swift grants private access only to
/// same-file extensions.
extension CachingBriefingRepository: TripRepository {
    /// The one trip call with an offline story. Everything else is a server
    /// computation or a server write, where a silent cache hit would be worse
    /// than an honest failure.
    func trips() async throws -> [TripResponse] {
        do {
            let trips = try await online.trips()
            isServingCachedTrips = false
            if let data = try? JSONEncoder.weatherBrief.encode(
                TripListCache(trips: trips, fetchedAt: Date())
            ) {
                try? await cache.writeMetadata(data, name: "trips")
            }
            return trips
        } catch {
            Self.logger.warning("Online trips() failed: \(error)")
            guard let cached = await cachedTripList() else { throw error }
            isServingCachedTrips = true
            return cached.trips
        }
    }

    /// The cached trip document, or nil when there isn't one. Disk-only (no
    /// network). The flight list reads this for `fetchedAt` so it can decide
    /// whether a cached headline is still honest — see
    /// `TripListCache.isCalendarStale(now:)`.
    func cachedTripList() async -> TripListCache? {
        guard let data = await cache.readMetadata(name: "trips") else { return nil }
        return try? JSONDecoder.weatherBrief.decode(TripListCache.self, from: data)
    }

    func trip(id: String) async throws -> TripResponse {
        try await online.trip(id: id)
    }

    func createTrip(flightIds: [String], name: String?) async throws -> TripResponse {
        try await online.createTrip(flightIds: flightIds, name: name)
    }

    func addTripLegs(tripId: String, flightIds: [String]) async throws -> TripResponse {
        try await online.addTripLegs(tripId: tripId, flightIds: flightIds)
    }

    func removeTripLeg(tripId: String, flightId: String) async throws {
        try await online.removeTripLeg(tripId: tripId, flightId: flightId)
    }

    func updateTrip(tripId: String, request: UpdateTripRequest) async throws -> TripResponse {
        try await online.updateTrip(tripId: tripId, request: request)
    }

    func deleteTrip(tripId: String) async throws {
        try await online.deleteTrip(tripId: tripId)
    }

    func refreshTrip(tripId: String) async throws -> TripRefreshStatus {
        try await online.refreshTrip(tripId: tripId)
    }

    func tripRefreshStatus(tripId: String) async throws -> TripRefreshStatus {
        try await online.tripRefreshStatus(tripId: tripId)
    }

    /// No cache tier for any of these: a share code must resolve against the
    /// live privacy state (a leg flipped private since is a 404, and a stale
    /// "yes" would be a leak), and the two subscribe calls are writes.
    func tripByShareCode(_ code: String) async throws -> TripResponse {
        try await online.tripByShareCode(code)
    }

    func subscribeTrip(tripId: String) async throws -> TripSubscribeResponse {
        try await online.subscribeTrip(tripId: tripId)
    }

    func unsubscribeTrip(tripId: String) async throws -> TripSubscribeResponse {
        try await online.unsubscribeTrip(tripId: tripId)
    }

    func tripAiSummary(tripId: String) async throws -> TripAiSummaryResponse {
        try await online.tripAiSummary(tripId: tripId)
    }
}
