package aero.flyfun.weather.model.viz

import aero.flyfun.weather.model.ObservedConditions
import aero.flyfun.weather.model.ObservedTopsAnnulus
import kotlin.math.abs

// =============================================================================
// SYNC: port of `buildObserved` / `mergeObserved` / `pickAnnulus` in
// web/ts/visualization/data-extract.ts and iOS ViewModels/ObservedResolver.swift
// (#574, #1139).
//
// The payload carries every station x every radius so a corridor change is a
// client-side re-resolve. This collapses it to one sample per route point at
// one width. Display only: nothing here grades anything.
// =============================================================================

/** One FL band of observed cloud tops at a point. */
data class VizObservedTopBin(
    val label: String,
    val loFt: Double,
    val hiFt: Double,
    /** Share of the disc's LOOKED-AT sky (valid_px) with its top in this band, 0-1. */
    val fraction: Double,
    val count: Int,
)

/**
 * Every observed quantity at one route point. `dbz == null` with
 * `radarNoCoverage == false` means the radar looked and found nothing; with
 * `radarNoCoverage == true` it does not see there at all. Never collapse the two.
 */
data class VizObservedPoint(
    val distanceNm: Double,
    val dbz: Double? = null,
    val radarNoCoverage: Boolean = false,
    val rateMmH: Double? = null,
    val rateNoCoverage: Boolean = false,
    val flashCount: Int = 0,
    /** Flashes per 1000 km2 per minute: comparable between corridor widths. */
    val flashRate: Double? = null,
    val topsHighestFt: Double? = null,
    val topsBins: List<VizObservedTopBin> = emptyList(),
    /** Share of cloudy pixels flagged multi-layer-suspect (quality method 9). */
    val topsMultiLayerFraction: Double = 0.0,
    val topsNoCoverage: Boolean = false,
    val topsColdestC: Double? = null,
    val topsHighestCloudiness: Double? = null,
    val topsMedianCloudiness: Double? = null,
    val topsHighestAviationFl: Double? = null,
)

/** Per-source identity and age: there is no combined timestamp on purpose. */
data class VizObservedSource(
    val source: String,
    val label: String,
    val validTime: String,
    val ageMinutes: Double,
    val windowMinutes: Double,
    val attribution: String,
)

data class VizObserved(
    val radiiNm: List<Double>,
    val radiusNm: Double,
    val points: List<VizObservedPoint>,
    val reflectivity: VizObservedSource?,
    val rainRate: VizObservedSource?,
    val cloudTops: VizObservedSource?,
    val lightning: VizObservedSource?,
    val summaryLines: List<String> = emptyList(),
)

object ObservedResolver {
    /** Largest gap (NM) between a route point and an observed station that still counts as the same place. */
    const val MATCH_TOLERANCE_NM = 6.0

    /** Width of one fine cloud-top band, in FL (server `CLOUD_TOP_FINE_FL_STEP`). */
    const val FINE_FL_STEP = 10

    /** Coarse bands (server `CLOUD_TOP_FL_BINS`): fallback for packs built before `fl_fine`. */
    val COARSE_TOP_BANDS: List<Triple<String, Double, Double>> = listOf(
        Triple("FL000-050", 0.0, 5_000.0),
        Triple("FL050-150", 5_000.0, 15_000.0),
        Triple("FL150-250", 15_000.0, 25_000.0),
        Triple("FL250-400", 25_000.0, 40_000.0),
        Triple("FL400+", 40_000.0, 60_000.0),
    )

