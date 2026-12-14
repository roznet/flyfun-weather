package aero.flyfun.weather.viewmodel

import aero.flyfun.weather.data.MapsApi
import aero.flyfun.weather.model.AppClock
import aero.flyfun.weather.model.IsoTime
import aero.flyfun.weather.model.atmos3d.A3DAirportDot
import aero.flyfun.weather.model.atmos3d.A3DBasemap
import aero.flyfun.weather.model.atmos3d.A3DBuiltScene
import aero.flyfun.weather.model.atmos3d.A3DLayer
import aero.flyfun.weather.model.atmos3d.A3DLegend
import aero.flyfun.weather.model.atmos3d.A3DRoute
import aero.flyfun.weather.model.atmos3d.A3DRoute3D
import aero.flyfun.weather.model.atmos3d.A3DRouteRef
import aero.flyfun.weather.model.atmos3d.A3DSceneBuilder
import aero.flyfun.weather.model.atmos3d.A3DSettings
import aero.flyfun.weather.model.atmos3d.A3DStepData
import aero.flyfun.weather.model.atmos3d.Atmos3DLink
import aero.flyfun.weather.model.atmos3d.Atmos3DLru
import aero.flyfun.weather.model.atmos3d.Atmos3DManifest
import aero.flyfun.weather.model.atmos3d.Atmos3DRun
import aero.flyfun.weather.model.atmos3d.Atmos3DStepChoice
import aero.flyfun.weather.model.atmos3d.Atmos3DStepEntry
import aero.flyfun.weather.model.atmos3d.chooseStepAtValid
import aero.flyfun.weather.model.atmos3d.chooseStepForLink
import aero.flyfun.weather.model.atmos3d.chooseStepNearDeparture
import aero.flyfun.weather.model.atmos3d.decodeA3D
import aero.flyfun.weather.model.atmos3d.pickerSteps
import android.util.Log
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Where the 3D view opens: from the forecast map (valid time + model), from a Synoptic link, or
 * from a flight's cross-section with its route (#1089).
 */
sealed interface Atmos3DOpen {
    val model: String

    /** The flight drawn in the scene, if any. */
    val routeRef: A3DRouteRef? get() = null

    data class AtValid(override val model: String, val validMs: Long) : Atmos3DOpen
    data class FromLink(val link: Atmos3DLink) : Atmos3DOpen {
        override val model: String get() = link.model
        override val routeRef: A3DRouteRef? get() = link.route
    }
    data class Route(override val model: String, val ref: A3DRouteRef) : Atmos3DOpen {
        override val routeRef: A3DRouteRef get() = ref
    }
}

/**
 * The 3D Synoptic view's state (#1088): manifest, the drawn run and step, the built scene, the
 * airport dots and the layer settings. Everything is fetched from the server and built off the
 * main thread; nothing meteorological is derived here (the web's `view.ts` without the 2D map).
 */
