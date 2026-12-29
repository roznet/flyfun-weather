import CryptoKit
import FlyFunCommon
import Foundation
import OSLog
import UIKit
import UserNotifications

#if DEBUG
/// Server environment toggle, available only in simulator builds.
enum ServerEnvironment: String, CaseIterable {
    case production = "prod"
    case development = "dev"

    var baseURL: URL {
        switch self {
        case .production:
            URL(string: "https://weather.flyfun.aero")!
        case .development:
            URL(string: "https://localhost.ro-z.me:8443")!
        }
    }

    var label: String {
        switch self {
        case .production: "Production"
        case .development: "Local Dev"
        }
    }
}
#endif

/// Central app state: authentication, API client, repository.
@Observable
@MainActor
final class AppState {
    // MARK: - Auth (FlyFunCommon)

    @ObservationIgnored let tokenStore: KeychainBearerTokenStore
    @ObservationIgnored private(set) var rollingSession: RollingBearerSession!
    @ObservationIgnored private let callbackParser = AuthCallbackParser(
        customScheme: "flyfunweather",
        universalLinkHost: "weather.flyfun.aero"
    )

    /// Mirror of the keychain JWT — observable so SwiftUI re-renders on
    /// login/logout. Don't pass this around for API auth; use `apiClient`,
    /// which always reads through the live `RollingBearerSession`.
    private(set) var jwt: String?

    // MARK: - State

    private(set) var apiClient: APIClient?
    private(set) var repository: (any BriefingRepository)? {
        didSet {
            let scope = Self.cacheScope(forToken: tokenStore.token ?? "")
            livePositions = repository.map { LivePositionService(repository: $0, scope: scope) }
        }
    }
    /// Sends GPS fixes to the server (#761), one per signed-in repository, so
    /// a fix taken on any screen shares the flight's unsent queue.
    @ObservationIgnored private(set) var livePositions: LivePositionService?
    let userPreferences = UserPreferencesStore()
    /// First-run setup calls (#900); nil when signed out, like `repository`.
    @ObservationIgnored private(set) var setupRepository: (any SetupRepository)?
    /// The first-run setup wizard is up. Set by `checkSetupNeeded` when the
    /// account's `setup_completed` is false; cleared when the wizard finishes.
    var showSetupWizard = false
    /// Local device settings (e.g. offline auto-download mode). Server-side flags
    /// live in `userPreferences`; this is the on-device counterpart.
    let settings = AppSettingsStore()
    /// Live network reachability — gates Wi-Fi-only auto-download.
    let networkMonitor = NetworkMonitor()

    /// Navigation target requested by an App Intent (Siri / Shortcuts /
    /// Spotlight), consumed by the UI on the next `.active` scene phase. Reuses
    /// the same seam `onOpenURL` relies on. Observable so `FlightListView` routes
    /// when it changes.
    var pendingNavigation: PendingNavigation?

    /// The flight whose Observed tab is on screen, if any (#754): a flight-day
    /// push for it shows no foreground banner, the open view just re-syncs.
    /// Set by the briefing screen through `setObservedVisible`.
    private(set) var visibleObservedFlightId: String?

    /// A flight-day push tap asked for this flight's Observed tab (#754). The
    /// briefing screen for that flight consumes it (`takeObservedRequest`).
    private(set) var requestedObservedFlightId: String?

    func setObservedVisible(_ visible: Bool, flightId: String) {
        if visible {
            visibleObservedFlightId = flightId
        } else if visibleObservedFlightId == flightId {
            visibleObservedFlightId = nil
        }
    }

    func requestObservedTab(flightId: String) {
        requestedObservedFlightId = flightId
    }

    /// True (and cleared) when an Observed request is pending for `flightId`.
    func takeObservedRequest(flightId: String) -> Bool {
        guard requestedObservedFlightId == flightId else { return false }
        requestedObservedFlightId = nil
        return true
    }
    /// (i)-popup help content (metrics + advisories). Seeded from disk cache or
    /// the bundled baseline at init; refreshed opportunistically when online.
    let helpCatalog = HelpCatalogStore()
    /// Release stream ("What's New") plus its unseen badge count. Seeded from
    /// disk cache at init so the view isn't the one blank screen when offline.
    let whatsNew = WhatsNewStore()
    /// When to ask for an App Store rating (device-local).
    let reviewPrompt = ReviewPromptStore()

    /// Digests the user has rated (👍/👎) this session, keyed
    /// "flightId|packTimestamp" (per pack version). Session-only, matching the
    /// web widget's in-memory dedup — there's no server read-back yet, so a
    /// relaunch can re-prompt. Cross-session "already rated" state is a deferred
    /// follow-up (needs a new server endpoint, on web too).
    private(set) var ratedDigests: Set<String> = []

