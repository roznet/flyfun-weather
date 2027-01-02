package aero.flyfun.weather.model

import kotlinx.serialization.KSerializer
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.builtins.serializer
import kotlinx.serialization.descriptors.SerialDescriptor
import kotlinx.serialization.encoding.Decoder
import kotlinx.serialization.encoding.Encoder
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonDecoder
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonPrimitive
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.sin

// ============================================================================
// Advisories
// ============================================================================

@Serializable
data class AdvisoriesResponse(
    val advisories: List<RouteAdvisoryResult> = emptyList(),
    val catalog: List<AdvisoryCatalogEntry> = emptyList(),
    @SerialName("route_name")
    val routeName: String = "",
    @SerialName("cruise_altitude_ft")
    val cruiseAltitudeFt: Int = 0,
    @SerialName("flight_ceiling_ft")
    val flightCeilingFt: Int = 0,
    @SerialName("total_distance_nm")
    val totalDistanceNm: Double = 0.0,
    val models: List<String> = emptyList(),
    val aggregation: String = "worst",
    @SerialName("airport_conditions")
    val airportConditions: AirportConditions? = null,
    val alternates: AlternatesResponse? = null,
)

@Serializable
data class RouteAdvisoryResult(
    @SerialName("advisory_id")
    val advisoryId: String = "",
    @SerialName("aggregate_status")
    val aggregateStatus: String = "unavailable",
    @SerialName("aggregate_detail")
    val aggregateDetail: String = "",
    @SerialName("per_model")
    val perModel: List<ModelAdvisoryResult> = emptyList(),
    @SerialName("parameters_used")
    val parametersUsed: Map<String, Double> = emptyMap(),
    val mitigations: List<Mitigation>? = null,
    val highlights: AdvisoryHighlights? = null,
    /**
     * A green card shown in full, outside "All clear" (#1179): a model is not green, or the
     * card has something to say (the windy turbulence line, showers firing, en-route snow,
     * possible frost). Decided by the server so web, iOS and Android agree. null on briefings
     * before #1179: every green then stays in the "All clear" strip, as before.
     */
    @SerialName("stands_out")
    val standsOut: Boolean? = null,
) {
    val id: String
        get() = advisoryId

    val resolvedStatus: Assessment
        get() = Assessment.fromString(aggregateStatus)

    /**
     * Shown as a full card: amber, red, or a green the server says stands out. Shared with iOS
     * and the web through `tests/fixtures/advisory_stands_out_vectors.json`.
     */
    val showsAsFullCard: Boolean
        get() = when (resolvedStatus) {
            Assessment.RED, Assessment.AMBER -> true
            Assessment.GREEN -> standsOut == true
            else -> false
        }

    /** A pill in the "All clear" strip: every green that does not stand out. */
    val sitsInAllClear: Boolean
        get() = resolvedStatus == Assessment.GREEN && standsOut != true
}

@Serializable
data class Mitigation(
    val id: String = "",
    val kind: String = "",
    val text: String = "",
    val target: String? = null,
)

@Serializable
data class AdvisoryHighlights(
    val preset: String? = null,
    val ribbon: Map<String, List<RibbonSegment>>? = null,
    val regions: Map<String, List<HighlightRegion>>? = null,
)

@Serializable
data class RibbonSegment(
    @SerialName("from_nm")
    val fromNm: Double = 0.0,
    @SerialName("to_nm")
    val toNm: Double = 0.0,
    val status: String = "",
)

@Serializable
data class HighlightRegion(
    @SerialName("from_nm")
    val fromNm: Double = 0.0,
    @SerialName("to_nm")
    val toNm: Double = 0.0,
    @SerialName("base_ft")
    val baseFt: Double? = null,
    @SerialName("top_ft")
    val topFt: Double? = null,
    val status: String = "",
)

@Serializable
data class ModelAdvisoryResult(
    val model: String = "",
    val status: String = "unavailable",
    val detail: String = "",
    @SerialName("affected_points")
    val affectedPoints: Int = 0,
    @SerialName("total_points")
    val totalPoints: Int = 0,
    @SerialName("affected_pct")
    val affectedPct: Double = 0.0,
    @SerialName("affected_nm")
    val affectedNm: Double = 0.0,
    @SerialName("total_nm")
    val totalNm: Double = 0.0,
    @SerialName("cross_check")
    val crossCheck: String? = null,
    /** Where this model's cloud / icing were graded (#1138): "corridor" (within 15 km of track)
     *  or "route". Set on every cloud and icing card, "route" too when the profile grades on the
     *  route only (#1173); null when the card reads neither, and on older briefings. The
     *  cross-section follows it while the card is focused. */
    @SerialName("graded_on")
    val gradedOn: String? = null,
) {
    val id: String
        get() = model

    val resolvedStatus: Assessment
        get() = Assessment.fromString(status)
}

@Serializable
data class AdvisoryCatalogEntry(
    val id: String = "",
    val name: String = "",
    @SerialName("short_description")
    val shortDescription: String = "",
    val description: String = "",
    val category: String = "",
    @SerialName("default_enabled")
    val defaultEnabled: Boolean = true,
    @SerialName("altitude_dependent")
    val altitudeDependent: Boolean = false,
    val parameters: List<AdvisoryParameterDef> = emptyList(),
)

@Serializable
data class AdvisoryParameterDef(
    val key: String = "",
    val label: String = "",
    val description: String = "",
    val type: String = "number",
    val unit: String = "",
    val default: Double = 0.0,
    val min: Double? = null,
    val max: Double? = null,
    val step: Double? = null,
)

// ============================================================================
// Airport Conditions & Runway Wind Picture
// ============================================================================

@Serializable
data class AirportConditions(
    val departure: AirportConditionsSummary,
    val arrival: AirportConditionsSummary,
)

@Serializable
data class AirportConditionsSummary(
    val icao: String = "",
    val name: String = "",
    @SerialName("runway_ends")
    val runwayEnds: List<RunwayEnd> = emptyList(),
    val conditions: List<AirportModelCondition> = emptyList(),
)

@Serializable
data class RunwayEnd(
    val id: String = "",
    @SerialName("heading_deg")
    val headingDeg: Double = 0.0,
)

@Serializable
data class AirportModelCondition(
    val model: String = "",
    @SerialName("flight_category")
    val flightCategory: String = "",
    @SerialName("ceiling_ft")
    val ceilingFt: Int? = null,
    /** Raw metres — preferred over [visibilitySm] (absent on old packs). */
    @SerialName("visibility_m")
    val visibilityM: Double? = null,
    @SerialName("visibility_sm")
    val visibilitySm: Double? = null,
    @SerialName("wind_speed_kt")
    val windSpeedKt: Double? = null,
    @SerialName("wind_direction_deg")
    val windDirectionDeg: Double? = null,
    @SerialName("wind_gust_kt")
    val windGustKt: Double? = null,
    @SerialName("best_runway")
    val bestRunway: RunwayWind? = null,
    @SerialName("all_runways")
    val allRunways: List<RunwayWind> = emptyList(),
) {
    val id: String
        get() = model
}

@Serializable
data class RunwayWind(
    @SerialName("runway_id")
    val runwayId: String = "",
    @SerialName("heading_deg")
    val headingDeg: Double = 0.0,
    @SerialName("crosswind_kt")
    val crosswindKt: Double = 0.0,
    @SerialName("headwind_kt")
    val headwindKt: Double = 0.0,
) {
    val id: String
        get() = runwayId
}

data class RunwayEndInfo(
    val id: String,
    val headingTrue: Double,
)

data class RunwayInfo(
    val id: String,
    val lengthFt: Int,
    val widthFt: Int,
    val surface: String,
    val lighted: Boolean = false,
    val closed: Boolean = false,
    val end1: RunwayEndInfo,
    val end2: RunwayEndInfo,
)

data class WindSample(
    val source: String,
    val directionDeg: Double,
    val speedKt: Double,
    val gustKt: Double? = null,
) {
    val id: String
        get() = source
}

data class EndComponents(
    val headwindKt: Double,
    val crosswindSignedKt: Double,
) {
    val crosswindKt: Double
        get() = abs(crosswindSignedKt)

    companion object {
        fun compute(windDir: Double, windSpeed: Double, runwayHeading: Double): EndComponents {
            val angleRad = (windDir - runwayHeading) * Math.PI / 180.0
            return EndComponents(
                headwindKt = windSpeed * cos(angleRad),
                crosswindSignedKt = windSpeed * sin(angleRad),
            )
        }
    }
}

data class WindAtAirport(
    val sample: WindSample,
    val bestEndId: String?,
    val bestEndHeading: Double?,
    val bestHeadwindKt: Double?,
    val bestCrosswindSignedKt: Double?,
) {
    val id: String
        get() = sample.source

    companion object {
        fun evaluate(sample: WindSample, ends: List<RunwayEndInfo>): WindAtAirport {
            if (ends.isEmpty()) {
                return WindAtAirport(sample, null, null, null, null)
            }
            var bestEnd = ends.first()
            var bestComp = EndComponents.compute(sample.directionDeg, sample.speedKt, bestEnd.headingTrue)

            for (end in ends.drop(1)) {
                val comp = EndComponents.compute(sample.directionDeg, sample.speedKt, end.headingTrue)
                val endHeadwind = comp.headwindKt >= 0
                val bestHeadwind = bestComp.headwindKt >= 0
                val isBetter = if (endHeadwind != bestHeadwind) {
                    endHeadwind
                } else if (abs(comp.crosswindKt - bestComp.crosswindKt) > 0.05) {
                    comp.crosswindKt < bestComp.crosswindKt
                } else {
                    comp.headwindKt > bestComp.headwindKt
                }
                if (isBetter) {
                    bestEnd = end
                    bestComp = comp
                }
            }
            return WindAtAirport(
                sample = sample,
                bestEndId = bestEnd.id,
                bestEndHeading = bestEnd.headingTrue,
                bestHeadwindKt = bestComp.headwindKt,
                bestCrosswindSignedKt = bestComp.crosswindSignedKt,
            )
        }
    }
}

data class RunwayWindPicture(
    val icao: String,
    val name: String,
    val runways: List<RunwayInfo>,
    val ends: List<RunwayEndInfo>,
    val winds: List<WindAtAirport>,
    val primarySource: String?,
)

// ============================================================================
// Advisory Detail (drill-down endpoint)
// ============================================================================

