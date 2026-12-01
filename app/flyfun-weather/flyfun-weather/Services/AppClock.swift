import Foundation

/// The app's "now" for what the flight list, briefing and Observed screens say
/// about time: ages ("12 min ago"), staleness, the live-observation window.
///
/// It is the device clock. The one exception is the mock app's live showcase
/// (`FixtureShowcase`, App Store screenshots, DEBUG only), which pins it just
/// after the flight tick it replays, so a recorded in-flight moment reads as it
/// did then. Plumbing (caches, retry backoff, intents) keeps `Date()`.
nonisolated enum AppClock {
    /// Seconds added to the device clock; 0 outside the live showcase. Written
    /// once at launch, before any screen reads it.
    nonisolated(unsafe) private(set) static var offset: TimeInterval = 0

    static func now() -> Date { Date().addingTimeInterval(offset) }

    /// A `TimelineView` context's date (device clock) on the app's clock.
    static func shifted(_ date: Date) -> Date { date.addingTimeInterval(offset) }

    #if DEBUG
    /// Make `now()` read `date` at this instant, ticking on from there.
    static func pin(to date: Date) { offset = date.timeIntervalSinceNow }
    #endif
}
