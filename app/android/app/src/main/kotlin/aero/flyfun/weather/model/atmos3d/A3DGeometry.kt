package aero.flyfun.weather.model.atmos3d

import kotlin.math.floor
import kotlin.math.hypot
import kotlin.math.sin
import kotlin.math.sqrt

/* Geometry helpers shared by the 3D layers (#1088): the web's `layers/common.ts` without three.js. */

/** Growable float buffer (avoids boxing in the builders). */
class FloatBuf(capacity: Int = 1024) {
    var data = FloatArray(capacity)
        private set
    var size = 0
        private set

    fun add(v: Float) {
        if (size == data.size) data = data.copyOf(maxOf(16, data.size * 2))
        data[size++] = v
    }

    fun add(v: Double) = add(v.toFloat())

    fun add3(x: Double, y: Double, z: Double) { add(x); add(y); add(z) }

    fun add4(r: Float, g: Float, b: Float, a: Float) { add(r); add(g); add(b); add(a) }

    fun toArray(): FloatArray = data.copyOf(size)

    val isEmpty: Boolean get() = size == 0
}

class IntBuf(capacity: Int = 1024) {
    var data = IntArray(capacity)
        private set
    var size = 0
        private set

    fun add(v: Int) {
        if (size == data.size) data = data.copyOf(maxOf(16, data.size * 2))
        data[size++] = v
    }

    fun toArray(): IntArray = data.copyOf(size)
}

/** Deterministic jitter in [0, 1) (web `hash`). */
fun a3dHash(a: Double, b: Double): Double {
    val s = sin(a * 127.1 + b * 311.7) * 43758.5453
    return s - floor(s)
}

/** A lattice mesh: positions, optional rgb colours, triangle indices; quads with a NaN corner dropped. */
class LatticeMesh(val positions: FloatArray, val colors: FloatArray?, val indices: IntArray)

fun latticeMesh(
    g: A3DGrid,
    height: (i: Int, j: Int, lat: Double, lon: Double) -> Double,
    colour: ((i: Int, j: Int) -> RGB)?,
    stride: Int = 1,
): LatticeMesh {
    val ni = (g.nlat - 1) / stride + 1
    val nj = (g.nlon - 1) / stride + 1
    val pos = FloatArray(ni * nj * 3)
    val col = if (colour != null) FloatArray(ni * nj * 3) else null
    val ok = BooleanArray(ni * nj)
    for (a in 0 until ni) {
        for (b in 0 until nj) {
            val i = a * stride
            val j = b * stride
            val lat = g.lat0 + i * g.dlat
            val lon = g.lon0 + j * g.dlon
            val h = height(i, j, lat, lon)
            val k = a * nj + b
            ok[k] = !h.isNaN()
            pos[k * 3] = A3DProjection.px(lon).toFloat()
            pos[k * 3 + 1] = if (h.isNaN()) 0f else h.toFloat()
            pos[k * 3 + 2] = A3DProjection.pz(lat).toFloat()
            if (col != null && colour != null) colour(i, j).copyInto(col, k * 3)
        }
    }
    val idx = IntBuf(ni * nj * 6)
    for (a in 0 until ni - 1) {
        for (b in 0 until nj - 1) {
            val k = a * nj + b
            if (ok[k] && ok[k + 1] && ok[k + nj] && ok[k + nj + 1]) {
                idx.add(k); idx.add(k + nj); idx.add(k + 1)
                idx.add(k + 1); idx.add(k + nj); idx.add(k + nj + 1)
            }
        }
    }
    return LatticeMesh(pos, col, idx.toArray())
}

/** Per-vertex normals of an indexed mesh (area-weighted, as three.js `computeVertexNormals`). */
fun vertexNormals(pos: FloatArray, idx: IntArray): FloatArray {
    val n = FloatArray(pos.size)
    var t = 0
    while (t + 2 < idx.size) {
        val a = idx[t] * 3
        val b = idx[t + 1] * 3
        val c = idx[t + 2] * 3
        // three.js: (c - b) x (a - b), unnormalised, so larger faces weigh more.
        val cbx = pos[c] - pos[b]; val cby = pos[c + 1] - pos[b + 1]; val cbz = pos[c + 2] - pos[b + 2]
        val abx = pos[a] - pos[b]; val aby = pos[a + 1] - pos[b + 1]; val abz = pos[a + 2] - pos[b + 2]
        val nx = cby * abz - cbz * aby
        val ny = cbz * abx - cbx * abz
        val nz = cbx * aby - cby * abx
        for (v in intArrayOf(a, b, c)) { n[v] += nx; n[v + 1] += ny; n[v + 2] += nz }
        t += 3
    }
    var k = 0
    while (k < n.size) {
        val l = sqrt(n[k] * n[k] + n[k + 1] * n[k + 1] + n[k + 2] * n[k + 2])
        if (l > 0) { n[k] /= l; n[k + 1] /= l; n[k + 2] /= l }
        k += 3
    }
    return n
}

/** Shade a lattice's rgb colours by slope (web `hillshade`): level ground keeps its colour. */
fun hillshade(m: LatticeMesh) {
    val col = m.colors ?: return
    val n = vertexNormals(m.positions, m.indices)
    for (k in 0 until col.size / 3) {
        val f = A3DPaper.shadeFactor(n[k * 3].toDouble(), n[k * 3 + 1].toDouble(), n[k * 3 + 2].toDouble()).toFloat()
        col[k * 3] *= f; col[k * 3 + 1] *= f; col[k * 3 + 2] *= f
    }
}

