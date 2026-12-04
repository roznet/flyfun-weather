package aero.flyfun.weather.data

import aero.flyfun.weather.model.*
import aero.flyfun.weather.model.rules.LatLonBox
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.serialization.builtins.ListSerializer

/**
 * Canned, internally-consistent briefing fixtures for `fixture-1`
 * (LFMD -> LFML, D-1, AMBER overall with one RED convective advisory).
 *
 * The blobs are the shared JSON files in `app/fixtures/api` (#895), the same files the iOS app
 * serves in mock mode, decoded through the production [WbJson] serializer so any DTO contract
 * mismatch fails loudly (see [FixtureFiles]).
 */
object FixtureBriefingData {
    const val FLIGHT_ID = "fixture-1"
    const val TIMESTAMP = "2099-06-30T06:00:00Z"

    val pack: PackMetaResponse by lazy { FixtureFiles.decode(PackMetaResponse.serializer(), "pack") }

    val packs: List<PackMetaResponse> by lazy { listOf(pack) }

    val advisories: AdvisoriesResponse by lazy { FixtureFiles.decode(AdvisoriesResponse.serializer(), "advisories") }

    val convectiveDetail: AdvisoryDetailResponse by lazy {
        FixtureFiles.decode(AdvisoryDetailResponse.serializer(), "advisory-detail-convective")
    }

    val digest: DigestResponse by lazy { FixtureFiles.decode(DigestResponse.serializer(), "digest") }

    val snapshot: SnapshotResponse by lazy { FixtureFiles.decode(SnapshotResponse.serializer(), "snapshot") }

    /** What `/live` returns before any live data exists: every block null. */
    val nullLiveLayer: LiveLayerResponse by lazy { FixtureFiles.decode(LiveLayerResponse.serializer(), "live-null") }

    /** A populated layer: only the "since this briefing" changes are added. */
    val liveLayer: LiveLayerResponse by lazy { FixtureFiles.decode(LiveLayerResponse.serializer(), "live") }

    val routeAnalyses: RouteAnalysesResponse by lazy {
        FixtureFiles.decode(RouteAnalysesResponse.serializer(), "route-analyses")
    }

    val elevation: ElevationResponse by lazy { FixtureFiles.decode(ElevationResponse.serializer(), "elevation") }

    val soundingProfile: SoundingProfileResponse by lazy {
        FixtureFiles.decode(SoundingProfileResponse.serializer(), "sounding-profile")
    }

    /** Agreement across the fixture's ECMWF + GFS, exported by `scripts/export_compare_agreement_fixture.py`. */
    val compareAgreement: CompareAgreement by lazy {
        FixtureFiles.decode(CompareAgreement.serializer(), "compare-agreement")
    }

    /** Inspector rows for the fixture briefing, exported by `scripts/export_inspector_rows_fixture.py` (#963). */
    val inspectorRows: InspectorRows by lazy {
        FixtureFiles.decode(InspectorRows.serializer(), "inspector-rows")
    }

    val aircraftPresets: PerformancePresetsResponse by lazy {
        FixtureFiles.decode(PerformancePresetsResponse.serializer(), "aircraft-presets")
    }
}

/**
 * In-memory [BriefingRepository] serving deterministic fixtures for tests and offline UI previews.
 * Mirrors `FixtureBriefingRepository` on iOS.
 */
