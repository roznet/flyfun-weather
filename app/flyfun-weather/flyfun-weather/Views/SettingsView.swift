import SwiftUI
import UIKit
#if DEBUG
import TipKit
#endif

/// App settings: account management, links, and legal.
struct SettingsView: View {
    @Environment(AppState.self) private var appState
    @Environment(\.openURL) private var openURL
    @Environment(\.dismiss) private var dismiss

    @State private var showSignOutWarning = false
    @State private var showDeleteConfirmation = false
    @State private var showFinalConfirmation = false
    @State private var isDeleting = false
    @State private var errorMessage: String?
    @State private var pushBusy = false
    @State private var notifyBusy = false
    @State private var flightOrderBusy = false
    @State private var liveAlertsBusy = false
    @State private var autorouterBusy = false
    @State private var autorouterError: String?
    @State private var autorouterLinker = AutorouterLinker()
    @State private var showPushDeniedAlert = false
    #if DEBUG
    /// Transient footer message for the Developer sections (tips overrides, copy).
    @State private var developerNotice: String?
    #endif

    var body: some View {
        NavigationStack {
            List {
                Section {
                    Button {
                        // The web settings page, not the site root — this button
                        // lives *in* Settings, so it should land on the same
                        // subject (preferences, aircraft, profiles, services)
                        // rather than the flight list.
                        openURL(.flyfunWeb("settings.html"))
                    } label: {
                        Label("Open Settings on Website", systemImage: "safari")
                    }
                }

                // Aircraft (#778): the full list lives on its own screen so the
                // rows keep their swipe actions.
                if let repository = appState.repository {
                    Section {
                        NavigationLink {
                            AircraftListView(repository: repository)
                        } label: {
                            Label("My Aircraft", systemImage: "airplane")
                        }
                        .accessibilityIdentifier("settingsAircraftLink")
                    } header: {
                        Text("Aircraft")
                    } footer: {
                        Text("Add, edit or delete your aircraft, and choose the default for new flights.")
                    }
                }

                Section {
                    Link(destination: .appStoreWriteReview) {
                        Label("Rate FlyFun Weather", systemImage: "star")
                    }
                    Link(destination: URL(string: "https://weather.flyfun.aero/privacy")!) {
                        Label("Privacy Policy", systemImage: "hand.raised")
                    }
                }

                Section {
                    if notifyPrefs.decayNotice {
                        Label(
                            "Email was turned back on because you removed your last push device — otherwise you'd have no way to receive updates.",
                            systemImage: "envelope.badge"
                        )
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                    }

                    Picker("Briefing updates", selection: Binding(
                        get: { notifyPrefs.briefingUpdates },
                        set: { setBriefingUpdates($0) }
                    )) {
                        Text("Off").tag(BriefingUpdates.off)
                        Text("Assessment changes").tag(BriefingUpdates.changes)
                        Text("Every update").tag(BriefingUpdates.every)
                    }
                    .disabled(notifyBusy || appState.apiClient == nil)

                    Toggle("Email", isOn: Binding(
                        get: { notifyPrefs.emailEnabled },
                        set: { setEmail($0) }
                    ))
                    .disabled(emailLocked || notifyBusy || appState.apiClient == nil)

                    Toggle("Push", isOn: Binding(
                        get: { notifyPrefs.pushEnabled },
                        set: { setPush($0) }
                    ))
                    .disabled(pushBusy || appState.apiClient == nil)

                    // Live alerts (#754): a content toggle on the push channel,
                    // shown only with a device — outside the channel invariant.
                    if notifyPrefs.hasPushDevice {
                        Toggle("Live alerts on flight day", isOn: Binding(
                            get: { notifyPrefs.liveAlertsEnabled },
                            set: { setLiveAlerts($0) }
                        ))
                        .disabled(liveAlertsBusy || appState.apiClient == nil)
                    }
                } header: {
                    Text("Notifications")
                } footer: {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("“Assessment changes” notifies when an update changes your flight's assessment — the GREEN/AMBER/RED headline or early outlook. Push is suppressed while you're looking at the app.")
                        if notifyPrefs.hasPushDevice {
                            Text("Live alerts: on auto-refresh flights, from 3 h before departure to 1 h after arrival, a push when an alert appears and when one clears. Needs Push on; never by email.")
                        }
                        if emailLocked {
                            Text("Email is your only channel — set Briefing updates to Off to stop, or enable Push.")
                        }
                    }
                }

                Section {
                    Picker("Upcoming flights", selection: Binding(
                        get: { notifyPrefs.flightOrderPreference },
                        set: { setFlightOrder($0) }
                    )) {
                        ForEach(FlightOrder.allCases) { order in
                            Text(order.label).tag(order)
                        }
                    }
                    .disabled(flightOrderBusy || appState.apiClient == nil)
                } header: {
                    Text("Flights")
                } footer: {
                    Text("“Furthest first” puts the flight departing last at the top, so newly added flights appear first. “Soonest first” puts the flight departing next at the top. Applies to upcoming flights only — past flights always stay most-recent-first.")
                }

                Section {
                    if notifyPrefs.autorouterLinked {
                        LabeledContent("Autorouter") {
                            Label("Connected", systemImage: "checkmark.circle.fill")
                                .foregroundStyle(.green)
                        }
                        Button("Disconnect Autorouter", role: .destructive) {
                            Task { await disconnectAutorouter() }
                        }
                        .disabled(autorouterBusy || appState.repository == nil)
                    } else {
                        Button {
                            Task { await connectAutorouter() }
                        } label: {
                            Label("Connect Autorouter", systemImage: "link")
                        }
                        .disabled(autorouterBusy || appState.repository == nil)
                        .accessibilityIdentifier("settingsConnectAutorouter")
                    }
                    if let autorouterError {
                        Text(autorouterError)
                            .font(.footnote)
                            .foregroundStyle(.red)
                    }
                } header: {
                    Text("Services")
                } footer: {
                    Text("Connect your autorouter.aero account to add the GRAMET to your briefings and import the routes you've planned there when adding a flight.")
                }

                Section {
                    Picker("Auto-Download", selection: Binding(
                        get: { appState.settings.autoDownloadMode },
                        set: { appState.settings.autoDownloadMode = $0 }
                    )) {
                        ForEach(AutoDownloadMode.allCases) { mode in
                            Text(mode.label).tag(mode)
                        }
                    }
                } header: {
                    Text("Offline")
                } footer: {
                    Text("Automatically download upcoming briefings (today and later) for offline use, so Skew-Ts and the full briefing open instantly without a connection. A briefing is typically 0.1–0.7 MB; nothing is downloaded in Low Data Mode. Briefings for flights more than \(AppState.cacheRetentionDays) days past are cleared automatically.")
                }

                Section {
                    Label("Supplementary Tool", systemImage: "info.circle")
                        .foregroundStyle(.secondary)
                } footer: {
                    Text("FlyFun Weather is an exploratory briefing tool. It is not a substitute for official weather briefings (e.g. FSS, DATIS, or your country's AIS). Always verify conditions through approved sources before flight.")
                }

                Section {
                    Button {
                        Task {
                            if let caching = appState.cachingRepository,
                               !(await caching.cachedPacks()).isEmpty {
                                showSignOutWarning = true
                            } else {
                                appState.logout()
                            }
                        }
                    } label: {
                        Label("Sign Out", systemImage: "rectangle.portrait.and.arrow.right")
                    }
                }

                Section {
                    Button(role: .destructive) {
                        showDeleteConfirmation = true
                    } label: {
                        if isDeleting {
                            HStack {
                                Label("Deleting Account...", systemImage: "trash")
                                Spacer()
                                ProgressView()
                            }
                        } else {
                            Label("Delete Account", systemImage: "trash")
                        }
                    }
                    .disabled(isDeleting)
                } footer: {
                    Text("Permanently deletes your account and all associated data (flights, briefings, preferences). This cannot be undone.")
                }

                if let errorMessage {
                    Section {
                        Text(errorMessage)
                            .foregroundStyle(.red)
                            .font(.caption)
                    }
                }

                #if DEBUG
                Section {
                    // Identifies the binary on the device: stamped into the built
                    // Info.plist at compile time by scripts/stamp-build-info.sh.
                    buildInfoRow("Version", BuildInfo.version)
                    buildInfoRow("Built", BuildInfo.buildDate ?? "not stamped")
                    buildInfoRow("Commit", BuildInfo.revision ?? "not stamped")
                    Button {
                        UIPasteboard.general.string = BuildInfo.summary
                        developerNotice = "Build info copied: \(BuildInfo.summary)"
                    } label: {
                        Label("Copy Build Info", systemImage: "doc.on.doc")
                    }
                } header: {
                    Text("Developer")
                } footer: {
                    Text(developerNotice
                         ?? "Which source this binary was compiled from. A `-dirty` commit means the app sources had uncommitted changes at build time.")
                }

                // TipKit persists which coachmarks have been seen, so they never
                // reappear once dismissed. `resetDatastore()` can only run *before*
                // `Tips.configure()` (it throws `tipsDatastoreAlreadyConfigured` at
                // runtime), so for in-app testing we use the session overrides
                // instead: "Show All" force-displays every tip ignoring seen-state
                // and eligibility gates; "Reset" clears that override.
                Section {
                    Button {
                        Tips.showAllTipsForTesting()
                        developerNotice = "Showing all tips — open the briefing / Cross-Section tab to see them."
                    } label: {
                        Label("Show All Tips", systemImage: "lightbulb")
                    }
                    Button {
                        Tips.hideAllTipsForTesting()
                        developerNotice = "Override cleared — tips follow their normal seen-state and gates again."
                    } label: {
                        Label("Reset Tips Override", systemImage: "lightbulb.slash")
                    }
                } footer: {
                    Text("Force-show the briefing coachmarks (#312) for testing. Session-only — overrides reset on relaunch.")
                }
                #endif
            }
            .navigationTitle("Settings")
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
            .confirmationDialog(
                "Delete Account?",
                isPresented: $showDeleteConfirmation,
                titleVisibility: .visible
            ) {
                Button("Delete Account", role: .destructive) {
                    showFinalConfirmation = true
                }
            } message: {
                Text("All your flights, briefings, and settings will be permanently removed.")
            }
            .confirmationDialog(
                "Are you sure?",
                isPresented: $showFinalConfirmation,
                titleVisibility: .visible
            ) {
                Button("Permanently Delete", role: .destructive) {
                    Task { await performDeleteAccount() }
                }
            } message: {
                Text("This action cannot be undone. Your account and all data will be permanently deleted.")
            }
            .alert("Sign Out?", isPresented: $showSignOutWarning) {
                Button("Sign Out", role: .destructive) { appState.logout() }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text("You have downloaded packs. They won't be accessible until you sign in again.")
            }
            .alert("Notifications Disabled", isPresented: $showPushDeniedAlert) {
                Button("Open Settings") {
                    if let url = URL(string: UIApplication.openSettingsURLString) { openURL(url) }
                }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text("Enable notifications for FlyFun Weather in the iOS Settings app to receive briefing alerts.")
            }
            .onDisappear { dismissDecayNoticeIfShown() }
        }
    }

    #if DEBUG
    /// Label + monospaced value, selectable so a commit can be pulled off the screen.
    private func buildInfoRow(_ label: String, _ value: String) -> some View {
        HStack {
            Text(label)
            Spacer()
            Text(value)
                .font(.footnote.monospaced())
                .foregroundStyle(.secondary)
                .textSelection(.enabled)
        }
    }
    #endif

    /// Current notification preferences (server-cached).
    private var notifyPrefs: PreferencesResponse { appState.userPreferences.preferences }

    /// Push is a working channel only with a registered device and the flag on.
    private var pushAvailableAndOn: Bool { notifyPrefs.hasPushDevice && notifyPrefs.pushEnabled }

    /// Email is locked on only when there's no registered device at all — email
    /// is then the sole *available* channel while updates are active, so it can't
    /// be turned off (the only way to silence is Briefing updates = Off). When a
    /// device exists, both toggles stay editable and turning off the last enabled
    /// one reroutes to Off — mirroring the web model exactly (channel invariant).
    private var emailLocked: Bool { notifyPrefs.briefingUpdates != .off && !notifyPrefs.hasPushDevice }

    /// Toggle the push channel: on turn-on request iOS authorization + register,
    /// and only persist `notify_push=true` once granted; on turn-off just persist
    /// the flag (the device stays registered so the badge keeps syncing).
    private func setPush(_ enabled: Bool) {
        guard let client = appState.apiClient else { return }
        pushBusy = true
        Task {
            if enabled {
                switch await appState.enablePush() {
                case .enabled:
                    break   // enablePush already wrote notify_push = true
                case .promptDenied, .needsSettings:
                    // The user just declined the system prompt, or iOS is already
                    // denied (no re-prompt possible) — point them at Settings. The
                    // intent is kept so the foreground reconcile resumes push once
                    // they authorize there.
                    showPushDeniedAlert = true
                }
            } else {
                appState.setWantsPush(false)
                if !notifyPrefs.emailEnabled && notifyPrefs.briefingUpdates != .off {
                    // Turning off push while email is already off would strand the
                    // user with no channel — reroute to Off (mirrors setEmail and
                    // the web pushToggle reroute; the channel invariant).
                    await appState.userPreferences.updateBriefingUpdates(.off, using: client)
                }
                await appState.userPreferences.updateNotifyPush(false, using: client)
            }
            pushBusy = false
        }
    }

    /// Change the "Briefing updates" 3-stop. Leaving Off with no channel on
    /// re-enables email so scope≠off always keeps a working channel.
    private func setBriefingUpdates(_ updates: BriefingUpdates) {
        guard let client = appState.apiClient else { return }
        notifyBusy = true
        Task {
            if updates != .off && !notifyPrefs.emailEnabled && !pushAvailableAndOn {
                await appState.userPreferences.updateNotifyEmail(true, using: client)
            }
            await appState.userPreferences.updateBriefingUpdates(updates, using: client)
            notifyBusy = false
        }
    }

    /// Toggle the email channel. Turning off the only available channel means
    /// "silence me" → reroute to Briefing updates = Off (belt-and-suspenders;
    /// the toggle is disabled in that state, so this rarely runs).
    private func setEmail(_ enabled: Bool) {
        guard let client = appState.apiClient else { return }
        notifyBusy = true
        Task {
            if !enabled && !pushAvailableAndOn && notifyPrefs.briefingUpdates != .off {
                await appState.userPreferences.updateBriefingUpdates(.off, using: client)
            }
            await appState.userPreferences.updateNotifyEmail(enabled, using: client)
            notifyBusy = false
        }
    }

    /// Change the upcoming-flights ordering (#536). Server-backed: the PUT
    /// returns the full fresh preferences, which the store adopts as its cache,
    /// so the flight list reorders as soon as the round-trip lands.
    private func setLiveAlerts(_ enabled: Bool) {
        guard let client = appState.apiClient else { return }
        liveAlertsBusy = true
        Task {
            await appState.userPreferences.updateNotifyLiveAlerts(enabled, using: client)
            liveAlertsBusy = false
        }
    }

    private func setFlightOrder(_ order: FlightOrder) {
        guard let client = appState.apiClient else { return }
        flightOrderBusy = true
        Task {
            await appState.userPreferences.updateFlightOrder(order, using: client)
            flightOrderBusy = false
        }
    }

    /// Link Autorouter in an in-app browser (#625), then refresh preferences so
    /// the row flips to Connected. A cancel is silent.
    private func connectAutorouter() async {
        guard let repository = appState.repository else { return }
        autorouterBusy = true
        autorouterError = nil
        defer { autorouterBusy = false }
        do {
            guard try await autorouterLinker.connect(via: repository) else { return }
        } catch {
            autorouterError = AutorouterLinker.message(for: error)
            return
        }
        await refreshPreferences()
    }

    private func disconnectAutorouter() async {
        guard let repository = appState.repository else { return }
        autorouterBusy = true
        autorouterError = nil
        defer { autorouterBusy = false }
        do {
            try await repository.unlinkAutorouter()
        } catch {
            autorouterError = "Couldn't disconnect Autorouter: \(error.localizedDescription)"
            return
        }
        await refreshPreferences()
    }

    private func refreshPreferences() async {
        guard let client = appState.apiClient else { return }
        await appState.userPreferences.refresh(using: client)
    }

    /// Dismiss the one-time decay notice when the user leaves Settings.
    private func dismissDecayNoticeIfShown() {
        guard notifyPrefs.decayNotice, let client = appState.apiClient else { return }
        Task { await appState.userPreferences.dismissDecayNotice(using: client) }
    }

    private func performDeleteAccount() async {
        isDeleting = true
        errorMessage = nil
        do {
            try await appState.deleteAccount()
        } catch {
            errorMessage = "Failed to delete account: \(error.localizedDescription)"
            isDeleting = false
        }
    }
}
