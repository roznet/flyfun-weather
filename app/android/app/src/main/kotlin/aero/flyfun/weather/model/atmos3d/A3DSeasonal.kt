package aero.flyfun.weather.model.atmos3d

import aero.flyfun.weather.model.IsoTime
import java.time.Instant
import java.time.ZoneOffset
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sign
import kotlin.math.sin
import kotlin.math.sqrt
import kotlin.random.Random

/*
 * Seasonal visitor (#1111, web `seasonal-path.ts` + `layers/seasonal.ts`): on steps valid on 24 or
 * 25 December (UTC) a small model built from primitives in code flies at the 300 hPa height,
 * carried by that level's wind plus a slow random wander, turning back near the lattice edge.
 * Not weather. The model is unlit vertex colours with the web's fixed light baked in; each frame
 * the few thousand vertices are moved here and re-uploaded (like the wind ribbons). With reduced
 * motion it is parked and still. Same rules as the iOS `A3DSeasonal.swift`.
 */

/** The pure flight rules, line for line with the web's `seasonal-path.ts`. */
object A3DSeasonalPath {
    const val LEVEL = 300
    const val FALLBACK_M = 9000.0
    const val SPEED = 0.012
    const val AIRSPEED = 25.0
    const val WANDER = 0.9
    const val EDGE_DEG = 4.0
    const val TURN_RATE = 1.6

    data class State(var lat: Double, var lon: Double, var heading: Double, var track: Double, var turn: Double)

    /** Whether a valid time (ISO) is on 24 or 25 December, UTC. */
    fun isDay(validIso: String?): Boolean {
        val ms = IsoTime.parseEpochMs(validIso) ?: return false
        val d = Instant.ofEpochMilli(ms).atZone(ZoneOffset.UTC)
        return d.monthValue == 12 && (d.dayOfMonth == 24 || d.dayOfMonth == 25)
    }

    /** 300 hPa when the step has its wind, else the highest wind level, else null. */
    fun pickLevel(levels: Iterable<Int>): Int? {
        var best: Int? = null
        for (l in levels) {
            if (l == LEVEL) return l
            if (best == null || l < best) best = l
        }
        return best
    }

    fun start(g: A3DGrid): State = State((g.lat0 + g.latMax) / 2, (g.lon0 + g.lonMax) / 2, PI / 2, PI / 2, 0.0)

    fun angleTo(a: Double, b: Double): Double {
        var d = (b - a) % (2 * PI)
        if (d > PI) d -= 2 * PI
        if (d < -PI) d += 2 * PI
        return d
    }

    /** One frame. [rand] returns [0, 1). */
    fun step(s: State, g: A3DGrid, u: FloatArray?, v: FloatArray?, dt: Double, rand: () -> Double) {
        val midLat = (g.lat0 + g.latMax) / 2
        val midLon = (g.lon0 + g.lonMax) / 2
        var wu = u?.let { bilinear(it, g, s.lat, s.lon) } ?: 0.0
        var wv = v?.let { bilinear(it, g, s.lat, s.lon) } ?: 0.0
        val noData = wu.isNaN() || wv.isNaN()
        if (noData) { wu = 0.0; wv = 0.0 }
        val nearEdge = noData || s.lat < g.lat0 + EDGE_DEG || s.lat > g.latMax - EDGE_DEG ||
            s.lon < g.lon0 + EDGE_DEG || s.lon > g.lonMax - EDGE_DEG
        if (nearEdge) {
            val home = atan2((midLon - s.lon) * cos(s.lat * PI / 180), midLat - s.lat)
            val d = angleTo(s.heading, home)
            s.heading += sign(d) * min(abs(d), TURN_RATE * dt)
        } else {
            s.heading += (rand() - 0.5) * 2 * WANDER * dt
        }
        val wk = if (nearEdge) 0.0 else 1.0
        val air = if (nearEdge) AIRSPEED * 2 else AIRSPEED
        val ve = wu * wk + air * sin(s.heading)
        val vn = wv * wk + air * cos(s.heading)
        s.lat += vn * SPEED * dt
        s.lon += ve * SPEED * dt / max(0.2, cos(s.lat * PI / 180))
        s.lat = min(g.latMax, max(g.lat0, s.lat))
        s.lon = min(g.lonMax, max(g.lon0, s.lon))
        if (hypot(ve, vn) > 0.1) {
            val d = angleTo(s.track, atan2(ve, vn))
            val turn = d * min(1.0, dt * 3)
            s.track += turn
            s.turn = if (dt > 0) turn / dt else 0.0
        }
    }
}

