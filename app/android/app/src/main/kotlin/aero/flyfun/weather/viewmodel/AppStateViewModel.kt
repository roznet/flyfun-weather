package aero.flyfun.weather.viewmodel

import android.content.Context
import android.util.Log
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import aero.flyfun.common.AuthConfig
import aero.flyfun.common.FileTokenStore
import aero.flyfun.common.FlyFunAuthService
import aero.flyfun.common.InMemoryTokenStore
import aero.flyfun.common.JwtClaims
import aero.flyfun.common.TokenStore
import aero.flyfun.weather.data.AirportDatabaseService
import aero.flyfun.weather.data.ShowcaseBriefingRepository
import aero.flyfun.weather.data.ShowcaseFixture
import aero.flyfun.weather.data.AndroidTokenStore
import aero.flyfun.weather.data.ApiClient
import aero.flyfun.weather.data.BriefingCache
import aero.flyfun.weather.data.BriefingRepository
import aero.flyfun.weather.data.CachingBriefingRepository
import aero.flyfun.weather.data.FixtureBriefingData
import aero.flyfun.weather.data.FixtureBriefingRepository
import aero.flyfun.weather.data.FixtureSetupRepository
import aero.flyfun.weather.data.FixtureTripRepository
import aero.flyfun.weather.data.HelpCatalogStore
import aero.flyfun.weather.data.OnlineBriefingRepository
import aero.flyfun.weather.data.OnlineSetupRepository
import aero.flyfun.weather.data.OnlineTripRepository
import aero.flyfun.weather.data.SetupRepository
import aero.flyfun.weather.data.TripRepository
import aero.flyfun.weather.data.WhatsNewStore
import aero.flyfun.weather.model.NavigationTarget
import aero.flyfun.weather.model.PendingNavigation
import aero.flyfun.weather.model.UniversalLinkRouter
import aero.flyfun.weather.model.UserPreferencesResponse
import java.io.File
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking

/**
 * Auth state and global app dependencies equivalent to iOS `AppState`.
 */
