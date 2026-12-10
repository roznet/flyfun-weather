package aero.flyfun.weather.model.rules

import aero.flyfun.weather.model.AirportModelCondition
import aero.flyfun.weather.model.RunwayWind
import java.util.Locale
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlin.math.sin

/**
 * One displayable line of a departure/arrival condition card: a single model's
 * condition, or the per-airport summary (`model == null`).
 *
 * Separate from [AirportModelCondition] because a majority summary is a median,
 * which can be fractional (ceiling 4500.5 ft) — the DTO's `ceilingFt: Int` can't
 * hold it.
 */
data class AirportConditionLine(
    val model: String?,
    val flightCategory: String,
    val ceilingFt: Double?,
    val visibilityM: Double?,
    val visibilitySm: Double?,
    val windSpeedKt: Double?,
    val windDirectionDeg: Double?,
    val windGustKt: Double?,
    val bestRunway: RunwayWind?,
) {
    companion object {
        fun of(c: AirportModelCondition) = AirportConditionLine(
            model = c.model,
            flightCategory = c.flightCategory,
            ceilingFt = c.ceilingFt?.toDouble(),
            visibilityM = c.visibilityM,
            visibilitySm = c.visibilitySm,
            windSpeedKt = c.windSpeedKt,
            windDirectionDeg = c.windDirectionDeg,
            windGustKt = c.windGustKt,
            bestRunway = c.bestRunway,
        )
    }
}

/**
 * Port of the web's airport-card summary and text (#1068):
 * `computeSummaryCondition` (web/ts/helpers/airport-summary.ts) and the
 * `renderSummaryRow` / `formatRunwayComponents` text (managers/advisories-ui.ts).
 * Pinned to `tests/fixtures/consensus_vectors.json` like the web and server;
 * mirrored on iOS by `AirportConditionSummary`.
 */
object AirportConditionRules {

    /** Flight-category severity (web `CAT_ORDER`). Unknown ranks below VFR. */
    fun severity(category: String): Int = when (category.uppercase(Locale.US)) {
        "VFR" -> 0
        "MVFR" -> 1
        "IFR" -> 2
        "LIFR" -> 3
        else -> -1
    }

    /**
     * Collapse per-model conditions into one summary under the briefing's
     * aggregation (`AdvisoriesResponse.aggregation`).
     *
     * - **worst**: worst category across ALL models; lowest ceiling/vis; wind (with
     *   its dir/gust/runway, so the vector stays coherent) from the strongest-wind model.
     * - **majority** (anything other than "worst", the web's default): modal
     *   category, ties → worse; median ceiling/vis/wind speed within that pool,
     *   rounded to 0.1; dir/gust/runway from the pool model whose wind speed is
     *   nearest that median.
     */
    fun summarize(conditions: List<AirportModelCondition>, aggregation: String): AirportConditionLine? {
        if (conditions.isEmpty()) return null
        val majority = aggregation.lowercase(Locale.US) != "worst"

        var winning = conditions.first().flightCategory
        val pool: List<AirportModelCondition>
        if (majority) {
            // LinkedHashMap keeps first-seen order, as the web's Map iteration.
            val counts = LinkedHashMap<String, Int>()
            conditions.forEach { counts[it.flightCategory] = (counts[it.flightCategory] ?: 0) + 1 }
            var bestCount = 0
            var bestSeverity = -1
            for ((cat, count) in counts) {
                val sev = severity(cat)
                if (count > bestCount || (count == bestCount && sev > bestSeverity)) {
                    bestCount = count
                    bestSeverity = sev
                    winning = cat
                }
            }
            pool = conditions.filter { it.flightCategory == winning }
        } else {
            conditions.forEach { if (severity(it.flightCategory) > severity(winning)) winning = it.flightCategory }
            pool = conditions
        }

        var ceiling: Double? = null
        var visM: Double? = null
        var visSm: Double? = null
        var speed: Double? = null
        var dir: Double? = null
        var gust: Double? = null
        var runway: RunwayWind? = null

        if (majority) {
            fun round1(v: Double) = Math.round(v * 10) / 10.0
            ceiling = median(pool.mapNotNull { it.ceilingFt?.toDouble() })?.let(::round1)
            visSm = median(pool.mapNotNull { it.visibilitySm })?.let(::round1)
            visM = median(pool.mapNotNull { it.visibilityM })?.let(::round1)
            val windModels = pool.filter { it.windSpeedKt != null }
            val med = median(windModels.map { it.windSpeedKt!! })
            if (med != null) {
                speed = round1(med)
                // Strict `<` keeps the earliest model on a tie, as the web's reduce.
                var rep = windModels.first()
                for (c in windModels.drop(1)) {
                    if (abs(c.windSpeedKt!! - med) < abs(rep.windSpeedKt!! - med)) rep = c
                }
                dir = rep.windDirectionDeg
                gust = rep.windGustKt
                runway = rep.bestRunway
            }
        } else {
            for (c in pool) {
                c.ceilingFt?.toDouble()?.let { v -> ceiling = minOf(ceiling ?: v, v) }
                c.visibilitySm?.let { v -> visSm = minOf(visSm ?: v, v) }
                c.visibilityM?.let { v -> visM = minOf(visM ?: v, v) }
                val v = c.windSpeedKt
                if (v != null && (speed == null || v > speed!!)) {
                    speed = v
                    dir = c.windDirectionDeg
                    gust = c.windGustKt
                    runway = c.bestRunway
                }
            }
        }

        return AirportConditionLine(
            model = null,
            flightCategory = winning,
            ceilingFt = ceiling,
            visibilityM = visM,
            visibilitySm = visSm,
            windSpeedKt = speed,
            windDirectionDeg = dir,
            windGustKt = gust,
            bestRunway = runway,
        )
    }

