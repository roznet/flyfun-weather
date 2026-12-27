package aero.flyfun.weather.model.viz

data class EmulationPreset(
    val id: String,
    val label: String,
    val themeId: String,
    val cloudStyle: CloudStyle,
    val enabledLayers: Map<String, Boolean>,
)

data class AdvisoryPreset(
    val id: String,
    val label: String,
    val caption: String,
    val interpretation: String,
    val groups: List<String>,
    val lines: List<String>,
    val routeGraphLeft: String? = null,
    val routeGraphRight: String? = null,
    /**
     * Groups turned on WHOLE, every layer in them (#1139: Observed takes all of
     * `conditions`, so a new observed layer joins without a hand-kept list).
     */
    val allOfGroups: List<String> = emptyList(),
    val skewtOverlays: List<String> = emptyList(),
    val skewtPrimaryVar: String = "hw_xw",
    val description: String = caption,
)

data class GradedMethods(
    val cloudExtent: String = "nwp",
    val cloudScale: String = "coverage",
    /** Mirrors `ENGINE_METHOD_DEFAULTS["icing_method"]` in the Python backend (#1154). */
    val icing: String = "sfip_nwp",
    val convective: String = "nwp",
)

/**
 * Cross-section layer registry, family mappings, emulation presets, and focus presets.
 *
 * SYNC: Kept in lockstep with `web/ts/visualization/cross-section/advisory-presets.ts`
 * (focus presets) and `web/ts/visualization/cross-section/layer-registry.ts`
 * (PREFERRED_METHOD_LAYER / METHOD_GROUPS). `Overview` (id `basic`) shows one layer per
 * method group on its preferred method; for convection that is NWP
 * (`nwp-convective-bg`, Web's default-on layer), and `NwpFallback` swaps in Thermo
 * where the model has no native convective field. iOS `CrossSectionPresets.swift`
 * (`methodGroups`) and `LayerFamily.swift` follow the same model.
 */
object CrossSectionPresets {

