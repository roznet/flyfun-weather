#if DEBUG
import Foundation

/// One real briefing for App Store screenshots (`FLYFUN_MOCK_SHOWCASE=<path>`,
/// and `FLYFUN_MOCK_SHOWCASE_LIVE=<path>` for the in-flight one).
///
/// The files are `app/fixtures/showcase/showcase.json` and `showcase-live.json`,
/// written by `scripts/export_showcase_fixture_ios.py` from prod flights: ECMWF
/// only, no charts / GRAMET, fictional aircraft. The UI test passes their
/// absolute paths — a simulator app reads host paths — so the fixtures never
/// ship in the app bundle.
///
/// Every `YYYY-MM-DD` in a file is shifted by whole days whenever the
/// screenshots are taken, and times of day — the departure, the low-sun
/// advisory — stay as briefed:
/// - the briefing (no live layer) departs **tomorrow** (UTC): it lists under
///   Future and nothing reads as days old;
/// - the live showcase carries one recorded tick (`live.tick_at`) and the cell
///   frame its ribbon was built from. It flies **today**, and loading it pins
///   `AppClock` to `liveClockAfterTick` past the tick, so the Observed tab and
///   the map's cells read as they did in flight ("13 min ago", not stale).
struct FixtureShowcase {
    let flight: FlightResponse
    let pack: PackMetaResponse
    let advisories: AdvisoriesResponse
    let advisoryDetails: [String: AdvisoryDetailResponse]
    let digest: DigestResponse
    let snapshot: SnapshotResponse
    let routeAnalyses: RouteAnalysesResponse
    let elevation: ElevationResponse
    /// Keyed by route point index; ECMWF at the named waypoints only.
    let soundingProfiles: [Int: SoundingProfileResponse]

    /// The recorded tick (live showcase), else a null layer: what the server
    /// returns before any live data.
    let liveLayer: LiveLayerResponse
    /// The map's cell overlay at the tick (live showcase only).
    let cellFrames: CellFramesResponse?
    let cellDisplay: CellDisplay?
    /// The instant the app's clock is pinned to (live showcase only).
    let clock: Date?

    /// How long after its tick the live showcase is seen; the exporter computes
    /// the cell listing's ages for the same instant (`LIVE_CLOCK_AFTER_TICK`).
    static let liveClockAfterTick: TimeInterval = 3 * 60

    /// The file's shape. Its dictionaries' keys are ignored: `convertFromSnakeCase`
    /// rewrites dictionary keys too (`vfr_feasibility` comes back
    /// `vfrFeasibility`), so they are re-keyed from each value's own id.
    private struct File: Decodable {
        let flight: FlightResponse
        let pack: PackMetaResponse
        let advisories: AdvisoriesResponse
        let advisoryDetails: [String: AdvisoryDetailResponse]
        let digest: DigestResponse
        let snapshot: SnapshotResponse
        let routeAnalyses: RouteAnalysesResponse
        let elevation: ElevationResponse
        let soundingProfiles: [String: SoundingProfileResponse]
        let live: LiveLayerResponse?
        let cells: Cells?
    }

    private struct Cells: Decodable {
        let frames: CellFramesResponse
        let display: CellDisplay
    }

    /// The tick's own timestamp, read before decoding (the layer DTO has none).
    private struct Tick: Decodable {
        struct Live: Decodable { let tickAt: String }
        let live: Live?
    }

    enum LoadError: Error { case noTargetDate, badTick }