    /// Whether this pack's digest has been rated this session.
    func isDigestRated(flightId: String, packTimestamp: String) -> Bool {
        ratedDigests.contains("\(flightId)|\(packTimestamp)")
    }

    /// Record that this pack's digest was rated (hides the thumb prompt).
    func markDigestRated(flightId: String, packTimestamp: String) {
        ratedDigests.insert("\(flightId)|\(packTimestamp)")
    }

    /// Observed highlights (#697) rated this session, keyed
    /// "flightId|factsHash" (per rated line). Session-only, like `ratedDigests`.
    private(set) var ratedHighlights: Set<String> = []

    func isHighlightRated(flightId: String, factsHash: String) -> Bool {
        ratedHighlights.contains("\(flightId)|\(factsHash)")
    }

    func markHighlightRated(flightId: String, factsHash: String) {
        ratedHighlights.insert("\(flightId)|\(factsHash)")
    }

    /// External "server data changed" nudge (e.g. a refresh push). The flight list
    /// and any open briefing observe this and re-sync to the newest online pack —
    /// push is just one more sync trigger, not a special path. `token` makes every
    /// signal distinct (so back-to-back nudges each fire); `flightId` carries the
    /// affected flight when known. Bump via `signalExternalSync`.
    private(set) var externalSync = ExternalSyncSignal(token: 0, flightId: nil)

    /// A distinct, observable data-sync nudge. `Equatable` so SwiftUI `onChange`
    /// fires once per signal.
    struct ExternalSyncSignal: Equatable {
        var token: Int
        var flightId: String?
    }

    /// Request a seamless re-sync of the visible flight list / open briefing to
    /// the latest online pack. Cheap by design — the observers no-op when nothing
    /// changed. `flightId` is the affected flight when the trigger names one
    /// (briefing push), else nil (e.g. a silent badge-sync).
    func signalExternalSync(flightId: String?) {
        externalSync = ExternalSyncSignal(token: externalSync.token &+ 1, flightId: flightId)
    }

    /// Weak handle to the live instance so a foregrounding App Intent can trigger
    /// `consumePendingNavigation()` immediately when the app process is already
    /// alive (warm foreground / already-active). Nil on a cold launch — the scene
    /// `.active` hook then consumes the target instead. Single source of truth is
    /// `PendingNavigationStore` (consumed exactly once via `take()`), so this only
    /// *prompts* a consume; it never double-routes.
    static weak var current: AppState?

    private static let logger = Logger(subsystem: "aero.flyfun.weather", category: "AppState")

    static let productionBaseURL = URL(string: "https://weather.flyfun.aero")!

    /// The canonical share URL for a flight's share code (`/s/{code}`, #446).
    /// Always production — a shared link must open for the recipient regardless
    /// of which server the sender's DEBUG build points at.
    static func shareURL(forShareCode code: String) -> URL {
        productionBaseURL.appendingPathComponent("s").appendingPathComponent(code)
    }

    /// The canonical share URL for a *trip's* share code (`/t/{code}`). Always
    /// production, for the same reason as the flight link above.
    static func tripShareURL(forShareCode code: String) -> URL {
        productionBaseURL.appendingPathComponent("t").appendingPathComponent(code)
    }

    #if DEBUG
    @ObservationIgnored
    static var serverEnvironment: ServerEnvironment {
        get {
            guard let raw = UserDefaults.standard.string(forKey: "serverEnvironment"),
                  let env = ServerEnvironment(rawValue: raw) else { return .production }
            return env
        }
        set { UserDefaults.standard.set(newValue.rawValue, forKey: "serverEnvironment") }
    }

    static var defaultBaseURL: URL { serverEnvironment.baseURL }
    #else
    static var defaultBaseURL: URL { productionBaseURL }
    #endif

    var isAuthenticated: Bool { jwt != nil }

    #if DEBUG
    /// Launched by a UI test (`FLYFUN_UITEST=1`) — skip the auth gate so the app
    /// renders past `LoginView` without a real sign-in.
    static var isUITesting: Bool { ProcessInfo.processInfo.environment["FLYFUN_UITEST"] == "1" }
    /// Serve bundled fixtures instead of the network (`FLYFUN_MOCK=1`) so UI tests
    /// are deterministic and offline. Stub at the app boundary — XCUITest can't
    /// intercept network the way Playwright can.
    static var isUITestMockMode: Bool { ProcessInfo.processInfo.environment["FLYFUN_MOCK"] == "1" }
    /// Present the fixtures as a cached/offline list (`FLYFUN_MOCK_OFFLINE=1`) so
    /// the offline journey (#318) sees the offline banner + read-only rows. Only
    /// meaningful together with `FLYFUN_MOCK`.
    static var isUITestOfflineMode: Bool { ProcessInfo.processInfo.environment["FLYFUN_MOCK_OFFLINE"] == "1" }
    #endif