    val ALL_LAYERS: List<CrossSectionLayerDef> = listOf(
        // 1. Background / day-night
        CrossSectionLayerDef("day-night", "Day / Night Shading", "reference", false, "Solar elevation day, twilight & night background tint."),
        // 2. Terrain
        CrossSectionLayerDef("terrain", "Terrain Profile", "terrain", true, "Route terrain elevation profile in feet MSL."),
        // 3. Clouds (mutually exclusive)
        CrossSectionLayerDef("clouds", "Cloud Layers (DD)", "clouds", false, "Sounding dewpoint-depression derived cloud bands."),
        CrossSectionLayerDef("clouds-nwp", "Cloud Layers (NWP)", "clouds", true, "Model native cloud-fraction bands."),
        CrossSectionLayerDef("clouds-icing", "Icing Regime Clouds (DD)", "clouds", false, "DD clouds colored by temperature regime."),
        CrossSectionLayerDef("clouds-icing-nwp", "Icing Regime Clouds (NWP)", "clouds", false, "NWP clouds colored by temperature regime."),
        CrossSectionLayerDef("clouds-diag", "Cloud Diagnostics (DD)", "clouds", false, "Low / Mid / High diagnostic cloud bands (DD)."),
        CrossSectionLayerDef("clouds-diag-nwp", "Cloud Diagnostics (NWP)", "clouds", false, "Low / Mid / High diagnostic cloud bands (NWP)."),
        CrossSectionLayerDef("clouds-band", "NWP Cloud Bands (DD)", "clouds", false, "Continuous DD cloud band profile."),
        CrossSectionLayerDef("clouds-band-nwp", "NWP Cloud Bands (NWP)", "clouds", false, "Continuous NWP cloud band profile."),
        // 4. Icing (mutually exclusive except SLD)
        CrossSectionLayerDef("icing", "Icing (Ogimet-DD)", "icing", false, "Ogimet icing index using sounding dewpoint depression."),
        CrossSectionLayerDef("icing-ogimet-nwp", "Icing (Ogimet-NWP)", "icing", false, "Ogimet icing index gated by NWP cloud fraction."),
        CrossSectionLayerDef("icing-sfip", "Icing (SFIP)", "icing", true, "Simplified Forecast Icing Potential (SFIP)."),
        CrossSectionLayerDef("icing-ieng", "Icing (IENG)", "icing", false, "IENG icing index from sounding profile."),
        CrossSectionLayerDef("sld", "SLD Zones", "icing", false, "Supercooled Large Droplet warm-nose hazard zones."),
        // 5. Turbulence
        CrossSectionLayerDef("cat", "Clear Air Turbulence (CAT)", "turbulence", true, "Richardson-number vertical wind shear turbulence."),
        CrossSectionLayerDef("inversions", "Temperature Inversions", "stability", false, "Stable temperature inversion layers."),
        CrossSectionLayerDef("vertical-motion", "Vertical Motion", "turbulence", false, "Synoptic vertical velocity / E-Shear layers."),
        // 6. Convection (mutually exclusive)
        CrossSectionLayerDef("convective", "Convective Risk (Thermo)", "convection", false, "Thermodynamic CAPE / LFC-to-EL convective towers."),
        CrossSectionLayerDef("convective-nwp", "Convective Clouds (NWP)", "convection", true, "Model parameterized convective cloud column."),
        // 7. Levels & Stability Lines
        CrossSectionLayerDef("cruise", "Cruise Altitude", "reference", true, "Planned cruise altitude and flight ceiling reference line."),
        CrossSectionLayerDef("freezing", "0°C Freezing Level", "temperature", true, "0°C isotherm altitude along the route."),
        CrossSectionLayerDef("minus-10", "-10°C Isotherm", "temperature", false, "-10°C prime dendritic icing growth isotherm."),
        CrossSectionLayerDef("minus-20", "-20°C Isotherm", "temperature", false, "-20°C upper icing boundary isotherm."),
        CrossSectionLayerDef("lcl", "LCL (Cloud Base)", "stability", false, "Lifted Condensation Level (convective cloud base)."),
        CrossSectionLayerDef("ceiling", "DD Ceiling", "temperature", false, "Sounding dewpoint-depression BKN/OVC ceiling."),
        CrossSectionLayerDef("ceiling-nwp", "NWP Ceiling", "temperature", false, "Model NWP diagnostic ceiling altitude."),
        CrossSectionLayerDef("lfc", "LFC (Free Convection)", "stability", false, "Level of Free Convection."),
        CrossSectionLayerDef("el", "EL (Equilibrium Level)", "stability", false, "Convective Equilibrium Level (anvil top)."),
        // 8. Observed / Overlays
        CrossSectionLayerDef("current-conditions", "Airport", "conditions", false, "Each METAR as a column outlined in its flight category, with the reported cloud bases inside, and active SIGMET boxes."),
        CrossSectionLayerDef("observed-surface", "Observed radar & lightning", "conditions", false, "Peak radar echo on a strip along the ground and lightning ticks above it. Hatched: the radar does not see there."),
        CrossSectionLayerDef("observed-radar", "Radar heights", "conditions", false, "Observed rain and storm heights from the radars' volume scans (live window only). Grey: no radar sees there."),
        CrossSectionLayerDef("observed-tops", "Observed cloud tops", "conditions", true, "Satellite cloud-top heights: ruled bands by share of the sky, a cap at the highest top. Hatched at the top: no satellite coverage."),
        CrossSectionLayerDef("fronts", "Air-mass boundary", "stability", false, "Model air-mass boundary (thermal front) markers."),
    )

    /**
     * Bidirectional alias mapping between web canonical layer IDs and iOS/Android band IDs.
     */
    val CANONICAL_TO_ALIAS: Map<String, List<String>> = mapOf(
        "clouds-nwp" to listOf("nwp-cloud-bands", "soft-nwp-clouds", "square-nwp-clouds", "soft-nwp-cloud-bands", "square-nwp-cloud-bands"),
        "clouds" to listOf("dd-cloud-bands", "cloud-bands", "soft-dd-clouds", "square-dd-clouds", "soft-cloud-bands", "square-cloud-bands"),
        "icing-ogimet-nwp" to listOf("icing-ogimet-nwp-bands"),
        "icing" to listOf("icing-bands"),
        "icing-sfip" to listOf("sfip-bands"),
        "icing-ieng" to listOf("ieng-icing-bands"),
        "sld" to listOf("sld-bands"),
        "cat" to listOf("cat-bands"),
        "vertical-motion" to listOf("e-shear-bands", "e-shear"),
        "inversions" to listOf("inversion-bands"),
        "convective" to listOf("thermo-convective-bg"),
        "convective-nwp" to listOf("nwp-convective-bg"),
        "freezing" to listOf("freezing-level"),
        "minus-10" to listOf("minus-10c"),
        "minus-20" to listOf("minus-20c"),
        "cruise" to listOf("cruise-altitude", "reference-lines", "ceiling-line"),
        "fronts" to listOf("fronts-markers"),
        "day-night" to listOf("night-shading"),
    )