@Serializable
data class AdvisoryDetailResponse(
    @SerialName("advisory_id")
    val advisoryId: String = "",
    @SerialName("aggregate_status")
    val aggregateStatus: String = "unavailable",
    @SerialName("aggregate_detail")
    val aggregateDetail: String = "",
    @SerialName("parameters_used")
    val parametersUsed: Map<String, Double> = emptyMap(),
    @SerialName("cross_check_note")
    val crossCheckNote: String? = null,
    val name: String? = null,
    val category: String? = null,
    val description: String? = null,
    @SerialName("convective_note")
    val convectiveNote: String? = null,
    @SerialName("per_model")
    val perModel: List<ModelAdvisoryDetail> = emptyList(),
    val convective: Map<String, ConvectiveModelDetail>? = null,
) {
    val resolvedStatus: Assessment
        get() = Assessment.fromString(aggregateStatus)
}

@Serializable
data class ModelAdvisoryDetail(
    val model: String = "",
    val status: String = "unavailable",
    val detail: String = "",
    @SerialName("affected_pct")
    val affectedPct: Double = 0.0,
    @SerialName("affected_nm")
    val affectedNm: Double = 0.0,
    @SerialName("total_nm")
    val totalNm: Double = 0.0,
    @SerialName("cross_check")
    val crossCheck: String? = null,
) {
    val id: String
        get() = model

    val resolvedStatus: Assessment
        get() = Assessment.fromString(status)
}

@Serializable
data class ConvectiveModelDetail(
    @SerialName("assessment_method")
    val assessmentMethod: String? = null,
    @SerialName("method_counts")
    val methodCounts: Map<String, Int>? = null,
    val thermo: ConvectiveThermo? = null,
    val nwp: ConvectiveNwp? = null,
)

@Serializable
data class ConvectiveThermo(
    @SerialName("cape_range_jkg")
    val capeRangeJkg: List<Double>? = null,
    val peak: ConvectivePeak? = null,
)

@Serializable
data class ConvectivePeak(
    @SerialName("cape_jkg")
    val capeJkg: Double? = null,
    @SerialName("el_top_ft")
    val elTopFt: Double? = null,
    @SerialName("risk_level")
    val riskLevel: String? = null,
    @SerialName("distance_nm")
    val distanceNm: Double? = null,
    @SerialName("waypoint_icao")
    val waypointIcao: String? = null,
    @SerialName("valid_time")
    val validTime: String? = null,
    val eta: String? = null,
)

@Serializable
data class ConvectiveNwp(
    @SerialName("max_cover_pct")
    val maxCoverPct: Double? = null,
    @SerialName("peak_top_ft")
    val peakTopFt: Double? = null,
    val note: String? = null,
)

// ============================================================================
// Digest
// ============================================================================

/**
 * Serializer for `watch_items` which can be either a JSON array of strings or a
 * newline-delimited string on the wire.
 */
object FlexibleStringListSerializer : KSerializer<List<String>?> {
    private val listSerializer = ListSerializer(String.serializer())
    override val descriptor: SerialDescriptor = listSerializer.descriptor

    override fun deserialize(decoder: Decoder): List<String>? {
        val jsonDecoder = decoder as? JsonDecoder ?: return listSerializer.deserialize(decoder)
        return when (val element = jsonDecoder.decodeJsonElement()) {
            is JsonNull -> null
            is JsonArray -> element.mapNotNull { (it as? JsonPrimitive)?.content }
            is JsonPrimitive -> {
                if (!element.isString) null
                else element.content
                    .split('\n')
                    .map { it.trim() }
                    .filter { it.isNotEmpty() }
            }
            else -> null
        }
    }

    @OptIn(kotlinx.serialization.ExperimentalSerializationApi::class)
    override fun serialize(encoder: Encoder, value: List<String>?) {
        if (value == null) {
            encoder.encodeNull()
        } else {
            listSerializer.serialize(encoder, value)
        }
    }
}

@Serializable
data class DigestResponse(
    val assessment: String? = null,
    @SerialName("assessment_reason")
    val assessmentReason: String? = null,
    val synoptic: String? = null,
    @SerialName("specific_concerns")
    val specificConcerns: String? = null,
    val trend: String? = null,
    @Serializable(with = FlexibleStringListSerializer::class)
    @SerialName("watch_items")
    val watchItems: List<String>? = null,
    val winds: String? = null,
    val icing: String? = null,
    val turbulence: String? = null,
    val precipitation: String? = null,
    val visibility: String? = null,
    @SerialName("model_agreement")
    val modelAgreement: String? = null,
    val recommendations: String? = null,
    @SerialName("llm_digest")
    val llmDigest: String? = null,
) {
    val resolvedAssessment: Assessment
        get() = Assessment.fromString(assessment)
}

typealias DigestContent = DigestResponse

// ============================================================================
// Snapshot
// ============================================================================

@Serializable
data class SnapshotResponse(
    val route: RouteConfig? = null,
    @SerialName("target_date")
    val targetDate: String = "",
    @SerialName("days_out")
    val daysOut: Int = 0,
    @SerialName("departure_time")
    val departureTime: String? = null,
    val analyses: List<WaypointAnalysis> = emptyList(),
    @SerialName("route_observations")
    val routeObservations: RouteObservations? = null,
    @SerialName("route_sigmets")
    val routeSigmets: RouteSigmets? = null,
    @SerialName("observed_conditions")
    val observedConditions: ObservedConditions? = null,
)

@Serializable
data class RouteConfig(
    val name: String = "",
    val waypoints: List<Waypoint> = emptyList(),
    @SerialName("cruise_altitude_ft")
    val cruiseAltitudeFt: Int = 8000,
    @SerialName("flight_ceiling_ft")
    val flightCeilingFt: Int = 18000,
    @SerialName("flight_duration_hours")
    val flightDurationHours: Double = 2.0,
)

@Serializable
data class Waypoint(
    val icao: String = "",
    val name: String = "",
    val lat: Double = 0.0,
    val lon: Double = 0.0,
) {
    val id: String
        get() = icao
}

@Serializable
data class WaypointAnalysis(
    val waypoint: Waypoint = Waypoint(),
    @SerialName("target_time")
    val targetTime: String = "",
    @SerialName("wind_components")
    val windComponents: Map<String, WindComponent> = emptyMap(),
    val sounding: Map<String, SoundingAnalysisSummary>? = null,
) {
    val id: String
        get() = waypoint.icao
}

@Serializable
data class WindComponent(
    @SerialName("wind_speed_kt")
    val windSpeedKt: Double = 0.0,
    @SerialName("wind_direction_deg")
    val windDirectionDeg: Double = 0.0,
    @SerialName("track_deg")
    val trackDeg: Double = 0.0,
    @SerialName("headwind_kt")
    val headwindKt: Double = 0.0,
    @SerialName("crosswind_kt")
    val crosswindKt: Double = 0.0,
)

@Serializable
data class SoundingAnalysisSummary(
    val indices: ThermodynamicIndicesSummary? = null,
    @SerialName("cloud_cover_low_pct")
    val cloudCoverLowPct: Double? = null,
    @SerialName("cloud_cover_mid_pct")
    val cloudCoverMidPct: Double? = null,
    @SerialName("cloud_cover_high_pct")
    val cloudCoverHighPct: Double? = null,
)

@Serializable
data class ThermodynamicIndicesSummary(
    @SerialName("freezing_level_ft")
    val freezingLevelFt: Double? = null,
    @SerialName("cape_surface_jkg")
    val capeSurfaceJkg: Double? = null,
    @SerialName("sounding_ceiling_ft")
    val soundingCeilingFt: Double? = null,
    @SerialName("nwp_ceiling_ft")
    val nwpCeilingFt: Double? = null,
)

// ============================================================================
// Route Observations (D-0 METAR/TAF)
// ============================================================================

@Serializable
data class RouteObservations(
    @SerialName("corridor_nm")
    val corridorNm: Double = 15.0,
    @SerialName("fetch_time")
    val fetchTime: String = "",
    @SerialName("airports_found")
    val airportsFound: Int = 0,
    @SerialName("airports_with_metar")
    val airportsWithMetar: Int = 0,
    @SerialName("airports_with_taf")
    val airportsWithTaf: Int = 0,
    val airports: List<AirportObservation> = emptyList(),
    val comparisons: List<ObservationComparison> = emptyList(),
    @SerialName("worst_metar_category")
    val worstMetarCategory: String? = null,
    @SerialName("worst_taf_category")
    val worstTafCategory: String? = null,
    @SerialName("has_conflicts")
    val hasConflicts: Boolean = false,
    @SerialName("phenomena_along_route")
    val phenomenaAlongRoute: List<String> = emptyList(),
)

@Serializable
data class ObsProxy(
    val icao: String = "",
    val name: String? = null,
    val distanceNm: Double = 0.0,
)

/** One reported METAR cloud layer (`models/observations.py::MetarCloudLayer`). */
@Serializable
data class MetarCloudLayer(
    /** FEW / SCT / BKN / OVC / VV. */
    val amount: String = "",
    @SerialName("base_ft") val baseFt: Int? = null,
    /** CB / TCU, or null. */
    val type: String? = null,
)

