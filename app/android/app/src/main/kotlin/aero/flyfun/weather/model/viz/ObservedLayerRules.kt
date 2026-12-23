package aero.flyfun.weather.model.viz

import kotlin.math.abs
import kotlin.math.floor
import kotlin.math.ln
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Pure rules behind the observed cross-section layers (#1139), kept out of the
 * Compose canvas so they can be unit-tested. SYNC: web
 * `layers/observed-surface.ts`, `layers/observed-tops.ts` and iOS
 * `ObservedSurfaceLayer.swift`, `ObservedTopsLayer.swift`.
 */
object ObservedLayerRules {
    /** Half-width of a point's mark on the X axis, NM. */
    const val MARK_HALF_WIDTH_NM = 4.0
    const val MAX_FLASH_TICKS = 4

    /**
     * A cloud-top band has to cover MORE than this share of the looked-at sky
     * to be drawn: below a twentieth of the sky the fine bands are stray
     * retrievals. The highest top is drawn separately and never filtered.
     */
    const val MIN_BIN_FRACTION = 0.05

    /** 1 + log2(count) ticks, at most [MAX_FLASH_TICKS]; none without a flash. */
    fun flashTickCount(flashCount: Int): Int {
        if (flashCount <= 0) return 0
        val ticks = 1 + floor(ln(flashCount.toDouble()) / ln(2.0)).toInt()
        return min(MAX_FLASH_TICKS, ticks)
    }

    /** NWS VIP ramp for an echo's dBZ, as ARGB. */
    fun echoColorArgb(dbz: Double): Long = when {
        dbz >= 50 -> 0xFFBE3CBEL
        dbz >= 46 -> 0xFFE13C3CL
        dbz >= 41 -> 0xFFF08C28L
        dbz >= 30 -> 0xFFF0D23CL
        dbz >= 18 -> 0xFF3CBE5AL
        else -> 0xFF5AA0DCL
    }

    fun significantBins(point: VizObservedPoint): List<VizObservedTopBin> =
        point.topsBins.filter { it.fraction > MIN_BIN_FRACTION }

    /**
     * Contiguous runs of bands: the decks. A gap between runs is a measured
     * absence of cloud top; only the BASE of a run gets the "depth unknown"
     * hatching.
     */
    fun bandRuns(bins: List<VizObservedTopBin>): List<List<VizObservedTopBin>> {
        val runs = mutableListOf<MutableList<VizObservedTopBin>>()
        for (bin in bins.sortedBy { it.loFt }) {
            val previous = runs.lastOrNull()?.lastOrNull()
            if (previous != null && abs(bin.loFt - previous.hiFt) < 1) runs.last().add(bin)
            else runs.add(mutableListOf(bin))
        }
        return runs
    }

    /** The lowest band of a deck: runs are sorted upwards, so it is the first. */
    fun deckBase(run: List<VizObservedTopBin>): VizObservedTopBin? = run.firstOrNull()

    /** Points with a cloud top, a band, or an explicit no-coverage state. */
    fun drawableTopsPoints(observed: VizObserved): List<VizObservedPoint> =
        observed.points.filter {
            it.topsNoCoverage || it.topsHighestFt != null || significantBins(it).isNotEmpty()
        }

    fun highestTopFt(observed: VizObserved): Double? =
        observed.points.mapNotNull { it.topsHighestFt }.maxOrNull()

    /** Share-of-sky colour stops (Standard theme; [lightTheme] shifts darker for a white sky). */
    fun shareColorArgb(fraction: Double, lightTheme: Boolean): Long {
        val stops = if (lightTheme) LIGHT_SHARE_STOPS else STANDARD_SHARE_STOPS
        var best = stops.first().second
        for ((threshold, color) in stops) if (fraction >= threshold) best = color
        return best
    }

    private val STANDARD_SHARE_STOPS = listOf(
        0.05 to 0xFF6377B8L, 0.07 to 0xFF576AA8L, 0.10 to 0xFF4B5C96L, 0.15 to 0xFF3F4E84L,
        0.22 to 0xFF333F6DL, 0.35 to 0xFF282F54L, 0.55 to 0xFF1C2039L,
    )
    private val LIGHT_SHARE_STOPS = listOf(
        0.05 to 0xFFAAB7D6L, 0.07 to 0xFF8B9BC7L, 0.10 to 0xFF6D7FB6L, 0.15 to 0xFF5265A4L,
        0.22 to 0xFF3E4F8EL, 0.35 to 0xFF2E3C74L, 0.55 to 0xFF1F2A58L,
    )

    /** "Radar reflectivity 14:05Z · 5 min old": every source carries its own age. */
    fun ageText(source: VizObservedSource): String {
        val hhmm = Regex("T(\\d{2}):(\\d{2})").find(source.validTime)
            ?.let { "${it.groupValues[1]}:${it.groupValues[2]}" } ?: "--:--"
        val age = if (source.ageMinutes < 1) "just now" else "${source.ageMinutes.roundToInt()} min old"
        return "${source.label} ${hhmm}Z · $age"
    }

    fun flLabel(ft: Double): String = "FL${(ft / 100).roundToInt()}"
}

/** One band painted inside a METAR column, ft MSL (#1139). */
data class MetarCloudBand(
    val loFt: Double,
    val hiFt: Double,
    val alpha: Double,
    /** Alpha runs from [alpha] at [loFt] to 0 at `loFt + FADE_FT`; VV is solid. */
    val fade: Boolean,
)

/**
 * The METAR column's cloud drawing (#1139). SYNC: web
 * `layers/current-conditions.ts::metarCloudBands`, iOS
 * `CurrentConditionsLayer.cloudBands`.
 */
object MetarColumnRules {
    /** Column height above the airport's ground, ft. */
    const val COLUMN_HEIGHT_FT = 5_000.0
    const val COLUMN_HALF_WIDTH_NM = 2.0

    /** Depth over which a reported layer fades from its base upwards, ft. */
    const val FADE_FT = 1_500.0

    /** Web COVERAGE_ALPHA: FEW < SCT < BKN < OVC. */
    val COVERAGE_ALPHA: Map<String, Double> = mapOf("OVC" to 0.85, "BKN" to 0.65, "SCT" to 0.45, "FEW" to 0.15)

    /** Grey of the bands, same on every theme: it sits inside the category outline. */
    const val CLOUD_GREY_ARGB = 0xFF6E7682L

    fun bands(column: VizCurrentConditionsAirport): List<MetarCloudBand> {
        val top = column.baseFt + COLUMN_HEIGHT_FT
        val out = mutableListOf<MetarCloudBand>()
        for (c in column.cloudLayers.orEmpty()) {
            val base = c.baseFt ?: continue
            if (base < 0) continue
            if (c.amount == "VV") {
                out.add(MetarCloudBand(column.baseFt, min(top, column.baseFt + base), COVERAGE_ALPHA.getValue("OVC"), fade = false))
                continue
            }
            val alpha = COVERAGE_ALPHA[c.amount] ?: continue
            val lo = column.baseFt + base
            if (lo >= top) continue
            out.add(MetarCloudBand(lo, min(top, lo + FADE_FT), alpha, fade = true))
        }
        return out.filter { it.hiFt > it.loFt }
    }
}
