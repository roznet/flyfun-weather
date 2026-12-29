import Foundation

/// Who triggered a briefing refresh, reported to the server via `?source=`.
/// Drives email suppression: the user's own in-app manual refresh (`manual` →
/// wire "user") is user-present and does NOT email, while Siri (`siri`) is
/// non-user-present and does — closing the Siri refresh-intent loop.
enum RefreshSource: String, Sendable {
    case manual = "user"
    case siri = "siri"
}

/// Abstraction over briefing data access.
/// The flight list with its past section capped: every future and recent
/// flight, the newest `pastLimit` past ones, and the full past count
/// (`X-Past-Total`; nil when the source can't say, e.g. an offline cache).
struct FlightListPage: Sendable {
    let flights: [FlightResponse]
    let pastTotal: Int?
}

protocol BriefingRepository: Sendable {
    /// Every flight, past ones included. For callers that need all of them
    /// (Siri's flight lookup, recent routes); the list screen uses `flightList`.
    func flights() async throws -> [FlightResponse]
    /// The list screen's load: past capped at `pastLimit` (the Past screen pages
    /// the rest from the archive), so a refresh doesn't download the history.
    func flightList(pastLimit: Int) async throws -> FlightListPage
    /// Fetch one flight by id, independent of the viewer's list. Backs the
    /// `briefing.html?flight=<id>` Universal Link fallback for flights that
    /// aren't in the list (e.g. a feedback email about another pilot's flight):
    /// the server allows the owner always and any authenticated viewer for a
    /// non-private flight (role comes back `subscriber`), and 404s otherwise.
    func flight(id: String) async throws -> FlightResponse
    func createFlight(_ request: CreateFlightRequest) async throws -> FlightResponse
    func updateFlight(flightId: String, request: UpdateFlightRequest) async throws -> UpdateFlightResponse
    /// Replace a flight with one carrying new *structural* values — date,
    /// origin or destination. Those are encoded in the flight ID, so PATCH
    /// refuses them (422); `POST /api/flights/{id}/move` creates the new flight,
    /// deletes the old one and commits both in one transaction, returning the
    /// new flight. Online-only; the caching layer also evicts the old flight's
    /// local pack cache, since a deleted flight can never be re-downloaded.
    /// Throws `APIError.forbidden` (past departure), `APIError.serverError(409,…)`
    /// (the new ID already exists) or `422` (booking cap / rejected waypoints).
    func moveFlight(flightId: String, request: MoveFlightRequest) async throws -> FlightResponse
    /// Queue a full briefing regeneration and return as soon as the server has
    /// accepted it — `POST /api/flights/{id}/packs/refresh?source=user` (202).
    /// The pipeline runs in a server-side executor independent of any client
    /// stream, so the caller may dismiss immediately and let the flight list's
    /// active-refresh poll (plus the APNs push) report completion. Use this
    /// instead of `refreshStream` whenever nothing is left on screen to watch it.
    func triggerRefresh(flightId: String) async throws
    /// Permanently delete one of the viewer's own flights and all of its briefing
    /// history (server 204, owner-only — a subscriber unsubscribes instead).
    /// Online-only; the caching layer also drops the flight's local pack cache,
    /// since a deleted flight can never be refreshed or re-downloaded.
    func deleteFlight(id: String) async throws
    /// Permanently delete several of the viewer's own flights in one round trip
    /// (the flight list's multi-select). Owner-scoped and forgiving: ids the
    /// viewer doesn't own come back in `notFound` rather than failing the call,
    /// so callers must surface a partial result. Requests longer than the server
    /// cap are chunked (`BulkDeleteResponse.maxIdsPerRequest`). Online-only; the
    /// caching layer evicts the local packs of every *confirmed* deleted id.
    func bulkDeleteFlights(ids: [String]) async throws -> BulkDeleteResponse
    func aircraft() async throws -> [AircraftResponse]
    func profiles() async throws -> [ProfileResponse]
    /// Account usage summary — the iOS app reads only the durable timing-scan
    /// flags (`timeScanUsed`) that gate the first-time Flexibility explainer.
    func usageSummary() async throws -> UsageSummaryResponse
    func searchAircraftTypes(_ query: String) async throws -> [AircraftTypeResponse]
    func createAircraft(_ request: CreateAircraftRequest) async throws -> AircraftResponse
    /// Partial update of a saved aircraft (`PUT /api/aircraft/{id}`). The server
    /// clears `is_placeholder` on any PUT. Online-only.
    func updateAircraft(id: Int, request: UpdateAircraftRequest) async throws -> AircraftResponse
    /// Delete a saved aircraft (`DELETE /api/aircraft/{id}`). The server
    /// refuses the last one with a 409 (`APIError.serverError(409, detail)`)
    /// and promotes another when the default goes, so re-read the list after.
    /// Online-only.
    func deleteAircraft(id: Int) async throws
    func parseFpl(_ text: String) async throws -> ParseFplResponse
    func interpretRoute(rawRoute: String) async throws -> InterpretRouteResponse
    func routeDistance(waypoints: [String]) async throws -> RouteDistanceResponse
    /// Still-air duration of the aircraft's climb / cruise / descent path (#1005).
    func durationEstimate(_ request: DurationEstimateRequest) async throws -> DurationEstimateResponse
    /// The climb / descent preset table and the ICAO type's suggestion (#1005).
    func aircraftPresets(icaoType: String, cruiseSpeedKt: Int?) async throws -> AircraftPresetsResponse
    func autorouterRoutes(limit: Int) async throws -> [AutorouterRoute]
    /// Short-lived signed URL that starts linking Autorouter in an in-app
    /// browser (`AutorouterLinker`), returning to `scheme://autorouter/callback`.
    func autorouterLinkURL(scheme: String) async throws -> URL
    /// Redeem the code from the link callback; the server stores the token
    /// only if the code was issued for this same account.
    func completeAutorouterLink(code: String) async throws
    /// Remove the stored Autorouter token (Settings → Disconnect).
    func unlinkAutorouter() async throws
    func packs(flightId: String) async throws -> [PackMetaResponse]
    func latestPack(flightId: String) async throws -> PackMetaResponse
    /// The flight's live observation layer (#637) — `GET /api/flights/{id}/live`:
    /// the newest METAR/TAF, route SIGMETs and observed conditions plus the
    /// "since this briefing" changes, relative to the latest pack. Cheap (a
    /// stored file server-side). 404 only when the flight has no pack. The
    /// caching layer is network-first and keeps the last layer on disk so an
    /// offline cockpit still shows the newest observations it ever saw.
    func liveLayer(flightId: String) async throws -> LiveLayerResponse
    /// The same, tagged with where the fetch came from (`"push"`: a flight-day
    /// push tap, #754). Defaults to the untagged fetch.
    func liveLayer(flightId: String, source: String?) async throws -> LiveLayerResponse
    /// Send the app's recent GPS fixes (#761) — `POST /api/flights/{id}/live/position`,
    /// owner only. `landed` records the landing auto-stop. Online-only, no
    /// queue: only the newest fix matters, and the next post carries it.
    func postLivePosition(flightId: String, request: LivePositionRequest) async throws -> LivePositionResult
    // Flight sharing (#446) — all online-only.
    /// Resolve a share code (`/s/{code}`) to its flight for the preview-before-
    /// subscribe on-ramp. Throws `APIError.notFound` (404) for an unknown/invalid
    /// code or a private flight the viewer can't see. A non-owner gets a
    /// `FlightResponse` with `role == .subscriber`, `ownerDisplayName`, and
    /// `isSubscribed`.
    func flightByShareCode(_ code: String) async throws -> FlightResponse
    /// Subscribe the viewer to another pilot's flight. Idempotent 200; throws
    /// `APIError.notFound` (404 private/not-visible) or `APIError.serverError(409,…)`
    /// (own flight).
    func subscribeFlight(id: String) async throws
    /// Remove the viewer's subscription. Idempotent (204 either way).
    func unsubscribeFlight(id: String) async throws
    /// Quick forecast + observation for one airport (mirrors the MCP
    /// `get_airport_weather` tool). Online-only — not part of the offline bundle.
    /// `day`: 0=today…3, `hour`: forecast hour UTC (snapped server-side).
    func airportWeather(icao: String, day: Int, hour: Int) async throws -> AirportWeatherResponse
    // Forecast map (#420) — all online-only, one payload per (day, hour).
    /// Every watchlist airport with per-model + baked consensus for one slot. The
    /// only call that hits the network on a day/hour change (metric/model switches
    /// are a pure client recolour).
    func forecastMap(day: Int, hour: Int) async throws -> ForecastMapResponse
    /// The ragged day/hour/model grid the pickers are drawn from. Never hardcode it.
    func forecastDays() async throws -> ForecastDaysResponse
    /// One airport over every forecast day, all modes (#1158): the Days view of the airport card.
    func airportDays(icao: String) async throws -> AirportDaysResponse
    // 3D Synoptic (#1088) — online-only, the same files the web scene reads.
    /// The 3D runs and steps of one model (`ecmwf` / `icon`).
    func atmos3dManifest(model: String) async throws -> Atmos3DManifest
    /// One `.a3d` step file (decoded by `A3DDecoder`).
    func atmos3dStep(model: String, initTime: String, hour: Int) async throws -> Data
    /// The 3D basemap JSON (coast, borders, land fraction), the same for every step.
    func atmos3dBasemap() async throws -> Data
    /// A flight's path on its route for the 3D view (#1089): `samples` empty (+ `note`) when the
    /// briefing has no flight path. Online-only.
    func route3d(flightId: String, timestamp: String) async throws -> A3DRoute3D
    /// Top-5 departure/destination airports from history — cold-open map centring (#419).
    func frequentAirports() async throws -> FrequentAirportsResponse
    /// One page of the past-flights finder (#1031): filtered, paged and counted
    /// on the server. Online-only.
    func pastArchive(_ query: [URLQueryItem]) async throws -> PastArchiveResponse
    // Historical map (#629) — online-only. Every selection rule is server-side.
    /// METAR / TAF / model runs at a past instant. `at` is floored to the 30-min
    /// grid server-side; `lead` 0 = latest runs before `at`, N = runs from N days before.
    func historicalMap(at: Date, lead: Int) async throws -> HistoricalMapResponse
    /// What the historical pickers can offer: date range, time step, leads.
    func historicalRange() async throws -> HistoricalRangeResponse
    /// The latest METAR per watchlist airport now (`/maps/now`), the map's Now
    /// mode (#1074). The historical payload's shape, unsnapped. Online-only.
    func nowMap() async throws -> HistoricalMapResponse
    /// One airport's card on the Now mode (`/maps/now/airports/{icao}`): the
    /// briefing's airport card row with no flight. nil when the server has no
    /// current METAR for it (404). Online-only.
    func nowAirportCard(icao: String) async throws -> AirportObservation?
    // Observed map imagery (#654) — online-only, never cached to disk: the route
    // map asks for it only while it is on screen.
    /// Frames a tiled layer can draw (`opera_dbzh`, `opera_rate`, `satellite_ir`), newest first.
    func observedFrames(source: String) async throws -> ObservedFramesResponse
    /// Per-source legends (colour stops) for the observed layers.
    func observedImageryStatus() async throws -> ObservedImageryStatusResponse
    /// One Web Mercator tile — `path` is a filled-in `tileUrlTemplate`.
    func observedTile(path: String) async throws -> Data
    // Radar cell overlay (#656 → #661) — online-only like the imagery.
    /// Overlay stamps newest first + the stale state (`enabled: false` when the
    /// server has no cell ingest — an answer, not an error).
    func observedCellFrames() async throws -> CellFramesResponse
    /// One overlay — `path` is a filled-in `urlTemplate`, with the route box query.
    func observedCellDisplay(path: String) async throws -> CellDisplay
    /// Lightning flashes inside `path`'s box (#665) — `path` is
    /// `ObservedLightning.flashesPath`, query included. Online-only.
    func observedFlashes(path: String) async throws -> ObservedFlashesResponse
    func advisories(flightId: String, timestamp: String) async throws -> AdvisoriesResponse
    func advisoryDetail(flightId: String, timestamp: String, advisoryId: String) async throws -> AdvisoryDetailResponse
    func recalculateAdvisories(flightId: String, timestamp: String, cruiseAltitudeFt: Int?) async throws
    // Timing scenarios (#357) — all online-only, poll-driven.
    /// Poll status + scan result for a pack. Throws `APIError.notFound` (404)
    /// when Flexibility is `none` and no scan ever ran.
    func timeOptions(flightId: String, timestamp: String) async throws -> TimeOptionsResponse
    /// Queue the on-tap multi-model check of one provisional candidate (202).
    /// Surfaces the server's `429` as `APIError.serverError(429, …)` when a
    /// confirm already runs for this pack.
    func confirmTimeOption(flightId: String, timestamp: String, departureTime: String) async throws
    /// Re-queue the timing scan for a pack (used after "Set as alternate time").
    func rescanTimeOptions(flightId: String, timestamp: String) async throws
    func digest(flightId: String, timestamp: String) async throws -> DigestResponse
    func snapshot(flightId: String, timestamp: String) async throws -> SnapshotResponse
    func routeAnalyses(flightId: String, timestamp: String) async throws -> RouteAnalysesResponse
    func elevation(flightId: String, timestamp: String) async throws -> ElevationResponse
    /// The front-detection artifact (#196). Throws `notFound` when
    /// the pack has none (the "Auto Front Detection" preference was off).
    func routeFronts(flightId: String, timestamp: String) async throws -> RouteFrontsResponse
    /// Model agreement for the cross-section compare mode (#1043/#1044) over
    /// `models` (all of the pack's when empty). Throws `notFound` when the pack
    /// has no route analyses.
    func compareAgreement(flightId: String, timestamp: String, models: [String]) async throws -> CompareAgreement
    /// Point-inspector rows for the full-screen Explore view (#963). Throws
    /// `notFound` on a server or pack without them; the view then falls back
    /// to the chip readout.
    func inspectorRows(flightId: String, timestamp: String) async throws -> InspectorRows
    func skewtImage(flightId: String, timestamp: String, icao: String, model: String) async throws -> Data
    func grametImage(flightId: String, timestamp: String) async throws -> Data
    /// GRAMET for a pack (#799): the PDF (`%PDF` magic), or a PNG for packs
    /// stored before the PDF switch. The caching layer keeps it in the pack dir.
    func grametDocument(flightId: String, timestamp: String) async throws -> Data
    /// One surface chart's bytes (#799), from the pack's `charts` manifest. A
    /// 410 (`APIError.serverError(410, …)`) means the server evicted it. The
    /// caching layer serves and fills the shared on-disk chart cache.
    func chartImage(_ chart: PackChart) async throws -> Data
    /// Route overlay for one chart source (#799), keyed by chart type.
    func chartOverlay(flightId: String, timestamp: String, source: PackChartSource) async throws -> ChartOverlay
    func soundingProfile(flightId: String, timestamp: String, pointIndex: Int, model: String) async throws -> SoundingProfileResponse
    func refreshStream(flightId: String, source: RefreshSource) async -> AsyncThrowingStream<RefreshEvent, Error>
    func refreshStatus(flightId: String) async throws -> RefreshStatusResponse
    /// Flights whose briefing is currently queued/refreshing server-side, for the
    /// live flight-list "Updating…" indicator. Online-only.
    func activeRefreshes() async throws -> [ActiveRefreshResponse]