    val ALIAS_TO_CANONICAL: Map<String, String> = buildMap {
        for ((canonical, aliases) in CANONICAL_TO_ALIAS) {
            for (alias in aliases) {
                put(alias, canonical)
            }
        }
    }

    fun normalizeLayerId(layerId: String): String =
        ALIAS_TO_CANONICAL[layerId] ?: layerId

    fun syncLayerAliases(layers: Map<String, Boolean>): Map<String, Boolean> {
        val out = layers.toMutableMap()
        for ((canonical, aliases) in CANONICAL_TO_ALIAS) {
            val active = out[canonical] == true || aliases.any { out[it] == true }
            if (canonical in out || aliases.any { it in out }) {
                out[canonical] = active
                for (alias in aliases) {
                    out[alias] = active
                }
            }
        }
        return out
    }

    val MUTUALLY_EXCLUSIVE_GROUPS: Map<String, Set<String>> = mapOf(
        "clouds" to setOf(
            "clouds", "clouds-nwp",
            "clouds-icing", "clouds-icing-nwp",
            "clouds-diag", "clouds-diag-nwp",
            "clouds-band", "clouds-band-nwp",
            "nwp-cloud-bands", "soft-nwp-clouds", "square-nwp-clouds", "soft-nwp-cloud-bands", "square-nwp-cloud-bands",
            "dd-cloud-bands", "cloud-bands", "soft-dd-clouds", "square-dd-clouds", "soft-cloud-bands", "square-cloud-bands",
        ),
        "icing" to setOf(
            "icing", "icing-ogimet-nwp", "icing-sfip", "icing-ieng",
            "icing-bands", "icing-ogimet-nwp-bands", "sfip-bands", "ieng-icing-bands",
        ),
        "convection" to setOf(
            "convective", "convective-nwp",
            "thermo-convective-bg", "nwp-convective-bg",
        ),
    )

    val CLOUD_LAYER_BY_AXES: Map<String, Map<String, String>> = mapOf(
        "dd" to mapOf(
            "coverage" to "clouds",
            "icing" to "clouds-icing",
            "diag" to "clouds-diag",
            "band" to "clouds-band",
        ),
        "nwp" to mapOf(
            "coverage" to "clouds-nwp",
            "icing" to "clouds-icing-nwp",
            "diag" to "clouds-diag-nwp",
            "band" to "clouds-band-nwp",
        ),
    )

    val PREFERRED_METHOD_LAYER: Map<String, String> = mapOf(
        "clouds" to "clouds-nwp",
        "icing" to "icing-sfip",
        "convection" to "convective-nwp",
        "turbulence" to "cat",
    )

    fun defaultEnabledLayers(): Map<String, Boolean> =
        syncLayerAliases(ALL_LAYERS.associate { it.id to it.defaultEnabled })

    fun deriveGradedMethods(enabledLayers: Map<String, Boolean>): GradedMethods {
        var cloudExtent = "nwp"
        var cloudScale = "coverage"
        for ((extent, scaleMap) in CLOUD_LAYER_BY_AXES) {
            for ((scale, layerId) in scaleMap) {
                if (enabledLayers[layerId] == true) {
                    cloudExtent = extent
                    cloudScale = scale
                }
            }
        }
        val icing = when {
            enabledLayers["icing"] == true -> "ogimet_dd"
            enabledLayers["icing-ogimet-nwp"] == true -> "ogimet_nwp"
            enabledLayers["icing-ieng"] == true -> "ieng_nwp"
            else -> "sfip_nwp"
        }
        val convective = if (enabledLayers["convective"] == true && enabledLayers["convective-nwp"] != true) "thermo" else "nwp"
        return GradedMethods(
            cloudExtent = cloudExtent,
            cloudScale = cloudScale,
            icing = icing,
            convective = convective,
        )
    }

