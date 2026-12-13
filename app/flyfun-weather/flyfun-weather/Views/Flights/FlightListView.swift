import SwiftUI
import TipKit

/// What the sidebar has selected: the pan-European forecast map, or a flight's
/// briefing (#420). The map is an iPad detail pane / iPhone `fullScreenCover`;
/// the flight case drives the briefing detail as before.
enum SidebarSelection: Hashable {
    case forecastMap
    /// The historical map (#629): METAR / TAF / model runs at a past instant.
    case historicalMap
    /// The map's Now mode (#1074): current conditions across Europe.
    case nowMap
    case flight(FlightResponse)
    /// A trip's screen (#607). Carries only the id: the trip screen loads its own
    /// data, and holding a whole `TripResponse` in the selection would make the
    /// detail pane go stale the moment a refresh advanced a leg.
    case trip(id: String)
}

/// The pan-European maps the flight list can present (Forecast | Past | Now).
private enum MapKind {
    case forecast
    case historical
    case now
}

/// Main screen showing the user's saved flights with sidebar/detail split on iPad.
struct FlightListView: View {
    @Environment(AppState.self) private var appState
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.horizontalSizeClass) private var horizontalSizeClass
    @State private var viewModel: FlightListViewModel?
    @State private var selection: SidebarSelection?
    @State private var columnVisibility: NavigationSplitViewVisibility = .automatic
    @State private var showAddFlight = false
    @State private var showSettings = false
    /// In-app help guide (`/help.html`) — see `WebPageSheet` for why it's web.
    @State private var showHelp = false
    /// Native "Send Feedback" sheet (the web help page's modal, in-app).
    @State private var showFeedback = false
    /// Release stream ("What's New") — native, not the web page, so it reads
    /// offline from the cached stream (#550).
    @State private var showWhatsNew = false
    /// Multi-select + bulk delete sheet (#553). A sheet, not an edit mode on this
    /// list — see `FlightSelectionView` for why.
    @State private var showBulkSelect = false
    @State private var editingFlight: FlightResponse?
    /// The flight whose quick debrief sheet is open (#1062).
    @State private var quickDebriefFlight: FlightResponse?
    /// Standalone Duplicate (#885): a create sheet pre-filled from this flight.
    @State private var duplicatingFlight: FlightResponse?
    /// Bumped after a save from the briefing's own Edit, so a same-id edit rebuilds
    /// the briefing (its view model loads once per identity) and shows the new values.
    @State private var briefingReloadToken = 0
    /// Compact-width forecast-map cover (the app's first `fullScreenCover`) and
    /// the deep-link state it opens with.
    @State private var showMapCover = false
    @State private var mapDeepLink: MapDeepLink?
    /// Which map the compact cover shows. One cover serves both, so switching
    /// between them swaps its content instead of stacking a second cover.
    @State private var mapCoverKind: MapKind = .forecast
    @State private var historicalDeepLink: HistoricalMapDeepLink?
    @State private var nowDeepLink: NowMapDeepLink?
    /// A shared flight resolved from a `/s/{code}` deep link, presented as a
    /// preview-before-subscribe cover (#446). nil when no shared link is open.
    @State private var sharedPreviewFlight: FlightResponse?
    /// Error surfaced when a `/s/{code}` link can't be resolved (unknown code,
    /// private flight, or the owner's own private link).
    @State private var shareResolveError: String?
    /// Error surfaced when a swipe/context-menu unsubscribe fails, so the row
    /// staying put reads as a failure rather than a silent no-op (#446).
    @State private var unsubscribeError: String?
    /// A flight the user swiped/long-pressed Delete on, held while the destructive
    /// confirmation is up. Deleting drops all briefing history and can't be undone,
    /// so — like the web's `confirm()` — it is never a one-tap action.
    @State private var deleteCandidate: FlightResponse?
    /// Error surfaced when a delete fails (same reasoning as `unsubscribeError`).
    @State private var deleteError: String?
    /// Error surfaced when a trip-level action from the list fails (#607), for the
    /// same reason: a context-menu tap that silently does nothing reads as a bug.
    @State private var tripActionError: String?
    /// A flight whose share sheet is open, presented via `ShareActivitySheet` so
    /// the list's Share matches the briefing toolbar's (custom "Open in Safari").
    @State private var shareFlight: FlightResponse?
    /// Bumped on every `openForecastMap`, used as the map view's `.id` so a *new*
    /// inbound deep link while the map is already open re-creates the view (the
    /// deep link is applied only at `ForecastMapViewModel.init`).
    @State private var mapOpenToken = 0

    private var isCompact: Bool { horizontalSizeClass == .compact }
    // Guards the one authoritative-reload retry in `applyPendingNavigation` so a
    // deep-link to a just-created flight (push tap / Universal Link) isn't dropped
    // against a stale cache-first list. Holds the flight id we've already retried.
    @State private var reloadRetryFlightId: String?
    /// The Past flights screen (#1032) pushed from "See all" or an iPad saved
    /// filter, with the filter it opens on. nil when not shown.
    @State private var pastScreen: PastFilter?
    /// A Past row whose flight could not be opened (fetch by id failed).
    @State private var pastOpenError: String?

    /// Past flights shown in the main list before "See all".
    static let pastTeaserCount = FlightListViewModel.pastLimit
    /// iPad sidebar saved filters (#1030).
    struct PastSavedFilter: Hashable {
        let label: String
        let icon: String
        let filter: PastFilter
    }
    static let pastSavedFilters: [PastSavedFilter] = [
        PastSavedFilter(label: "All past", icon: "clock.arrow.circlepath", filter: .all),
        PastSavedFilter(label: "With icing", icon: "snowflake", filter: .withIcing),
        PastSavedFilter(label: "With convection", icon: "cloud.bolt", filter: .withConvection),
        PastSavedFilter(label: "Cancelled", icon: "xmark.circle", filter: .cancelled),
        PastSavedFilter(label: "Debriefed", icon: "checkmark.bubble", filter: .debriefed),
    ]

    // Contextual tips (#312): the add-flight / forecast-map pair reads side by
    // side, so the forecast-map tip is sequenced after the add-flight tip
    // donates its event.
    private let addFlightTip = AddFlightTip()
    private let forecastMapTip = ForecastMapTip()

    var body: some View {
        NavigationSplitView(columnVisibility: $columnVisibility) {
            Group {
                if let viewModel {
                    LoadingStateView(state: viewModel.state, retryAction: viewModel.loadFlights) { flights in
                        if flights.isEmpty {
                            emptyStateView
                        } else {
                            VStack(spacing: 0) {
                            // Offline banner (#304/#318): the list is being served
                            // from the on-disk cache. Rows without a downloaded
                            // pack are dimmed + non-tappable (read-only), so the
                            // banner explains why. Only shown when actually offline.
                            if viewModel.isOffline {
                                OfflineListBanner()
                            }
                            // Utility logbook (§4.4): Future · Recent · Past.
                            // Past is collapsible (collapsed by default).
                            List(selection: $selection) {
                                let groups = Self.groupedFlights(
                                    flights,
                                    order: appState.userPreferences.preferences.flightOrderPreference
                                )
                                // Trip rows for Future + Recent in one pass, so a
                                // trip straddling them draws one header.
                                let rowsByTitle = Self.groupedRows(groups, trips: viewModel.trips)
                                ForEach(groups, id: \.title) { group in
                                    if group.title == "Past" {
                                        // Past (#1032): a short teaser here, the
                                        // full searchable list on its own screen
                                        // (server-filtered archive). Stays flat:
                                        // members keep their trip badge.
                                        Section {
                                            ForEach(group.flights.prefix(Self.pastTeaserCount)) { flight in
                                                flightRow(flight, viewModel: viewModel)
                                            }
                                            if !isCompact {
                                                // iPad sidebar: saved filters open
                                                // the Past screen pre-filtered.
                                                ForEach(Self.pastSavedFilters, id: \.label) { saved in
                                                    Button {
                                                        pastScreen = saved.filter
                                                    } label: {
                                                        Label(saved.label, systemImage: saved.icon)
                                                    }
                                                    .accessibilityIdentifier("pastSaved-\(saved.label)")
                                                }
                                            }
                                        } header: {
                                            HStack {
                                                Text("Past")
                                                Text("\(viewModel.pastTotal ?? group.flights.count)")
                                                    .foregroundStyle(.secondary)
                                                Spacer()
                                                Button("See all") { pastScreen = .all }
                                                    .font(.subheadline)
                                                    .accessibilityIdentifier("pastSeeAll")
                                            }
                                        }
                                    } else if let rows = rowsByTitle[group.title], !rows.isEmpty {
                                        // Empty when every flight in it was drawn
                                        // under a trip header in another section.
                                        Section(group.title) {
                                            ForEach(rows) { row in
                                                listRow(row, viewModel: viewModel)
                                            }
                                        }
                                    }
                                }
                            }
                            .refreshable {
                                await viewModel.loadFlights()
                            }
                            .accessibilityIdentifier("flightList")
                            .navigationDestination(item: $pastScreen) { filter in
                                if let repo = appState.repository {
                                    PastFlightsView(repository: repo, filter: filter) { id in
                                        openPastFlight(id, viewModel: viewModel)
                                    }
                                }
                            }
                            }
                        }
                    }
                } else {
                    ProgressView()
                }
            }
            .navigationTitle("Flights")
            .toolbar {
                ToolbarItem(placement: .principal) {
                    // Subtle in-place refresh indicator — the list stays visible
                    // underneath instead of being replaced by a spinner (#1).
                    if viewModel?.isRefreshing == true {
                        ProgressView().controlSize(.small)
                    }
                }
                #if DEBUG
                ToolbarItem(placement: .topBarLeading) {
                    Menu {
                        ForEach(ServerEnvironment.allCases, id: \.self) { env in
                            Button {
                                appState.setServerEnvironment(env)
                            } label: {
                                if env == AppState.serverEnvironment {
                                    Label(env.label, systemImage: "checkmark")
                                } else {
                                    Text(env.label)
                                }
                            }
                        }
                    } label: {
                        Label("Server", systemImage: "server.rack")
                    }
                }
                #endif
                ToolbarItem(placement: .topBarTrailing) {
                    HStack(spacing: 12) {
                        Button {
                            showAddFlight = true
                            addFlightTip.invalidate(reason: .actionPerformed)
                        } label: {
                            Label("Add Flight", systemImage: "plus")
                        }
                        .accessibilityIdentifier("addFlightButton")
                        .popoverTip(addFlightTip)
                        Button {
                            openForecastMap(deepLink: nil)
                            forecastMapTip.invalidate(reason: .actionPerformed)
                        } label: {
                            Label("Forecast Map", systemImage: "map")
                        }
                        .accessibilityIdentifier("forecastMapButton")
                        .popoverTip(forecastMapTip)
                        Menu {
                            // Grouped (#996): go somewhere, find out about the
                            // app, act on flights. The historical map is reached
                            // from the map's Forecast | Past switch, and Sign Out
                            // lives in Settings only (a red row here was one
                            // stray tap away).
                            Section {
                                Button {
                                    openURL(AppState.defaultBaseURL)
                                } label: {
                                    Label("Open Website", systemImage: "safari")
                                }

                                Button {
                                    showSettings = true
                                } label: {
                                    Label("Settings", systemImage: "gearshape")
                                }
                            }

                            Section {
                                Button {
                                    showWhatsNew = true
                                } label: {
                                    // A menu row can't carry a dot, so the unseen
                                    // count rides in the title (the ellipsis itself
                                    // shows the dot — see the Menu label below).
                                    Label(
                                        appState.whatsNew.unseenCount > 0
                                            ? "What's New (\(appState.whatsNew.unseenCount))"
                                            : "What's New",
                                        systemImage: "sparkles"
                                    )
                                }
                                .accessibilityIdentifier("whatsNewButton")

                                Button {
                                    showHelp = true
                                } label: {
                                    Label("Help", systemImage: "questionmark.circle")
                                }

                                Button {
                                    showFeedback = true
                                } label: {
                                    Label("Send Feedback", systemImage: "exclamationmark.bubble")
                                }
                            }

                            // Bulk delete lives behind the overflow menu, with the
                            // other sheets — it's a rare, destructive power-user
                            // action, not a primary affordance. Online-only, like
                            // the per-row Delete swipe (the endpoint is a server
                            // write and there's no offline queue for it).
                            if let viewModel, !viewModel.isOffline, viewModel.state.hasData {
                                Section {
                                    Button {
                                        showBulkSelect = true
                                    } label: {
                                        Label("Select & Delete Flights…", systemImage: "checkmark.circle")
                                    }
                                    .accessibilityIdentifier("bulkSelectMenuItem")
                                }
                            }
                        } label: {
                            // Red dot for unseen highlighted release entries —
                            // same affordance as the flight card's unseen-briefing
                            // dot, and the web nav's Help badge.
                            Label("More", systemImage: "ellipsis.circle")
                                .overlay(alignment: .topTrailing) {
                                    if appState.whatsNew.unseenCount > 0 {
                                        Circle()
                                            .fill(.red)
                                            .frame(width: 8, height: 8)
                                            .offset(x: 3, y: -2)
                                            .accessibilityLabel("Unread updates")
                                    }
                                }
                        }
                    }
                }
            }
            .sheet(isPresented: $showAddFlight) {
                if let repo = appState.repository {
                    AddFlightView(repository: repo) { flight in
                        Task {
                            await viewModel?.loadFlights()
                            selection = .flight(flight)
                        }
                    }
                }
            }
            .sheet(isPresented: $showSettings) {
                SettingsView()
            }
            .sheet(isPresented: $showBulkSelect) {
                if let repo = appState.repository,
                   let viewModel, case .loaded(let flights) = viewModel.state {
                    FlightSelectionView(
                        flights: flights,
                        order: appState.userPreferences.preferences.flightOrderPreference,
                        repository: repo
                    ) { deletedIds in
                        // Same detail-pane hygiene as the single delete: an iPad
                        // detail showing a flight that's just been deleted would
                        // otherwise dangle on a flight the server no longer has.
                        if case .flight(let shown) = selection, deletedIds.contains(shown.id) {
                            selection = nil
                        }
                        Task { await viewModel.loadFlights() }
                    }
                }
            }
            .sheet(isPresented: $showHelp) {
                WebPageSheet(url: .flyfunWeb("help.html"))
                    .ignoresSafeArea()
            }
            .sheet(isPresented: $showFeedback) {
                FeedbackFormView()
            }
            .sheet(isPresented: $showWhatsNew) {
                WhatsNewView()
            }
            .sheet(item: $editingFlight) { flight in
                if let repo = appState.repository {
                    AddFlightView(repository: repo, flight: flight) { updated in
                        Task {
                            await viewModel?.loadFlights()
                            // Re-open the (regenerated) briefing.
                            selection = .flight(updated)
                        }
                    }
                }
            }
            .sheet(item: $quickDebriefFlight) { flight in
                if let repo = appState.repository {
                    QuickDebriefSheet(
                        flight: flight, taxonomy: appState.helpCatalog.debriefTaxonomy, repository: repo,
                        onOpenBriefing: {
                            appState.requestObservedTab(flightId: flight.id)
                            selection = .flight(flight)
                        },
                        onClose: { saved in
                            if saved { Task { await viewModel?.loadFlights() } }
                        })
                }
            }
            .sheet(item: $duplicatingFlight) { flight in
                if let repo = appState.repository {
                    AddFlightView(repository: repo, duplicating: flight) { created in
                        Task {
                            await viewModel?.loadFlights()
                            selection = .flight(created)
                        }
                    }
                }
            }
            .sheet(item: $shareFlight) { flight in
                if let code = flight.shareCode {
                    ShareActivitySheet(items: [AppState.shareURL(forShareCode: code)],
                                       activities: [OpenInSafariActivity()])
                        .presentationDetents([.medium, .large])
                        .ignoresSafeArea()
                }
            }
        } detail: {
            switch selection {
            case .flight(let flight):
                BriefingContainerView(
                    flight: flight,
                    onOpenTrip: { tripId in selection = .trip(id: tripId) },
                    onFlightSaved: { saved in
                        Task {
                            await viewModel?.loadFlights()
                            briefingReloadToken += 1
                            selection = .flight(saved)
                        }
                    }
                )
                .id("\(flight.id)#\(briefingReloadToken)")
            case .trip(let tripId):
                // The trip screen fills the detail pane exactly as a briefing
                // does — directly, with no NavigationStack of its own: the split
                // view's detail column hosts its title and toolbar, as it does
                // the briefing's. Tapping one of its legs swaps the detail to
                // that leg's briefing rather than pushing, so the sidebar stays
                // the spine.
                TripDetailView(
                    tripId: tripId,
                    onOpenLeg: { flightId in
                        // A past leg may not be in the list (it loads only the
                        // newest past flights): fetched by id then.
                        if let viewModel { openPastFlight(flightId, viewModel: viewModel) }
                    },
                    onClose: {
                        // The trip is gone — deleted, or pruned with its last
                        // leg. Clearing the selection pops it on iPhone and
                        // empties the iPad detail pane, where `dismiss()` does
                        // nothing; the reload drops its header from the list.
                        selection = nil
                        Task { await viewModel?.loadFlights() }
                    }
                )
                .id(tripId)
            case .forecastMap:
                // iPad detail pane (regular width). On compact the map opens as a
                // fullScreenCover instead — see `openForecastMap`.
                //
                // The map owns its sidebar toggle. Every other detail (the briefing)
                // has a navigation bar, so the split view puts the system toggle
                // there for free; the map is deliberately chrome-less, so collapsing
                // the sidebar over it used to strand the user on the map with no way
                // back to the list.
                if let repo = appState.repository {
                    ForecastMapView(repository: repo, deepLink: mapDeepLink, liveFlightId: liveOwnedFlightId,
                                    onToggleSidebar: toggleSidebar,
                                    onShowHistorical: { openHistoricalMap(deepLink: nil) },
                                    onShowNow: { openNowMap(deepLink: nil) })
                        .id(mapOpenToken)
                }
            case .historicalMap:
                // Same containers and sidebar escape hatch as the forecast map.
                if let repo = appState.repository {
                    HistoricalMapView(repository: repo, deepLink: historicalDeepLink,
                                      onToggleSidebar: toggleSidebar,
                                      onShowForecast: { openForecastMap(deepLink: nil) },
                                      onShowNow: { openNowMap(deepLink: nil) })
                        .id(mapOpenToken)
                }
            case .nowMap:
                // Same containers and sidebar escape hatch as the other two maps.
                if let repo = appState.repository {
                    NowMapView(repository: repo, deepLink: nowDeepLink,
                               onToggleSidebar: toggleSidebar,
                               onSwitch: { switchMap(to: $0) })
                        .id(mapOpenToken)
                }
            case nil:
                ContentUnavailableView("Select a Flight", systemImage: "airplane",
                                       description: Text("Choose a flight from the list, or open the forecast map."))
            }
        }
        .fullScreenCover(isPresented: $showMapCover) {
            if let repo = appState.repository {
                switch mapCoverKind {
                case .forecast:
                    ForecastMapView(repository: repo, deepLink: mapDeepLink, liveFlightId: liveOwnedFlightId,
                                    onClose: { showMapCover = false },
                                    onShowHistorical: { openHistoricalMap(deepLink: nil) },
                                    onShowNow: { openNowMap(deepLink: nil) })
                        .id(mapOpenToken)
                case .historical:
                    HistoricalMapView(repository: repo, deepLink: historicalDeepLink,
                                      onClose: { showMapCover = false },
                                      onShowForecast: { openForecastMap(deepLink: nil) },
                                      onShowNow: { openNowMap(deepLink: nil) })
                        .id(mapOpenToken)
                case .now:
                    NowMapView(repository: repo, deepLink: nowDeepLink,
                               onClose: { showMapCover = false },
                               onSwitch: { switchMap(to: $0) })
                        .id(mapOpenToken)
                }
            }
        }
        .fullScreenCover(item: $sharedPreviewFlight) { flight in
            // Shared-flight preview (#446): the flight isn't in /api/flights until
            // the viewer subscribes, so it's presented on its own rather than via
            // the sidebar selection. Reload the list on any subscribe change so a
            // now-subscribed flight appears (and an unsubscribe drops it).
            NavigationStack {
                SharedFlightPreviewView(flight: flight) {
                    Task { await viewModel?.loadFlights() }
                }
            }
        }
        .alert("Flight unavailable", isPresented: Binding(
            get: { shareResolveError != nil },
            set: { if !$0 { shareResolveError = nil } }
        )) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(shareResolveError ?? "")
        }
        .alert("Flight unavailable", isPresented: Binding(
            get: { pastOpenError != nil },
            set: { if !$0 { pastOpenError = nil } }
        )) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(pastOpenError ?? "")
        }
        .alert("Couldn’t unsubscribe", isPresented: Binding(
            get: { unsubscribeError != nil },
            set: { if !$0 { unsubscribeError = nil } }
        )) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(unsubscribeError ?? "")
        }
        // Destructive delete confirmation. Attached at the list level (not per row)
        // so the swipe action can complete and the row close before it appears;
        // `presenting:` carries the flight so the message names the route.
        //
        // An `alert`, NOT a `confirmationDialog`: on iPad the latter renders as a
        // popover, and a popover drops the cancel-role button (it dismisses by
        // tapping outside instead) — leaving Delete as the only visible choice on
        // an irreversible action. An alert draws both buttons on every idiom and
        // won't dismiss on an outside tap.
        .alert(
            "Delete Flight?",
            isPresented: Binding(
                get: { deleteCandidate != nil },
                set: { if !$0 { deleteCandidate = nil } }
            ),
            presenting: deleteCandidate
        ) { flight in
            Button("Cancel", role: .cancel) {}
            Button("Delete", role: .destructive) {
                if let viewModel { delete(flight, viewModel: viewModel) }
            }
            .accessibilityIdentifier("confirmDeleteFlightButton")
        } message: { flight in
            Text("\(flight.shortTitle) and all of its briefing history will be deleted. This can’t be undone.")
        }
        .alert("Couldn’t delete flight", isPresented: Binding(
            get: { deleteError != nil },
            set: { if !$0 { deleteError = nil } }
        )) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(deleteError ?? "")
        }
        .alert("Couldn’t refresh trip", isPresented: Binding(
            get: { tripActionError != nil },
            set: { if !$0 { tripActionError = nil } }
        )) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(tripActionError ?? "")
        }
        .task {
            guard let repo = appState.repository else { return }
            let vm = FlightListViewModel(repository: repo, networkMonitor: appState.networkMonitor)
            viewModel = vm
            await vm.loadFlights()
            // A cold-launch intent may have set a target before the list existed;
            // resolve it now that flights are loaded.
            applyPendingNavigation()
            // Begin the live "Updating…" row poll now the list is on screen.
            vm.startActiveRefreshPolling()
        }
        .onChange(of: scenePhase) {
            if scenePhase == .active {
                Task {
                    await viewModel?.loadFlights()
                    applyPendingNavigation()
                }
                viewModel?.startActiveRefreshPolling()
            } else {
                // Don't poll in the background — resumes on the next `.active`.
                viewModel?.stopActiveRefreshPolling()
            }
        }
        .onDisappear {
            viewModel?.stopActiveRefreshPolling()
        }
        .onChange(of: appState.pendingNavigation) {
            applyPendingNavigation()
        }
        .onChange(of: appState.externalSync) {
            // A push (or other external "data changed" nudge) re-syncs the list so
            // the per-flight summaries reflect the newest online packs. Warm
            // refresh — the current list stays on screen (see loadFlights).
            Task { await viewModel?.loadFlights() }
        }
        .onChange(of: selection) { oldValue, newValue in
            // Back on the list from a briefing: a moment the rating prompt may ask.
            if newValue == nil, case .flight(let flight) = oldValue {
                appState.reviewPrompt.briefingClosed(flight: flight)
            }
            // A row showing the "Debrief" nudge opens its briefing on the
            // Observed tab's Debrief section (#1024), like the debrief push.
            if case .flight(let flight) = newValue, flight.needsDebrief {
                appState.requestObservedTab(flightId: flight.id)
            }
            // Returned from a briefing (or the map) to the list — re-pull so any
            // per-flight field edited elsewhere (flexibility, departure times,
            // name, alternates config) is current, not just what was cached when
            // the list last loaded. Warm refresh: `loadFlights` self-dedupes
            // (guard on `isLoading`) and keeps the current list on screen. Fires
            // only on a real transition, never the initial `nil`, so it can't
            // double-load against the `.task` first load.
            if newValue == nil {
                Task { await viewModel?.loadFlights() }
            }
        }
        // Sequence the forecast-map tip after the add-flight tip: when the
        // add-flight tip is dismissed — closed via its × OR acted on — donate the
        // event that makes the forecast-map tip eligible, so the pair reads in
        // order (#312).
        .task {
            for await status in addFlightTip.statusUpdates {
                if case .invalidated = status {
                    await FlightListTipEvents.addFlightTipSeen.donate()
                    break
                }
            }
        }
        .onAppear {
            // Recovery for the narrow window where the app is killed between the
            // add-flight tip invalidating and the donate() above completing:
            // `statusUpdates` is a change stream, so it won't replay
            // `.invalidated` next launch. If the add-flight tip is already
            // dismissed but the event never landed, donate proactively so the
            // forecast-map tip can't get stuck permanently ineligible.
            if case .invalidated = addFlightTip.status,
               FlightListTipEvents.addFlightTipSeen.donations.isEmpty {
                Task { await FlightListTipEvents.addFlightTipSeen.donate() }
            }
        }
    }

    /// Consume an App Intent's navigation target (set on `AppState`) and route to
    /// it. Reuses the same `selectedFlight` seam a tap would drive. When the
    /// target flight isn't in the loaded list yet (cold launch, list still
    /// fetching), the pending value is left in place and re-tried after the next
    /// load completes.
    private func applyPendingNavigation() {
        guard let nav = appState.pendingNavigation else { return }
        switch nav {
        case .flightList:
            selection = nil
            appState.clearPendingNavigation()
        case .forecastMap(let deepLink):
            openForecastMap(deepLink: deepLink.isEmpty ? nil : deepLink)
            appState.clearPendingNavigation()
        case .historicalMap(let deepLink):
            openHistoricalMap(deepLink: deepLink.isEmpty ? nil : deepLink)
            appState.clearPendingNavigation()
        case .nowMap(let deepLink):
            openNowMap(deepLink: deepLink.isEmpty ? nil : deepLink)
            appState.clearPendingNavigation()
        case .trip(let tripId):
            // The coalesced trip push carries `trip_id` and no `flight_id` — the
            // chain, not one leg, is the unit of attention — so this is the tap
            // target for it, and for a `/trip.html?id=` Universal Link. Unlike
            // `.briefing`, there is nothing to look up in the loaded list: the
            // trip screen fetches its own data and reports its own 404.
            selection = .trip(id: tripId)
            appState.clearPendingNavigation()
        case .tripShare(let code):
            // Resolve `/t/{code}` to a trip id, then open the ordinary trip
            // screen — no preview sheet, because the trip screen already *is*
            // the read-only view for a recipient (it reads `role` and leaves
            // every owner control off). Keep the pending target while the
            // repository isn't ready, the same sign-in resumption path as
            // `.share`.
            guard let tripRepo = appState.tripRepository else { return }
            appState.clearPendingNavigation()
            Task {
                do {
                    let trip = try await tripRepo.tripByShareCode(code)
                    selection = .trip(id: trip.id)
                } catch let error as APIError {
                    shareResolveError = {
                        if case .notFound = error {
                            // The all-or-nothing rule, in the recipient's words:
                            // one private leg closes the whole trip.
                            return "This shared trip isn’t available. The link may be wrong, or one of its flights is private."
                        }
                        return error.errorDescription ?? "Couldn’t open the shared trip."
                    }()
                } catch {
                    shareResolveError = error.localizedDescription
                }
            }
        case .share(let code):
            // Resolve the share code to a flight and present the preview. Keep the
            // pending target when the repository isn't ready yet (e.g. the link
            // arrived while signed out) so it re-applies once the list appears
            // authenticated — that's the sign-in resumption path (#446).
            guard let repo = appState.repository else { return }
            appState.clearPendingNavigation()
            Task {
                do {
                    let flight = try await repo.flightByShareCode(code)
                    if flight.role == .subscriber {
                        sharedPreviewFlight = flight
                    } else {
                        // Opening your OWN share link (self-share, testing, a link
                        // that bounced back via Messages): the resolver returns
                        // role == .owner. Skip the subscriber "Subscribe" banner —
                        // subscribing to your own flight 409s — and just open the
                        // flight normally, preferring the list's instance so the
                        // sidebar selection highlights.
                        if case .loaded(let flights)? = viewModel?.state,
                           let match = flights.first(where: { $0.id == flight.id }) {
                            selection = .flight(match)
                        } else {
                            selection = .flight(flight)
                        }
                    }
                } catch let error as APIError {
                    shareResolveError = {
                        if case .notFound = error {
                            return "This shared flight isn’t available. The link may be wrong, or the owner made it private."
                        }
                        return error.errorDescription ?? "Couldn’t open the shared flight."
                    }()
                } catch {
                    shareResolveError = error.localizedDescription
                }
            }
        case .briefing(let flightId), .briefingObserved(let flightId):
            guard let vm = viewModel, case .loaded(let flights) = vm.state else { return }
            // A flight-day push tap (#754): the briefing screen opens on Observed.
            // Requested before routing so a freshly created screen sees it.
            if case .briefingObserved = nav { appState.requestObservedTab(flightId: flightId) }
            if let match = flights.first(where: { $0.id == flightId }) {
                selection = .flight(match)
                appState.clearPendingNavigation()
                reloadRetryFlightId = nil
            } else if vm.isOffline || vm.isRefreshing {
                // Offline/stale list, or a fresh fetch is still in flight — the
                // target flight (e.g. one just created) may still arrive. Keep the
                // target; the next load completion re-applies.
                return
            } else if reloadRetryFlightId != flightId {
                // Settled online list without the flight. It may be a cache-first
                // paint that predates a just-created flight, so force ONE
                // authoritative reload and re-check before giving up — otherwise a
                // push tap / Universal Link on a brand-new flight lands on the list
                // instead of opening the briefing.
                reloadRetryFlightId = flightId
                Task {
                    await vm.loadFlights()
                    applyPendingNavigation()
                }
            } else {
                // Authoritative reload still lacks it — the link names a flight
                // outside the viewer's list (a feedback email about another
                // pilot's flight, a link from a different sign-in account). The
                // server still serves GET /flights/{id} to any authenticated
                // viewer for a non-private flight, so fetch it directly instead
                // of silently landing on the list. A non-owner comes back
                // role == .subscriber and gets the same preview-before-subscribe
                // screen as a /s/{code} share link; a 404 (private/unknown)
                // surfaces an alert so the tap is never a silent no-op.
                // Keep the pending target when the repository isn't ready yet, as
                // the `.share` case does — clearing first would drop the deep link
                // for good instead of resuming it after sign-in.
                guard let repo = appState.repository else { return }
                reloadRetryFlightId = nil
                appState.clearPendingNavigation()
                Task {
                    do {
                        let flight = try await repo.flight(id: flightId)
                        if flight.role == .subscriber {
                            sharedPreviewFlight = flight
                        } else {
                            selection = .flight(flight)
                        }
                    } catch let error as APIError {
                        // Only a 404 means private/deleted/other-account. A
                        // transient failure (offline tap) must say so instead of
                        // blaming permissions — same split as the `.share` case.
                        shareResolveError = {
                            if case .notFound = error {
                                return "This briefing isn’t available. The flight may be private, deleted, or on a different account."
                            }
                            return error.errorDescription ?? "Couldn’t open this briefing."
                        }()
                    } catch {
                        shareResolveError = error.localizedDescription
                    }
                }
            }
        }
    }

    /// Drop the viewer's subscription to a shared flight, then reload the list so
    /// the row disappears. If the just-unsubscribed flight is the current detail
    /// selection (iPad), clear it so the detail pane doesn't dangle on a flight no
    /// longer in the list.
    private func unsubscribe(_ flight: FlightResponse, viewModel: FlightListViewModel) {
        Task {
            do {
                try await appState.repository?.unsubscribeFlight(id: flight.id)
                if selection == .flight(flight) { selection = nil }
                await viewModel.loadFlights()
            } catch let error as APIError {
                unsubscribeError = error.errorDescription ?? "Couldn’t unsubscribe from this flight."
            } catch {
                unsubscribeError = error.localizedDescription
            }
        }
    }

    /// Delete one of the user's own flights (confirmed), then reload the list so
    /// the row disappears. Same detail-pane hygiene as `unsubscribe`: if the
    /// deleted flight is the current iPad selection, clear it so the detail pane
    /// doesn't dangle on a flight the server no longer has.
    private func delete(_ flight: FlightResponse, viewModel: FlightListViewModel) {
        Task {
            do {
                if selection == .flight(flight) { selection = nil }
                try await viewModel.deleteFlight(flight)
            } catch let error as APIError {
                deleteError = error.errorDescription ?? "Couldn’t delete this flight."
            } catch {
                deleteError = error.localizedDescription
            }
        }
    }

    /// The pilot's own flight in its live window, when there is exactly one:
    /// the map's locate button sends its fix there (#761). With two, the fix
    /// could belong to either, so it goes nowhere.
    private var liveOwnedFlightId: String? {
        guard case .loaded(let flights) = viewModel?.state else { return nil }
        let positions = appState.livePositions
        let live = flights.filter { flight in
            flight.isEditable && flight.isInLiveObservationWindow(
                started: positions?.isStartedNotLanded(flightId: flight.id) == true
            )
        }
        return live.count == 1 ? live[0].id : nil
    }

    /// Open the forecast map: an iPad detail pane (regular width) or an iPhone
    /// `fullScreenCover` (compact) — retrofitting the sidebar later is expensive,
    /// so iPad is done from the start (#420).
    private func openForecastMap(deepLink: MapDeepLink?) {
        // Only force a fresh view (new `.id`) when a *new* deep link arrives while
        // the map is ALREADY open — that's the only case where the view is reused
        // and wouldn't otherwise apply the new state. A plain re-open (toolbar
        // button, or opening from closed) must NOT bump the token: doing so would
        // tear down the VM and its (day,hour) LRU cache — the thing that makes
        // `‹ ›` stepping instant — and re-fetch on a no-op tap.
        let alreadyOpen = selection == .forecastMap || (showMapCover && mapCoverKind == .forecast)
        if deepLink != nil, alreadyOpen {
            mapOpenToken &+= 1
        }
        mapDeepLink = deepLink
        presentMap(.forecast)
    }

    /// Open the historical map (#629) in the same containers as the forecast map.
    /// The token rule is the forecast map's: only a new deep link into an
    /// already-open historical map forces a fresh view.
    private func openHistoricalMap(deepLink: HistoricalMapDeepLink?) {
        let alreadyOpen = selection == .historicalMap || (showMapCover && mapCoverKind == .historical)
        if deepLink != nil, alreadyOpen {
            mapOpenToken &+= 1
        }
        historicalDeepLink = deepLink
        presentMap(.historical)
    }

    /// Open the Now mode (#1074) in the same containers, with the same token rule.
    private func openNowMap(deepLink: NowMapDeepLink?) {
        let alreadyOpen = selection == .nowMap || (showMapCover && mapCoverKind == .now)
        if deepLink != nil, alreadyOpen {
            mapOpenToken &+= 1
        }
        nowDeepLink = deepLink
        presentMap(.now)
    }

    /// The Now map's Forecast | Past | Now switch.
    private func switchMap(to kind: MapChrome.Kind) {
        switch kind {
        case .forecast: openForecastMap(deepLink: nil)
        case .past: openHistoricalMap(deepLink: nil)
        case .now: openNowMap(deepLink: nil)
        }
    }

    /// Present a map in exactly one container. If the size class flipped since a
    /// prior open (iPad Split View / Stage Manager resize), the other container
    /// could still describe "a map is open"; clear only the maps' own state (never
    /// a flight `selection`) so the two presentations can't both be live.
    private func presentMap(_ kind: MapKind) {
        if isCompact {
            if selection == .forecastMap || selection == .historicalMap || selection == .nowMap { selection = nil }
            mapCoverKind = kind
            showMapCover = true
        } else {
            showMapCover = false
            switch kind {
            case .forecast: selection = .forecastMap
            case .historical: selection = .historicalMap
            case .now: selection = .nowMap
            }
        }
    }

    /// Show/hide the split view's sidebar, for details that draw no navigation bar
    /// of their own (the forecast map). `.automatic` means "system's choice", which
    /// on a wide iPad is a visible sidebar — so it toggles to `.detailOnly`; every
    /// other state comes back to `.all`. That keeps the button an escape hatch: from
    /// the collapsed state it always restores the list.
    private func toggleSidebar() {
        withAnimation {
            columnVisibility = columnVisibility == .detailOnly ? .all : .detailOnly
        }
    }

    /// One row of the list: a trip header, one of its remaining legs, or an
    /// ordinary flight.
    ///
    /// A trip contributes a header plus its remaining legs as **plain siblings**,
    /// never as children of an expandable container. That is what keeps this
    /// safe: `List(selection:)` here drives the iPad detail pane, and nesting
    /// `NavigationLink`s inside a `DisclosureGroup` in a split-view sidebar is the
    /// fragile corner of the API. The indent is cosmetic.
    @ViewBuilder
    private func listRow(_ row: FlightListRow, viewModel: FlightListViewModel) -> some View {
        switch row {
        case .flight(let flight):
            flightRow(flight, viewModel: viewModel)
        case .tripHeader(let trip):
            NavigationLink(value: SidebarSelection.trip(id: trip.id)) {
                TripHeaderRow(trip: trip, isStale: viewModel.tripsAreStale)
            }
            // Marks the header as the trip rather than one more flight; dropped
            // while selected so the sidebar's highlight shows.
            .listRowBackground(
                selection == .trip(id: trip.id) ? nil : TripRowStyle.headerBackground
            )
            .contextMenu {
                // Trip-level actions only. With the legs already visible below,
                // this menu is a convenience rather than the thing paying for a
                // missing tap — so it does not duplicate them.
                Button {
                    selection = .trip(id: trip.id)
                } label: {
                    Label("Open Trip", systemImage: "arrow.forward.square")
                }
                if !viewModel.isOffline {
                    Button {
                        Task { await refreshTrip(trip) }
                    } label: {
                        Label("Refresh Trip", systemImage: "arrow.clockwise")
                    }
                    .disabled(trip.refresh?.active == true)
                }
            }
        case .tripLeg(let flight, _):
            flightRow(flight, viewModel: viewModel)
                // Cosmetic indent that ties the leg to its header. `listRowInsets`
                // rather than padding so the row's separator indents with it.
                .listRowInsets(EdgeInsets(top: 6, leading: 32, bottom: 6, trailing: 16))
                // The accent rail that hangs the leg off its header.
                .listRowBackground(
                    isSelected(flightId: flight.id) ? nil : TripRowStyle.legBackground
                )
        }
    }

    /// Whether the detail pane currently shows this flight.
    private func isSelected(flightId: String) -> Bool {
        if case .flight(let shown) = selection { return shown.id == flightId }
        return false
    }

    /// Start a trip refresh from the list's context menu.
    ///
    /// One `POST`; the server drives the chain one leg at a time and keeps going
    /// if the app is backgrounded. Never iterate the legs calling the per-flight
    /// refresh: the per-user cap would refuse the third and the two-worker
    /// executor would starve other users on the way.
    private func refreshTrip(_ trip: TripResponse) async {
        guard let tripRepository = appState.tripRepository else { return }
        do {
            _ = try await tripRepository.refreshTrip(tripId: trip.id)
            await viewModel?.loadFlights()
        } catch let error as APIError {
            tripActionError = error.errorDescription ?? "Couldn’t start the trip refresh."
        } catch {
            tripActionError = error.localizedDescription
        }
    }

    /// Open a Past-screen row's (or a trip leg's) briefing: the same selection a
    /// list tap makes. The list holds only the newest past flights
    /// (`FlightListViewModel.pastLimit`), so an older one is fetched by id.
    private func openPastFlight(_ id: String, viewModel: FlightListViewModel) {
        if case .loaded(let flights) = viewModel.state,
           let flight = flights.first(where: { $0.id == id }) {
            selection = .flight(flight)
            return
        }
        guard let repo = appState.repository else { return }
        Task {
            do {
                selection = .flight(try await repo.flight(id: id))
            } catch {
                pastOpenError = error.localizedDescription
            }
        }
    }

    /// One flight row (navigation + edit swipe/context menu). Shared by every
    /// section so the Past teaser renders identical rows.
    @ViewBuilder
    private func flightRow(_ flight: FlightResponse, viewModel: FlightListViewModel) -> some View {
        let hasCached = viewModel.cachedFlightIds.contains(flight.id)
        NavigationLink(value: SidebarSelection.flight(flight)) {
            // `.equatable()` so the row diffs on the briefing content it draws,
            // not `FlightResponse`'s id-only `==` — otherwise a same-id briefing
            // update wouldn't repaint the card until app relaunch (#426).
            FlightCardView(flight: flight, hasCachedData: hasCached,
                           isOffline: viewModel.isOffline,
                           isRefreshing: viewModel.refreshingFlightIds.contains(flight.id))
                .equatable()
        }
        .disabled(viewModel.isOffline && !hasCached)
        .swipeActions(edge: .leading, allowsFullSwipe: false) {
            // Quick debrief (#1062): flown / cancelled / monitor only without
            // opening the briefing; before departure, "Not flying?".
            if !viewModel.isOffline && flight.offersQuickDebrief {
                Button {
                    quickDebriefFlight = flight
                } label: {
                    Label(flight.isPast ? "Debrief" : "Not flying?", systemImage: "square.and.pencil")
                }
                .tint(.indigo)
                .accessibilityIdentifier("quickDebriefSwipeButton")
            }
        }
        .swipeActions(edge: .trailing, allowsFullSwipe: false) {
            // Subscribers can't edit shared flights, and editing is online-only
            // (it regenerates the briefing).
            if !viewModel.isOffline && flight.isEditable {
                Button {
                    editingFlight = flight
                } label: {
                    Label("Edit", systemImage: "pencil")
                }
                .tint(.blue)
                .accessibilityIdentifier("editFlightSwipeButton")
            }
            // Unsubscribe from a shared flight — the first row-removal flow on iOS
            // (#446). Online-only; drops the viewer's subscription then reloads.
            if !viewModel.isOffline && flight.role == .subscriber {
                Button(role: .destructive) {
                    unsubscribe(flight, viewModel: viewModel)
                } label: {
                    Label("Unsubscribe", systemImage: "person.badge.minus")
                }
            }
            // Delete an owned flight, matching the web's Delete button. Owner-only
            // (the server 404s a subscriber's delete) and online-only. Never
            // immediate: it opens the destructive confirmation. `allowsFullSwipe`
            // is already false on this edge, so a long swipe can't trigger it.
            if !viewModel.isOffline && flight.isEditable {
                Button(role: .destructive) {
                    deleteCandidate = flight
                } label: {
                    Label("Delete", systemImage: "trash")
                }
                .accessibilityIdentifier("deleteFlightSwipeButton")
            }
        }
        .contextMenu {
            // A leg rendered flat rather than under a trip header still belongs
            // to a chain — most often a leg someone shared, whose trip is not in
            // the viewer's own `trips()`. Without this the badge names a trip the
            // pilot has no way to open, and a shared leg is a dead end.
            if let trip = flight.trip {
                Button {
                    selection = .trip(id: trip.id)
                } label: {
                    Label("Open Trip", systemImage: "arrow.forward.square")
                }
            }
            if !viewModel.isOffline && flight.isEditable {
                Button {
                    editingFlight = flight
                } label: {
                    Label("Edit Flight", systemImage: "pencil")
                }
                Button {
                    duplicatingFlight = flight
                } label: {
                    Label("Duplicate\u{2026}", systemImage: "plus.square.on.square")
                }
            }
            if !viewModel.isOffline && flight.offersQuickDebrief {
                Button {
                    quickDebriefFlight = flight
                } label: {
                    Label(flight.isPast ? "Debrief\u{2026}" : "Not Flying\u{2026}", systemImage: "square.and.pencil")
                }
                .accessibilityIdentifier("quickDebriefMenuItem")
            }
            // Owner sharing (#446): share the short /s/{code} link. Hidden for
            // private flights and subscribers (isShareable) — recipients of a
            // private link would 404, mirroring the web share gate.
            // Presents `ShareActivitySheet`, not `ShareLink`, so this entry point
            // carries the same "Open in Safari" activity as the briefing toolbar's
            // Share button — sharing the same flight from two places behaved
            // differently otherwise.
            if flight.isShareable, flight.shareCode != nil {
                Button {
                    shareFlight = flight
                } label: {
                    Label("Share Flight", systemImage: "square.and.arrow.up")
                }
            }
            if !viewModel.isOffline && flight.role == .subscriber {
                Button(role: .destructive) {
                    unsubscribe(flight, viewModel: viewModel)
                } label: {
                    Label("Unsubscribe", systemImage: "person.badge.minus")
                }
            }
            if !viewModel.isOffline && flight.isEditable {
                Button(role: .destructive) {
                    deleteCandidate = flight
                } label: {
                    Label("Delete Flight", systemImage: "trash")
                }
                .accessibilityIdentifier("deleteFlightMenuItem")
            }
        }
    }

    // MARK: - Logbook grouping (Future · Recent · Past, §4.4)

    struct FlightGroup { let title: String; let flights: [FlightResponse] }

    /// Trip-grouped rows for every section except Past, keyed by section title.
    /// One `TripGrouping.sectionRows` pass across them all — see its rules. Past
    /// stays flat (server-paginated) and is not included.
    static func groupedRows(
        _ groups: [FlightGroup],
        trips: [TripResponse]
    ) -> [String: [FlightListRow]] {
        let grouping = groups.filter { $0.title != "Past" }
        let rows = TripGrouping.sectionRows(for: grouping.map(\.flights), trips: trips)
        return Dictionary(zip(grouping.map(\.title), rows), uniquingKeysWith: { first, _ in first })
    }

    /// Group flights into Future · Recent · Past. Recent and Past are always
    /// most-recent-first; Future follows the user's `flight_order` preference
    /// (#536). Empty groups are dropped.
    ///
    /// Prefers the server's `section` (the authoritative debrief-nudge window:
    /// `recent` = recent past flights not yet debriefed, bounded server-side). A
    /// legacy server that omits `section` falls back to client-side bucketing
    /// (Future until the flight ends, Recent = departed within 7 days) so the
    /// list still groups.
    ///
    /// The sort is applied here rather than inherited from the server because
    /// this view has always owned its own ordering; passing `order` in keeps the
    /// function pure and testable.
    static func groupedFlights(
        _ flights: [FlightResponse],
        order: FlightOrder = .furthestFirst,
        now: Date = AppClock.now()
    ) -> [FlightGroup] {
        func date(_ f: FlightResponse) -> Date { f.departureDate ?? now }
        func bucketed(_ future: [FlightResponse], _ recent: [FlightResponse], _ past: [FlightResponse]) -> [FlightGroup] {
            let futureSorted = order == .soonestFirst
                ? future.sorted { date($0) < date($1) }
                : future.sorted { date($0) > date($1) }
            return [
                FlightGroup(title: "Future", flights: futureSorted),
                FlightGroup(title: "Recent", flights: recent.sorted { date($0) > date($1) }),
                FlightGroup(title: "Past", flights: past.sorted { date($0) > date($1) }),
            ].filter { !$0.flights.isEmpty }
        }

        // Server-driven grouping when any flight carries a section.
        if flights.contains(where: { $0.section != nil }) {
            return bucketed(
                flights.filter { $0.resolvedSection(now: now) == .future },
                flights.filter { $0.resolvedSection(now: now) == .recent },
                flights.filter { $0.resolvedSection(now: now) == .past }
            )
        }

        // Legacy fallback: client-side bucketing, duration-aware at the Future
        // boundary so it keeps mirroring the server exactly.
        let recentCutoff = now.addingTimeInterval(-7 * 24 * 3600)
        var future: [FlightResponse] = []
        var recent: [FlightResponse] = []
        var past: [FlightResponse] = []
        for f in flights {
            let dep = f.departureDate ?? now
            if !f.hasEnded(now: now) { future.append(f) }
            else if dep >= recentCutoff { recent.append(f) }
            else { past.append(f) }
        }
        return bucketed(future, recent, past)
    }

    private var emptyStateView: some View {
        ContentUnavailableView {
            Label("No Flights", systemImage: "airplane")
        } description: {
            Text("Create a flight here or on the website to get started.")
        } actions: {
            VStack(spacing: 12) {
                Button {
                    showAddFlight = true
                } label: {
                    Label("New Flight", systemImage: "plus")
                }
                .buttonStyle(.borderedProminent)

                Button {
                    Task { await viewModel?.loadFlights() }
                } label: {
                    Label("Refresh", systemImage: "arrow.clockwise")
                }
                .buttonStyle(.bordered)

                Button {
                    openURL(AppState.defaultBaseURL)
                } label: {
                    Label("Open Website", systemImage: "safari")
                }
                .buttonStyle(.bordered)
            }
        }
    }
}

/// Thin banner shown atop the flight list when it's served from cache (offline).
/// Communicates the read-only state that would otherwise only show as dimmed
/// rows (#304 "showing cached"). Carries a stable identifier for the XCUITest
/// offline journey (#318).
private struct OfflineListBanner: View {
    /// The cache is also served when the server (not the phone) is down; say
    /// which, since the app-wide strip already carries the server's message.
    @State private var serviceStatus = ServiceStatusStore.shared

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: serviceStatus.current == nil ? "wifi.slash" : "icloud.slash")
                .foregroundStyle(.secondary)
            Text(serviceStatus.current == nil
                 ? "Offline — showing saved flights"
                 : "Server unavailable — showing saved flights")
                .font(.caption.weight(.medium))
                .foregroundStyle(.secondary)
            Spacer()
        }
        .padding(.horizontal, Theme.cardPadding)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity)
        .background(.regularMaterial)
        .accessibilityIdentifier("offlineBanner")
    }
}

extension FlightResponse: Hashable {
    static func == (lhs: FlightResponse, rhs: FlightResponse) -> Bool {
        lhs.id == rhs.id
    }

    func hash(into hasher: inout Hasher) {
        hasher.combine(id)
    }
}
