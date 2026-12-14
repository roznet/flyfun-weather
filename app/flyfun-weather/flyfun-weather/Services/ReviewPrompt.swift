import Foundation
import OSLog
import StoreKit
import SwiftUI

/// What the App Store rating prompt has seen on this device. Kept in
/// `UserDefaults`; nothing goes to the server.
nonisolated struct ReviewPromptState: Codable, Equatable, Sendable {
    /// Own flights whose briefing was opened, flight id → UTC day (`yyyy-MM-dd`)
    /// of the first open. Capped at `ReviewPromptRules.maxTrackedFlights`.
    var flightFirstOpenDays: [String: String] = [:]
    var lastThumbDownAt: Date?
    var lastPromptAt: Date?
    /// Marketing version the last prompt was asked on.
    var lastPromptVersion: String?
}

/// When to ask for an App Store / Play rating.
/// SYNC: Android `app/android/app/src/main/kotlin/aero/flyfun/weather/model/rules/ReviewPromptRules.kt`
/// (tests: `ReviewPromptRulesTest.kt`). Keep the numbers, rules and test cases identical.
///
/// A pilot qualifies once they have opened the briefing of at least
/// `minFlights` of their own flights, first opened on at least `minDays`
/// different days: they came back and used the app for new flights. The
/// moments that may ask are positive or at the end of a task (a thumbs-up, a
/// quick debrief marked flown, back to the flight list from a briefing), and
/// never while a flight is in its tracking window.
nonisolated enum ReviewPromptRules {
    static let minFlights = 3
    static let minDays = 2
    /// No ask within this many days of a thumbs-down.
    static let thumbDownQuietDays = 14
    /// Days between two asks (the store caps on its side as well).
    static let minDaysBetweenPrompts = 120
    static let maxTrackedFlights = 50

    static func dayKey(_ date: Date) -> String {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        let c = calendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
    }

    /// The state after opening a flight's briefing. Only own flights count: a
    /// shared flight was planned by someone else.
    static func recordingBriefingOpened(_ state: ReviewPromptState, flightId: String,
                                        isOwnFlight: Bool, now: Date) -> ReviewPromptState {
        guard isOwnFlight, state.flightFirstOpenDays[flightId] == nil,
              state.flightFirstOpenDays.count < maxTrackedFlights else { return state }
        var next = state
        next.flightFirstOpenDays[flightId] = dayKey(now)
        return next
    }

    static func isQualified(_ state: ReviewPromptState) -> Bool {
        state.flightFirstOpenDays.count >= minFlights
            && Set(state.flightFirstOpenDays.values).count >= minDays
    }

    /// Whether a prompt moment should ask now.
    static func shouldAsk(_ state: ReviewPromptState, now: Date, appVersion: String,
                          inFlight: Bool) -> Bool {
        guard !inFlight, isQualified(state) else { return false }
        if let down = state.lastThumbDownAt,
           now.timeIntervalSince(down) < Double(thumbDownQuietDays) * 86_400 { return false }
        if state.lastPromptVersion == appVersion { return false }
        if let last = state.lastPromptAt,
           now.timeIntervalSince(last) < Double(minDaysBetweenPrompts) * 86_400 { return false }
        return true
    }
}

/// Holds the rating-prompt state and decides when to ask. The views report
/// moments; `reviewPromptPresenter()` at the app root shows the system sheet.
@Observable
@MainActor
final class ReviewPromptStore {
    /// Bumped when a moment decides to ask; the presenter watches it.
    private(set) var requestToken = 0
    /// A request waits for the presenter. The ask is recorded only when the
    /// presenter takes it (`takeRequest`), so a request that is never shown
    /// (UI tests, the view gone) does not use up this version's ask.
    @ObservationIgnored private var requestPending = false
    private(set) var state: ReviewPromptState
    /// The briefing on screen, and whether it is in its flight window right
    /// now (read at the moment of asking): a thumb there in flight never asks.
    @ObservationIgnored private var openBriefing: (flightId: String, inFlight: () -> Bool)?

    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private let appVersion: String
    @ObservationIgnored private let now: () -> Date
    private static let key = "reviewPromptState"
    private static let logger = Logger(subsystem: "aero.flyfun.weather", category: "ReviewPrompt")

