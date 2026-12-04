package aero.flyfun.weather.model.viz

import java.util.Locale
import kotlin.math.abs
import kotlin.math.exp
import kotlin.math.ln
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Pure geometry behind the full-screen Explore view (#963): point stepping and altitude text. Mirrors iOS `ExploreMath`; kept
 * free of Compose so the unit tests pin it.
 */
object ExploreMath {

    /** Altitude as the web tooltip and the server rows print it (`fmtFL`). */
    fun flightLevelText(ft: Double): String =
        if (ft >= 5000) String.format(Locale.US, "FL%03d", (ft / 100).roundToInt())
        else String.format(Locale.US, "%,d ft", ft.roundToInt())

    /** Index (into [distances], ascending) of the point nearest [distanceNm]. */
    fun nearestIndex(distances: List<Double>, distanceNm: Double): Int? {
        if (distances.isEmpty()) return null
        var best = 0
        for (i in distances.indices) {
            if (abs(distances[i] - distanceNm) < abs(distances[best] - distanceNm)) best = i
        }
        return best
    }

    /** ‹ / › stepping: the next point in [direction] (−1 / +1) from the one nearest
     *  [distanceNm], clamped to the route. */
    fun step(distances: List<Double>, distanceNm: Double, direction: Int): Int? {
        val i = nearestIndex(distances, distanceNm) ?: return null
        return (i + direction).coerceIn(0, distances.size - 1)
    }
}

/**
 * The pressure / temperature window of the full-screen Skew-T at a zoom (#963 phase 3),
 * same rule as iOS `SkewTWindow`. Zoom narrows log-pressure around [centreHPa]; the skew
 * shift shrinks by the same factor, so `fitSkewT` keeps 45° isotherms. [skewedCentre] is the
 * cursor level's temperature read at the window's bottom axis, the temperature to centre on.
 */
data class SkewTWindow(
    val pBottom: Double,
    val pTop: Double,
    val shiftDeg: Double,
    val skewedCentre: Double,
) {
    companion object {
        const val FULL_BOTTOM = 1050.0
        const val FULL_TOP = 250.0
        const val MAX_ZOOM = 4.0

        fun make(zoom: Double, centreHPa: Double, centreTempC: Double, fullShiftDeg: Double): SkewTWindow {
            val z = zoom.coerceIn(1.0, MAX_ZOOM)
            val lnB = ln(FULL_BOTTOM)
            val lnT = ln(FULL_TOP)
            val span = (lnB - lnT) / z
            val lnC = ln(centreHPa).coerceIn(lnT, lnB)
            val lower = min(max(lnC - span / 2, lnT), lnB - span) // ln of the top pressure
            val pTop = exp(lower)
            val pBottom = exp(lower + span)
            val shift = fullShiftDeg / z
            val frac = (ln(pBottom) - lnC) / span // 0 at the bottom axis
            return SkewTWindow(pBottom, pTop, shift, centreTempC + shift * frac)
        }
    }
}
