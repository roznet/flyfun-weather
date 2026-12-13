package aero.flyfun.weather

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.VerticalDivider
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModelStoreOwner
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.compose.LocalViewModelStoreOwner
import androidx.lifecycle.viewmodel.compose.viewModel
import aero.flyfun.weather.data.AutoDownloadGate
import aero.flyfun.weather.data.ReviewPromptStore
import aero.flyfun.weather.model.BriefingTab
import aero.flyfun.weather.model.FlightResponse
import aero.flyfun.weather.model.NavigationTarget
import aero.flyfun.weather.service.PushNotificationManager
import aero.flyfun.weather.ui.aircraft.AircraftListScreen
import aero.flyfun.weather.ui.auth.LoginScreen
import aero.flyfun.weather.ui.briefing.BriefingContainerScreen
import aero.flyfun.weather.ui.flights.AddFlightSheet
import aero.flyfun.weather.ui.flights.FlightListScreen
import aero.flyfun.weather.ui.flights.PastFlightsScreen
import aero.flyfun.weather.ui.flights.SharedFlightPreviewSheet
import aero.flyfun.weather.ui.help.SettingsScreen
import aero.flyfun.weather.ui.help.WhatsNewScreen
import aero.flyfun.weather.ui.map.PanEuropeanMapMode
import aero.flyfun.weather.ui.map.PanEuropeanMapScreen
import aero.flyfun.weather.ui.setup.SetupWizardScreen
import aero.flyfun.weather.ui.theme.FlyFunWeatherTheme
import aero.flyfun.weather.ui.trips.TripDetailScreen
import aero.flyfun.weather.viewmodel.AddFlightViewModel
import aero.flyfun.weather.viewmodel.AircraftListViewModel
import aero.flyfun.weather.viewmodel.AppStateViewModel
import aero.flyfun.weather.viewmodel.BriefingViewModel
import aero.flyfun.weather.viewmodel.FlightListViewModel
import aero.flyfun.weather.viewmodel.ForecastMapViewModel
import aero.flyfun.weather.viewmodel.HistoricalMapViewModel
import aero.flyfun.weather.viewmodel.NowMapViewModel
import aero.flyfun.weather.viewmodel.PastFlightsViewModel
import aero.flyfun.weather.viewmodel.TripsViewModel
import aero.flyfun.weather.viewmodel.SetupWizardViewModel
import aero.flyfun.weather.viewmodel.UiTestLaunch
import aero.flyfun.weather.viewmodel.ViewModelScopes
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first

/**
 * Main activity for FlyFun Weather Android.
 * Handles:
 * - Custom scheme deep links (`flyfunweather://...`) and App Links (`https://weather.flyfun.aero/...`)
 * - Adaptive 2-pane layout on tablets/foldables (`screenWidthDp >= 840`) and single-pane stack on phones
 * - Root switching between [LoginScreen] and the authenticated flight/briefing workspace
 */
class MainActivity : ComponentActivity() {