    val LEVEL_LAYER_IDS: Set<String> = setOf("freezing", "minus-10", "minus-20", "cruise", "ceiling", "ceiling-nwp")
    // The air-mass boundary (`fronts`) is a model diagnostic, not an observation,
    // so it sits under Stability, matching the web bar.
    val STABILITY_LAYER_IDS: Set<String> = setOf("lcl", "lfc", "el", "inversions", "fronts")
    val OBSERVED_LAYER_IDS: Set<String> = setOf("current-conditions", "observed-surface", "observed-radar", "observed-tops", "day-night")

    fun familyLayerIds(family: LayerFamily): Set<String> = when (family) {
        LayerFamily.CLOUDS -> MUTUALLY_EXCLUSIVE_GROUPS["clouds"].orEmpty()
        LayerFamily.ICING -> MUTUALLY_EXCLUSIVE_GROUPS["icing"].orEmpty() + setOf("sld", "sld-bands")
        LayerFamily.TURBULENCE -> setOf("cat", "vertical-motion", "cat-bands", "e-shear-bands", "e-shear")
        LayerFamily.CONVECTION -> MUTUALLY_EXCLUSIVE_GROUPS["convection"].orEmpty()
        LayerFamily.LEVELS -> LEVEL_LAYER_IDS + setOf("freezing-level", "minus-10c", "minus-20c", "cruise-altitude")
        LayerFamily.STABILITY -> STABILITY_LAYER_IDS + setOf("inversion-bands", "fronts-markers")
        LayerFamily.OBSERVED -> OBSERVED_LAYER_IDS + setOf("night-shading")
    }

    fun getCompactLayerOverrides(
        family: LayerFamily,
        currentlyEnabled: Map<String, Boolean>,
        preferredMethods: GradedMethods = deriveGradedMethods(currentlyEnabled),
    ): Map<String, Boolean> {
        val next = currentlyEnabled.toMutableMap()
        val isFamilyActive = isFamilyEnabled(family, currentlyEnabled)
        when (family) {
            LayerFamily.CLOUDS -> {
                for (id in familyLayerIds(LayerFamily.CLOUDS)) {
                    next[id] = false
                }
                if (!isFamilyActive) {
                    val target = CLOUD_LAYER_BY_AXES[preferredMethods.cloudExtent]?.get(preferredMethods.cloudScale)
                        ?: PREFERRED_METHOD_LAYER["clouds"]
                        ?: "clouds-nwp"
                    next[target] = true
                }
            }
            LayerFamily.ICING -> {
                for (id in familyLayerIds(LayerFamily.ICING)) {
                    next[id] = false
                }
                if (!isFamilyActive) {
                    val target = when (preferredMethods.icing) {
                        "ogimet_dd" -> "icing"
                        "ogimet_nwp" -> "icing-ogimet-nwp"
                        "ieng_nwp" -> "icing-ieng"
                        else -> "icing-sfip"
                    }
                    next[target] = true
                }
            }
            LayerFamily.TURBULENCE -> {
                val active = !isFamilyActive
                next["cat"] = active
                if (!active) next["vertical-motion"] = false
            }
            LayerFamily.CONVECTION -> {
                for (id in familyLayerIds(LayerFamily.CONVECTION)) {
                    next[id] = false
                }
                if (!isFamilyActive) {
                    val target = if (preferredMethods.convective == "thermo") "convective" else "convective-nwp"
                    next[target] = true
                }
            }
            LayerFamily.LEVELS -> {
                if (isFamilyActive) {
                    for (id in LEVEL_LAYER_IDS) next[id] = false
                } else {
                    next["freezing"] = true
                    next["minus-10"] = true
                    next["minus-20"] = true
                    next["cruise"] = true
                }
            }
            LayerFamily.STABILITY -> {
                if (isFamilyActive) {
                    for (id in familyLayerIds(LayerFamily.STABILITY)) next[id] = false
                } else {
                    next["lcl"] = true
                    next["lfc"] = true
                    next["el"] = true
                }
            }
            LayerFamily.OBSERVED -> {
                if (isFamilyActive) {
                    for (id in familyLayerIds(LayerFamily.OBSERVED)) next[id] = false
                } else {
                    for (layer in ALL_LAYERS) if (layer.group == OBSERVED_GROUP) next[layer.id] = true
                    next["day-night"] = true
                }
            }
        }
        return syncLayerAliases(next)
    }