    // Debrief (post-flight judgement on a past flight, owner-only)
    /// Load a flight's debrief. Throws `APIError.notFound` (404) when none exists.
    func fetchDebrief(flightId: String) async throws -> DebriefResponse
    /// Insert or update a flight's debrief.
    func upsertDebrief(flightId: String, request: DebriefRequest) async throws -> DebriefResponse
    /// Remove a flight's debrief. Idempotent.
    func deleteDebrief(flightId: String) async throws
    /// The post-flight report (#1023): headline, detail lines, questions with
    /// their answers. Built by the server on each call.
    func debriefReport(flightId: String) async throws -> DebriefReport
    /// Store answers (#1023); the server folds them into the debrief (flown)
    /// and returns the rebuilt report.
    func saveDebriefAnswers(flightId: String, request: DebriefAnswersRequest) async throws -> DebriefReport

    // Digest feedback (👍/👎 on the AI digest)
    /// Submit a thumb rating (+ optional comment) for a briefing pack's digest.
    func submitDigestFeedback(_ request: DigestFeedbackRequest) async throws
    /// Submit a thumb rating (+ optional comment) for the Observed highlight (#697).
    func submitHighlightFeedback(_ request: HighlightFeedbackRequest) async throws
    /// Submit categorized free-text feedback (the web help page's twin).
    func submitGeneralFeedback(_ request: GeneralFeedbackRequest) async throws
}