class Atmos3DViewModel(
    private val api: MapsApi,
    private val clock: () -> Long = AppClock::nowMs,
    /** Where steps are decoded and scenes built (tests pass their own dispatcher). */
    private val work: CoroutineDispatcher = Dispatchers.Default,
) : ViewModel() {

    data class UiState(
        val loading: Boolean = true,
        /** Why nothing is drawn (no snapshot for this time, a failed load), or null. */
        val message: String? = null,
        val run: Atmos3DRun? = null,
        val step: Atmos3DStepEntry? = null,
        val stepData: A3DStepData? = null,
        val scene: A3DBuiltScene? = null,
        val settings: A3DSettings = A3DSettings(),
        val airportCount: Int = 0,
        /** "loading", a reason there are none, or null when drawn. */
        val airportNote: String? = "loading",
        /** The forecast-map hour the dots are from when it is not the valid time (ISO). */
        val airportSlot: String? = null,
        val airportBorrowedHour: Int? = null,
        /** The drawn model (`ecmwf` / `icon`), switchable in the view (#1096). */
        val model: String = "ecmwf",
        /**
         * The valid time on screen (epoch ms): kept across a model switch, also when the other
         * model has no step there, so switching back restores the same hour.
         */
        val validMs: Long? = null,
        /** The flight drawn in the scene (#1089), once loaded; null without one or after the chip's x. */
        val route: A3DRoute3D? = null,
        /** Why the route is not drawn when its load failed, or null. */
        val routeError: String? = null,
        /** Bumped once, when the first scene with the route is built: the screen flies to "Route: side". */
        val routeFlyRequest: Int = 0,
    ) {
        /**
         * The model of what is on screen: the drawn step's while the next model loads, so the label
         * never names a model over another model's weather; the selected one when nothing is drawn.
         */
        val drawnModel: String get() = stepData?.header?.model ?: model
        /** The route chip's text after "ORIG → DEST", or null when there is no chip. */
        val routeChipText: String?
            get() = route?.let { A3DRoute.chipText(it, stepData?.header?.valid) } ?: routeError
    }

    private val _state = MutableStateFlow(UiState())
    val state: StateFlow<UiState> = _state.asStateFlow()

    /** One manifest per model with when it was fetched (the web's `MANIFESTS`). */
    private val manifests = HashMap<String, Pair<Atmos3DManifest, Long>>()
    private var basemap: A3DBasemap? = null
    private val steps = Atmos3DLru<A3DStepData>(4)
    private var dots: List<A3DAirportDot> = emptyList()
    private var loadJob: Job? = null
    private var buildJob: Job? = null
    private var opened = false
    private var routeFlyPending = false

    /** The canvas aspect (width / height) the route cameras frame for; set by the screen. */
    @Volatile var aspect = 0.5

    /** Open once (later calls with the same screen are ignored). */
    fun open(at: Atmos3DOpen) {
        if (opened) return
        opened = true
        _state.value = when (at) {
            is Atmos3DOpen.AtValid -> _state.value.copy(model = at.model, validMs = at.validMs)
            // The link's time until a step is drawn, so a switch works when its model has none.
            is Atmos3DOpen.FromLink -> _state.value.copy(
                model = at.model, settings = at.link.settings,
                validMs = at.link.init?.let { IsoTime.parseEpochMs(it) }?.let { it + at.link.hour * 3_600_000L },
            )            // The departure step sets the valid time when it is drawn (showStep).
            is Atmos3DOpen.Route -> _state.value.copy(model = at.model)
        }
        loadJob = viewModelScope.launch {
            launch { loadBasemap() }
            val routeLoad = async { loadRoute(at.routeRef) }
            val m = loadManifest(at.model)
            val r = routeLoad.await()
            if (r != null) {
                routeFlyPending = r.drawable
                // The route view's default (web `setRoute(R, {dipOff})`): a link sets its own layers.
                val settings = _state.value.settings
                _state.value = _state.value.copy(
                    route = r,
                    settings = if (at is Atmos3DOpen.Route) settings.copy(layers = settings.layers - A3DLayer.DIP) else settings,
                )
            }
            if (m == null) return@launch
            val choice = when (at) {
                is Atmos3DOpen.AtValid -> chooseStepAtValid(m, at.validMs)
                is Atmos3DOpen.FromLink ->
                    // An unpinned link with a route opens on the departure step, like the cross-section.
                    if (at.link.route != null && at.link.init == null && at.link.hour == 0) routeChoice(m, r)
                    else chooseStepForLink(m, at.link.model, at.link.init, at.link.hour)
                is Atmos3DOpen.Route -> routeChoice(m, r)
            }
            when (choice) {
                is Atmos3DStepChoice.Step -> showStep(choice.run, choice.step)
                is Atmos3DStepChoice.None -> _state.value = _state.value.copy(loading = false, message = choice.reason)
            }
        }
    }

    /**
     * Draw the other model at the valid time on screen (#1096): the newest run of [next] with a
     * step at that time ([chooseStepAtValid]). With none, the chooser's message is shown, nothing
     * is drawn under it and the valid time is kept, so switching back restores the scene. Layers,
     * camera and basemap are kept; airport dots reload with the step.
     */
    fun selectModel(next: String) {
        val validMs = _state.value.validMs ?: return
        if (next == _state.value.model) return
        loadJob?.cancel()
        _state.value = _state.value.copy(model = next, loading = true, message = null)
        loadJob = viewModelScope.launch {
            // On failure loadManifest has shown why. A list kept over 10 min is fetched again
            // (the old one is kept if that fails), so a long-open view does not draw a superseded run.
            val m = loadManifest(next, force = manifestAgeMs(next) > MANIFEST_MAX_AGE_MS) ?: return@launch
            var choice = chooseStepAtValid(m, validMs)
            // A list fetched a while ago may predate the run that covers this time (web view.ts).
            if (choice is Atmos3DStepChoice.None && manifestAgeMs(next) > MANIFEST_RETRY_AGE_MS) {
                loadManifest(next, force = true)?.let { choice = chooseStepAtValid(it, validMs) }
            }
            if (_state.value.model != next) return@launch
            when (val c = choice) {
                is Atmos3DStepChoice.Step -> showStep(c.run, c.step)
                is Atmos3DStepChoice.None -> showNothing(c.reason)
            }
        }
    }

    /**
     * The step nearest the flight's departure (ties earlier); out of range, the step nearest now;
     * else the newest run's first step.
     */
    private fun routeChoice(m: Atmos3DManifest, r: A3DRoute3D?): Atmos3DStepChoice {
        r?.let { A3DRoute.departureMs(it) }?.let { dep -> chooseStepNearDeparture(m, dep)?.let { return it } }
        return chooseStepNearDeparture(m, clock()) ?: chooseStepForLink(m, _state.value.model, null, 0)
    }

    /** Drop the route (the chip's x): the scene redraws without it. */
    fun clearRoute() {
        _state.value = _state.value.copy(route = null, routeError = null)
        routeFlyPending = false
        rebuild()
    }

    /** The steps the picker offers for the drawn run. */
    fun pickerSteps(): List<Atmos3DStepEntry> = _state.value.run?.pickerSteps().orEmpty()

    fun selectStep(step: Atmos3DStepEntry) {
        val run = _state.value.run ?: return
        loadJob?.cancel()
        loadJob = viewModelScope.launch { showStep(run, step) }
    }

    fun stepBy(delta: Int) {
        val list = pickerSteps()
        val i = list.indexOfFirst { it.hour == _state.value.step?.hour }
        val next = list.getOrNull(i + delta) ?: return
        selectStep(next)
    }

    fun setSettings(next: A3DSettings) {
        val prev = _state.value.settings
        _state.value = _state.value.copy(settings = next)
        // Visibility switches and the wind level do not change the built geometry.
        val geometryKeys = setOf(A3DLayer.TERRAIN, A3DLayer.DIP, A3DLayer.ICING, A3DLayer.CELLS)
        val rebuild = prev.vex != next.vex || prev.cloudMin != next.cloudMin ||
            geometryKeys.any { prev.on(it) != next.on(it) }
        if (rebuild) rebuild()
    }

    private fun manifestAgeMs(m: String): Long = manifests[m]?.let { clock() - it.second } ?: Long.MAX_VALUE

    private suspend fun loadManifest(m: String, force: Boolean = false): Atmos3DManifest? {
        if (!force) manifests[m]?.let { return it.first }
        return try {
            api.getAtmos3dManifest(m).also { manifests[m] = it to clock() }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.w(TAG, "3D manifest", e)
            if (force) manifests[m]?.let { return it.first }
            if (_state.value.model == m) showNothing("The 3D snapshot list did not load (${e.message ?: "error"}).")
            null
        }
    }

    /** Clear the drawn step and show why: never another model's or hour's weather under the message. */
    private fun showNothing(reason: String) {
        buildJob?.cancel()
        dots = emptyList()
        _state.value = _state.value.copy(
            loading = false, run = null, step = null, stepData = null, scene = null, airportCount = 0,
            airportNote = null, airportSlot = null, airportBorrowedHour = null, message = reason,
        )
    }

    private suspend fun loadRoute(ref: A3DRouteRef?): A3DRoute3D? {
        if (ref == null) return null
        return try {
            api.getRoute3d(ref.flightId, ref.packTimestamp)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.w(TAG, "3D route", e)
            _state.value = _state.value.copy(routeError = "The flight's route did not load (${e.message ?: "error"}).")
            null
        }
    }

    private suspend fun loadBasemap() {
        if (basemap != null) return
        val b = cachedBasemap ?: try {
            withContext(work) { A3DBasemap.parse(api.getAtmos3dBasemap()) }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.w(TAG, "3D basemap did not load; drawing without coasts and land", e)
            null
        }
        if (b != null) {
            cachedBasemap = b
            basemap = b
            if (_state.value.stepData != null) rebuild()
        }
    }

    private suspend fun showStep(run: Atmos3DRun, step: Atmos3DStepEntry) {
        _state.value = _state.value.copy(
            loading = true, message = null, run = run, step = step,
            validMs = IsoTime.parseEpochMs(step.valid) ?: _state.value.validMs,
        )
        val key = Atmos3DLru.key(run, step.hour)
        val data = steps.get(key) ?: try {
            withContext(work) { A3DStepData(decodeA3D(api.getAtmos3dStep(run.model, run.init, step.hour))) }
                .also { steps.put(key, it) }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.w(TAG, "3D step +${step.hour} h", e)
            // Never show another hour's weather under the message.
            _state.value = _state.value.copy(loading = false, stepData = null, scene = null, message = "This 3D step did not load (${e.message ?: "error"}).")
            return
        }
        _state.value = _state.value.copy(stepData = data, airportNote = "loading", airportCount = 0, airportSlot = null, airportBorrowedHour = null)
        dots = emptyList()
        rebuild()
        loadAirports(data)
    }

    private suspend fun loadAirports(data: A3DStepData) {
        val validMs = IsoTime.parseEpochMs(data.header.valid) ?: return
        val days = try {
            api.getForecastDays().days
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            null
        }
        // The user may have stepped while this was in flight: never write another step's status.
        if (_state.value.stepData !== data) return
        when (val slot = A3DLegend.nearestMapSlot(validMs, clock(), days)) {
            is A3DLegend.MapSlot.None -> _state.value = _state.value.copy(airportNote = slot.reason, airportCount = 0)
            is A3DLegend.MapSlot.Slot -> {
                val resp = try {
                    api.getForecastMap(slot.day, slot.hour)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (_state.value.stepData === data) _state.value = _state.value.copy(airportNote = "the forecast map did not load")
                    return
                }
                if (_state.value.stepData !== data) return
                if (!A3DLegend.responseMatches(resp, slot.slotMs)) {
                    _state.value = _state.value.copy(airportNote = "the forecast map answered another hour")
                    return
                }
                dots = A3DLegend.airportDots(resp)
                val borrowed = slot.slotMs != validMs
                _state.value = _state.value.copy(
                    airportNote = null,
                    airportCount = dots.size,
                    airportSlot = if (borrowed) java.time.Instant.ofEpochMilli(slot.slotMs).toString() else null,
                    airportBorrowedHour = if (borrowed) slot.hour else null,
                )
                rebuild()
            }
        }
    }

    private fun rebuild() {
        val data = _state.value.stepData ?: return
        val settings = _state.value.settings
        val b = basemap
        val d = dots
        val r = _state.value.route
        val a = aspect
        buildJob?.cancel()
        buildJob = viewModelScope.launch {
            val scene = withContext(work) { A3DSceneBuilder(data, settings, b, d, r, a).build() }
            if (_state.value.stepData !== data) return@launch
            var fly = _state.value.routeFlyRequest
            if (routeFlyPending && scene.routeFrame != null) {
                routeFlyPending = false
                fly += 1
            }
            _state.value = _state.value.copy(scene = scene, loading = false, routeFlyRequest = fly)
        }
    }

    companion object {
        private const val TAG = "Atmos3D"

        /** A cached manifest older than this is fetched again once when it has no step at the time. */
        const val MANIFEST_RETRY_AGE_MS = 30_000L

        /** A cached manifest older than this is fetched again on a switch. */
        const val MANIFEST_MAX_AGE_MS = 600_000L

        /** The models the view switches between, in the order the control shows them. */
        val MODELS = listOf("ecmwf", "icon")

        fun modelLabel(m: String): String = if (m == "icon") "ICON-EU" else "ECMWF"

        /** The basemap is the same for every step and model: kept for the process. */
        @Volatile private var cachedBasemap: A3DBasemap? = null
    }
}
