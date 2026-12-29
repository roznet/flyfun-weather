// SYNC: iOS app/flyfun-weather/flyfun-weather/Models/API/AirportDaysResponse.swift (AirportDaysFormat, WindyLink)
//       web web/ts/visualization/airport-days-view.ts, web/ts/utils.ts (buildWindyUrl)
package aero.flyfun.weather.ui.map

import aero.flyfun.weather.model.AirportDaysDay
import aero.flyfun.weather.model.AirportDaysResponse
import aero.flyfun.weather.model.AirportDaysSummary
import aero.flyfun.weather.model.ForecastModelMode
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneOffset
import java.time.format.TextStyle
import java.util.Locale
import kotlin.math.roundToInt

/**
 * The Days view's wording and layout rules (#1158), shared by the view and its tests. A port of the
 * pure helpers of `web/ts/visualization/airport-days-view.ts`: it formats what the server sent and
 * computes no weather.
 */
object AirportDaysFormat {
    val MODES = listOf("worst", "majority", "gfs", "icon", "ecmwf")
    val MODEL_ROWS = listOf("gfs", "icon", "ecmwf")

    /** Where a bar reaches full width (same scales as the web). */
    const val BAR_FULL_CEILING_FT = 5000.0
    const val BAR_FULL_VISIBILITY_M = 10000.0
    const val BAR_FULL_WIND_KT = 40.0

    fun modeLabel(mode: String): String = when (mode) {
        "worst" -> "Worst"
        "majority" -> "Majority"
        else -> mode.uppercase(Locale.US)
    }

    fun hh(h: Int): String = String.format(Locale.US, "%02d", h)

    /** "Thu 31" from an ISO date (UTC). */
    fun dayLabel(date: String): String = runCatching {
        val d = LocalDate.parse(date)
        "${d.dayOfWeek.getDisplayName(TextStyle.SHORT, Locale.US)} ${d.dayOfMonth}"
    }.getOrDefault(date)

    /** Ceiling as the card writes it: a number, "none" when there is no ceiling. */
    fun ceilingText(ft: Double?): String = when {
        ft == null -> "none"
        ft >= 10000 -> "CAVOK"
        else -> ft.roundToInt().toString()
    }

    /** Ceiling with its unit: "450 ft", or "CAVOK" alone (it is not a height). */
    fun ceilingWithUnit(ft: Double): String = if (ft >= 10000) ceilingText(ft) else "${ceilingText(ft)} ft"

    /** The folded row's numbers: "450 ft 15Z · 22G36 kt". */
    fun summaryText(s: AirportDaysSummary?): String {
        s ?: return ""
        val ceil = s.lowestCeilingFt?.let { "${ceilingWithUnit(it)} ${hh(s.lowestCeilingHour ?: 0)}Z" } ?: "no ceiling"
        val wind = s.maxWind?.let { MapWindFormat.component(it.speedKt, it.gustKt) } ?: return ceil
        return "$ceil · $wind kt"
    }

    /** The mode the view shows: the asked one if some day has it, else Majority. */
    fun resolveMode(data: AirportDaysResponse, wanted: String): String =
        if (data.days.any { wanted in it.modes }) wanted else "majority"

    /** The opening mode: the map's model when it shows one, else Majority (even on Worst). */
    fun defaultMode(mapMode: ForecastModelMode): String =
        if (mapMode is ForecastModelMode.Model) mapMode.name else "majority"

    data class StripCell(val index: Int, val hour: Int, val category: String?)

    /**
     * One day's strip under the shared hour header: one entry per grid hour, null where the day has
     * no sample (D+6 at 09 and 15Z), so hours line up across days.
     */
    fun stripCells(day: AirportDaysDay, gridHours: List<Int>, mode: String): List<StripCell?> {
        val values = day.modes[mode]?.slots.orEmpty()
        return gridHours.map { h ->
            val i = day.hours.indexOf(h)
            if (i < 0) null else StripCell(i, h, values.getOrNull(i)?.flightCategory)
        }
    }

    /** The line under an opened day's model strips. */
    fun dayNote(day: AirportDaysDay, mode: String): String {
        val s = day.modes[mode]?.summary
        val parts = mutableListOf<String>()
        if (day.splitHours > 0) parts += "models differ at ${day.splitHours} of ${day.hours.size} hours"
        val lo = s?.tempMinC
        val hi = s?.tempMaxC
        if (lo != null && hi != null) parts += "temp ${lo.toInt()}° to ${hi.toInt()}°"
        s?.lowestFreezingLevelFt?.let { parts += "lowest freezing level ${it.toInt()} ft" }
        s?.convective?.let { parts += "convective ${it.risk} ${hh(it.hour)}Z" }
        if (s?.altRequired == true) parts += "alternate required at some hours"
        return parts.joinToString(" · ")
    }

    /** Bar fill fraction 0.04…1 (a missing ceiling is a full bar: no ceiling). */
    fun barFraction(value: Double?, full: Double, nullIsFull: Boolean = false): Float {
        value ?: return if (nullIsFull) 1f else 0.04f
        return (value / full).coerceIn(0.04, 1.0).toFloat()
    }

    /** Same wording as the card's visibility cell (metric). */
    fun visibilityText(m: Double): String = when {
        m >= 10000 -> ">10 km"
        m >= 5000 -> "${(m / 1000).roundToInt()} km"
        else -> "${m.roundToInt()} m"
    }
}

object WindyLink {
    /** Windy names for our models; ECMWF and consensus modes open Windy's default. */
    private val MODEL_MAP = mapOf("gfs" to "gfs", "icon" to "icon")

    /** A Windy meteogram at the airport and slot: the web panel's "Open in Windy" URL. */
    fun meteogramUrl(lat: Double, lon: Double, time: Instant, model: String?, zoom: Int = 8): String {
        val t = time.atZone(ZoneOffset.UTC)
        val timePart = String.format(Locale.US, "%04d-%02d-%02d-%02d", t.year, t.monthValue, t.dayOfMonth, t.hour)
        val latStr = String.format(Locale.US, "%.3f", lat)
        val lonStr = String.format(Locale.US, "%.3f", lon)
        val windy = model?.let { MODEL_MAP[it] }
        val pathModel = windy?.let { "$it/" } ?: ""
        val queryModel = windy?.let { "$it," } ?: ""
        return "https://www.windy.com/$latStr/$lonStr/${pathModel}meteogram?$queryModel$timePart,$latStr,$lonStr,$zoom,i:pressure,p:metars"
    }
}