extension BriefingRepository {
    /// Default in-app manual refresh (source = "user"), so existing call sites
    /// that don't name a source stay unchanged; Siri passes `.siri` explicitly.
    func refreshStream(flightId: String) async -> AsyncThrowingStream<RefreshEvent, Error> {
        await refreshStream(flightId: flightId, source: .manual)
    }

    /// Charts and GRAMET (#799) are only served by the online/caching layers;
    /// fixtures and test fakes that don't stub them report "not available".
    func grametDocument(flightId: String, timestamp: String) async throws -> Data {
        throw APIError.notFound
    }

    /// The airport Days view (#1158) is only served online.
    func airportDays(icao: String) async throws -> AirportDaysResponse { throw APIError.notFound }
    /// The 3D Synoptic files (#1088) are only served online; fixtures and test fakes say so.
    func atmos3dManifest(model: String) async throws -> Atmos3DManifest { throw APIError.notFound }
    func atmos3dStep(model: String, initTime: String, hour: Int) async throws -> Data { throw APIError.notFound }
    func atmos3dBasemap() async throws -> Data { throw APIError.notFound }
    func route3d(flightId: String, timestamp: String) async throws -> A3DRoute3D { throw APIError.notFound }

    func chartImage(_ chart: PackChart) async throws -> Data {
        throw APIError.notFound
    }

