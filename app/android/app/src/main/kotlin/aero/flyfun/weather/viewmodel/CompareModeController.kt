package aero.flyfun.weather.viewmodel

import aero.flyfun.weather.data.ApiError
import aero.flyfun.weather.model.CompareAgreement
import aero.flyfun.weather.model.rules.CompareLayer
import aero.flyfun.weather.model.rules.CompareLayers
import aero.flyfun.weather.model.rules.CompareReadout
import aero.flyfun.weather.model.rules.CompareSelection
import aero.flyfun.weather.model.rules.CompareStatus
import aero.flyfun.weather.model.viz.LayerFamily
import android.content.SharedPreferences
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/** Where compare mode keeps its three choices; a map in tests, SharedPreferences in the app.
 *  The cross-section cloud view pick (#1152) uses it too, in its own preferences file. */
interface CompareStore {
    fun getString(key: String): String?
    fun putString(key: String, value: String?)
}

class SharedPreferencesCompareStore(private val prefs: SharedPreferences) : CompareStore {
    override fun getString(key: String): String? = prefs.getString(key, null)
    override fun putString(key: String, value: String?) {
        prefs.edit().putString(key, value).apply()
    }
}

/**
 * Cross-section compare mode (#1044): one layer across several models, painted from the
 * server's agreement answer (#1043). Port of iOS `CompareModeModel`.
 *
 * Deliberately **not** the shared `BriefingViewModel.selectedModel`: the Map tab, advisories and
 * route graph keep reading the one model the pilot came from, so "Compare" never leaks into them
 * as a pseudo-model.
 *
 * UX (agreed with Brice, 2026-11-29, issue #1044 option B): enter from a final "Compare" chip in
 * the model pills, leave by tapping a model. While on, the family chips under the chart are a
 * pick-one, a long press picks the method, and a row of model chips sets which models count (at
 * least two). Focus and Emulate are hidden. Persisted: the mode, the layer and the model choices
 * survive leaving the tab and reopening a briefing, as on the web.
 */
class CompareModeController(private val store: CompareStore) {
    private val _isOn = MutableStateFlow(store.getString(KEY_ON) == "1")
    val isOn: StateFlow<Boolean> = _isOn.asStateFlow()

    private val _layerId = MutableStateFlow(CompareLayers.layerOrDefault(store.getString(KEY_LAYER)).id)
    val layerId: StateFlow<String> = _layerId.asStateFlow()

    private val _modelChoices = MutableStateFlow(CompareSelection.decode(store.getString(KEY_MODELS)))
    val modelChoices: StateFlow<Map<String, Boolean>> = _modelChoices.asStateFlow()

    private val _agreement = MutableStateFlow<CompareAgreement?>(null)
    val agreement: StateFlow<CompareAgreement?> = _agreement.asStateFlow()

    private val _status = MutableStateFlow(CompareStatus.IDLE)
    val status: StateFlow<CompareStatus> = _status.asStateFlow()

    /** The request the current [agreement] / [status] answer. */
    private var loadedKey: String? = null

    /** The method last picked in each family, so Icing · SFIP → Clouds → Icing comes back to SFIP. */
    private val lastLayerByFamily = mutableMapOf<LayerFamily, String>()

    val layer: CompareLayer get() = CompareLayers.layerOrDefault(_layerId.value)

    // Mode

    /** Turn compare on. An active Focus lens picks the first family; otherwise the last layer stays. */
    fun enter(lensPresetId: String?, preferred: (LayerFamily) -> CompareLayer?) {
        val family = CompareLayers.familyForLens(lensPresetId)
        if (family != null && family != layer.family) selectFamily(family, preferred)
        _isOn.value = true
        store.putString(KEY_ON, "1")
    }

    fun exit() {
        _isOn.value = false
        store.putString(KEY_ON, "0")
    }

    // Layer

    /** Pick a family: its last method while this tab is shown (the controller lives with the tab), else [preferred]. The family shown keeps its method. */
    fun selectFamily(family: LayerFamily, preferred: (LayerFamily) -> CompareLayer?) {
        if (family == layer.family) return
        val last = lastLayerByFamily[family]?.let { CompareLayers.layer(it) }
        (last ?: preferred(family) ?: CompareLayers.layers(family).firstOrNull())?.let { selectLayer(it.id) }
    }

    fun selectLayer(id: String) {
        val picked = CompareLayers.layer(id) ?: return
        _layerId.value = picked.id
        lastLayerByFamily[picked.family] = picked.id
        store.putString(KEY_LAYER, picked.id)
    }

    // Models

    fun includedModels(available: List<String>): List<String> =
        CompareSelection.includedModels(_modelChoices.value, available)

    fun canExclude(model: String, available: List<String>): Boolean =
        CompareSelection.canExclude(_modelChoices.value, model, available)

    fun toggleModel(model: String, available: List<String>) {
        val next = CompareSelection.toggle(_modelChoices.value, model, available)
        if (next == _modelChoices.value) return
        _modelChoices.value = next
        store.putString(KEY_MODELS, CompareSelection.encode(next))
    }

    /** Tick every model again ("Use all models" when offline with a subset, #1046). */
    fun includeAll(available: List<String>) {
        val next = CompareSelection.includeAll(_modelChoices.value, available)
        if (next == _modelChoices.value) return
        _modelChoices.value = next
        store.putString(KEY_MODELS, CompareSelection.encode(next))
    }

    // Loading

    /**
     * Fetch the agreement for this pack and model set, unless it is already loaded. One call
     * returns every layer, so switching layer never comes here. A failure leaves the key unset,
     * so the next appearance retries.
     */
    suspend fun load(key: String, fetch: suspend () -> CompareAgreement) {
        // Only a ready answer short-circuits: an in-flight load for the same key may be a
        // cancelled effect's, which resets to IDLE when it unwinds.
        if (key == loadedKey && _status.value == CompareStatus.READY) return
        if (key != loadedKey) _agreement.value = null
        loadedKey = key
        _status.value = CompareStatus.LOADING
        try {
            val result = fetch()
            if (loadedKey != key) return // a newer request took over
            _agreement.value = result
            _status.value = CompareStatus.READY
        } catch (e: CancellationException) {
            if (loadedKey == key) {
                loadedKey = null
                _status.value = CompareStatus.IDLE
            }
            throw e
        } catch (e: Throwable) {
            if (loadedKey != key) return
            loadedKey = null
            _status.value = statusFor(e)
        }
    }

    val emptyMessage: String? get() = CompareReadout.emptyMessage(_status.value)

    companion object {
        const val PREFS_NAME = "cross_section_compare"
        const val KEY_ON = "crossSectionCompareOn"
        const val KEY_LAYER = "crossSectionCompareLayer"
        const val KEY_MODELS = "crossSectionCompareModels"
        val PERSISTED_KEYS = listOf(KEY_ON, KEY_LAYER, KEY_MODELS)

        fun statusFor(error: Throwable): CompareStatus = when (error) {
            is ApiError.NotFound -> CompareStatus.UNAVAILABLE
            is ApiError.OfflineNotCached, is ApiError.NetworkError -> CompareStatus.OFFLINE
            else -> CompareStatus.ERROR
        }
    }
}