    // MARK: - Lifecycle

    init() {
        let store = KeychainBearerTokenStore(service: "aero.flyfun.weather")
        self.tokenStore = store
        self.jwt = store.token
        Self.current = self
        // Back online: send the GPS fixes queued while there was no data (#761).
        networkMonitor.onReconnect = { [weak self] in self?.livePositions?.flushAll() }

        self.rollingSession = RollingBearerSession(
            store: store,
            onUnauthorized: { [weak self] in
                await self?.handleUnauthorized()
            }
        )

        #if DEBUG
        if Self.isUITesting {
            setupUITestSession()
            return
        }
        #endif

        if store.token?.isEmpty == false {
            setupClient()
        }
    }

    #if DEBUG
    /// Wire up the session for UI tests. In mock mode the repository serves
    /// fixtures; otherwise it points at the selected server so tests can run
    /// against a live dev backend. Never writes to the keychain.
    private func setupUITestSession() {
        // Remembered UI state that a journey toggles: start every launch from
        // the default so one tap is deterministic (#803).
        UserDefaults.standard.removeObject(forKey: ObservedDetailsFold.expandedDefaultsKey)
        // Compare mode survives a relaunch (#1044): a journey that leaves it on
        // must not open the next journey's cross-section in compare.
        for key in CompareModeModel.persistedDefaultsKeys { UserDefaults.standard.removeObject(forKey: key) }
        for key in UserDefaults.standard.dictionaryRepresentation().keys
        where key.hasPrefix(AirportCardRules.departureOpenKeyPrefix) {
            UserDefaults.standard.removeObject(forKey: key)
        }
        if Self.isUITestMockMode {
            // Fixtures need no real auth — a fake gate token is enough to render
            // past LoginView, and it lives on the observable mirror only.
            jwt = "uitest-token"
            repository = FixtureBriefingRepository(offline: Self.isUITestOfflineMode)
            // `FLYFUN_MOCK_SETUP=1` starts the account with setup not done, so
            // the setup journeys see the wizard and no other journey does.
            setupRepository = FixtureSetupRepository(
                setupCompleted: ProcessInfo.processInfo.environment["FLYFUN_MOCK_SETUP"] != "1"
            )
        } else {
            // Live-dev mode: mirror the real keychain token so the auth gate
            // matches what the API will actually use (nil → LoginView, as normal).
            jwt = tokenStore.token
            setupClient()
        }
    }
    #endif

    // MARK: - Auth

    /// Apply a JWT obtained from Apple-credential exchange or Google OAuth.
    func signIn(token: String) {
        Self.logger.info("Storing JWT after sign-in")
        applyToken(token)
        setupClient()
        // Sign-out removed this device on the server, and the `.active` that
        // re-registers it fires before the token is stored: do it here too.
        Task { await refreshPushRegistrationIfAuthorized() }
    }

    /// Handle a deep-link auth callback.
    ///
    /// The normal Google/Apple sign-in is captured *inside*
    /// `ASWebAuthenticationSession` and never reaches `onOpenURL`, so the only
    /// legitimate inbound deep link here is the **App Store reviewer** token
    /// (`flyfunweather://auth?token=<jwt>`), which carries a `scope:"review"`
    /// claim.
    ///
    /// Two guards, in order:
    /// 1. **Never overwrite an existing session.** The reviewer path is only for
    ///    a fresh (signed-out) device. Bailing when already authenticated closes
    ///    the residual forced-logout vector: the `scope` claim is read
    ///    *unverified* (we can't check the signature client-side), so a spoofed
    ///    `scope:"review"` token could otherwise be persisted over a logged-in
    ///    user's real token and 401 them out on the next request.
    /// 2. **Require `scope:"review"`.** Any other bare-token deep link is a
    ///    login-CSRF attempt and is ignored.
    ///
    /// Account-takeover / session-fixation is closed regardless: the claim is a
    /// routing hint only — the server verifies the signature on every API call,
    /// so a forged review token is inert (401s on first use) and only a
    /// genuinely server-signed reviewer token authenticates end-to-end.
    func handleAuthCallback(url: URL) {
        guard let token = callbackParser.token(from: url) else {
            Self.logger.warning("Invalid auth callback URL: \(url)")
            return
        }
        guard Self.shouldAcceptDeepLinkToken(token, alreadyAuthenticated: jwt != nil) else {
            Self.logger.warning("Ignoring deep-link token (already authenticated or non-review scope)")
            return
        }
        signIn(token: token)
    }

