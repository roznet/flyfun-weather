//
//  ReviewPromptTests.swift
//  flyfun-weatherTests
//
//  When the App Store rating prompt may ask. Android twin:
//  `ReviewPromptRulesTest.kt` — the same cases, so the two apps agree.
//

import Foundation
import Testing
@testable import flyfun_weather

@Suite("Review prompt rules")
struct ReviewPromptRulesTests {
    static let day: TimeInterval = 86_400
    static let t0 = Date(timeIntervalSince1970: 1_800_000_000)  // 2027-01-15 08:00 UTC

    /// Opens own flights `ids` on the given day offsets from `t0`.
    static func opened(_ opens: [(String, Int)]) -> ReviewPromptState {
        opens.reduce(ReviewPromptState()) { state, open in
            ReviewPromptRules.recordingBriefingOpened(state, flightId: open.0, isOwnFlight: true,
                                                     now: t0 + Double(open.1) * day)
        }
    }

    static let qualified = opened([("a", 0), ("b", 0), ("c", 1)])

    @Test func asksOnceThreeFlightsOverTwoDays() {
        #expect(ReviewPromptRules.shouldAsk(Self.qualified, now: Self.t0 + 2 * Self.day,
                                            appVersion: "1.20", inFlight: false))
    }

    @Test func twoFlightsDoNotQualify() {
        let state = Self.opened([("a", 0), ("b", 1)])
        #expect(!ReviewPromptRules.isQualified(state))
    }

    @Test func threeFlightsOnOneDayDoNotQualify() {
        let state = Self.opened([("a", 0), ("b", 0), ("c", 0)])
        #expect(!ReviewPromptRules.isQualified(state))
    }

    @Test func reopeningAFlightDoesNotCountTwice() {
        let state = Self.opened([("a", 0), ("a", 1), ("b", 2)])
        #expect(state.flightFirstOpenDays.count == 2)
        #expect(state.flightFirstOpenDays["a"] == ReviewPromptRules.dayKey(Self.t0))
    }

    @Test func sharedFlightsDoNotCount() {
        let state = ReviewPromptRules.recordingBriefingOpened(ReviewPromptState(), flightId: "x",
                                                              isOwnFlight: false, now: Self.t0)
        #expect(state.flightFirstOpenDays.isEmpty)
    }

    @Test func neverInFlight() {
        #expect(!ReviewPromptRules.shouldAsk(Self.qualified, now: Self.t0 + 2 * Self.day,
                                             appVersion: "1.20", inFlight: true))
    }

    @Test func quietAfterThumbDown() {
        var state = Self.qualified
        state.lastThumbDownAt = Self.t0 + 2 * Self.day
        #expect(!ReviewPromptRules.shouldAsk(state, now: Self.t0 + 15 * Self.day,
                                             appVersion: "1.20", inFlight: false))
        #expect(ReviewPromptRules.shouldAsk(state, now: Self.t0 + 17 * Self.day,
                                            appVersion: "1.20", inFlight: false))
    }

    @Test func oncePerVersionAndSpaced() {
        var state = Self.qualified
        state.lastPromptAt = Self.t0
        state.lastPromptVersion = "1.20"
        // Same version: never again.
        #expect(!ReviewPromptRules.shouldAsk(state, now: Self.t0 + 300 * Self.day,
                                             appVersion: "1.20", inFlight: false))
        // New version, too soon.
        #expect(!ReviewPromptRules.shouldAsk(state, now: Self.t0 + 100 * Self.day,
                                             appVersion: "1.21", inFlight: false))
        // New version, 120 days on.
        #expect(ReviewPromptRules.shouldAsk(state, now: Self.t0 + 121 * Self.day,
                                            appVersion: "1.21", inFlight: false))
    }

    @Test func trackedFlightsAreCapped() {
        let opens = (0..<60).map { ("f\($0)", $0 % 3) }
        #expect(Self.opened(opens).flightFirstOpenDays.count == ReviewPromptRules.maxTrackedFlights)
    }

    @Test func dayKeyIsUTC() {
        // 2027-01-15 23:30 UTC is still the 15th whatever the device's zone.
        let late = Date(timeIntervalSince1970: 1_800_000_000 + 15.5 * 3600)
        #expect(ReviewPromptRules.dayKey(late) == "2027-01-15")
    }
}

@Suite("Review prompt store")
@MainActor
struct ReviewPromptStoreTests {
    static func flight(_ id: String) -> FlightResponse { makeFlight(id: id) }

    func makeStore(now: @escaping () -> Date) -> (ReviewPromptStore, UserDefaults) {
        let suite = "ReviewPromptStoreTests-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defaults.removePersistentDomain(forName: suite)
        return (ReviewPromptStore(defaults: defaults, appVersion: "1.20", now: now), defaults)
    }

    @Test func asksAtTheThirdFlightOnASecondDayThenNotAgain() {
        var clock = ReviewPromptRulesTests.t0
        let (store, defaults) = makeStore { clock }
        for id in ["a", "b"] {
            store.briefingOpened(flight: Self.flight(id)) { false }
            store.briefingClosed(flight: Self.flight(id))
        }
        #expect(store.requestToken == 0)
        clock += ReviewPromptRulesTests.day
        store.briefingOpened(flight: Self.flight("c")) { false }
        store.briefingClosed(flight: Self.flight("c"))
        #expect(store.requestToken == 1)
        // A second moment before the presenter runs does not ask twice.
        store.thumbUp()
        #expect(store.requestToken == 1)
        // The ask is recorded only when the presenter takes it.
        #expect(store.state.lastPromptVersion == nil)
        #expect(store.takeRequest())
        #expect(!store.takeRequest())
        // Same version: a later thumbs-up does not ask again.
        store.thumbUp()
        #expect(store.requestToken == 1)
        // Persisted: a new store on the same defaults remembers the ask.
        let reloaded = ReviewPromptStore(defaults: defaults, appVersion: "1.20") { clock }
        #expect(reloaded.state.lastPromptVersion == "1.20")
        #expect(reloaded.state.flightFirstOpenDays.count == 3)
    }

    @Test func thumbUpInFlightDoesNotAsk() {
        var clock = ReviewPromptRulesTests.t0
        let (store, _) = makeStore { clock }
        store.briefingOpened(flight: Self.flight("a")) { false }
        store.briefingOpened(flight: Self.flight("b")) { false }
        clock += ReviewPromptRulesTests.day
        store.briefingOpened(flight: Self.flight("c")) { true }
        store.thumbUp()
        #expect(store.requestToken == 0)
    }

    @Test func thumbDownSilencesTheNextMoment() {
        var clock = ReviewPromptRulesTests.t0
        let (store, _) = makeStore { clock }
        store.briefingOpened(flight: Self.flight("a")) { false }
        store.briefingOpened(flight: Self.flight("b")) { false }
        clock += ReviewPromptRulesTests.day
        store.briefingOpened(flight: Self.flight("c")) { false }
        store.thumbDown()
        store.debriefedFlown()
        #expect(store.requestToken == 0)
    }
}
