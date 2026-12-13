package aero.flyfun.weather.model.atmos3d

import kotlin.math.cos
import kotlin.math.floor
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin
import kotlin.math.sqrt

/*
 * The stylised cumulonimbus of the convection layer (#1088, web `layers/convection.ts`): one
 * continuous mesh of noise-bumped ellipsoid billows, shaded by a fixed light in vertex colours,
 * and the lightning that flickers inside columns where ECMWF forecasts it.
 */

/** Smooth lumps on a unit direction (a few sine octaves, seeded per billow). */
private fun lumps(x: Double, y: Double, z: Double, s: Double): Double =
    0.55 * sin(4.1 * x + s) * sin(3.7 * y + 1.3 * s) * sin(4.3 * z + 0.7 * s) +
        0.3 * sin(9.3 * x + 2.1 * s) * sin(8.7 * y + s) * sin(9.9 * z + 1.7 * s) +
        0.15 * sin(17 * x + s) * sin(19 * y + 2.3 * s) * sin(18 * z + s)

/** Unit icosphere, three.js `IcosahedronGeometry(1, 2)` non-indexed: 180 triangles. */
internal val ICOSPHERE: FloatArray = run {
    val t = (1 + sqrt(5.0)) / 2
    val v = doubleArrayOf(
        -1.0, t, 0.0, 1.0, t, 0.0, -1.0, -t, 0.0, 1.0, -t, 0.0,
        0.0, -1.0, t, 0.0, 1.0, t, 0.0, -1.0, -t, 0.0, 1.0, -t,
        t, 0.0, -1.0, t, 0.0, 1.0, -t, 0.0, -1.0, -t, 0.0, 1.0,
    )
    val f = intArrayOf(
        0, 11, 5, 0, 5, 1, 0, 1, 7, 0, 7, 10, 0, 10, 11, 1, 5, 9, 5, 11, 4, 11, 10, 2, 10, 7, 6, 7, 1, 8,
        3, 9, 4, 3, 4, 2, 3, 2, 6, 3, 6, 8, 3, 8, 9, 4, 9, 5, 2, 4, 11, 6, 2, 10, 8, 6, 7, 9, 8, 1,
    )
    val detail = 2
    val cols = detail + 1
    val out = FloatBuf(20 * cols * cols * 9)
    fun vert(i: Int) = doubleArrayOf(v[i * 3], v[i * 3 + 1], v[i * 3 + 2])
    fun lerp(a: DoubleArray, b: DoubleArray, k: Double) = DoubleArray(3) { a[it] + (b[it] - a[it]) * k }
    fun push(p: DoubleArray) {
        val l = sqrt(p[0] * p[0] + p[1] * p[1] + p[2] * p[2])
        out.add3(p[0] / l, p[1] / l, p[2] / l)
    }
    var q = 0
    while (q < f.size) {
        val a = vert(f[q]); val b = vert(f[q + 1]); val c = vert(f[q + 2])
        val g = Array(cols + 1) { i ->
            val aj = lerp(a, c, i.toDouble() / cols)
            val bj = lerp(b, c, i.toDouble() / cols)
            val rows = cols - i
            Array(rows + 1) { j -> if (j == 0 && i == cols) aj else lerp(aj, bj, j.toDouble() / rows) }
        }
        for (i in 0 until cols) {
            for (j in 0 until 2 * (cols - i) - 1) {
                val k = floor(j / 2.0).toInt()
                if (j % 2 == 0) { push(g[i][k + 1]); push(g[i + 1][k]); push(g[i][k]) }
                else { push(g[i][k + 1]); push(g[i + 1][k + 1]); push(g[i + 1][k]) }
            }
        }
        q += 3
    }
    out.toArray()
}

/** The fixed light of the CB shading (web `LIGHT`), normalised. */
private val LIGHT: DoubleArray = run {
    val v = doubleArrayOf(-0.45, 0.8, 0.4)
    val n = sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    doubleArrayOf(v[0] / n, v[1] / n, v[2] / n)
}

/** Accumulates billows into one solid vertex-coloured mesh. */
internal class CbMesh {
    private val pos = FloatBuf(4096)
    private val col = FloatBuf(4096)

    val isEmpty: Boolean get() = pos.isEmpty

