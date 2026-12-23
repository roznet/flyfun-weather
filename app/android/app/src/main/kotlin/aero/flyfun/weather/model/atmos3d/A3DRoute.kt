package aero.flyfun.weather.model.atmos3d

import aero.flyfun.weather.model.IsoTime
import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.KSerializer
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.builtins.serializer
import kotlinx.serialization.descriptors.SerialDescriptor
import kotlinx.serialization.encoding.Decoder
import kotlinx.serialization.encoding.Encoder
import java.time.Instant
import java.time.ZoneOffset
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.ceil
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.math.tan

/*
 * A flight's route in the 3D Synoptic view (#1089): payload, time and camera rules, and the
 * route's draw batches. Port of the web's `atmos3d/route.ts` (rules) and `layers/route.ts`
 * (drawing), line for line with the iOS `A3DRoute.swift`: same constants, same names, so the
 * three clients agree on the shared fixture (web/tests/fixtures/atmos3d/route.json). The server
 * places the briefing's climb / cruise / descent path on its route
 * (`GET /api/flights/{id}/packs/{ts}/route-3d`); nothing is computed here but interpolation
 * between its samples.
 */

/** One path sample: `[lat, lon, altitude_ft, time_s, distance_nm]` on the wire, distance order. */
@Serializable(with = A3DRouteSampleSerializer::class)
data class A3DRouteSample(val lat: Double, val lon: Double, val altFt: Double, val timeS: Double, val distNm: Double)

/** The wire form of a sample: a 5-number array. */
object A3DRouteSampleSerializer : KSerializer<A3DRouteSample> {
    private val delegate = ListSerializer(Double.serializer())

    @OptIn(ExperimentalSerializationApi::class)
    override val descriptor: SerialDescriptor = SerialDescriptor("A3DRouteSample", delegate.descriptor)

    override fun deserialize(decoder: Decoder): A3DRouteSample {
        val v = delegate.deserialize(decoder)
        require(v.size >= 5) { "route sample needs 5 numbers, got ${v.size}" }
        return A3DRouteSample(v[0], v[1], v[2], v[3], v[4])
    }

    override fun serialize(encoder: Encoder, value: A3DRouteSample) =
        delegate.serialize(encoder, listOf(value.lat, value.lon, value.altFt, value.timeS, value.distNm))
}

/**
 * The route payload (web `Route3D`). [samples] is empty (and [note] says why) when the briefing
 * has no flight path.
 */
@Serializable
data class A3DRoute3D(
    val origin: String? = null,
    val destination: String? = null,
    @SerialName("departure_time") val departureTime: String = "",
    @SerialName("cruise_altitude_ft") val cruiseAltitudeFt: Double? = null,
    @SerialName("flight_path_mode") val flightPathMode: String? = null,
    val preset: String? = null,
    @SerialName("toc_nm") val tocNm: Double? = null,
    @SerialName("tod_nm") val todNm: Double? = null,
    @SerialName("total_nm") val totalNm: Double? = null,
    @SerialName("peak_ft") val peakFt: Double? = null,
    @SerialName("duration_s") val durationS: Double? = null,
    val samples: List<A3DRouteSample> = emptyList(),
    val note: String? = null,
    /**
     * Whether the NEWEST 3D run has the departure step: the rule of app versions from before
     * #1142, kept for them. Read only when [atmos3dKeptCovered] is missing (an older server).
     */
    @SerialName("atmos3d_covered") val atmos3dCovered: Boolean? = null,
    /**
     * Whether a kept 3D run, the newest or an older one, has the step the view opens on
     * ([chooseStepNearDeparture], #1142). Null with [atmos3dCovered] null counts as covered; when
     * false the entry button is greyed out with [atmos3dNote] and the chip shows it.
     */
    @SerialName("atmos3d_kept_covered") val atmos3dKeptCovered: Boolean? = null,
    @SerialName("atmos3d_note") val atmos3dNote: String? = null,
) {
    /** Whether there is a path to draw. */
    val drawable: Boolean get() = samples.size > 1

    /**
     * Why the 3D view cannot show this flight's weather (no kept run has its departure step),
     * or null when it can. `atmos3d_kept_covered` wins; without it (an older server),
     * `atmos3d_covered`; neither counts as covered.
     */
    val uncoveredNote: String?
        get() = if ((atmos3dKeptCovered ?: atmos3dCovered) == false) {
            atmos3dNote ?: "3D weather for this flight is no longer available"
        } else {
            null
        }
}

/**
 * Where a route comes from: the flight and the briefing pack (`<flight_id>/<pack timestamp>`,
 * the web's `syn.route`).
 */
