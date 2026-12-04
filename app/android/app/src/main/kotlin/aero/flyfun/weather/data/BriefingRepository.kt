package aero.flyfun.weather.data

import aero.flyfun.weather.model.*
import aero.flyfun.weather.model.rules.LatLonBox
import kotlinx.coroutines.flow.Flow

/**
 * The flight list with its past section capped: every future and recent flight, the newest
 * `pastLimit` past ones, and the full past count (`X-Past-Total`; null when the source can't
 * say, e.g. the offline cache).
 */
data class FlightListPage(val flights: List<FlightResponse>, val pastTotal: Int?)

/**
 * Abstraction for flight and briefing data access.
 * Mirrors `BriefingRepository` on iOS, enabling transparent offline caching
 * ([CachingBriefingRepository]) and deterministic UI-test fixtures ([FixtureBriefingRepository]).
 */
interface BriefingRepository {
    // Flights
    /** Every flight, past ones included; the list screen uses [listFlightsPage]. */
    suspend fun listFlights(): List<FlightResponse>

    /**
     * The list screen's load: past capped at [pastLimit] (the Past screen pages the rest from
     * the archive), so a refresh doesn't download the history. Sources without a capped list
     * (fixtures) serve the full one.
     */
    suspend fun listFlightsPage(pastLimit: Int): FlightListPage = FlightListPage(listFlights(), null)
    suspend fun getFlight(id: String): FlightResponse
    suspend fun createFlight(req: CreateFlightRequest): FlightResponse
    suspend fun updateFlight(id: String, req: UpdateFlightRequest): UpdateFlightResponse
    suspend fun deleteFlight(id: String)
    suspend fun bulkDeleteFlights(ids: List<String>): BulkDeleteResponse
    suspend fun moveFlight(id: String, req: MoveFlightRequest): FlightResponse
    suspend fun parseFpl(fplText: String): ParseFplResponse
    suspend fun interpretRoute(rawRoute: String): InterpretRouteResponse
    suspend fun routeDistance(waypoints: List<String>): RouteDistanceResponse
    suspend fun durationEstimate(req: DurationEstimateRequest): DurationEstimateResponse
    suspend fun aircraftPresets(icaoType: String, cruiseSpeedKt: Int?): PerformancePresetsResponse
    suspend fun fetchAutorouterRoutes(limit: Int = 25): AutorouterRoutesResponse
    /** Past flights finder (#1032): online-only, every filter and count is the server's. */
    suspend fun pastArchive(query: List<Pair<String, String>>): PastArchiveResponse

    // Pack metadata
    suspend fun listPacks(flightId: String): List<PackMetaResponse>
    suspend fun latestPack(flightId: String): PackMetaResponse
    suspend fun freshness(flightId: String): DataStatus

    // Pack data (per flightId + timestamp)
    suspend fun advisories(flightId: String, timestamp: String): AdvisoriesResponse
    suspend fun altAdvisories(flightId: String, timestamp: String): AdvisoriesResponse
    suspend fun recalculateAdvisories(flightId: String, timestamp: String): AdvisoriesResponse
    suspend fun recalculateAltAdvisories(flightId: String, timestamp: String): AdvisoriesResponse
    suspend fun advisoryDetail(
        flightId: String,
        timestamp: String,
        advisoryId: String,
        alt: Boolean = false,
    ): AdvisoryDetailResponse
    suspend fun alternates(flightId: String, timestamp: String): AlternatesResponse
    suspend fun digest(flightId: String, timestamp: String): DigestResponse
    suspend fun snapshot(flightId: String, timestamp: String): SnapshotResponse
    suspend fun routeAnalyses(flightId: String, timestamp: String): RouteAnalysesResponse
    suspend fun elevation(flightId: String, timestamp: String): ElevationResponse

    /** The experimental front-detection artifact (#196), or null when the pack
     *  has none (the "Auto Front Detection" preference was off). */
    suspend fun routeFronts(flightId: String, timestamp: String): RouteFrontsResponse? = null
    suspend fun soundingProfile(
        flightId: String,
        timestamp: String,
        pointIndex: Int,
        model: String,
    ): SoundingProfileResponse

