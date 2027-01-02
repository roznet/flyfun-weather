package aero.flyfun.weather.model.atmos3d

import kotlin.math.max
import kotlin.math.sqrt

/*
 * Cloud puffs of a step before projection (#1162): the web's `cloudCandidates`, `mergeBlocks` and
 * `cloudPuffs` (`layers/clouds.ts`), line for line. Cells whose level lies under the model ground are
 * lifted just above it, one puff per column; over the cap, cells of one level merge into one larger
 * puff per block of b x b lattice cells, cloud at or above FL100 first, never dropped. Mirrors the
 * iOS `A3DClouds.swift`; the three clients must give the puffs of `puffs.expected.json`.
 */

object A3DCloudRules {
    /** Puffs below this height (m MSL, FL100) merge only if merging the higher ones is not enough. */
    const val LOW_KEEP_M = 3048.0
    /** Largest merge block, lattice cells a side. */
    const val MAX_MERGE = 4
    /** A lifted puff's height above the model ground, and the least any puff keeps after its jitter. */
    const val GROUND_CLEARANCE_M = 150.0
}

/** One puff candidate: a drawn cell, or a lifted column (`l` = the level count). */
data class A3DCloudCandidate(
    val l: Int, val i: Int, val j: Int,
    /** 0 below [A3DCloudRules.LOW_KEEP_M], 1 at or above. */
    val tier: Int,
    /** Cloud cells it stands for (a lifted column: every buried one). */
    val w: Int,
    val la: Double, val lo: Double, val jl: Double, val jo: Double, val jh: Double,
    val lowB: Double, val upB: Double, val c: Double, val grey: Double,
    val ice: Boolean,
)

/** The puffs of a step: one per merge group, in first-seen order. */
class A3DCloudPuffs(
    /** Per puff: lat, lon, height m (jittered, the mean of its members; a merged one spread within its block). */
    val at: DoubleArray,
    val cover: DoubleArray,
    val grey: DoubleArray,
    /** Square root of the cells merged: the size factor and the box side in cells. */
    val span: DoubleArray,
    val icy: BooleanArray,
    /** Per puff: lat, lon, lower bound m, upper bound m (cell centres, unjittered). */
    val box: DoubleArray,
    val cellCount: Int,
    val blockLow: Int,
    val blockHigh: Int,
) {
    val count: Int get() = cover.size
}

object A3DClouds {
    /** Every candidate, in level then cell order, lifted columns last (web `cloudCandidates`). */
    fun candidates(s: A3DStepData, cloudMin: Float): List<A3DCloudCandidate> {
        val g = s.grid
        val w = g.nlon
        val nl = s.cloudLevels.size
        val nCol = g.nlat * w
        val out = ArrayList<A3DCloudCandidate>()
        val buried = IntArray(nCol)
        val bCover = DoubleArray(nCol)
        val bIce = BooleanArray(nCol)
        val bShade = DoubleArray(nCol) { Double.NaN }
        val zs = s.zs
        fun push(l: Int, i: Int, j: Int, wt: Int, jh: Double, lowB: Double, upB: Double, c: Double, grey: Double, ice: Boolean) {
            val la = g.lat0 + i * g.dlat
            val lo = g.lon0 + j * g.dlon
            out += A3DCloudCandidate(
                l, i, j, if (jh < A3DCloudRules.LOW_KEEP_M) 0 else 1, wt, la, lo,
                la + (a3dHash((i + l * 7).toDouble(), j.toDouble()) - 0.5) * g.dlat,
                lo + (a3dHash(j.toDouble(), (i + l * 3).toDouble()) - 0.5) * g.dlon,
                jh, lowB, upB, c, grey, ice,
            )
        }
        for (l in 0 until nl) {
            val gh = s.cloudGh[l]; val cc = s.cloudCc[l]; val ph = s.cloudPhase[l]; val sh = s.cloudShade[l]
            val below = if (l > 0) s.cloudGh[l - 1] else null
            val above = if (l < nl - 1) s.cloudGh[l + 1] else null
            for (i in 0 until g.nlat) {
                for (j in 0 until w) {
                    val q = i * w + j
                    val c = cc[q]
                    if (!(c >= cloudMin)) continue
                    val hh = gh[q].toDouble()
                    if (hh.isNaN()) continue
                    val phv = ph?.get(q)
                    val ice = phv != null && !phv.isNaN() && (phv.toInt() and (1 shl 2)) != 0
                    // No `zs` (older steps) or nodata: no lift and no clearance, as before #1162.
                    val z = zs?.get(q)?.toDouble() ?: Double.NaN
                    val shadeV = sh?.get(q)?.toDouble() ?: Double.NaN
                    if (hh < z) {
                        buried[q]++
                        bCover[q] = max(bCover[q], c.toDouble())
                        bIce[q] = bIce[q] || ice
                        if (!shadeV.isNaN()) bShade[q] = shadeV
                        continue
                    }
                    var lowB = if (below != null) (hh + below[q]) / 2 else hh - ((above?.get(q)?.toDouble() ?: (hh + 600)) - hh) / 2
                    var upB = if (above != null) (hh + above[q]) / 2 else hh + (hh - (below?.get(q)?.toDouble() ?: (hh - 600))) / 2
                    var jh = hh + (a3dHash(q.toDouble(), l.toDouble()) - 0.5) * (upB - lowB) * 0.6
                    if (!z.isNaN()) {
                        lowB = max(lowB, z); jh = max(jh, z + A3DCloudRules.GROUND_CLEARANCE_M)
                        upB = max(upB, z + 2 * A3DCloudRules.GROUND_CLEARANCE_M) // the box holds the raised puff
                    }
                    push(l, i, j, 1, jh, lowB, upB, c.toDouble(), A3DStyle.greyOf(shadeV, jh), ice)
                }
            }
        }
        for (q in 0 until nCol) {
            if (buried[q] == 0) continue
            val z = zs!![q].toDouble()
            val jh = z + A3DCloudRules.GROUND_CLEARANCE_M
            push(nl, q / w, q % w, buried[q], jh, z, z + 2 * A3DCloudRules.GROUND_CLEARANCE_M, bCover[q],
                A3DStyle.greyOf(bShade[q], jh), bIce[q])
        }
        return out
    }