@Serializable
data class A3DRouteRef(val flightId: String, val packTimestamp: String) {
    val token: String get() = "$flightId/$packTimestamp"

    companion object {
        /** From `syn.route`: split at the first `/` (the pack timestamp has none). */
        fun fromToken(token: String?): A3DRouteRef? {
            if (token == null) return null
            val cut = token.indexOf('/')
            if (cut <= 0) return null
            val ts = token.substring(cut + 1)
            if (ts.isEmpty()) return null
            return A3DRouteRef(token.substring(0, cut), ts)
        }
    }
}

/** The route's ends and drawn heights (pressure dip included), for the route cameras. */
data class A3DRouteFrame(val ax: Double, val az: Double, val bx: Double, val bz: Double, val yLo: Double, val yHi: Double) {
    fun orbits(aspect: Double): A3DRouteOrbits = A3DRoute.orbits(ax, az, bx, bz, yLo, yHi, aspect)
}

/** The two route cameras: "Route: side" and "Route: above". */
data class A3DRouteOrbits(val side: A3DOrbit, val above: A3DOrbit)

/** A point on the path: latitude, longitude, altitude in feet. */
data class A3DRoutePosition(val lat: Double, val lon: Double, val altFt: Double)

object A3DRoute {
    /** Route parts further than this from the scene's valid time are faded. */
    const val FADE_H = 1.5

    /**
     * The route cameras frame the route (or this span, centred on a shorter one) at
     * [FRAME_FRACTION] of the view, so the weather around shows.
     */
    const val MIN_FRAME_NM = 250.0
    const val FRAME_FRACTION = 1.0 / 3

    /** "Route: side" looks down on the route from this far above the horizon. */
    const val SIDE_ELEVATION_DEG = 20.0

    /** "Route: above": a steeper look-down. */
    const val ABOVE_ELEVATION_DEG = 50.0

    const val COLOUR = 0xffc21a

    /**
     * Tube radius as a fraction of the route camera's distance: the same thickness on screen for
     * a short or a long route at its own framing.
     */
    const val TUBE_R_PER_R = 0.0045
    const val XRAY_OPACITY = 0.35f
    const val FT_TO_M = 0.3048

    fun departureMs(r: A3DRoute3D): Long? = IsoTime.parseEpochMs(r.departureTime)

    fun durationS(r: A3DRoute3D): Double = r.samples.lastOrNull()?.timeS ?: 0.0

    /** Position on the path [t] seconds after departure; null outside the flight. */
    fun positionAt(r: A3DRoute3D, t: Double): A3DRoutePosition? {
        val s = r.samples
        if (s.size < 2 || t < s[0].timeS || t > s[s.size - 1].timeS) return null
        for (i in 1 until s.size) {
            if (s[i].timeS < t) continue
            val a = s[i - 1]
            val b = s[i]
            val f = if (b.timeS == a.timeS) 0.0 else (t - a.timeS) / (b.timeS - a.timeS)
            return A3DRoutePosition(a.lat + (b.lat - a.lat) * f, a.lon + (b.lon - a.lon) * f, a.altFt + (b.altFt - a.altFt) * f)
        }
        return null
    }

    /** Whether a sample is within the fade window of the scene's time (null: no scene time). */
    fun nearSceneTime(tS: Double, sceneT: Double?): Boolean {
        if (sceneT == null) return true
        return abs(tS - sceneT) <= FADE_H * 3600
    }

    /**
     * The run's step (hours after init, a multiple of [stride]) nearest [targetMs]; a tie goes to
     * the earlier step. Null when outside `[0, maxH]`.
     */
    fun nearestStepHour(initMs: Long, targetMs: Long, stride: Int, maxH: Int): Int? {
        val k = ceil((targetMs - initMs).toDouble() / 3_600_000 / stride - 0.5)
        val h = k.toInt() * stride
        return if (h in 0..maxH) h else null
    }

    /** "aircraft at +0:40", "aircraft not yet departed (0:20 to go)", "aircraft landed 0:10 ago". */
    fun aircraftText(r: A3DRoute3D, sceneValidMs: Long): String {
        fun hm(s: Double): String {
            val m = (abs(s) / 60).roundToInt()
            return "${m / 60}:${"%02d".format(m % 60)}"
        }
        val t = (sceneValidMs - (departureMs(r) ?: sceneValidMs)).toDouble() / 1000
        val dur = durationS(r)
        if (t < 0) return "aircraft not yet departed (${hm(-t)} to go)"
        if (t > dur) return "aircraft landed ${hm(t - dur)} ago"
        return "aircraft at +${hm(t)}"
    }

