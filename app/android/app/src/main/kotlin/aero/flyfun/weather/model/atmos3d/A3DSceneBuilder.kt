package aero.flyfun.weather.model.atmos3d

import aero.flyfun.weather.model.IsoTime
import kotlin.math.PI
import kotlin.math.ceil
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.math.sqrt

/*
 * Step -> draw batches for the 3D Synoptic view (#1088): the web's `layers/` rules and numbers
 * (paper, isobars, H/L, fronts, clouds, cells, convection, sheets, precipitation, airports), as
 * engine-neutral batches. Nothing meteorological is derived here: every mark is the server's.
 */

object A3DStyle {
    /** Puff grey for shade 0 (lit) and 1 (deep cloud above), one range for every model (web
     *  `SHADE_GREY_LIT` / `SHADE_GREY_DARK`, #1100). */
    const val SHADE_GREY_LIT = 0.97f
    const val SHADE_GREY_DARK = 0.35f

    /** The grey of one puff (web `puffGrey`): from the level's server shade where the step has it,
     *  else the height rule of steps built before #1100. */
    fun puffGrey(shade: FloatArray?, q: Int, h: Double): Float {
        val v = shade?.get(q)
        if (v != null && !v.isNaN()) {
            return SHADE_GREY_LIT - (SHADE_GREY_LIT - SHADE_GREY_DARK) * v.coerceIn(0f, 1f)
        }
        return (0.76 + 0.24 * min(1.0, h / 9000)).toFloat()
    }

    /** Pressure dip, scene units per hPa (web `RELIEF_UNITS_PER_HPA`). */
    const val RELIEF_UNITS_PER_HPA = 0.7
    const val ISOBAR_STEP_HPA = 4

    val KIND_COLOUR = mapOf("cold" to 0x4d8bff, "warm" to 0xe0262e)
    const val FRONT_HALO = 0xf4f6f7
    const val OTHER_FRONT = 0x9b4dca
    val FRONT_FALLBACK_M = mapOf(925 to 760.0, 850 to 1460.0, 700 to 3000.0)

    const val MAX_PUFFS = 40_000
    const val PRECIP_MIN_MM_H = 0.5

    /** Falling precipitation (#1099, web `layers/precip.ts`): drops per lattice cell by rate band
     *  (mm/h): light below 2.5, moderate 2.5-7.6, heavy above 7.6 (4x light). */
    val PRECIP_BANDS = listOf(PRECIP_MIN_MM_H to 3, 2.5 to 6, 7.6 to 12)

    /** Whole-scene cap; above it every n-th drop is kept, evenly (like the puffs). */
    const val MAX_DROPS = 30_000

    /** Per type: fall speed and streak length in metres of the drawn height, and whether it sways. */
    data class Fall(val speedM: Double, val tailM: Double, val sway: Boolean)

    /** Snow at 1/5 of rain. */
    val PRECIP_FALL = mapOf(
        1 to Fall(1500.0, 400.0, false), // rain
        3 to Fall(1500.0, 400.0, false), // freezing rain
        5 to Fall(300.0, 120.0, true), // snow
        6 to Fall(300.0, 150.0, true), // wet snow
        7 to Fall(800.0, 250.0, true), // rain/snow mix
        8 to Fall(1800.0, 150.0, false), // ice pellets
        12 to Fall(600.0, 150.0, false), // freezing drizzle
    )

    /** Sideways sway of the snow types, scene units. */
    const val PRECIP_SWAY_UNITS = 0.15f

    /** Shortest column a drop falls through, metres. */
    const val PRECIP_MIN_SPAN_M = 300.0
    const val PRECIP_OPACITY = 0.75f

    /** The shader's time wraps here, seconds (float precision; one jump an hour). */
    const val PRECIP_TIME_WRAP_S = 3600.0

    fun dropsPerCell(rate: Float): Int {
        var n = 0
        for ((minMmH, drops) in PRECIP_BANDS) if (rate >= minMmH) n = drops
        return n
    }

    /** Cloud cover in aviation bands: puff size (x base) and opacity (web `COVER_BANDS`). */
    data class CoverBand(val name: String, val minPct: Int, val size: Float, val alpha: Float)

    val COVER_BANDS = listOf(
        CoverBand("FEW", 0, 0.7f, 0.25f),
        CoverBand("SCT", 38, 0.85f, 0.4f),
        CoverBand("BKN", 63, 1.25f, 0.6f),
        CoverBand("OVC", 88, 1.8f, 0.85f),
    )

    fun coverBand(pct: Double): CoverBand {
        var b = COVER_BANDS[0]
        for (x in COVER_BANDS) if (pct >= x.minPct) b = x
        return b
    }

    /** WMO 4.201 precipitation type -> name, sRGB colour (web `PTYPE`). */
    val PTYPE = mapOf(
        1 to ("rain" to 0x4f8fe6),
        3 to ("freezing rain" to 0xff3b8a),
        5 to ("snow" to 0xffffff),
        6 to ("wet snow" to 0xb6d6f2),
        7 to ("rain/snow mix" to 0x9cc3e6),
        8 to ("ice pellets" to 0xc58cff),
        12 to ("freezing drizzle" to 0xff3b8a),
    )

