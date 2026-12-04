package aero.flyfun.weather.model.viz

import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.max
import kotlin.math.min

/**
 * Maps route distance / altitude to canvas pixels.
 *
 * By default the plot shows the full route (0…[totalDistanceNm], 0…[maxAltitudeFt])
 * and values outside it are clamped to the plot edges, as before #963.
 * The full-screen Explore view passes a sub-window ([distanceStartNm]…[distanceEndNm],
 * [altitudeStartFt]…[altitudeEndFt]): values outside the window then map outside the
 * plot (callers clip to the plot rect), never clamped, so a zoomed band keeps its shape.
 */
class CoordTransform(
    val width: Float,
    val height: Float,
    val totalDistanceNm: Double,
    val maxAltitudeFt: Double,
    val marginLeft: Float = 52f,
    val marginRight: Float = 44f,
    val marginTop: Float = 18f,
    val marginBottom: Float = 36f,
    distanceStartNm: Double = 0.0,
    distanceEndNm: Double = totalDistanceNm,
    altitudeStartFt: Double = 0.0,
    altitudeEndFt: Double = maxAltitudeFt,
) {
    val plotLeft: Float = marginLeft
    val plotRight: Float = max(marginLeft + 1f, width - marginRight)
    val plotTop: Float = marginTop
    val plotBottom: Float = max(marginTop + 1f, height - marginBottom)
    val plotWidth: Float = plotRight - plotLeft
    val plotHeight: Float = plotBottom - plotTop

    val distanceStartNm: Double = distanceStartNm
    val distanceEndNm: Double = max(distanceStartNm, distanceEndNm)
    val altitudeStartFt: Double = altitudeStartFt
    val altitudeEndFt: Double = max(altitudeStartFt, altitudeEndFt)
    val distanceSpanNm: Double get() = distanceEndNm - distanceStartNm
    val altitudeSpanFt: Double get() = altitudeEndFt - altitudeStartFt

    /** True when the window is narrower than the full route / altitude extent. */
    val isZoomed: Boolean =
        distanceStartNm > 1e-9 || distanceEndNm < totalDistanceNm - 1e-9 ||
            altitudeStartFt > 1e-9 || altitudeEndFt < maxAltitudeFt - 1e-9

    fun isDistanceVisible(distanceNm: Double): Boolean =
        distanceNm >= distanceStartNm - 1e-9 && distanceNm <= distanceEndNm + 1e-9

    fun distanceToX(distanceNm: Double): Float {
        val span = distanceSpanNm
        if (span <= 0.0) return plotLeft
        var ratio = (distanceNm - distanceStartNm) / span
        if (!isZoomed) ratio = ratio.coerceIn(0.0, 1.0)
        return plotLeft + (ratio * plotWidth).toFloat()
    }

    /** Pixel to distance, clamped to the window (a cursor never leaves the view). */
    fun xToDistance(x: Float): Double {
        val span = distanceSpanNm
        if (plotWidth <= 0f || span <= 0.0) return distanceStartNm
        val ratio = ((x - plotLeft) / plotWidth).toDouble().coerceIn(0.0, 1.0)
        return distanceStartNm + ratio * span
    }

    fun altitudeToY(altitudeFt: Double): Float {
        val span = altitudeSpanFt
        if (span <= 0.0) return plotBottom
        var ratio = (altitudeFt - altitudeStartFt) / span
        if (!isZoomed) ratio = ratio.coerceIn(0.0, 1.0)
        return plotBottom - (ratio * plotHeight).toFloat()
    }

    fun yToAltitude(y: Float): Double {
        val span = altitudeSpanFt
        if (plotHeight <= 0f || span <= 0.0) return altitudeStartFt
        val ratio = ((plotBottom - y) / plotHeight).toDouble().coerceIn(0.0, 1.0)
        return min(altitudeEndFt, max(altitudeStartFt, altitudeStartFt + ratio * span))
    }

    companion object {
        /** Altitude tick step for a window span: finer when zoomed (500 ft once ≤ 4,000 ft). */
        fun altitudeTickInterval(spanFt: Double): Double = when {
            spanFt <= 4000 -> 500.0
            spanFt <= 8000 -> 1000.0
            spanFt <= 15000 -> 2000.0
            else -> 5000.0
        }

        /** Distance tick step for a window span (nm). */
        fun distanceTickInterval(spanNm: Double): Double = when {
            spanNm <= 10 -> 2.0
            spanNm <= 25 -> 5.0
            spanNm <= 60 -> 10.0
            spanNm <= 150 -> 25.0
            spanNm <= 300 -> 50.0
            else -> 100.0
        }

        /** Multiples of [step] inside [lo]…[hi]. */
        fun ticks(lo: Double, hi: Double, step: Double, includeLower: Boolean = true): List<Double> {
            if (step <= 0 || hi < lo) return emptyList()
            val out = mutableListOf<Double>()
            var i = ceil(lo / step - 1e-9).toLong()
            while (i * step <= hi + 1e-9) {
                val v = i * step
                if (includeLower || abs(v - lo) > 1e-9) out.add(v)
                i++
            }
            return out
        }
    }
}

/**
 * The window the full-screen Explore view shows (#963): zoom up to 8× on distance and
 * down to a 3,000 ft altitude span, pan clamped inside the route. Mirrors iOS
 * `CrossSectionViewport`.
 */