    fun isFamilyEnabled(family: LayerFamily, enabled: Map<String, Boolean>): Boolean =
        familyLayerIds(family).any { enabled[it] == true }

    val GRAMET = EmulationPreset(
        id = "gramet",
        label = "GRAMET",
        themeId = "gramet",
        cloudStyle = CloudStyle.NATURAL,
        enabledLayers = syncLayerAliases(
            ALL_LAYERS.associate { it.id to false }.toMutableMap().apply {
                this["day-night"] = true
                this["terrain"] = true
                this["clouds-nwp"] = true
                this["icing-ogimet-nwp"] = true
                this["cat"] = true
                this["convective-nwp"] = true
                this["cruise"] = true
                this["freezing"] = true
            }
        ),
    )

    val WINDY = EmulationPreset(
        id = "windy",
        label = "Windy",
        themeId = "windy",
        cloudStyle = CloudStyle.NATURAL,
        enabledLayers = syncLayerAliases(
            ALL_LAYERS.associate { it.id to false }.toMutableMap().apply {
                this["day-night"] = true
                this["terrain"] = true
                this["clouds-nwp"] = true
                this["cruise"] = true
                this["freezing"] = true
                this["ceiling-nwp"] = true
                this["current-conditions"] = true
            }
        ),
    )

    val FOREFLIGHT = EmulationPreset(
        id = "foreflight",
        label = "ForeFlight",
        themeId = "standard",
        cloudStyle = CloudStyle.SQUARE,
        enabledLayers = syncLayerAliases(
            ALL_LAYERS.associate { it.id to false }.toMutableMap().apply {
                this["day-night"] = true
                this["terrain"] = true
                this["clouds-nwp"] = true
                this["icing-ogimet-nwp"] = true
                this["cat"] = true
                this["cruise"] = true
                this["freezing"] = true
            }
        ),
    )

    val EMULATION_PRESETS: List<EmulationPreset> = listOf(GRAMET, WINDY, FOREFLIGHT)

    // Focus presets (#1139): SYNC with web `advisory-presets.ts` ADVISORY_PRESETS
    // (labels, captions, groups, lines, route graph) and iOS CrossSectionPresets.
    // Ids are the web's; layer ids are Android's canonical ones.

    /** Shown as "Overview" (#1139); the id stays `basic` so links and stored picks keep working. */
    val BASIC = AdvisoryPreset(
        id = "basic",
        label = "Overview",
        caption = "The forecast at a glance: cloud, icing, convection and turbulence, one of each on its default method.",
        interpretation = "The standard view: every hazard family shown once, using the method the briefing graded on, " +
            "so nothing is hidden and nothing is doubled up. Cloud bands sit where the model puts cloud; the icing, " +
            "convective and turbulence shading each come from a single index rather than several overlaid. The 0 °C " +
            "line is there to read the icing against. It shows the forecast only; the measured data is in the " +
            "Observed focus. Start here to see what is on the route at all, then switch to a hazard focus " +
            "(Icing / Clouds / Convective / Turbulence) to strip everything else away.",
        groups = listOf("clouds", "icing", "convection", "turbulence"),
        lines = listOf("freezing"),
        routeGraphLeft = "headwind",
        routeGraphRight = "precipitation",
        skewtOverlays = listOf("clouds-nwp", "icing-ogimet-nwp"),
        skewtPrimaryVar = "hw_xw",
    )

    val ICING = AdvisoryPreset(
        id = "icing",
        label = "Icing",
        caption = "Icing bands vs the 0 °C line and terrain: is there an ice-free descent?",
        interpretation = "Highlights airframe icing potential on the graded method, over the model clouds and against the 0 °C line.",
        groups = listOf("icing", "clouds"),
        lines = listOf("freezing"),
        routeGraphLeft = "temperature",
        routeGraphRight = "ceiling-nwp",
        skewtOverlays = listOf("icing-ogimet-nwp", "sld", "clouds-nwp"),
        skewtPrimaryVar = "temp_dewp",
    )