    /** One billow: a bumped ellipsoid (flat underside), coloured lo -> hi along its own height. */
    fun billow(
        cx: Double, cy: Double, cz: Double,
        rx: Double, ry: Double, rz: Double,
        yaw: Double, bump: Double, seed: Double,
        lo: RGB, hi: RGB,
    ) {
        val n = ICOSPHERE.size / 3
        val cyw = cos(yaw)
        val syw = sin(yaw)
        val pts = DoubleArray(n * 3)
        for (k in 0 until n) {
            val x = ICOSPHERE[k * 3].toDouble(); val y = ICOSPHERE[k * 3 + 1].toDouble(); val z = ICOSPHERE[k * 3 + 2].toDouble()
            val f = 1 + bump * lumps(x, y, z, seed)
            val yy = if (y < 0) y * 0.45 else y
            val lx = x * rx * f; val lz = z * rz * f
            pts[k * 3] = cx + lx * cyw + lz * syw
            pts[k * 3 + 1] = cy + yy * ry * f
            pts[k * 3 + 2] = cz - lx * syw + lz * cyw
        }
        var k = 0
        while (k + 2 < n) {
            val ax = pts[k * 3]; val ay = pts[k * 3 + 1]; val az = pts[k * 3 + 2]
            val e1x = pts[k * 3 + 3] - ax; val e1y = pts[k * 3 + 4] - ay; val e1z = pts[k * 3 + 5] - az
            val e2x = pts[k * 3 + 6] - ax; val e2y = pts[k * 3 + 7] - ay; val e2z = pts[k * 3 + 8] - az
            var nx = e1y * e2z - e1z * e2y
            var ny = e1z * e2x - e1x * e2z
            var nz = e1x * e2y - e1y * e2x
            val l = sqrt(nx * nx + ny * ny + nz * nz).takeIf { it > 0 } ?: 1.0
            nx /= l; ny /= l; nz /= l
            val lit = 0.5 + 0.5 * max(0.0, nx * LIGHT[0] + ny * LIGHT[1] + nz * LIGHT[2])
            for (v in 0 until 3) {
                val dirY = ICOSPHERE[(k + v) * 3 + 1].toDouble()
                val t = min(1.0, max(0.0, (dirY + 1) / 2))
                val c = A3DColour.mix(lo, hi, t)
                pos.add3(pts[(k + v) * 3], pts[(k + v) * 3 + 1], pts[(k + v) * 3 + 2])
                col.add4((c[0] * lit).toFloat(), (c[1] * lit).toFloat(), (c[2] * lit).toFloat(), 1f)
            }
            k += 3
        }
    }

    fun batch(): A3DBatch = A3DBatch("convection", A3DPrimitive.TRIANGLES, pos.toArray(), col.toArray(), order = 0)
}

/**
 * Lightning inside the CBs where ECMWF forecasts it: each column flickers (1-3 strokes of
 * ~70 ms) at random intervals, more often for a higher flash density, its body lit blue-white and
 * a halo glowing around it. With reduced motion, a steady faint glow instead. Driven by the
 * renderer's frame loop via [update] (web `LightningFx`).
 */
class A3DLightning(private val flashes: List<Flash>) {
    class Flash(
        val body: A3DBatch,
        val x: Double, val z: Double, val yLo: Double, val yHi: Double,
        val size: Double,
        /** ECMWF flash density, km⁻² day⁻¹: more means more frequent flashes. */
        val density: Double,
        val seed: Double,
    )

    /** One additive halo sprite per column; its position and opacity change per flash. */
    val halos: List<A3DBatch> = flashes.map { f ->
        A3DBatch(
            "convection", A3DPrimitive.POINTS,
            floatArrayOf(f.x.toFloat(), ((f.yLo + f.yHi) / 2).toFloat(), f.z.toFloat()),
            floatArrayOf(0.62f, 0.75f, 1f, 1f), pointSizes = floatArrayOf(f.size.toFloat()),
            sprite = A3DSprite.SOFT, transparent = true, depthWrite = false, additive = true, order = 1,
        ).also { it.tint[3] = 0f }
    }
    private val next = DoubleArray(flashes.size)
    private val strokes = Array(flashes.size) { ArrayList<Double>() }
    private val lit = BooleanArray(flashes.size)
    private var rnd: Double = (flashes.sumOf { it.seed } + 1).mod(1.0).takeIf { it > 0 } ?: 0.37
    var reducedMotion = false
        set(value) {
            field = value
            for (k in flashes.indices) {
                halos[k].tint[3] = if (value) 0.22f else 0f
                val c = if (value) floatArrayOf(1.08f, 1.1f, 1.18f) else floatArrayOf(1f, 1f, 1f)
                c.copyInto(flashes[k].body.tint, 0)
            }
        }

    val active: Boolean get() = !reducedMotion && flashes.isNotEmpty()

    private fun rand(): Double {
        rnd = (rnd * 9301 + 49297).mod(233280.0) / 233280
        return rnd
    }

    /** Advance to [nowMs]. True when anything changed and needs a redraw. */
    fun update(nowMs: Double): Boolean {
        if (!active) return false
        var changed = false
        for (k in flashes.indices) {
            val f = flashes[k]
            if (next[k] == 0.0) next[k] = nowMs + rand() * 3000
            val st = strokes[k]
            if (nowMs >= next[k] && st.isEmpty()) {
                val n = 1 + floor(rand() * 3).toInt()
                var t = nowMs
                repeat(n) {
                    st.add(t); st.add(t + 50 + rand() * 40)
                    t += 120 + rand() * 80
                }
                val y = f.yLo + rand() * (f.yHi - f.yLo)
                halos[k].positions[1] = y.toFloat()
                halos[k].revision++
                val mean = min(5000.0, max(700.0, 4500 / (1 + f.density * 10)))
                next[k] = t + mean * (0.4 + rand() * 1.2)
            }
            // A stroke stays lit until one frame has shown it, so a slow device still sees every flash.
            while (st.size >= 2 && nowMs > st[1] && !(!lit[k] && nowMs >= st[0])) { st.removeAt(0); st.removeAt(0) }
            val on = st.size >= 2 && nowMs >= st[0]
            if (on != lit[k]) {
                lit[k] = on
                changed = true
                val amp = 0.6 + min(0.4, f.density)
                halos[k].tint[3] = if (on) (0.55 + 0.45 * amp).toFloat() else 0f
                val c = if (on) floatArrayOf(1.6f, 1.7f, 2.0f) else floatArrayOf(1f, 1f, 1f)
                c.copyInto(f.body.tint, 0)
            }
        }
        return changed
    }
}
