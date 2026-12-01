package aero.flyfun.weather.data

import aero.flyfun.weather.model.*
import aero.flyfun.weather.model.rules.LatLonBox
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerialName
import java.io.File
import java.time.LocalDate
import java.time.ZoneOffset
import java.time.temporal.ChronoUnit

/**
 * One real flight for the store screenshots, the Android side of iOS `FixtureShowcase`: the same
 * files, `app/fixtures/showcase/showcase.json` (a briefing) and `showcase-live.json` (caught
 * mid-flight), written by `scripts/export_showcase_fixture_ios.py` from prod flights: ECMWF only,
 * no charts / GRAMET, fictional aircraft.
 *
 * They are test data, never packaged in the app (`app/build.gradle.kts` excludes `showcase/`):
 * the screenshot journey copies them out of the test APK into the app's files dir and passes the
 * paths as the `FLYFUN_MOCK_SHOWCASE` / `FLYFUN_MOCK_SHOWCASE_LIVE` extras (debug builds only).
 *
 * Every `YYYY-MM-DD` in a file is shifted by whole days, times of day untouched: the briefing
 * departs **tomorrow** (UTC); the live showcase (it has a `live.tick_at`) flies **today** and its
 * [clockEpochMs] is [LIVE_CLOCK_AFTER_TICK_MS] past the tick, which the repository pins
 * [AppClock] to.
 */
