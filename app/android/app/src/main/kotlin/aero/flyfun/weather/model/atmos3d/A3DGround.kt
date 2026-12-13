package aero.flyfun.weather.model.atmos3d

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.intOrNull
import java.util.Base64
import kotlin.math.floor
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.roundToInt
import kotlin.math.sqrt

/*
 * The 3D scene's ground look and basemap (#1088): the web's `ground.ts`. Colours are linear RGB,
 * as three.js holds them; the renderers convert to sRGB at output, as the WebGL output step does,
 * so the three clients show the same land, sea and shading.
 */

typealias RGB = FloatArray

class A3DLandGrid(
    val lat0: Double,
    val lon0: Double,
    val dlat: Double,
    val dlon: Double,
    val nlat: Int,
    val nlon: Int,
    /** Land fraction 0 (sea) ... 255 (land), row-major from lat0 northward. */
    val frac: ByteArray,
)

/** `web/geo/atmos3d-basemap.json` (Natural Earth 50 m): coast and border lines in degrees. */
class A3DBasemap(
    /** [lon, lat, lon, lat, ...] per line, degrees. */
    val coast: List<DoubleArray>,
    val borders: List<DoubleArray>,
    val land: A3DLandGrid?,
) {
    companion object {
        /** Parse the basemap JSON; null when it is not the expected shape. */
        fun parse(text: String): A3DBasemap? = runCatching {
            val o = Json.parseToJsonElement(text) as JsonObject
            val scale = (o["scale"] as JsonPrimitive).doubleOrNull ?: return null
            fun lines(k: String): List<DoubleArray> = (o[k] as? JsonArray).orEmpty().map { l ->
                (l as JsonArray).map { (it as JsonPrimitive).doubleOrNull!! / scale }.toDoubleArray()
            }
            val land = (o["land"] as? JsonObject)?.let { d ->
                fun num(k: String) = (d[k] as JsonPrimitive).doubleOrNull!!
                fun int(k: String) = (d[k] as JsonPrimitive).intOrNull!!
                val bytes = Base64.getDecoder().decode((d["b64"] as JsonPrimitive).content)
                val nlat = int("nlat")
                val nlon = int("nlon")
                if (bytes.size != nlat * nlon) null
                else A3DLandGrid(num("lat0"), num("lon0"), num("dlat"), num("dlon"), nlat, nlon, bytes)
            }
            A3DBasemap(lines("coast"), lines("borders"), land)
        }.getOrNull()
    }
}

private fun JsonArray?.orEmpty(): List<kotlinx.serialization.json.JsonElement> = this ?: emptyList()

/** Bilinear land fraction in [0, 1]; outside the grid counts as sea. */
fun landAt(g: A3DLandGrid, lat: Double, lon: Double): Double {
    val fi = (lat - g.lat0) / g.dlat
    val fj = (lon - g.lon0) / g.dlon
    if (!(fi >= 0 && fj >= 0 && fi <= g.nlat - 1 && fj <= g.nlon - 1)) return 0.0
    val i = min(g.nlat - 2, floor(fi).toInt())
    val j = min(g.nlon - 2, floor(fj).toInt())
    val a = fi - i
    val b = fj - j
    fun v(ii: Int, jj: Int): Double = (g.frac[ii * g.nlon + jj].toInt() and 0xff).toDouble()
    return ((1 - a) * ((1 - b) * v(i, j) + b * v(i, j + 1)) + a * ((1 - b) * v(i + 1, j) + b * v(i + 1, j + 1))) / 255
}

object A3DColour {
    private fun toLinear(c: Double): Double = if (c <= 0.04045) c / 12.92 else ((c + 0.055) / 1.055).pow(2.4)
    private fun toSrgb(c: Double): Double = if (c <= 0.0031308) c * 12.92 else 1.055 * c.pow(1 / 2.4) - 0.055

    /** sRGB hex -> linear RGB (what `new THREE.Color(hex)` holds). */
    fun linear(hex: Int): RGB = floatArrayOf(
        toLinear(((hex shr 16) and 255) / 255.0).toFloat(),
        toLinear(((hex shr 8) and 255) / 255.0).toFloat(),
        toLinear((hex and 255) / 255.0).toFloat(),
    )

    /** Linear RGB (clamped) -> 8-bit sRGB components. */
    fun srgb8(c: RGB): IntArray = IntArray(3) { (255 * toSrgb(c[it].toDouble().coerceIn(0.0, 1.0))).roundToInt() }

    fun mix(a: RGB, b: RGB, t: Double): RGB = FloatArray(3) { (a[it] + (b[it] - a[it]) * t).toFloat() }

    /** "#rrggbb" or "rrggbb" -> 0xRRGGBB. */
    fun hex(s: String): Int = s.removePrefix("#").toInt(16)
}

/** Muted, mid-dark ground so white cloud is the brightest thing and the front colours keep their contrast. */
object A3DPaper {
    val sea = A3DColour.linear(0x34505f)
    val land = A3DColour.linear(0x5f6b52)
    val landMid = A3DColour.linear(0x7d7356)
    val landHigh = A3DColour.linear(0x8a8682)
    val wideSea = A3DColour.linear(0x2c434f)
    val wideLand = A3DColour.linear(0x4f5747)
    val unknown = A3DColour.linear(0x4a5a5c)

    /** Scene background (sRGB). */
    const val BG_HEX = 0x10191e
    const val COAST_HEX = 0xd3dde2
    const val COAST_OPACITY = 0.7f
    const val BORDER_HEX = 0xc4ccd1
    const val BORDER_OPACITY = 0.45f
    const val GRATICULE_HEX = 0xb9c4ca
    const val GRATICULE_OPACITY = 0.18f

    /** Ground colour at a height above the sea, for a land fraction. */
    fun groundColour(landFrac: Double, zM: Double): RGB {
        val t = min(1.0, max(0.0, zM) / 2500)
        val relief = if (t < 0.4) A3DColour.mix(land, landMid, t / 0.4) else A3DColour.mix(landMid, landHigh, (t - 0.4) / 0.6)
        return A3DColour.mix(sea, relief, landFrac)
    }

    /** Light from the north-west, high; scene axes x east, y up, z south. */
    private val SUN: DoubleArray = run {
        val v = doubleArrayOf(-1.0, 1.4, -1.0)
        val n = sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
        doubleArrayOf(v[0] / n, v[1] / n, v[2] / n)
    }
    private const val SHADE_GAIN = 2.2

    /** Colour factor for a surface normal: level ground 1, slopes facing the light brighten, others darken. */
    fun shadeFactor(nx0: Double, ny0: Double, nz0: Double): Double {
        var nx = nx0
        var ny = ny0
        var nz = nz0
        if (ny < 0) { nx = -nx; ny = -ny; nz = -nz }
        val len = sqrt(nx * nx + ny * ny + nz * nz).takeIf { it > 0 } ?: 1.0
        val d = (nx * SUN[0] + ny * SUN[1] + nz * SUN[2]) / len
        return min(1.6, max(0.45, 1 + SHADE_GAIN * (d - SUN[1])))
    }
}