    /// The two-guard decision for an inbound bare-token deep link, extracted as a
    /// pure function so the ordering/logic is unit-testable off the MainActor
    /// (and can't silently regress). Accept only when the app is **signed out**
    /// AND the token carries `scope:"review"`. See `handleAuthCallback` for why.
    nonisolated static func shouldAcceptDeepLinkToken(
        _ token: String,
        alreadyAuthenticated: Bool
    ) -> Bool {
        guard !alreadyAuthenticated else { return false }
        return unverifiedScope(of: token) == "review"
    }

    /// Reads the (unverified) `scope` claim from a JWT payload for routing only.
    /// Never used for authorization — that stays with the server signature.
    nonisolated static func unverifiedScope(of jwt: String) -> String? {
        unverifiedPayload(of: jwt)?["scope"] as? String
    }

    /// The (unverified) `sub` claim as a String — the stable per-user identity the
    /// on-disk caches are scoped by. Coerces a numeric `sub` (some issuers encode
    /// the user id as an integer) to its decimal string. Scoping only, never
    /// authorization — the server verifies the signature on every API call.
    nonisolated static func unverifiedSubject(of jwt: String) -> String? {
        guard let sub = unverifiedPayload(of: jwt)?["sub"] else { return nil }
        if let s = sub as? String { return s.isEmpty ? nil : s }
        if let n = sub as? NSNumber { return n.stringValue }
        return nil
    }