    private fun key(c: A3DCloudCandidate, b: Int, nl: Int, g: A3DGrid): Int =
        ((c.tier * (nl + 1) + c.l) * g.nlat + c.i / b) * g.nlon + c.j / b

    /** Block sizes (below FL100, at or above) that fit [max] puffs: the high tier grows first, then
     *  the low one, then both together; last, the high tier goes back to its smallest block that fits. */
    fun mergeBlocks(d: List<A3DCloudCandidate>, nl: Int, g: A3DGrid, max: Int): Pair<Int, Int> {
        val memo = HashMap<Int, Int>()
        fun groups(tier: Int, b: Int): Int = memo.getOrPut(tier * 100 + b) {
            val seen = HashSet<Int>()
            for (c in d) if (c.tier == tier) seen += key(c, b, nl, g)
            seen.size
        }
        var low = 1
        var high = 1
        while (groups(0, low) + groups(1, high) > max && high < A3DCloudRules.MAX_MERGE) high++
        while (groups(0, low) + groups(1, high) > max && low < A3DCloudRules.MAX_MERGE) low++
        // Still over: both grow together, so the cap is a hard bound, until one block spans the lattice.
        val span = kotlin.math.max(g.nlat, g.nlon)
        while (groups(0, low) + groups(1, high) > max && low < span) { low++; high++ }
        // Growing the low tier frees far more puffs than were missing: the room goes back to the high tier.
        high = (1 until high).firstOrNull { groups(0, low) + groups(1, it) <= max } ?: high
        return low to high
    }

    /** The candidates grouped into puffs under the cap (web `cloudPuffs`). */
    fun puffs(s: A3DStepData, cloudMin: Float, max: Int = A3DStyle.MAX_PUFFS): A3DCloudPuffs {
        val g = s.grid
        val nl = s.cloudLevels.size
        val d = candidates(s, cloudMin)
        val (low, high) = mergeBlocks(d, nl, g, max)
        val index = HashMap<Int, Int>()
        val sum = ArrayList<DoubleArray>()
        val members = ArrayList<Int>()
        val first = ArrayList<A3DCloudCandidate>()
        val icy = ArrayList<Boolean>()
        var cellCount = 0
        for (c in d) {
            val k = key(c, if (c.tier == 1) high else low, nl, g)
            val gi = index.getOrPut(k) {
                sum += DoubleArray(9); members += 0; icy += false; first += c
                members.size - 1
            }
            val o = sum[gi]
            o[0] += c.jl; o[1] += c.jo; o[2] += c.jh; o[3] += c.la; o[4] += c.lo
            o[5] += c.lowB; o[6] += c.upB; o[7] += c.c; o[8] += c.grey
            members[gi] = members[gi] + 1
            icy[gi] = icy[gi] || c.ice
            cellCount += c.w
        }
        val n = members.size
        val at = DoubleArray(n * 3); val cover = DoubleArray(n); val grey = DoubleArray(n)
        val span = DoubleArray(n); val box = DoubleArray(n * 4)
        for (gi in 0 until n) {
            val o = sum[gi]; val m = members[gi].toDouble()
            at[gi * 3] = o[0] / m; at[gi * 3 + 1] = o[1] / m; at[gi * 3 + 2] = o[2] / m
            if (members[gi] > 1) {
                // The mean of the members' jitter is near the block centre, so merged puffs would stand in
                // a grid: move each by up to +/-(b - 1) / 2 cells.
                val c = first[gi]; val b = if (c.tier == 1) high else low
                val bi = c.i / b; val bj = c.j / b
                at[gi * 3] += (a3dHash((bi + c.l * 7 + 500).toDouble(), bj.toDouble()) - 0.5) * (b - 1) * g.dlat
                at[gi * 3 + 1] += (a3dHash((bj + 500).toDouble(), (bi + c.l * 3).toDouble()) - 0.5) * (b - 1) * g.dlon
            }
            cover[gi] = o[7] / m; grey[gi] = o[8] / m; span[gi] = sqrt(m)
            for (x in 0 until 4) box[gi * 4 + x] = o[3 + x] / m
        }
        return A3DCloudPuffs(at, cover, grey, span, icy.toBooleanArray(), box, cellCount, low, high)
    }
}