@Serializable
data class AirportObservation(
    val icao: String = "",
    val name: String? = null,
    val lat: Double? = null,
    val lon: Double? = null,
    @SerialName("distance_from_route_nm")
    val distanceFromRouteNm: Double = 0.0,
    @SerialName("enroute_distance_nm")
    val enrouteDistanceNm: Double? = null,
    @SerialName("nearest_waypoint_icao")
    val nearestWaypointIcao: String = "",
    @SerialName("has_metar")
    val hasMetar: Boolean = false,
    @SerialName("metar_raw")
    val metarRaw: String? = null,
    @SerialName("metar_time")
    val metarTime: String? = null,
    @SerialName("metar_flight_category")
    val metarFlightCategory: String? = null,
    @SerialName("metar_ceiling_ft")
    val metarCeilingFt: Int? = null,
    @SerialName("metar_visibility_m")
    val metarVisibilityM: Int? = null,
    @SerialName("metar_wind_dir")
    val metarWindDir: Int? = null,
    @SerialName("metar_wind_speed_kt")
    val metarWindSpeedKt: Int? = null,
    @SerialName("metar_wind_gust_kt")
    val metarWindGustKt: Int? = null,
    @SerialName("metar_weather")
    val metarWeather: List<String> = emptyList(),
    @SerialName("metar_temperature_c")
    val metarTemperatureC: Int? = null,
    @SerialName("metar_dewpoint_c")
    val metarDewpointC: Int? = null,
    @SerialName("metar_qnh")
    val metarQnh: Double? = null,
    @SerialName("has_taf")
    val hasTaf: Boolean = false,
    @SerialName("taf_raw")
    val tafRaw: String? = null,
    @SerialName("taf_flight_category_at_eta")
    val tafFlightCategoryAtEta: String? = null,
    @SerialName("taf_trend_type")
    val tafTrendType: String? = null,
    @SerialName("taf_wind_dir")
    val tafWindDir: Int? = null,
    @SerialName("taf_wind_speed_kt")
    val tafWindSpeedKt: Int? = null,
    @SerialName("taf_wind_gust_kt")
    val tafWindGustKt: Int? = null,
    @SerialName("taf_applicable_lines")
    val tafApplicableLines: List<Int> = emptyList(),
    @SerialName("taf_at_eta")
    val tafAtEta: TafAtEta? = null,
    @SerialName("metar_wind_advisory")
    val metarWindAdvisory: String? = null,
    @SerialName("metar_best_runway_id")
    val metarBestRunwayId: String? = null,
    @SerialName("metar_crosswind_kt")
    val metarCrosswindKt: Double? = null,
    @SerialName("metar_headwind_kt")
    val metarHeadwindKt: Double? = null,
    @SerialName("taf_wind_advisory")
    val tafWindAdvisory: String? = null,
    @SerialName("taf_best_runway_id")
    val tafBestRunwayId: String? = null,
    @SerialName("taf_crosswind_kt")
    val tafCrosswindKt: Double? = null,
    @SerialName("taf_headwind_kt")
    val tafHeadwindKt: Double? = null,
    @SerialName("eta_hour_offset")
    val etaHourOffset: Int? = null,
    @SerialName("obs_proxy")
    val obsProxy: ObsProxy? = null,
    // --- The airport card's readings (#880, server `analysis/airport_card`). Drawn as is (#883).
    @SerialName("metar_report_type")
    val metarReportType: String? = null,
    @SerialName("metar_previous_flight_category")
    val metarPreviousFlightCategory: String? = null,
    @SerialName("metar_previous_time")
    val metarPreviousTime: String? = null,
    @SerialName("taf_prevailing_category_at_eta")
    val tafPrevailingCategoryAtEta: String? = null,
    @SerialName("taf_temporary_category_at_eta")
    val tafTemporaryCategoryAtEta: String? = null,
    @SerialName("taf_temporary_type")
    val tafTemporaryType: String? = null,
    @SerialName("taf_hours")
    val tafHours: List<TafHour> = emptyList(),
    @SerialName("metar_trend")
    val metarTrend: String? = null,
    @SerialName("metar_ceiling_meter")
    val metarCeilingMeter: Double? = null,
    @SerialName("metar_visibility_meter")
    val metarVisibilityMeter: Double? = null,
    @SerialName("metar_visibility_text")
    val metarVisibilityText: String? = null,
    @SerialName("metar_sky_text")
    val metarSkyText: String? = null,
    /**
     * The METAR's own cloud layers (#1139), bottom up; VV is a layer with
     * amount "VV" and the vertical visibility as its base. Null when there is
     * no METAR, empty for CAVOK / NSC / SKC.
     */
    @SerialName("metar_cloud_layers")
    val metarCloudLayers: List<MetarCloudLayer>? = null,
    @SerialName("metar_cavok")
    val metarCavok: Boolean = false,
    @SerialName("metar_wind_short")
    val metarWindShort: String? = null,
    @SerialName("metar_weather_words")
    val metarWeatherWords: List<WeatherWord> = emptyList(),
    @SerialName("metar_crosswind")
    val metarCrosswind: CrosswindReading? = null,
    @SerialName("runway_wind")
    val runwayWind: RunwayWindWire? = null,
) {
    val id: String
        get() = icao
}

@Serializable
data class TafAtEta(
    @SerialName("flight_category")
    val flightCategory: String? = null,
    @SerialName("visibility_m")
    val visibilityM: Int? = null,
    @SerialName("ceiling_ft")
    val ceilingFt: Int? = null,
    @SerialName("wind_dir")
    val windDir: Int? = null,
    @SerialName("wind_variable")
    val windVariable: Boolean? = null,
    @SerialName("wind_speed_kt")
    val windSpeedKt: Int? = null,
    @SerialName("wind_gust_kt")
    val windGustKt: Int? = null,
    val weather: List<String>? = null,
    @SerialName("trend_type")
    val trendType: String? = null,
)

@Serializable
data class ObservationComparison(
    val icao: String = "",
    @SerialName("obs_category")
    val obsCategory: String? = null,
    @SerialName("model_category")
    val modelCategory: String? = null,
    @SerialName("category_match")
    val categoryMatch: String = "",
    @SerialName("ceiling_delta_ft")
    val ceilingDeltaFt: Int? = null,
    @SerialName("visibility_delta_m")
    val visibilityDeltaM: Double? = null,
    @SerialName("wind_speed_delta_kt")
    val windSpeedDeltaKt: Double? = null,
    @SerialName("model_wind_dir")
    val modelWindDir: Double? = null,
    @SerialName("model_wind_speed_kt")
    val modelWindSpeedKt: Double? = null,
    @SerialName("model_wind_gust_kt")
    val modelWindGustKt: Double? = null,
    @SerialName("model_wind_advisory")
    val modelWindAdvisory: String? = null,
    @SerialName("model_best_runway_id")
    val modelBestRunwayId: String? = null,
    @SerialName("model_crosswind_kt")
    val modelCrosswindKt: Double? = null,
    @SerialName("wind_advisory_match")
    val windAdvisoryMatch: String? = null,
    val detail: String = "",
) {
    val id: String
        get() = icao
}

// ============================================================================
// Route SIGMETs / AIRMETs
// ============================================================================

@Serializable
data class RouteSigmets(
    @SerialName("corridor_nm")
    val corridorNm: Double = 50.0,
    @SerialName("fetch_time")
    val fetchTime: String = "",
    @SerialName("altitude_low_ft")
    val altitudeLowFt: Int = 0,
    @SerialName("altitude_high_ft")
    val altitudeHighFt: Int = 18000,
    @SerialName("time_window_from")
    val timeWindowFrom: String = "",
    @SerialName("time_window_to")
    val timeWindowTo: String = "",
    @SerialName("route_firs")
    val routeFirs: List<String> = emptyList(),
    val count: Int = 0,
    val hazards: List<String> = emptyList(),
    @SerialName("has_severe")
    val hasSevere: Boolean = false,
    val sigmets: List<SigmetAlongRoute> = emptyList(),
)

@Serializable
data class SigmetAlongRoute(
    @SerialName("fir_id")
    val firId: String = "",
    @SerialName("fir_name")
    val firName: String = "",
    val hazard: String = "",
    val qualifier: String? = null,
    @SerialName("base_ft")
    val baseFt: Int? = null,
    @SerialName("top_ft")
    val topFt: Int? = null,
    @SerialName("valid_from")
    val validFrom: String = "",
    @SerialName("valid_to")
    val validTo: String = "",
    val direction: String? = null,
    @SerialName("speed_kt")
    val speedKt: Int? = null,
    @SerialName("raw_text")
    val rawText: String = "",
    @SerialName("matched_firs")
    val matchedFirs: List<String> = emptyList(),
    @SerialName("min_distance_nm")
    val minDistanceNm: Double? = null,
    @SerialName("enroute_distance_from_nm")
    val enrouteDistanceFromNm: Double? = null,
    @SerialName("enroute_distance_to_nm")
    val enrouteDistanceToNm: Double? = null,
    val coords: List<List<Double>> = emptyList(),
    @SerialName("series_id")
    val seriesId: String? = null,
) {
    val id: String
        get() = "$firId-$hazard-$validFrom-${rawText.hashCode()}"
}

// ============================================================================
// Observed Conditions (D-0 radar + satellite + lightning)
// ============================================================================

/**
 * One sampled disc around a route point, as `models/observed.py::ObservedAnnulus`
 * sends it (#1139: the old shape here, `inner_nm`/`outer_nm`/`max`, matched
 * nothing the server sends, so every observed value decoded as null).
 *
 * Three states survive the trip: [insufficientCoverage] means the sensor did not
 * look at enough of the disc to say anything, [maxValue] null with coverage means
 * it looked and found nothing. Never collapse the two.
 */
@Serializable
data class ObservedAnnulus(
    @SerialName("radius_nm") val radiusNm: Double = 0.0,
    @SerialName("total_px") val totalPx: Int = 0,
    @SerialName("valid_px") val validPx: Int = 0,
    @SerialName("nodata_px") val nodataPx: Int = 0,
    @SerialName("undetect_px") val undetectPx: Int = 0,
    @SerialName("detected_px") val detectedPx: Int = 0,
    @SerialName("max_value") val maxValue: Double? = null,
    @SerialName("mean_value") val meanValue: Double? = null,
    @SerialName("p90_value") val p90Value: Double? = null,
    @SerialName("max_at_nm") val maxAtNm: Double? = null,
    @SerialName("max_bearing_deg") val maxBearingDeg: Double? = null,
    @SerialName("coverage_fraction") val coverageFraction: Double? = null,
    @SerialName("detected_fraction") val detectedFraction: Double? = null,
    @SerialName("insufficient_coverage") val insufficientCoverage: Boolean = false,
)

/** Cloud-top disc: the annulus counts plus the two FL histograms (`ObservedTopsAnnulus`). */
@Serializable
data class ObservedTopsAnnulus(
    @SerialName("radius_nm") val radiusNm: Double = 0.0,
    @SerialName("total_px") val totalPx: Int = 0,
    @SerialName("valid_px") val validPx: Int = 0,
    @SerialName("nodata_px") val nodataPx: Int = 0,
    @SerialName("undetect_px") val undetectPx: Int = 0,
    @SerialName("detected_px") val detectedPx: Int = 0,
    @SerialName("max_value") val maxValue: Double? = null,
    @SerialName("mean_value") val meanValue: Double? = null,
    @SerialName("p90_value") val p90Value: Double? = null,
    @SerialName("coverage_fraction") val coverageFraction: Double? = null,
    @SerialName("detected_fraction") val detectedFraction: Double? = null,
    @SerialName("insufficient_coverage") val insufficientCoverage: Boolean = false,
    /** Coarse bands keyed by label ("FL050-150"): prose only, fallback for old packs. */
    @SerialName("fl_bins") val flBins: Map<String, Int> = emptyMap(),
    /** Sparse 10-FL histogram keyed by the band's lower FL ("60" = FL060-070). */
    @SerialName("fl_fine") val flFine: Map<String, Int> = emptyMap(),
    @SerialName("quality_method") val qualityMethod: Map<String, Int> = emptyMap(),
    @SerialName("highest_fl") val highestFl: Double? = null,
    @SerialName("coldest_top_k") val coldestTopK: Double? = null,
    @SerialName("highest_cloudiness") val highestCloudiness: Double? = null,
    @SerialName("median_cloudiness") val medianCloudiness: Double? = null,
    @SerialName("highest_aviation_fl") val highestAviationFl: Double? = null,
)

