package aero.flyfun.weather.model.atmos3d

import kotlin.math.PI
import kotlin.math.asin
import kotlin.math.cos
import kotlin.math.floor
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin
import kotlin.math.sqrt
import kotlin.math.tan

/*
 * Decoded step -> the fields the scene reads, plus the pure geometry helpers (sampling, contours,
 * projection, camera presets). Port of the web's `step-data.ts` (#1088): same projection, same
 * numbers, so the three clients put every mark at the same place.
 */

// --- Projection --------------------------------------------------------------
// Equirectangular about 47°N, 1 scene unit = 20 km horizontally; heights are metres x vertical
// factor. x east, z south (north is -z), y up.

object A3DProjection {
    const val KM_PER_UNIT = 20.0
    const val KM_PER_DEG = 111.2
    val COS47 = cos(47 * PI / 180)
    const val LON0 = 11.0
    const val LAT0 = 47.0

    fun px(lon: Double): Double = (lon - LON0) * COS47 * KM_PER_DEG / KM_PER_UNIT
    fun pz(lat: Double): Double = -(lat - LAT0) * KM_PER_DEG / KM_PER_UNIT
    fun lonOf(x: Double): Double = x * KM_PER_UNIT / (COS47 * KM_PER_DEG) + LON0
    fun latOf(z: Double): Double = -z * KM_PER_UNIT / KM_PER_DEG + LAT0

    /** Scene units per metre of height at vertical factor [vex]. */
    fun unitsPerMetre(vex: Double): Double = vex / 1000.0 / KM_PER_UNIT
}

/** Great-circle distance, km. */
fun distanceKm(lat1: Double, lon1: Double, lat2: Double, lon2: Double): Double {
    val r = PI / 180
    val s1 = sin((lat2 - lat1) * r / 2)
    val s2 = sin((lon2 - lon1) * r / 2)
    val a = s1 * s1 + cos(lat1 * r) * cos(lat2 * r) * s2 * s2
    return 2 * 6371 * asin(min(1.0, sqrt(a)))
}

data class A3DGrid(
    val lat0: Double,
    val lon0: Double,
    val dlat: Double,
    val dlon: Double,
    val nlat: Int,
    val nlon: Int,
) {
    val latMax: Double get() = lat0 + (nlat - 1) * dlat
    val lonMax: Double get() = lon0 + (nlon - 1) * dlon

    companion object {
        fun of(l: A3DLattice) = A3DGrid(l.lat0, l.lon0, l.dlat, l.dlon, l.nLat, l.nLon)
    }
}

class A3DStepData(step: A3DStep) {
    val header: A3DHeader = step.header
    val grid: A3DGrid = A3DGrid.of(header.europe)
    val wideGrid: A3DGrid = A3DGrid.of(header.wide)
    val msl: FloatArray
    val wide: FloatArray?
    val zs: FloatArray?
    val deg0: FloatArray?
    val degm10: FloatArray?
    val tp: FloatArray?
    val ptype: FloatArray?

    /** Only levels with both height and cover are drawn as cloud. */
    val levels: List<Int>
    val gh: List<FloatArray>
    val cc: List<FloatArray>
    val phase: List<FloatArray?>
    /** Cloud shade 0 (lit) – 1 (darkest) per drawn level (#1100), null for steps built before it. */
    val shade: List<FloatArray?>
    /** Every level drawn as cloud puffs (#1162): `levels` plus the header's `cloud_levels`, bottom
     *  up (pressure descending), with their fields. Only the clouds read them; every other layer
     *  keeps `levels`. */
    val cloudLevels: List<Int>
    val cloudGh: List<FloatArray>
    val cloudCc: List<FloatArray>
    val cloudPhase: List<FloatArray?>
    val cloudShade: List<FloatArray?>
    val u = LinkedHashMap<Int, FloatArray>()
    val v = LinkedHashMap<Int, FloatArray>()

