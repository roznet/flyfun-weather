// SYNC: iOS app/flyfun-weather/flyfun-weather/Models/API/AirportDaysResponse.swift
//       web web/ts/adapters/maps-adapter.ts (AirportDaysResponse)
package aero.flyfun.weather.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

// ============================================================================
// Airport Days view (`GET /api/maps/airport-days?icao=`, #1158)
// ============================================================================

/**
 * One airport over every day of the forecast-map grid: every mode (worst, majority, each model)
 * per sample hour plus a per-day summary. The server computes all of it; the Days view only lays it
 * out. Shared fixture: `app/fixtures/api/airport-days.json`.
 */
@Serializable
data class AirportDaysResponse(
    val icao: String = "",
    val lat: Double? = null,
    val lon: Double? = null,
    @SerialName("generated_at") val generatedAt: String? = null,
    /** The grid's sample hours: the shared header of every strip. */
    val hours: List<Int> = emptyList(),
    val modes: List<String> = emptyList(),
    @SerialName("model_init_times") val modelInitTimes: Map<String, String> = emptyMap(),
    val days: List<AirportDaysDay> = emptyList(),
    @SerialName("missing_slots") val missingSlots: List<String> = emptyList(),
)

@Serializable
data class AirportDaysDay(
    /** Relative day, 0 = today (the `fc.day` value). */
    val day: Int = 0,
    /** ISO date `YYYY-MM-DD`. */
    val date: String = "",
    /** This day's sample hours (D+6 has only 06/12/18). */
    val hours: List<Int> = emptyList(),
    val models: List<String> = emptyList(),
    val agreement: String? = null,
    /** Hours at which the models disagree on the category. */
    @SerialName("split_hours") val splitHours: Int = 0,
    /** One entry per [hours] entry. */
    val slots: List<AirportDaysSlotMeta> = emptyList(),
    /** Mode token → values. A model absent on this day has no entry. */
    val modes: Map<String, AirportDaysModeBlock> = emptyMap(),
)

@Serializable
data class AirportDaysSlotMeta(
    val hour: Int = 0,
    @SerialName("valid_time") val validTime: String? = null,
    /** `day` / `twilight` / `night`. */
    val phase: String? = null,
    /** The hour is over (one hour of grace). */
    val past: Boolean = false,
    val agreement: String? = null,
    val stale: Boolean = false,
) {
    val isDaylight: Boolean get() = phase == null || phase == "day"
}

@Serializable
data class AirportDaysModeBlock(
    /** One entry per day hour; null where this mode has no value at that hour. */
    val slots: List<AirportDaysSlotValues?> = emptyList(),
    val summary: AirportDaysSummary? = null,
)

@Serializable
data class AirportDaysSlotValues(
    @SerialName("flight_category") val flightCategory: String? = null,
    @SerialName("ceiling_ft") val ceilingFt: Double? = null,
    @SerialName("visibility_m") val visibilityM: Double? = null,
    @SerialName("wind_dir_deg") val windDirDeg: Double? = null,
    @SerialName("wind_speed_kt") val windSpeedKt: Double? = null,
    @SerialName("wind_gust_kt") val windGustKt: Double? = null,
    @SerialName("crosswind_kt") val crosswindKt: Double? = null,
    @SerialName("convective_risk") val convectiveRisk: String? = null,
    @SerialName("alt_required") val altRequired: Boolean? = null,
)

@Serializable
data class AirportDaysSummary(
    @SerialName("lowest_ceiling_ft") val lowestCeilingFt: Double? = null,
    @SerialName("lowest_ceiling_hour") val lowestCeilingHour: Int? = null,
    @SerialName("lowest_visibility_m") val lowestVisibilityM: Double? = null,
    @SerialName("max_wind") val maxWind: Wind? = null,
    @SerialName("max_crosswind_kt") val maxCrosswindKt: Double? = null,
    val convective: Convective? = null,
    @SerialName("alt_required") val altRequired: Boolean? = null,
    @SerialName("temp_min_c") val tempMinC: Double? = null,
    @SerialName("temp_max_c") val tempMaxC: Double? = null,
    @SerialName("lowest_freezing_level_ft") val lowestFreezingLevelFt: Double? = null,
    @SerialName("worst_category") val worstCategory: String? = null,
) {
    @Serializable
    data class Wind(
        @SerialName("dir_deg") val dirDeg: Double? = null,
        @SerialName("speed_kt") val speedKt: Double = 0.0,
        val hour: Int = 0,
        @SerialName("gust_kt") val gustKt: Double? = null,
    )

    @Serializable
    data class Convective(val risk: String = "", val hour: Int = 0)
}
