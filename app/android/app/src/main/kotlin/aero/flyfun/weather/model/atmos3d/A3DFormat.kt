package aero.flyfun.weather.model.atmos3d

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.intOrNull
import java.nio.ByteBuffer
import java.nio.ByteOrder

/*
 * Reader for the `.a3d` step file of the 3D Synoptic view (#1088, port of the web's
 * `web/ts/visualization/atmos3d/decode.ts`; the server writes it in `atmos3d/encode.py`).
 *
 *   "A3D1" | u32 header_len | header JSON (utf-8, space-padded to 4 bytes)
 *          | arrays, little-endian, each starting on a 4-byte boundary
 *
 * Physical value = q * scale + add; q == nodata -> NaN. Every array spec is checked against the
 * buffer (dtype, length = shape x itemsize, aligned, inside the file) before any value is read.
 * Arrays are looked up by name, unknown names and header keys are ignored and every array is
 * optional (designs/atmos3d.md § Format versions): one of four readers (Python, web, iOS, Android).
 */

const val A3D_MAGIC = "A3D1"
const val A3D_FORMAT = 1

class A3DFormatException(message: String) : Exception(message)

data class A3DLattice(
    val lat0: Double,
    val lon0: Double,
    val dlat: Double,
    val dlon: Double,
    val nLat: Int,
    val nLon: Int,
)

data class A3DCentre(
    val kind: String,
    val lat: Double,
    val lon: Double,
    val mslHpa: Double,
    val closedBy: String?,
    /** On the frame's edge: the real centre lies outside the data. */
    val outside: Boolean,
)

data class A3DTower(
    val lat: Double,
    val lon: Double,
    val baseM: Double?,
    val topM: Double,
    val nCells: Int,
    val areaKm2: Double,
    val cpMaxMmH: Double,
    val risk: String?,
    val mucapeMaxJkg: Double?,
    val lightningMax: Double?,
    val lightning: Boolean?,
    /** weak / moderate / strong (server's, from CAPE + lightning); null on older steps. */
    val strength: String?,
)

/** One vertex of a front line: lon, lat, height m MSL (null: the level's fallback height). */
data class A3DFrontPoint(val lon: Double, val lat: Double, val zM: Double?)

/** [segment, upper line index, upper vertex a, upper vertex b] */
data class A3DFrontLink(val segment: Int, val upperLine: Int, val a: Int, val b: Int)

data class A3DFrontLine(
    val kind: String,
    val lengthKm: Double,
    val points: List<A3DFrontPoint>,
    val links: List<A3DFrontLink>,
    /** segment -> side: +1 = symbols on the left of the line's direction. */
    val symbols: List<Pair<Int, Int>>,
)

data class A3DFronts(
    val levels: Map<String, List<A3DFrontLine>>,
    val status: String,
    val gate: String,
    val experimental: Boolean,
)

data class A3DArraySpec(
    val name: String,
    val dtype: String,
    val shape: List<Int>,
    val offset: Int,
    val length: Int,
    val scale: Double,
    val add: Double,
    val nodata: Int,
)

data class A3DHeader(
    val format: Int,
    val model: String,
    val init: String,
    val valid: String,
    val step: Int,
    val europe: A3DLattice,
    val wide: A3DLattice,
    val levels: List<Int>,
    val windLevels: List<Int>,
    val frontLevels: List<Int>,
    /** Extra cloud levels (#1162: 950/900/800 hPa), drawn with `levels` as cloud only; empty on
     *  steps built before them. */
    val cloudLevels: List<Int> = emptyList(),
    val centres: List<A3DCentre>,
    val towers: List<A3DTower>,
    val fronts: A3DFronts?,
    /** `rules` as raw JSON (the legend reads a few keys). */
    val rules: JsonObject,
    val provenance: JsonObject,
    val arrays: List<A3DArraySpec>,
)

class A3DStep(val header: A3DHeader, val arrays: Map<String, FloatArray>)

private data class DType(val size: Int, val nodata: Int)

private val DTYPES = mapOf(
    "uint8" to DType(1, 255),
    "int8" to DType(1, -128),
    "uint16" to DType(2, 65535),
    "int16" to DType(2, -32768),
)

