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

// ============================================================================
// Cross-section compare mode (#1043 server, #1044 phones)
// ============================================================================
//
// Mirrors `GET /api/flights/{id}/packs/{ts}/compare-agreement?models=a,b`
// (`weatherbrief.analysis.compare_agreement`), web `types/compare.ts` and iOS
// `CompareAgreementResponse.swift`. The phone only paints this: tiers, majority
// severity, worst value, the turbulence tolerance and the icing worst-case
// outline are all decided on the server. Nothing here is recounted.

@Serializable
data class CompareAgreement(
    val models: List<String> = emptyList(),
    @SerialName("tolerance_ft")
    val toleranceFt: Map<String, Double> = emptyMap(),
    val bands: Map<String, List<AgreementBandPoint>> = emptyMap(),
    val lines: Map<String, List<AgreementLinePoint>> = emptyMap(),
) {
    companion object {
        /** Cache file name for one model set, in the pack's cache directory. */
        fun cacheEndpoint(models: List<String>): String =
            if (models.isEmpty()) "compare-agreement" else "compare-agreement-" + models.joinToString("-")
    }
}

/**
 * A severity as the server sends it: a risk label for icing / CAT / convection, a cover % for
 * clouds, `"present"` / `"none"` for inversions.
 */
@Serializable(with = AgreementValueSerializer::class)
sealed class AgreementValue {
    data class Label(val value: String) : AgreementValue()
    data class Percent(val value: Double) : AgreementValue()

    val label: String? get() = (this as? Label)?.value
    val percent: Double? get() = (this as? Percent)?.value
}

object AgreementValueSerializer : KSerializer<AgreementValue> {
    override val descriptor: SerialDescriptor =
        PrimitiveSerialDescriptor("AgreementValue", PrimitiveKind.STRING)

    override fun deserialize(decoder: Decoder): AgreementValue {
        val primitive = (decoder as? JsonDecoder)?.decodeJsonElement()?.jsonPrimitive
            ?: return AgreementValue.Label(decoder.decodeString())
        if (!primitive.isString) primitive.doubleOrNull?.let { return AgreementValue.Percent(it) }
        return AgreementValue.Label(primitive.content)
    }

    override fun serialize(encoder: Encoder, value: AgreementValue) {
        val element = when (value) {
            is AgreementValue.Label -> JsonPrimitive(value.value)
            is AgreementValue.Percent -> JsonPrimitive(value.value)
        }
        if (encoder is JsonEncoder) encoder.encodeJsonElement(element) else encoder.encodeString(element.content)
    }
}

@Serializable
data class AgreementInterval(
    @SerialName("base_ft")
    val baseFt: Double = 0.0,
    @SerialName("top_ft")
    val topFt: Double = 0.0,
    /** Models with data at this point (the tier's denominator). */
    @SerialName("with_data")
    val withData: Int = 0,
    /** Models that have the layer here (within tolerance for turbulence). */
    val agree: Int = 0,
    /** `all` / `most` / `some` (one or a minority). */
    val tier: String = "some",
    /** The value more than half the models reach; what the fill colour shows. */
    val severity: AgreementValue = AgreementValue.Label("none"),
    val worst: AgreementValue = AgreementValue.Label("none"),
    /** Each model with data: its own value here (`none` / 0 when it has none). */
    @SerialName("by_model")
    val byModel: Map<String, AgreementValue> = emptyMap(),
    /** Icing only: draw the dashed worst-case outline. */
    @SerialName("worse_outline")
    val worseOutline: Boolean? = null,
)

@Serializable
data class AgreementBandPoint(
    @SerialName("point_index")
    val pointIndex: Int = 0,
    @SerialName("distance_nm")
    val distanceNm: Double = 0.0,
    @SerialName("with_data")
    val withData: Int = 0,
    @SerialName("no_data")
    val noData: List<String> = emptyList(),
    val intervals: List<AgreementInterval> = emptyList(),
    /** Convection only: each model's own risk at the point (the top strips). */
    @SerialName("by_model")
    val byModel: Map<String, String>? = null,
    val firing: Int? = null,
    /** Convection only: most models fire here (full-height wash). */
    @SerialName("most_fire")
    val mostFire: Boolean? = null,
    /** Convection only: the risk more than half reach, `none` otherwise. */
    @SerialName("majority_risk")
    val majorityRisk: String? = null,
)

@Serializable
data class AgreementLinePoint(
    @SerialName("point_index")
    val pointIndex: Int = 0,
    @SerialName("distance_nm")
    val distanceNm: Double = 0.0,
    @SerialName("with_data")
    val withData: Int = 0,
    @SerialName("min_ft")
    val minFt: Double? = null,
    @SerialName("max_ft")
    val maxFt: Double? = null,
    @SerialName("mean_ft")
    val meanFt: Double? = null,
)