/** Builds the model once (local vertices per node) and poses it each frame. */
class A3DSeasonal(private val still: Boolean) {
    private class Node(val parent: Int?, val offset: FloatArray)
    private class Runner(val root: Int, val legs: List<Int>, val phase: Double)

    private val nodes = ArrayList<Node>()
    private val vNode: IntArray
    private val local: FloatArray
    private val team = ArrayList<Runner>()
    private val reinLocal: FloatArray

    val mesh: A3DBatch
    val reins: A3DBatch
    val glow: A3DBatch
    val trail: A3DBatch
    val batches: List<A3DBatch> get() = listOf(mesh, reins, glow, trail)

    private var state: A3DSeasonalPath.State? = null
    private var data: A3DStepData? = null
    private var level: Int? = null
    private var y: (Double, Double, Double) -> Double = { _, _, _ -> 0.0 }
    private var t = 0.0
    private var trailN = 0
    private var trailAcc = 0.0
    private val rng = Random(1111)
    private var day = false

    /** Camera distance, for the size. */
    var radius = 250.0

    init {
        val vn = ArrayList<Int>()
        val loc = ArrayList<Float>()
        val col = ArrayList<Float>()
        val idx = ArrayList<Int>()
        buildModel(vn, loc, col, idx)
        vNode = vn.toIntArray()
        local = loc.toFloatArray()
        mesh = A3DBatch(LAYER, A3DPrimitive.TRIANGLES, local.copyOf(), col.toFloatArray(), indices = idx.toIntArray(), order = 8)
        val rl = ArrayList<Float>()
        for ((x, z) in TEAM_XZ) rl += listOf(0f, 0.6f, -0.7f, x.toFloat(), 0.7f, z.toFloat() + 0.2f)
        reinLocal = rl.toFloatArray()
        val gold = A3DColour.linear(GOLD)
        reins = A3DBatch(
            LAYER, A3DPrimitive.LINES, reinLocal.copyOf(),
            FloatArray(reinLocal.size / 3 * 4) { i -> if (i % 4 == 3) 1f else gold[i % 4] }, order = 8,
        )
        val gc = A3DColour.linear(0xffd27a)
        glow = A3DBatch(
            LAYER, A3DPrimitive.POINTS, FloatArray(3), floatArrayOf(gc[0], gc[1], gc[2], 0.45f), pointSizes = floatArrayOf(4.5f),
            sprite = A3DSprite.SOFT, transparent = true, depthWrite = false, additive = true, order = 9,
        )
        trail = A3DBatch(
            LAYER, A3DPrimitive.POINTS, FloatArray(TRAIL * 3), FloatArray(TRAIL * 4), pointSizes = FloatArray(TRAIL) { 0.9f },
            sprite = A3DSprite.SOFT, transparent = true, depthWrite = false, additive = true, order = 9,
        )
    }

    /** On 24 / 25 Dec and with a step to fly over. */
    val active: Boolean get() = day && data != null

    /** Whether it moves (and so keeps the render loop going). */
    val moving: Boolean get() = active && !still

    /** Point it at a step; it keeps its place across steps unless off the lattice. */
    fun set(step: A3DStepData?, heightAt: (Double, Double, Double) -> Double) {
        data = step
        y = heightAt
        day = step != null && A3DSeasonalPath.isDay(step.header.valid)
        if (step == null || !day) return
        level = A3DSeasonalPath.pickLevel(step.u.keys)
        val g = step.grid
        val s = state
        if (s == null || s.lat < g.lat0 || s.lat > g.latMax || s.lon < g.lon0 || s.lon > g.lonMax) {
            state = A3DSeasonalPath.start(g)
            trailN = 0
        }
        pose()
    }