class AppStateViewModel(
    private val context: Context? = null,
    val baseUrl: String = ApiClient.DEFAULT_BASE_URL,
    tokenStoreOverride: TokenStore? = null,
    private val cacheRootOverride: File? = null,
    val authService: FlyFunAuthService = FlyFunAuthService(
        AuthConfig(baseUrl = baseUrl, callbackScheme = "flyfunweather"),
    ),
    initialMockMode: Boolean = false,
    private val scopeOverride: CoroutineScope? = null,
) : ViewModel() {

    private val scope: CoroutineScope
        get() = scopeOverride ?: viewModelScope

    val tokenStore: TokenStore = tokenStoreOverride ?: run {
        if (context != null) {
            AndroidTokenStore(context)
        } else {
            InMemoryTokenStore()
        }
    }

    val apiClient: ApiClient = ApiClient(
        baseUrl = baseUrl,
        tokenStore = tokenStore,
        onUnauthorized = { handleUnauthorized() },
    )

    private val _isAuthenticated = MutableStateFlow(false)
    val isAuthenticated: StateFlow<Boolean> = _isAuthenticated.asStateFlow()

    private val _isGuestBrowsing = MutableStateFlow(false)
    val isGuestBrowsing: StateFlow<Boolean> = _isGuestBrowsing.asStateFlow()

    private val _isMockMode = MutableStateFlow(initialMockMode)
    val isMockMode: StateFlow<Boolean> = _isMockMode.asStateFlow()

    private val _isOfflineMode = MutableStateFlow(false)
    val isOfflineMode: StateFlow<Boolean> = _isOfflineMode.asStateFlow()

    private val _authError = MutableStateFlow<String?>(null)
    val authError: StateFlow<String?> = _authError.asStateFlow()

    private val _isAuthLoading = MutableStateFlow(false)
    val isAuthLoading: StateFlow<Boolean> = _isAuthLoading.asStateFlow()

    private val _magicLinkSent = MutableStateFlow(false)
    val magicLinkSent: StateFlow<Boolean> = _magicLinkSent.asStateFlow()

    private val _magicLinkEmail = MutableStateFlow("")
    val magicLinkEmail: StateFlow<String> = _magicLinkEmail.asStateFlow()

    private val _pendingOAuthState = MutableStateFlow<String?>(null)
    val pendingOAuthState: StateFlow<String?> = _pendingOAuthState.asStateFlow()

    private val _pendingNavTarget = MutableStateFlow<NavigationTarget?>(null)
    val pendingNavTarget: StateFlow<NavigationTarget?> = _pendingNavTarget.asStateFlow()

    private val _autorouterLinked = MutableStateFlow(false)
    val autorouterLinked: StateFlow<Boolean> = _autorouterLinked.asStateFlow()

    private val _userEmail = MutableStateFlow<String?>(null)
    val userEmail: StateFlow<String?> = _userEmail.asStateFlow()

    private val _userPreferences = MutableStateFlow<UserPreferencesResponse?>(null)
    val userPreferences: StateFlow<UserPreferencesResponse?> = _userPreferences.asStateFlow()

    private var pendingOAuthVerifier: String? = null

    /** Set by [buildAutorouterLinkUrl]: a callback this app session didn't start is ignored. */
    private var pendingAutorouterLink = false

    private val _autorouterLinkError = MutableStateFlow<String?>(null)
    /** Why the last Autorouter link attempt failed (callback `status=error`, or the redeem call). */
    val autorouterLinkError: StateFlow<String?> = _autorouterLinkError.asStateFlow()

    private val cacheRootDir: File?
        get() = cacheRootOverride ?: context?.filesDir?.let { File(it, "BriefingCache") }

    private val _cacheScope = MutableStateFlow("anon")
    val cacheScope: StateFlow<String> = _cacheScope.asStateFlow()

    @Volatile
    var briefingCache: BriefingCache? = null
        private set

    @Volatile
    private var fixtureBriefingRepo: BriefingRepository = FixtureBriefingRepository(mockLive = true)

    @Volatile
    private var fixtureTripRepo = FixtureTripRepository()

    @Volatile
    private var onlineBriefingRepo: BriefingRepository = OnlineBriefingRepository(apiClient)

    @Volatile
    private var onlineTripRepo: TripRepository = OnlineTripRepository(apiClient, null)

    private val onlineSetupRepo: SetupRepository = OnlineSetupRepository(apiClient)

    /** Setup is done for the mock account unless a UI test asks otherwise (`FLYFUN_MOCK_SETUP`). */
    @Volatile
    private var fixtureSetupRepo: SetupRepository = FixtureSetupRepository(setupCompleted = true)

    /**
     * First-run setup calls (#900). None in demo mode: a guest has no account to set up.
     */
    val setupRepository: SetupRepository?
        get() = when {
            _isGuestBrowsing.value -> null
            _isMockMode.value -> fixtureSetupRepo
            else -> onlineSetupRepo
        }

    private val _showSetupWizard = MutableStateFlow(false)

    private var setupCheckJob: Job? = null

    /** The first-run setup wizard is up: the account's `setup_completed` is false (#900). */
    val showSetupWizard: StateFlow<Boolean> = _showSetupWizard.asStateFlow()

    val repository: BriefingRepository
        get() = if (_isMockMode.value || _isGuestBrowsing.value) fixtureBriefingRepo else onlineBriefingRepo

    val tripRepository: TripRepository
        get() = if (_isMockMode.value || _isGuestBrowsing.value) fixtureTripRepo else onlineTripRepo

    val airportDb: AirportDatabaseService? = context?.let { AirportDatabaseService(it) }
    val helpStore: HelpCatalogStore? = context?.let { HelpCatalogStore(it) }
    val whatsNewStore: WhatsNewStore? = context?.let { WhatsNewStore(it) }

    init {
        // Clean up legacy cacheDir-based briefing cache directories if present from older builds
        context?.cacheDir?.let { legacyCacheParent ->
            scope.launch(Dispatchers.IO) {
                runCatching {
                    File(legacyCacheParent, "briefing_cache").takeIf { it.exists() }?.deleteRecursively()
                    File(legacyCacheParent, "BriefingCache").takeIf { it.exists() }?.deleteRecursively()
                }
            }
        }
        val existingToken = tokenStore.getToken()
        if (!existingToken.isNullOrBlank()) {
            rebuildUserScopedRepositories(existingToken)
            _isAuthenticated.value = true
            _userEmail.value = extractEmailFromToken(existingToken)
            refreshUserSupportData()
            checkSetupNeeded()
        } else {
            rebuildUserScopedRepositories(null)
            if (initialMockMode) {
                _isAuthenticated.value = true
            }
        }
    }

    private fun rebuildUserScopedRepositories(token: String?) {
        val scopeKey = token?.takeIf { it.isNotBlank() }?.let { JwtClaims.cacheScope(it) } ?: "anon"
        _cacheScope.value = scopeKey
        val root = cacheRootDir
        val cache = if (root != null) BriefingCache(root, scope = scopeKey) else null
        briefingCache = cache
        val online = OnlineBriefingRepository(apiClient)
        onlineBriefingRepo = if (cache != null) {
            CachingBriefingRepository(
                online = online,
                cache = cache,
                isOnline = { !_isOfflineMode.value },
            )
        } else {
            online
        }
        onlineTripRepo = OnlineTripRepository(apiClient, cache)
    }

    private fun extractEmailFromToken(token: String): String? {
        val payload = JwtClaims.unverifiedPayload(token) ?: return null
        val str = payload["email"]?.toString()?.trim('"')
            ?: payload["sub"]?.toString()?.trim('"')
        return str?.takeIf { it.isNotBlank() }
    }

    fun refreshUserSupportData() {
        if (_isMockMode.value || _isGuestBrowsing.value || !_isAuthenticated.value) return
        scope.launch {
            runCatching { apiClient.getPreferences() }.onSuccess { prefs ->
                _userPreferences.value = prefs
                _autorouterLinked.value = prefs.autorouterConnected
            }
            airportDb?.let { db -> runCatching { db.ensureLoaded(apiClient) } }
            helpStore?.let { store -> runCatching { store.refreshIfNeeded(apiClient) } }
            whatsNewStore?.let { store -> runCatching { store.checkStatus(apiClient) } }
            // Position fixes a killed process left queued on disk (#889).
            context?.let { ctx ->
                runCatching {
                    aero.flyfun.weather.service.FlightTrackingService.uploadPersistedFixes(ctx, apiClient)
                }
                // This device's FCM token, so the server can push to it.
                runCatching {
                    aero.flyfun.weather.service.PushNotificationManager.registerCurrentToken(ctx, apiClient)
                }
            }
        }
    }

    /**
     * Offer the first-run setup wizard when this account hasn't done it on any client (#900). Read
     * once per sign-in from `/auth/me`; offline or on any error the wizard simply isn't shown this
     * time. A late answer for a session that has since changed (sign-out, a UI test's reseed) is
     * dropped.
     */
    fun checkSetupNeeded() {
        // One check at a time: an earlier one answering after this sign-in (or after a dismiss)
        // must not raise the wizard again.
        setupCheckJob?.cancel()
        if (!_isAuthenticated.value) return
        val repo = setupRepository ?: return
        setupCheckJob = scope.launch {
            runCatching { repo.setupCompleted() }
                .onSuccess { done ->
                    if (!done && setupRepository === repo && _isAuthenticated.value) _showSetupWizard.value = true
                }
                .onFailure { err ->
                    if (err is CancellationException) throw err
                    // android.util.Log is a stub in JVM unit tests; never let logging fail the check.
                    runCatching { Log.w(TAG, "Setup check failed, wizard not offered this launch: ${err.message}") }
                }
        }
    }

    /** The wizard finished or was skipped (it has already told the server). */
    fun dismissSetupWizard() {
        setupCheckJob?.cancel()
        _showSetupWizard.value = false
    }

    /** Build the Google OAuth URL for Chrome Custom Tabs and store the state nonce + PKCE verifier. */
    fun startGoogleLogin(): String {
        _authError.value = null
        val state = authService.generateStateNonce()
        val (verifier, challenge) = authService.generatePkcePair()
        _pendingOAuthState.value = state
        pendingOAuthVerifier = verifier
        return authService.buildAuthorizeUrl(
            provider = "google",
            state = state,
            codeChallenge = challenge,
        )
    }

    /** Request an email magic link + 6-digit code. */
    fun requestMagicLink(email: String) {
        val trimmed = email.trim()
        if (trimmed.isBlank()) {
            _authError.value = "Please enter your email address."
            return
        }
        _authError.value = null
        _isAuthLoading.value = true
        _magicLinkEmail.value = trimmed
        scope.launch {
            runCatching {
                authService.requestMagicLinkCode(trimmed)
            }.onSuccess {
                _magicLinkSent.value = true
                _isAuthLoading.value = false
            }.onFailure { err ->
                // Fall back to standard magic link endpoint if code endpoint fails
                runCatching {
                    authService.requestMagicLink(trimmed)
                }.onSuccess {
                    _magicLinkSent.value = true
                    _isAuthLoading.value = false
                }.onFailure { fallbackErr ->
                    _authError.value = err.message ?: fallbackErr.message ?: "Failed to send login link"
                    _isAuthLoading.value = false
                }
            }
        }
    }

    /** Exchange a 6-digit magic link code for a JWT token. */
    fun verifyMagicLinkCode(email: String = _magicLinkEmail.value, code: String) {
        val trimmedEmail = email.trim()
        val trimmedCode = code.trim()
        if (trimmedEmail.isBlank() || trimmedCode.isBlank()) {
            _authError.value = "Please enter the verification code."
            return
        }
        _authError.value = null
        _isAuthLoading.value = true
        scope.launch {
            runCatching {
                authService.consumeMagicLinkCode(trimmedEmail, trimmedCode)
            }.onSuccess { jwt ->
                completeLogin(jwt)
            }.onFailure { err ->
                _authError.value = err.message ?: "Invalid verification code"
                _isAuthLoading.value = false
            }
        }
    }

    /** Dev login (local development server or mock fallback). */
    fun loginWithDevToken() {
        _authError.value = null
        _isAuthLoading.value = true
        scope.launch {
            runCatching {
                authService.fetchDevToken()
            }.onSuccess { jwt ->
                completeLogin(jwt)
            }.onFailure { err ->
                _authError.value = err.message ?: "Dev login failed"
                _isAuthLoading.value = false
            }
        }
    }

    /** Start guest browsing / demo mode with rich fixture data. */
    fun enterDemoMode() {
        _authError.value = null
        _isGuestBrowsing.value = true
        _isMockMode.value = true
        _isAuthenticated.value = true
    }

    fun setMockMode(enabled: Boolean) {
        _isMockMode.value = enabled
        if (enabled) {
            _isAuthenticated.value = true
        } else if (tokenStore.getToken().isNullOrBlank()) {
            _isAuthenticated.value = false
            _isGuestBrowsing.value = false
        }
    }

    fun setOfflineMode(offline: Boolean) {
        _isOfflineMode.value = offline
    }

    /**
     * A UI-test launch (#895), the twin of iOS `AppState.setupUITestSession`. With [UiTestLaunch.mock]
     * the app renders past the login gate on fresh fixture repositories, so every journey starts
     * from the same seeded data even when the instrumentation process (and this process-lived
     * state) outlives the previous test's activity. Never writes the token store: a developer's
     * signed-in emulator stays signed in. Without `mock` it changes nothing (live-dev mode: the
     * normal auth gate against the selected server).
     */
    fun startUiTestSession(launch: UiTestLaunch) {
        if (!launch.mock) return
        fixtureBriefingRepo = if (launch.showcasePaths.isNotEmpty()) {
            // A broken showcase file must fail the screenshot run loudly.
            ShowcaseBriefingRepository(launch.showcasePaths.map { ShowcaseFixture.load(it) })
        } else {
            val fixtures = FixtureBriefingRepository(mockLive = launch.mockLive)
            if (launch.offline) offlineFixtureRepository(fixtures) else fixtures
        }
        fixtureTripRepo = FixtureTripRepository()
        fixtureSetupRepo = FixtureSetupRepository(setupCompleted = !launch.setupPending)
        _showSetupWizard.value = false
        _authError.value = null
        _isGuestBrowsing.value = false
        _isOfflineMode.value = launch.offline
        _isMockMode.value = true
        _isAuthenticated.value = true
        checkSetupNeeded()
    }

    /**
     * The fixtures as a pilot who saved the briefed flight and then lost the network sees them
     * (#895): its pack is downloaded into a scratch disk cache, then read back through the real
     * [CachingBriefingRepository] with offline mode on, so a broken cache read fails the journey.
     * Blocks while it seeds (debug UI-test launches only). Without a cache directory (JVM tests
     * with no context) the plain fixtures are served.
     */
    private fun offlineFixtureRepository(fixtures: BriefingRepository): BriefingRepository {
        val root = cacheRootDir ?: return fixtures
        val cache = BriefingCache(root, scope = UI_TEST_CACHE_SCOPE)
        runBlocking {
            cache.clearAll()
            val online = CachingBriefingRepository(online = fixtures, cache = cache)
            val saved = online.listFlights().first { it.id == FixtureBriefingData.FLIGHT_ID }
            online.getFlight(saved.id)
            online.listPacks(saved.id)
            val pack = online.latestPack(saved.id)
            online.downloadPack(saved.id, pack.fetchTimestamp, flightTitle = saved.id, assessment = null, packMeta = pack)
        }
        return CachingBriefingRepository(online = fixtures, cache = cache, isOnline = { !_isOfflineMode.value })
    }

    /** Directly accept a JWT token (e.g. from OAuth callback or deep link). */
    fun completeLogin(jwt: String) {
        tokenStore.setToken(jwt)
        rebuildUserScopedRepositories(jwt)
        _isGuestBrowsing.value = false
        _isMockMode.value = false
        _isAuthenticated.value = true
        _isAuthLoading.value = false
        _magicLinkSent.value = false
        _authError.value = null
        _userEmail.value = extractEmailFromToken(jwt)
        _showSetupWizard.value = false
        refreshUserSupportData()
        checkSetupNeeded()
    }

    /**
     * Handle incoming deep link or universal link (`flyfunweather://...` or `https://weather.flyfun.aero/...`).
     */
    fun handleIncomingUri(uriString: String) {
        // 1. Check OAuth callback (`flyfunweather://auth/callback?...`)
        val callbackParams = authService.parseCallbackUri(uriString)
        if (callbackParams != null) {
            handleAuthCallback(uriString)
            return
        }

        // 2. Autorouter link callback (`flyfunweather://autorouter/callback?status=authorized&code=...`,
        //    or `status=error&reason=...`). The code is redeemed with this app's bearer, so only the
        //    user who started the link can complete it (flyfun-common `autorouter.py`).
        if (uriString.startsWith("$AUTOROUTER_CALLBACK_SCHEME://autorouter/callback")) {
            if (!pendingAutorouterLink) return
            pendingAutorouterLink = false
            val code = extractQueryParam(uriString, "code")
            if (extractQueryParam(uriString, "status") != "authorized" || code.isNullOrBlank()) {
                _autorouterLinkError.value = autorouterLinkErrorMessage(extractQueryParam(uriString, "reason"))
                return
            }
            scope.launch {
                runCatching { apiClient.completeAutorouterLink(code) }
                    .onSuccess {
                        _autorouterLinked.value = true
                        _autorouterLinkError.value = null
                    }
                    .onFailure { _autorouterLinkError.value = "Couldn't connect Autorouter: ${it.message}" }
            }
            return
        }

        // 3. Check Universal Links (briefings, trips, shares, maps)
        val navTarget = UniversalLinkRouter.navigationTarget(uriString)
        if (navTarget != null) {
            PendingNavigation.post(navTarget)
            _pendingNavTarget.value = navTarget
        }
    }

    /** Open [target] once the UI is up (a notification tap); same path as a link. */
    fun navigateTo(target: NavigationTarget) {
        PendingNavigation.post(target)
        _pendingNavTarget.value = target
    }

    fun consumePendingNavigation(): NavigationTarget? {
        val target = PendingNavigation.consume() ?: _pendingNavTarget.value
        _pendingNavTarget.value = null
        return target
    }

    private fun handleAuthCallback(uriString: String) {
        _isAuthLoading.value = true
        _authError.value = null
        val expectedState = _pendingOAuthState.value
        val codeVerifier = pendingOAuthVerifier
        scope.launch {
            runCatching {
                val params = authService.parseCallbackUri(uriString)
                // Scope guard for direct token callbacks (`flyfunweather://auth?token=...`)
                if (params?.token != null) {
                    if (!JwtClaims.shouldAcceptDeepLinkToken(params.token!!, _isAuthenticated.value)) {
                        throw IllegalStateException("Scoped token ignored while already authenticated")
                    }
                    return@runCatching params.token!!
                }
                authService.handleCallback(
                    callbackUri = uriString,
                    expectedState = expectedState.orEmpty(),
                    codeVerifier = codeVerifier,
                )
            }.onSuccess { jwt ->
                _pendingOAuthState.value = null
                pendingOAuthVerifier = null
                completeLogin(jwt)
            }.onFailure { err ->
                _isAuthLoading.value = false
                _authError.value = err.message ?: "Authentication failed"
            }
        }
    }

    /**
     * Start Autorouter account linking: the server returns a short-lived URL (a signed ticket, since
     * the browser can't send the app's bearer) that ends at the `flyfunweather://autorouter/callback`.
     */
    suspend fun buildAutorouterLinkUrl(): String? {
        _autorouterLinkError.value = null
        val url = apiClient.createAutorouterLinkTicket(AUTOROUTER_CALLBACK_SCHEME).url.takeIf { it.isNotBlank() }
        pendingAutorouterLink = url != null
        return url
    }

    fun unlinkAutorouter() {
        scope.launch {
            runCatching { apiClient.unlinkAutorouter() }.onSuccess {
                _autorouterLinked.value = false
            }
        }
    }

    fun resetMagicLinkState() {
        _magicLinkSent.value = false
        _authError.value = null
    }

    fun clearAuthError() {
        _authError.value = null
    }

    fun logout() {
        context?.let { ctx ->
            runCatching { aero.flyfun.weather.service.FlightTrackingService.stopTracking(ctx) }
            scope.launch { aero.flyfun.weather.service.FlightTrackingService.discardPersistedFixes(ctx) }
            scope.launch { aero.flyfun.weather.service.PushNotificationManager.forgetDeviceToken(ctx) }
        }
        tokenStore.clearToken()
        rebuildUserScopedRepositories(null)
        _isAuthenticated.value = false
        _isGuestBrowsing.value = false
        _isMockMode.value = false
        _magicLinkSent.value = false
        _userEmail.value = null
        _userPreferences.value = null
        _autorouterLinked.value = false
        _authError.value = null
        _showSetupWizard.value = false
    }

    /**
     * Delete the user's account on the server, then log out locally. Mirrors iOS
     * `AppState.deleteAccount()`: the account is gone, so this user's cache goes too
     * rather than waiting for the janitor. Throws on a server failure, leaving the user
     * signed in.
     */
    suspend fun deleteAccount() {
        apiClient.deleteAccount()
        runCatching { briefingCache?.clearAll() }
        logout()
    }

    private fun handleUnauthorized() {
        if (!_isMockMode.value && !_isGuestBrowsing.value) {
            logout()
        }
    }

    private fun extractQueryParam(uri: String, key: String): String? {
        val qIdx = uri.indexOf('?')
        if (qIdx < 0) return null
        val query = uri.substring(qIdx + 1).substringBefore('#')
        for (pair in query.split('&')) {
            val parts = pair.split('=', limit = 2)
            if (parts.size == 2 && parts[0] == key) {
                return java.net.URLDecoder.decode(parts[1], "UTF-8")
            }
        }
        return null
    }

    private fun autorouterLinkErrorMessage(reason: String?): String = when (reason) {
        "denied" -> "Autorouter access wasn't granted. Try again and choose Allow on autorouter.aero."
        "expired" -> "The connection request timed out. Please try again."
        else -> "Couldn't connect Autorouter. Please try again."
    }

    private companion object {
        /** Registered in the manifest and on the server's allowed callback schemes (as on iOS). */
        const val AUTOROUTER_CALLBACK_SCHEME = "flyfunweather"
        const val TAG = "AppState"
        /** Cache scope of the mock offline launch, apart from any signed-in user's. */
        const val UI_TEST_CACHE_SCOPE = "uitest"
    }
}