    /**
     * Collapse the payload to one sample per station at one corridor width.
     * [radiusOverrideNm] picks a sampled radius when the server measured it;
     * anything else falls back to the widest, as on web and iOS. Null when
     * there is nothing to draw.
     */
    fun resolve(observed: ObservedConditions?, radiusOverrideNm: Double? = null): VizObserved? {
        observed ?: return null
        val radii = observed.radiiNm.orEmpty()
        if (radii.isEmpty()) return null
        val radiusNm = radiusOverrideNm?.takeIf { it in radii } ?: radii.max()

        // A station with no enroute distance has no position on this chart: dropped, not drawn at 0.
        val distanceById = observed.stations.orEmpty()
            .mapNotNull { s -> s.enrouteDistanceNm?.let { s.id to it } }
            .toMap()
        val byId = linkedMapOf<String, VizObservedPoint>()
        fun point(id: String): VizObservedPoint? {
            val d = distanceById[id] ?: return null
            return byId.getOrPut(id) { VizObservedPoint(distanceNm = d) }
        }

        observed.reflectivity?.stations.orEmpty().forEach { st ->
            val p = point(st.stationId) ?: return@forEach
            val a = pick(st.annuli, radiusNm) { it.radiusNm } ?: return@forEach
            // Below the coverage floor a number describes too little of the disc,
            // and a drawn 0 dBZ reads as "clear".
            byId[st.stationId] = p.copy(
                radarNoCoverage = a.insufficientCoverage,
                dbz = if (a.insufficientCoverage) null else a.maxValue,
            )
        }
        observed.rainRate?.stations.orEmpty().forEach { st ->
            val p = point(st.stationId) ?: return@forEach
            val a = pick(st.annuli, radiusNm) { it.radiusNm } ?: return@forEach
            byId[st.stationId] = p.copy(
                rateNoCoverage = a.insufficientCoverage,
                rateMmH = if (a.insufficientCoverage) null else a.maxValue,
            )
        }
        observed.lightning?.stations.orEmpty().forEach { st ->
            val p = point(st.stationId) ?: return@forEach
            val a = pick(st.annuli, radiusNm) { it.radiusNm } ?: return@forEach
            byId[st.stationId] = p.copy(flashCount = a.flashCount, flashRate = a.flashesPer1000Km2PerMin)
        }
        observed.cloudTops?.stations.orEmpty().forEach { st ->
            val p = point(st.stationId) ?: return@forEach
            val a = pick(st.annuli, radiusNm) { it.radiusNm } ?: return@forEach
            if (a.insufficientCoverage) {
                byId[st.stationId] = p.copy(topsNoCoverage = true)
                return@forEach
            }
            val detected = a.detectedPx.toDouble()
            byId[st.stationId] = p.copy(
                topsNoCoverage = false,
                topsHighestFt = a.highestFl?.let { it * 100 },
                topsBins = topBins(a),
                topsMultiLayerFraction = if (detected > 0) (a.qualityMethod["9"] ?: 0) / detected else 0.0,
                // Kelvin on the wire; degrees C for anything a pilot reads.
                topsColdestC = a.coldestTopK?.let { it - 273.15 },
                topsHighestCloudiness = a.highestCloudiness,
                topsMedianCloudiness = a.medianCloudiness,
                topsHighestAviationFl = a.highestAviationFl,
            )
        }

        val points = byId.values.sortedBy { it.distanceNm }
        if (points.isEmpty()) return null
        return VizObserved(
            radiiNm = radii.sorted(),
            radiusNm = radiusNm,
            points = points,
            reflectivity = observed.reflectivity?.let {
                VizObservedSource(it.source, "Radar reflectivity", it.validTime, it.ageMinutes, it.windowMinutes, it.attribution?.text.orEmpty())
            },
            rainRate = observed.rainRate?.let {
                VizObservedSource(it.source, "Radar rain rate", it.validTime, it.ageMinutes, it.windowMinutes, it.attribution?.text.orEmpty())
            },
            cloudTops = observed.cloudTops?.let {
                VizObservedSource(it.source, "Satellite cloud tops", it.validTime, it.ageMinutes, it.windowMinutes, it.attribution?.text.orEmpty())
            },
            lightning = observed.lightning?.let {
                VizObservedSource(it.source, "Lightning", it.validTime, it.ageMinutes, it.windowMinutes, it.attribution?.text.orEmpty())
            },
            summaryLines = observed.summaryLines.orEmpty(),
        )
    }

    /** The observed sample for a route point at [distanceNm], matched within [MATCH_TOLERANCE_NM]. */
    fun match(observed: VizObserved?, distanceNm: Double): VizObservedPoint? {
        val best = observed?.points?.minByOrNull { abs(it.distanceNm - distanceNm) } ?: return null
        return best.takeIf { abs(it.distanceNm - distanceNm) <= MATCH_TOLERANCE_NM }
    }

    /**
     * The sampled disc closest to the requested radius. Nearest, never
     * interpolated: a blend of a 5 NM and a 20 NM disc describes no area that
     * was measured.
     */
    internal fun <T : Any> pick(annuli: List<T>, radiusNm: Double, radius: (T) -> Double): T? {
        var best = annuli.firstOrNull() ?: return null
        for (a in annuli) {
            if (radius(a) == radiusNm) return a
            if (abs(radius(a) - radiusNm) < abs(radius(best) - radiusNm)) best = a
        }
        return best
    }

    /** Fine histogram when present, else the coarse bands; shares of the looked-at sky. */
    internal fun topBins(a: ObservedTopsAnnulus): List<VizObservedTopBin> {
        val lookedAt = a.validPx.toDouble()
        fun share(count: Int) = if (lookedAt > 0) count / lookedAt else 0.0
        if (a.flFine.isNotEmpty()) {
            return a.flFine.keys.mapNotNull { it.toIntOrNull() }.sorted().map { fl ->
                val count = a.flFine[fl.toString()] ?: 0
                VizObservedTopBin(
                    label = "FL%03d-%03d".format(fl, fl + FINE_FL_STEP),
                    loFt = fl * 100.0,
                    hiFt = (fl + FINE_FL_STEP) * 100.0,
                    fraction = share(count),
                    count = count,
                )
            }
        }
        return COARSE_TOP_BANDS.map { (label, lo, hi) ->
            val count = a.flBins[label] ?: 0
            VizObservedTopBin(label, lo, hi, share(count), count)
        }
    }
}