    private val appState: AppStateViewModel by lazy {
        (application as? FlyFunWeatherApp)?.appState ?: AppStateViewModel(context = applicationContext)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        // A UI test's launch extras (#895); debug builds only. Only on a fresh start, so a
        // rotation mid-journey doesn't reseed the fixtures under it.
        if (BuildConfig.DEBUG && savedInstanceState == null) {
            UiTestLaunch.from { intent?.getStringExtra(it) }?.let(appState::startUiTestSession)
        }
        // Only on a fresh start: a rotation or process restore re-delivers the intent that
        // was already handled, and would re-open its briefing or replay its link.
        if (savedInstanceState == null) {
            handleIntent(intent)
        }

        setContent {
            FlyFunWeatherTheme {
                // Maintenance / outage strip from the server's status page.
                aero.flyfun.weather.ui.ServiceStatusFrame {
                    FlyFunWeatherRoot(appState = appState)
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleIntent(intent)
    }

    private fun handleIntent(intent: Intent?) {
        val dataUri = intent?.dataString
        if (dataUri == null) {
            // A push notification tap carries the flight in its extras, not a URI.
            PushNotificationManager.handleNotificationIntent(intent)?.let(appState::navigateTo)
            return
        }
        appState.handleIncomingUri(dataUri)
    }
}

private enum class RootRoute {
    FLIGHTS,
    BRIEFING,
    TRIP,
    /** Past flights finder (#1032). */
    PAST,
    MAP_FORECAST,
    MAP_HISTORICAL,
    /** The map's Now mode (#1074). */
    MAP_NOW,
    AIRCRAFT,
    WHATS_NEW,
    SETTINGS,
}

private sealed interface RootScreen {
    data object Flights : RootScreen
    data class Briefing(
        val flightId: String,
        val flight: FlightResponse? = null,
        val initialTimestamp: String? = null,
        val openObserved: Boolean = false,
    ) : RootScreen
    data class TripDetail(val tripId: String) : RootScreen
    data object PastFlights : RootScreen
    data class PanEuropeanMap(
        val initialMode: PanEuropeanMapMode = PanEuropeanMapMode.FORECAST,
    ) : RootScreen
    data object AircraftList : RootScreen
    data object WhatsNew : RootScreen
    data object Settings : RootScreen
}

@Composable
fun FlyFunWeatherRoot(
    appState: AppStateViewModel,
) {
    val isAuthenticated by appState.isAuthenticated.collectAsState()
    val isMockMode by appState.isMockMode.collectAsState()
    val isGuestBrowsing by appState.isGuestBrowsing.collectAsState()
    val cacheScope by appState.cacheScope.collectAsState()
    val pendingNav by appState.pendingNavTarget.collectAsState()
    val unseenWhatsNew by (appState.whatsNewStore?.unseenCount?.collectAsState() ?: remember { mutableStateOf(0) })

    // Session and briefing ViewModels live in these owners, cleared when no longer on screen
    val viewModelScopes: ViewModelScopes = viewModel(key = "viewModelScopes") { ViewModelScopes() }

    if (!isAuthenticated) {
        LaunchedEffect(Unit) { viewModelScopes.retainOnly(emptySet()) }
        LoginScreen(
            appState = appState,
            showDevLogin = BuildConfig.DEBUG && aero.flyfun.weather.data.ApiClient.isRunningOnEmulator(),
        )
        return
    }

    val sessionKey = "$cacheScope:$isMockMode:$isGuestBrowsing"
    val sessionOwner = viewModelScopes.owner(ViewModelScopes.sessionKey(sessionKey))

    // Android 13+ shows no push without POST_NOTIFICATIONS: ask once, signed in (not demo).
    val permissionContext = LocalContext.current
    val notificationPermissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { PushNotificationManager.markNotificationPermissionAsked(permissionContext) }
    LaunchedEffect(isMockMode, isGuestBrowsing) {
        if (!isMockMode && !isGuestBrowsing &&
            PushNotificationManager.shouldRequestNotificationPermission(permissionContext)
        ) {
            notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    // Rating prompt: a moment asked (ReviewPromptStore), so show Play's sheet once the screen
    // has settled. Demo and guest sessions neither count flights nor ask.
    LaunchedEffect(isMockMode, isGuestBrowsing) {
        ReviewPromptStore.shared?.enabled = !isMockMode && !isGuestBrowsing
    }
    val reviewRequests by (ReviewPromptStore.shared?.requests?.collectAsState() ?: remember { mutableStateOf(0) })
    LaunchedEffect(reviewRequests) {
        val store = ReviewPromptStore.shared ?: return@LaunchedEffect
        delay(1_500)
        val activity = permissionContext.findActivity() ?: return@LaunchedEffect
        if (store.takeRequest()) ReviewPromptStore.launch(activity)
    }

    // First-run setup (#900): shown over everything until finished or skipped.
    val showSetupWizard by appState.showSetupWizard.collectAsState()
    val setupRepository = appState.setupRepository
    if (showSetupWizard && setupRepository != null) {
        val setupViewModel: SetupWizardViewModel = viewModel(viewModelStoreOwner = sessionOwner, key = "setupWizard") {
            SetupWizardViewModel(setupRepository).also { it.start() }
        }
        SetupWizardScreen(viewModel = setupViewModel, onFinished = appState::dismissSetupWizard)
        return
    }

    val flightListViewModel: FlightListViewModel = viewModel(viewModelStoreOwner = sessionOwner, key = "flightList") {
        FlightListViewModel(
            repository = appState.repository,
            tripRepository = appState.tripRepository,
        ).also { it.loadFlights() }
    }

    val pastFlightsViewModel: PastFlightsViewModel = viewModel(viewModelStoreOwner = sessionOwner, key = "pastFlights") {
        PastFlightsViewModel(repository = appState.repository)
    }

    val tripsViewModel: TripsViewModel = viewModel(viewModelStoreOwner = sessionOwner, key = "trips") {
        TripsViewModel(tripRepository = appState.tripRepository)
    }

    val aircraftViewModel: AircraftListViewModel = viewModel(viewModelStoreOwner = sessionOwner, key = "aircraft") {
        AircraftListViewModel(
            apiClient = if (isMockMode || isGuestBrowsing) null else appState.apiClient,
            repository = appState.repository,
        )
    }

    val forecastMapViewModel: ForecastMapViewModel = viewModel(viewModelStoreOwner = sessionOwner, key = "forecastMap") {
        ForecastMapViewModel(
            api = if (isMockMode || isGuestBrowsing) null else appState.apiClient,
            isMockModeProvider = { isMockMode || isGuestBrowsing },
        )
    }

    val historicalMapViewModel: HistoricalMapViewModel = viewModel(viewModelStoreOwner = sessionOwner, key = "historicalMap") {
        HistoricalMapViewModel(
            api = if (isMockMode || isGuestBrowsing) null else appState.apiClient,
            isMockModeProvider = { isMockMode || isGuestBrowsing },
        )
    }

    val nowMapViewModel: NowMapViewModel = viewModel(viewModelStoreOwner = sessionOwner, key = "nowMap") {
        NowMapViewModel(
            api = if (isMockMode || isGuestBrowsing) null else appState.apiClient,
            repository = appState.repository,
            isMockModeProvider = { isMockMode || isGuestBrowsing },
        )
    }

    val mapCatalog by (appState.helpStore?.mapCatalog?.collectAsState() ?: remember { mutableStateOf(null) })
    val allFlights by flightListViewModel.flights.collectAsState()

    // Persist navigation state across configuration changes (rotation, foldable transitions, dark mode)
    var currentRoute by rememberSaveable(sessionKey) { mutableStateOf(RootRoute.FLIGHTS) }
    /** Where the full forecast map's Back returns: the briefing when opened from its route map (#998). */
    var mapReturnRoute by rememberSaveable(sessionKey) { mutableStateOf(RootRoute.FLIGHTS) }
    /** Where a briefing's Back returns: the Past flights screen when opened from it (#1032). */
    var briefingReturnRoute by rememberSaveable(sessionKey) { mutableStateOf(RootRoute.FLIGHTS) }
    var activeFlightId by rememberSaveable(sessionKey) { mutableStateOf<String?>(null) }
    var activeTripId by rememberSaveable(sessionKey) { mutableStateOf<String?>(null) }
    var activePackTimestamp by rememberSaveable(sessionKey) { mutableStateOf<String?>(null) }
    var activeOpenObserved by rememberSaveable(sessionKey) { mutableStateOf(false) }
    var cachedFlightForBriefing by remember(sessionKey) { mutableStateOf<FlightResponse?>(null) }

    val resolvedFlightForBriefing = cachedFlightForBriefing?.takeIf { it.id == activeFlightId }
        ?: allFlights.firstOrNull { it.id == activeFlightId }

    // Each open briefing gets its own owner; closing it (or switching flight / session) clears
    // that owner, so a reopened briefing is a fresh ViewModel. Rotation keeps the key, so the VM.
    val briefingOwner = activeFlightId?.let { viewModelScopes.owner(ViewModelScopes.briefingKey(sessionKey, it)) }
    LaunchedEffect(sessionKey, activeFlightId) {
        viewModelScopes.retainOnly(
            setOfNotNull(
                ViewModelScopes.sessionKey(sessionKey),
                activeFlightId?.let { ViewModelScopes.briefingKey(sessionKey, it) },
            ),
        )
    }

    val appContext = LocalContext.current.applicationContext
    val selectedBriefingVm: BriefingViewModel? = activeFlightId?.let { fId ->
        viewModel(viewModelStoreOwner = checkNotNull(briefingOwner), key = "briefing") {
            BriefingViewModel(
                flightId = fId,
                repository = appState.repository,
                initialFlight = resolvedFlightForBriefing,
                helpStore = appState.helpStore,
                autoDownloadAllowed = { AutoDownloadGate.allowed(appContext) },
            )
        }
    }

    // Each opened flight counts toward the rating prompt's "used it for 3 flights".
    LaunchedEffect(selectedBriefingVm) {
        val vm = selectedBriefingVm ?: return@LaunchedEffect
        val flight = vm.flight.filterNotNull().first()
        ReviewPromptStore.shared?.briefingOpened(flight)
    }

    LaunchedEffect(selectedBriefingVm, activeFlightId, activePackTimestamp, activeOpenObserved) {
        val vm = selectedBriefingVm ?: return@LaunchedEffect
        vm.applyLaunchOptions(
            preferredTimestamp = activePackTimestamp,
            openObserved = activeOpenObserved,
        )
        if (activeOpenObserved) {
            activeOpenObserved = false
        }
    }

    val currentScreen: RootScreen = when (currentRoute) {
        RootRoute.FLIGHTS -> RootScreen.Flights
        RootRoute.BRIEFING -> {
            val fId = activeFlightId
            if (fId != null) {
                RootScreen.Briefing(
                    flightId = fId,
                    flight = resolvedFlightForBriefing,
                    initialTimestamp = activePackTimestamp,
                    openObserved = activeOpenObserved,
                )
            } else {
                RootScreen.Flights
            }
        }
        RootRoute.TRIP -> {
            val tId = activeTripId
            if (tId != null) RootScreen.TripDetail(tId) else RootScreen.Flights
        }
        RootRoute.PAST -> RootScreen.PastFlights
        RootRoute.MAP_FORECAST -> RootScreen.PanEuropeanMap(PanEuropeanMapMode.FORECAST)
        RootRoute.MAP_HISTORICAL -> RootScreen.PanEuropeanMap(PanEuropeanMapMode.HISTORICAL)
        RootRoute.MAP_NOW -> RootScreen.PanEuropeanMap(PanEuropeanMapMode.NOW)
        RootRoute.AIRCRAFT -> RootScreen.AircraftList
        RootRoute.WHATS_NEW -> RootScreen.WhatsNew
        RootRoute.SETTINGS -> RootScreen.Settings
    }

    // Add / Edit Flight modal sheet state (flight IDs saved across rotation)
    var showAddFlightSheet by rememberSaveable(sessionKey) { mutableStateOf(false) }
    var editingFlightId by rememberSaveable(sessionKey) { mutableStateOf<String?>(null) }
    var nextLegSourceFlightId by rememberSaveable(sessionKey) { mutableStateOf<String?>(null) }
    var duplicateSourceFlightId by rememberSaveable(sessionKey) { mutableStateOf<String?>(null) }
    var editingFlightMem by remember(sessionKey) { mutableStateOf<FlightResponse?>(null) }
    var nextLegSourceFlightMem by remember(sessionKey) { mutableStateOf<FlightResponse?>(null) }
    var duplicateSourceFlightMem by remember(sessionKey) { mutableStateOf<FlightResponse?>(null) }

    val resolvedEditingFlight = editingFlightMem?.takeIf { it.id == editingFlightId }
        ?: editingFlightId?.let { id -> allFlights.firstOrNull { it.id == id } }
    val resolvedNextLegSourceFlight = nextLegSourceFlightMem?.takeIf { it.id == nextLegSourceFlightId }
        ?: nextLegSourceFlightId?.let { id -> allFlights.firstOrNull { it.id == id } }
    val resolvedDuplicateSourceFlight = duplicateSourceFlightMem?.takeIf { it.id == duplicateSourceFlightId }
        ?: duplicateSourceFlightId?.let { id -> allFlights.firstOrNull { it.id == id } }

    /** Open the add / edit / duplicate sheet; exactly one source (or none for a new flight). */
    fun openFlightSheet(
        editing: FlightResponse? = null,
        nextLegAfter: FlightResponse? = null,
        duplicateOf: FlightResponse? = null,
    ) {
        editingFlightId = editing?.id
        editingFlightMem = editing
        nextLegSourceFlightId = nextLegAfter?.id
        nextLegSourceFlightMem = nextLegAfter
        duplicateSourceFlightId = duplicateOf?.id
        duplicateSourceFlightMem = duplicateOf
        showAddFlightSheet = true
    }

    val sharedPreview by flightListViewModel.sharedPreview.collectAsState()

    /** The briefing route map's "Forecast map" (#998): the full map at its slot; Back returns here. */
    val openForecastMapFromBriefing: (NavigationTarget.ForecastMap) -> Unit = { target ->
        forecastMapViewModel.applyDeepLinkTarget(target)
        mapReturnRoute = currentRoute
        currentRoute = RootRoute.MAP_FORECAST
    }

    fun openBriefing(
        flightId: String,
        flight: FlightResponse? = null,
        packTimestamp: String? = null,
        openObserved: Boolean = false,
        forceReload: Boolean = false,
        returnRoute: RootRoute = RootRoute.FLIGHTS,
    ) {
        briefingReturnRoute = returnRoute
        cachedFlightForBriefing = flight
        // Tapping the selected flight again from another screen is a fresh open: reload it, and
        // so is coming back from editing it (same id, new values, maybe a refresh queued).
        // The current composition may still hold the cleared VM for one frame; the next one
        // finds no owner under this key, creates a new one and with it a fresh BriefingViewModel.
        if (activeFlightId == flightId && (forceReload || currentRoute != RootRoute.BRIEFING)) {
            viewModelScopes.clear(ViewModelScopes.briefingKey(sessionKey, flightId))
        }
        activeFlightId = flightId
        activePackTimestamp = packTimestamp
        activeOpenObserved = openObserved
        currentRoute = RootRoute.BRIEFING
    }

    fun closeBriefingToFlights() {
        // Back on the list from a briefing: a moment the rating prompt may ask.
        ReviewPromptStore.shared?.briefingClosed(selectedBriefingVm?.flight?.value ?: resolvedFlightForBriefing)
        activeFlightId = null
        activePackTimestamp = null
        activeOpenObserved = false
        flightListViewModel.loadFlights()
        currentRoute = briefingReturnRoute
        briefingReturnRoute = RootRoute.FLIGHTS
    }

    /** "See all" / "Search past" on the list's Past section (#1032), carrying its search. */
    fun openPastFlights(query: String) {
        pastFlightsViewModel.update { it.copy(query = query.trim()) }
        currentRoute = RootRoute.PAST
    }

    // Consume deep-link / universal-link navigation target
    LaunchedEffect(pendingNav) {
        val target = appState.consumePendingNavigation() ?: return@LaunchedEffect
        when (target) {
            is NavigationTarget.Briefing -> {
                openBriefing(
                    flightId = target.flightId,
                    packTimestamp = target.packTimestamp,
                    openObserved = target.openObserved,
                )
            }
            is NavigationTarget.Trip -> {
                activeTripId = target.tripId
                currentRoute = RootRoute.TRIP
            }
            is NavigationTarget.SharedFlight -> {
                flightListViewModel.loadSharedFlightPreview(target.code)
            }
            is NavigationTarget.SharedTrip -> {
                activeTripId = target.code
                currentRoute = RootRoute.TRIP
            }
            is NavigationTarget.ForecastMap -> {
                forecastMapViewModel.applyDeepLinkTarget(target)
                mapReturnRoute = RootRoute.FLIGHTS
                currentRoute = RootRoute.MAP_FORECAST
            }
            is NavigationTarget.HistoricalMap -> {
                historicalMapViewModel.applyDeepLinkTarget(target)
                currentRoute = RootRoute.MAP_HISTORICAL
            }
            is NavigationTarget.NowMap -> {
                nowMapViewModel.applyDeepLinkTarget(target)
                currentRoute = RootRoute.MAP_NOW
            }
        }
    }

    val configuration = LocalConfiguration.current
    val isExpandedScreen = configuration.screenWidthDp >= 840 && configuration.smallestScreenWidthDp >= 600

    // Predictive back / system Back button handling for single-pane and modal screens
    val shouldInterceptBack = when (currentScreen) {
        RootScreen.Flights -> false
        is RootScreen.Briefing -> !isExpandedScreen
        else -> true
    }
    BackHandler(enabled = shouldInterceptBack) {
        when (currentScreen) {
            is RootScreen.TripDetail -> {
                flightListViewModel.loadFlights()
                currentRoute = RootRoute.FLIGHTS
            }
            is RootScreen.Briefing -> {
                closeBriefingToFlights()
            }
            is RootScreen.PanEuropeanMap -> {
                currentRoute = mapReturnRoute
                mapReturnRoute = RootRoute.FLIGHTS
            }
            else -> {
                currentRoute = RootRoute.FLIGHTS
            }
        }
    }

    when (val screen = currentScreen) {
        is RootScreen.PanEuropeanMap -> {
            PanEuropeanMapScreen(
                forecastViewModel = forecastMapViewModel,
                historicalViewModel = historicalMapViewModel,
                nowViewModel = nowMapViewModel,
                apiClient = if (isMockMode || isGuestBrowsing) null else appState.apiClient,
                initialMode = screen.initialMode,
                mapCatalog = mapCatalog,
                onBack = {
                    currentRoute = mapReturnRoute
                    mapReturnRoute = RootRoute.FLIGHTS
                },
            )
        }
        RootScreen.AircraftList -> {
            AircraftListScreen(
                viewModel = aircraftViewModel,
                onBack = { currentRoute = RootRoute.FLIGHTS },
            )
        }
        RootScreen.WhatsNew -> {
            WhatsNewScreen(
                whatsNewStore = appState.whatsNewStore,
                apiClient = appState.apiClient,
                onBack = { currentRoute = RootRoute.FLIGHTS },
            )
        }
        RootScreen.Settings -> {
            SettingsScreen(
                appState = appState,
                onBack = { currentRoute = RootRoute.FLIGHTS },
                onOpenAircraft = { currentRoute = RootRoute.AIRCRAFT },
                onOpenWhatsNew = { currentRoute = RootRoute.WHATS_NEW },
            )
        }
        RootScreen.PastFlights -> {
            PastFlightsScreen(
                viewModel = pastFlightsViewModel,
                onBack = { currentRoute = RootRoute.FLIGHTS },
                onOpenFlight = { flightId ->
                    openBriefing(
                        flightId = flightId,
                        flight = allFlights.firstOrNull { it.id == flightId },
                        returnRoute = RootRoute.PAST,
                    )
                },
            )
        }
        is RootScreen.TripDetail -> {
            TripDetailScreen(
                tripId = screen.tripId,
                viewModel = tripsViewModel,
                onBack = {
                    flightListViewModel.loadFlights()
                    currentRoute = RootRoute.FLIGHTS
                },
                onOpenFlight = { flight ->
                    openBriefing(flightId = flight.id, flight = flight)
                },
                onAddNextLeg = { prevLeg -> openFlightSheet(nextLegAfter = prevLeg) },
            )
        }
        RootScreen.Flights,
        is RootScreen.Briefing,
        -> {
            if (isExpandedScreen) {
                // Two-pane tablet / foldable layout: FlightList on left, BriefingContainer on right
                Row(modifier = Modifier.fillMaxSize()) {
                    FlightListScreen(
                        viewModel = flightListViewModel,
                        selectedFlightId = activeFlightId,
                        unseenWhatsNewCount = unseenWhatsNew,
                        onFlightClick = { flight ->
                            // A row showing the "Debrief" nudge opens on the Observed tab's
                            // Debrief section (#1024), like the debrief push.
                            openBriefing(flightId = flight.id, flight = flight, openObserved = flight.needsDebrief)
                        },
                        onAddFlightClick = { openFlightSheet() },
                        onEditFlightClick = { flight -> openFlightSheet(editing = flight) },
                        onDuplicateFlightClick = { flight -> openFlightSheet(duplicateOf = flight) },
                        onAddNextLegClick = { flight -> openFlightSheet(nextLegAfter = flight) },
                        onOpenTripClick = { tripId ->
                            activeTripId = tripId
                            currentRoute = RootRoute.TRIP
                        },
                        onOpenMapsClick = {
                            currentRoute = RootRoute.MAP_FORECAST
                        },
                        onOpenPastClick = { query -> openPastFlights(query) },
                        onOpenWhatsNewClick = {
                            currentRoute = RootRoute.WHATS_NEW
                        },
                        onOpenSettingsClick = {
                            currentRoute = RootRoute.SETTINGS
                        },
                        websiteUrl = appState.baseUrl,
                        feedbackApiClient = if (isMockMode || isGuestBrowsing) null else appState.apiClient,
                        modifier = Modifier
                            .width(380.dp)
                            .fillMaxHeight(),
                    )
                    VerticalDivider()
                    Box(modifier = Modifier.weight(1f).fillMaxHeight()) {
                        val vm = selectedBriefingVm
                        if (vm != null && briefingOwner != null) {
                            BriefingPane(
                                vm,
                                briefingOwner,
                                onBack = { closeBriefingToFlights() },
                                showBackButton = false,
                                onEditFlight = { flight -> openFlightSheet(editing = flight) },
                                onDuplicateFlight = { flight -> openFlightSheet(duplicateOf = flight) },
                                onOpenForecastMap = openForecastMapFromBriefing,
                            )
                        } else {
                            Surface(
                                modifier = Modifier.fillMaxSize(),
                                color = MaterialTheme.colorScheme.background,
                            ) {
                                Box(contentAlignment = Alignment.Center) {
                                    Text(
                                        text = "Select a flight to view its weather briefing",
                                        style = MaterialTheme.typography.bodyLarge,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        modifier = Modifier.padding(24.dp),
                                    )
                                }
                            }
                        }
                    }
                }
            } else {
                // Phone single-pane layout
                val vm = selectedBriefingVm
                if (screen is RootScreen.Briefing && vm != null && briefingOwner != null) {
                    BriefingPane(
                        vm,
                        briefingOwner,
                        onBack = { closeBriefingToFlights() },
                        showBackButton = true,
                        onEditFlight = { flight -> openFlightSheet(editing = flight) },
                        onDuplicateFlight = { flight -> openFlightSheet(duplicateOf = flight) },
                        onOpenForecastMap = openForecastMapFromBriefing,
                    )
                } else {
                    FlightListScreen(
                        viewModel = flightListViewModel,
                        selectedFlightId = activeFlightId,
                        unseenWhatsNewCount = unseenWhatsNew,
                        onFlightClick = { flight ->
                            // A row showing the "Debrief" nudge opens on the Observed tab's
                            // Debrief section (#1024), like the debrief push.
                            openBriefing(flightId = flight.id, flight = flight, openObserved = flight.needsDebrief)
                        },
                        onAddFlightClick = { openFlightSheet() },
                        onEditFlightClick = { flight -> openFlightSheet(editing = flight) },
                        onDuplicateFlightClick = { flight -> openFlightSheet(duplicateOf = flight) },
                        onAddNextLegClick = { flight -> openFlightSheet(nextLegAfter = flight) },
                        onOpenTripClick = { tripId ->
                            activeTripId = tripId
                            currentRoute = RootRoute.TRIP
                        },
                        onOpenMapsClick = {
                            currentRoute = RootRoute.MAP_FORECAST
                        },
                        onOpenPastClick = { query -> openPastFlights(query) },
                        onOpenWhatsNewClick = {
                            currentRoute = RootRoute.WHATS_NEW
                        },
                        onOpenSettingsClick = {
                            currentRoute = RootRoute.SETTINGS
                        },
                        websiteUrl = appState.baseUrl,
                        feedbackApiClient = if (isMockMode || isGuestBrowsing) null else appState.apiClient,
                    )
                }
            }
        }
    }

    if (showAddFlightSheet) {
        val context = LocalContext.current
        val addVm = remember(editingFlightId, nextLegSourceFlightId, duplicateSourceFlightId) {
            AddFlightViewModel(
                repository = appState.repository,
                apiClient = if (isMockMode || isGuestBrowsing) null else appState.apiClient,
                airportDb = appState.airportDb,
                // The process-lived app state, so a queued re-brief retry survives the sheet.
                backgroundScope = appState.viewModelScope,
            ).also { vm ->
                resolvedEditingFlight?.let { vm.loadExistingFlight(it) }
                resolvedNextLegSourceFlight?.let { vm.populateNextLeg(it) }
                resolvedDuplicateSourceFlight?.let { vm.loadDuplicateOf(it) }
            }
        }
        AddFlightSheet(
            viewModel = addVm,
            onDismiss = { showAddFlightSheet = false },
            onFlightSaved = { saved ->
                addVm.saveWarning.value?.let { Toast.makeText(context, it, Toast.LENGTH_LONG).show() }
                showAddFlightSheet = false
                flightListViewModel.loadFlights()
                openBriefing(flightId = saved.id, flight = saved, forceReload = true)
            },
        )
    }

    sharedPreview?.let { preview ->
        SharedFlightPreviewSheet(
            preview = preview,
            onAcceptSubscribe = { code ->
                flightListViewModel.acceptSharedFlight(code) { flight ->
                    openBriefing(flightId = flight.id, flight = flight)
                }
            },
            onCopyOwn = { code ->
                flightListViewModel.copySharedFlight(code) { flight ->
                    openBriefing(flightId = flight.id, flight = flight)
                }
            },
            onViewReadOnly = { prev ->
                flightListViewModel.clearSharedPreview()
                openBriefing(flightId = prev.flight.id, flight = prev.flight)
            },
            onDismiss = { flightListViewModel.clearSharedPreview() },
        )
    }
}

/** The briefing, with nested `viewModel()` calls (cross-section) scoped to the briefing's own owner. */
@Composable
private fun BriefingPane(
    viewModel: BriefingViewModel,
    owner: ViewModelStoreOwner,
    onBack: () -> Unit,
    showBackButton: Boolean,
    onEditFlight: (FlightResponse) -> Unit,
    onDuplicateFlight: (FlightResponse) -> Unit,
    onOpenForecastMap: (NavigationTarget.ForecastMap) -> Unit,
) {
    CompositionLocalProvider(LocalViewModelStoreOwner provides owner) {
        BriefingContainerScreen(
            viewModel = viewModel,
            onBack = onBack,
            showBackButton = showBackButton,
            onEditFlight = onEditFlight,
            onDuplicateFlight = onDuplicateFlight,
            onOpenForecastMap = onOpenForecastMap,
        )
    }
}

/** The Activity behind a Compose context (themes and dialogs wrap it). */
private tailrec fun Context.findActivity(): Activity? = when (this) {
    is Activity -> this
    is ContextWrapper -> baseContext.findActivity()
    else -> null
}