    /// The debrief report (#1024) is served by the online/caching layers;
    /// test fakes that don't stub it report "no report".
    func debriefReport(flightId: String) async throws -> DebriefReport {
        throw APIError.notFound
    }

    func saveDebriefAnswers(flightId: String, request: DebriefAnswersRequest) async throws -> DebriefReport {
        throw APIError.notFound
    }

    func chartOverlay(flightId: String, timestamp: String, source: PackChartSource) async throws -> ChartOverlay {
        throw APIError.notFound
    }

    /// Compare agreement (#1044) is served by the online/caching layers; test
    /// fakes that don't stub it report "not available".
    func compareAgreement(flightId: String, timestamp: String, models: [String]) async throws -> CompareAgreement {
        throw APIError.notFound
    }

    /// Inspector rows (#963): served by the online/caching layers only.
    func inspectorRows(flightId: String, timestamp: String) async throws -> InspectorRows {
        throw APIError.notFound
    }

    /// Repositories with no notion of a fetch source (fixtures, test fakes)
    /// serve the tagged fetch as the plain one.
    func liveLayer(flightId: String, source: String?) async throws -> LiveLayerResponse {
        try await liveLayer(flightId: flightId)
    }
}

/// Online-only implementation — every call hits the API.
extension BriefingRepository {
    /// Sources with no capped list (fixtures, test mocks) serve the full one.
    func flightList(pastLimit: Int) async throws -> FlightListPage {
        FlightListPage(flights: try await flights(), pastTotal: nil)
    }
}

final class OnlineBriefingRepository: BriefingRepository {
    private let client: APIClient

    init(client: APIClient) {
        self.client = client
    }

    func flights() async throws -> [FlightResponse] {
        try await client.request("/api/flights")
    }

    func flightList(pastLimit: Int) async throws -> FlightListPage {
        let (flights, http): ([FlightResponse], HTTPURLResponse) =
            try await client.requestURLWithResponse("/api/flights?past_limit=\(pastLimit)")
        let total = http.value(forHTTPHeaderField: "X-Past-Total").flatMap { Int($0) }
        return FlightListPage(flights: flights, pastTotal: total)
    }

    func flight(id: String) async throws -> FlightResponse {
        try await client.request("/api/flights/\(id)")
    }

    func createFlight(_ request: CreateFlightRequest) async throws -> FlightResponse {
        let body = try JSONEncoder.weatherBrief.encode(request)
        return try await client.request("/api/flights", method: "POST", body: body)
    }

    func updateFlight(flightId: String, request: UpdateFlightRequest) async throws -> UpdateFlightResponse {
        let body = try JSONEncoder.weatherBrief.encode(request)
        // Server returns the updated flight plus an invalidation hint describing
        // how much of the briefing the edit invalidated.
        return try await client.request("/api/flights/\(flightId)", method: "PATCH", body: body)
    }

    func moveFlight(flightId: String, request: MoveFlightRequest) async throws -> FlightResponse {
        let body = try JSONEncoder.weatherBrief.encode(request)
        return try await client.request("/api/flights/\(flightId)/move", method: "POST", body: body)
    }

    func triggerRefresh(flightId: String) async throws {
        // `requestDataURL` (not `requestData`) so the `?source=` query survives:
        // `appendingPathComponent` would percent-encode the `?` into the path.
        _ = try await client.requestDataURL(
            "/api/flights/\(flightId)/packs/refresh?source=\(RefreshSource.manual.rawValue)",
            method: "POST"
        )
    }

    func deleteFlight(id: String) async throws {
        try await client.requestVoid("/api/flights/\(id)")
    }

    func bulkDeleteFlights(ids: [String]) async throws -> BulkDeleteResponse {
        try await BulkDeleteResponse.sendChunked(ids: ids) { chunk in
            let body = try JSONEncoder.weatherBrief.encode(BulkDeleteRequest(ids: chunk))
            return try await client.request("/api/flights/bulk-delete", method: "POST", body: body)
        }
    }

    func aircraft() async throws -> [AircraftResponse] {
        try await client.request("/api/aircraft")
    }

    func profiles() async throws -> [ProfileResponse] {
        try await client.request("/api/user/profiles")
    }

