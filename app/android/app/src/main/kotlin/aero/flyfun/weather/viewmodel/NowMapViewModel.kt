package aero.flyfun.weather.viewmodel

import aero.flyfun.weather.data.BriefingRepository
import aero.flyfun.weather.data.MapsApi
import aero.flyfun.weather.model.AirportObservation
import aero.flyfun.weather.model.AppClock
import aero.flyfun.weather.model.ForecastMapResponse
import aero.flyfun.weather.model.HistoricalMapAirport
import aero.flyfun.weather.model.HistoricalMapResponse
import aero.flyfun.weather.model.HistoricalSource
import aero.flyfun.weather.model.NavigationTarget
import aero.flyfun.weather.model.rules.CellsOverlayRules
import aero.flyfun.weather.model.rules.LatLonBox
import aero.flyfun.weather.model.rules.NowLayer
import aero.flyfun.weather.model.rules.NowMapRules
import aero.flyfun.weather.model.rules.ObservedImageryRules
import aero.flyfun.weather.model.rules.ObservedSummaryChip
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

/**
 * State for the map's **Now** mode (#1074), port of iOS `NowMapViewModel` and the web "Now" tab
 * (`now-tab.ts`, #656): the latest METAR per airport (`/maps/now`), radar over satellite IR,
 * lightning and the experimental radar cells, each toggleable, refreshed every 5 min while the mode
 * is on screen.
 *
 * The layers reuse the briefing route map's models and rules ([RouteObservedImageryModel],
 * [RouteCellsModel], [RouteLightningModel]), driven by the viewport instead of a route box:
 * lightning is refetched for the visible area after a pan, cells and tiles are Europe-wide and are
 * not. The layer set lives for the session (the VM is session-scoped), so it survives switching
 * between Forecast, Past and Now. Online only.
 */