    /// Load and date-shift a showcase. Pinning the clock is the caller's
    /// (`FixtureBriefingRepository`), so loading stays pure for the tests.
    static func load(path: String, now: Date = Date()) throws -> FixtureShowcase {
        let text = try String(contentsOfFile: path, encoding: .utf8)
        // Only the live showcase has a tick; it flies today, the briefing tomorrow.
        let isLive = text.contains(#""tick_at""#)
        guard let shifted = shiftDates(in: text, toDepartInDays: isLive ? 0 : 1, from: now) else {
            throw LoadError.noTargetDate
        }
        let data = Data(shifted.utf8)
        let file = try JSONDecoder.weatherBrief.decode(File.self, from: data)
        var clock: Date?
        if isLive {
            guard let at = try JSONDecoder.weatherBrief.decode(Tick.self, from: data).live?.tickAt,
                  let tick = Date.parseISO8601(at) else { throw LoadError.badTick }
            clock = tick.addingTimeInterval(liveClockAfterTick)
        }
        let live = try file.live ?? JSONDecoder.weatherBrief.decode(LiveLayerResponse.self, from: Data("""
            {"flight_id": "\(file.flight.id)", "pack_timestamp": "\(file.pack.fetchTimestamp)", "live_updated_at": null,
             "route_observations": null, "route_sigmets": null, "observed_conditions": null,
             "changes": null, "last_refresh_delta": null}
            """.utf8))
        return FixtureShowcase(
            flight: file.flight,
            pack: file.pack,
            advisories: file.advisories,
            advisoryDetails: Dictionary(file.advisoryDetails.values.map { ($0.advisoryId, $0) },
                                        uniquingKeysWith: { a, _ in a }),
            digest: file.digest,
            snapshot: file.snapshot,
            routeAnalyses: file.routeAnalyses,
            elevation: file.elevation,
            soundingProfiles: Dictionary(file.soundingProfiles.values.map { ($0.pointIndex, $0) },
                                         uniquingKeysWith: { a, _ in a }),
            liveLayer: live,
            cellFrames: file.cells?.frames,
            cellDisplay: file.cells?.display,
            clock: clock
        )
    }

    private static let datePattern = try! NSRegularExpression(pattern: #"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)"#)

    private static var utc: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        return calendar
    }

    /// Shift every date by the whole days between the flight's `target_date`
    /// and tomorrow — every `YYYY-MM-DD` in the text, free text and ids
    /// included (the flight id carries its date), which is what keeps them
    /// consistent. Nil when the text has no `target_date` to anchor on.
    static func shiftDates(in text: String, toDepartTomorrowFrom now: Date) -> String? {
        shiftDates(in: text, toDepartInDays: 1, from: now)
    }

    /// As above, onto the UTC day `days` after `now`'s (0 = today).
    static func shiftDates(in text: String, toDepartInDays days: Int, from now: Date) -> String? {
        let calendar = utc
        let ns = text as NSString
        guard let target = ns.range(of: #""target_date":\s*"\d{4}-\d{2}-\d{2}""#, options: .regularExpression)
                .nonEmpty.flatMap({ date(in: ns.substring(with: $0), calendar: calendar) })
        else { return nil }
        guard let departure = calendar.date(byAdding: .day, value: days, to: calendar.startOfDay(for: now)),
              let days = calendar.dateComponents([.day], from: target, to: departure).day,
              days != 0
        else { return text }

        let result = NSMutableString(string: text)
        for match in datePattern.matches(in: text, range: NSRange(location: 0, length: ns.length)).reversed() {
            guard let original = date(in: ns.substring(with: match.range), calendar: calendar),
                  let moved = calendar.date(byAdding: .day, value: days, to: original) else { continue }
            let c = calendar.dateComponents([.year, .month, .day], from: moved)
            result.replaceCharacters(in: match.range,
                                     with: String(format: "%04d-%02d-%02d", c.year!, c.month!, c.day!))
        }
        return result as String
    }

    private static func date(in text: String, calendar: Calendar) -> Date? {
        let ns = text as NSString
        guard let m = datePattern.firstMatch(in: text, range: NSRange(location: 0, length: ns.length)),
              let y = Int(ns.substring(with: m.range(at: 1))),
              let mo = Int(ns.substring(with: m.range(at: 2))),
              let d = Int(ns.substring(with: m.range(at: 3))) else { return nil }
        return calendar.date(from: DateComponents(year: y, month: mo, day: d))
    }
}

private extension NSRange {
    var nonEmpty: NSRange? { location == NSNotFound ? nil : self }
}
#endif