    init(defaults: UserDefaults = .standard,
         appVersion: String = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? "?",
         now: @escaping () -> Date = { AppClock.now() }) {
        self.defaults = defaults
        self.appVersion = appVersion
        self.now = now
        if let data = defaults.data(forKey: Self.key),
           let decoded = try? JSONDecoder().decode(ReviewPromptState.self, from: data) {
            state = decoded
        } else {
            state = ReviewPromptState()
        }
    }

    /// A flight's briefing opened. `inFlight` answers whether it is in its
    /// flight window at the time it is called.
    func briefingOpened(flight: FlightResponse, inFlight: @escaping () -> Bool) {
        openBriefing = (flight.id, inFlight)
        update(ReviewPromptRules.recordingBriefingOpened(state, flightId: flight.id,
                                                         isOwnFlight: flight.isEditable, now: now()))
    }

    func thumbDown() {
        var next = state
        next.lastThumbDownAt = now()
        update(next)
    }

    /// A thumbs-up was sent from the open briefing.
    func thumbUp() { momentReached(inFlight: openBriefing?.inFlight() ?? false) }

    /// Back on the flight list from this flight's briefing.
    func briefingClosed(flight: FlightResponse) {
        let inFlight = openBriefing?.flightId == flight.id
            ? (openBriefing?.inFlight() ?? false)
            : flight.isInTrackingWindow()
        openBriefing = nil
        momentReached(inFlight: inFlight)
    }

    /// The flight list's quick debrief closed with the flight saved as flown.
    func debriefedFlown() { momentReached(inFlight: false) }

    private func momentReached(inFlight: Bool) {
        let at = now()
        guard !requestPending,
              ReviewPromptRules.shouldAsk(state, now: at, appVersion: appVersion, inFlight: inFlight) else { return }
        requestPending = true
        requestToken &+= 1
    }

    /// The presenter is about to show the sheet: true once per request, and
    /// records the ask then.
    func takeRequest() -> Bool {
        guard requestPending else { return false }
        requestPending = false
        var next = state
        next.lastPromptAt = now()
        next.lastPromptVersion = appVersion
        update(next)
        Self.logger.info("Requesting an App Store rating")
        return true
    }

    private func update(_ next: ReviewPromptState) {
        guard next != state else { return }
        state = next
        if let data = try? JSONEncoder().encode(next) {
            defaults.set(data, forKey: Self.key)
        }
    }
}

extension URL {
    /// The App Store page's "Write a Review" sheet (Settings ▸ Rate the App).
    static let appStoreWriteReview = URL(string: "https://apps.apple.com/app/id6760951972?action=write-review")!
}

private struct ReviewPromptPresenter: ViewModifier {
    let store: ReviewPromptStore
    @Environment(\.requestReview) private var requestReview

    func body(content: Content) -> some View {
        content.onChange(of: store.requestToken) {
            // Debug builds always show the sheet: keep it out of the UI journeys.
            #if DEBUG
            guard !AppState.isUITesting else { return }
            #endif
            Task {
                // Let the sheet or navigation that triggered it settle first.
                try? await Task.sleep(for: .seconds(1.5))
                if store.takeRequest() { requestReview() }
            }
        }
    }
}

extension View {
    /// Shows the system rating sheet when `store` asks. Apple decides whether
    /// it actually appears (at most three times a year, never in TestFlight).
    func reviewPromptPresenter(_ store: ReviewPromptStore) -> some View {
        modifier(ReviewPromptPresenter(store: store))
    }
}
