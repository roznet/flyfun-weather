package aero.flyfun.weather.model.rules

import aero.flyfun.weather.model.AgreementBandPoint
import aero.flyfun.weather.model.AgreementInterval
import aero.flyfun.weather.model.AgreementValue
import aero.flyfun.weather.model.CompareAgreement
import aero.flyfun.weather.model.viz.LayerFamily
import java.util.Locale
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Cross-section compare mode (#1044): one layer across several models, painted from the
 * server's agreement answer (#1043). Pure rules, shared word for word with iOS
 * (`CompareLayers.swift`, `CompareModeModel.swift`) and web (`compare-layers.ts`,
 * `compare-paint.ts`): the layer set, the readout text, the model subset and the tier styles.
 * Nothing about agreement is counted here; the server decides tiers, severity and outlines.
 */

/** One layer compare mode can show, keyed by the **server's** id (`CompareAgreement.bands` / `.lines`). */
data class CompareLayer(
    val id: String,
    val family: LayerFamily,
    /** The method's short name, shown on the chip: `Icing · SFIP`. */
    val method: String,
    /** Full name for the readout: `SFIP icing`. */
    val name: String,
    val kind: Kind,
) {
    enum class Kind { BAND, LINE }
}

/** How the `some` tier and the turbulence ramp are drawn (web `textureKindFor`). */
enum class CompareTexture {
    /** Clouds: sparse dots. */
    DOTS,
    /** Icing and convection: thin diagonal hatch. */
    HATCH,
    /** CAT and inversions (a hue ramp): opacity tiers instead of textures. */
    OPACITY,
}

object CompareLayers {
    val ALL: List<CompareLayer> = listOf(
        // Clouds keep the square ids: the texture needs crisp shapes (web).
        CompareLayer("square-nwp-cloud-bands", LayerFamily.CLOUDS, "NWP", "NWP clouds", CompareLayer.Kind.BAND),
        CompareLayer("square-cloud-bands", LayerFamily.CLOUDS, "DD", "DD clouds", CompareLayer.Kind.BAND),
        CompareLayer("thermo-convective-bg", LayerFamily.CONVECTION, "Thermo", "Thermo convection", CompareLayer.Kind.BAND),
        CompareLayer("nwp-convective-bg", LayerFamily.CONVECTION, "NWP", "NWP convection", CompareLayer.Kind.BAND),
        CompareLayer("icing-ogimet-nwp-bands", LayerFamily.ICING, "Ogimet-NWP", "Ogimet-NWP icing", CompareLayer.Kind.BAND),
        CompareLayer("icing-bands", LayerFamily.ICING, "Ogimet-DD", "Ogimet-DD icing", CompareLayer.Kind.BAND),
        CompareLayer("sfip-bands", LayerFamily.ICING, "SFIP", "SFIP icing", CompareLayer.Kind.BAND),
        CompareLayer("cat-bands", LayerFamily.TURBULENCE, "CAT", "CAT", CompareLayer.Kind.BAND),
        CompareLayer("inversion-bands", LayerFamily.TURBULENCE, "Inversions", "Inversions", CompareLayer.Kind.BAND),
        CompareLayer("freezing-level", LayerFamily.LEVELS, "0°C", "0°C level", CompareLayer.Kind.LINE),
        CompareLayer("minus-10c-level", LayerFamily.LEVELS, "−10°C", "−10°C level", CompareLayer.Kind.LINE),
        CompareLayer("minus-20c-level", LayerFamily.LEVELS, "−20°C", "−20°C level", CompareLayer.Kind.LINE),
        CompareLayer("lcl-line", LayerFamily.STABILITY, "LCL", "LCL", CompareLayer.Kind.LINE),
        CompareLayer("lfc-line", LayerFamily.STABILITY, "LFC", "LFC", CompareLayer.Kind.LINE),
        CompareLayer("el-line", LayerFamily.STABILITY, "EL", "EL", CompareLayer.Kind.LINE),
    )

    /** Web's default compare layer (`vizSettings.compareLayer`). */
    const val DEFAULT_LAYER_ID = "icing-bands"

    /** The families compare offers, in bar order. Observed is not a model output. */
    val FAMILIES: List<LayerFamily> = LayerFamily.entries.filter { f -> ALL.any { it.family == f } }

    fun layer(id: String?): CompareLayer? = ALL.firstOrNull { it.id == id }

    fun layerOrDefault(id: String?): CompareLayer = layer(id) ?: layer(DEFAULT_LAYER_ID)!!

    fun layers(family: LayerFamily): List<CompareLayer> = ALL.filter { it.family == family }

    fun texture(id: String): CompareTexture = when (id) {
        "square-cloud-bands", "square-nwp-cloud-bands" -> CompareTexture.DOTS
        "cat-bands", "inversion-bands" -> CompareTexture.OPACITY
        else -> CompareTexture.HATCH
    }

    fun isConvection(id: String): Boolean = id == "thermo-convective-bg" || id == "nwp-convective-bg"

    /**
     * The layer a family opens on: the method the single-model view shows for it (Android's
     * `GradedMethods` ids), else the family's first.
     */
    fun preferredLayer(
        family: LayerFamily,
        cloudExtent: String? = null,
        icingMethod: String? = null,
        convectiveMethod: String? = null,
    ): CompareLayer? {
        val id = when (family) {
            LayerFamily.CLOUDS -> if (cloudExtent == "dd") "square-cloud-bands" else "square-nwp-cloud-bands"
            LayerFamily.ICING -> when (icingMethod) {
                "ogimet_dd" -> "icing-bands"
                "sfip_nwp", "sfip" -> "sfip-bands"
                else -> "icing-ogimet-nwp-bands"
            }
            LayerFamily.CONVECTION -> if (convectiveMethod == "thermo") "thermo-convective-bg" else "nwp-convective-bg"
            else -> null
        }
        return layer(id) ?: layers(family).firstOrNull()
    }

    /** The family a Focus lens is about, for seeding compare; null for the general lenses. */
    fun familyForLens(presetId: String?): LayerFamily? = when (presetId) {
        "icing" -> LayerFamily.ICING
        "clouds" -> LayerFamily.CLOUDS
        "convective" -> LayerFamily.CONVECTION
        "turbulence" -> LayerFamily.TURBULENCE
        else -> null
    }
}

// ============================================================================
// Model subset
// ============================================================================

object CompareSelection {
    /** Fewer than this and there is nothing to compare. */
    const val MINIMUM_MODELS = 2

    /** A model absent from [choices] is included, so a model new to a briefing joins. */
    fun isIncluded(choices: Map<String, Boolean>, model: String): Boolean = choices[model] != false

    /**
     * The models that count, in the briefing's order. Never fewer than two while two exist: a
     * stored choice that no longer leaves two falls back to all of them.
     */
    fun includedModels(choices: Map<String, Boolean>, available: List<String>): List<String> {
        val picked = available.filter { isIncluded(choices, it) }
        return if (picked.size >= MINIMUM_MODELS) picked else available
    }

    fun canExclude(choices: Map<String, Boolean>, model: String, available: List<String>): Boolean =
        includedModels(choices, available).count { it != model } >= MINIMUM_MODELS

    /** The choices after a tap on [model]'s chip; unchanged when it is one of the last two. */
    fun toggle(choices: Map<String, Boolean>, model: String, available: List<String>): Map<String, Boolean> {
        val shown = includedModels(choices, available)
        if (model !in shown) return choices + (model to true)
        if (!canExclude(choices, model, available)) return choices
        // Write the whole visible set, so a fallback-to-all becomes explicit.
        return choices + available.associateWith { it in shown && it != model }
    }

    /** Whether some model chip is unticked, so the set is not the default one. */
    fun isSubset(choices: Map<String, Boolean>, available: List<String>): Boolean =
        includedModels(choices, available) != available

    /**
     * The `models` to send for the agreement. All models go as an empty list (the server's
     * "every model"), whose cache entry `compare-agreement` is the one the offline bundle
     * carries (#1046), so the default set draws in the air.
     */
    fun requestModels(choices: Map<String, Boolean>, available: List<String>): List<String> =
        if (isSubset(choices, available)) includedModels(choices, available) else emptyList()

    /** The choices with every model ticked ("Use all models" when offline with a subset). */
    fun includeAll(choices: Map<String, Boolean>, available: List<String>): Map<String, Boolean> =
        choices + available.associateWith { true }

    /** `ecmwf=1,gfs=0`, for SharedPreferences. */
    fun encode(choices: Map<String, Boolean>): String =
        choices.entries.sortedBy { it.key }.joinToString(",") { "${it.key}=${if (it.value) 1 else 0}" }

    fun decode(raw: String?): Map<String, Boolean> {
        if (raw.isNullOrBlank()) return emptyMap()
        return raw.split(",").mapNotNull { part ->
            val bits = part.split("=")
            if (bits.size != 2 || bits[0].isBlank()) null else bits[0] to (bits[1] == "1")
        }.toMap()
    }

    /** The identity of one agreement request: pack + model set. */
    fun requestKey(flightId: String, packTimestamp: String, models: List<String>): String =
        "$flightId|$packTimestamp|${models.joinToString(",")}"
}

// ============================================================================
// Tier styles (web `tierStyle`)
// ============================================================================

object CompareTiers {
    enum class Fill { SOLID, STRIPES, HATCH, DOTS }

    data class Edge(val alpha: Float, val width: Float, val dash: List<Float> = emptyList())

    /**
     * How one interval is drawn. [alpha] is an absolute alpha for the fill colour (turbulence's
     * opacity tiers), or null to keep the severity colour's own; textures use [textureInkAlpha].
     */
    data class Style(val fill: Fill, val alpha: Float?, val edge: Edge?)

    /** Opacity tiers for turbulence (a hue ramp): all, most, one. */
    fun turbulenceAlpha(tier: String): Float = when (tier) {
        "all" -> 0.85f
        "most" -> 0.48f
        else -> 0.18f
    }

    fun style(layerId: String, tier: String): Style {
        val texture = CompareLayers.texture(layerId)
        if (texture == CompareTexture.OPACITY) {
            val a = turbulenceAlpha(tier)
            return when (tier) {
                "all" -> Style(Fill.SOLID, a, Edge(0.95f, 1.2f))
                "most" -> Style(Fill.SOLID, a, null)
                else -> Style(Fill.SOLID, a, Edge(0.8f, 1f, listOf(4f, 3f)))
            }
        }
        return when (tier) {
            "all" -> Style(Fill.SOLID, null, Edge(0.95f, 1.2f))
            "most" -> Style(Fill.STRIPES, null, null)
            else -> Style(
                if (texture == CompareTexture.DOTS) Fill.DOTS else Fill.HATCH,
                null,
                Edge(0.8f, 0.8f, listOf(1.5f, 2.5f)),
            )
        }
    }

    /** Stripes and dots cover only part of the area, so their ink is stronger (web `textureInk`). */
    fun textureInkAlpha(alpha: Float): Float = min(1f, alpha * 1.5f + 0.2f)

    /** "The worst model is worse than what is drawn" (icing): rgba(40,20,60,0.95), 1.4, dash 5/3. */
    const val WORST_OUTLINE_ARGB: Long = 0xF228143CL
    const val WORST_OUTLINE_WIDTH = 1.4f
    val WORST_OUTLINE_DASH = listOf(5f, 3f)

    /** Per-model strip height on the phone: thinner than the web's 6 px (no cap on models). */
    const val STRIP_HEIGHT_DP = 4f
    const val STRIP_GAP_DP = 1f

    /**
     * One flat cell per point, out to the midpoints between neighbours (the first and last stop
     * at their own point). Not smoothed: interpolating between differently split stacks draws
     * tapers that read as weather (web).
     */
    data class Span(val point: AgreementBandPoint, val left: Double, val right: Double)

    fun cellSpans(points: List<AgreementBandPoint>): List<Span> = points.mapIndexedNotNull { i, p ->
        val left = if (i > 0) (points[i - 1].distanceNm + p.distanceNm) / 2 else p.distanceNm
        val right = if (i < points.size - 1) (p.distanceNm + points[i + 1].distanceNm) / 2 else p.distanceNm
        if (right > left) Span(p, left, right) else null
    }
}

// ============================================================================
// Readout text (web `formatIntervalReadout`)
// ============================================================================

object CompareReadout {
    fun phrase(tier: String): String = when (tier) {
        "all" -> "all agree"
        "most" -> "most agree"
        else -> "few agree"
    }

    /** `35%`, `✓`/`✗` for inversions, else the label (`moderate`). */
    fun value(v: AgreementValue, layerId: String): String = when (v) {
        is AgreementValue.Percent -> "${v.value.roundToInt()}%"
        is AgreementValue.Label ->
            if (layerId == "inversion-bands") (if (v.value == "none") "✗" else "✓") else v.value
    }

    /** `2 of 3, most agree, most reach moderate, worst severe`. */
    fun summary(iv: AgreementInterval, layerId: String): String {
        val sb = StringBuilder("${iv.agree} of ${iv.withData}, ${phrase(iv.tier)}")
        if (layerId != "inversion-bands") {
            if (iv.tier != "some") sb.append(", most reach ${value(iv.severity, layerId)}")
            sb.append(", worst ${value(iv.worst, layerId)}")
        }
        return sb.toString()
    }

    /** `ECMWF moderate · GFS light`, in the order the agreement lists models. */
    fun perModel(
        byModel: Map<String, AgreementValue>,
        order: List<String>,
        layerId: String,
        shortName: (String) -> String,
    ): String = order.mapNotNull { m -> byModel[m]?.let { "${shortName(m)} ${value(it, layerId)}" } }
        .joinToString(" · ")

    fun interval(altitudeFt: Double, point: AgreementBandPoint?): AgreementInterval? =
        point?.intervals?.firstOrNull { altitudeFt >= it.baseFt && altitudeFt <= it.topFt }

    /** The readout chips at a cursor: the server's cell, then each model's value. */
    fun chips(
        agreement: CompareAgreement,
        layer: CompareLayer,
        pointIndex: Int,
        altitudeFt: Double?,
        shortName: (String) -> String,
    ): List<String> = when (layer.kind) {
        CompareLayer.Kind.BAND -> {
            val points = agreement.bands[layer.id].orEmpty()
            val point = points.firstOrNull { it.pointIndex == pointIndex } ?: points.getOrNull(pointIndex)
            if (point == null) {
                emptyList()
            } else {
                val out = mutableListOf<String>()
                val iv = altitudeFt?.let { interval(it, point) }
                val byModel = point.byModel
                if (iv != null) {
                    out += "${layer.name}: ${summary(iv, layer.id)}"
                    out += perModel(iv.byModel, agreement.models, layer.id, shortName)
                } else if (byModel != null) {
                    // Convection outside a tower: still each model's own risk here.
                    out += perModel(byModel.mapValues { AgreementValue.Label(it.value) }, agreement.models, layer.id, shortName)
                } else {
                    out += "${layer.name}: none of ${point.withData}"
                }
                if (point.noData.isNotEmpty()) out += "No data: " + point.noData.joinToString(", ") { shortName(it) }
                out.filter { it.isNotEmpty() }
            }
        }
        CompareLayer.Kind.LINE -> {
            val points = agreement.lines[layer.id].orEmpty()
            val p = points.firstOrNull { it.pointIndex == pointIndex } ?: points.getOrNull(pointIndex)
            val lo = p?.minFt
            val hi = p?.maxFt
            val mean = p?.meanFt
            if (p == null || p.withData <= 0 || lo == null || hi == null || mean == null) {
                emptyList()
            } else {
                val models = if (p.withData == 1) "1 model" else "${p.withData} models"
                listOf("${layer.name}: ${altitude(lo)}–${altitude(hi)}, mean ${grouped(mean)} ft ($models)")
            }
        }
    }

    fun altitude(ft: Double): String =
        if (ft >= 10000) "FL${(ft / 100).roundToInt()}" else "${grouped(ft)} ft"

    private fun grouped(ft: Double): String = String.format(Locale.US, "%,d", ft.roundToInt())

    /** What the chart says instead of a picture, or null while there is one. */
    fun emptyMessage(status: CompareStatus, subset: Boolean = false): String? = when (status) {
        CompareStatus.READY -> null
        CompareStatus.IDLE, CompareStatus.LOADING -> "Loading model agreement…"
        CompareStatus.UNAVAILABLE -> "Model agreement is not available for this briefing"
        // Only the default set is in the offline bundle (#1046).
        CompareStatus.OFFLINE ->
            if (subset) "Needs a connection to compare this set" else "Needs a connection to compare models"
        CompareStatus.ERROR -> "Model agreement could not be loaded"
    }
}

enum class CompareStatus {
    IDLE,
    LOADING,
    READY,
    /** The pack has no agreement (404): an old pack, or no route analyses. */
    UNAVAILABLE,
    /** No connection and nothing cached for this model set. */
    OFFLINE,
    ERROR,
}
