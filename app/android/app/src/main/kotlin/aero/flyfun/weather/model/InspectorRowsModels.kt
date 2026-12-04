package aero.flyfun.weather.model

import kotlinx.serialization.KSerializer
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.descriptors.PrimitiveKind
import kotlinx.serialization.descriptors.PrimitiveSerialDescriptor
import kotlinx.serialization.descriptors.SerialDescriptor
import kotlinx.serialization.encoding.Decoder
import kotlinx.serialization.encoding.Encoder
import kotlinx.serialization.json.JsonDecoder
import kotlinx.serialization.json.JsonEncoder
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.jsonPrimitive
import kotlin.math.abs

// ============================================================================
// Point inspector for the full-screen Explore view (#963)
// ============================================================================
//
// Mirrors `GET /api/flights/{id}/packs/{ts}/inspector-rows` (server
// `weatherbrief.storage.inspector_rows`), the bundle's `inspector-rows` and iOS
// `InspectorRowsResponse.swift`. Every row is worded on the server (the same lines as
// the web hover tooltip); the phone only filters them by the layers that are drawn and
// highlights the ones under the cursor altitude. Nothing is recomputed here.

@Serializable
data class InspectorRows(
    val version: Int = 1,
    val points: List<InspectorPoint> = emptyList(),
    /** model → per-point rows, in the order of [points]. Keys are model ids verbatim. */
    val models: Map<String, List<List<InspectorRow>>> = emptyMap(),
    /** Observed rows per point, from the live layer when the pack has one. */
    val observed: List<List<InspectorRow>>? = null,
) {
    fun position(ofPoint: Int): Int? = points.indexOfFirst { it.pointIndex == ofPoint }.takeIf { it >= 0 }

    /** The column at [pointIndex] for [model], model rows then observed rows, filtered to
     *  the layers that are drawn. Terrain always shows. */
    fun column(pointIndex: Int, model: String, enabledLayers: Map<String, Boolean>): List<InspectorRow> {
        val i = position(pointIndex) ?: return emptyList()
        val modelRows = models[model]?.getOrNull(i).orEmpty()
        val observedRows = observed?.getOrNull(i).orEmpty()
        return (modelRows + observedRows).filter { isShown(it.layer, enabledLayers) }
    }

    companion object {
        const val CACHE_ENDPOINT = "inspector-rows"

        /**
         * Row layer id → every chart toggle that draws it on Android (the same aliases
         * `CrossSectionCanvas` accepts). A row shows only while its layer is drawn, like
         * the web tooltip, so every row matches something on the chart.
         */
        val enabledBy: Map<String, List<String>> = mapOf(
            "cloud-bands" to listOf(
                "cloud-bands", "soft-cloud-bands", "square-cloud-bands", "dd-cloud-bands",
                "clouds", "clouds-icing", "clouds-diag", "clouds-band", "soft-dd-clouds", "square-dd-clouds",
            ),
            "nwp-cloud-bands" to listOf(
                "nwp-cloud-bands", "soft-nwp-cloud-bands", "square-nwp-cloud-bands",
                "clouds-nwp", "clouds-icing-nwp", "clouds-diag-nwp", "clouds-band-nwp",
                "soft-nwp-clouds", "square-nwp-clouds",
            ),
            "nwp-convective-bg" to listOf("nwp-convective-bg", "convective-nwp"),
            "thermo-convective-bg" to listOf("thermo-convective-bg", "convective"),
            "icing-ogimet-nwp-bands" to listOf("icing-ogimet-nwp-bands", "icing-ogimet-nwp"),
            "icing-bands" to listOf("icing-bands", "icing"),
            "sfip-bands" to listOf("sfip-bands", "icing-sfip"),
            "ieng-icing-bands" to listOf("ieng-icing-bands", "icing-ieng"),
            "sld-bands" to listOf("sld-bands", "sld"),
            "cat-bands" to listOf("cat-bands", "cat"),
            "e-shear-bands" to listOf("e-shear-bands", "vertical-motion"),
            "inversion-bands" to listOf("inversion-bands", "inversions"),
            "night-shading" to listOf("night-shading", "day-night"),
            "freezing-level" to listOf("freezing-level", "freezing"),
            "minus-10c" to listOf("minus-10c", "minus-10"),
            "minus-20c" to listOf("minus-20c", "minus-20"),
        )

        fun isShown(layer: String, enabledLayers: Map<String, Boolean>): Boolean {
            if (layer == "terrain") return true
            val toggles = enabledBy[layer] ?: listOf(layer)
            return toggles.any { enabledLayers[it] == true }
        }
    }
}