    func usageSummary() async throws -> UsageSummaryResponse {
        try await client.request("/api/user/usage")
    }

    func searchAircraftTypes(_ query: String) async throws -> [AircraftTypeResponse] {
        return try await client.requestURL("/api/aircraft/types?q=\(Self.queryValueEncoded(query))")
    }

    func createAircraft(_ request: CreateAircraftRequest) async throws -> AircraftResponse {
        let body = try JSONEncoder.weatherBrief.encode(request)
        return try await client.request("/api/aircraft", method: "POST", body: body)
    }

    func updateAircraft(id: Int, request: UpdateAircraftRequest) async throws -> AircraftResponse {
        let body = try JSONEncoder.weatherBrief.encode(request)
        return try await client.request("/api/aircraft/\(id)", method: "PUT", body: body)
    }

    func deleteAircraft(id: Int) async throws {
        try await client.requestVoid("/api/aircraft/\(id)", method: "DELETE")
    }

    func parseFpl(_ text: String) async throws -> ParseFplResponse {
        let body = try JSONEncoder.weatherBrief.encode(ParseFplRequest(fplText: text))
        return try await client.request("/api/flights/parse-fpl", method: "POST", body: body)
    }

    func interpretRoute(rawRoute: String) async throws -> InterpretRouteResponse {
        let body = try JSONEncoder.weatherBrief.encode(InterpretRouteRequest(rawRoute: rawRoute))
        return try await client.request("/api/flights/interpret-route", method: "POST", body: body)
    }

    func routeDistance(waypoints: [String]) async throws -> RouteDistanceResponse {
        let body = try JSONEncoder.weatherBrief.encode(RouteDistanceRequest(waypoints: waypoints))
        return try await client.request("/api/flights/route-distance", method: "POST", body: body)
    }

    func durationEstimate(_ request: DurationEstimateRequest) async throws -> DurationEstimateResponse {
        let body = try JSONEncoder.weatherBrief.encode(request)
        return try await client.request("/api/flights/duration-estimate", method: "POST", body: body)
    }

    func aircraftPresets(icaoType: String, cruiseSpeedKt: Int?) async throws -> AircraftPresetsResponse {
        var path = "/api/aircraft/presets?icao_type=\(Self.queryValueEncoded(icaoType))"
        if let cruiseSpeedKt { path += "&cruise_speed_kt=\(cruiseSpeedKt)" }
        return try await client.requestURL(path)
    }

    func autorouterRoutes(limit: Int) async throws -> [AutorouterRoute] {
        let response: AutorouterRoutesResponse = try await client.requestURL(
            "/api/flights/autorouter-routes?limit=\(limit)"
        )
        return response.routes
    }

    func autorouterLinkURL(scheme: String) async throws -> URL {
        let body = try JSONEncoder.weatherBrief.encode(AutorouterLinkTicketRequest(scheme: scheme))
        let response: AutorouterLinkTicketResponse = try await client.request(
            "/autorouter/link-ticket", method: "POST", body: body
        )
        guard let url = URL(string: response.url) else { throw APIError.networkError(URLError(.badURL)) }
        return url
    }

    func completeAutorouterLink(code: String) async throws {
        let body = try JSONEncoder.weatherBrief.encode(AutorouterLinkCompleteRequest(code: code))
        _ = try await client.requestData("/autorouter/link-complete", method: "POST", body: body)
    }

    func unlinkAutorouter() async throws {
        _ = try await client.requestData("/autorouter/unlink", method: "POST")
    }

    func packs(flightId: String) async throws -> [PackMetaResponse] {
        try await client.request("/api/flights/\(flightId)/packs")
    }

    func latestPack(flightId: String) async throws -> PackMetaResponse {
        try await client.request("/api/flights/\(flightId)/packs/latest")
    }

    func liveLayer(flightId: String) async throws -> LiveLayerResponse {
        try await liveLayer(flightId: flightId, source: nil)
    }

    func liveLayer(flightId: String, source: String?) async throws -> LiveLayerResponse {
        // `?source=push` lets the server count opens of live-alert pushes
        // (#754): a one-off fetch, so it may show in the request log.
        if let source {
            return try await client.requestURL("/api/flights/\(flightId)/live?source=\(Self.queryValueEncoded(source))")
        }
        // Polled every 5 min on flight day — keep it out of the request log.
        return try await client.request("/api/flights/\(flightId)/live", quietLog: true)
    }

    func postLivePosition(flightId: String, request: LivePositionRequest) async throws -> LivePositionResult {
        let body = try JSONEncoder.weatherBrief.encode(request)
        // Sent with every live poll while tracking — keep it out of the request log.
        return try await client.request("/api/flights/\(flightId)/live/position", method: "POST", body: body, quietLog: true)
    }

    func flightByShareCode(_ code: String) async throws -> FlightResponse {
        // The code is validated client-side before we get here (deep-link parse),
        // but percent-encode it anyway so it's a single opaque path segment.
        try await client.requestURL("/api/flights/by-share/\(Self.queryValueEncoded(code))")
    }

    func subscribeFlight(id: String) async throws {
        _ = try await client.requestData("/api/flights/\(id)/subscribe", method: "POST")
    }

    func unsubscribeFlight(id: String) async throws {
        try await client.requestVoid("/api/flights/\(id)/subscribe")
    }

    func airportWeather(icao: String, day: Int, hour: Int) async throws -> AirportWeatherResponse {
        let code = Self.queryValueEncoded(icao)
        return try await client.requestURL("/api/maps/airport-weather?icao=\(code)&day=\(day)&hour=\(hour)")
    }