    /**
     * Cross-section compare mode (#1044): the server's model agreement for this pack and model
     * set. Not found by default, for repositories with no compare (the mode then says so).
     */
    suspend fun compareAgreement(flightId: String, timestamp: String, models: List<String>): CompareAgreement =
        throw ApiError.NotFound

    /**
     * Point-inspector rows for the full-screen Explore view (#963). Not found by default
     * (and from servers before #963): Explore then falls back to the chip readout.
     */
    suspend fun inspectorRows(flightId: String, timestamp: String): InspectorRows =
        throw ApiError.NotFound

    suspend fun gramet(flightId: String, timestamp: String): ByteArray
    suspend fun skewT(flightId: String, timestamp: String, icao: String, model: String): ByteArray
    suspend fun routeSkewT(flightId: String, timestamp: String, pointIndex: Int, model: String): ByteArray
    suspend fun chartImage(chart: PackChart): ByteArray
    suspend fun chartOverlay(urlPath: String, flightId: String, timestamp: String, source: String): ChartOverlay

    // Live observation layer
    suspend fun liveLayer(flightId: String): LiveLayerResponse

    // Refresh
    suspend fun triggerRefresh(flightId: String, force: Boolean = false): RefreshStatusResponse
    suspend fun refreshStatus(flightId: String): ActiveRefreshResponse
    suspend fun activeRefreshes(): Map<String, ActiveRefreshResponse>
    fun refreshPack(flightId: String, force: Boolean = false, notifyEmail: Boolean = false): Flow<RefreshEvent>

    // Timing scenarios (flexible departure): per briefing pack. Rescan and confirm only queue
    // the work (202); poll [timeOptions] for the result.
    suspend fun timeOptions(flightId: String, timestamp: String): TimeOptionsResponse
    suspend fun rescanTimeOptions(flightId: String, timestamp: String)
    suspend fun confirmTimeOption(flightId: String, timestamp: String, departureTime: String)

    // Observed imagery (radar / cloud tops / lightning / storm cells)
    suspend fun observedStatus(): ObservedImageryStatusResponse
    suspend fun observedFrames(source: String): ObservedFramesResponse
    suspend fun observedFlashes(box: LatLonBox): ObservedFlashesResponse
    suspend fun cellFrames(): CellFramesResponse
    suspend fun observedCellDisplay(key: String, box: LatLonBox?): CellDisplay

    // Debrief
    suspend fun debrief(flightId: String): DebriefResponse
    suspend fun saveDebrief(flightId: String, req: DebriefRequest): DebriefResponse
    suspend fun deleteDebrief(flightId: String)
    /** The post-flight report (#1023, #1024). */
    suspend fun debriefReport(flightId: String): DebriefReport
    suspend fun saveDebriefAnswers(flightId: String, req: DebriefAnswersRequest): DebriefReport

    // Shared flight / trip links
    suspend fun resolveSharedFlight(code: String): FlightResponse
    suspend fun subscribeToSharedFlight(code: String): FlightResponse
    suspend fun unsubscribeFromFlight(flightId: String)
    suspend fun resolveSharedTrip(code: String): TripResponse
    suspend fun subscribeToSharedTrip(code: String): TripSubscribeResponse
    suspend fun unsubscribeFromTrip(tripId: String)

    // Convenience aliases used by ViewModels
    suspend fun fetchFlights(): List<FlightResponse> = listFlights()

    suspend fun createFlightShare(flightId: String): SharedFlightCodeResponse {
        val flight = getFlight(flightId)
        val code = flight.shareCode ?: flightId.take(8)
        return SharedFlightCodeResponse(
            code = code,
            shareUrl = "https://weather.flyfun.aero/s/$code",
        )
    }

    suspend fun previewSharedFlight(code: String): SharedFlightPreview {
        val flight = resolveSharedFlight(code)
        return SharedFlightPreview(
            code = code,
            flight = flight,
            sharedBy = flight.ownerDisplayName,
        )
    }

    suspend fun acceptSharedFlight(code: String): FlightResponse = subscribeToSharedFlight(code)

    suspend fun copySharedFlight(code: String): FlightResponse = subscribeToSharedFlight(code)
}

/**
 * Pure network implementation of [BriefingRepository] delegating directly to [ApiClient].
 */