open class FixtureBriefingRepository(
    val mockLive: Boolean = false,
) : BriefingRepository {

    val flights: MutableList<FlightResponse> = decodeDefaultFlights().toMutableList()
    var lastMovedFlight: Pair<String, MoveFlightRequest>? = null
    var lastUpdatedFlight: Pair<String, UpdateFlightRequest>? = null
    var lastCreatedFlight: CreateFlightRequest? = null
    val refreshTriggeredFor = mutableListOf<String>()

    /** Invalidation the next [updateFlight] reports, so tests can drive the post-save paths. */
    var nextInvalidation: FlightInvalidation = FlightInvalidation.NONE
    /** When set, `updateFlight` / `interpretRoute` / `triggerRefresh` / `recalculateAdvisories` throw it (tests). */
    var updateFlightError: Throwable? = null
    var interpretRouteError: Throwable? = null
    var triggerRefreshError: Throwable? = null
    var recalculateAdvisoriesError: Throwable? = null
    /** When set, [durationEstimate] / [aircraftPresets] throw it (tests). */
    var durationEstimateError: Throwable? = null
    var aircraftPresetsError: Throwable? = null
    val durationEstimateRequests = mutableListOf<DurationEstimateRequest>()
    var savedDebrief: DebriefResponse? = null
    /**
     * The debrief report served (#1024), or null for none (`NotFound`, what the demo flights
     * get). Tests set it, e.g. to the shared `debrief-report` fixture; answers apply onto it.
     */
    var debriefReportFixture: DebriefReport? = null
    val savedDebriefAnswers = mutableListOf<DebriefAnswersRequest>()

    override suspend fun listFlights(): List<FlightResponse> = flights.toList()

    override suspend fun getFlight(id: String): FlightResponse =
        flights.firstOrNull { it.id == id } ?: throw ApiError.NotFound

    override suspend fun createFlight(req: CreateFlightRequest): FlightResponse {
        lastCreatedFlight = req
        val id = "fixture-created-${flights.size + 1}"
        val routeName = req.routeName ?: req.waypoints.joinToString(" ")
        val created = FlightResponse(
            id = id,
            userId = "ui-test",
            routeName = routeName,
            waypoints = req.waypoints,
            departureTime = req.departureTime,
            targetDate = req.departureTime.take(10),
            cruiseAltitudeFt = req.cruiseAltitudeFt ?: 8000,
            flightCeilingFt = req.flightCeilingFt ?: 18000,
            flightDurationHours = req.flightDurationHours ?: 2.0,
            createdAt = "2099-06-30T00:00:00Z",
            profileId = req.profileId,
            aircraftId = req.aircraftId,
            flexibility = req.flexibility ?: FlightFlexibility.NONE,
            rawRoute = req.rawRoute,
            description = req.description,
        )
        flights.add(0, created)
        return created
    }

    override suspend fun updateFlight(id: String, req: UpdateFlightRequest): UpdateFlightResponse {
        lastUpdatedFlight = id to req
        updateFlightError?.let { throw it }
        val idx = flights.indexOfFirst { it.id == id }
        if (idx < 0) throw ApiError.NotFound
        val current = flights[idx]
        val updated = current.copy(
            waypoints = req.waypoints ?: current.waypoints,
            departureTime = req.departureTime ?: current.departureTime,
            cruiseAltitudeFt = req.cruiseAltitudeFt ?: current.cruiseAltitudeFt,
            flightCeilingFt = req.flightCeilingFt ?: current.flightCeilingFt,
            flightDurationHours = req.flightDurationHours ?: current.flightDurationHours,
            profileId = req.profileId ?: current.profileId,
            aircraftId = req.aircraftId ?: current.aircraftId,
            flexibility = req.flexibility ?: current.flexibility,
            altDepartureTime = when (req.altDepartureTime) {
                null -> current.altDepartureTime
                "" -> null
                else -> req.altDepartureTime
            },
            rawRoute = if (req.waypoints != null) req.rawRoute else current.rawRoute,
        )
        flights[idx] = updated
        return UpdateFlightResponse(flight = updated, invalidation = nextInvalidation)
    }

    override suspend fun deleteFlight(id: String) {
        flights.removeAll { it.id == id }
    }

    override suspend fun bulkDeleteFlights(ids: List<String>): BulkDeleteResponse {
        val idSet = ids.toSet()
        flights.removeAll { it.id in idSet }
        return BulkDeleteResponse(deleted = ids)
    }

    override suspend fun moveFlight(id: String, req: MoveFlightRequest): FlightResponse {
        lastMovedFlight = id to req
        val idx = flights.indexOfFirst { it.id == id }
        if (idx < 0) throw ApiError.NotFound
        val source = flights[idx]
        val waypoints = req.waypoints ?: source.waypoints
        val departure = req.departureTime ?: source.departureTime
        // Like the server, the id follows the route endpoints and the UTC date.
        val sameIdentity = departure.take(10) == source.departureTime.take(10) &&
            waypoints.firstOrNull() == source.waypoints.firstOrNull() &&
            waypoints.lastOrNull() == source.waypoints.lastOrNull()
        val moved = source.copy(
            id = if (sameIdentity) source.id else "fixture-moved-${flights.size + 1}",
            waypoints = waypoints,
            departureTime = departure,
            targetDate = departure.take(10),
            cruiseAltitudeFt = req.cruiseAltitudeFt ?: source.cruiseAltitudeFt,
            flightCeilingFt = req.flightCeilingFt ?: source.flightCeilingFt,
            flightDurationHours = req.flightDurationHours ?: source.flightDurationHours,
            rawRoute = if (req.waypoints != null) req.rawRoute else source.rawRoute,
            trip = if (req.keepInTrip) source.trip else null,
        )
        flights[idx] = moved
        return moved
    }

    override suspend fun parseFpl(fplText: String): ParseFplResponse =
        ParseFplResponse(
            waypoints = listOf("LFMD", "LFML"),
            altitudeFt = 8000,
            flightRules = "V",
            durationHours = 1.5,
            rawRoute = "LFMD DCT LFML",
        )

    /** Keeps the 4-letter idents, drops Field-15 syntax (DCT, VFR, N0120F065...). */
    override suspend fun interpretRoute(rawRoute: String): InterpretRouteResponse {
        interpretRouteError?.let { throw it }
        val tokens = rawRoute.uppercase().split(Regex("[\\s,\\->]+")).filter { it.isNotBlank() }
        val syntax = setOf("DCT", "VFR", "IFR")
        val idents = tokens.filter { it.length == 4 && it.all(Char::isLetter) && it !in syntax }
        return InterpretRouteResponse(originalTokens = tokens, interpreted = idents)
    }

    override suspend fun routeDistance(waypoints: List<String>): RouteDistanceResponse =
        RouteDistanceResponse(
            waypoints = listOf(
                Waypoint(icao = "LFMD", name = "Cannes-Mandelieu", lat = 43.542, lon = 6.953),
                Waypoint(icao = "LFML", name = "Marseille Provence", lat = 43.436, lon = 5.215),
            ),
            totalDistanceNm = 78.0,
        )

    /** A still-air figure at a fixed 140 kt plus six minutes for the climb and descent. */
    override suspend fun durationEstimate(req: DurationEstimateRequest): DurationEstimateResponse {
        durationEstimateRequests += req
        durationEstimateError?.let { throw it }
        val distance = req.totalDistanceNm
        return DurationEstimateResponse(
            durationHours = distance / 140.0 + 0.1,
            preset = FixtureBriefingData.aircraftPresets.suggested,
            tocNm = minOf(20.0, distance / 2.0),
            todNm = maxOf(distance - 20.0, distance / 2.0),
            cruiseReached = distance >= 40.0,
        )
    }

    override suspend fun aircraftPresets(icaoType: String, cruiseSpeedKt: Int?): PerformancePresetsResponse {
        aircraftPresetsError?.let { throw it }
        return FixtureBriefingData.aircraftPresets
    }

    override suspend fun fetchAutorouterRoutes(limit: Int): AutorouterRoutesResponse = AutorouterRoutesResponse()

    override suspend fun listPacks(flightId: String): List<PackMetaResponse> =
        if (flightId == FixtureBriefingData.FLIGHT_ID) FixtureBriefingData.packs else emptyList()

    override suspend fun latestPack(flightId: String): PackMetaResponse {
        if (flightId == FixtureBriefingData.FLIGHT_ID) return FixtureBriefingData.pack
        throw ApiError.NotFound
    }

    override suspend fun freshness(flightId: String): DataStatus =
        FixtureBriefingData.pack.dataStatus ?: DataStatus(fresh = true)

    override suspend fun advisories(flightId: String, timestamp: String): AdvisoriesResponse =
        FixtureBriefingData.advisories

    override suspend fun altAdvisories(flightId: String, timestamp: String): AdvisoriesResponse =
        FixtureBriefingData.advisories

    override suspend fun recalculateAdvisories(flightId: String, timestamp: String): AdvisoriesResponse {
        recalculateAdvisoriesError?.let { throw it }
        return FixtureBriefingData.advisories
    }

    override suspend fun recalculateAltAdvisories(flightId: String, timestamp: String): AdvisoriesResponse =
        FixtureBriefingData.advisories

    override suspend fun advisoryDetail(
        flightId: String,
        timestamp: String,
        advisoryId: String,
        alt: Boolean,
    ): AdvisoryDetailResponse = FixtureBriefingData.convectiveDetail

    override suspend fun alternates(flightId: String, timestamp: String): AlternatesResponse =
        AlternatesResponse()

    override suspend fun digest(flightId: String, timestamp: String): DigestResponse =
        FixtureBriefingData.digest

    override suspend fun snapshot(flightId: String, timestamp: String): SnapshotResponse =
        FixtureBriefingData.snapshot

    override suspend fun routeAnalyses(flightId: String, timestamp: String): RouteAnalysesResponse =
        FixtureBriefingData.routeAnalyses

    override suspend fun elevation(flightId: String, timestamp: String): ElevationResponse =
        FixtureBriefingData.elevation

    override suspend fun soundingProfile(
        flightId: String,
        timestamp: String,
        pointIndex: Int,
        model: String,
    ): SoundingProfileResponse = FixtureBriefingData.soundingProfile

    override suspend fun compareAgreement(
        flightId: String,
        timestamp: String,
        models: List<String>,
    ): CompareAgreement = FixtureBriefingData.compareAgreement

    override suspend fun inspectorRows(flightId: String, timestamp: String): InspectorRows =
        FixtureBriefingData.inspectorRows

    override suspend fun gramet(flightId: String, timestamp: String): ByteArray =
        throw ApiError.NotFound

    override suspend fun skewT(flightId: String, timestamp: String, icao: String, model: String): ByteArray =
        throw ApiError.NotFound

    override suspend fun routeSkewT(flightId: String, timestamp: String, pointIndex: Int, model: String): ByteArray =
        throw ApiError.NotFound

    open override suspend fun chartImage(chart: PackChart): ByteArray =
        throw ApiError.NotFound

    override suspend fun chartOverlay(
        urlPath: String,
        flightId: String,
        timestamp: String,
        source: String,
    ): ChartOverlay = emptyMap()

    override suspend fun liveLayer(flightId: String): LiveLayerResponse =
        if (mockLive && flightId == FixtureBriefingData.FLIGHT_ID) {
            FixtureBriefingData.liveLayer
        } else {
            FixtureBriefingData.nullLiveLayer
        }

    override suspend fun triggerRefresh(flightId: String, force: Boolean): RefreshStatusResponse {
        triggerRefreshError?.let { throw it }
        refreshTriggeredFor += flightId
        return RefreshStatusResponse(status = "queued", flightId = flightId)
    }

    override suspend fun refreshStatus(flightId: String): ActiveRefreshResponse =
        ActiveRefreshResponse(active = false)

    override suspend fun activeRefreshes(): Map<String, ActiveRefreshResponse> =
        emptyMap()

    override fun refreshPack(flightId: String, force: Boolean, notifyEmail: Boolean): Flow<RefreshEvent> =
        flowOf(RefreshEvent(type = "complete", pack = FixtureBriefingData.pack))

    // The fixtures carry no timing scan (iOS throws here too): a 404 hides the section.
    override suspend fun timeOptions(flightId: String, timestamp: String): TimeOptionsResponse =
        throw ApiError.NotFound

    override suspend fun rescanTimeOptions(flightId: String, timestamp: String) = Unit

    override suspend fun confirmTimeOption(flightId: String, timestamp: String, departureTime: String) = Unit

    override suspend fun observedStatus(): ObservedImageryStatusResponse =
        ObservedImageryStatusResponse()

    override suspend fun observedFrames(source: String): ObservedFramesResponse =
        ObservedFramesResponse()

    // The fixtures carry no observed imagery: no lightning frame, and a cell analysis this
    // "server" does not run, so the map says so rather than drawing nothing silently.
    override suspend fun observedFlashes(box: LatLonBox): ObservedFlashesResponse =
        ObservedFlashesResponse()

    override suspend fun cellFrames(): CellFramesResponse =
        CellFramesResponse(enabled = false)

    override suspend fun observedCellDisplay(key: String, box: LatLonBox?): CellDisplay =
        CellDisplay()

    override suspend fun debrief(flightId: String): DebriefResponse =
        savedDebrief ?: DebriefResponse(flightId = flightId)

    override suspend fun saveDebrief(flightId: String, req: DebriefRequest): DebriefResponse {
        val resp = DebriefResponse(
            flightId = flightId,
            decision = req.decision,
            reasons = req.reasons,
            outcomes = req.outcomes,
            note = req.note,
            form = req.form,
            createdAt = "2099-06-30T12:00:00Z",
            updatedAt = "2099-06-30T12:00:00Z",
        )
        savedDebrief = resp
        return resp
    }

    /** The archive served (#1032); tests set it, demo mode gets an empty Past screen. */
    var pastArchiveFixture: PastArchiveResponse = PastArchiveResponse()
    val pastArchiveRequests = mutableListOf<List<Pair<String, String>>>()

    override suspend fun pastArchive(query: List<Pair<String, String>>): PastArchiveResponse {
        pastArchiveRequests += query
        return pastArchiveFixture
    }

    override suspend fun debriefReport(flightId: String): DebriefReport {
        val report = debriefReportFixture ?: throw ApiError.NotFound
        return if (savedDebrief?.decision == "cancelled") report.copy(cancelled = true, questions = emptyList()) else report
    }

    override suspend fun saveDebriefAnswers(flightId: String, req: DebriefAnswersRequest): DebriefReport {
        savedDebriefAnswers += req
        val report = debriefReportFixture ?: throw ApiError.NotFound
        val byId = req.answers.associateBy { it.questionId }
        val updated = report.copy(
            questions = report.questions.map { q ->
                val item = byId[q.id] ?: return@map q
                q.copy(answer = item.answer?.let { DebriefAnswer(answer = it, avoided = item.avoided, note = item.note) })
            },
        )
        debriefReportFixture = updated
        return updated
    }

    override suspend fun deleteDebrief(flightId: String) {
        savedDebrief = null
    }

    override suspend fun resolveSharedFlight(code: String): FlightResponse =
        flights.first()

    override suspend fun subscribeToSharedFlight(code: String): FlightResponse =
        flights.first()

    override suspend fun unsubscribeFromFlight(flightId: String) = Unit

    override suspend fun resolveSharedTrip(code: String): TripResponse =
        FixtureTripData.trip

    override suspend fun subscribeToSharedTrip(code: String): TripSubscribeResponse =
        TripSubscribeResponse(
            tripId = FixtureTripData.TRIP_ID,
            changed = FixtureTripData.trip.flightIds.size,
            totalLegs = FixtureTripData.trip.flightIds.size,
            isSubscribed = true,
        )

    override suspend fun unsubscribeFromTrip(tripId: String) = Unit

    companion object {
        /**
         * `fixture-1` (briefed), `fixture-2` (no pack) and the two legs of `fixture-trip-1`
         * (see [FixtureTripData]), as iOS merges them: the list groups the trip legs exactly as
         * it groups real ones.
         */
        fun decodeDefaultFlights(): List<FlightResponse> {
            val flights = ListSerializer(FlightResponse.serializer())
            return FixtureFiles.decode(flights, "flights") + FixtureFiles.decode(flights, "trip-legs")
        }
    }
}