/** Lightning disc. No coverage split: the imager sees the whole disc (`ObservedFlashAnnulus`). */
@Serializable
data class ObservedFlashAnnulus(
    @SerialName("radius_nm") val radiusNm: Double = 0.0,
    @SerialName("flash_count") val flashCount: Int = 0,
    @SerialName("area_km2") val areaKm2: Double = 0.0,
    @SerialName("window_minutes") val windowMinutes: Double = 0.0,
    @SerialName("nearest_flash_nm") val nearestFlashNm: Double? = null,
    @SerialName("latest_flash_time") val latestFlashTime: String? = null,
    /** Comparable between corridor widths; null when the area or window is empty. */
    @SerialName("flashes_per_1000km2_per_min") val flashesPer1000Km2PerMin: Double? = null,
)

@Serializable
data class ObservedStationSamples(
    @SerialName("station_id") val stationId: String = "",
    val annuli: List<ObservedAnnulus> = emptyList(),
)

@Serializable
data class ObservedTopsStationSamples(
    @SerialName("station_id") val stationId: String = "",
    val annuli: List<ObservedTopsAnnulus> = emptyList(),
)

@Serializable
data class ObservedFlashStationSamples(
    @SerialName("station_id") val stationId: String = "",
    val annuli: List<ObservedFlashAnnulus> = emptyList(),
)

/** Radar reflectivity or rain rate (`ObservedField`): per-source time and age, per-station discs. */
@Serializable
data class ObservedField(
    val source: String = "",
    val quantity: String = "",
    val units: String = "",
    @SerialName("valid_time") val validTime: String = "",
    @SerialName("age_minutes") val ageMinutes: Double = 0.0,
    @SerialName("window_minutes") val windowMinutes: Double = 0.0,
    val attribution: ObservedAttribution? = null,
    val stations: List<ObservedStationSamples> = emptyList(),
)

@Serializable
data class ObservedTopsField(
    val source: String = "",
    val quantity: String = "",
    val units: String = "",
    @SerialName("valid_time") val validTime: String = "",
    @SerialName("age_minutes") val ageMinutes: Double = 0.0,
    @SerialName("window_minutes") val windowMinutes: Double = 0.0,
    val attribution: ObservedAttribution? = null,
    val stations: List<ObservedTopsStationSamples> = emptyList(),
)

@Serializable
data class ObservedFlashField(
    val source: String = "",
    val quantity: String = "",
    val units: String = "",
    @SerialName("valid_time") val validTime: String = "",
    @SerialName("age_minutes") val ageMinutes: Double = 0.0,
    @SerialName("window_minutes") val windowMinutes: Double = 0.0,
    val attribution: ObservedAttribution? = null,
    val stations: List<ObservedFlashStationSamples> = emptyList(),
)

/** A sampled route point (`ObservedStationRef`); `id` keys the per-field samples. */
@Serializable
data class ObservedStationRef(
    val id: String = "",
    val name: String? = null,
    val lat: Double? = null,
    val lon: Double? = null,
    @SerialName("enroute_distance_nm") val enrouteDistanceNm: Double? = null,
    @SerialName("distance_from_route_nm") val distanceFromRouteNm: Double? = null,
)

@Serializable
data class ObservedSummaryEntry(
    val text: String = "",
    /** lightning | reflectivity | rain_rate | cloud_tops | coverage */
    val kind: String = "",
    @SerialName("metric_id") val metricId: String = "",
    val category: String? = null,
)

@Serializable
data class ObservedSourceStatus(
    val source: String = "",
    val available: Boolean = true,
    val reason: String? = null,
    @SerialName("latest_valid_time")
    val latestValidTime: String? = null,
    @SerialName("covered_fraction")
    val coveredFraction: Double? = null,
    val status: String = "",
    @SerialName("valid_time")
    val validTime: String? = null,
    @SerialName("age_minutes")
    val ageMinutes: Double? = null,
)

@Serializable
data class ObservedAttribution(
    val id: String = "",
    val name: String = "",
    val producer: String? = null,
    val license: String? = null,
    val url: String? = null,
    val text: String? = null,
)

@Serializable
data class ObservedConditions(
    @SerialName("computed_at")
    val computedAt: String? = null,
    @SerialName("fetch_time")
    val fetchTime: String? = null,
    @SerialName("corridor_nm")
    val corridorNm: Double? = null,
    @SerialName("radii_nm")
    val radiiNm: List<Double>? = null,
    @SerialName("cruise_altitude_ft")
    val cruiseAltitudeFt: Int? = null,
    val reflectivity: ObservedField? = null,
    @SerialName("rain_rate")
    val rainRate: ObservedField? = null,
    @SerialName("cloud_tops")
    val cloudTops: ObservedTopsField? = null,
    val lightning: ObservedFlashField? = null,
    val stations: List<ObservedStationRef>? = null,
    @Serializable(with = FlexibleStringListSerializer::class)
    val summary: List<String>? = null,
    @SerialName("summary_lines")
    val summaryLines: List<String>? = null,
    @SerialName("summary_entries")
    val summaryEntries: List<ObservedSummaryEntry>? = null,
    val sources: List<ObservedSourceStatus>? = null,
    val attribution: List<ObservedAttribution>? = null,
    @SerialName("has_any_field")
    val hasAnyField: Boolean? = null,
    /** Radar heights from the volume scans (#1093): live layer only. */
    @SerialName("radar_profile")
    val radarProfile: ObservedRadarProfile? = null,
    @SerialName("radar_profile_reason")
    val radarProfileReason: String? = null,
)

/**
 * Observed reflectivity by altitude along the route, from the single-site
 * radar volumes (#1093). A distance x altitude grid built on the server; each
 * column is run-length encoded bottom up as `[code, count]` pairs, `code` a
 * whole dBZ, [RADAR_CLEAR] (looked and found nothing) or [RADAR_NOT_SEEN] (no
 * beam there: never clear air). The app decodes and draws only.
 */
@Serializable
data class ObservedRadarProfile(
    @SerialName("valid_time") val validTime: String = "",
    @SerialName("oldest_scan_time") val oldestScanTime: String? = null,
    @SerialName("age_minutes") val ageMinutes: Double = 0.0,
    @SerialName("alt_step_ft") val altStepFt: Int = 500,
    @SerialName("alt_top_ft") val altTopFt: Int = 40000,
    @SerialName("distances_nm") val distancesNm: List<Double> = emptyList(),
    val columns: List<List<List<Int>>> = emptyList(),
    @SerialName("echo_top_ft") val echoTopFt: List<Int?> = emptyList(),
    @SerialName("echo_top_capped") val echoTopCapped: List<Boolean> = emptyList(),
    @SerialName("core_top_ft") val coreTopFt: List<Int?> = emptyList(),
    @SerialName("core_top_capped") val coreTopCapped: List<Boolean> = emptyList(),
    @SerialName("column_age_minutes") val columnAgeMinutes: List<Double?> = emptyList(),
    @SerialName("seen_fraction") val seenFraction: Double? = null,
    val attribution: ObservedAttribution? = null,
) {
    companion object {
        const val RADAR_NOT_SEEN = -128
        const val RADAR_CLEAR = -127
    }
}

/** One frame of `GET /api/observed/frames/{source}` (`observed.py::_frame_entry`). */
@Serializable
data class ObservedImageryFrame(
    /** Path key of the frame's tiles (`{stamp}` in [ObservedFramesResponse.tileUrlTemplate]). */
    val stamp: String = "",
    @SerialName("valid_time")
    val validTime: String = "",
    @SerialName("age_minutes")
    val ageMinutes: Double? = null,
)

/**
 * `GET /api/observed/frames/{source}` for a tiled layer (`opera_dbzh`, `opera_rate`, `satellite_ir`),
 * newest frame first. SYNC: iOS `Models/API/ObservedImagery.swift` (`ObservedFramesResponse`).
 */
@Serializable
data class ObservedFramesResponse(
    val source: String = "",
    val label: String = "",
    val frames: List<ObservedImageryFrame> = emptyList(),
    /** No frame, or the newest is too old to draw as the present sky. */
    val stale: Boolean = true,
    @SerialName("tile_url_template")
    val tileUrlTemplate: String = "",
    @SerialName("min_zoom")
    val minZoom: Int = 0,
    @SerialName("max_zoom")
    val maxZoom: Int = 0,
    /** Rolling-maximum window of a radar frame (0 for a snapshot such as the satellite). */
    @SerialName("window_minutes")
    val windowMinutes: Double? = null,
    /** `{}` before any frame; only `text` is read. */
    val attribution: ObservedAttribution? = null,
)

@Serializable
data class ObservedImageryStatusResponse(
    val radar: ObservedSourceStatus? = null,
    @SerialName("cloud_tops")
    val cloudTops: ObservedSourceStatus? = null,
    val lightning: ObservedSourceStatus? = null,
    val attribution: List<ObservedAttribution>? = null,
)

// =============================================================================
// SYNC — `GET /api/observed/flashes` (src/weatherbrief/api/observed.py) and the
// iOS `Models/API/ObservedFlashes.swift`. Online only: the route map asks while
// it is on screen, nothing is cached to disk.
// =============================================================================

/** One lightning flash with its own time, so the map can fade it by age. */
@Serializable
data class ObservedFlash(
    val lat: Double,
    val lon: Double,
    /** ISO-8601 instant of the flash itself (not of the frame it came in). */
    val time: String,
)

/** Lightning inside a box: every retained flash (or the last `minutes`). */
@Serializable
data class ObservedFlashesResponse(
    @Serializable(with = LossyListSerializer.FlashList::class)
    val flashes: List<ObservedFlash> = emptyList(),
    val count: Int? = null,
    /** The newest lightning frame's valid time; null when no frame is held. */
    @SerialName("newest_valid_time")
    val newestValidTime: String? = null,
    /** The product's own accumulation window (10 min for MTG LI). */
    @SerialName("window_minutes")
    val windowMinutes: Double? = null,
    @SerialName("retention_minutes")
    val retentionMinutes: Double? = null,
    /** `{}` when no frame is held: every field optional. */
    val attribution: ObservedAttribution? = null,
)

// =============================================================================
// SYNC — `src/weatherbrief/observed/cells/display.py` (DISPLAY_SCHEMA
// `observed-cells-display/1`), `observed/cells_display.py::frames_status`, and
// the iOS `Models/API/ObservedCells.swift`. Every number is nullable: the node
// writes rounded floats and nulls freely, and a missing value must read as "–",
// never as zero.
// =============================================================================