    /** Flight-category colours of the web map (`flightCategoryColor`). */
    val FLIGHT_CATEGORY = mapOf("VFR" to 0x2d8a4e, "MVFR" to 0x2563eb, "IFR" to 0xc0392b, "LIFR" to 0x8e24aa)
    const val FLIGHT_CATEGORY_UNKNOWN = 0x94a3b8

    const val FREEZING_HEX = 0x4fb3e8
    const val M10_HEX = 0x9a7cf0

    /** CB greys (base, mid, top, anvil), darker for a stronger column (web `CB_SHADES`). */
    val CB_SHADES = mapOf(
        "weak" to intArrayOf(0x7b8288, 0xb0b5b9, 0xe4e6e8, 0xd8dbdd),
        "moderate" to intArrayOf(0x3b4148, 0x6f767d, 0xbcc2c6, 0xa9b0b5),
        "strong" to intArrayOf(0x1f2328, 0x474e56, 0x9ea5ab, 0x878f96),
    )
    val CB_UNKNOWN = intArrayOf(0x4a5057, 0x82898f, 0xc8cdd0, 0xb6bcc1)

    /** Wind ribbon colour per level, linear rgb (web `wind.ts` COLOURS). */
    val WIND_COLOURS = mapOf(
        925 to floatArrayOf(0.55f, 0.94f, 0.8f),
        850 to floatArrayOf(0.4f, 0.88f, 0.74f),
        700 to floatArrayOf(0.3f, 0.8f, 0.68f),
        500 to floatArrayOf(0.3f, 0.74f, 0.7f),
        300 to floatArrayOf(0.36f, 0.76f, 0.78f),
        250 to floatArrayOf(0.42f, 0.8f, 0.84f),
    )
}

/** Height functions of one build (web `BuildCtx`). */
class A3DHeights(private val s: A3DStepData, settings: A3DSettings) {
    private val dip = settings.on(A3DLayer.DIP)
    private val terrain = settings.on(A3DLayer.TERRAIN)

    /** Scene units per metre of height. */
    val vs: Double = A3DProjection.unitsPerMetre(settings.vex.toDouble())

    /** The "paper" height at a point: pressure dip only (no terrain). */
    fun sheet(lat: Double, lon: Double): Double {
        if (!dip) return 0.0
        val p = s.mslAt(lat, lon)
        return if (p.isNaN()) 0.0 else (p - 1013) * A3DStyle.RELIEF_UNITS_PER_HPA
    }

    /** Paper + model ground (when terrain is on). */
    fun ground(lat: Double, lon: Double): Double {
        val z = if (terrain && s.zs != null) bilinear(s.zs, s.grid, lat, lon) else 0.0
        return sheet(lat, lon) + (if (z.isNaN()) 0.0 else max(z, 0.0)) * vs
    }

    /** A height in metres MSL, on the dipped paper. */
    fun y(lat: Double, lon: Double, m: Double): Double = sheet(lat, lon) + m * vs
}