    func forecastMap(day: Int, hour: Int) async throws -> ForecastMapResponse {
        // Decode with a plain decoder (NOT weatherBrief): `.convertFromSnakeCase`
        // would rewrite the `agreement`/`models` dictionary keys. See
        // `ForecastMapResponse.decode(from:)`.
        let data = try await client.requestDataURL("/api/maps/forecast?day=\(day)&hour=\(hour)")
        do {
            return try ForecastMapResponse.decode(from: data)
        } catch {
            throw APIError.decodingError(error)
        }
    }

    func forecastDays() async throws -> ForecastDaysResponse {
        try await client.request("/api/maps/forecast/days")
    }

    func airportDays(icao: String) async throws -> AirportDaysResponse {
        let data = try await client.requestDataURL("/api/maps/airport-days?icao=\(Self.queryValueEncoded(icao))")
        do {
            return try AirportDaysResponse.decode(from: data)
        } catch {
            throw APIError.decodingError(error)
        }
    }

    func atmos3dManifest(model: String) async throws -> Atmos3DManifest {
        // Plain decoder: the manifest's keys (`init`, `built_at`) are mapped by CodingKeys.
        let data = try await client.requestDataURL("/api/atmos3d/manifest?model=\(Self.queryValueEncoded(model))")
        do {
            return try JSONDecoder().decode(Atmos3DManifest.self, from: data)
        } catch {
            throw APIError.decodingError(error)
        }
    }

    func atmos3dStep(model: String, initTime: String, hour: Int) async throws -> Data {
        try await client.requestDataURL(
            "/api/atmos3d/step?model=\(Self.queryValueEncoded(model))&init=\(Self.queryValueEncoded(initTime))&hour=\(hour)")
    }

    func atmos3dBasemap() async throws -> Data {
        try await client.requestDataURL("/geo/atmos3d-basemap.json")
    }

    func route3d(flightId: String, timestamp: String) async throws -> A3DRoute3D {
        // Plain decoder: the payload's keys are mapped by CodingKeys, samples are arrays.
        let data = try await client.requestData("/api/flights/\(flightId)/packs/\(timestamp)/route-3d")
        do {
            return try JSONDecoder().decode(A3DRoute3D.self, from: data)
        } catch {
            throw APIError.decodingError(error)
        }
    }

    func historicalMap(at: Date, lead: Int) async throws -> HistoricalMapResponse {
        // Plain decoder, like `forecastMap`: the payload's dictionary keys must
        // survive verbatim. See `HistoricalMapResponse.decode(from:)`.
        let iso = Self.utcInstantFormatter.string(from: at)
        let data = try await client.requestDataURL(
            "/api/maps/historical?at=\(Self.queryValueEncoded(iso))&lead=\(lead)")
        do {
            return try HistoricalMapResponse.decode(from: data)
        } catch {
            throw APIError.decodingError(error)
        }
    }

    func historicalRange() async throws -> HistoricalRangeResponse {
        try await client.request("/api/maps/historical/range")
    }

    func nowAirportCard(icao: String) async throws -> AirportObservation? {
        let path = icao.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? icao
        do {
            let card: AirportObservation = try await client.request("/api/maps/now/airports/\(path)")
            return card
        } catch APIError.notFound {
            return nil
        }
    }

    func nowMap() async throws -> HistoricalMapResponse {
        // Plain decoder, like `historicalMap`: the same airport shape.
        let data = try await client.requestDataURL("/api/maps/now")
        do {
            return try HistoricalMapResponse.decode(from: data)
        } catch {
            throw APIError.decodingError(error)
        }
    }

    func observedFrames(source: String) async throws -> ObservedFramesResponse {
        try await client.request("/api/observed/frames/\(source)")
    }

    func observedImageryStatus() async throws -> ObservedImageryStatusResponse {
        try await client.request("/api/observed/status")
    }

    func observedTile(path: String) async throws -> Data {
        // Quiet: a map pan requests dozens of tiles.
        try await client.requestData(path, quietLog: true)
    }

    func observedCellFrames() async throws -> CellFramesResponse {
        try await client.request("/api/observed/cells/frames")
    }

    func observedCellDisplay(path: String) async throws -> CellDisplay {
        // `requestDataURL` so the `?south=…` box survives (`requestData`
        // percent-encodes the `?` into the path).
        let data = try await client.requestDataURL(path)
        do {
            return try JSONDecoder.weatherBrief.decode(CellDisplay.self, from: data)
        } catch {
            throw APIError.decodingError(error)
        }
    }

    func observedFlashes(path: String) async throws -> ObservedFlashesResponse {
        // `requestURL` so the box query survives (`request` would percent-encode
        // the `?` into the path).
        try await client.requestURL(path)
    }