@Serializable
data class InspectorPoint(
    @SerialName("point_index") val pointIndex: Int,
    @SerialName("distance_nm") val distanceNm: Double,
    val time: String? = null,
    val waypoint: String? = null,
    @SerialName("terrain_ft") val terrainFt: Double = 0.0,
)

@Serializable
data class InspectorRow(
    val layer: String,
    val group: String? = null,
    /** "band", "line" or "column"; an unknown kind behaves as a column. */
    val kind: String = KIND_COLUMN,
    @SerialName("base_ft") val baseFt: Double? = null,
    @SerialName("top_ft") val topFt: Double? = null,
    val text: String = "",
    val swatch: InspectorSwatch? = null,
) {
    val isLine: Boolean get() = kind == KIND_LINE
    val isBand: Boolean get() = kind == KIND_BAND
    val isColumn: Boolean get() = !isLine && !isBand

    /** Does this row cover the cursor altitude? Column rows always do. */
    fun contains(altitudeFt: Double): Boolean = when {
        isLine -> baseFt?.let { abs(altitudeFt - it) <= LINE_TOLERANCE_FT } ?: false
        isBand -> baseFt != null && topFt != null && altitudeFt >= baseFt && altitudeFt <= topFt
        else -> true
    }

    /** Inside the visible altitude window (a band overlapping it, a line in it). */
    fun overlaps(lowFt: Double, highFt: Double): Boolean = when {
        isLine -> baseFt?.let { it in lowFt..highFt } ?: false
        isBand -> baseFt != null && topFt != null && topFt >= lowFt && baseFt <= highFt
        else -> true
    }

    companion object {
        const val KIND_BAND = "band"
        const val KIND_LINE = "line"
        const val KIND_COLUMN = "column"
        /** Server `LINE_TOLERANCE_FT`, web `altNearLine`. */
        const val LINE_TOLERANCE_FT = 1500.0
    }
}

/** A colour *scale* and its input, never a colour: the chart is themeable, so the phone
 *  resolves it with the scale it paints the band with. */
@Serializable
data class InspectorSwatch(
    val scale: String,
    val value: SwatchValue? = null,
    val coverage: String? = null,
)

/** A swatch input: a number (dewpoint depression, cloud %, inversion strength) or a label (risk). */
@Serializable(with = SwatchValueSerializer::class)
data class SwatchValue(val number: Double? = null, val label: String? = null)

object SwatchValueSerializer : KSerializer<SwatchValue> {
    override val descriptor: SerialDescriptor =
        PrimitiveSerialDescriptor("InspectorSwatchValue", PrimitiveKind.STRING)

    override fun deserialize(decoder: Decoder): SwatchValue {
        val primitive = (decoder as? JsonDecoder)?.decodeJsonElement()?.jsonPrimitive
            ?: return SwatchValue(label = decoder.decodeString())
        if (!primitive.isString) primitive.doubleOrNull?.let { return SwatchValue(number = it) }
        return SwatchValue(label = primitive.content)
    }

    override fun serialize(encoder: Encoder, value: SwatchValue) {
        val element = value.number?.let { JsonPrimitive(it) } ?: JsonPrimitive(value.label.orEmpty())
        if (encoder is JsonEncoder) encoder.encodeJsonElement(element) else encoder.encodeString(element.content)
    }
}