class NowMapViewModel(
    private val api: MapsApi?,
    repository: BriefingRepository,
    private val isMockModeProvider: () -> Boolean = { false },
    private val scopeOverride: CoroutineScope? = null,
    private val clock: () -> Long = AppClock::nowMs,
) : ViewModel() {

    private val scope: CoroutineScope
        get() = scopeOverride ?: viewModelScope

    val imagery = RouteObservedImageryModel(repository)
    val cells = RouteCellsModel(repository, clock)
    val lightning = RouteLightningModel(repository, clock)

    private val _layers = MutableStateFlow(NowMapRules.DEFAULT_LAYERS)
    val layers: StateFlow<Set<NowLayer>> = _layers.asStateFlow()

    private val _payload = MutableStateFlow<HistoricalMapResponse?>(null)
    val payload: StateFlow<HistoricalMapResponse?> = _payload.asStateFlow()

    /** The METARs as the shared marker layer reads them (`Model("metar")`). */
    private val _mapPayload = MutableStateFlow<ForecastMapResponse?>(null)
    val mapPayload: StateFlow<ForecastMapResponse?> = _mapPayload.asStateFlow()

    /** Why the METARs did not load; null when they did (or have not been asked). */
    private val _airportsError = MutableStateFlow<String?>(null)
    val airportsError: StateFlow<String?> = _airportsError.asStateFlow()

    private val _selectedIcao = MutableStateFlow<String?>(null)
    val selectedIcao: StateFlow<String?> = _selectedIcao.asStateFlow()

    /**
     * The tapped airport's card (`/maps/now/airports/{icao}`, the briefing card with no flight), per
     * ICAO with the METAR time it was built on: a newer METAR on refresh refetches it. A null card =
     * none on the server (or it failed): the raw METAR panel stays.
     */
    private val _cards = MutableStateFlow<Map<String, NowCardEntry>>(emptyMap())
    val cards: StateFlow<Map<String, NowCardEntry>> = _cards.asStateFlow()

    /**
     * The METAR time a card fetch last failed for, per ICAO: shown as no card (the raw panel) but
     * not cached, so a re-tap or refresh retries. Only a 404 is cached as "no card".
     */
    private val _failedCards = MutableStateFlow<Map<String, String>>(emptyMap())
    val failedCards: StateFlow<Map<String, String>> = _failedCards.asStateFlow()

    private val _isRefreshing = MutableStateFlow(false)
    val isRefreshing: StateFlow<Boolean> = _isRefreshing.asStateFlow()

    /** The clock the age chips read; moves on every refresh and tick. */
    private val _nowMs = MutableStateFlow(clock())
    val nowMs: StateFlow<Long> = _nowMs.asStateFlow()

    private val _focusRequest = MutableStateFlow<MapFocusRequest?>(null)
    val focusRequest: StateFlow<MapFocusRequest?> = _focusRequest.asStateFlow()

    /** The visible area; lightning is fetched for it. Europe until the map reports its viewport. */
    private var viewport: LatLonBox = LatLonBox(south = 37.0, west = -3.0, north = 59.0, east = 23.0)
    private var lastRefreshMs: Long? = null
    private var pendingOpenIcao: String? = null
    private var refreshJob: Deferred<Unit>? = null
    private var panJob: Job? = null
    private var cardJob: Job? = null

    // ---- Lifecycle ----

    /**
     * Refresh on appearing (unless it just did), then every 5 min, until the calling coroutine is
     * cancelled: the mode left the screen or the app went to the background. A 30-s tick keeps the
     * age chips moving in between.
     */
    suspend fun run(): Nothing {
        // A failed METAR load is retried on appearing, whatever its age.
        if (airportsFailed() || lastRefreshMs.let { it == null || clock() - it >= NowMapRules.SHOW_REFRESH_MS }) refresh()
        while (true) {
            delay(TICK_MS)
            _nowMs.value = clock()
            // After a failed METAR load, retry every minute rather than in 5.
            val interval = if (airportsFailed()) NowMapRules.SHOW_REFRESH_MS else NowMapRules.REFRESH_INTERVAL_MS
            if (lastRefreshMs.let { it == null || clock() - it >= interval }) refresh()
        }
    }

    /** A real fetch failed (not the demo build, which never has METARs). */
    private fun airportsFailed(): Boolean = _airportsError.value.let { it != null && it != MAPS_DEMO_UNAVAILABLE }

    /** The Refresh button. */
    fun refreshNow() {
        scope.launch { refresh() }
    }

    /**
     * Everything, in the order a pilot looks: airports and tiles, then the cells (paired with the
     * radar frame just drawn) and lightning. One at a time: a second ask joins the one in flight.
     * The work runs in [scope], shared by every caller, so one caller being cancelled does not
     * cancel it (same as iOS).
     */
    suspend fun refresh() {
        // Check-and-set without a suspension point: callers on the main thread can't both start one.
        val job = refreshJob?.takeIf { it.isActive } ?: scope.async { doRefresh() }.also { refreshJob = it }
        job.await()
    }

    private suspend fun doRefresh() {
        _isRefreshing.value = true
        try {
            lastRefreshMs = clock()
            _nowMs.value = clock()
            refreshAirports()
            refreshTiles()
            refreshCells()
            refreshFlashes()
            _nowMs.value = clock()
        } finally {
            _isRefreshing.value = false
        }
    }

    // ---- Layers ----

    fun setLayer(layer: NowLayer, on: Boolean) {
        val current = _layers.value
        if ((layer in current) == on) return
        _layers.value = if (on) current + layer else current - layer
        scope.launch { apply(layer) }
    }

    private suspend fun apply(layer: NowLayer) {
        when (layer) {
            NowLayer.AIRPORTS -> rebuildMapPayload()
            NowLayer.RADAR, NowLayer.SATELLITE -> {
                refreshTiles()
                // Cells pair with the radar frame; a toggle changes (or clears) it.
                refreshCells()
            }
            NowLayer.LIGHTNING -> refreshFlashes()
            NowLayer.CELLS, NowLayer.RAIN -> refreshCells()
        }
    }

    /** A `tab=now` link: a linked layer set wins over the pilot's own for this session. */
    fun applyDeepLinkTarget(target: NavigationTarget.NowMap) {
        target.layers?.let { _layers.value = it }
        target.view?.let { _focusRequest.value = MapFocusRequest.at(it) }
        pendingOpenIcao = target.airport
        // Opened from a link: everything is due now, for the linked layers.
        lastRefreshMs = null
        if (_payload.value?.airports?.any { it.icao == target.airport } == true) openPendingAirport()
        refreshNow()
    }

    // ---- Airports ----

    private suspend fun refreshAirports() {
        val client = api
        if (isMockModeProvider() || client == null) {
            _payload.value = null
            _airportsError.value = MAPS_DEMO_UNAVAILABLE
            rebuildMapPayload()
            return
        }
        try {
            _payload.value = client.getNowMap()
            _airportsError.value = null
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            // Keep the last good METARs on screen; the chip says the refresh failed.
            _airportsError.value = e.message ?: "The METARs didn't load."
        }
        rebuildMapPayload()
        loadSelectedCard()
        openPendingAirport()
        // A linked airport absent from a loaded payload is dropped, as on iOS.
        if (_payload.value != null) pendingOpenIcao = null
    }

    private fun openPendingAirport() {
        val icao = pendingOpenIcao ?: return
        if (_payload.value?.airports?.any { it.icao == icao } == true) {
            select(icao)
            pendingOpenIcao = null
        }
    }

    private fun rebuildMapPayload() {
        val payload = _payload.value
        _mapPayload.value = payload?.let {
            ForecastMapResponse(
                forecastTime = it.at,
                airports = if (NowLayer.AIRPORTS in _layers.value) {
                    it.airports.mapNotNull { apt -> apt.forecastAirport(HistoricalSource.METAR) }
                } else {
                    emptyList()
                },
            )
        }
        val icao = _selectedIcao.value
        if (icao != null && _mapPayload.value?.airports?.none { it.icao == icao } != false) _selectedIcao.value = null
    }

    fun select(icao: String) {
        _selectedIcao.value = icao
        _payload.value?.airports?.firstOrNull { it.icao == icao }?.let { apt ->
            _focusRequest.value = MapFocusRequest(apt.lat, apt.lon)
        }
        loadSelectedCard()
    }

    fun deselect() {
        _selectedIcao.value = null
        cardJob?.cancel()
    }

    /** Whole UTC hours since the epoch, on the view model's clock. */
    private fun utcHour(): Long = clock() / 3_600_000

    /** The selected airport's card: [NowCardState.Loading] until it arrives. */
    fun selectedCard(
        cards: Map<String, NowCardEntry> = _cards.value,
        failed: Map<String, String> = _failedCards.value,
    ): NowCardState {
        // The demo build has no server to ask: the raw panel, no spinner.
        if (api == null || isMockModeProvider()) return NowCardState.None
        val apt = selectedAirport() ?: return NowCardState.Loading
        val time = apt.observed?.metar?.observationTime ?: return NowCardState.Loading
        val entry = cards[apt.icao]?.takeIf { it.metarTime == time && it.hour == utcHour() }
            ?: return if (failed[apt.icao] == time) NowCardState.None else NowCardState.Loading
        return entry.card?.let { NowCardState.Card(it) } ?: NowCardState.None
    }

    /** Fetch the selected airport's card unless the one held was built on the METAR now on the map. */
    private fun loadSelectedCard() {
        val client = api ?: return
        if (isMockModeProvider()) return
        val apt = selectedAirport() ?: return
        val time = apt.observed?.metar?.observationTime ?: return
        if (_cards.value[apt.icao]?.let { it.metarTime == time && it.hour == utcHour() } == true) return
        val icao = apt.icao
        cardJob?.cancel()
        cardJob = scope.launch {
            val card = try {
                client.getNowAirportCard(icao)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                // Transient: not cached as "no card" (only a 404 is), so it retries.
                _failedCards.value = _failedCards.value + (icao to time)
                return@launch
            }
            _failedCards.value = _failedCards.value - icao
            _cards.value = _cards.value + (icao to NowCardEntry(time, utcHour(), card))
        }
    }

    fun selectedAirport(): HistoricalMapAirport? {
        val icao = _selectedIcao.value ?: return null
        return _payload.value?.airports?.firstOrNull { it.icao == icao }
    }

    fun focusOn(lat: Double, lon: Double) {
        _focusRequest.value = MapFocusRequest(lat, lon, MapFocusRequest.webZoomForLonSpan(5.0))
    }

    fun focusApplied(request: MapFocusRequest) {
        if (_focusRequest.value == request) _focusRequest.value = null
    }

    // ---- Tiles and cells ----

    private fun imagerySources(): Set<String> = buildSet {
        if (NowLayer.RADAR in _layers.value) add(NowMapRules.RADAR_SOURCE)
        if (NowLayer.SATELLITE in _layers.value) add(ObservedImageryRules.SATELLITE_SOURCE)
    }

    private suspend fun refreshTiles() {
        val sources = imagerySources()
        if (sources.isNotEmpty()) imagery.refresh(sources)
    }

    /** Tiles to draw, their badge lines and chips (radar first, then satellite). */
    fun composition(): ObservedImageryRules.Composed {
        val layers = _layers.value
        val state = imagery.state.value
        return ObservedImageryRules.compose(
            selection = if (NowLayer.RADAR in layers) NowMapRules.RADAR_SOURCE else "",
            showSatellite = NowLayer.SATELLITE in layers,
            radarOpacity = ObservedImageryRules.DEFAULT_OPACITY,
            frames = state.frames,
            failed = state.failed,
            nowMs = _nowMs.value,
        )
    }

    private suspend fun refreshCells() {
        if (NowLayer.CELLS !in _layers.value) return
        // The whole of Europe (no box), as the web: the server hands over the stored file.
        cells.refresh(box = null)
    }

    // ---- Lightning ----

    /** The map moved: refetch lightning for the new viewport once it settles (tiles and cells don't). */
    fun viewportChanged(box: LatLonBox) {
        if (box == viewport) return
        viewport = box
        if (NowLayer.LIGHTNING !in _layers.value) return
        panJob?.cancel()
        panJob = scope.launch {
            delay(NowMapRules.PAN_DEBOUNCE_MS)
            refreshFlashes()
        }
    }

    private suspend fun refreshFlashes() {
        if (NowLayer.LIGHTNING !in _layers.value) {
            lightning.reset()
            return
        }
        lightning.refresh(NowMapRules.flashBox(viewport))
    }

    // ---- Label ----

    /** The METAR line for the details dialog (web `badges.airports`). */
    fun airportsBadge(): String? {
        if (NowLayer.AIRPORTS !in _layers.value) return null
        _airportsError.value?.let { return "METAR: failed to load ($it)" }
        val payload = _payload.value ?: return null
        val maxAge = payload.sources["metar"]?.maxAgeMin ?: 90
        val count = _mapPayload.value?.airports?.size ?: 0
        return "METAR: latest report per airport (≤$maxAge min old) · $count airports · read ${CellsOverlayRules.hhmmZ(payload.at)}"
    }

    /**
     * One chip per drawn layer with its own age, in the web's order: radar, cells, satellite,
     * lightning, then airports only when they failed (each marker carries its own report time).
     */
    fun chips(): List<ObservedSummaryChip> {
        val layers = _layers.value
        val tiles = composition().chips
        return buildList {
            addAll(tiles.filter { it.name == "Radar" })
            if (NowLayer.CELLS in layers) cells.state.value.chip?.let(::add)
            addAll(tiles.filter { it.name != "Radar" })
            if (NowLayer.LIGHTNING in layers) lightning.state.value.chip?.let(::add)
            if (NowLayer.AIRPORTS in layers && _airportsError.value != null) add(ObservedSummaryChip("METAR", "failed", true))
        }
    }

    /** The full line per layer, for the details dialog and accessibility. */
    fun badges(): List<String> {
        val layers = _layers.value
        return buildList {
            addAll(composition().badges)
            if (NowLayer.CELLS in layers) cells.state.value.badge?.let(::add)
            if (NowLayer.LIGHTNING in layers) lightning.state.value.badge?.let(::add)
            airportsBadge()?.let(::add)
        }
    }

    companion object {
        /** The chips' clock tick between refreshes. */
        const val TICK_MS: Long = 30_000L
    }
}

/**
 * A Now card held for one airport: the METAR time and the UTC hour it was built in (the TAF strip
 * starts at the server's "now", so a new hour refetches it), and the card (null = none).
 */
data class NowCardEntry(val metarTime: String, val hour: Long, val card: AirportObservation?)

/** What the Now panel shows for the selected airport. */
sealed interface NowCardState {
    data object Loading : NowCardState
    data object None : NowCardState
    data class Card(val airport: AirportObservation) : NowCardState
}