    /// `2026-09-28T14:30:00Z` — explicit UTC so the server never reads a naive time.
    private static let utcInstantFormatter: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        f.timeZone = TimeZone(identifier: "UTC")
        return f
    }()

    func frequentAirports() async throws -> FrequentAirportsResponse {
        try await client.request("/api/flights/frequent-airports")
    }

    func pastArchive(_ query: [URLQueryItem]) async throws -> PastArchiveResponse {
        var components = URLComponents()
        components.path = "/api/flights/archive"
        components.queryItems = query
        // `+` is legal in a query but read as a space by the server: encode it.
        let encoded = components.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        return try await client.requestURL("/api/flights/archive" + (encoded.map { "?\($0)" } ?? ""))
    }

    func advisories(flightId: String, timestamp: String) async throws -> AdvisoriesResponse {
        try await client.request("/api/flights/\(flightId)/packs/\(timestamp)/advisories")
    }

    func advisoryDetail(flightId: String, timestamp: String, advisoryId: String) async throws -> AdvisoryDetailResponse {
        // Pass the RAW timestamp: `client.request` → `requestData` builds the URL
        // with `appendingPathComponent`, which already percent-encodes the segment
        // (`:` → `%3A`). Pre-encoding here would double-encode (`%3A` → `%253A`),
        // and the server's `fromisoformat` would 500 on the still-encoded string.
        // Matches `advisories` above. (The `requestDataURL`/`requestURL` variants —
        // e.g. `recalculateAdvisories` — do NOT re-encode, so those DO pre-encode.)
        return try await client.request("/api/flights/\(flightId)/packs/\(timestamp)/advisories/\(advisoryId)/detail")
    }

    func recalculateAdvisories(flightId: String, timestamp: String, cruiseAltitudeFt: Int?) async throws {
        let encodedTimestamp = timestamp.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? timestamp
        var path = "/api/flights/\(flightId)/packs/\(encodedTimestamp)/advisories/recalculate"
        if let cruiseAltitudeFt {
            path += "?cruise_altitude_ft=\(cruiseAltitudeFt)"
        }
        _ = try await client.requestDataURL(path, method: "POST")
    }

    // NOTE: the timing endpoints pass the RAW timestamp. `client.request` /
    // `client.requestData` build the URL with `appendingPathComponent`, which
    // already percent-encodes the path segment (`:` → `%3A`). Pre-encoding first
    // double-encoded it (`%3A` → `%253A`); the server then received a literal
    // `%3A`, `datetime.fromisoformat` raised `ValueError`, and every poll got a
    // 500 → the panel stayed hidden. Matches `advisories`/`snapshot`.
    func timeOptions(flightId: String, timestamp: String) async throws -> TimeOptionsResponse {
        try await client.request("/api/flights/\(flightId)/packs/\(timestamp)/time-options")
    }

    func confirmTimeOption(flightId: String, timestamp: String, departureTime: String) async throws {
        let body = try JSONEncoder.weatherBrief.encode(ConfirmTimeOptionRequest(departureTime: departureTime))
        _ = try await client.requestData("/api/flights/\(flightId)/packs/\(timestamp)/time-options/confirm",
                                         method: "POST", body: body)
    }

    func rescanTimeOptions(flightId: String, timestamp: String) async throws {
        _ = try await client.requestData("/api/flights/\(flightId)/packs/\(timestamp)/time-options/rescan",
                                         method: "POST")
    }

    func digest(flightId: String, timestamp: String) async throws -> DigestResponse {
        try await client.request("/api/flights/\(flightId)/packs/\(timestamp)/digest/json")
    }

    func snapshot(flightId: String, timestamp: String) async throws -> SnapshotResponse {
        try await client.request("/api/flights/\(flightId)/packs/\(timestamp)/snapshot")
    }

    func routeAnalyses(flightId: String, timestamp: String) async throws -> RouteAnalysesResponse {
        try await client.request("/api/flights/\(flightId)/packs/\(timestamp)/route-analyses")
    }

    func elevation(flightId: String, timestamp: String) async throws -> ElevationResponse {
        try await client.request("/api/flights/\(flightId)/packs/\(timestamp)/elevation")
    }

    func routeFronts(flightId: String, timestamp: String) async throws -> RouteFrontsResponse {
        try await client.request("/api/flights/\(flightId)/packs/\(timestamp)/route-fronts")
    }

    func compareAgreement(flightId: String, timestamp: String, models: [String]) async throws -> CompareAgreement {
        // Plain decoder: see `CompareAgreement.decode(from:)`.
        try CompareAgreement.decode(from: await client.requestDataURL(
            CompareAgreement.path(flightId: flightId, timestamp: timestamp, models: models)))
    }

    func inspectorRows(flightId: String, timestamp: String) async throws -> InspectorRows {
        // Plain decoder: see `InspectorRows.decode(from:)`.
        try InspectorRows.decode(from: await client.requestDataURL(
            InspectorRows.path(flightId: flightId, timestamp: timestamp)))
    }

    func skewtImage(flightId: String, timestamp: String, icao: String, model: String) async throws -> Data {
        try await client.requestData("/api/flights/\(flightId)/packs/\(timestamp)/skewt/\(icao)/\(model)")
    }

    func grametImage(flightId: String, timestamp: String) async throws -> Data {
        try await client.requestData("/api/flights/\(flightId)/packs/\(timestamp)/gramet.png")
    }

    func grametDocument(flightId: String, timestamp: String) async throws -> Data {
        // Raw timestamp: `requestData` percent-encodes the path segment itself.
        try await client.requestData("/api/flights/\(flightId)/packs/\(timestamp)/gramet")
    }

    func chartImage(_ chart: PackChart) async throws -> Data {
        // The manifest URL is already percent-encoded and may carry `?w=…`, so
        // it goes through `requestDataURL` (which keeps both as they are).
        try await client.requestDataURL(chart.url)
    }

    func chartOverlay(flightId: String, timestamp: String, source: PackChartSource) async throws -> ChartOverlay {
        let data = try await client.requestDataURL(source.overlayUrl)
        do {
            // Plain decoder: the keys are chart types, not snake_case fields.
            return try JSONDecoder().decode(ChartOverlay.self, from: data)
        } catch {
            throw APIError.decodingError(error)
        }
    }

    func soundingProfile(flightId: String, timestamp: String, pointIndex: Int, model: String) async throws -> SoundingProfileResponse {
        try await client.request("/api/flights/\(flightId)/packs/\(timestamp)/sounding-profile/\(pointIndex)/\(model)")
    }

    func refreshStream(flightId: String, source: RefreshSource) async -> AsyncThrowingStream<RefreshEvent, Error> {
        await client.streamSSE("/api/flights/\(flightId)/packs/refresh/stream?source=\(source.rawValue)")
    }

    func refreshStatus(flightId: String) async throws -> RefreshStatusResponse {
        try await client.request("/api/flights/\(flightId)/packs/refresh/status")
    }

    func activeRefreshes() async throws -> [ActiveRefreshResponse] {
        // Polled every 5s while the list is visible — suppress its request log
        // so it doesn't flood the console.
        try await client.request("/api/refresh/active", quietLog: true)
    }

    func fetchDebrief(flightId: String) async throws -> DebriefResponse {
        try await client.request("/api/flights/\(flightId)/debrief")
    }

    func upsertDebrief(flightId: String, request: DebriefRequest) async throws -> DebriefResponse {
        // Plain-encoded body so the `outcomes` tag-id keys aren't snake-cased.
        let body = try request.encoded()
        return try await client.request("/api/flights/\(flightId)/debrief", method: "PUT", body: body)
    }

    func deleteDebrief(flightId: String) async throws {
        try await client.requestVoid("/api/flights/\(flightId)/debrief")
    }

    func debriefReport(flightId: String) async throws -> DebriefReport {
        try await client.request("/api/flights/\(flightId)/debrief/report")
    }

    func saveDebriefAnswers(flightId: String, request: DebriefAnswersRequest) async throws -> DebriefReport {
        let body = try JSONEncoder.weatherBrief.encode(request)
        return try await client.request("/api/flights/\(flightId)/debrief/answers", method: "PUT", body: body)
    }

    func submitDigestFeedback(_ request: DigestFeedbackRequest) async throws {
        let body = try JSONEncoder.weatherBrief.encode(request)
        _ = try await client.requestData("/api/feedback", method: "POST", body: body)
    }

    func submitHighlightFeedback(_ request: HighlightFeedbackRequest) async throws {
        let body = try JSONEncoder.weatherBrief.encode(request)
        _ = try await client.requestData("/api/feedback", method: "POST", body: body)
    }

    func submitGeneralFeedback(_ request: GeneralFeedbackRequest) async throws {
        let body = try JSONEncoder.weatherBrief.encode(request)
        _ = try await client.requestData("/api/feedback", method: "POST", body: body)
    }

    /// Percent-encode a query *value*. `.urlQueryAllowed` permits the `& = + ? #`
    /// delimiters (legal in a query as a whole), so encoding a value with it
    /// leaves those intact and allows parameter injection from free-text input.
    /// Remove them from the allowed set so the value is a single opaque token.
    static func queryValueEncoded(_ value: String) -> String {
        var allowed = CharacterSet.urlQueryAllowed
        allowed.remove(charactersIn: "&=+?#")
        return value.addingPercentEncoding(withAllowedCharacters: allowed) ?? value
    }
}