/** `/api/observed/cells/frames`: overlay stamps newest first plus the stale state. */
@Serializable
data class CellFramesResponse(
    /** False when the server runs without `WB_CELLS_INGEST_ENABLED`: an answer, not an error. */
    val enabled: Boolean = false,
    val frames: List<CellFrame> = emptyList(),
    val newest: CellFrame? = null,
    val stale: Boolean = true,
    /** Shipped by the server so the client never hard-codes the threshold. */
    @SerialName("stale_after_minutes")
    val staleAfterMinutes: Double = 25.0,
    @SerialName("unavailable_since")
    val unavailableSince: String? = null,
    /** `/api/observed/cells/{stamp}.json`: `{stamp}` takes a frame's [CellFrame.displayKey]. */
    @SerialName("url_template")
    val urlTemplate: String = "/api/observed/cells/{stamp}.json",
)

@Serializable
data class CellFrame(
    /** `YYYYMMDDTHHMM`: string order is time order. */
    val stamp: String,
    @SerialName("valid_time")
    val validTime: String,
    @SerialName("received_at")
    val receivedAt: String? = null,
    @SerialName("age_minutes")
    val ageMinutes: Double? = null,
    /** `<stamp>.r<n>`: the frame's newest revision (#666). Null from a server older than revisions. */
    val key: String? = null,
    val revision: Int? = null,
) {
    /** What goes into the URL: the newest revision (immutable), else the bare stamp. */
    val displayKey: String get() = key ?: stamp
}

/**
 * One display file: one radar frame's cells, outlines and the frame's own times.
 *
 * Decoded leniently, as on iOS: `cells` is decoded element by element, so a cell missing a
 * required field is dropped, not the whole overlay.
 */
@Serializable
data class CellDisplay(
    val schema: String? = null,
    @SerialName("policy_version")
    val policyVersion: String? = null,
    @SerialName("code_revision")
    val codeRevision: String? = null,
    @SerialName("valid_time")
    val validTime: String? = null,
    @SerialName("window_minutes")
    val windowMinutes: Double? = null,
    val times: CellDisplayTimes? = null,
    /** Inputs still on their way (`["lightning"]` until its frame lands, #666): "pending", never "none". */
    val pending: List<String>? = null,
    val unavailable: List<CellUnavailable>? = null,
    /** 0 when first published, 1 once its lightning landed (#666). */
    val revision: Int? = null,
    @SerialName("rain_min_area_km2")
    val rainMinAreaKm2: Double? = null,
    @SerialName("arrow_minutes")
    val arrowMinutes: Double? = null,
    /** Tier (`rain20` / `core35` / `core41`) → polylines, each `[[lat, lon], …]`. */
    val outlines: Map<String, List<List<List<Double>>>>? = null,
    @Serializable(with = LossyListSerializer.CellList::class)
    val cells: List<DisplayCell> = emptyList(),
)

@Serializable
data class CellDisplayTimes(
    val radar: String? = null,
    val rate: String? = null,
    val lightning: String? = null,
    @SerialName("cloud_top")
    val cloudTop: String? = null,
)

@Serializable
data class CellUnavailable(
    val what: String,
    val reason: String? = null,
)

@Serializable
data class DisplayCell(
    val id: String,
    /** `rain20` | `core35` | `core41` */
    val tier: String,
    val lat: Double,
    val lon: Double,
    @SerialName("area_km2")
    val areaKm2: Double? = null,
    @SerialName("peak_dbz")
    val peakDbz: Double? = null,
    @SerialName("rate_peak_mm_h")
    val ratePeakMmH: Double? = null,
    val flashes: Double? = null,
    /** True while the frame's lightning has not landed yet (#666). */
    @SerialName("flashes_pending")
    val flashesPending: Boolean? = null,
    /** The rain rate's own time when it is older than the radar (#666). */
    @SerialName("rate_as_of")
    val rateAsOf: String? = null,
    @SerialName("top_fl")
    val topFl: Double? = null,
    val truncated: Boolean? = null,
    @SerialName("age_min")
    val ageMin: Double? = null,
    val event: String? = null,
    val trend: CellTrend? = null,
    val motion: CellMotion? = null,
    /** `[lat, lon]` after `arrow_minutes` at the current motion; null unless the motion is `available`. */
    val arrow: List<Double>? = null,
) {
    val isCore: Boolean get() = tier != "rain20"
}

@Serializable
data class CellTrend(
    /** developing | decaying | steady | mixed | new (others possible) */
    val state: String? = null,
    @SerialName("window_min")
    val windowMin: Double? = null,
    @SerialName("d_peak_db")
    val dPeakDb: Double? = null,
    @SerialName("area_ratio")
    val areaRatio: Double? = null,
    @SerialName("d_flashes")
    val dFlashes: Double? = null,
)

@Serializable
data class CellMotion(
    /** available | withheld | unsupported | no_pair (others possible) */
    val status: String? = null,
    val reason: String? = null,
    @SerialName("speed_kt")
    val speedKt: Double? = null,
    @SerialName("toward_deg")
    val towardDeg: Double? = null,
)

/** A list decoded element by element: an element that does not decode is skipped, not the list. */
open class LossyListSerializer<T>(private val element: KSerializer<T>) : KSerializer<List<T>> {
    override val descriptor: SerialDescriptor = ListSerializer(element).descriptor

    override fun deserialize(decoder: Decoder): List<T> {
        val json = decoder as? JsonDecoder ?: return ListSerializer(element).deserialize(decoder)
        val array = json.decodeJsonElement() as? JsonArray ?: return emptyList()
        return array.mapNotNull { item -> runCatching { json.json.decodeFromJsonElement(element, item) }.getOrNull() }
    }

    override fun serialize(encoder: Encoder, value: List<T>) {
        ListSerializer(element).serialize(encoder, value)
    }

    object CellList : LossyListSerializer<DisplayCell>(DisplayCell.serializer())
    object FlashList : LossyListSerializer<ObservedFlash>(ObservedFlash.serializer())
}

// ============================================================================
// Route Analyses (cross-section + model comparison)
// ============================================================================

@Serializable
data class RouteNightInterval(
    @SerialName("start_distance_nm")
    val startDistanceNm: Double = 0.0,
    @SerialName("end_distance_nm")
    val endDistanceNm: Double = 0.0,
    val phase: String = "night",
)

@Serializable
data class RouteSunAnalysis(
    @SerialName("night_intervals")
    val nightIntervals: List<RouteNightInterval> = emptyList(),
)

@Serializable
data class RouteAnalysesResponse(
    @SerialName("route_name")
    val routeName: String = "",
    @SerialName("target_date")
    val targetDate: String = "",
    @SerialName("departure_time")
    val departureTime: String = "",
    @SerialName("flight_duration_hours")
    val flightDurationHours: Double = 0.0,
    @SerialName("total_distance_nm")
    val totalDistanceNm: Double = 0.0,
    @SerialName("cruise_altitude_ft")
    val cruiseAltitudeFt: Int = 8000,
    @SerialName("flight_ceiling_ft")
    val flightCeilingFt: Int? = null,
    val models: List<String> = emptyList(),
    val analyses: List<RoutePointAnalysis> = emptyList(),
    val sun: RouteSunAnalysis? = null,
    /** The climb / cruise / descent path (#1005). Absent on older packs. */
    @SerialName("flight_path")
    val flightPath: FlightPath? = null,
    /** `"shadow"`, `"live"` or absent. Only a live path is drawn. */
    @SerialName("flight_path_mode")
    val flightPathMode: String? = null,
    /** How the corridor cloud was sampled (#1131). Absent on older packs. */
    @SerialName("cloud_corridor")
    val cloudCorridor: CloudCorridorInfo? = null,
)

/** Corridor icing of one model at one route point (#1137), per method. */
@Serializable
data class CorridorIcing(
    @SerialName("ogimet_nwp")
    val ogimetNwp: List<CorridorIcingBand> = emptyList(),
    val sfip: List<CorridorIcingBand> = emptyList(),
)

/**
 * One corridor icing band (#1137): the worst risk among the corridor's samples level by level,
 * the shares of the corridor at light+ and moderate+ (null where fewer than half the samples are
 * known), and the Graded view's opacity factor, all built on the server.
 */
@Serializable
data class CorridorIcingBand(
    @SerialName("base_ft")
    val baseFt: Double = 0.0,
    @SerialName("top_ft")
    val topFt: Double = 0.0,
    val risk: String = "none",
    @SerialName("icing_type")
    val icingType: String = "none",
    @SerialName("mean_temperature_c")
    val meanTemperatureC: Double? = null,
    @SerialName("light_share_pct")
    val lightSharePct: Double? = null,
    @SerialName("moderate_share_pct")
    val moderateSharePct: Double? = null,
    val shade: Double? = null,
)

/** Corridor cloud sampling of a briefing (#1131): a line across the track at every route point. */
@Serializable
data class CloudCorridorInfo(
    @SerialName("width_km")
    val widthKm: Double = 0.0,
    @SerialName("sample_spacing_km")
    val sampleSpacingKm: Double? = null,
    @SerialName("samples_per_point")
    val samplesPerPoint: Int? = null,
)

/**
 * The part of the server's `models/flight_path.py::FlightPath` the app reads. [profile] rows are
 * `[distance_nm, altitude_ft, time_s]` in route order.
 */
@Serializable
data class FlightPath(
    @SerialName("cruise_altitude_ft")
    val cruiseAltitudeFt: Double = 0.0,
    @SerialName("total_distance_nm")
    val totalDistanceNm: Double = 0.0,
    @SerialName("toc_nm")
    val tocNm: Double = 0.0,
    @SerialName("tod_nm")
    val todNm: Double = 0.0,
    @SerialName("cruise_reached")
    val cruiseReached: Boolean = true,
    @SerialName("peak_ft")
    val peakFt: Double = 0.0,
    val profile: List<List<Double>> = emptyList(),
)

@Serializable
data class RoutePointAnalysis(
    @SerialName("point_index")
    val pointIndex: Int = 0,
    val lat: Double = 0.0,
    val lon: Double = 0.0,
    @SerialName("distance_from_origin_nm")
    val distanceFromOriginNm: Double = 0.0,
    @SerialName("waypoint_icao")
    val waypointIcao: String? = null,
    @SerialName("waypoint_name")
    val waypointName: String? = null,
    @SerialName("interpolated_time")
    val interpolatedTime: String = "",
    @SerialName("forecast_hour")
    val forecastHour: String = "",
    @SerialName("track_deg")
    val trackDeg: Double = 0.0,
    @SerialName("wind_components")
    val windComponents: Map<String, WindComponent> = emptyMap(),
    val sounding: Map<String, SoundingAnalysis> = emptyMap(),
    @SerialName("model_divergence")
    val modelDivergence: List<ModelDivergence> = emptyList(),
    @SerialName("cruise_temperature_c")
    val cruiseTemperatureC: Map<String, Double>? = null,
    /** Altitude of the flight path at this point (#1005). Absent on older packs. */
    @SerialName("planned_altitude_ft")
    val plannedAltitudeFt: Double? = null,
    /** `"climb"`, `"cruise"` or `"descent"`. Absent on older packs. */
    val phase: String? = null,
    /**
     * Cloud in a line across the track (#1131): model -> layers built on the server from the
     * most cloud in the corridor. A model missing here has no corridor data at this point; an
     * empty list is a clear corridor.
     */
    @SerialName("corridor_cloud_layers")
    val corridorCloudLayers: Map<String, List<EnhancedCloudLayer>>? = null,
    /**
     * Icing in the same corridor (#1137): model -> bands per method. A model missing here has
     * no corridor icing at this point.
     */
    @SerialName("corridor_icing")
    val corridorIcing: Map<String, CorridorIcing>? = null,
) {
    val id: Int
        get() = pointIndex
}

