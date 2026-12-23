package aero.flyfun.weather.model.atmos3d

import aero.flyfun.weather.model.IsoTime
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlin.math.abs

/*
 * Manifest, step choice and step cache of the 3D Synoptic view (#1088, port of the web's
 * `loader.ts`). The phones open the scene from the forecast map, so the choice is by valid time:
 * the newest 3D run with a step at that valid time, never a neighbouring hour.
 */

@Serializable
data class Atmos3DStepEntry(
    val hour: Int = 0,
    val valid: String = "",
    val file: String = "",
    val bytes: Long? = null,
)

@Serializable
data class Atmos3DRunFronts(
    val status: String = "",
    val hewson: String? = null,
    val gate: String = "",
)

@Serializable
data class Atmos3DRun(
    val format: Int = 1,
    val model: String = "",
    val init: String = "",
    @SerialName("built_at") val builtAt: String? = null,
    val levels: List<Int> = emptyList(),
    val fronts: Atmos3DRunFronts? = null,
    val steps: List<Atmos3DStepEntry> = emptyList(),
)

@Serializable
data class Atmos3DManifest(
    val model: String = "",
    val runs: List<Atmos3DRun> = emptyList(),
)

/** The 3D model drawn for a forecast-map model token: ICON for `icon`, else ECMWF (web `atmos3dModel`). */
fun atmos3dModel(pickerModel: String?): String = if (pickerModel == "icon") "icon" else "ecmwf"

sealed interface Atmos3DStepChoice {
    data class Step(val run: Atmos3DRun, val step: Atmos3DStepEntry) : Atmos3DStepChoice
    data class None(val reason: String) : Atmos3DStepChoice
}

/** Newest run first. */
fun Atmos3DManifest.runsNewestFirst(): List<Atmos3DRun> =
    runs.sortedByDescending { IsoTime.parseEpochMs(it.init) ?: Long.MIN_VALUE }

/**
 * The newest 3D run with a step after +0 h at [validMs] (the forecast map's valid time), so a valid
 * time on the newest run's init is drawn from an older run at that exact hour. +0 h has no rain
 * rate, so no CBs or precipitation, which reads as a broken view; only when no run has a later
 * step there does +0 h move to that run's first later step.
 */
fun chooseStepAtValid(manifest: Atmos3DManifest?, validMs: Long): Atmos3DStepChoice {
    val runs = manifest?.runsNewestFirst().orEmpty()
    if (runs.isEmpty()) return Atmos3DStepChoice.None("No 3D snapshot on the server yet.")
    // A step after +0 h at this exact time, from the newest run that has one (+0 h has no rain
    // rate and is not in the picker): a valid time on the newest run's init comes from an older run.
    for (run in runs) {
        val step = run.steps.firstOrNull { it.hour > 0 && IsoTime.parseEpochMs(it.valid) == validMs } ?: continue
        return Atmos3DStepChoice.Step(run, step)
    }
    // Only +0 h covers it: that run's first later step.
    for (run in runs) {
        if (run.steps.none { it.hour == 0 && IsoTime.parseEpochMs(it.valid) == validMs }) continue
        val next = run.steps.filter { it.hour > 0 }.minByOrNull { it.hour } ?: continue
        return Atmos3DStepChoice.Step(run, next)
    }
    return Atmos3DStepChoice.None(
        "No 3D snapshot covers this valid time (ECMWF and ICON-EU, kept runs, every 3 h to +117 h).",
    )
}

/**
 * The web's step choice for a Synoptic link (`syn.model`, `syn.init`, `syn.hour`): the same run
 * at the link's hour when the 3D model matches, else the newest run with a step at its valid
 * time; with no init, the newest run at that hour. Never a neighbouring hour.
 */
fun chooseStepForLink(manifest: Atmos3DManifest?, linkModel: String, linkInit: String?, linkHour: Int): Atmos3DStepChoice {
    val runs = manifest?.runsNewestFirst().orEmpty()
    if (runs.isEmpty()) return Atmos3DStepChoice.None("No 3D snapshot on the server yet.")
    val initMs = linkInit?.let { IsoTime.parseEpochMs(it) }
    if (initMs == null) {
        val run = runs[0]
        val step = run.steps.firstOrNull { it.hour == linkHour && it.hour > 0 } ?: run.pickerSteps().firstOrNull()
        return if (step != null) Atmos3DStepChoice.Step(run, step) else Atmos3DStepChoice.None("The 3D run has no step at +$linkHour h.")
    }
    if (linkModel == manifest?.model) {
        val same = runs.firstOrNull { IsoTime.parseEpochMs(it.init) == initMs }
        val step = same?.steps?.firstOrNull { it.hour == linkHour && it.hour > 0 }
        if (same != null && step != null) return Atmos3DStepChoice.Step(same, step)
    }
    return chooseStepAtValid(manifest, initMs + linkHour * 3_600_000L)
}