    /**
     * The two route cameras. Inputs in scene units: route ends (x, z), the lowest ground and
     * highest path point as drawn (pressure dip included), and the view's aspect. "Route: side"
     * looks square onto the route with departure on the left.
     */
    fun orbits(ax: Double, az: Double, bx: Double, bz: Double, yLo: Double, yHi: Double, aspect: Double): A3DRouteOrbits {
        val dx = bx - ax
        val dz = bz - az
        val len = hypot(dx, dz)
        val minLen = MIN_FRAME_NM * 1.852 / A3DProjection.KM_PER_UNIT
        val a = max(aspect, 0.1)
        val need = max(max(len, minLen), (yHi - yLo) * a) / FRAME_FRACTION
        val r = need / (2 * tan(A3DOrbit.FOV_DEG * PI / 360) * a)
        // The camera sits at (sin th, cos th) ∝ (−dz, dx) from the target: on the right of the
        // direction of flight, looking across it, so departure is on the left (an eastbound route
        // seen from the south, +z being south).
        val th = atan2(-dz, dx)
        fun ph(e: Double) = (90 - e) * PI / 180
        val tx = (ax + bx) / 2
        val ty = (yLo + yHi) / 2
        val tz = (az + bz) / 2
        return A3DRouteOrbits(
            A3DOrbit(tx, ty, tz, r, th, ph(SIDE_ELEVATION_DEG)),
            A3DOrbit(tx, ty, tz, r * 1.1, th, ph(ABOVE_ELEVATION_DEG)),
        )
    }

    /**
     * The route chip's text after the airports: "scene 09:00Z · aircraft at +0:40", or the reason
     * there is no path.
     */
    fun chipText(r: A3DRoute3D, sceneValid: String?): String {
        if (!r.drawable) return r.note ?: "no flight path in this briefing"
        r.uncoveredNote?.let { return it }
        val ms = IsoTime.parseEpochMs(sceneValid) ?: return ""
        val d = Instant.ofEpochMilli(ms).atZone(ZoneOffset.UTC)
        return "scene ${"%02d:%02d".format(d.hour, d.minute)}Z · ${aircraftText(r, ms)}"
    }

    // --- drawing (web layers/route.ts) ----------------------------------------------------------

    private class P(val x: Double, val y: Double, val z: Double, val g: Double, val t: Double)