@Serializable
data class SldZone(
    @SerialName("base_ft")
    val baseFt: Double = 0.0,
    @SerialName("top_ft")
    val topFt: Double = 0.0,
    val risk: String = "light",
    val mechanism: String? = null,
)

@Serializable
data class SoundingAnalysis(
    val indices: ThermodynamicIndices? = null,
    @SerialName("cloud_layers")
    val cloudLayers: List<EnhancedCloudLayer>? = null,
    @SerialName("nwp_cloud_layers")
    val nwpCloudLayers: List<EnhancedCloudLayer>? = null,
    @SerialName("icing_zones")
    val icingZones: List<IcingZone>? = null,
    @SerialName("icing_ogimet_nwp_zones")
    val icingOgimetNwpZones: List<IcingZone>? = null,
    @SerialName("sfip_zones")
    val sfipZones: List<SfipZone>? = null,
    @SerialName("ieng_icing_zones")
    val iengIcingZones: List<IcingZone>? = null,
    @SerialName("sld_zones")
    val sldZones: List<SldZone>? = null,
    @SerialName("inversion_layers")
    val inversionLayers: List<InversionLayer>? = null,
    val convective: ConvectiveAssessment? = null,
    @SerialName("convective_nwp")
    val convectiveNwp: ConvectiveAssessment? = null,
    @SerialName("vertical_motion")
    val verticalMotion: VerticalMotionAssessment? = null,
    @SerialName("cloud_cover_low_pct")
    val cloudCoverLowPct: Double? = null,
    @SerialName("cloud_cover_mid_pct")
    val cloudCoverMidPct: Double? = null,
    @SerialName("cloud_cover_high_pct")
    val cloudCoverHighPct: Double? = null,
    /** 2 m dewpoint (°C) for the route graph's dewpoint line (#948). */
    @SerialName("dewpoint_2m_c")
    val dewpoint2mC: Double? = null,
    @SerialName("nwp_cloud_diagnostics")
    val nwpCloudDiagnostics: NWPCloudDiagnostics? = null,
)

@Serializable
data class NWPCloudDiagnostics(
    val low: NWPCloudLayerDiag = NWPCloudLayerDiag(),
    val mid: NWPCloudLayerDiag = NWPCloudLayerDiag(),
    val high: NWPCloudLayerDiag = NWPCloudLayerDiag(),
    @SerialName("ceiling_ft")
    val ceilingFt: Double? = null,
)

@Serializable
data class NWPCloudLayerDiag(
    @SerialName("cover_pct")
    val coverPct: Double? = null,
    @SerialName("base_ft")
    val baseFt: Double? = null,
    @SerialName("top_ft")
    val topFt: Double? = null,
)

@Serializable
data class ThermodynamicIndices(
    @SerialName("lcl_altitude_ft")
    val lclAltitudeFt: Double? = null,
    @SerialName("lcl_pressure_hpa")
    val lclPressureHpa: Double? = null,
    @SerialName("lfc_altitude_ft")
    val lfcAltitudeFt: Double? = null,
    @SerialName("lfc_pressure_hpa")
    val lfcPressureHpa: Double? = null,
    @SerialName("el_altitude_ft")
    val elAltitudeFt: Double? = null,
    @SerialName("el_pressure_hpa")
    val elPressureHpa: Double? = null,
    @SerialName("cape_surface_jkg")
    val capeSurfaceJkg: Double? = null,
    @SerialName("cin_surface_jkg")
    val cinSurfaceJkg: Double? = null,
    @SerialName("lifted_index")
    val liftedIndex: Double? = null,
    @SerialName("k_index")
    val kIndex: Double? = null,
    @SerialName("total_totals")
    val totalTotals: Double? = null,
    @SerialName("precipitable_water_mm")
    val precipitableWaterMm: Double? = null,
    @SerialName("freezing_level_ft")
    val freezingLevelFt: Double? = null,
    @SerialName("minus10c_level_ft")
    val minus10cLevelFt: Double? = null,
    @SerialName("minus20c_level_ft")
    val minus20cLevelFt: Double? = null,
    @SerialName("bulk_shear_0_6km_kt")
    val bulkShear06kmKt: Double? = null,
    @SerialName("bulk_shear_0_1km_kt")
    val bulkShear01kmKt: Double? = null,
    @SerialName("sounding_ceiling_ft")
    val soundingCeilingFt: Double? = null,
    @SerialName("nwp_ceiling_ft")
    val nwpCeilingFt: Double? = null,
)

typealias SoundingIndicesResponse = ThermodynamicIndices

@Serializable
data class EnhancedCloudLayer(
    @SerialName("base_ft")
    val baseFt: Double = 0.0,
    @SerialName("top_ft")
    val topFt: Double = 0.0,
    @SerialName("base_pressure_hpa")
    val basePressureHpa: Double? = null,
    @SerialName("top_pressure_hpa")
    val topPressureHpa: Double? = null,
    @SerialName("thickness_ft")
    val thicknessFt: Double? = null,
    val coverage: String? = null,
    @SerialName("mean_dewpoint_depression_c")
    val meanDewpointDepressionC: Double? = null,
    @SerialName("mean_cloud_cover_pct")
    val meanCloudCoverPct: Double? = null,
    /** Corridor layers only (#1131): share (%) of the corridor at FEW or more. */
    @SerialName("cloudy_share_pct")
    val cloudySharePct: Double? = null,
    /** Corridor layers only (#1131): share (%) of the corridor at BKN or more. */
    @SerialName("bkn_share_pct")
    val bknSharePct: Double? = null,
    /** Corridor layers only (#1131): the Graded view's opacity factor (0..1), built on the server. */
    val shade: Double? = null,
)

@Serializable
data class IcingZone(
    @SerialName("base_ft")
    val baseFt: Double = 0.0,
    @SerialName("top_ft")
    val topFt: Double = 0.0,
    @SerialName("base_pressure_hpa")
    val basePressureHpa: Double? = null,
    @SerialName("top_pressure_hpa")
    val topPressureHpa: Double? = null,
    val risk: String = "none",
    @SerialName("icing_type")
    val icingType: String = "none",
    @SerialName("mean_temperature_c")
    val meanTemperatureC: Double? = null,
    @SerialName("mean_rh_pct")
    val meanRhPct: Double? = null,
    @SerialName("mean_icing_index")
    val meanIcingIndex: Double? = null,
)

@Serializable
@OptIn(kotlinx.serialization.ExperimentalSerializationApi::class)
data class SfipZone(
    @SerialName("base_ft")
    val baseFt: Double = 0.0,
    @SerialName("top_ft")
    val topFt: Double = 0.0,
    @SerialName("base_pressure_hpa")
    val basePressureHpa: Double? = null,
    @SerialName("top_pressure_hpa")
    val topPressureHpa: Double? = null,
    val risk: String = "none",
    @SerialName("icing_type")
    val icingType: String = "none",
    @SerialName("mean_sfip_100")
    @kotlinx.serialization.json.JsonNames("mean_sfip100")
    val meanSfip100: Double? = null,
    @SerialName("mean_temperature_c")
    val meanTemperatureC: Double? = null,
    @SerialName("mean_rh_pct")
    val meanRhPct: Double? = null,
    val variant: String? = null,
)

@Serializable
data class InversionLayer(
    @SerialName("base_ft")
    val baseFt: Double = 0.0,
    @SerialName("top_ft")
    val topFt: Double = 0.0,
    @SerialName("base_pressure_hpa")
    val basePressureHpa: Double? = null,
    @SerialName("top_pressure_hpa")
    val topPressureHpa: Double? = null,
    @SerialName("strength_c")
    val strengthC: Double = 0.0,
    @SerialName("base_temp_c")
    val baseTempC: Double? = null,
    @SerialName("top_temp_c")
    val topTempC: Double? = null,
    @SerialName("surface_based")
    val surfaceBased: Boolean? = null,
)

@Serializable
data class ConvectiveAssessment(
    @SerialName("risk_level")
    val riskLevel: String = "none",
    @SerialName("cape_jkg")
    val capeJkg: Double? = null,
    @SerialName("cin_jkg")
    val cinJkg: Double? = null,
    @SerialName("lcl_ft")
    val lclFt: Double? = null,
    @SerialName("lfc_ft")
    val lfcFt: Double? = null,
    @SerialName("el_ft")
    val elFt: Double? = null,
    @SerialName("base_ft")
    val baseFt: Double? = null,
    @SerialName("top_ft")
    val topFt: Double? = null,
    @SerialName("cover_pct")
    val coverPct: Double? = null,
    @SerialName("bulk_shear_0_6km_kt")
    val bulkShear06kmKt: Double? = null,
    @SerialName("lifted_index")
    val liftedIndex: Double? = null,
    @SerialName("k_index")
    val kIndex: Double? = null,
    @SerialName("total_totals")
    val totalTotals: Double? = null,
    @SerialName("severe_modifiers")
    val severeModifiers: List<String>? = null,
    val method: String? = null,
)

@Serializable
data class VerticalMotionAssessment(
    val classification: String = "unavailable",
    @SerialName("max_omega_pa_s")
    val maxOmegaPaS: Double? = null,
    @SerialName("max_w_fpm")
    val maxWFpm: Double? = null,
    @SerialName("max_w_level_ft")
    val maxWLevelFt: Double? = null,
    @SerialName("cat_risk_layers")
    val catRiskLayers: List<CATRiskLayer>? = null,
    @SerialName("e_shear_layers")
    val eShearLayers: List<CATRiskLayer>? = null,
)

@Serializable
data class CATRiskLayer(
    @SerialName("base_ft")
    val baseFt: Double = 0.0,
    @SerialName("top_ft")
    val topFt: Double = 0.0,
    @SerialName("base_pressure_hpa")
    val basePressureHpa: Double? = null,
    @SerialName("top_pressure_hpa")
    val topPressureHpa: Double? = null,
    @SerialName("richardson_number")
    val richardsonNumber: Double? = null,
    @SerialName("wind_shear_kt_per_1000ft")
    val windShearKtPer1000ft: Double? = null,
    val risk: String = "none",
)