/** rgb colours -> rgba with a constant alpha. */
fun rgba(rgb: FloatArray, alpha: Float): FloatArray {
    val n = rgb.size / 3
    return FloatArray(n * 4).also { out ->
        for (k in 0 until n) {
            out[k * 4] = rgb[k * 3]; out[k * 4 + 1] = rgb[k * 3 + 1]; out[k * 4 + 2] = rgb[k * 3 + 2]; out[k * 4 + 3] = alpha
        }
    }
}

/** One colour for every vertex. */
fun solidColours(vertexCount: Int, c: RGB, alpha: Float): FloatArray = FloatArray(vertexCount * 4).also { out ->
    for (k in 0 until vertexCount) { out[k * 4] = c[0]; out[k * 4 + 1] = c[1]; out[k * 4 + 2] = c[2]; out[k * 4 + 3] = alpha }
}

/**
 * Flat strips of real width for polylines ([lon, lat] runs): lines are 1 px, so borders and
 * coasts need geometry to show (web `strips`).
 */
fun strips(lines: List<DoubleArray>, width: Double, lift: Double, ground: (Double, Double) -> Double): FloatArray {
    val pos = FloatBuf(4096)
    val p = A3DProjection
    for (ln in lines) {
        var k = 0
        while (k + 3 < ln.size) {
            val alo = ln[k]; val ala = ln[k + 1]; val blo = ln[k + 2]; val bla = ln[k + 3]
            val ax = p.px(alo); val az = p.pz(ala); val bx = p.px(blo); val bz = p.pz(bla)
            val ay = ground(ala, alo) + lift; val by = ground(bla, blo) + lift
            val l = hypot(bx - ax, bz - az).takeIf { it > 0 } ?: 1.0
            val nx = (-(bz - az) / l) * width / 2
            val nz = ((bx - ax) / l) * width / 2
            pos.add3(ax + nx, ay, az + nz); pos.add3(ax - nx, ay, az - nz); pos.add3(bx + nx, by, bz + nz)
            pos.add3(ax - nx, ay, az - nz); pos.add3(bx - nx, by, bz - nz); pos.add3(bx + nx, by, bz + nz)
            k += 2
        }
    }
    return pos.toArray()
}

/** Edges of a lattice's triangles as line indices (a sheet's wireframe). */
fun wireframe(idx: IntArray): IntArray {
    val seen = HashSet<Long>()
    val out = IntBuf(idx.size * 2)
    var t = 0
    while (t + 2 < idx.size) {
        for (e in 0 until 3) {
            val a = idx[t + e]
            val b = idx[t + (e + 1) % 3]
            val key = if (a < b) (a.toLong() shl 32) or b.toLong() else (b.toLong() shl 32) or a.toLong()
            if (seen.add(key)) { out.add(a); out.add(b) }
        }
        t += 3
    }
    return out.toArray()
}

/**
 * A tube along a polyline (radius [r], [sides] around), outward-facing counter-clockwise
 * triangles. The web curve (Catmull-Rom with tension 0) is the polyline itself.
 */
fun tube(points: List<DoubleArray>, r: Double, sides: Int): Pair<FloatArray, IntArray> {
    val pos = FloatBuf(points.size * sides * 3)
    val idx = IntBuf(points.size * sides * 6)
    val n = points.size
    for (k in 0 until n) {
        val a = points[maxOf(0, k - 1)]
        val b = points[minOf(n - 1, k + 1)]
        var tx = b[0] - a[0]; var ty = b[1] - a[1]; var tz = b[2] - a[2]
        val tl = sqrt(tx * tx + ty * ty + tz * tz).takeIf { it > 0 } ?: 1.0
        tx /= tl; ty /= tl; tz /= tl
        // Side vector: tangent x up (fronts run near level); fall back to x for a vertical tangent.
        var sx = -tz; var sy = 0.0; var sz = tx
        var sl = sqrt(sx * sx + sz * sz)
        if (sl < 1e-6) { sx = 1.0; sy = 0.0; sz = 0.0; sl = 1.0 }
        sx /= sl; sy /= sl; sz /= sl
        // Up-ish vector: side x tangent.
        val ux = sy * tz - sz * ty
        val uy = sz * tx - sx * tz
        val uz = sx * ty - sy * tx
        val c = points[k]
        for (s in 0 until sides) {
            val ang = 2 * Math.PI * s / sides
            val ca = kotlin.math.cos(ang); val sa = kotlin.math.sin(ang)
            pos.add3(c[0] + (sx * ca + ux * sa) * r, c[1] + (sy * ca + uy * sa) * r, c[2] + (sz * ca + uz * sa) * r)
        }
    }
    for (k in 0 until n - 1) {
        for (s in 0 until sides) {
            val a = k * sides + s
            val b = k * sides + (s + 1) % sides
            val c = (k + 1) * sides + s
            val d = (k + 1) * sides + (s + 1) % sides
            idx.add(a); idx.add(c); idx.add(b)
            idx.add(b); idx.add(c); idx.add(d)
        }
    }
    return pos.toArray() to idx.toArray()
}