    /** Move and pose for this frame. Returns whether it moved. */
    fun step(dt: Double): Boolean {
        val s = state ?: return false
        val d = data ?: return false
        if (!active) return false
        if (still) { pose(); return false }
        t += dt
        val l = level
        A3DSeasonalPath.step(s, d.grid, l?.let { d.u[it] }, l?.let { d.v[it] }, dt) { rng.nextDouble() }
        val p = pose()
        trailAcc += dt
        val tp = trail.positions
        if (trailAcc >= TRAIL_DT) {
            trailAcc = 0.0
            System.arraycopy(tp, 0, tp, 3, (TRAIL - 1) * 3)
            val sz = size()
            val back = 0.9 * sz
            tp[0] = p[0] - (sin(s.track) * back).toFloat()
            tp[1] = p[1] + (0.4 * sz).toFloat()
            tp[2] = p[2] + (cos(s.track) * back).toFloat()
            trailN = min(TRAIL, trailN + 1)
        }
        val col = trail.colors
        for (i in 0 until TRAIL) {
            val a = if (i < trailN) (1 - i.toFloat() / TRAIL) * 0.8f else 0f
            val tw = (0.75 + 0.25 * sin(t * 14 + i * 1.7)).toFloat()
            val f = i.toFloat() / TRAIL
            col[i * 4] = 1f; col[i * 4 + 1] = 0.85f + 0.15f * f; col[i * 4 + 2] = 0.55f + 0.45f * f; col[i * 4 + 3] = a * tw
        }
        trail.pointSizes!!.fill((0.9 * size() / SIZE_AT_OVERVIEW).toFloat())
        trail.revision++
        return true
    }

    /** Clear the trail (shown again after being hidden). */
    fun resetTrail() {
        trailN = 0
        trail.colors.fill(0f)
        trail.revision++
    }

    private fun size(): Double = SIZE_AT_OVERVIEW * min(1.4, max(0.1, radius / 250))

    private fun height(lat: Double, lon: Double): Double {
        var m = A3DSeasonalPath.FALLBACK_M
        val d = data
        val l = level
        val i = if (d != null && l != null) d.levelIndex(l) else -1
        if (d != null && i >= 0) {
            val g = d.grid
            val r = ((lat - g.lat0) / g.dlat).roundToInt()
            val c = ((lon - g.lon0) / g.dlon).roundToInt()
            if (r in 0 until g.nlat && c in 0 until g.nlon) {
                val h = d.gh[i][r * g.nlon + c].toDouble()
                if (h.isFinite()) m = h
            }
        }
        return y(lat, lon, m)
    }

    /** Write the posed vertices; returns the anchor (scene units). */
    private fun pose(): FloatArray {
        val s = state ?: return FloatArray(3)
        val k = size().toFloat()
        val anchor = floatArrayOf(
            A3DProjection.px(s.lon).toFloat(), height(s.lat, s.lon).toFloat() + 0.6f * k, A3DProjection.pz(s.lat).toFloat(),
        )
        // Model faces -z (north at track 0): yaw by -track, bank into the turn.
        val roll = if (still) 0f else max(-0.5, min(0.5, -s.turn * 0.35)).toFloat()
        val world = M3.mul(M3.rotY((-s.track).toFloat()), M3.rotZ(roll))
        val nr = Array(nodes.size) { M3.IDENTITY }
        val nt = Array(nodes.size) { FloatArray(3) }
        val bob = HashMap<Int, Float>()
        val swing = HashMap<Int, Float>()
        if (!still) {
            for (a in team) {
                val w = t * 9 + a.phase
                bob[a.root] = (abs(sin(w)) * 0.12).toFloat()
                a.legs.forEachIndexed { j, leg -> swing[leg] = (sin(w + if (j < 2) 0.0 else PI) * 0.6).toFloat() }
            }
        }
        for ((i, n) in nodes.withIndex()) {
            val off = n.offset.copyOf()
            bob[i]?.let { off[1] += it }
            val r = swing[i]?.let { M3.rotX(it) } ?: M3.IDENTITY
            val p = n.parent
            if (p != null) {
                nr[i] = M3.mul(nr[p], r)
                val o = M3.apply(nr[p], off)
                nt[i] = floatArrayOf(nt[p][0] + o[0], nt[p][1] + o[1], nt[p][2] + o[2])
            } else {
                nr[i] = r
                nt[i] = off
            }
        }
        val pos = mesh.positions
        val q = FloatArray(3)
        for (vi in vNode.indices) {
            val ni = vNode[vi]
            q[0] = local[vi * 3]; q[1] = local[vi * 3 + 1]; q[2] = local[vi * 3 + 2]
            val m = M3.apply(nr[ni], q)
            m[0] += nt[ni][0]; m[1] += nt[ni][1]; m[2] += nt[ni][2]
            val w = M3.apply(world, m)
            pos[vi * 3] = w[0] * k + anchor[0]; pos[vi * 3 + 1] = w[1] * k + anchor[1]; pos[vi * 3 + 2] = w[2] * k + anchor[2]
        }
        mesh.revision++
        val rp = reins.positions
        for (vi in 0 until reinLocal.size / 3) {
            q[0] = reinLocal[vi * 3]; q[1] = reinLocal[vi * 3 + 1]; q[2] = reinLocal[vi * 3 + 2]
            val w = M3.apply(world, q)
            rp[vi * 3] = w[0] * k + anchor[0]; rp[vi * 3 + 1] = w[1] * k + anchor[1]; rp[vi * 3 + 2] = w[2] * k + anchor[2]
        }
        reins.revision++
        val gw = M3.apply(world, floatArrayOf(0f, 0.8f, -1.4f))
        glow.positions[0] = gw[0] * k + anchor[0]; glow.positions[1] = gw[1] * k + anchor[1]; glow.positions[2] = gw[2] * k + anchor[2]
        glow.pointSizes!![0] = 4.5f * k
        glow.revision++
        return anchor
    }

