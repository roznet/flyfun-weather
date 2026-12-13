package aero.flyfun.weather.model.atmos3d

import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.random.Random

/*
 * Wind ribbons (#1088, web `layers/wind.ts`): particles advected by the step's u/v at one level,
 * drawn at that level's height as fading strips (lines are 1 px). Ribbon width follows the
 * camera distance; trails are pre-warmed on every reseed. The speed factor is for display only.
 */
class A3DWind(private val n: Int) {
    private val hist = FloatArray(n * HISTORY * 3)
    private val pl = DoubleArray(n * 2)
    private val age = DoubleArray(n)
    private val hc = IntArray(n)
    private var s: A3DStepData? = null
    private var level = 850
    private var hacc = 0.0
    private var y: (Double, Double, Double) -> Double = { _, _, _ -> 0.0 }
    private val rng = Random(1088)

    /** Camera distance, for the ribbon width. */
    var radius = 250.0

    /** The ribbons, rewritten by [step]: 6 vertices per segment. */
    val batch = A3DBatch(
        "wind", A3DPrimitive.TRIANGLES, FloatArray(n * SEG * 18), FloatArray(n * SEG * 24),
        transparent = true, depthWrite = false, order = 4,
    )

    fun set(step: A3DStepData, level: Int, heightAt: (Double, Double, Double) -> Double) {
        s = step
        this.level = level
        y = heightAt
        reseed()
    }

    val active: Boolean
        get() = s?.let { it.u.containsKey(level) && it.levelIndex(level) >= 0 } ?: false

    private fun seed(i: Int) {
        val g = s!!.grid
        val laSpan = (g.nlat - 1) * g.dlat
        val loSpan = (g.nlon - 1) * g.dlon
        pl[i * 2] = g.lat0 + 0.2 + rng.nextDouble() * (laSpan - 0.4)
        pl[i * 2 + 1] = g.lon0 + 0.2 + rng.nextDouble() * (loSpan - 0.4)
        age[i] = 3 + rng.nextDouble() * 5
        hc[i] = 0
    }

    fun reseed() {
        batch.colors.fill(0f)
        if (active) {
            for (i in 0 until n) seed(i)
            repeat(PREWARM_STEPS) { step(PREWARM_DT) }
        }
        batch.revision++
    }

    fun step(dt: Double) {
        if (!active) return
        val st = s!!
        val u = st.u.getValue(level)
        val v = st.v.getValue(level)
        val gh = st.gh[st.levelIndex(level)]
        val g = st.grid
        val c = A3DStyle.WIND_COLOURS[level] ?: floatArrayOf(0.5f, 0.5f, 0.5f)
        hacc += dt
        val push = hacc >= 0.1
        if (push) hacc = 0.0
        val ww = WIDTH * min(1.0, max(0.25, radius / 250))
        val pos = batch.positions
        val col = batch.colors
        for (i in 0 until n) {
            var la = pl[i * 2]
            var lo = pl[i * 2 + 1]
            val uu = bilinear(u, g, la, lo)
            val vv = bilinear(v, g, la, lo)
            age[i] -= dt
            val hb = i * HISTORY * 3
            val pb = i * SEG * 18
            val cb = i * SEG * 24
            if (uu.isNaN() || vv.isNaN() || age[i] < 0) {
                seed(i)
                col.fill(0f, cb, cb + SEG * 24)
                continue
            }
            la += vv * SPEED * dt
            lo += uu * SPEED * dt / cos(la * PI / 180)
            pl[i * 2] = la
            pl[i * 2 + 1] = lo
            val hh = bilinear(gh, g, la, lo)
            val yy = y(la, lo, if (hh.isNaN()) 1500.0 else hh) + 0.3
            if (push || hc[i] == 0) {
                System.arraycopy(hist, hb, hist, hb + 3, (HISTORY - 1) * 3)
                hc[i] = min(HISTORY, hc[i] + 1)
            }
            hist[hb] = A3DProjection.px(lo).toFloat()
            hist[hb + 1] = yy.toFloat()
            hist[hb + 2] = A3DProjection.pz(la).toFloat()
            val life = min(1.0, age[i] * 2).toFloat()
            for (sg in 0 until SEG) {
                val o = pb + sg * 18
                val oc = cb + sg * 24
                if (sg + 1 >= hc[i]) { col.fill(0f, oc, oc + 24); continue }
                val ax = hist[hb + sg * 3]; val ay = hist[hb + sg * 3 + 1]; val az = hist[hb + sg * 3 + 2]
                val bx = hist[hb + sg * 3 + 3]; val by = hist[hb + sg * 3 + 4]; val bz = hist[hb + sg * 3 + 5]
                val dx = bx - ax; val dz = bz - az
                val l = hypot(dx, dz).takeIf { it > 0 } ?: 1f
                val wa = (ww * (1 - sg.toDouble() / SEG) * 0.5).toFloat()
                val wb = (ww * (1 - (sg + 1).toDouble() / SEG) * 0.5).toFloat()
                val nx = -dz / l; val nz = dx / l
                pos[o] = ax + nx * wa; pos[o + 1] = ay; pos[o + 2] = az + nz * wa
                pos[o + 3] = ax - nx * wa; pos[o + 4] = ay; pos[o + 5] = az - nz * wa
                pos[o + 6] = bx + nx * wb; pos[o + 7] = by; pos[o + 8] = bz + nz * wb
                pos[o + 9] = ax - nx * wa; pos[o + 10] = ay; pos[o + 11] = az - nz * wa
                pos[o + 12] = bx - nx * wb; pos[o + 13] = by; pos[o + 14] = bz - nz * wb
                pos[o + 15] = bx + nx * wb; pos[o + 16] = by; pos[o + 17] = bz + nz * wb
                val aa = life * (1 - sg.toFloat() / SEG)
                val ab = life * (1 - (sg + 1).toFloat() / SEG)
                for (q in 0 until 6) {
                    val a = if (q == 0 || q == 1 || q == 3) aa else ab
                    col[oc + q * 4] = c[0]; col[oc + q * 4 + 1] = c[1]; col[oc + q * 4 + 2] = c[2]; col[oc + q * 4 + 3] = a
                }
            }
        }
        batch.revision++
    }

    companion object {
        const val HISTORY = 14
        const val SEG = HISTORY - 1
        private const val WIDTH = 0.65
        /** Display speed factor: degrees per (m/s · s). Not physical. */
        private const val SPEED = 0.06
        private const val PREWARM_STEPS = 60
        private const val PREWARM_DT = 0.025

        /** Particles: the web's touch count, fewer with reduced motion. */
        fun particles(reducedMotion: Boolean): Int = if (reducedMotion) 900 else 1200
    }
}