    init {
        val a = step.arrays
        msl = a["msl"] ?: throw A3DFormatException("3D step has no msl")
        wide = a["wide_msl"]
        zs = a["zs"]
        deg0 = a["deg0l"]
        degm10 = a["degm10l"]
        tp = a["tp"]
        ptype = a["ptype"]
        levels = header.levels.filter { a.containsKey("gh_$it") && a.containsKey("cc_$it") }
        gh = levels.map { a.getValue("gh_$it") }
        cc = levels.map { a.getValue("cc_$it") }
        phase = levels.map { a["phase_$it"] }
        shade = levels.map { a["shade_$it"] }
        val extra = header.cloudLevels.filter { it !in levels && a.containsKey("gh_$it") && a.containsKey("cc_$it") }
        cloudLevels = (levels + extra).sortedDescending()
        cloudGh = cloudLevels.map { a.getValue("gh_$it") }
        cloudCc = cloudLevels.map { a.getValue("cc_$it") }
        cloudPhase = cloudLevels.map { a["phase_$it"] }
        cloudShade = cloudLevels.map { a["shade_$it"] }
        for (l in header.windLevels) {
            val uu = a["u_$l"]
            val vv = a["v_$l"]
            if (uu != null && vv != null) {
                u[l] = uu
                v[l] = vv
            }
        }
        // Every field is indexed by its lattice: a header whose arrays don't match its frame would
        // read out of bounds while drawing, so it is malformed here (iOS parity).
        val n = grid.nlat * grid.nlon
        if (grid.nlat < 2 || grid.nlon < 2) throw A3DFormatException("3D step: Europe lattice too small")
        val onGrid = listOf(msl, zs, deg0, degm10, tp, ptype) + cloudGh + cloudCc + cloudPhase + cloudShade + u.values + v.values
        if (onGrid.any { it != null && it.size != n }) throw A3DFormatException("3D step: an array does not match the Europe lattice")
        val w = wide
        if (w != null && (w.size != wideGrid.nlat * wideGrid.nlon || wideGrid.nlat < 2 || wideGrid.nlon < 2)) {
            throw A3DFormatException("3D step: wide_msl does not match the wide frame")
        }
    }

    fun levelIndex(level: Int): Int = levels.indexOf(level)

    /** msl (hPa) at a point: Europe lattice, else the wide frame, else NaN. */
    fun mslAt(lat: Double, lon: Double): Double {
        val p = bilinear(msl, grid, lat, lon)
        if (!p.isNaN() || wide == null) return p
        return bilinear(wide, wideGrid, lat, lon)
    }

    fun frontLines(level: Int): List<A3DFrontLine> = header.fronts?.levels?.get(level.toString()).orEmpty()
}

/** Bilinear sample of a row-major lattice field (row 0 = southernmost). NaN outside. */
fun bilinear(arr: FloatArray, g: A3DGrid, lat: Double, lon: Double): Double {
    val fi = (lat - g.lat0) / g.dlat
    val fj = (lon - g.lon0) / g.dlon
    if (g.nlat < 2 || g.nlon < 2 || arr.size < g.nlat * g.nlon) return Double.NaN
    if (!(fi >= 0 && fj >= 0 && fi <= g.nlat - 1 && fj <= g.nlon - 1)) return Double.NaN
    val i0 = min(floor(fi).toInt(), g.nlat - 2)
    val j0 = min(floor(fj).toInt(), g.nlon - 2)
    val ti = fi - i0
    val tj = fj - j0
    val w = g.nlon
    val a = arr[i0 * w + j0]
    val b = arr[i0 * w + j0 + 1]
    val c = arr[(i0 + 1) * w + j0]
    val d = arr[(i0 + 1) * w + j0 + 1]
    return (a * (1 - tj) + b * tj) * (1 - ti) + (c * (1 - tj) + d * tj) * ti
}

/**
 * Marching squares: flat [lat, lon, lat, lon, ...] segment list, all levels together. Cells with
 * a NaN corner, or for which [skip] is true, draw nothing.
 */
fun contourSegments(
    f: FloatArray,
    g: A3DGrid,
    levels: List<Double>,
    skip: ((Int, Int) -> Boolean)? = null,
): DoubleArray {
    val out = ArrayList<Double>()
    val w = g.nlon
    val v = DoubleArray(4)
    val ci = intArrayOf(0, 0, 1, 1)
    val cj = intArrayOf(0, 1, 1, 0)
    val pts = DoubleArray(8)
    for (i in 0 until g.nlat - 1) {
        for (j in 0 until w - 1) {
            if (skip != null && skip(i, j)) continue
            v[0] = f[i * w + j].toDouble()
            v[1] = f[i * w + j + 1].toDouble()
            v[2] = f[(i + 1) * w + j + 1].toDouble()
            v[3] = f[(i + 1) * w + j].toDouble()
            if (v[0].isNaN() || v[1].isNaN() || v[2].isNaN() || v[3].isNaN()) continue
            val lo = min(min(v[0], v[1]), min(v[2], v[3]))
            val hi = max(max(v[0], v[1]), max(v[2], v[3]))
            for (lv in levels) {
                if (lv < lo || lv > hi) continue
                var np = 0
                for (e in 0 until 4) {
                    val a = v[e]
                    val b = v[(e + 1) % 4]
                    if ((a < lv) != (b < lv)) {
                        val t = (lv - a) / (b - a)
                        val ia = ci[e]
                        val ja = cj[e]
                        val ib = ci[(e + 1) % 4]
                        val jb = cj[(e + 1) % 4]
                        if (np + 2 <= pts.size) {
                            pts[np++] = g.lat0 + (i + ia + (ib - ia) * t) * g.dlat
                            pts[np++] = g.lon0 + (j + ja + (jb - ja) * t) * g.dlon
                        }
                    }
                }
                var q = 0
                while (q + 3 < np) {
                    out.add(pts[q]); out.add(pts[q + 1]); out.add(pts[q + 2]); out.add(pts[q + 3])
                    q += 4
                }
            }
        }
    }
    return out.toDoubleArray()
}