    private fun buildModel(vNodeOut: ArrayList<Int>, localOut: ArrayList<Float>, colOut: ArrayList<Float>, idxOut: ArrayList<Int>) {
        fun add(shape: A3DShape, node: Int, hex: Int, at: FloatArray, rot: FloatArray = M3.IDENTITY, unlit: Boolean = false) {
            val base = vNodeOut.size
            for (i in 0 until shape.positions.size / 3) {
                val p = M3.apply(rot, floatArrayOf(shape.positions[i * 3], shape.positions[i * 3 + 1], shape.positions[i * 3 + 2]))
                localOut += listOf(p[0] + at[0], p[1] + at[1], p[2] + at[2])
                vNodeOut += node
                val n = M3.apply(rot, floatArrayOf(shape.normals[i * 3], shape.normals[i * 3 + 1], shape.normals[i * 3 + 2]))
                val c = shade(hex, n, unlit)
                colOut += listOf(c[0], c[1], c[2], 1f)
            }
            for (ix in shape.indices) idxOut += ix + base
        }
        fun v(x: Number, y: Number, z: Number) = floatArrayOf(x.toFloat(), y.toFloat(), z.toFloat())
        val pi = PI.toFloat()
        nodes += Node(null, FloatArray(3))
        // Sled.
        add(A3DShape.box(0.9f, 0.42f, 1.4f), 0, RED, v(0, 0.42, 0))
        add(A3DShape.box(0.9f, 0.55f, 0.16f), 0, RED, v(0, 0.85, 0.62))
        add(A3DShape.box(0.94f, 0.05f, 1.44f), 0, GOLD, v(0, 0.64, 0))
        for (side in floatArrayOf(-0.42f, 0.42f)) {
            add(A3DShape.box(0.05f, 0.05f, 1.9f), 0, GOLD, v(side, 0.02, -0.05))
            add(A3DShape.torus(0.2f, 0.025f, 6, 12, pi), 0, GOLD, v(side, 0.22, -1.0), M3.euler(0f, pi / 2, pi / 2))
            for (z in floatArrayOf(-0.45f, 0.45f)) add(A3DShape.box(0.04f, 0.22f, 0.04f), 0, GOLD, v(side, 0.13, z))
        }
        // Driver.
        add(A3DShape.cylinder(0.22f, 0.3f, 0.62f, 12), 0, RED, v(0, 0.92, 0.15))
        add(A3DShape.cylinder(0.255f, 0.27f, 0.07f, 12), 0, DARK, v(0, 0.82, 0.15))
        add(A3DShape.sphere(0.17f, 12, 10), 0, SKIN, v(0, 1.38, 0.15))
        add(A3DShape.cylinder(0f, 0.15f, 0.3f, 10), 0, WHITE, v(0, 1.22, 0.04), M3.rotX(pi))
        add(A3DShape.torus(0.15f, 0.04f, 6, 14, 2 * pi), 0, WHITE, v(0, 1.53, 0.17), M3.rotX(pi / 2))
        add(A3DShape.cylinder(0f, 0.15f, 0.38f, 12), 0, RED, v(0, 1.7, 0.2), M3.rotX(0.35f))
        add(A3DShape.sphere(0.06f, 8, 6), 0, WHITE, v(0, 1.86, 0.28))
        for (side in floatArrayOf(-1f, 1f)) {
            add(A3DShape.cylinder(0.06f, 0.07f, 0.42f, 6), 0, RED, v(side * 0.27f, 1.0, -0.05), M3.rotX(1.1f))
            add(A3DShape.sphere(0.06f, 6, 5), 0, DARK, v(side * 0.27f, 0.92, -0.24))
        }
        add(A3DShape.sphere(0.32f, 12, 10), 0, 0x8a5a2b, v(0.12, 0.95, 0.5))
        add(A3DShape.box(0.22f, 0.22f, 0.22f), 0, 0x2e8b57, v(-0.28, 0.75, 0.48))
        // Team.
        TEAM_XZ.forEachIndexed { i, (x, z) ->
            val root = nodes.size
            nodes += Node(0, v(x, 0.15, z))
            val lead = i == TEAM_XZ.size - 1
            add(A3DShape.capsule(0.16f, 0.5f, 4, 8), root, COAT, v(0, 0.55, 0), M3.rotX(pi / 2))
            add(A3DShape.cylinder(0.06f, 0.08f, 0.32f, 6), root, COAT, v(0, 0.78, -0.38), M3.rotX(-0.6f))
            add(A3DShape.sphere(0.11f, 10, 8), root, COAT, v(0, 0.93, -0.5))
            add(A3DShape.cylinder(0.05f, 0.07f, 0.16f, 6), root, COAT, v(0, 0.9, -0.6), M3.rotX(pi / 2))
            add(A3DShape.sphere(if (lead) 0.05f else 0.035f, 8, 6), root, if (lead) 0xff2a2a else 0x2a1a10, v(0, 0.9, -0.69), unlit = lead)
            for (side in floatArrayOf(-1f, 1f)) {
                add(A3DShape.cylinder(0.012f, 0.02f, 0.26f, 4), root, ANTLER, v(side * 0.06f, 1.12, -0.48), M3.rotZ(side * -0.5f))
                add(A3DShape.cylinder(0.01f, 0.015f, 0.12f, 4), root, ANTLER, v(side * 0.1f, 1.15, -0.56), M3.rotX(-0.7f))
            }
            val legs = ArrayList<Int>()
            for ((lx, lz) in listOf(-0.09f to -0.22f, 0.09f to -0.22f, -0.09f to 0.22f, 0.09f to 0.22f)) {
                val hip = nodes.size
                nodes += Node(root, v(lx, 0.5, lz))
                add(A3DShape.cylinder(0.03f, 0.025f, 0.5f, 5), hip, COAT, v(0, -0.25, 0))
                legs += hip
            }
            add(A3DShape.sphere(0.05f, 6, 5), root, WHITE, v(0, 0.62, 0.34))
            team += Runner(root, legs, i * 0.9)
        }
    }