/** Parse one step file. Throws [A3DFormatException] on anything malformed. */
fun decodeA3D(bytes: ByteArray): A3DStep {
    if (bytes.size < 8) throw A3DFormatException("file too short")
    val magic = String(bytes, 0, 4, Charsets.ISO_8859_1)
    if (magic != A3D_MAGIC) throw A3DFormatException("bad magic")
    val buf = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
    val hlen = buf.getInt(4).toLong() and 0xffffffffL
    val start = 8L + hlen
    if (hlen == 0L || start > bytes.size) throw A3DFormatException("header length past end of file")
    if (start % 4 != 0L) throw A3DFormatException("array block not aligned")
    val root = try {
        Json.parseToJsonElement(String(bytes, 8, hlen.toInt(), Charsets.UTF_8))
    } catch (e: Exception) {
        throw A3DFormatException("header is not JSON (${e.message})")
    }
    val h = root as? JsonObject ?: throw A3DFormatException("unknown format version")
    if (h.int("format") != A3D_FORMAT) throw A3DFormatException("unknown format version")
    val arrayList = h["arrays"] as? JsonArray ?: throw A3DFormatException("no array list")
    val body = bytes.size - start.toInt()
    val specs = arrayList.map { parseSpec(it) }
    val arrays = LinkedHashMap<String, FloatArray>()
    for (spec in specs) {
        val dt = DTYPES[spec.dtype] ?: throw A3DFormatException("${spec.name}: unknown dtype ${spec.dtype}")
        val n = spec.shape.fold(1L) { a, b -> a * b }
        if (spec.length.toLong() != n * dt.size) throw A3DFormatException("${spec.name}: length does not match shape")
        if (spec.offset < 0 || spec.offset % 4 != 0 || spec.offset.toLong() + spec.length > body) {
            throw A3DFormatException("${spec.name}: outside the file")
        }
        if (spec.nodata != dt.nodata) throw A3DFormatException("${spec.name}: unexpected nodata")
        arrays[spec.name] = readArray(buf, start.toInt() + spec.offset, n.toInt(), spec)
    }
    return A3DStep(parseHeader(h, specs), arrays)
}

private fun readArray(buf: ByteBuffer, at: Int, n: Int, spec: A3DArraySpec): FloatArray {
    val out = FloatArray(n)
    val scale = spec.scale
    val add = spec.add
    for (i in 0 until n) {
        val q = when (spec.dtype) {
            "uint8" -> buf.get(at + i).toInt() and 0xff
            "int8" -> buf.get(at + i).toInt()
            "uint16" -> buf.getShort(at + 2 * i).toInt() and 0xffff
            else -> buf.getShort(at + 2 * i).toInt()
        }
        out[i] = if (q == spec.nodata) Float.NaN else (q * scale + add).toFloat()
    }
    return out
}

private fun parseSpec(e: JsonElement): A3DArraySpec {
    val o = e as? JsonObject ?: throw A3DFormatException("array spec is not an object")
    val name = o.str("name") ?: throw A3DFormatException("array spec without a name")
    val shapeEl = o["shape"] as? JsonArray ?: throw A3DFormatException("$name: bad shape")
    val shape = shapeEl.map {
        val p = it as? JsonPrimitive
        val d = p?.takeIf { !it.isString }?.doubleOrNull
        if (d == null || d < 0 || d != Math.floor(d) || d > Int.MAX_VALUE) throw A3DFormatException("$name: bad shape")
        d.toInt()
    }
    fun need(k: String): Double = o.double(k) ?: throw A3DFormatException("$name: no $k")
    // toInt() clamps 1e30 to Int.MAX_VALUE: a whole number within Int, else malformed (iOS parity).
    fun needInt(k: String): Int {
        val d = need(k)
        if (d != Math.floor(d) || kotlin.math.abs(d) > Int.MAX_VALUE) throw A3DFormatException("$name: bad $k")
        return d.toInt()
    }
    return A3DArraySpec(
        name = name,
        dtype = o.str("dtype") ?: "",
        shape = shape,
        offset = needInt("offset"),
        length = needInt("length"),
        scale = need("scale"),
        add = o.double("add") ?: 0.0,
        nodata = needInt("nodata"),
    )
}

private fun lattice(o: JsonObject?): A3DLattice {
    if (o == null) throw A3DFormatException("no frame")
    return A3DLattice(
        lat0 = o.double("lat0") ?: 0.0,
        lon0 = o.double("lon0") ?: 0.0,
        dlat = o.double("dlat") ?: 1.0,
        dlon = o.double("dlon") ?: 1.0,
        nLat = o.int("n_lat") ?: 0,
        nLon = o.int("n_lon") ?: 0,
    )
}