@Serializable
data class ModelDivergence(
    val variable: String = "",
    @SerialName("model_values")
    val modelValues: Map<String, Double> = emptyMap(),
    val mean: Double = 0.0,
    val spread: Double = 0.0,
    val agreement: String = "good",
)

// ============================================================================
// Elevation Profile
// ============================================================================

@Serializable
data class ElevationResponse(
    @SerialName("route_name")
    val routeName: String = "",
    val points: List<ElevationPoint> = emptyList(),
    @SerialName("max_elevation_ft")
    val maxElevationFt: Double = 0.0,
    @SerialName("total_distance_nm")
    val totalDistanceNm: Double = 0.0,
)

@Serializable
data class ElevationPoint(
    @SerialName("distance_nm")
    val distanceNm: Double = 0.0,
    @SerialName("elevation_ft")
    val elevationFt: Double = 0.0,
    val lat: Double = 0.0,
    val lon: Double = 0.0,
)

// ============================================================================
// Sounding Profile (Skew-T)
// ============================================================================

@Serializable
data class SoundingProfileResponse(
    @SerialName("point_index")
    val pointIndex: Int = 0,
    val lat: Double = 0.0,
    val lon: Double = 0.0,
    @SerialName("distance_from_origin_nm")
    val distanceFromOriginNm: Double = 0.0,
    @SerialName("waypoint_icao")
    val waypointIcao: String? = null,
    @SerialName("waypoint_name")
    val waypointName: String? = null,
    @SerialName("interpolated_time")
    val interpolatedTime: String = "",
    val model: String = "",
    @SerialName("cruise_altitude_ft")
    val cruiseAltitudeFt: Int = 8000,
    @SerialName("track_deg")
    val trackDeg: Double? = null,
    @SerialName("terrain_elevation_ft")
    val terrainElevationFt: Double? = null,
    val levels: List<SoundingProfileLevel> = emptyList(),
    @SerialName("parcel_path")
    val parcelPath: List<ParcelPoint>? = null,
    val indices: ThermodynamicIndices? = null,
    @SerialName("cloud_layers")
    val cloudLayers: List<EnhancedCloudLayer>? = null,
    @SerialName("nwp_cloud_layers")
    val nwpCloudLayers: List<EnhancedCloudLayer>? = null,
    @SerialName("icing_zones")
    val icingZones: List<IcingZone>? = null,
    @SerialName("icing_ogimet_nwp_zones")
    val icingOgimetNwpZones: List<IcingZone>? = null,
    @SerialName("sfip_zones")
    val sfipZones: List<SfipZone>? = null,
    @SerialName("inversion_layers")
    val inversionLayers: List<InversionLayer>? = null,
    val convective: ConvectiveAssessment? = null,
)

@Serializable
@OptIn(kotlinx.serialization.ExperimentalSerializationApi::class)
data class SoundingProfileLevel(
    @SerialName("pressure_hpa")
    val pressureHpa: Double = 0.0,
    @SerialName("altitude_ft")
    val altitudeFt: Double? = null,
    @SerialName("temperature_c")
    val temperatureC: Double = 0.0,
    @SerialName("dewpoint_c")
    val dewpointC: Double? = null,
    @SerialName("wind_speed_kt")
    val windSpeedKt: Double? = null,
    @SerialName("wind_direction_deg")
    val windDirectionDeg: Double? = null,
    @SerialName("relative_humidity_pct")
    val relativeHumidityPct: Double? = null,
    @SerialName("dewpoint_depression_c")
    val dewpointDepressionC: Double? = null,
    @SerialName("wet_bulb_c")
    val wetBulbC: Double? = null,
    @SerialName("theta_e_k")
    val thetaEK: Double? = null,
    @SerialName("lapse_rate_c_per_km")
    val lapseRateCPerKm: Double? = null,
    @SerialName("icing_index")
    val icingIndex: Double? = null,
    @SerialName("icing_index_nwp")
    val icingIndexNwp: Double? = null,
    @SerialName("sfip_100")
    @kotlinx.serialization.json.JsonNames("sfip")
    val sfip100: Double? = null,
    @SerialName("cloud_liquid_water_g_kg")
    val cloudLiquidWaterGKg: Double? = null,
    @SerialName("cloud_liquid_water_g_m3")
    val cloudLiquidWaterGM3: Double? = null,
    @SerialName("ice_mixing_ratio_g_kg")
    val iceMixingRatioGKg: Double? = null,
    @SerialName("cloud_area_fraction_pct")
    val cloudAreaFractionPct: Double? = null,
    @SerialName("richardson_number")
    val richardsonNumber: Double? = null,
    @SerialName("vertical_velocity_pa_s")
    val verticalVelocityPaS: Double? = null,
    @SerialName("omega_pa_s")
    val omegaPaS: Double? = null,
    @SerialName("w_fpm")
    val wFpm: Double? = null,
)

@Serializable
data class ParcelPoint(
    @SerialName("pressure_hpa")
    val pressureHpa: Double = 0.0,
    @SerialName("temperature_c")
    val temperatureC: Double = 0.0,
)

typealias ParcelPathPointResponse = ParcelPoint

// ============================================================================
// Alternates
// ============================================================================

@Serializable
data class AlternatesResponse(
    @SerialName("weather_picks")
    val weatherPicks: List<AlternateAxisPick>? = null,
    val candidates: List<AlternateAirport> = emptyList(),
    @SerialName("destination_icao")
    val destinationIcao: String? = null,
    @SerialName("search_radius_nm")
    val searchRadiusNm: Double? = null,
    @SerialName("eval_hour")
    val evalHour: String? = null,
    val requirement: AlternateRequirement? = null,
)

typealias RouteAlternates = AlternatesResponse

@Serializable
data class AlternateAirport(
    val icao: String = "",
    val name: String = "",
    val lat: Double = 0.0,
    val lon: Double = 0.0,
    @SerialName("elevation_ft")
    val elevationFt: Int? = null,
    @SerialName("distance_to_dest_nm")
    val distanceToDestNm: Double = 0.0,
    @SerialName("bearing_from_dest_deg")
    val bearingFromDestDeg: Double = 0.0,
    val axis: String = "",
    @SerialName("is_enroute")
    val isEnroute: Boolean = false,
    @SerialName("worst_category")
    val worstCategory: String = "",
    @SerialName("ceiling_ft")
    val ceilingFt: Int? = null,
    @SerialName("visibility_sm")
    val visibilitySm: Double? = null,
    @SerialName("wind_speed_kt")
    val windSpeedKt: Double? = null,
    @SerialName("wind_direction_deg")
    val windDirectionDeg: Double? = null,
    @SerialName("wind_gust_kt")
    val windGustKt: Double? = null,
    @SerialName("best_runway")
    val bestRunway: RunwayWind? = null,
    val trend: String = "steady",
    @SerialName("eval_plus1h_category")
    val evalPlus1hCategory: String? = null,
    @SerialName("per_model_categories")
    val perModelCategories: Map<String, String> = emptyMap(),
    val status: String = "unavailable",
    val summary: String = "",
    @SerialName("longest_runway_ft")
    val longestRunwayFt: Int? = null,
    @SerialName("has_hard_surface")
    val hasHardSurface: Boolean = false,
    @SerialName("has_lighted_runway")
    val hasLightedRunway: Boolean = false,
    @SerialName("has_fuel")
    val hasFuel: Boolean = false,
    @SerialName("is_border_entry")
    val isBorderEntry: Boolean = false,
    @SerialName("has_metar")
    val hasMetar: Boolean = false,
    @SerialName("has_taf")
    val hasTaf: Boolean = false,
    @SerialName("taf_category_at_eta")
    val tafCategoryAtEta: String? = null,
    @SerialName("taf_ceiling_ft")
    val tafCeilingFt: Int? = null,
    @SerialName("taf_visibility_sm")
    val tafVisibilitySm: Double? = null,
    @SerialName("metar_category")
    val metarCategory: String? = null,
    @SerialName("obs_proxy")
    val obsProxy: ObsProxy? = null,
    @SerialName("operational_flags")
    val operationalFlags: List<OperationalFlag> = emptyList(),
    @SerialName("score_breakdown")
    val scoreBreakdown: Map<String, Double> = emptyMap(),
    val score: Double = 0.0,
    val qual: AlternateQual? = null,
) {
    val id: String
        get() = icao

    val resolvedStatus: Assessment
        get() = Assessment.fromString(status)
}

@Serializable
data class OperationalFlag(
    val key: String = "",
    val label: String = "",
    val status: String = "",
    val detail: String = "",
)

@Serializable
data class AlternateAxisPick(
    val axis: String = "",
    val label: String = "",
    val airport: AlternateAirport,
) {
    val id: String
        get() = "${axis}_${airport.icao}"
}

@Serializable
data class AlternateQual(
    @SerialName("faa_standard")
    val faaStandard: Boolean? = null,
    @SerialName("easa_standard")
    val easaStandard: Boolean? = null,
    @SerialName("taf_verified")
    val tafVerified: Boolean? = null,
    @SerialName("ceiling_margin_ft")
    val ceilingMarginFt: Int? = null,
    @SerialName("vis_margin_m")
    val visMarginM: Int? = null,
    val disqualifier: String? = null,
)

@Serializable
data class AlternateRequirement(
    @SerialName("eval_window_start")
    val evalWindowStart: String = "",
    @SerialName("eval_window_end")
    val evalWindowEnd: String = "",
    @SerialName("worst_ceiling_ft")
    val worstCeilingFt: Int? = null,
    @SerialName("worst_visibility_sm")
    val worstVisibilitySm: Double? = null,
    @SerialName("worst_visibility_m")
    val worstVisibilityM: Int? = null,
    @SerialName("worst_category")
    val worstCategory: String? = null,
    @SerialName("has_ts_risk")
    val hasTsRisk: Boolean = false,
    @SerialName("taf_in_window")
    val tafInWindow: Boolean = false,
    val faa: RegAlternateTrigger? = null,
    val easa: RegAlternateTrigger? = null,
)

@Serializable
data class RegAlternateTrigger(
    val status: String = "",
    val rule: String = "",
    val reason: String = "",
    @SerialName("ceiling_threshold_ft")
    val ceilingThresholdFt: Int = 0,
    @SerialName("visibility_threshold")
    val visibilityThreshold: String = "",
)