    companion object {
        /** Model length is about 6.5 model units; one model unit is this many scene units at the overview. */
        const val SIZE_AT_OVERVIEW = 0.9
        const val TRAIL = 48
        const val TRAIL_DT = 0.06
        const val LAYER = "seasonal"

        const val RED = 0xc8102e
        const val GOLD = 0xe8b84a
        const val WHITE = 0xf4f4f0
        const val SKIN = 0xf1c7a5
        const val COAT = 0x7a4a2a
        const val ANTLER = 0xd9c39a
        const val DARK = 0x1a1a1a

        /** Team positions (x, z) ahead of the sled, lead one last (red nose). */
        val TEAM_XZ = listOf(-0.3 to -1.7, 0.3 to -1.7, -0.3 to -2.8, 0.3 to -2.8, 0.0 to -3.9)

        /** The web's lights baked into a colour: ambient plus a directional light from (-2, 4, 1). */
        fun shade(hex: Int, n: FloatArray, unlit: Boolean): FloatArray {
            val c = A3DColour.linear(hex)
            if (unlit) return c
            val l = M3.normalize(floatArrayOf(-2f, 4f, 1f))
            val nn = M3.normalize(n)
            val k = min(1.6f, 0.75f + 0.9f * max(0f, nn[0] * l[0] + nn[1] * l[1] + nn[2] * l[2]))
            return floatArrayOf(min(1f, c[0] * k), min(1f, c[1] * k), min(1f, c[2] * k))
        }
    }
}