/** A step this close to a flight's departure covers it (server `COVER_WINDOW_S`). */
const val COVER_WINDOW_MS: Long = 5_400_000L

/**
 * The run and step a flight's route view opens on (#1142): the newest run with a step after +0 h
 * within [COVER_WINDOW_MS] of departure, on its step nearest departure (a tie goes to the earlier
 * step). For a past flight that is the last kept run before it left; null when no kept run
 * covers it. One rule with the server (`atmos3d.departure_step`) and the web (`departureStep`);
 * the shared route fixture's `departure` cases hold them to it.
 */
fun chooseStepNearDeparture(manifest: Atmos3DManifest?, departureMs: Long): Atmos3DStepChoice.Step? {
    for (run in manifest?.runsNewestFirst().orEmpty()) {
        var best: Atmos3DStepEntry? = null
        var bestGap = Long.MAX_VALUE
        var bestValid = Long.MAX_VALUE
        for (step in run.steps) {
            if (step.hour <= 0) continue
            val v = IsoTime.parseEpochMs(step.valid) ?: continue
            val gap = abs(v - departureMs)
            if (gap > COVER_WINDOW_MS) continue
            if (gap < bestGap || (gap == bestGap && v < bestValid)) {
                best = step
                bestGap = gap
                bestValid = v
            }
        }
        if (best != null) return Atmos3DStepChoice.Step(run, best)
    }
    return null
}

/** The steps the 3D step picker offers for a run: every step after +0 h. */
fun Atmos3DRun.pickerSteps(): List<Atmos3DStepEntry> = steps.filter { it.hour > 0 }.sortedBy { it.hour }

/** Small LRU (decoded steps are ~1.3 MB of floats each): the web keeps 4. */
class Atmos3DLru<V>(private val capacity: Int = 4) {
    private val map = LinkedHashMap<String, V>(capacity + 1, 0.75f, true)

    @Synchronized
    fun get(key: String): V? = map[key]

    @Synchronized
    fun put(key: String, value: V) {
        map[key] = value
        while (map.size > capacity) map.remove(map.keys.first())
    }

    @Synchronized
    fun contains(key: String): Boolean = map.containsKey(key)

    val size: Int @Synchronized get() = map.size

    companion object {
        fun key(run: Atmos3DRun, hour: Int): String = "${run.model}|${run.init}|$hour"
    }
}

@Serializable
/** A web Synoptic link in 3D mode (`maps.html?tab=synoptic&syn.mode=3d`), opened in the app's 3D view. */
data class Atmos3DLink(
    val model: String,
    val init: String?,
    val hour: Int,
    val settings: A3DSettings,
    /** A flight's route drawn in the scene (#1089, `syn.route`), or null. */
    val route: A3DRouteRef? = null,
) {
    companion object {
        /**
         * From the link's query; null unless it asks for the 3D mode. With a route (`syn.route`)
         * the pressure dip is off unless `syn.l3d` names it (web `synRouteDipOff`).
         */
        fun fromQuery(value: (String) -> String?): Atmos3DLink? {
            if (value("syn.mode") != "3d") return null
            val l3d = value("syn.l3d")
            var settings = A3DSettings.fromLink(
                l3d, value("syn.wind3d")?.toIntOrNull(),
                value("syn.cloud3d")?.toIntOrNull(), value("syn.vex")?.toIntOrNull(),
            )
            val route = A3DRouteRef.fromToken(value("syn.route"))
            val namesDip = l3d.orEmpty().split(",").any { it.trim().trim('+', '-') == A3DLayer.DIP.key }
            if (route != null && !namesDip) settings = settings.copy(layers = settings.layers - A3DLayer.DIP)
            return Atmos3DLink(
                model = atmos3dModel(value("syn.model")),
                init = value("syn.init")?.takeIf { IsoTime.parseEpochMs(it) != null },
                hour = value("syn.hour")?.toIntOrNull() ?: 0,
                settings = settings,
                route = route,
            )
        }
    }
}