// ============================================================================
// Flexible Departure / Timing Scenarios (#357, Android port #893)
// ============================================================================
//
// Mirrors of the server `time_scan.py` DTO family, matching iOS `TimeOptionsResponse.swift`.
// The scan is per briefing pack, not per flight: `GET /api/flights/{id}/packs/{ts}/time-options`
// returns `{ "status": TimeScanStatus|null, "scan": TimeWindowScan|null }`. Datetimes stay ISO
// strings. Every field has a default so a missing key degrades that field (WbJson coerces
// unknown enum values to the default) instead of failing the whole poll.

/** Job lifecycle. `PENDING`/`RUNNING` are non-terminal (keep polling); the rest are terminal. */
@Serializable
enum class TimeScanJobStatus {
    @SerialName("pending")
    PENDING,

    @SerialName("running")
    RUNNING,

    @SerialName("done")
    DONE,

    @SerialName("failed")
    FAILED,

    @SerialName("skipped")
    SKIPPED,
}

/**
 * Small polling-status sidecar. `SKIPPED` carries a machine [reason] (`no_alternate_time`,
 * `flexibility_none`, ...). An unknown status decodes to the terminal [TimeScanJobStatus.DONE]
 * so schema drift never spins the poll forever (same as iOS).
 */
@Serializable
data class TimeScanStatusDTO(
    val status: TimeScanJobStatus = TimeScanJobStatus.DONE,
    val flexibility: FlightFlexibility = FlightFlexibility.NONE,
    val reason: String = "",
    @SerialName("updated_at")
    val updatedAt: String = "",
)

/** Result of a multi-model check of one candidate (on-tap confirm, or in-window at scan time). */
@Serializable
data class TimeConfirmationDTO(
    @SerialName("models_checked")
    val modelsChecked: List<String> = emptyList(),
    val assessment: String = "",
    @SerialName("assessment_reason")
    val assessmentReason: String = "",
    @SerialName("per_model_reasons")
    val perModelReasons: Map<String, String> = emptyMap(),
    @SerialName("better_than_baseline")
    val betterThanBaseline: Boolean = false,
    val improves: List<String> = emptyList(),
    val worsens: List<String> = emptyList(),
    @SerialName("confirmed_at")
    val confirmedAt: String = "",
)

/**
 * Per-candidate model-coverage label: `CONFIRMED_IN_WINDOW` (every model's window covers it),
 * `ECMWF_ONLY` (provisional, offers "Check all models"), `CONFIRMED` (user-tapped check).
 */
@Serializable
enum class TimeConfidence {
    @SerialName("confirmed_in_window")
    CONFIRMED_IN_WINDOW,

    @SerialName("ecmwf_only")
    ECMWF_ONLY,

    @SerialName("confirmed")
    CONFIRMED,
}

/** One graded departure time. */
@Serializable
data class TimeCandidate(
    @SerialName("departure_time")
    val departureTime: String = "",
    @SerialName("departure_shift_hours")
    val departureShiftHours: Double = 0.0,
    /** Per-route-point ETAs the grade read (audit trail). */
    @SerialName("valid_times")
    val validTimes: List<String> = emptyList(),
    val assessment: String = "",
    @SerialName("assessment_reason")
    val assessmentReason: String = "",
    @SerialName("models_used")
    val modelsUsed: List<String> = emptyList(),
    val improves: List<String> = emptyList(),
    val worsens: List<String> = emptyList(),
    val margin: Double = 0.0,
    val confidence: TimeConfidence = TimeConfidence.ECMWF_ONLY,
    @SerialName("is_baseline")
    val isBaseline: Boolean = false,
    @SerialName("is_alternate")
    val isAlternate: Boolean = false,
    val confirmed: TimeConfirmationDTO? = null,
    /** True while an on-tap confirm is queued or running for this candidate. */
    @SerialName("confirm_pending")
    val confirmPending: Boolean = false,
) {
    /** Departure time is unique within a scan. */
    val id: String
        get() = departureTime

    /** Once confirmed, the multi-model grade replaces the provisional one. */
    val effectiveAssessment: Assessment
        get() = Assessment.fromString(confirmed?.assessment ?: assessment)
}

/** The searched departure window and what clipped it. */
@Serializable
data class TimeWindowDTO(
    val start: String = "",
    val end: String = "",
    @SerialName("daylight_clipped")
    val daylightClipped: Boolean = false,
    @SerialName("horizon_clipped")
    val horizonClipped: Boolean = false,
    /** Previous-day mode where part of the daylight window has already elapsed. */
    @SerialName("past_clipped")
    val pastClipped: Boolean = false,
)

/** The planned departure graded through the same path as the candidates. */
@Serializable
data class TimeBaselineDTO(
    @SerialName("departure_time")
    val departureTime: String = "",
    val assessment: String = "",
    @SerialName("assessment_reason")
    val assessmentReason: String = "",
)

/** The `time_options.json` artifact: everything the scenario panel renders. */
@Serializable
data class TimeWindowScanDTO(
    val flexibility: FlightFlexibility = FlightFlexibility.NONE,
    val baseline: TimeBaselineDTO = TimeBaselineDTO(),
    /** Null for pure "alternate" mode. */
    val window: TimeWindowDTO? = null,
    val candidates: List<TimeCandidate> = emptyList(),
    /** Daylight hours refused because some model's coverage didn't span them. */
    @SerialName("refused_times")
    val refusedTimes: List<String> = emptyList(),
    @SerialName("generated_at")
    val generatedAt: String = "",
)

/** Poll shape of `GET .../packs/{ts}/time-options`. */
@Serializable
data class TimeOptionsResponse(
    val status: TimeScanStatusDTO? = null,
    val scan: TimeWindowScanDTO? = null,
) {
    /** Keep polling: the scan is pending/running, a confirm is in flight, or nothing exists yet. */
    val isNonTerminal: Boolean
        get() {
            val s = status?.status
            return s == TimeScanJobStatus.PENDING || s == TimeScanJobStatus.RUNNING ||
                anyConfirmPending || (status == null && scan == null)
        }

    /** The server allows one confirm at a time per pack, so the panel disables every check meanwhile. */
    val anyConfirmPending: Boolean
        get() = scan?.candidates?.any { it.confirmPending } == true
}

/** Body of `POST .../time-options/confirm`: identifies the candidate by its departure time. */
@Serializable
data class ConfirmTimeOptionRequest(
    @SerialName("departure_time")
    val departureTime: String,
)

// ============================================================================
// Airport Weather & Forecast / Historical Maps
// ============================================================================

@Serializable
data class AirportWeatherResponse(
    val icao: String = "",
    val name: String = "",
    val lat: Double = 0.0,
    val lon: Double = 0.0,
    @SerialName("elevation_ft")
    val elevationFt: Int? = null,
    @SerialName("runway_ends")
    val runwayEnds: List<RunwayEnd> = emptyList(),
    @SerialName("forecast_day")
    val forecastDay: Int = 0,
    val date: String = "",
    @SerialName("model_init_times")
    val modelInitTimes: Map<String, String> = emptyMap(),
    val hours: List<AirportHourEntry> = emptyList(),
    @SerialName("day_summary")
    val daySummary: Map<String, AirportWeatherDaySummary>? = null,
)

@Serializable
data class AirportHourEntry(
    @SerialName("hour_utc")
    val hourUtc: Int = 0,
    val consensus: Map<String, String>? = null,
    val models: Map<String, AirportWeatherModelEntry> = emptyMap(),
) {
    val id: Int
        get() = hourUtc
}

@Serializable
data class AirportWeatherModelEntry(
    val category: String? = null,
    @SerialName("wind_dir")
    val windDir: Double? = null,
    @SerialName("wind_speed_kt")
    val windSpeedKt: Double? = null,
    @SerialName("wind_gust_kt")
    val windGustKt: Double? = null,
    @SerialName("crosswind_kt")
    val crosswindKt: Double? = null,
    @SerialName("headwind_kt")
    val headwindKt: Double? = null,
    @SerialName("best_runway")
    val bestRunway: String? = null,
    @SerialName("all_runways")
    val allRunways: List<RunwayWind>? = null,
    @SerialName("ceiling_ft")
    val ceilingFt: Double? = null,
    @SerialName("lcl_ft")
    val lclFt: Double? = null,
    @SerialName("visibility_m")
    val visibilityM: Double? = null,
    @SerialName("cape_jkg")
    val capeJkg: Double? = null,
    @SerialName("convective_risk")
    val convectiveRisk: String? = null,
    @SerialName("cloud_cover_pct")
    val cloudCoverPct: Double? = null,
    @SerialName("cloud_low_pct")
    val cloudLowPct: Double? = null,
    @SerialName("cloud_mid_pct")
    val cloudMidPct: Double? = null,
    @SerialName("cloud_high_pct")
    val cloudHighPct: Double? = null,
    @SerialName("precip_mm")
    val precipMm: Double? = null,
    @SerialName("rain_mm")
    val rainMm: Double? = null,
    @SerialName("snowfall_cm")
    val snowfallCm: Double? = null,
    @SerialName("freezing_level_ft")
    val freezingLevelFt: Double? = null,
    @SerialName("temperature_c")
    val temperatureC: Double? = null,
    @SerialName("dewpoint_c")
    val dewpointC: Double? = null,
    @SerialName("pressure_hpa")
    val pressureHpa: Double? = null,
    @SerialName("weather_code")
    val weatherCode: Int? = null,
    @SerialName("taf_applicable_lines")
    val tafApplicableLines: List<Int>? = null,
)

@Serializable
data class AirportWeatherDaySummary(
    @SerialName("worst_category")
    val worstCategory: String? = null,
    @SerialName("max_crosswind_kt")
    val maxCrosswindKt: Double? = null,
    @SerialName("max_wind_speed_kt")
    val maxWindSpeedKt: Double? = null,
    @SerialName("max_wind_gust_kt")
    val maxWindGustKt: Double? = null,
    @SerialName("min_ceiling_ft")
    val minCeilingFt: Double? = null,
    @SerialName("max_cape_jkg")
    val maxCapeJkg: Double? = null,
    @SerialName("worst_convective_risk")
    val worstConvectiveRisk: String? = null,
    @SerialName("total_precip_mm")
    val totalPrecipMm: Double? = null,
)

@Serializable
data class ForecastDaysResponse(
    val days: List<ForecastDayEntry> = emptyList(),
    @SerialName("max_day")
    val maxDay: Int? = null,
)

/** One day of `/api/maps/forecast/days` (`compute_day_availability` on the server). */
@Serializable
data class ForecastDayEntry(
    val day: Int = 0,
    val date: String = "",
    /** False when the day is beyond the current model horizon (no hours yet). */
    val available: Boolean = true,
    /** Sorted UTC sample hours that have data (plain ints on the wire). */
    val hours: List<Int> = emptyList(),
    /** Models present across those hours. */
    val models: List<String> = emptyList(),
) {
    val id: Int
        get() = day
}