class ShowcaseFixture(
    val flight: FlightResponse,
    val pack: PackMetaResponse,
    val advisories: AdvisoriesResponse,
    val advisoryDetails: Map<String, AdvisoryDetailResponse>,
    val digest: DigestResponse,
    val snapshot: SnapshotResponse,
    val routeAnalyses: RouteAnalysesResponse,
    val elevation: ElevationResponse,
    /** By route point index; ECMWF at the named waypoints only. */
    val soundingProfiles: Map<Int, SoundingProfileResponse>,
    /** The recorded tick (live showcase), else the null layer. */
    val liveLayer: LiveLayerResponse,
    val cellFrames: CellFramesResponse?,
    val cellDisplay: CellDisplay?,
    val clockEpochMs: Long?,
) {
    @Serializable
    private class FileBody(
        val flight: FlightResponse,
        val pack: PackMetaResponse,
        val advisories: AdvisoriesResponse,
        @SerialName("advisory_details") val advisoryDetails: Map<String, AdvisoryDetailResponse> = emptyMap(),
        val digest: DigestResponse,
        val snapshot: SnapshotResponse,
        @SerialName("route_analyses") val routeAnalyses: RouteAnalysesResponse,
        val elevation: ElevationResponse,
        @SerialName("sounding_profiles") val soundingProfiles: Map<String, SoundingProfileResponse> = emptyMap(),
        val live: LiveLayerResponse? = null,
        val cells: Cells? = null,
    )

    @Serializable
    private class Cells(val frames: CellFramesResponse, val display: CellDisplay)

    @Serializable
    private class TickOnly(val live: Tick? = null) {
        @Serializable
        class Tick(@SerialName("tick_at") val tickAt: String? = null)
    }

    companion object {
        /** iOS `FixtureShowcase.liveClockAfterTick`; the exporter's `LIVE_CLOCK_AFTER_TICK`. */
        const val LIVE_CLOCK_AFTER_TICK_MS = 3 * 60 * 1000L

        private val DATE = Regex("""(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)""")
        private val TARGET_DATE = Regex(""""target_date":\s*"(\d{4}-\d{2}-\d{2})"""")

        fun load(path: String, nowEpochMs: Long = System.currentTimeMillis()): ShowcaseFixture =
            parse(File(path).readText(Charsets.UTF_8), nowEpochMs)

        fun parse(text: String, nowEpochMs: Long = System.currentTimeMillis()): ShowcaseFixture {
            // Only the live showcase has a tick; it flies today, the briefing tomorrow.
            val isLive = text.contains("\"tick_at\"")
            val shifted = shiftDates(text, if (isLive) 0 else 1, nowEpochMs)
                ?: error("showcase fixture has no target_date to anchor its dates on")
            val body = WbJson.decodeFromString(FileBody.serializer(), shifted)
            val clock = if (isLive) {
                val at = WbJson.decodeFromString(TickOnly.serializer(), shifted).live?.tickAt
                (IsoTime.parseEpochMs(at) ?: error("live showcase tick_at unreadable: $at")) + LIVE_CLOCK_AFTER_TICK_MS
            } else null
            val live = body.live ?: LiveLayerResponse(
                flightId = body.flight.id,
                packTimestamp = body.pack.fetchTimestamp,
            )
            return ShowcaseFixture(
                flight = body.flight,
                pack = body.pack,
                advisories = body.advisories,
                advisoryDetails = body.advisoryDetails.values.associateBy { it.advisoryId },
                digest = body.digest,
                snapshot = body.snapshot,
                routeAnalyses = body.routeAnalyses,
                elevation = body.elevation,
                soundingProfiles = body.soundingProfiles.values.associateBy { it.pointIndex },
                liveLayer = live,
                cellFrames = body.cells?.frames,
                cellDisplay = body.cells?.display,
                clockEpochMs = clock,
            )
        }

        /**
         * Shift every date by the whole days between the flight's `target_date` and the UTC day
         * [days] after [nowEpochMs]'s (0 = today) — every `YYYY-MM-DD` in the text, free text and
         * ids included (the flight id carries its date). Null when there is no `target_date`.
         * Same rule as iOS `FixtureShowcase.shiftDates`.
         */
        fun shiftDates(text: String, days: Int, nowEpochMs: Long): String? {
            val target = TARGET_DATE.find(text)?.groupValues?.get(1)?.let(LocalDate::parse) ?: return null
            val departure = java.time.Instant.ofEpochMilli(nowEpochMs).atOffset(ZoneOffset.UTC).toLocalDate()
                .plusDays(days.toLong())
            val delta = ChronoUnit.DAYS.between(target, departure)
            if (delta == 0L) return text
            return DATE.replace(text) { m -> LocalDate.parse(m.value).plusDays(delta).toString() }
        }
    }
}

/**
 * The mock repository on the showcase flights only (Play Store screenshots): they are the whole
 * flight list, every briefing read is served from them, and the live showcase adds its tick and
 * its cell frame. Loading the live one pins [AppClock]. Mirrors the showcase paths of iOS
 * `FixtureBriefingRepository`.
 */
class ShowcaseBriefingRepository(private val showcases: List<ShowcaseFixture>) : FixtureBriefingRepository() {

    init {
        flights.clear()
        flights.addAll(showcases.map { it.flight })
        showcases.firstNotNullOfOrNull { it.clockEpochMs }?.let(AppClock::pin)
    }

    private fun showcase(flightId: String): ShowcaseFixture =
        showcases.firstOrNull { it.flight.id == flightId } ?: throw ApiError.NotFound

    private val cells: ShowcaseFixture? get() = showcases.firstOrNull { it.cellFrames != null && it.cellDisplay != null }

    override suspend fun listPacks(flightId: String): List<PackMetaResponse> = listOf(showcase(flightId).pack)
    override suspend fun latestPack(flightId: String): PackMetaResponse = showcase(flightId).pack
    override suspend fun freshness(flightId: String): DataStatus =
        showcase(flightId).pack.dataStatus ?: DataStatus(fresh = true)
    override suspend fun advisories(flightId: String, timestamp: String): AdvisoriesResponse = showcase(flightId).advisories
    override suspend fun altAdvisories(flightId: String, timestamp: String): AdvisoriesResponse = showcase(flightId).advisories
    override suspend fun recalculateAdvisories(flightId: String, timestamp: String): AdvisoriesResponse =
        showcase(flightId).advisories
    override suspend fun recalculateAltAdvisories(flightId: String, timestamp: String): AdvisoriesResponse =
        showcase(flightId).advisories
    override suspend fun advisoryDetail(
        flightId: String,
        timestamp: String,
        advisoryId: String,
        alt: Boolean,
    ): AdvisoryDetailResponse = showcase(flightId).advisoryDetails[advisoryId] ?: throw ApiError.NotFound
    override suspend fun digest(flightId: String, timestamp: String): DigestResponse = showcase(flightId).digest
    override suspend fun snapshot(flightId: String, timestamp: String): SnapshotResponse = showcase(flightId).snapshot
    override suspend fun routeAnalyses(flightId: String, timestamp: String): RouteAnalysesResponse =
        showcase(flightId).routeAnalyses
    override suspend fun elevation(flightId: String, timestamp: String): ElevationResponse = showcase(flightId).elevation
    override suspend fun soundingProfile(
        flightId: String,
        timestamp: String,
        pointIndex: Int,
        model: String,
    ): SoundingProfileResponse = showcase(flightId).soundingProfiles[pointIndex] ?: throw ApiError.NotFound
    // One model only: nothing to compare.
    override suspend fun compareAgreement(
        flightId: String,
        timestamp: String,
        models: List<String>,
    ): CompareAgreement = throw ApiError.NotFound
    override suspend fun liveLayer(flightId: String): LiveLayerResponse = showcase(flightId).liveLayer
    override fun refreshPack(flightId: String, force: Boolean, notifyEmail: Boolean) =
        kotlinx.coroutines.flow.flowOf(RefreshEvent(type = "complete", pack = showcase(flightId).pack))

    // The live showcase's one frame, already clipped to its route, for any key and box.
    override suspend fun cellFrames(): CellFramesResponse = cells?.cellFrames ?: CellFramesResponse(enabled = false)
    override suspend fun observedCellDisplay(key: String, box: LatLonBox?): CellDisplay =
        cells?.cellDisplay ?: CellDisplay()
}