    /// Decode a JWT payload segment without verifying the signature. Shared by the
    /// `scope` (deep-link routing) and `sub` (cache scoping) readers — both
    /// non-authoritative.
    nonisolated static func unverifiedPayload(of jwt: String) -> [String: Any]? {
        let parts = jwt.split(separator: ".")
        guard parts.count == 3 else { return nil }
        var b64 = String(parts[1])
            .replacingOccurrences(of: "-", with: "+")
            .replacingOccurrences(of: "_", with: "/")
        while b64.count % 4 != 0 { b64 += "=" }
        guard let data = Data(base64Encoded: b64),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return nil }
        return obj
    }

    /// Filesystem-safe, non-reversible cache-scope key for a token's subject.
    /// SHA-256 → 16 hex chars: keeps PII / odd characters off disk and is
    /// collision-safe for per-device user counts. Falls back to `"anon"` when
    /// there's no usable `sub` — which shouldn't happen for a server-issued token;
    /// the bucket just stays isolated from real users if it ever is used.
    nonisolated static func cacheScope(forToken token: String) -> String {
        guard let sub = unverifiedSubject(of: token) else { return "anon" }
        let digest = SHA256.hash(data: Data(sub.utf8))
        return digest.prefix(8).map { String(format: "%02x", $0) }.joined()
    }

    func logout() {
        Self.logger.info("Logging out")
        // Unregister this device first — a signed-out device must stop receiving
        // this user's briefings. Uses the live client before it's cleared below.
        unregisterPushDevice()
        applyToken(nil)
        apiClient = nil
        repository = nil
        setupRepository = nil
        showSetupWizard = false
        userPreferences.clear()
    }

    /// Sync the observable mirror after the rolling session cleared the
    /// store on 401. Triggers SwiftUI to swap views back to `LoginView`.
    func handleUnauthorized() {
        guard jwt != nil else { return }
        Self.logger.info("401 from server — clearing local auth state")
        jwt = nil
        apiClient = nil
        repository = nil
        setupRepository = nil
        showSetupWizard = false
        userPreferences.clear()
    }

    /// Delete the user's account on the server, then log out locally.
    func deleteAccount() async throws {
        guard let apiClient else {
            throw URLError(.userAuthenticationRequired)
        }
        try await apiClient.requestVoid("/auth/account", method: "DELETE")
        Self.logger.info("Account deleted")
        // Account is gone — leave nothing on disk. Wipe this user's scoped cache
        // (otherwise the 30-day janitor would be the only thing to remove it).
        if let caching = cachingRepository {
            await caching.cache.clearAll()
        }
        logout()
    }

    #if DEBUG
    /// Switch server environment and reconnect if authenticated.
    func setServerEnvironment(_ env: ServerEnvironment) {
        Self.serverEnvironment = env
        Self.logger.info("Switched to \(env.label) (\(env.baseURL))")
        if tokenStore.token?.isEmpty == false {
            setupClient()
        }
    }
    #endif

    // MARK: - Intent navigation

    /// Pull any intent-requested navigation target from the cold-launch-safe
    /// store into the observable property so the UI can route to it. Called on
    /// every scene activation, which fires on both cold launch and warm
    /// foreground — one path covers both.
    func consumePendingNavigation() {
        if let nav = PendingNavigationStore.take() {
            pendingNavigation = nav
        }
    }

    /// Clear the pending target once the UI has routed to it.
    func clearPendingNavigation() {
        pendingNavigation = nil
    }

    // MARK: - Universal Links

    /// Route an inbound Universal Link to a briefing, if it names one.
    ///
    /// Fires for the web Smart App Banner's "Open" button (whose `app-argument`
    /// carries the current briefing URL) and for a tapped
    /// `https://weather.flyfun.aero/briefing.html?flight=<id>` link. Reuses the
    /// same cold-launch-safe `PendingNavigation` seam as App Intents and push
    /// taps: writes the target to `PendingNavigationStore` and consumes it, so a
    /// cold launch (where the scene `.active` hook consumes) and a warm foreground
    /// both route through one path.
    ///
    /// Returns whether the URL was a recognized briefing link, so the caller can
    /// fall through to the auth-callback handler for everything else (the
    /// `/auth/callback` universal link and the reviewer token deep link).
    @discardableResult
    func handleUniversalLink(url: URL) -> Bool {
        guard let target = Self.navigationTarget(for: url) else { return false }
        PendingNavigationStore.set(target)
        consumePendingNavigation()
        return true
    }

    /// Parse an inbound Universal Link into a navigation target, if it names one.
    ///
    /// Recognizes `https://weather.flyfun.aero/briefing.html?flight=<id>` (the
    /// Smart App Banner's `app-argument`) and `https://weather.flyfun.aero/maps.html`
    /// with the web's `fc.*` share state (#420) — a desktop-shared map link opens
    /// the phone on the same day/hour/metric/airport. The auth callback
    /// (`/auth/callback`) and unknown hosts/paths return nil so the caller routes
    /// them elsewhere. Pure + `nonisolated` so the path/param logic is
    /// unit-testable off the MainActor and can't silently regress.
    nonisolated static func navigationTarget(for url: URL) -> PendingNavigation? {
        guard let comps = URLComponents(url: url, resolvingAgainstBaseURL: false),
              comps.host == "weather.flyfun.aero" else { return nil }
        switch comps.path {
        case "/briefing.html":
            guard let flight = comps.queryItems?.first(where: { $0.name == "flight" })?.value,
                  !flight.isEmpty else { return nil }
            return .briefing(flightId: flight)
        case "/maps.html":
            let items = comps.queryItems ?? []
            // `tab=historical` (#629) opens the historical map, `tab=now` the
            // Now mode (#1074); every other tab (forecast, or one iOS doesn't
            // have) lands on the forecast map.
            let tab = items.first(where: { $0.name == "tab" })?.value
            if tab == "historical" {
                return .historicalMap(historicalMapDeepLink(from: items))
            }
            if tab == "now" {
                return .nowMap(nowMapDeepLink(from: items))
            }
            return .forecastMap(mapDeepLink(from: items, tab: tab))
        case "/trip.html":
            // #607. Requires `/trip.html` in the domain's AASA `paths` — iOS
            // caches that file per-install, so the Caddy change must be deployed
            // *before* a build carrying this ships, or the link silently keeps
            // opening Safari.
            guard let trip = comps.queryItems?.first(where: { $0.name == "id" })?.value,
                  !trip.isEmpty else { return nil }
            return .trip(id: trip)
        default:
            // Short share link `/s/{code}` → preview-before-subscribe (#446). The
            // code is the single path component after `/s/`. Validate its shape
            // (matching the server's `/s/{code}` route + by-share resolver) so a
            // stray `/s/` path can't route to an empty preview.
            if comps.path.hasPrefix("/s/") {
                let code = String(comps.path.dropFirst("/s/".count))
                if isValidShareCode(code) { return .share(code: code) }
            }
            // Short trip share link `/t/{code}`. Same shape rule and the same
            // AASA caveat as `/s/*`: the Caddy `paths` entry must be deployed
            // before a build handling this ships, or the link keeps opening
            // Safari until iOS next re-reads the association file.
            if comps.path.hasPrefix("/t/") {
                let code = String(comps.path.dropFirst("/t/".count))
                if isValidShareCode(code) { return .tripShare(code: code) }
            }
            return nil
        }
    }

    /// Whether a string matches the share-code shape (`^[0-9A-Za-z]{4,16}$`),
    /// kept in lock-step with the server's `_SHARE_CODE_RE`. Pure + `nonisolated`
    /// so the routing parser stays unit-testable off the MainActor.
    nonisolated static func isValidShareCode(_ code: String) -> Bool {
        (4...16).contains(code.count)
            && code.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber) }
    }

    /// Read the forecast map's `fc.*` share-state keys from a `/maps.html` query.
    /// `fc.day`/`fc.hour` stay relative integers so existing share links resolve;
    /// `fc.date` (#840), when well-formed, is the absolute date that wins over `fc.day`.
    /// A link to a web tab iOS doesn't have (`synoptic`, `climatology`)
    /// still lands here, positioned on that tab's own `*.view` so the recipient
    /// sees the sender's area; `fc.view` is the fallback.
    nonisolated static func mapDeepLink(from items: [URLQueryItem], tab: String? = nil) -> MapDeepLink {
        func value(_ name: String) -> String? {
            let v = items.first { $0.name == name }?.value
            return (v?.isEmpty == false) ? v : nil
        }
        let tabViewKey: String? = switch tab {
        case "synoptic": "syn.view"
        case "climatology": "clim.view"
        default: nil
        }
        let view = tabViewKey.flatMap(value).flatMap(MapViewport.init(token:))
            ?? value("fc.view").flatMap(MapViewport.init(token:))
        return MapDeepLink(
            day: value("fc.day").flatMap(Int.init),
            hour: value("fc.hour").flatMap(Int.init),
            model: value("fc.model"),
            metric: value("fc.metric"),
            airport: value("fc.apt"),
            view: view,
            date: value("fc.date").flatMap { ForecastMapViewModel.isoDayStart($0) != nil ? $0 : nil },
            // A Synoptic link in 3D mode opens the 3D view over the forecast map (#1088).
            synoptic3d: tab == "synoptic" ? Atmos3DLink.from(value) : nil,
            airportView: value("fc.apView")
        )
    }

    /// Read the historical map's `hist.*` share-state keys from a `/maps.html` query.
    nonisolated static func historicalMapDeepLink(from items: [URLQueryItem]) -> HistoricalMapDeepLink {
        func value(_ name: String) -> String? {
            let v = items.first { $0.name == name }?.value
            return (v?.isEmpty == false) ? v : nil
        }
        return HistoricalMapDeepLink(
            date: value("hist.date"),
            time: value("hist.time"),
            lead: value("hist.lead").flatMap(Int.init),
            source: value("hist.source"),
            metric: value("hist.metric"),
            airport: value("hist.apt"),
            view: value("hist.view").flatMap(MapViewport.init(token:))
        )
    }

    /// Read the Now mode's `now.*` share-state keys (#1074). A `now.layers`
    /// naming nothing valid is dropped, so the pilot's own set applies.
    nonisolated static func nowMapDeepLink(from items: [URLQueryItem]) -> NowMapDeepLink {
        func value(_ name: String) -> String? {
            let v = items.first { $0.name == name }?.value
            return (v?.isEmpty == false) ? v : nil
        }
        return NowMapDeepLink(
            layers: NowMapRules.decode(value("now.layers")),
            view: value("now.view").flatMap(MapViewport.init(token:)),
            airport: value("now.apt")
        )
    }

    // MARK: - Push notifications & badge

    /// UserDefaults key for the last-uploaded APNs token hex, so sign-out can
    /// unregister the exact device row even after the token is no longer live.
    private static let apnsTokenKey = "apnsDeviceToken"
    private static let wantsPushKey = "wantsPushEnabled"

    /// Ask for notification authorization and, if granted, register for remote
    /// notifications. Returns whether authorization was granted. Called when the
    /// user turns push on in Settings — the system prompt appears at most once.
    func requestPushAuthorizationAndRegister() async -> Bool {
        let center = UNUserNotificationCenter.current()
        let granted = (try? await center.requestAuthorization(options: [.alert, .badge, .sound])) ?? false
        if granted {
            UIApplication.shared.registerForRemoteNotifications()
        }
        return granted
    }

    /// Re-register for remote notifications on foreground when already authorized,
    /// so a rotated APNs token is re-uploaded. No-op (and no prompt) when the user
    /// hasn't authorized notifications. Safe to call on every `.active`.
    func refreshPushRegistrationIfAuthorized() async {
        let settings = await UNUserNotificationCenter.current().notificationSettings()
        guard settings.authorizationStatus == .authorized ||
              settings.authorizationStatus == .provisional else { return }
        UIApplication.shared.registerForRemoteNotifications()
    }

    /// Local record of whether the user *wants* push, distinct from `notify_push`
    /// (the effective server pref = wants AND iOS-authorized). Seeded from the
    /// current server pref on first read so an existing push-on user isn't flipped.
    var wantsPush: Bool {
        if UserDefaults.standard.object(forKey: Self.wantsPushKey) == nil {
            let seed = userPreferences.preferences.pushEnabled
            UserDefaults.standard.set(seed, forKey: Self.wantsPushKey)
            return seed
        }
        return UserDefaults.standard.bool(forKey: Self.wantsPushKey)
    }

    func setWantsPush(_ value: Bool) {
        UserDefaults.standard.set(value, forKey: Self.wantsPushKey)
    }

    /// Outcome of an in-app "turn push on" tap, so the view reacts without
    /// touching UserNotifications / UIKit itself.
    enum PushEnableResult { case enabled, promptDenied, needsSettings }

    /// Turn push on from the in-app toggle. Records intent, then acts on iOS's
    /// current authorization: prompt when undecided, report `needsSettings` when
    /// already denied (iOS won't re-prompt), else register. Writes `notify_push`
    /// only when it can actually be delivered.
    func enablePush() async -> PushEnableResult {
        setWantsPush(true)
        let status = await UNUserNotificationCenter.current().notificationSettings().authorizationStatus
        switch status {
        case .notDetermined:
            let granted = await requestPushAuthorizationAndRegister()
            if !granted { setWantsPush(false); return .promptDenied }
        case .denied:
            return .needsSettings   // keep intent; reconcile resumes on return
        default:
            UIApplication.shared.registerForRemoteNotifications()
        }
        if let apiClient { await userPreferences.updateNotifyPush(true, using: apiClient) }
        return .enabled
    }

    /// Keep `notify_push` honest with iOS: effective push = wants AND authorized.
    /// If the user disabled notifications in iOS Settings, the server must stop
    /// sending alerts iOS would drop and the in-app toggle must read OFF; when
    /// they re-enable in Settings, the retained intent auto-resumes push. Call on
    /// every `.active`, after the preferences refresh.
    func reconcilePushAuthorization() async {
        guard let apiClient else { return }
        let status = await UNUserNotificationCenter.current().notificationSettings().authorizationStatus
        let authorized = status == .authorized || status == .provisional
        let shouldBeOn = wantsPush && authorized
        if userPreferences.preferences.pushEnabled != shouldBeOn {
            await userPreferences.updateNotifyPush(shouldBeOn, using: apiClient)
        }
        await refreshPushRegistrationIfAuthorized()
    }

    /// Upload (upsert) this device's APNs token to the server. Called by the app
    /// delegate once APNs hands back a token.
    func uploadDeviceToken(_ hex: String) async {
        guard let apiClient else { return }
        UserDefaults.standard.set(hex, forKey: Self.apnsTokenKey)
        do {
            let body = try JSONEncoder.weatherBrief.encode(
                DeviceRegistrationRequest(token: hex, environment: PushSupport.environment)
            )
            _ = try await apiClient.requestData("/api/devices", method: "POST", body: body)
            Self.logger.info("Device token uploaded")
        } catch {
            Self.logger.warning("Device token upload failed: \(error.localizedDescription)")
        }
    }

    /// Unregister this device on the server (sign-out). Captures the live client
    /// and login synchronously: `logout()` clears both before the request is sent.
    func unregisterPushDevice() {
        guard let apiClient,
              let bearer = tokenStore.token,
              let token = UserDefaults.standard.string(forKey: Self.apnsTokenKey) else { return }
        UserDefaults.standard.removeObject(forKey: Self.apnsTokenKey)
        Task {
            do {
                try await apiClient.unregisterDevice(token, bearer: bearer)
            } catch {
                Self.logger.warning("Device unregister failed: \(error.localizedDescription)")
            }
        }
    }

    /// Authoritative badge reconcile: read the server-derived unseen count and set
    /// the app icon badge. The correctness backstop for coalesced/missed pushes —
    /// call on every `.active` and after handling a silent push.
    func reconcileBadge() async {
        guard let apiClient else { return }
        do {
            let status: BadgeStatus = try await apiClient.request("/api/flights/badge")
            try? await UNUserNotificationCenter.current().setBadgeCount(status.count)
        } catch {
            Self.logger.debug("Badge reconcile skipped: \(error.localizedDescription)")
        }
    }

    /// Mark a flight's briefing seen (opened) and update the badge from the
    /// server's fresh count. The server also fires a silent badge-sync push to
    /// the user's other devices so they update too.
    func markBriefingSeen(flightId: String) async {
        guard let apiClient else { return }
        do {
            let status: BadgeStatus = try await apiClient.request(
                "/api/flights/\(flightId)/seen", method: "POST"
            )
            try? await UNUserNotificationCenter.current().setBadgeCount(status.count)
        } catch {
            Self.logger.debug("Mark-seen failed: \(error.localizedDescription)")
        }
    }

    /// Offer the first-run setup wizard when this account hasn't done it on
    /// any client (#900). Read once per sign-in from `/auth/me`; offline or
    /// on any error the wizard simply isn't shown this time. A late answer
    /// for a session that has since changed (sign-out, another sign-in) is
    /// dropped, as on Android.
    func checkSetupNeeded() async {
        guard let setupRepository, !showSetupWizard else { return }
        let session = jwt
        let done: Bool
        do {
            done = try await setupRepository.setupCompleted()
        } catch {
            Self.logger.warning("Setup check failed, wizard not offered this launch: \(error)")
            return
        }
        guard !Task.isCancelled, jwt == session else { return }
        if !done { showSetupWizard = true }
    }

    func refreshUserPreferences() async {
        guard let apiClient else { return }
        await userPreferences.refresh(using: apiClient)
    }

    /// Evict cached packs for flights that departed more than a week ago, so the
    /// offline cache doesn't grow unbounded as auto-download fills it. Safe to
    /// call on launch and foreground — a no-op when nothing is stale.
    func pruneStaleCache() async {
        guard let caching = cachingRepository else { return }
        await caching.pruneStalePacks(olderThanDays: Self.cacheRetentionDays)
        // Coarse cross-user janitor: per-user scoping means other users' dirs are
        // never touched above, so age out abandoned accounts' caches wholesale.
        // Run off the main actor — it's filesystem I/O.
        let scope = Self.cacheScope(forToken: tokenStore.token ?? "")
        let retention = Self.inactiveUserRetentionDays
        await Task.detached {
            BriefingCacheStore.evictInactiveUsers(
                base: BriefingCacheStore.defaultBase(),
                keeping: scope,
                olderThanDays: retention
            )
        }.value
    }

    /// Cached packs are kept until their flight is this many days in the past.
    static let cacheRetentionDays = 7

    /// A signed-out user's whole scoped cache dir is removed after this many days
    /// of inactivity (no `flights()` load rewriting its `flights.json` marker).
    static let inactiveUserRetentionDays = 30

    /// Pull the latest (i)-popup help content. Non-blocking; safe to call on
    /// launch, sign-in, and foreground — a `304` is a cheap no-op.
    func refreshHelpCatalog() async {
        guard let apiClient else { return }
        await helpCatalog.refresh(using: apiClient)
    }

    /// Authoritative release-stream read — used when the What's New view opens.
    func refreshWhatsNew() async {
        guard let apiClient else { return }
        await whatsNew.refresh(using: apiClient)
    }

    /// Background release-stream sync for launch / sign-in / foreground: always
    /// re-reads the cheap unseen count, downloads the stream only when the cache
    /// can't be current. Offline it silently keeps what's cached.
    func syncWhatsNew() async {
        guard let apiClient else { return }
        await whatsNew.syncIfNeeded(using: apiClient)
    }

    /// Mark the release stream seen. The pointer (`messages_last_seen_id`) is one
    /// value per user, so this clears the web app's nav dot too.
    func markWhatsNewSeen() async {
        guard let apiClient else { return }
        await whatsNew.markSeen(using: apiClient)
    }

    // MARK: - Private

    /// Typed accessor for cache operations (download/delete).
    var cachingRepository: CachingBriefingRepository? {
        repository as? CachingBriefingRepository
    }

    /// Trip data access (#607).
    ///
    /// A separate accessor rather than nine more methods on `BriefingRepository`
    /// — see `TripRepository`. Both repositories that back `repository` in the
    /// app conform (the caching one in production, the fixture one under
    /// `FLYFUN_MOCK=1`), so this is a cast rather than a second stored property;
    /// nil only when signed out, exactly like `repository`.
    var tripRepository: (any TripRepository)? {
        repository as? any TripRepository
    }

    /// The PIREP feature is gone (#1024): drop whatever its offline queue left
    /// on disk, the per-user `PendingPireps/` tree and the older unscoped
    /// `pending_pireps.json`. Nothing reads them any more.
    private static func discardPirepQueues() {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first!
        try? FileManager.default.removeItem(at: docs.appendingPathComponent("PendingPireps", isDirectory: true))
        try? FileManager.default.removeItem(at: docs.appendingPathComponent("pending_pireps.json"))
    }

    private func applyToken(_ token: String?) {
        tokenStore.token = token
        jwt = token
    }

    private func setupClient() {
        let client = APIClient(
            baseURL: Self.defaultBaseURL,
            tokenStore: tokenStore,
            rollingSession: rollingSession
        )
        apiClient = client
        let online = OnlineBriefingRepository(client: client)
        // Scope the on-disk caches to the signed-in user so no user ever reads
        // another's flight list / briefings (see cacheScope).
        let scope = Self.cacheScope(forToken: tokenStore.token ?? "")
        let base = BriefingCacheStore.defaultBase()
        BriefingCacheStore.migrateLegacyLayout(base: base)
        let cache = BriefingCacheStore(cacheDir: BriefingCacheStore.scopedCacheDir(base: base, scope: scope))
        repository = CachingBriefingRepository(client: client, online: online, cache: cache)
        setupRepository = OnlineSetupRepository(client: client)
        Self.discardPirepQueues()
        Task { await userPreferences.refresh(using: client) }
        Task { await helpCatalog.refresh(using: client) }
        Task { await whatsNew.syncIfNeeded(using: client) }
        // Open any cached airports DB immediately (offline-safe), then refresh it
        // from the server if the AIRAC copy changed (ETag → usually a 304 no-op).
        AirportDatabase.shared.loadCached()
        Task { await AirportDatabase.shared.refresh(using: client) }
    }
}