class A3DSceneBuilder(
    private val s: A3DStepData,
    private val settings: A3DSettings,
    private val basemap: A3DBasemap?,
    private val dots: List<A3DAirportDot>,
    /** The flight drawn in the scene (#1089), and the view's aspect its camera frames it for. */
    private val route: A3DRoute3D? = null,
    private val aspect: Double = 1.6,
) {
    private val h = A3DHeights(s, settings)
    private val batches = ArrayList<A3DBatch>()
    private val labels = ArrayList<A3DLabel>()
    private val p = A3DProjection
    private var puffs = 0
    private var drops = 0
    private var lightning: A3DLightning? = null
    private var airportPositions = FloatArray(0)

    fun build(): A3DBuiltScene {
        buildPaper()
        buildIsobars()
        buildCentres()
        buildFronts()
        buildClouds()
        buildConvection()
        buildSheet("freezing", s.deg0, A3DStyle.FREEZING_HEX)
        buildSheet("m10", s.degm10, A3DStyle.M10_HEX)
        buildPrecip()
        buildAirports()
        val routeFrame = buildRoute()
        return A3DBuiltScene(batches, labels, lightning, airportPositions, dots, puffs, { la, lo, m -> h.y(la, lo, m) }, routeFrame, drops)
    }

    // --- route (web layers/route.ts, #1089) ---------------------------------------------------

    /** The flight's batches; returns the route cameras' frame (null without a drawable route). */
    private fun buildRoute(): A3DRouteFrame? {
        val r = route ?: return null
        val frame = A3DRoute.frame(r, h) ?: return null
        val sceneT = IsoTime.parseEpochMs(s.header.valid)?.let { v -> A3DRoute.departureMs(r)?.let { (v - it).toDouble() / 1000 } }
        batches += A3DRoute.batches(r, h, sceneT, frame.orbits(aspect).side.r)
        return frame
    }

    // --- paper, isobars, centres (web layers/paper.ts) ------------------------------------

    private fun buildPaper() {
        val g = s.grid
        val w = g.nlon
        val land = basemap?.land
        val terrainOn = settings.on(A3DLayer.TERRAIN)
        val paper = latticeMesh(g, { _, _, la, lo -> h.ground(la, lo) - 0.02 }, { i, j ->
            val z = if (terrainOn && s.zs != null) max(0.0, s.zs[i * w + j].toDouble().let { if (it.isNaN()) 0.0 else it }) else 0.0
            if (land == null) A3DPaper.unknown
            else A3DPaper.groundColour(landAt(land, g.lat0 + i * g.dlat, g.lon0 + j * g.dlon), z)
        })
        hillshade(paper)
        batches += A3DBatch("base", A3DPrimitive.TRIANGLES, paper.positions, rgba(paper.colors!!, 1f), paper.indices, order = -2)
        val wide = s.wide
        if (wide != null) {
            val wg = s.wideGrid
            val wm = latticeMesh(wg, { i, j, la, lo ->
                if (wide[i * wg.nlon + j].isNaN()) Double.NaN else h.sheet(la, lo) - 0.03
            }, { i, j ->
                if (land == null) A3DPaper.unknown
                else A3DColour.mix(A3DPaper.wideSea, A3DPaper.wideLand, landAt(land, wg.lat0 + i * wg.dlat, wg.lon0 + j * wg.dlon))
            })
            hillshade(wm)
            batches += A3DBatch("base", A3DPrimitive.TRIANGLES, wm.positions, rgba(wm.colors!!, 1f), wm.indices, order = -3)
        }
        // Graticule every 5° on the wide frame.
        val wf = s.wideGrid
        val gr = FloatBuf()
        var lo = ceil(wf.lon0 / 5) * 5
        while (lo <= wf.lonMax) {
            var la = wf.lat0
            while (la < wf.latMax) {
                gr.add3(p.px(lo), h.sheet(la, lo) + 0.03, p.pz(la)); gr.add3(p.px(lo), h.sheet(la + 0.5, lo) + 0.03, p.pz(la + 0.5))
                la += 0.5
            }
            lo += 5
        }
        var la = ceil(wf.lat0 / 5) * 5
        while (la <= wf.latMax) {
            var lo2 = wf.lon0
            while (lo2 < wf.lonMax) {
                gr.add3(p.px(lo2), h.sheet(la, lo2) + 0.03, p.pz(la)); gr.add3(p.px(lo2 + 0.5), h.sheet(la, lo2 + 0.5) + 0.03, p.pz(la))
                lo2 += 0.5
            }
            la += 5
        }
        val grPos = gr.toArray()
        batches += A3DBatch(
            "base", A3DPrimitive.LINES, grPos,
            solidColours(grPos.size / 3, A3DColour.linear(A3DPaper.GRATICULE_HEX), A3DPaper.GRATICULE_OPACITY),
            transparent = true, order = 0,
        )
        if (basemap != null) {
            val coast = strips(basemap.coast, 0.16, 0.1) { a, b -> h.ground(a, b) }
            batches += A3DBatch(
                "base", A3DPrimitive.TRIANGLES, coast,
                solidColours(coast.size / 3, A3DColour.linear(A3DPaper.COAST_HEX), A3DPaper.COAST_OPACITY),
                transparent = true, order = 0,
            )
            val borders = strips(basemap.borders, 0.22, 0.13) { a, b -> h.ground(a, b) }
            batches += A3DBatch(
                "base", A3DPrimitive.TRIANGLES, borders,
                solidColours(borders.size / 3, A3DColour.linear(A3DPaper.BORDER_HEX), A3DPaper.BORDER_OPACITY),
                transparent = true, order = 0,
            )
        }
    }

    private fun buildIsobars() {
        val lv = (920..1068 step A3DStyle.ISOBAR_STEP_HPA).map { it.toDouble() }
        val segs = ArrayList<DoubleArray>()
        segs += contourSegments(s.msl, s.grid, lv)
        if (s.wide != null) segs += contourSegments(s.wide, s.wideGrid, lv) { i, j -> cellInside(s.wideGrid, s.grid, i, j) }
        val pos = FloatBuf()
        for (sg in segs) {
            var q = 0
            while (q + 1 < sg.size) {
                val la = sg[q]; val lo = sg[q + 1]
                pos.add3(p.px(lo), h.ground(la, lo) + 0.18, p.pz(la))
                q += 2
            }
        }
        val arr = pos.toArray()
        if (arr.isNotEmpty()) {
            batches += A3DBatch(
                "isobars", A3DPrimitive.LINES, arr, solidColours(arr.size / 3, A3DColour.linear(0xe3eaee), 0.6f),
                transparent = true,
            )
        }
    }

    private fun buildCentres() {
        for (c in s.header.centres) {
            val hpa = c.mslHpa.roundToInt()
            val colour = if (c.kind == "L") 0xff5a4f else 0x6f93ff
            val text = if (c.outside) "${c.kind} $hpa · centre outside frame" else "${c.kind} $hpa"
            val y = h.ground(c.lat, c.lon) + 5
            labels += A3DLabel("centres", text, colour, if (c.outside) 13f else 20f, p.px(c.lon).toFloat(), y.toFloat(), p.pz(c.lat).toFloat())
        }
    }

    // --- fronts (web layers/fronts.ts) -----------------------------------------------------

    private fun frontPoints(line: A3DFrontLine, level: Int): List<DoubleArray> = line.points.map {
        doubleArrayOf(p.px(it.lon), h.y(it.lat, it.lon, it.zM ?: A3DStyle.FRONT_FALLBACK_M[level] ?: 1500.0), p.pz(it.lat))
    }

    private fun buildFronts() {
        val levels = s.header.frontLevels.ifEmpty { listOf(925, 850, 700) }
        val pts = HashMap<Int, List<List<DoubleArray>>>()
        for (lvl in levels) {
            val lines = s.frontLines(lvl)
            pts[lvl] = lines.map { frontPoints(it, lvl) }
            val lowest = lvl == levels[0]
            lines.forEachIndexed { k, line ->
                val pl = pts.getValue(lvl)[k]
                if (pl.size < 2) return@forEachIndexed
                val r = if (lowest) 0.32 else 0.22
                // Outline: a wider tube showing only its inside faces, so it peeks out around the
                // coloured tube as a rim (the "inverted hull").
                val (hp, hi) = tube(pl, r + (if (lowest) 0.14 else 0.1), 6)
                batches += A3DBatch(
                    "fronts", A3DPrimitive.TRIANGLES, hp,
                    solidColours(hp.size / 3, A3DColour.linear(A3DStyle.FRONT_HALO), if (lowest) 0.9f else 0.7f), hi,
                    transparent = true, cull = A3DCull.FRONT, order = 6, frontLevel = lvl,
                )
                val (tp, ti) = tube(pl, r, 5)
                val colour = A3DStyle.KIND_COLOUR[line.kind] ?: A3DStyle.OTHER_FRONT
                batches += A3DBatch(
                    "fronts", A3DPrimitive.TRIANGLES, tp,
                    solidColours(tp.size / 3, A3DColour.linear(colour), if (lowest) 1f else 0.85f), ti,
                    transparent = true, cull = A3DCull.BACK, order = 7, frontLevel = lvl,
                )
            }
        }
        // Bands between linked levels.
        for (li in 0 until levels.size - 1) {
            val lo = levels[li]
            val hi = levels[li + 1]
            s.frontLines(lo).forEachIndexed { k, line ->
                val lower = pts.getValue(lo)[k]
                val pos = FloatBuf()
                val idx = IntBuf()
                val edge = FloatBuf()
                for (l in line.links) {
                    val upper = pts[hi]?.getOrNull(l.upperLine) ?: continue
                    val l0 = lower.getOrNull(l.segment) ?: continue
                    val l1 = lower.getOrNull(l.segment + 1) ?: continue
                    val ua = upper.getOrNull(l.a) ?: continue
                    val ub = upper.getOrNull(l.b) ?: continue
                    val n = pos.size / 3
                    for (v in listOf(l0, l1, ua, ub)) pos.add3(v[0], v[1], v[2])
                    idx.add(n); idx.add(n + 1); idx.add(n + 2); idx.add(n + 1); idx.add(n + 3); idx.add(n + 2)
                    edge.add3(ua[0], ua[1], ua[2]); edge.add3(ub[0], ub[1], ub[2])
                }
                if (pos.isEmpty) return@forEachIndexed
                val colour = A3DColour.linear(A3DStyle.KIND_COLOUR[line.kind] ?: A3DStyle.OTHER_FRONT)
                val bp = pos.toArray()
                batches += A3DBatch(
                    "fronts", A3DPrimitive.TRIANGLES, bp, solidColours(bp.size / 3, colour, 0.4f), idx.toArray(),
                    transparent = true, depthWrite = false, order = 5,
                )
                val ep = edge.toArray()
                // The band's upper rim, lighter (web: colour lerped 35 % to white).
                val rim = A3DColour.mix(colour, floatArrayOf(1f, 1f, 1f), 0.35)
                batches += A3DBatch(
                    "fronts", A3DPrimitive.LINES, ep, solidColours(ep.size / 3, rim, 0.9f),
                    transparent = true, depthWrite = false, order = 7,
                )
            }
        }
        buildSymbols(levels[0], pts[levels[0]].orEmpty())
    }

    /** Triangles (cold) and semicircles (warm) lying flat at the line's height, every ~90 km. */
    private fun buildSymbols(level: Int, lines: List<List<DoubleArray>>) {
        val byKind = mapOf("cold" to FloatBuf(), "warm" to FloatBuf())
        val spacing = 90.0
        val size = 0.9
        s.frontLines(level).forEachIndexed { k, line ->
            val pl = lines.getOrNull(k) ?: return@forEachIndexed
            val out = byKind[line.kind] ?: return@forEachIndexed
            var since = spacing / 2
            val sides = line.symbols.toMap()
            for (sg in 0 until pl.size - 1) {
                val a = pl[sg]
                val b = pl[sg + 1]
                since += hypot(b[0] - a[0], b[2] - a[2]) * A3DProjection.KM_PER_UNIT
                val side = sides[sg] ?: continue
                if (side == 0 || since < spacing) continue
                since = 0.0
                val dx = b[0] - a[0]
                val dz = b[2] - a[2]
                val l = hypot(dx, dz).takeIf { it > 0 } ?: 1.0
                val tx = dx / l; val tz = dz / l
                // In scene axes the left normal of (tx, tz) is (tz, -tx).
                val nx = tz * side; val nz = -tx * side
                val cx = (a[0] + b[0]) / 2; val cz = (a[2] + b[2]) / 2; val y = (a[1] + b[1]) / 2 + 0.05
                if (line.kind == "cold") {
                    out.add3(cx - tx * size * 0.6, y, cz - tz * size * 0.6)
                    out.add3(cx + tx * size * 0.6, y, cz + tz * size * 0.6)
                    out.add3(cx + nx * size, y, cz + nz * size)
                } else {
                    val n = 6
                    val r = size * 0.6
                    for (q in 0 until n) {
                        val a0 = PI * q / n
                        val a1 = PI * (q + 1) / n
                        out.add3(cx, y, cz)
                        out.add3(cx + (cos(a0) * tx + sin(a0) * nx) * r, y, cz + (cos(a0) * tz + sin(a0) * nz) * r)
                        out.add3(cx + (cos(a1) * tx + sin(a1) * nx) * r, y, cz + (cos(a1) * tz + sin(a1) * nz) * r)
                    }
                }
            }
        }
        for ((kind, buf) in byKind) {
            if (buf.isEmpty) continue
            val arr = buf.toArray()
            batches += A3DBatch(
                "fronts", A3DPrimitive.TRIANGLES, arr,
                solidColours(arr.size / 3, A3DColour.linear(A3DStyle.KIND_COLOUR.getValue(kind)), 1f),
                transparent = true, order = 7, frontLevel = level,
            )
        }
    }

    // --- clouds and cells (web layers/clouds.ts) -------------------------------------------

    private fun buildClouds() {
        val g = s.grid
        val w = g.nlon
        val nl = s.levels.size
        val cloudMin = settings.cloudMin.toFloat()
        var n = 0
        for (l in 0 until nl) for (c in s.cc[l]) if (c >= cloudMin) n++
        val keepEvery = max(1, ceil(n.toDouble() / A3DStyle.MAX_PUFFS).toInt())
        val pos = FloatBuf(min(n, A3DStyle.MAX_PUFFS) * 3 + 3)
        val col = FloatBuf(min(n, A3DStyle.MAX_PUFFS) * 4 + 4)
        val sizes = FloatBuf(min(n, A3DStyle.MAX_PUFFS) + 1)
        val cells = FloatBuf()
        val icingOn = settings.on(A3DLayer.ICING)
        var seen = 0
        for (l in 0 until nl) {
            val gh = s.gh[l]; val cc = s.cc[l]; val ph = s.phase[l]; val sh = s.shade[l]
            val below = if (l > 0) s.gh[l - 1] else null
            val above = if (l < nl - 1) s.gh[l + 1] else null
            for (i in 0 until g.nlat) {
                for (j in 0 until w) {
                    val q = i * w + j
                    val c = cc[q]
                    if (!(c >= cloudMin)) continue
                    if (seen++ % keepEvery != 0) continue
                    val hh = gh[q].toDouble()
                    if (hh.isNaN()) continue
                    val lowB = if (below != null) (hh + below[q]) / 2 else hh - ((above?.get(q)?.toDouble() ?: (hh + 600)) - hh) / 2
                    val upB = if (above != null) (hh + above[q]) / 2 else hh + (hh - (below?.get(q)?.toDouble() ?: (hh - 600))) / 2
                    val la = g.lat0 + i * g.dlat; val lo = g.lon0 + j * g.dlon
                    val jl = la + (a3dHash((i + l * 7).toDouble(), j.toDouble()) - 0.5) * g.dlat
                    val jo = lo + (a3dHash(j.toDouble(), (i + l * 3).toDouble()) - 0.5) * g.dlon
                    val jh = hh + (a3dHash(q.toDouble(), l.toDouble()) - 0.5) * (upB - lowB) * 0.6
                    pos.add3(p.px(jo), h.y(jl, jo, jh), p.pz(jl))
                    val grey = A3DStyle.puffGrey(sh, q, jh)
                    val band = A3DStyle.coverBand(c.toDouble())
                    val phv = ph?.get(q)
                    val ice = phv != null && !phv.isNaN() && (phv.toInt() and ICING_BIT) != 0
                    if (icingOn && ice) col.add4(0.5f, 0.78f, 0.98f, max(band.alpha, 0.45f))
                    else col.add4(grey, grey, grey * 1.01f, band.alpha)
                    sizes.add(CLOUD_PUFF_SIZE * band.size)
                    cells.add(la); cells.add(lo); cells.add(lowB); cells.add(upB); cells.add(c); cells.add(if (ice) 1f else 0f)
                }
            }
        }
        puffs = sizes.size
        if (puffs == 0) return
        batches += A3DBatch(
            "clouds", A3DPrimitive.POINTS, pos.toArray(), col.toArray(), pointSizes = sizes.toArray(),
            sprite = A3DSprite.SOFT, transparent = true, depthWrite = false, order = 0,
        )
        if (settings.on(A3DLayer.CELLS)) buildCells(cells.toArray())
    }

    /** Raw voxels: one translucent box per puff's cell and layer (web `buildCells`). */
    private fun buildCells(ci: FloatArray) {
        val g = s.grid
        val sx = g.dlon * A3DProjection.COS47 * A3DProjection.KM_PER_DEG / A3DProjection.KM_PER_UNIT * 0.96
        val sz = g.dlat * A3DProjection.KM_PER_DEG / A3DProjection.KM_PER_UNIT * 0.96
        val n = ci.size / 6
        val pos = FloatBuf(n * 24)
        val col = FloatBuf(n * 32)
        val idx = IntBuf(n * 36)
        val icingOn = settings.on(A3DLayer.ICING)
        for (q in 0 until n) {
            val la = ci[q * 6].toDouble(); val lo = ci[q * 6 + 1].toDouble()
            val y0 = h.y(la, lo, ci[q * 6 + 2].toDouble()); val y1 = max(y0 + 0.05, h.y(la, lo, ci[q * 6 + 3].toDouble()))
            val cc = ci[q * 6 + 4]; val icy = ci[q * 6 + 5] > 0
            val x = p.px(lo); val z = p.pz(la)
            val gg = 0.45f + 0.55f * (cc - 30) / 70
            val rgb = if (icingOn && icy) floatArrayOf(0.55f * gg, 0.8f * gg, 0.97f * gg) else floatArrayOf(gg, gg, gg)
            val base = pos.size / 3
            for (corner in 0 until 8) {
                val cx = if (corner and 1 != 0) x + sx / 2 else x - sx / 2
                val cy = if (corner and 2 != 0) y1 else y0
                val cz = if (corner and 4 != 0) z + sz / 2 else z - sz / 2
                pos.add3(cx, cy, cz)
                col.add4(rgb[0], rgb[1], rgb[2], 0.22f)
            }
            for (f in BOX_FACES) idx.add(base + f)
        }
        val arr = pos.toArray()
        batches += A3DBatch(
            "cells", A3DPrimitive.TRIANGLES, arr, col.toArray(), idx.toArray(),
            transparent = true, depthWrite = false, order = 0,
        )
    }

    // --- sheets, precipitation, airports (web layers/surfaces.ts) --------------------------

    private fun buildSheet(layer: String, f: FloatArray?, hex: Int) {
        if (f == null) return
        val w = s.grid.nlon
        val m = latticeMesh(s.grid, { i, j, la, lo ->
            val v = f[i * w + j].toDouble()
            if (v.isNaN()) Double.NaN else h.y(la, lo, v)
        }, null, 2)
        if (m.indices.isEmpty()) return
        val c = A3DColour.linear(hex)
        batches += A3DBatch(
            layer, A3DPrimitive.TRIANGLES, m.positions, solidColours(m.positions.size / 3, c, 0.2f), m.indices,
            transparent = true, depthWrite = false, order = 0,
        )
        batches += A3DBatch(
            layer, A3DPrimitive.LINES, m.positions, solidColours(m.positions.size / 3, c, 0.08f), wireframe(m.indices),
            transparent = true, order = 0,
        )
    }

    /** Falling drops (#1099): one line per drop, from the lowest cloud level (>= 30 %) to the
     *  ground. Positions hold (x, ground, z); `fall` holds (span, seed, speed, tail) per vertex and
     *  the renderer's shader moves the drop with time (web `precipDrops`). */
    private fun buildPrecip() {
        val tp = s.tp ?: return
        val g = s.grid
        val w = g.nlon
        var n = 0
        for (r in tp) n += A3DStyle.dropsPerCell(r)
        val keepEvery = max(1, (n + A3DStyle.MAX_DROPS - 1) / A3DStyle.MAX_DROPS)
        var seen = 0
        val sets = mapOf(false to Triple(FloatBuf(), FloatBuf(), FloatBuf()), true to Triple(FloatBuf(), FloatBuf(), FloatBuf()))
        val vs = h.vs
        for (i in 0 until g.nlat) {
            for (j in 0 until w) {
                val k = i * w + j
                val nd = A3DStyle.dropsPerCell(tp[k])
                if (nd == 0) continue
                val la = g.lat0 + i * g.dlat; val lo = g.lon0 + j * g.dlon
                var top = Double.NaN
                for (l in s.levels.indices) if (s.cc[l][k] >= 30) { top = s.gh[l][k].toDouble(); break }
                if (top.isNaN()) top = 1500.0
                var code = s.ptype?.get(k)?.let { if (it.isNaN()) 1 else it.roundToInt() } ?: 1
                if (A3DStyle.PTYPE[code] == null) code = 1
                val f = A3DStyle.PRECIP_FALL.getValue(code)
                val c = A3DColour.linear(A3DStyle.PTYPE.getValue(code).second)
                val (pos, fall, col) = sets.getValue(f.sway)
                for (q in 0 until nd) {
                    if (seen++ % keepEvery != 0) continue
                    val jl = la + (a3dHash(k.toDouble(), q.toDouble()) - 0.5) * g.dlat
                    val jo = lo + (a3dHash(q.toDouble(), k.toDouble()) - 0.5) * g.dlon
                    val x = p.px(jo); val z = p.pz(jl)
                    val g0 = h.ground(jl, jo)
                    val span = max(h.y(jl, jo, top) - g0, A3DStyle.PRECIP_MIN_SPAN_M * vs)
                    val seed = a3dHash(q + 0.5, k + 0.5)
                    val speed = f.speedM * vs
                    val tail = min(f.tailM * vs, span / 2)
                    pos.add3(x, g0, z); pos.add3(x, g0, z)
                    fall.add4(span.toFloat(), seed.toFloat(), speed.toFloat(), 0f)
                    fall.add4(span.toFloat(), seed.toFloat(), speed.toFloat(), tail.toFloat())
                    col.add4(c[0], c[1], c[2], A3DStyle.PRECIP_OPACITY); col.add4(c[0], c[1], c[2], A3DStyle.PRECIP_OPACITY)
                    drops++
                }
            }
        }
        for (sway in listOf(false, true)) {
            val (pos, fall, col) = sets.getValue(sway)
            if (pos.isEmpty) continue
            batches += A3DBatch(
                "precip", A3DPrimitive.LINES, pos.toArray(), col.toArray(), transparent = true, order = 0,
                fall = fall.toArray(), fallSway = if (sway) A3DStyle.PRECIP_SWAY_UNITS else 0f,
            )
        }
    }

    private fun buildAirports() {
        if (dots.isEmpty()) return
        val pos = FloatBuf(dots.size * 3)
        val col = FloatBuf(dots.size * 4)
        for (a in dots) {
            pos.add3(p.px(a.lon), h.ground(a.lat, a.lon) + 0.45, p.pz(a.lat))
            val c = A3DColour.linear(A3DStyle.FLIGHT_CATEGORY[a.category] ?: A3DStyle.FLIGHT_CATEGORY_UNKNOWN)
            col.add4(c[0], c[1], c[2], 1f)
        }
        airportPositions = pos.toArray()
        // A pale disc under each dot: a light ring that keeps VFR green readable on land.
        batches += A3DBatch(
            "airports", A3DPrimitive.POINTS, airportPositions,
            solidColours(dots.size, A3DColour.linear(0xf4f6f7), 0.85f), pointSizes = FloatArray(dots.size) { 2.9f },
            sprite = A3DSprite.SOFT, transparent = true, depthWrite = false, order = 4,
        )
        batches += A3DBatch(
            "airports", A3DPrimitive.POINTS, airportPositions, col.toArray(), pointSizes = FloatArray(dots.size) { 2.3f },
            sprite = A3DSprite.DISC, transparent = true, alphaTest = 0.35f, order = 5,
        )
    }

    // --- convection (web layers/convection.ts) ---------------------------------------------

    private fun buildConvection() {
        val towers = s.header.towers.sortedByDescending { it.topM }
        if (towers.isEmpty()) return
        val u3 = s.u[300]
        val v3 = s.v[300]
        val shared = CbMesh()
        val fuzz = FloatBuf()
        val fuzzCol = FloatBuf()
        val shadow = FloatBuf()
        val flashes = ArrayList<A3DLightning.Flash>()
        var nLabels = 0
        for (t in towers) {
            val r = min(7.0, max(1.1, sqrt(t.areaKm2 / PI) / A3DProjection.KM_PER_UNIT * 0.6))
            val base = t.baseM ?: 0.0
            val top = t.topM
            val x = p.px(t.lon); val z = p.pz(t.lat)
            val ua = u3?.let { bilinear(it, s.grid, t.lat, t.lon) } ?: 0.0
            val va = v3?.let { bilinear(it, s.grid, t.lat, t.lon) } ?: 0.0
            val uu = if (ua.isNaN()) 0.0 else ua
            val vv = if (va.isNaN()) 0.0 else va
            val sp = hypot(uu, vv).takeIf { it > 0 } ?: 1.0
            // Scene x is east, scene z is south: downwind is (u, -v).
            val wx = uu / sp; val wz = -vv / sp
            val heading = kotlin.math.atan2(vv / sp, uu / sp)
            val anvil = top > ANVIL_MIN_TOP_M
            val yBase = h.y(t.lat, t.lon, base)
            val yTop = h.y(t.lat, t.lon, top)
            val yNeck = if (anvil) h.y(t.lat, t.lon, top - ANVIL_DEPTH_M) else yTop
            val span = max(0.2, yTop - yBase)
            val shades = (t.strength?.let { A3DStyle.CB_SHADES[it] } ?: A3DStyle.CB_UNKNOWN).map { A3DColour.linear(it) }
            val (cBase, cMid, cTop, cAnvil) = shades
            val own = t.lightning == true
            val mesh = if (own) CbMesh() else shared
            fun shade(y: Double): RGB {
                val f = min(1.0, max(0.0, (y - yBase) / span))
                return if (f < 0.5) A3DColour.mix(cBase, cMid, f / 0.5) else A3DColour.mix(cMid, cTop, (f - 0.5) / 0.5)
            }
            val rCol = max(1.3, r * 0.9)
            val hgt = max(0.2, yNeck - yBase)
            val nb = max(4, min(14, (hgt / (rCol * 0.8)).roundToInt()))
            val step = hgt / nb
            for (k in 0 until nb) {
                val f = (k + 0.5) / nb
                val cy = yBase + step * (k + 0.5)
                val rb = rCol * (0.65 + 0.6 * f) * (0.9 + 0.2 * a3dHash(k.toDouble(), x))
                val jx = (a3dHash(k * 2.3, z) - 0.5) * rCol * 0.35
                val jz = (a3dHash(k * 3.1, x) - 0.5) * rCol * 0.35
                mesh.billow(
                    x + jx, cy, z + jz, rb, step * 1.05 + rb * 0.3, rb,
                    a3dHash(k.toDouble(), z) * PI, 0.16, k * 1.7 + x, shade(cy - step), shade(cy + step),
                )
                if (f > 0.45) {
                    for (q in 0 until 2) {
                        val a = a3dHash(k * 5.3 + q, z) * PI * 2
                        val rs = rb * (0.5 + 0.25 * a3dHash(q.toDouble(), k.toDouble()))
                        mesh.billow(
                            x + jx + cos(a) * rb * 0.75, cy + step * 0.2, z + jz + sin(a) * rb * 0.75,
                            rs, max(rs, step * 0.5), rs, a, 0.25, k * 3.1 + q, shade(cy - step * 0.3), shade(cy + step * 0.7),
                        )
                    }
                }
            }
            val capR = rCol * 1.15
            val rA = max(3.0, r * 2.6)
            if (anvil) {
                val ah = max(0.6, yTop - yNeck)
                mesh.billow(
                    x + wx * rA * 0.45, yNeck + ah * 0.3, z + wz * rA * 0.45, rA * 1.3, ah * 0.8, rA * 0.85,
                    heading, 0.1, x + z, shade(yNeck - ah), cAnvil,
                )
                mesh.billow(x, yNeck + ah * 0.7, z, capR * 0.7, ah * 0.6, capR * 0.7, 0.0, 0.2, x * 2, cMid, cTop)
            } else {
                mesh.billow(x, yNeck, z, capR, max(capR * 0.8, step * 0.7), capR, 0.0, 0.25, x * 3, shade(yNeck - step), cTop)
            }
            if (own) {
                val batch = mesh.batch()
                batches += batch
                flashes += A3DLightning.Flash(
                    batch, x, z, yBase + (yNeck - yBase) * 0.25, yNeck,
                    max(rCol * 4, (if (anvil) rA else rCol) * 2.2), t.lightningMax ?: 0.05, x * 7.1 + z,
                )
            }
            // Soft puffs on the silhouette, so the edge reads as cloud rather than a solid.
            val nFuzz = 24 + min(48.0, t.areaKm2 / 400).roundToInt()
            for (q in 0 until nFuzz) {
                val hh = a3dHash(q.toDouble(), x * 1.3)
                val y = yBase + hh * (yTop - yBase)
                val a = a3dHash(q * 3.1, z) * PI * 2
                val atAnvil = anvil && y > yNeck
                val rad = if (atAnvil) rA * 1.1 else rCol * (0.8 + 0.35 * hh)
                val ox = if (atAnvil) wx * rA * 0.45 else 0.0
                val oz = if (atAnvil) wz * rA * 0.45 else 0.0
                fuzz.add3(x + cos(a) * rad + ox, y, z + sin(a) * rad + oz)
                val c = shade(y)
                fuzzCol.add4(c[0], c[1], c[2], 0.75f)
            }
            // Shadow on the ground under the cloud.
            val gy = h.ground(t.lat, t.lon) + 0.08
            val sr = max(rCol * 1.3, r * 1.1)
            val seg = 24
            for (k in 0 until seg) {
                val a0 = k.toDouble() / seg * PI * 2
                val a1 = (k + 1).toDouble() / seg * PI * 2
                shadow.add3(x, gy, z)
                shadow.add3(x + cos(a0) * sr, gy, z + sin(a0) * sr)
                shadow.add3(x + cos(a1) * sr, gy, z + sin(a1) * sr)
            }
            if (nLabels < MAX_CB_LABELS) {
                nLabels++
                labels += A3DLabel(
                    "convection", "CB FL${(top * FT_PER_M / 100).roundToInt()}", 0xe9eef1, 12f,
                    x.toFloat(), (yTop + 3).toFloat(), z.toFloat(),
                )
            }
        }
        if (!shared.isEmpty) batches += shared.batch()
        if (!fuzz.isEmpty) {
            val fp = fuzz.toArray()
            batches += A3DBatch(
                "convection", A3DPrimitive.POINTS, fp, fuzzCol.toArray(), pointSizes = FloatArray(fp.size / 3) { 3.6f },
                sprite = A3DSprite.SOFT, transparent = true, depthWrite = false, order = 0,
            )
        }
        if (!shadow.isEmpty) {
            val sp = shadow.toArray()
            batches += A3DBatch(
                "convection", A3DPrimitive.TRIANGLES, sp, solidColours(sp.size / 3, floatArrayOf(0f, 0f, 0f), 0.28f),
                transparent = true, depthWrite = false, order = 0,
            )
        }
        if (flashes.isNotEmpty()) {
            val fx = A3DLightning(flashes)
            lightning = fx
            batches += fx.halos
        }
    }

    companion object {
        private const val ICING_BIT = 1 shl 2
        /** three.js PointsMaterial size of the cloud puffs (x the band size). */
        const val CLOUD_PUFF_SIZE = 4.2f
        private const val FT_PER_M = 3.28084
        private const val MAX_CB_LABELS = 14
        private const val ANVIL_DEPTH_M = 1800.0
        private const val ANVIL_MIN_TOP_M = 7600.0

        /** Box corners: bit 0 = +x, bit 1 = top, bit 2 = +z; two triangles per face. */
        private val BOX_FACES = intArrayOf(
            0, 1, 3, 0, 3, 2, 4, 6, 7, 4, 7, 5, // -z, +z
            0, 2, 6, 0, 6, 4, 1, 5, 7, 1, 7, 3, // -x, +x
            0, 4, 5, 0, 5, 1, 2, 3, 7, 2, 7, 6, // bottom, top
        )
    }
}