// MARK: - Trips (#602, iOS port #607)

/// Trip endpoints live on their own protocol (`TripRepository`) rather than on
/// `BriefingRepository`, which is already ~40 methods — but the conformance sits
/// in this file because `client` is `private` and Swift only extends private
/// access to same-file extensions.
extension OnlineBriefingRepository: TripRepository {
    func trips() async throws -> [TripResponse] {
        try await client.request("/api/trips")
    }

    func trip(id: String) async throws -> TripResponse {
        try await client.request("/api/trips/\(id)")
    }

    func createTrip(flightIds: [String], name: String?) async throws -> TripResponse {
        let body = try JSONEncoder.weatherBrief.encode(
            CreateTripRequest(name: name, flightIds: flightIds)
        )
        return try await client.request("/api/trips", method: "POST", body: body)
    }

    func addTripLegs(tripId: String, flightIds: [String]) async throws -> TripResponse {
        let body = try JSONEncoder.weatherBrief.encode(AddTripLegsRequest(flightIds: flightIds))
        return try await client.request("/api/trips/\(tripId)/legs", method: "POST", body: body)
    }

    func removeTripLeg(tripId: String, flightId: String) async throws {
        try await client.requestVoid("/api/trips/\(tripId)/legs/\(flightId)")
    }

    func updateTrip(tripId: String, request: UpdateTripRequest) async throws -> TripResponse {
        let body = try JSONEncoder.weatherBrief.encode(request)
        return try await client.request("/api/trips/\(tripId)", method: "PATCH", body: body)
    }

    func deleteTrip(tripId: String) async throws {
        try await client.requestVoid("/api/trips/\(tripId)")
    }

    func refreshTrip(tripId: String) async throws -> TripRefreshStatus {
        try await client.request("/api/trips/\(tripId)/refresh", method: "POST")
    }

    func tripRefreshStatus(tripId: String) async throws -> TripRefreshStatus {
        // `quietLog`: polled every 5s while a chain runs, like the active-refresh
        // poll, and it would otherwise flood the console.
        try await client.request("/api/trips/\(tripId)/refresh/status", quietLog: true)
    }

    func tripAiSummary(tripId: String) async throws -> TripAiSummaryResponse {
        try await client.request("/api/trips/\(tripId)/ai-summary", method: "POST")
    }

    func tripByShareCode(_ code: String) async throws -> TripResponse {
        try await client.request("/api/trips/by-share/\(code)")
    }

    func subscribeTrip(tripId: String) async throws -> TripSubscribeResponse {
        try await client.request("/api/trips/\(tripId)/subscribe", method: "POST")
    }

    func unsubscribeTrip(tripId: String) async throws -> TripSubscribeResponse {
        try await client.request("/api/trips/\(tripId)/subscribe", method: "DELETE")
    }
}