    fun median(values: List<Double>): Double? {
        if (values.isEmpty()) return null
        val s = values.sorted()
        val mid = s.size / 2
        return if (s.size % 2 == 1) s[mid] else (s[mid - 1] + s[mid]) / 2
    }

    /** "ceil 4500ft", or "CLR" when there is no ceiling (web `renderSummaryRow`). */
    fun ceilingText(ft: Double?): String = ft?.let { "ceil ${it.roundToInt()}ft" } ?: "CLR"

    /** "vis >10 km" etc. Prefers metres; falls back to statute miles for old packs. Metric only. */
    fun visibilityText(line: AirportConditionLine): String? {
        line.visibilityM?.let { return "vis ${visibilityMetres(it)}" }
        line.visibilitySm?.let { sm ->
            val txt = if (sm % 1.0 == 0.0) sm.toInt().toString() else sm.toString()
            return "vis $txt SM"
        }
        return null
    }

    /** Web `formatVisibility` (EU region). */
    fun visibilityMetres(m: Double): String = when {
        m >= 9999 -> ">10 km"  // 9999 m: the METAR code for "10 km or more"
        m >= 5000 -> "${(m / 1000).roundToInt()} km"
        else -> "${m.roundToInt()} m"
    }

    /** "ceil 4500ft · vis >10 km" — the cloud/visibility half of the web's line. */
    fun ceilingVisibilityText(line: AirportConditionLine): String =
        listOfNotNull(ceilingText(line.ceilingFt), visibilityText(line)).joinToString(" · ")

    /**
     * "RW25 ↓3 ←6" (web `formatRunwayComponents`): ↓ headwind / ↑ tailwind, then the
     * crosswind with an arrow the way the wind pushes the aircraft — ← for wind
     * from the right, → for wind from the left.
     */
    fun runwayComponents(rwy: RunwayWind, windDirectionDeg: Double): String {
        val hwArrow = if (rwy.headwindKt >= 0) "↓" else "↑"
        val hw = abs(rwy.headwindKt).roundToInt()
        val rel = (windDirectionDeg - rwy.headingDeg) * PI / 180
        val xwArrow = if (sin(rel) >= 0) "←" else "→"
        val xw = abs(rwy.crosswindKt).roundToInt()
        return "RW${rwy.runwayId} $hwArrow$hw $xwArrow$xw"
    }
}
