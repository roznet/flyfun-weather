package aero.flyfun.weather.model.atmos3d

import kotlinx.serialization.Serializable

/*
 * Layer switches and choices of the 3D Synoptic view (#1088): the web's `state.ts`, same keys,
 * same defaults, same labels, so a pilot moving between clients finds the same scene.
 */

enum class A3DLayer(val key: String, val label: String, val default: Boolean) {
    TERRAIN("terrain", "Terrain", true),
    ISOBARS("isobars", "Isobars", true),
    CENTRES("centres", "H / L", true),
    FRONTS("fronts", "Fronts (exp.)", true),
    CLOUDS("clouds", "Cloud", true),
    CELLS("cells", "Show cells", false),
    CONVECTION("convection", "Convection", true),
    FREEZING("freezing", "0 °C level", false),
    M10("m10", "−10 °C level", false),
    ICING("icing", "Icing proxy", false),
    PRECIP("precip", "Precip", true),
    AIRPORTS("airports", "Airports", true),
    DIP("dip", "Pressure dip", true),
    ;

    companion object {
        fun byKey(key: String): A3DLayer? = entries.firstOrNull { it.key == key }
    }
}

@Serializable
data class A3DSettings(
    val layers: Set<A3DLayer> = A3DLayer.entries.filter { it.default }.toSet(),
    /** Wind ribbon level, hPa; 0 = off. */
    val wind: Int = DEFAULT_WIND,
    /** Cloud puff threshold, %. */
    val cloudMin: Int = DEFAULT_CLOUD_MIN,
    /** Vertical exaggeration. */
    val vex: Int = DEFAULT_VEX,
) {
    fun on(layer: A3DLayer): Boolean = layer in layers

    fun toggled(layer: A3DLayer): A3DSettings = copy(layers = if (on(layer)) layers - layer else layers + layer)

    /** Overrides of the defaults, the web's `syn.l3d` ("precip,-fronts"); "" when none. */
    fun layerOverrides(): String = A3DLayer.entries.filter { on(it) != it.default }
        .joinToString(",") { if (on(it)) it.key else "-${it.key}" }

    companion object {
        /** "precip,-fronts" -> layer set. Unknown names are ignored (web `parseLayerOverrides`). */
        fun parseLayerOverrides(raw: String?): Set<A3DLayer> {
            val out = A3DLayer.entries.filter { it.default }.toMutableSet()
            for (tok in raw.orEmpty().split(",")) {
                val t = tok.trim()
                if (t.isEmpty()) continue
                val layer = A3DLayer.byKey(t.removePrefix("-").removePrefix("+")) ?: continue
                if (t.startsWith("-")) out -= layer else out += layer
            }
            return out
        }

        /** Settings from a Synoptic link's `syn.l3d`, `syn.wind3d`, `syn.cloud3d`, `syn.vex`; bad values keep the defaults. */
        fun fromLink(l3d: String?, wind: Int?, cloud: Int?, vex: Int?) = A3DSettings(
            layers = parseLayerOverrides(l3d),
            wind = wind?.takeIf { it in WIND_CHOICES } ?: DEFAULT_WIND,
            cloudMin = cloud?.takeIf { it in CLOUD_CHOICES } ?: DEFAULT_CLOUD_MIN,
            vex = vex?.takeIf { it in VEX_CHOICES } ?: DEFAULT_VEX,
        )

        val WIND_CHOICES = listOf(0, 925, 850, 700, 500, 300, 250)
        const val DEFAULT_WIND = 850
        val CLOUD_CHOICES = listOf(30, 50, 70, 90)
        const val DEFAULT_CLOUD_MIN = 50
        val VEX_CHOICES = listOf(30, 60, 120)
        const val DEFAULT_VEX = 60

        /**
         * Flight level of a pressure surface: pressure altitude on 1013.25 hPa, so each level is
         * always the same FL whatever the day's weather (web `LEVEL_FL`).
         */
        val LEVEL_FL = mapOf(925 to 25, 850 to 50, 700 to 100, 500 to 180, 300 to 300, 250 to 340)

        /** "Wind FL50 (850 hPa)", or "Wind off" for 0. */
        fun windLabel(hpa: Int): String {
            if (hpa == 0) return "Wind off"
            val fl = LEVEL_FL[hpa] ?: return "Wind $hpa hPa"
            return "Wind FL$fl ($hpa hPa)"
        }
    }
}