data class CrossSectionViewport(
    val maxDistanceNm: Double,
    val maxAltitudeFt: Double,
    val distanceStartNm: Double = 0.0,
    val distanceEndNm: Double = maxDistanceNm,
    val altitudeStartFt: Double = 0.0,
    val altitudeEndFt: Double = maxAltitudeFt,
) {
    val distanceSpan: Double get() = distanceEndNm - distanceStartNm
    val altitudeSpan: Double get() = altitudeEndFt - altitudeStartFt
    val isFullExtent: Boolean
        get() = distanceSpan >= maxDistanceNm - 1e-9 && altitudeSpan >= maxAltitudeFt - 1e-9
    val zoomFactor: Double get() = if (distanceSpan > 0) maxDistanceNm / distanceSpan else 1.0

    private val minDistanceSpan: Double get() = maxDistanceNm / MAX_DISTANCE_ZOOM
    private val minAltitudeSpan: Double get() = min(MIN_ALTITUDE_SPAN_FT, maxAltitudeFt)

    /**
     * Place a window of the given spans so that [anchorNm] sits at [distanceFraction]
     * (0 = left edge) and [anchorFt] at [altitudeFraction] (0 = bottom), clamped.
     */
    fun place(
        distanceSpan: Double, altitudeSpan: Double,
        anchorNm: Double, distanceFraction: Double,
        anchorFt: Double, altitudeFraction: Double,
    ): CrossSectionViewport {
        val dSpan = distanceSpan.coerceIn(minDistanceSpan, maxDistanceNm)
        val aSpan = altitudeSpan.coerceIn(minAltitudeSpan, maxAltitudeFt)
        val d0 = (anchorNm - distanceFraction * dSpan).coerceIn(0.0, maxDistanceNm - dSpan)
        val a0 = (anchorFt - altitudeFraction * aSpan).coerceIn(0.0, maxAltitudeFt - aSpan)
        return copy(distanceStartNm = d0, distanceEndNm = d0 + dSpan,
                    altitudeStartFt = a0, altitudeEndFt = a0 + aSpan)
    }

    /** Zoom by the given factors (> 1 zooms in), keeping the anchor where it is on screen. */
    fun zoom(distanceScale: Double, altitudeScale: Double, anchorNm: Double, anchorFt: Double): CrossSectionViewport {
        val fx = if (distanceSpan > 0) (anchorNm - distanceStartNm) / distanceSpan else 0.5
        val fy = if (altitudeSpan > 0) (anchorFt - altitudeStartFt) / altitudeSpan else 0.5
        return place(distanceSpan / max(distanceScale, 1e-6), altitudeSpan / max(altitudeScale, 1e-6),
                     anchorNm, fx, anchorFt, fy)
    }

    fun pan(distanceNm: Double, altitudeFt: Double): CrossSectionViewport {
        val d0 = (distanceStartNm + distanceNm).coerceIn(0.0, maxDistanceNm - distanceSpan)
        val a0 = (altitudeStartFt + altitudeFt).coerceIn(0.0, maxAltitudeFt - altitudeSpan)
        return copy(distanceStartNm = d0, distanceEndNm = d0 + distanceSpan,
                    altitudeStartFt = a0, altitudeEndFt = a0 + altitudeSpan)
    }

    /** Double-tap: 2× around the anchor, or back to the full route when zoomed. */
    fun toggleZoom(anchorNm: Double, anchorFt: Double): CrossSectionViewport =
        if (isFullExtent) zoom(2.0, 2.0, anchorNm, anchorFt) else full()

    fun full(): CrossSectionViewport = CrossSectionViewport(maxDistanceNm, maxAltitudeFt)

    /** ‹ / › stepping: when [distanceNm] is off-window, centre the window on it (as iOS). */
    fun reveal(distanceNm: Double): CrossSectionViewport {
        if (distanceNm in distanceStartNm..distanceEndNm) return this
        val centre = (distanceStartNm + distanceEndNm) / 2
        return pan(distanceNm - centre, 0.0)
    }

    /** The window a two-finger gesture shows: the data point under [startX],[startY]
     *  in this window stays under [x],[y], spans shrink by [scale]. */
    fun gesture(t: CoordTransform, startX: Float, startY: Float, x: Float, y: Float, scale: Double): CrossSectionViewport {
        val anchorNm = distanceStartNm + ((startX - t.plotLeft) / t.plotWidth).toDouble() * distanceSpan
        val anchorFt = altitudeStartFt + ((t.plotBottom - startY) / t.plotHeight).toDouble() * altitudeSpan
        val fx = if (t.plotWidth > 0) ((x - t.plotLeft) / t.plotWidth).toDouble() else 0.5
        val fy = if (t.plotHeight > 0) ((t.plotBottom - y) / t.plotHeight).toDouble() else 0.5
        val s = max(scale, 1e-6)
        return place(distanceSpan / s, altitudeSpan / s, anchorNm, fx, anchorFt, fy)
    }

    fun transform(width: Float, height: Float): CoordTransform = CoordTransform(
        width = width, height = height, totalDistanceNm = maxDistanceNm, maxAltitudeFt = maxAltitudeFt,
        distanceStartNm = distanceStartNm, distanceEndNm = distanceEndNm,
        altitudeStartFt = altitudeStartFt, altitudeEndFt = altitudeEndFt,
    )

    companion object {
        const val MAX_DISTANCE_ZOOM = 8.0
        const val MIN_ALTITUDE_SPAN_FT = 3000.0
    }
}