    val CLOUDS = AdvisoryPreset(
        id = "clouds",
        label = "Clouds",
        caption = "Cloud tops & coverage vs your cruise level.",
        interpretation = "Cloud bands on the graded method with the 0 °C line, to read tops and coverage against cruise.",
        groups = listOf("clouds"),
        lines = listOf("freezing"),
        routeGraphLeft = "cloud-cover",
        routeGraphRight = "ceiling-nwp",
        skewtOverlays = listOf("clouds-nwp", "clouds"),
        skewtPrimaryVar = "temp_dewp",
    )

    val CONVECTIVE = AdvisoryPreset(
        id = "convective",
        label = "Convective",
        caption = "Towers framed by LCL→LFC→EL and instability along route.",
        interpretation = "Shows convective columns on the graded method alongside the stability levels (LCL, LFC, EL) and the 0 / -10 / -20 °C lines.",
        groups = listOf("convection", "clouds"),
        lines = listOf("lcl", "lfc", "el", "freezing", "minus-10", "minus-20"),
        routeGraphLeft = "cape",
        routeGraphRight = "precipitation",
        skewtOverlays = listOf("convective", "parcel"),
        skewtPrimaryVar = "temp_dewp",
    )

    val TURBULENCE = AdvisoryPreset(
        id = "turbulence",
        label = "Turbulence",
        caption = "CAT/shear layers near cruise; terrain + wind for orographic risk.",
        interpretation = "Highlights Clear Air Turbulence (CAT) shear zones and temperature inversions near cruise.",
        groups = listOf("turbulence"),
        lines = listOf("inversions"),
        routeGraphLeft = "headwind",
        routeGraphRight = "crosswind",
        skewtOverlays = listOf("cat", "inversions"),
        skewtPrimaryVar = "wind_speed",
    )

    val VFR = AdvisoryPreset(
        id = "vfr",
        label = "VFR feasibility",
        caption = "VMC picture: clouds & obscuration vs cruise and airports.",
        interpretation = "Cloud bands and surface obscuration against cruise, with the 0 °C line.",
        groups = listOf("clouds"),
        lines = listOf("surface-obscuration-bands", "freezing"),
        routeGraphLeft = "precipitation",
        routeGraphRight = "ceiling-nwp",
        skewtOverlays = listOf("clouds-nwp"),
        skewtPrimaryVar = "hw_xw",
    )

    val IFR = AdvisoryPreset(
        id = "ifr",
        label = "IFR feasibility",
        caption = "IFR hazards: icing + convection + cloud along route.",
        interpretation = "IMC exposure: clouds, icing and embedded convection on the graded methods, with the 0 °C and -10 °C lines.",
        groups = listOf("icing", "convection", "clouds"),
        lines = listOf("freezing", "minus-10"),
        routeGraphLeft = "cape",
        routeGraphRight = "ceiling-nwp",
        skewtOverlays = listOf("clouds-nwp", "icing-ogimet-nwp"),
        skewtPrimaryVar = "hw_xw",
    )

    /** The group the Observed focus turns on whole, and whose data decides whether it is listed. */
    const val OBSERVED_GROUP = "conditions"

    val OBSERVED = AdvisoryPreset(
        id = "observed",
        label = "Observed",
        caption = "What was measured along the route (airports, rain, lightning, radar heights, satellite tops) over the model clouds.",
        interpretation = "Everything here was measured, not forecast, except the cloud bands and the 0 °C line, which are " +
            "the model's, so you can see where the two agree. Airport columns show each METAR: the outline is the " +
            "flight category, the grey bands the reported cloud bases (fading upwards: a METAR gives no tops). Rain " +
            "and lightning sit on the ground strip, radar heights show how tall the rain is, and satellite tops mark " +
            "the highest cloud. Each badge says how old its data is; hatching means no coverage there.",
        groups = listOf("clouds"),
        lines = listOf("freezing"),
        allOfGroups = listOf(OBSERVED_GROUP),
        routeGraphLeft = "observed-rain-rate",
        routeGraphRight = "observed-flash-rate",
    )

    /** Picker order, as web FOCUS_ORDER. */
    val ADVISORY_PRESETS: List<AdvisoryPreset> = listOf(
        BASIC, ICING, CLOUDS, CONVECTIVE, TURBULENCE, VFR, IFR, OBSERVED,
    )