/** True when lattice cell (i, j)..(i+1, j+1) of [outer] lies inside [inner]. */
fun cellInside(outer: A3DGrid, inner: A3DGrid, i: Int, j: Int): Boolean {
    val la0 = outer.lat0 + i * outer.dlat
    val lo0 = outer.lon0 + j * outer.dlon
    val la1 = la0 + outer.dlat
    val lo1 = lo0 + outer.dlon
    val eps = 1e-6
    return la0 >= inner.lat0 - eps && la1 <= inner.latMax + eps &&
        lo0 >= inner.lon0 - eps && lo1 <= inner.lonMax + eps
}

// --- Camera ----------------------------------------------------------------------

/** Orbit camera: target (tx, ty, tz), distance r, azimuth th, polar angle ph (radians). */
data class A3DOrbit(
    val tx: Double,
    val ty: Double,
    val tz: Double,
    val r: Double,
    val th: Double,
    val ph: Double,
) {
    /** Camera position (it looks at the target). */
    fun position(): DoubleArray = doubleArrayOf(
        tx + r * sin(ph) * sin(th),
        ty + r * cos(ph),
        tz + r * sin(ph) * cos(th),
    )

    companion object {
        val OVERVIEW = A3DOrbit(tx = 2.0, ty = 0.0, tz = -14.0, r = 250.0, th = -0.3, ph = 0.9)

        /** Vertical field of view of the scene camera, degrees. */
        const val FOV_DEG = 42.0
        const val R_MIN = 20.0
        const val R_MAX = 600.0
        const val PH_MIN = 0.12
        const val PH_MAX = 1.5
    }
}

/** Visible width (km) at the orbit target, for a camera at distance [r]. */
fun viewWidthKm(r: Double, aspect: Double, fovDeg: Double = A3DOrbit.FOV_DEG): Double =
    2 * r * tan(fovDeg * PI / 360) * aspect * A3DProjection.KM_PER_UNIT

enum class A3DPreset(val label: String) {
    OVERVIEW("Overview"),
    LOWEST_LOW("Lowest low"),
    LONGEST_FRONT("Longest front near the view centre"),
    ROUTE_SIDE("Route: side"),
    ROUTE_ABOVE("Route: above"),
}

/** The deepest low, closed or on the frame edge ("centre outside"). */
fun lowestLow(centres: List<A3DCentre>): A3DCentre? =
    centres.filter { it.kind == "L" }.minByOrNull { it.mslHpa }

data class A3DFrontPick(val line: A3DFrontLine, val lat: Double, val lon: Double)

/**
 * The longest front within [radiusKm] of (lat, lon), else the longest overall; null when the
 * step has none. Returns the line and its middle point.
 */
fun longestFrontNear(lines: List<A3DFrontLine>, lat: Double, lon: Double, radiusKm: Double = 1200.0): A3DFrontPick? {
    var near: A3DFrontPick? = null
    var any: A3DFrontPick? = null
    for (line in lines) {
        if (line.points.size < 2) continue
        val mid = line.points[line.points.size shr 1]
        val cand = A3DFrontPick(line, mid.lat, mid.lon)
        if (any == null || line.lengthKm > any.line.lengthKm) any = cand
        val close = line.points.any { distanceKm(lat, lon, it.lat, it.lon) <= radiusKm }
        if (close && (near == null || line.lengthKm > near.line.lengthKm)) near = cand
    }
    return near ?: any
}

/**
 * Presets for a step: Overview always; the others when they exist (web `presets()`). The route
 * cameras (#1089) when the scene draws a flight, framed for the view's [aspect].
 */
fun presetsFor(
    s: A3DStepData?,
    current: A3DOrbit,
    routeFrame: A3DRouteFrame? = null,
    aspect: Double = 1.6,
): Map<A3DPreset, A3DOrbit> {
    val out = linkedMapOf(A3DPreset.OVERVIEW to A3DOrbit.OVERVIEW)
    if (s == null) return out
    val p = A3DProjection
    lowestLow(s.header.centres)?.let {
        out[A3DPreset.LOWEST_LOW] = A3DOrbit(p.px(it.lon), 4.0, p.pz(it.lat), 90.0, 0.35, 1.0)
    }
    val level = s.header.frontLevels.firstOrNull() ?: 925
    longestFrontNear(s.frontLines(level), p.latOf(current.tz), p.lonOf(current.tx))?.let {
        out[A3DPreset.LONGEST_FRONT] = A3DOrbit(p.px(it.lon), 6.0, p.pz(it.lat), 85.0, -0.55, 1.12)
    }
    if (routeFrame != null) {
        val o = routeFrame.orbits(aspect)
        out[A3DPreset.ROUTE_SIDE] = o.side
        out[A3DPreset.ROUTE_ABOVE] = o.above
    }
    return out
}
