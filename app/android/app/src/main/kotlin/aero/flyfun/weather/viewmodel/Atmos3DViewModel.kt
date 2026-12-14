package aero.flyfun.weather.viewmodel

import aero.flyfun.weather.data.MapsApi
import aero.flyfun.weather.model.AppClock
import aero.flyfun.weather.model.IsoTime
import aero.flyfun.weather.model.atmos3d.A3DAirportDot
import aero.flyfun.weather.model.atmos3d.A3DBasemap
import aero.flyfun.weather.model.atmos3d.A3DBuiltScene
import aero.flyfun.weather.model.atmos3d.A3DLayer
import aero.flyfun.weather.model.atmos3d.A3DLegend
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
import aero.flyfun.weather.model.atmos3d.decodeA3D
import aero.flyfun.weather.model.atmos3d.pickerSteps
import android.util.Log
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** Where the 3D view opens: from the forecast map (valid time + model) or from a Synoptic link. */
sealed interface Atmos3DOpen {
    val model: String

    data class AtValid(override val model: String, val validMs: Long) : Atmos3DOpen
    data class FromLink(val link: Atmos3DLink) : Atmos3DOpen {
        override val model: String get() = link.model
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
    )

    private val _state = MutableStateFlow(UiState())
    val state: StateFlow<UiState> = _state.asStateFlow()

    private var model = "ecmwf"
    private var manifest: Atmos3DManifest? = null
    private var basemap: A3DBasemap? = null
    private val steps = Atmos3DLru<A3DStepData>(4)
    private var dots: List<A3DAirportDot> = emptyList()
    private var loadJob: Job? = null
    private var buildJob: Job? = null
    private var opened = false

    /** Open once (later calls with the same screen are ignored). */
    fun open(at: Atmos3DOpen) {
        if (opened) return
        opened = true
        model = at.model
        if (at is Atmos3DOpen.FromLink) _state.value = _state.value.copy(settings = at.link.settings)
        loadJob = viewModelScope.launch {
            launch { loadBasemap() }
            val m = loadManifest() ?: return@launch
            val choice = when (at) {
                is Atmos3DOpen.AtValid -> chooseStepAtValid(m, at.validMs)
                is Atmos3DOpen.FromLink -> chooseStepForLink(m, at.link.model, at.link.init, at.link.hour)
            }
            when (choice) {
                is Atmos3DStepChoice.Step -> showStep(choice.run, choice.step)
                is Atmos3DStepChoice.None -> _state.value = _state.value.copy(loading = false, message = choice.reason)
            }
        }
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

    private suspend fun loadManifest(): Atmos3DManifest? = try {
        api.getAtmos3dManifest(model).also { manifest = it }
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        Log.w(TAG, "3D manifest", e)
        _state.value = _state.value.copy(loading = false, message = "The 3D snapshot list did not load (${e.message ?: "error"}).")
        null
    }

    private suspend fun loadBasemap() {
        if (basemap != null) return
        val b = cachedBasemap ?: try {
            withContext(Dispatchers.Default) { A3DBasemap.parse(api.getAtmos3dBasemap()) }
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
        _state.value = _state.value.copy(loading = true, message = null, run = run, step = step)
        val key = Atmos3DLru.key(run, step.hour)
        val data = steps.get(key) ?: try {
            withContext(Dispatchers.Default) { A3DStepData(decodeA3D(api.getAtmos3dStep(run.model, run.init, step.hour))) }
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
        buildJob?.cancel()
        buildJob = viewModelScope.launch {
            val scene = withContext(Dispatchers.Default) { A3DSceneBuilder(data, settings, b, d).build() }
            if (_state.value.stepData === data) _state.value = _state.value.copy(scene = scene, loading = false)
        }
    }

    companion object {
        private const val TAG = "Atmos3D"

        /** The basemap is the same for every step and model: kept for the process. */
        @Volatile private var cachedBasemap: A3DBasemap? = null
    }
}