    /** True when at least one layer of the Observed group has data (#1139). */
    fun hasObservedData(unavailable: Set<String>): Boolean =
        ALL_LAYERS.any { it.group == OBSERVED_GROUP && it.id !in unavailable }

    /**
     * Focuses to list in the picker: Observed only when the flight has observed
     * data, or while it is the active focus (so the picker never hides what is shown).
     */
    fun listedAdvisoryPresets(unavailable: Set<String>, activePresetId: String? = null): List<AdvisoryPreset> =
        if (hasObservedData(unavailable) || activePresetId == OBSERVED.id) ADVISORY_PRESETS
        else ADVISORY_PRESETS.filter { it.id != OBSERVED.id }

    /** advisory_id -> focus id (web ADVISORY_TO_PRESET). */
    val ADVISORY_TO_PRESET: Map<String, String> = mapOf(
        "aircraft_icing" to "icing",
        "icing_escape" to "icing",
        "fiki_icing" to "icing",
        "freezing_precip" to "icing",
        "cloud_top" to "clouds",
        "vmc_cruise" to "clouds",
        "convective" to "convective",
        "turbulence" to "turbulence",
        "mountain_wind" to "turbulence",
        "vfr_feasibility" to "vfr",
        "ifr_feasibility" to "ifr",
        // A visibility proxy: VFR's own graph is the precipitation trace (#375, #1139).
        "enroute_precip" to "vfr",
    )

    /** Extra lines per advisory, unioned with the focus (web ADVISORY_OVERRIDES). */
    val ADVISORY_EXTRA_LINES: Map<String, List<String>> = mapOf(
        "fiki_icing" to listOf("minus-10", "minus-20", "sld"),
        "aircraft_icing" to listOf("minus-10", "minus-20", "sld"),
        "freezing_precip" to listOf("sld"),
    )

    /**
     * Layer groups a focus resets OFF before turning on what it lists (#1139:
     * now including `conditions` and the air-mass boundary). Terrain, the cruise
     * line and night shading are the background and stay.
     */
    private val BACKGROUND_LAYER_IDS = setOf("terrain", "cruise", "day-night")

    /**
     * Turn a focus (or an advisory id, mapped through [ADVISORY_TO_PRESET]) into
     * layers. Strict (#1139): everything the focus does not list goes OFF,
     * conditions and fronts included; terrain and the cruise line are on, and
     * night shading keeps the state it had in [current].
     */
    fun resolveAdvisoryPreset(
        presetIdOrAdvisoryId: String,
        preferredMethods: GradedMethods = GradedMethods(),
        current: Map<String, Boolean> = emptyMap(),
    ): Map<String, Boolean> {
        val requested = presetIdOrAdvisoryId.lowercase()
        val normalizedId = ADVISORY_TO_PRESET[requested] ?: requested
        val preset = ADVISORY_PRESETS.firstOrNull { it.id == normalizedId } ?: BASIC

        val layers = ALL_LAYERS.filter { it.id !in BACKGROUND_LAYER_IDS }.associate { it.id to false }.toMutableMap()
        layers["terrain"] = true
        layers["cruise"] = true
        layers["day-night"] = current["day-night"] == true || current["night-shading"] == true

        for (group in preset.groups) {
            when (group) {
                "clouds" -> {
                    layers[CLOUD_LAYER_BY_AXES[preferredMethods.cloudExtent]?.get(preferredMethods.cloudScale) ?: "clouds-nwp"] = true
                }
                "icing" -> {
                    val icingLayer = when (preferredMethods.icing) {
                        "ogimet_dd" -> "icing"
                        "ogimet_nwp" -> "icing-ogimet-nwp"
                        "ieng_nwp" -> "icing-ieng"
                        else -> "icing-sfip"
                    }
                    layers[icingLayer] = true
                }
                "turbulence" -> layers["cat"] = true
                "convection" -> {
                    layers[if (preferredMethods.convective == "thermo") "convective" else "convective-nwp"] = true
                }
            }
        }
        for (lineId in preset.lines + ADVISORY_EXTRA_LINES[requested].orEmpty()) {
            layers[lineId] = true
        }
        for (group in preset.allOfGroups) {
            for (layer in ALL_LAYERS) if (layer.group == group) layers[layer.id] = true
        }
        return syncLayerAliases(layers)
    }
}