private fun parseHeader(h: JsonObject, specs: List<A3DArraySpec>): A3DHeader {
    val frame = h["frame"] as? JsonObject ?: throw A3DFormatException("no frame")
    return A3DHeader(
        format = h.int("format") ?: A3D_FORMAT,
        model = h.str("model") ?: "ecmwf",
        init = h.str("init") ?: "",
        valid = h.str("valid") ?: "",
        step = h.int("step") ?: 0,
        europe = lattice(frame["europe"] as? JsonObject),
        wide = lattice(frame["wide"] as? JsonObject),
        levels = h.ints("levels"),
        windLevels = h.ints("wind_levels"),
        frontLevels = h.ints("front_levels"),
        cloudLevels = h.ints("cloud_levels"),
        centres = (h["centres"] as? JsonArray).orEmpty().mapNotNull { c ->
            val o = c as? JsonObject ?: return@mapNotNull null
            A3DCentre(
                kind = o.str("kind") ?: return@mapNotNull null,
                lat = o.double("lat") ?: return@mapNotNull null,
                lon = o.double("lon") ?: return@mapNotNull null,
                mslHpa = o.double("msl_hpa") ?: return@mapNotNull null,
                closedBy = o.str("closed_by"),
                outside = o.bool("outside") ?: false,
            )
        },
        towers = (h["towers"] as? JsonArray).orEmpty().mapNotNull { t ->
            val o = t as? JsonObject ?: return@mapNotNull null
            A3DTower(
                lat = o.double("lat") ?: return@mapNotNull null,
                lon = o.double("lon") ?: return@mapNotNull null,
                baseM = o.double("base_m"),
                topM = o.double("top_m") ?: return@mapNotNull null,
                nCells = o.int("n_cells") ?: 0,
                areaKm2 = o.double("area_km2") ?: 0.0,
                cpMaxMmH = o.double("cp_max_mm_h") ?: 0.0,
                risk = o.str("risk"),
                mucapeMaxJkg = o.double("mucape_max_jkg"),
                lightningMax = o.double("lightning_max"),
                lightning = o.bool("lightning"),
                strength = o.str("strength"),
            )
        },
        fronts = (h["fronts"] as? JsonObject)?.let(::parseFronts),
        rules = h["rules"] as? JsonObject ?: JsonObject(emptyMap()),
        provenance = h["provenance"] as? JsonObject ?: JsonObject(emptyMap()),
        arrays = specs,
    )
}

private fun parseFronts(o: JsonObject): A3DFronts {
    val levels = (o["levels"] as? JsonObject).orEmpty().mapValues { (_, v) ->
        (v as? JsonArray).orEmpty().mapNotNull { parseFrontLine(it) }
    }
    return A3DFronts(
        levels = levels,
        status = o.str("status") ?: "",
        gate = o.str("gate") ?: "default",
        experimental = o.bool("experimental") ?: false,
    )
}

private fun parseFrontLine(e: JsonElement): A3DFrontLine? {
    val o = e as? JsonObject ?: return null
    val points = (o["points"] as? JsonArray).orEmpty().mapNotNull { p ->
        val a = p as? JsonArray ?: return@mapNotNull null
        if (a.size < 2) return@mapNotNull null
        val lon = a[0].num() ?: return@mapNotNull null
        val lat = a[1].num() ?: return@mapNotNull null
        A3DFrontPoint(lon, lat, a.getOrNull(2)?.num())
    }
    val links = (o["links"] as? JsonArray).orEmpty().mapNotNull { l ->
        val a = (l as? JsonArray)?.mapNotNull { it.num()?.toInt() } ?: return@mapNotNull null
        if (a.size < 4) null else A3DFrontLink(a[0], a[1], a[2], a[3])
    }
    val symbols = (o["symbols"] as? JsonArray).orEmpty().mapNotNull { s ->
        val a = (s as? JsonArray)?.mapNotNull { it.num()?.toInt() } ?: return@mapNotNull null
        if (a.size < 2) null else a[0] to a[1]
    }
    return A3DFrontLine(o.str("kind") ?: "other", o.double("length_km") ?: 0.0, points, links, symbols)
}

// --- small JSON helpers (tolerant: a missing or mistyped key reads as null) ---

private fun JsonElement?.num(): Double? =
    (this as? JsonPrimitive)?.takeIf { it !is JsonNull && !it.isString }?.doubleOrNull

private fun JsonObject.double(k: String): Double? = this[k].num()

private fun JsonObject.int(k: String): Int? =
    (this[k] as? JsonPrimitive)?.takeIf { it !is JsonNull && !it.isString }?.let { it.intOrNull ?: it.doubleOrNull?.toInt() }

private fun JsonObject.str(k: String): String? =
    (this[k] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.content

private fun JsonObject.bool(k: String): Boolean? =
    (this[k] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.booleanOrNull

private fun JsonObject.ints(k: String): List<Int> =
    (this[k] as? JsonArray).orEmpty().mapNotNull { it.num()?.toInt() }

private fun JsonArray?.orEmpty(): List<JsonElement> = this ?: emptyList()

private fun JsonObject?.orEmpty(): Map<String, JsonElement> = this ?: emptyMap()