    /**
     * The route's batches on the scene's heights (`h.y` = the clouds' dipped paper, `h.ground` =
     * the drawn ground): a tube at true altitude with an x-ray copy drawn without depth test
     * (without it the route vanishes inside cloud and terrain), a translucent curtain down to the
     * ground, the aircraft at the scene's valid time, and white stems at departure, arrival and
     * under the aircraft. Samples more than [FADE_H] from the scene time are faded. [sceneT]: the
     * scene's valid time in seconds after departure. [camR]: the route camera's distance.
     */
    fun batches(r: A3DRoute3D, h: A3DHeights, sceneT: Double?, camR: Double): List<A3DBatch> {
        val proj = A3DProjection
        val pts = r.samples.map { s ->
            P(proj.px(s.lon), h.y(s.lat, s.lon, s.altFt * FT_TO_M), proj.pz(s.lat), h.ground(s.lat, s.lon), s.timeS)
        }
        if (pts.size < 2) return emptyList()
        val out = ArrayList<A3DBatch>()
        val radius = max(0.03, camR * TUBE_R_PER_R)
        val c = A3DColour.linear(COLOUR)

        fun flush(run: List<P>, near: Boolean) {
            if (run.size < 2) return
            val opacity = if (near) 1f else 0.25f
            val (tPos, tIdx) = tube(run.map { doubleArrayOf(it.x, it.y, it.z) }, radius, 6)
            val n = tPos.size / 3
            out += A3DBatch(
                "route", A3DPrimitive.TRIANGLES, tPos, solidColours(n, c, opacity), tIdx,
                transparent = opacity < 1f, depthWrite = opacity >= 1f, cull = A3DCull.BACK, order = 10,
            )
            // The x-ray copy: through cloud and terrain, drawn last.
            out += A3DBatch(
                "route", A3DPrimitive.TRIANGLES, tPos, solidColours(n, c, opacity * XRAY_OPACITY), tIdx,
                transparent = true, depthWrite = false, depthTest = false, cull = A3DCull.BACK, order = 20,
            )
            val pos = FloatBuf(run.size * 18)
            for (i in 1 until run.size) {
                val a = run[i - 1]
                val b = run[i]
                pos.add3(a.x, a.g, a.z); pos.add3(b.x, b.g, b.z); pos.add3(b.x, b.y, b.z)
                pos.add3(a.x, a.g, a.z); pos.add3(b.x, b.y, b.z); pos.add3(a.x, a.y, a.z)
            }
            val curtain = pos.toArray()
            out += A3DBatch(
                "route", A3DPrimitive.TRIANGLES, curtain, solidColours(curtain.size / 3, c, if (near) 0.16f else 0.05f),
                transparent = true, depthWrite = false, order = 9,
            )
        }

        // Runs of near / far samples, sharing their boundary sample.
        var run = arrayListOf(pts[0])
        var cur = nearSceneTime(pts[0].t, sceneT)
        for (i in 1 until pts.size) {
            run.add(pts[i])
            val n = nearSceneTime(pts[i].t, sceneT)
            if (n != cur) {
                flush(run, cur)
                run = arrayListOf(pts[i])
                cur = n
            }
        }
        flush(run, cur)

        // Stems at departure, arrival and under the aircraft, so they read against the ground.
        val stems = FloatBuf(18)
        for (p in listOf(pts[0], pts[pts.size - 1])) {
            stems.add3(p.x, p.g, p.z); stems.add3(p.x, p.y + radius * 4, p.z)
        }
        val white = floatArrayOf(1f, 1f, 1f)
        val at = sceneT?.let { positionAt(r, it) }
        if (at != null) {
            val x = proj.px(at.lon)
            val y = h.y(at.lat, at.lon, at.altFt * FT_TO_M)
            val z = proj.pz(at.lat)
            val (sPos, sIdx) = sphere(x, y, z, radius * 3, 16, 12)
            val n = sPos.size / 3
            out += A3DBatch(
                "route", A3DPrimitive.TRIANGLES, sPos, solidColours(n, white, 1f), sIdx,
                cull = A3DCull.BACK, order = 11,
            )
            out += A3DBatch(
                "route", A3DPrimitive.TRIANGLES, sPos, solidColours(n, white, 0.45f), sIdx,
                transparent = true, depthWrite = false, depthTest = false, cull = A3DCull.BACK, order = 21,
            )
            stems.add3(x, h.ground(at.lat, at.lon), z); stems.add3(x, y, z)
        }
        val stemPos = stems.toArray()
        out += A3DBatch(
            "route", A3DPrimitive.LINES, stemPos, solidColours(stemPos.size / 3, white, 0.7f),
            transparent = true, order = 12,
        )
        return out
    }

    /** The route cameras' frame on the scene's heights: ends, lowest ground and highest path point. */
    fun frame(r: A3DRoute3D, h: A3DHeights): A3DRouteFrame? {
        if (!r.drawable) return null
        val a = r.samples.first()
        val b = r.samples.last()
        var yLo = Double.POSITIVE_INFINITY
        var yHi = Double.NEGATIVE_INFINITY
        for (s in r.samples) {
            yLo = min(yLo, h.ground(s.lat, s.lon))
            yHi = max(yHi, h.y(s.lat, s.lon, s.altFt * FT_TO_M))
        }
        val p = A3DProjection
        return A3DRouteFrame(p.px(a.lon), p.pz(a.lat), p.px(b.lon), p.pz(b.lat), yLo, yHi)
    }

    /** A UV sphere (three.js `SphereGeometry`), outward-facing counter-clockwise triangles. */
    fun sphere(cx: Double, cy: Double, cz: Double, r: Double, widthSegments: Int, heightSegments: Int): Pair<FloatArray, IntArray> {
        val w = widthSegments
        val hs = heightSegments
        val pos = FloatBuf((w + 1) * (hs + 1) * 3)
        val idx = IntBuf(w * hs * 6)
        for (iy in 0..hs) {
            val v = iy.toDouble() / hs
            for (ix in 0..w) {
                val u = ix.toDouble() / w
                val x = -r * cos(u * 2 * PI) * sin(v * PI)
                val y = r * cos(v * PI)
                val z = r * sin(u * 2 * PI) * sin(v * PI)
                pos.add3(cx + x, cy + y, cz + z)
            }
        }
        for (iy in 0 until hs) {
            for (ix in 0 until w) {
                val a = iy * (w + 1) + ix + 1
                val b = iy * (w + 1) + ix
                val cc = (iy + 1) * (w + 1) + ix
                val d = (iy + 1) * (w + 1) + ix + 1
                if (iy != 0) { idx.add(a); idx.add(b); idx.add(d) }
                if (iy != hs - 1) { idx.add(b); idx.add(cc); idx.add(d) }
            }
        }
        return pos.toArray() to idx.toArray()
    }
}
