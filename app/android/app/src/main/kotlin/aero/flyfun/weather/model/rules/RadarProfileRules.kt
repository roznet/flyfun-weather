package aero.flyfun.weather.model.rules

import aero.flyfun.weather.model.ObservedRadarProfile

/**
 * Radar volume profile (#1093), decoded from the server's run-length form.
 * `cells[c][r]` is column `c`, row `r` (bottom up): a whole dBZ,
 * [ObservedRadarProfile.RADAR_CLEAR] or [ObservedRadarProfile.RADAR_NOT_SEEN].
 *
 * SYNC: `decodeRadarProfile` in web/ts/visualization/data-extract.ts and
 * `VizRadarProfile` on iOS. Decoding only: the server computed every value.
 */
data class VizRadarProfile(
    val validTime: String,
    val ageMinutes: Double,
    val altStepFt: Double,
    val distancesNm: List<Double>,
    val cells: List<IntArray>,
    val echoTopFt: List<Int?>,
    val echoTopCapped: List<Boolean>,
    val coreTopFt: List<Int?>,
    val coreTopCapped: List<Boolean>,
    val columnAgeMinutes: List<Double?>,
)

object RadarProfileRules {
    /** Weakest echo drawn (web `RADAR_DRAW_MIN_DBZ`). */
    const val DRAW_MIN_DBZ = 10
    /** Columns whose oldest sweep is older than this draw fainter. */
    const val STALE_AFTER_MIN = 15.0
    /** The server's columns are 1 NM apart. */
    const val MATCH_NM = 1.0

    fun decode(profile: ObservedRadarProfile?): VizRadarProfile? {
        if (profile == null || profile.columns.isEmpty() || profile.altStepFt <= 0) return null
        val rows = profile.altTopFt / profile.altStepFt
        val cells = profile.columns.map { runs ->
            val col = IntArray(rows) { ObservedRadarProfile.RADAR_NOT_SEEN }
            var r = 0
            for (run in runs) {
                if (run.size != 2) continue
                val end = minOf(rows, r + run[1])
                for (k in r until end) col[k] = run[0]
                r += run[1]
            }
            col
        }
        return VizRadarProfile(
            validTime = profile.validTime,
            ageMinutes = profile.ageMinutes,
            altStepFt = profile.altStepFt.toDouble(),
            distancesNm = profile.distancesNm,
            cells = cells,
            echoTopFt = profile.echoTopFt,
            echoTopCapped = profile.echoTopCapped,
            coreTopFt = profile.coreTopFt,
            coreTopCapped = profile.coreTopCapped,
            columnAgeMinutes = profile.columnAgeMinutes,
        )
    }

    /** Index of the column nearest [distanceNm], or null beyond 1 NM. */
    fun columnAt(profile: VizRadarProfile, distanceNm: Double): Int? {
        var best: Int? = null
        var bestGap = Double.MAX_VALUE
        profile.distancesNm.forEachIndexed { i, d ->
            val gap = kotlin.math.abs(d - distanceNm)
            if (gap < bestGap) { bestGap = gap; best = i }
        }
        return if (bestGap <= MATCH_NM) best else null
    }

    /** Left and right edges (nm) of column [i]: halfway to its neighbours. */
    fun columnEdges(profile: VizRadarProfile, i: Int): Pair<Double, Double> {
        val d = profile.distancesNm
        val half = if (d.size > 1) (d[1] - d[0]) / 2 else 0.5
        val left = if (i > 0) (d[i - 1] + d[i]) / 2 else d[i] - half
        val right = if (i < d.size - 1) (d[i] + d[i + 1]) / 2 else d[i] + (if (i > 0) (d[i] - d[i - 1]) / 2 else half)
        return left to right
    }

    /** "Radar volumes 21:05Z · 6 min old" (web `ageBadgeText`). */
    fun badgeText(validTime: String, ageMinutes: Double): String {
        val t = validTime.indexOf('T')
        val hhmm = if (t >= 0 && validTime.length >= t + 6) validTime.substring(t + 1, t + 6) else "--:--"
        val age = if (ageMinutes < 1) "just now" else "${Math.round(ageMinutes)} min old"
        return "Radar volumes ${hhmm}Z · $age"
    }

    /** One caret per run of capped tops, at the run's highest top: indices. */
    fun caretColumns(tops: List<Int?>, capped: List<Boolean>): List<Int> {
        val out = mutableListOf<Int>()
        var i = 0
        while (i < tops.size) {
            val first = tops[i]
            if (first == null || capped.getOrNull(i) != true) { i++; continue }
            var end = i
            var peak = i
            var peakTop: Int = first
            while (end + 1 < tops.size && tops[end + 1] != null && capped.getOrNull(end + 1) == true) {
                end++
                val t = tops[end]!!
                if (t > peakTop) { peak = end; peakTop = t }
            }
            out.add(peak)
            i = end + 1
        }
        return out
    }
}