/** 3×3 matrices as 9 floats, column-major (three.js conventions). */
object M3 {
    val IDENTITY = floatArrayOf(1f, 0f, 0f, 0f, 1f, 0f, 0f, 0f, 1f)

    fun rotX(a: Float) = floatArrayOf(1f, 0f, 0f, 0f, cos(a), sin(a), 0f, -sin(a), cos(a))
    fun rotY(a: Float) = floatArrayOf(cos(a), 0f, -sin(a), 0f, 1f, 0f, sin(a), 0f, cos(a))
    fun rotZ(a: Float) = floatArrayOf(cos(a), sin(a), 0f, -sin(a), cos(a), 0f, 0f, 0f, 1f)

    /** three.js Euler order XYZ: Rx * Ry * Rz. */
    fun euler(x: Float, y: Float, z: Float) = mul(rotX(x), mul(rotY(y), rotZ(z)))

    fun apply(m: FloatArray, v: FloatArray) = floatArrayOf(
        m[0] * v[0] + m[3] * v[1] + m[6] * v[2],
        m[1] * v[0] + m[4] * v[1] + m[7] * v[2],
        m[2] * v[0] + m[5] * v[1] + m[8] * v[2],
    )

    fun mul(a: FloatArray, b: FloatArray): FloatArray {
        val out = FloatArray(9)
        for (c in 0 until 3) {
            val col = apply(a, floatArrayOf(b[c * 3], b[c * 3 + 1], b[c * 3 + 2]))
            out[c * 3] = col[0]; out[c * 3 + 1] = col[1]; out[c * 3 + 2] = col[2]
        }
        return out
    }

    fun normalize(v: FloatArray): FloatArray {
        val l = sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
        return if (l > 0) floatArrayOf(v[0] / l, v[1] / l, v[2] / l) else v
    }
}

/** Primitive meshes in the shapes of three.js's geometries (same parameters), with normals. */
class A3DShape private constructor() {
    private val pos = ArrayList<Float>()
    private val nor = ArrayList<Float>()
    private val idx = ArrayList<Int>()
    val positions: FloatArray get() = pos.toFloatArray()
    val normals: FloatArray get() = nor.toFloatArray()
    val indices: IntArray get() = idx.toIntArray()
    private val count get() = pos.size / 3

    private fun put(p: FloatArray, n: FloatArray) {
        pos += p[0]; pos += p[1]; pos += p[2]
        nor += n[0]; nor += n[1]; nor += n[2]
    }

    /** Two triangles per cell of a (cols + 1) × (rows + 1) vertex grid. */
    private fun grid(cols: Int, rows: Int) {
        val w = cols + 1
        val start = count - w * (rows + 1)
        for (y in 0 until rows) for (x in 0 until cols) {
            val a = start + y * w + x
            val b = a + 1
            val c = a + w
            val d = c + 1
            idx += listOf(a, c, b, b, c, d)
        }
    }