open class OnlineBriefingRepository(
    val api: ApiClient,
) : BriefingRepository {

    override suspend fun listFlights(): List<FlightResponse> = api.listFlights()

    override suspend fun listFlightsPage(pastLimit: Int): FlightListPage = api.listFlightsPage(pastLimit)

    override suspend fun getFlight(id: String): FlightResponse = api.getFlight(id)

    override suspend fun createFlight(req: CreateFlightRequest): FlightResponse = api.createFlight(req)

    override suspend fun updateFlight(id: String, req: UpdateFlightRequest): UpdateFlightResponse =
        api.updateFlight(id, req)

    override suspend fun deleteFlight(id: String) = api.deleteFlight(id)

    override suspend fun bulkDeleteFlights(ids: List<String>): BulkDeleteResponse =
        api.bulkDeleteFlights(ids)

    override suspend fun moveFlight(id: String, req: MoveFlightRequest): FlightResponse =
        api.moveFlight(id, req)

    override suspend fun parseFpl(fplText: String): ParseFplResponse = api.parseFpl(fplText)

    override suspend fun interpretRoute(rawRoute: String): InterpretRouteResponse =
        api.interpretRoute(rawRoute)

    override suspend fun routeDistance(waypoints: List<String>): RouteDistanceResponse =
        api.routeDistance(waypoints)

    override suspend fun durationEstimate(req: DurationEstimateRequest): DurationEstimateResponse =
        api.durationEstimate(req)

    override suspend fun aircraftPresets(icaoType: String, cruiseSpeedKt: Int?): PerformancePresetsResponse =
        api.aircraftPresets(icaoType, cruiseSpeedKt)

    override suspend fun fetchAutorouterRoutes(limit: Int): AutorouterRoutesResponse =
        api.fetchAutorouterRoutes(limit)

    override suspend fun listPacks(flightId: String): List<PackMetaResponse> = api.listPacks(flightId)

    override suspend fun latestPack(flightId: String): PackMetaResponse = api.latestPack(flightId)

    override suspend fun freshness(flightId: String): DataStatus = api.getFreshness(flightId)

    override suspend fun advisories(flightId: String, timestamp: String): AdvisoriesResponse =
        api.getAdvisories(flightId, timestamp, alt = false)

    override suspend fun altAdvisories(flightId: String, timestamp: String): AdvisoriesResponse =
        api.getAdvisories(flightId, timestamp, alt = true)

    override suspend fun recalculateAdvisories(flightId: String, timestamp: String): AdvisoriesResponse =
        api.recalculateAdvisories(flightId, timestamp, alt = false)

    override suspend fun recalculateAltAdvisories(flightId: String, timestamp: String): AdvisoriesResponse =
        api.recalculateAdvisories(flightId, timestamp, alt = true)

    override suspend fun advisoryDetail(
        flightId: String,
        timestamp: String,
        advisoryId: String,
        alt: Boolean,
    ): AdvisoryDetailResponse = api.getAdvisoryDetail(flightId, timestamp, advisoryId, alt)

    override suspend fun alternates(flightId: String, timestamp: String): AlternatesResponse =
        api.getAlternates(flightId, timestamp)

    override suspend fun digest(flightId: String, timestamp: String): DigestResponse =
        api.getDigest(flightId, timestamp)

    override suspend fun snapshot(flightId: String, timestamp: String): SnapshotResponse =
        api.getSnapshot(flightId, timestamp)

    override suspend fun routeAnalyses(flightId: String, timestamp: String): RouteAnalysesResponse =
        api.getRouteAnalyses(flightId, timestamp)

    override suspend fun elevation(flightId: String, timestamp: String): ElevationResponse =
        api.getElevation(flightId, timestamp)

    override suspend fun routeFronts(flightId: String, timestamp: String): RouteFrontsResponse =
        api.getRouteFronts(flightId, timestamp)

    override suspend fun soundingProfile(
        flightId: String,
        timestamp: String,
        pointIndex: Int,
        model: String,
    ): SoundingProfileResponse = api.getSoundingProfile(flightId, timestamp, pointIndex, model)

    override suspend fun compareAgreement(
        flightId: String,
        timestamp: String,
        models: List<String>,
    ): CompareAgreement = api.getCompareAgreement(flightId, timestamp, models)

    override suspend fun inspectorRows(flightId: String, timestamp: String): InspectorRows =
        api.getInspectorRows(flightId, timestamp)

    override suspend fun gramet(flightId: String, timestamp: String): ByteArray =
        api.getGramet(flightId, timestamp)

    override suspend fun skewT(flightId: String, timestamp: String, icao: String, model: String): ByteArray =
        api.getSkewT(flightId, timestamp, icao, model)

    override suspend fun routeSkewT(
        flightId: String,
        timestamp: String,
        pointIndex: Int,
        model: String,
    ): ByteArray = api.getRouteSkewT(flightId, timestamp, pointIndex, model)

    override suspend fun chartImage(chart: PackChart): ByteArray =
        api.getChartImage(chart.url)

    override suspend fun chartOverlay(
        urlPath: String,
        flightId: String,
        timestamp: String,
        source: String,
    ): ChartOverlay = api.getChartOverlay(urlPath)

    override suspend fun liveLayer(flightId: String): LiveLayerResponse =
        api.getLiveLayer(flightId)

    override suspend fun triggerRefresh(flightId: String, force: Boolean): RefreshStatusResponse =
        api.triggerRefresh(flightId, force)

    override suspend fun refreshStatus(flightId: String): ActiveRefreshResponse =
        api.refreshStatus(flightId)

    override suspend fun activeRefreshes(): Map<String, ActiveRefreshResponse> =
        api.activeRefreshes()

    override fun refreshPack(flightId: String, force: Boolean, notifyEmail: Boolean): Flow<RefreshEvent> =
        api.refreshPackStream(flightId, force = force, notifyEmail = notifyEmail)

    override suspend fun timeOptions(flightId: String, timestamp: String): TimeOptionsResponse =
        api.getTimeOptions(flightId, timestamp)

    override suspend fun rescanTimeOptions(flightId: String, timestamp: String) =
        api.rescanTimeOptions(flightId, timestamp)

    override suspend fun confirmTimeOption(flightId: String, timestamp: String, departureTime: String) =
        api.confirmTimeOption(flightId, timestamp, ConfirmTimeOptionRequest(departureTime = departureTime))

    override suspend fun observedStatus(): ObservedImageryStatusResponse =
        api.getObservedStatus()

    override suspend fun observedFrames(source: String): ObservedFramesResponse =
        api.getObservedFrames(source)

    override suspend fun observedFlashes(box: LatLonBox): ObservedFlashesResponse =
        api.getObservedFlashes(box)

    override suspend fun cellFrames(): CellFramesResponse =
        api.getCellFrames()

    override suspend fun observedCellDisplay(key: String, box: LatLonBox?): CellDisplay =
        api.getObservedCellDisplay(key, box)

    override suspend fun debrief(flightId: String): DebriefResponse =
        api.getDebrief(flightId)

    override suspend fun saveDebrief(flightId: String, req: DebriefRequest): DebriefResponse =
        api.saveDebrief(flightId, req)

    override suspend fun deleteDebrief(flightId: String) =
        api.deleteDebrief(flightId)

    override suspend fun debriefReport(flightId: String): DebriefReport =
        api.getDebriefReport(flightId)

    override suspend fun pastArchive(query: List<Pair<String, String>>): PastArchiveResponse =
        api.getPastArchive(query)

    override suspend fun saveDebriefAnswers(flightId: String, req: DebriefAnswersRequest): DebriefReport =
        api.saveDebriefAnswers(flightId, req)

    override suspend fun resolveSharedFlight(code: String): FlightResponse =
        api.resolveSharedFlight(code)

    /** The server subscribes by flight id, so resolve the code first; returns the followed flight. */
    override suspend fun subscribeToSharedFlight(code: String): FlightResponse {
        val flight = api.resolveSharedFlight(code)
        api.subscribeToFlight(flight.id)
        return flight
    }

    override suspend fun unsubscribeFromFlight(flightId: String) =
        api.unsubscribeFromFlight(flightId)

    override suspend fun resolveSharedTrip(code: String): TripResponse =
        api.resolveSharedTrip(code)

    override suspend fun subscribeToSharedTrip(code: String): TripSubscribeResponse =
        api.subscribeToTrip(api.resolveSharedTrip(code).id)

    override suspend fun unsubscribeFromTrip(tripId: String) =
        api.unsubscribeFromTrip(tripId)
}