    companion object {
        private val PIF = PI.toFloat()

        /** BoxGeometry(w, h, d), centred. */
        fun box(w: Float, h: Float, d: Float) = A3DShape().apply {
            val faces = listOf(
                Triple(floatArrayOf(1f, 0f, 0f), floatArrayOf(0f, 0f, -1f), floatArrayOf(0f, 1f, 0f)),
                Triple(floatArrayOf(-1f, 0f, 0f), floatArrayOf(0f, 0f, 1f), floatArrayOf(0f, 1f, 0f)),
                Triple(floatArrayOf(0f, 1f, 0f), floatArrayOf(1f, 0f, 0f), floatArrayOf(0f, 0f, -1f)),
                Triple(floatArrayOf(0f, -1f, 0f), floatArrayOf(1f, 0f, 0f), floatArrayOf(0f, 0f, 1f)),
                Triple(floatArrayOf(0f, 0f, 1f), floatArrayOf(1f, 0f, 0f), floatArrayOf(0f, 1f, 0f)),
                Triple(floatArrayOf(0f, 0f, -1f), floatArrayOf(-1f, 0f, 0f), floatArrayOf(0f, 1f, 0f)),
            )
            val half = floatArrayOf(w / 2, h / 2, d / 2)
            for ((n, a, b) in faces) {
                val base = count
                for ((i, j) in listOf(-1f to -1f, 1f to -1f, 1f to 1f, -1f to 1f)) {
                    put(FloatArray(3) { (n[it] + a[it] * i + b[it] * j) * half[it] }, n)
                }
                idx += listOf(base, base + 1, base + 2, base, base + 2, base + 3)
            }
        }

        /** SphereGeometry(r, widthSegments, heightSegments). */
        fun sphere(r: Float, ws: Int, hs: Int) = A3DShape().apply {
            for (iy in 0..hs) {
                val v = iy.toFloat() / hs
                for (ix in 0..ws) {
                    val u = ix.toFloat() / ws
                    val n = floatArrayOf(-cos(u * 2 * PIF) * sin(v * PIF), cos(v * PIF), sin(u * 2 * PIF) * sin(v * PIF))
                    put(floatArrayOf(n[0] * r, n[1] * r, n[2] * r), n)
                }
            }
            grid(ws, hs)
        }

        /** CylinderGeometry(radiusTop, radiusBottom, height, radialSegments), with caps; a cone has radiusTop 0. */
        fun cylinder(rt: Float, rb: Float, h: Float, rs: Int) = A3DShape().apply {
            val slope = (rb - rt) / h
            for (iy in 0..1) {
                val r = if (iy == 0) rt else rb
                val y = if (iy == 0) h / 2 else -h / 2
                for (ix in 0..rs) {
                    val th = ix.toFloat() / rs * 2 * PIF
                    put(floatArrayOf(r * sin(th), y, r * cos(th)), M3.normalize(floatArrayOf(sin(th), slope, cos(th))))
                }
            }
            grid(rs, 1)
            for ((r, y, ny) in listOf(Triple(rt, h / 2, 1f), Triple(rb, -h / 2, -1f))) {
                if (r <= 0f) continue
                val c = count
                put(floatArrayOf(0f, y, 0f), floatArrayOf(0f, ny, 0f))
                for (ix in 0..rs) {
                    val th = ix.toFloat() / rs * 2 * PIF
                    put(floatArrayOf(r * sin(th), y, r * cos(th)), floatArrayOf(0f, ny, 0f))
                }
                for (ix in 0 until rs) idx += listOf(c, c + 1 + ix, c + 2 + ix)
            }
        }

        /** TorusGeometry(radius, tube, radialSegments, tubularSegments, arc), in the xy plane. */
        fun torus(big: Float, r: Float, rs: Int, ts: Int, arc: Float) = A3DShape().apply {
            for (j in 0..rs) {
                val v = j.toFloat() / rs * 2 * PIF
                for (i in 0..ts) {
                    val u = i.toFloat() / ts * arc
                    val p = floatArrayOf((big + r * cos(v)) * cos(u), (big + r * cos(v)) * sin(u), r * sin(v))
                    put(p, M3.normalize(floatArrayOf(p[0] - big * cos(u), p[1] - big * sin(u), p[2])))
                }
            }
            grid(ts, rs)
        }

        /** CapsuleGeometry(radius, length, capSegments, radialSegments) along y. */
        fun capsule(r: Float, len: Float, caps: Int, rs: Int) = A3DShape().apply {
            val rows = caps * 2 + 1
            for (iy in 0..rows) {
                val top = iy <= caps
                val phi = if (top) iy.toFloat() / caps * PIF / 2 else PIF / 2 + (iy - caps - 1).toFloat() / caps * PIF / 2
                val yOff = if (top) len / 2 else -len / 2
                for (ix in 0..rs) {
                    val th = ix.toFloat() / rs * 2 * PIF
                    val n = floatArrayOf(sin(phi) * sin(th), cos(phi), sin(phi) * cos(th))
                    put(floatArrayOf(n[0] * r, n[1] * r + yOff, n[2] * r), n)
                }
            }
            grid(rs, rows)
        }
    }
}
