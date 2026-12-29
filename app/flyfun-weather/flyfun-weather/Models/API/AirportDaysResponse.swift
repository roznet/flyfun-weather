import Foundation

/// Response of `GET /api/maps/airport-days?icao=` (#1158): one airport over every
/// day of the forecast-map grid, every mode (worst, majority, each model) per
/// sample hour plus a per-day summary. The server computes all of it; the Days
/// view only lays it out.
///
/// Decoded with a **plain** `JSONDecoder`: `modes` is a dictionary keyed by mode
/// token (`worst`, `gfs`, ...), which `.convertFromSnakeCase` would leave alone,
/// but the CodingKeys below spell every snake_case field so the decoder choice
/// can't silently matter. Shared fixture: `app/fixtures/api/airport-days.json`.
nonisolated struct AirportDaysResponse: Decodable, Sendable, Equatable {
    let icao: String
    let lat: Double?
    let lon: Double?
    let generatedAt: String?
    /// The grid's sample hours, the shared header of every strip.
    let hours: [Int]
    let modes: [String]
    let modelInitTimes: [String: String]
    let days: [AirportDaysDay]
    let missingSlots: [String]?

    enum CodingKeys: String, CodingKey {
        case icao, lat, lon, hours, modes, days
        case generatedAt = "generated_at"
        case modelInitTimes = "model_init_times"
        case missingSlots = "missing_slots"
    }

    static func decode(from data: Data) throws -> AirportDaysResponse {
        try JSONDecoder().decode(AirportDaysResponse.self, from: data)
    }
}

nonisolated struct AirportDaysDay: Decodable, Sendable, Equatable, Identifiable {
    /// Relative day, 0 = today (the `fc.day` value).
    let day: Int
    /// ISO date `YYYY-MM-DD`.
    let date: String
    /// This day's sample hours (D+6 has only 06/12/18).
    let hours: [Int]
    let models: [String]
    let agreement: String?
    /// Hours at which the models disagree on the category.
    let splitHours: Int
    /// One entry per `hours` entry.
    let slots: [AirportDaysSlotMeta]
    /// Mode token → values. A model absent on this day has no entry.
    let modes: [String: AirportDaysModeBlock]

    var id: String { date }

    enum CodingKeys: String, CodingKey {
        case day, date, hours, models, agreement, slots, modes
        case splitHours = "split_hours"
    }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        day = try c.decode(Int.self, forKey: .day)
        date = try c.decode(String.self, forKey: .date)
        hours = try c.decode([Int].self, forKey: .hours)
        models = try c.decodeIfPresent([String].self, forKey: .models) ?? []
        agreement = try c.decodeIfPresent(String.self, forKey: .agreement)
        splitHours = try c.decodeIfPresent(Int.self, forKey: .splitHours) ?? 0
        slots = try c.decodeIfPresent([AirportDaysSlotMeta].self, forKey: .slots) ?? []
        modes = try c.decodeIfPresent([String: AirportDaysModeBlock].self, forKey: .modes) ?? [:]
    }
}

nonisolated struct AirportDaysSlotMeta: Decodable, Sendable, Equatable {
    let hour: Int
    let validTime: String?
    /// `day` / `twilight` / `night`.
    let phase: String?
    /// The hour is over (one hour of grace).
    let past: Bool
    let agreement: String?
    let stale: Bool

    enum CodingKeys: String, CodingKey {
        case hour, phase, past, agreement, stale
        case validTime = "valid_time"
    }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        hour = try c.decode(Int.self, forKey: .hour)
        validTime = try c.decodeIfPresent(String.self, forKey: .validTime)
        phase = try c.decodeIfPresent(String.self, forKey: .phase)
        past = try c.decodeIfPresent(Bool.self, forKey: .past) ?? false
        agreement = try c.decodeIfPresent(String.self, forKey: .agreement)
        stale = try c.decodeIfPresent(Bool.self, forKey: .stale) ?? false
    }

    var isDaylight: Bool { phase == nil || phase == "day" }
}

nonisolated struct AirportDaysModeBlock: Decodable, Sendable, Equatable {
    /// One entry per day hour; nil where this mode has no value at that hour.
    let slots: [AirportDaysSlotValues?]
    let summary: AirportDaysSummary?
}

nonisolated struct AirportDaysSlotValues: Decodable, Sendable, Equatable {
    let flightCategory: String?
    let ceilingFt: Double?
    let visibilityM: Double?
    let windDirDeg: Double?
    let windSpeedKt: Double?
    let windGustKt: Double?
    let crosswindKt: Double?
    let convectiveRisk: String?
    let altRequired: Bool?

    enum CodingKeys: String, CodingKey {
        case flightCategory = "flight_category"
        case ceilingFt = "ceiling_ft"
        case visibilityM = "visibility_m"
        case windDirDeg = "wind_dir_deg"
        case windSpeedKt = "wind_speed_kt"
        case windGustKt = "wind_gust_kt"
        case crosswindKt = "crosswind_kt"
        case convectiveRisk = "convective_risk"
        case altRequired = "alt_required"
    }
}

nonisolated struct AirportDaysSummary: Decodable, Sendable, Equatable {
    struct Wind: Decodable, Sendable, Equatable {
        let dirDeg: Double?
        let speedKt: Double
        let hour: Int
        let gustKt: Double?
        enum CodingKeys: String, CodingKey {
            case hour
            case dirDeg = "dir_deg"
            case speedKt = "speed_kt"
            case gustKt = "gust_kt"
        }
    }

    struct Convective: Decodable, Sendable, Equatable {
        let risk: String
        let hour: Int
    }

    let lowestCeilingFt: Double?
    let lowestCeilingHour: Int?
    let lowestVisibilityM: Double?
    let maxWind: Wind?
    let maxCrosswindKt: Double?
    let convective: Convective?
    let altRequired: Bool?
    let tempMinC: Double?
    let tempMaxC: Double?
    let lowestFreezingLevelFt: Double?
    let worstCategory: String?

    enum CodingKeys: String, CodingKey {
        case convective
        case lowestCeilingFt = "lowest_ceiling_ft"
        case lowestCeilingHour = "lowest_ceiling_hour"
        case lowestVisibilityM = "lowest_visibility_m"
        case maxWind = "max_wind"
        case maxCrosswindKt = "max_crosswind_kt"
        case altRequired = "alt_required"
        case tempMinC = "temp_min_c"
        case tempMaxC = "temp_max_c"
        case lowestFreezingLevelFt = "lowest_freezing_level_ft"
        case worstCategory = "worst_category"
    }
}

// MARK: - Layout rules (port of web airport-days-view.ts)

/// The Days view's wording and layout rules, shared by the view and its tests.
/// A port of the pure helpers of `web/ts/visualization/airport-days-view.ts`;
/// it formats what the server sent and computes no weather.
nonisolated enum AirportDaysFormat {
    static let modes = ["worst", "majority", "gfs", "icon", "ecmwf"]
    static let modelRows = ["gfs", "icon", "ecmwf"]

    static func modeLabel(_ mode: String) -> String {
        switch mode {
        case "worst": return "Worst"
        case "majority": return "Majority"
        default: return mode.uppercased()
        }
    }

    static func hh(_ h: Int) -> String { String(format: "%02d", h) }

    /// "Thu 31" from an ISO date (UTC).
    static func dayLabel(_ date: String) -> String {
        guard let d = isoDay.date(from: date) else { return date }
        return dayFormatter.string(from: d)
    }

    /// Ceiling as the card writes it: a number, "none" when there is no ceiling.
    static func ceilingText(_ ft: Double?) -> String {
        guard let ft else { return "none" }
        return ft >= 10000 ? "CAVOK" : "\(Int(ft.rounded()))"
    }

    /// Ceiling with its unit: "450 ft", or "CAVOK" alone (it is not a height).
    static func ceilingWithUnit(_ ft: Double) -> String {
        ft >= 10000 ? ceilingText(ft) : "\(ceilingText(ft)) ft"
    }

    /// The folded row's numbers: "450 ft 15Z · 22G36 kt".
    static func summaryText(_ s: AirportDaysSummary?) -> String {
        guard let s else { return "" }
        let ceil: String
        if let ft = s.lowestCeilingFt {
            ceil = "\(ceilingWithUnit(ft)) \(hh(s.lowestCeilingHour ?? 0))Z"
        } else {
            ceil = "no ceiling"
        }
        guard let w = s.maxWind, let wind = WindFormat.component(w.speedKt, gust: w.gustKt) else { return ceil }
        return "\(ceil) · \(wind) kt"
    }

    /// The mode the view shows: the asked one if some day has it, else Majority.
    static func resolveMode(_ data: AirportDaysResponse, wanted: String) -> String {
        data.days.contains { $0.modes[wanted] != nil } ? wanted : "majority"
    }

    /// The opening mode: the map's model when the map shows one model, else
    /// Majority (agreed default, even when the map is on Worst).
    static func defaultMode(mapMode: ForecastModelMode) -> String {
        if case .model(let m) = mapMode { return m }
        return "majority"
    }

    struct StripCell: Equatable, Sendable {
        /// Index into the day's `hours` / `slots`.
        let index: Int
        let hour: Int
        let category: String?
    }

    /// One day's strip under the shared hour header: one entry per grid hour,
    /// nil where the day has no sample (D+6 at 09 and 15Z), so hours line up.
    static func stripCells(_ day: AirportDaysDay, gridHours: [Int], mode: String) -> [StripCell?] {
        let values = day.modes[mode]?.slots ?? []
        return gridHours.map { h in
            guard let i = day.hours.firstIndex(of: h) else { return nil }
            let cat = i < values.count ? values[i]?.flightCategory : nil
            return StripCell(index: i, hour: h, category: cat)
        }
    }

    /// The line under an opened day's model strips.
    static func dayNote(_ day: AirportDaysDay, mode: String) -> String {
        let s = day.modes[mode]?.summary
        var parts: [String] = []
        if day.splitHours > 0 { parts.append("models differ at \(day.splitHours) of \(day.hours.count) hours") }
        if let lo = s?.tempMinC, let hi = s?.tempMaxC { parts.append("temp \(Int(lo))° to \(Int(hi))°") }
        if let fl = s?.lowestFreezingLevelFt { parts.append("lowest freezing level \(Int(fl)) ft") }
        if let c = s?.convective { parts.append("convective \(c.risk) \(hh(c.hour))Z") }
        if s?.altRequired == true { parts.append("alternate required at some hours") }
        return parts.joined(separator: " · ")
    }

    /// Where a bar reaches full width (same scales as the web).
    static let barFullCeilingFt = 5000.0
    static let barFullVisibilityM = 10000.0
    static let barFullWindKt = 40.0
    static let barFullCrosswindKt = 25.0

    /// Bar fill fraction 0.04…1 (a missing ceiling is a full bar: no ceiling).
    static func barFraction(_ value: Double?, full: Double, nilIsFull: Bool = false) -> Double {
        guard let value else { return nilIsFull ? 1 : 0.04 }
        return min(1, max(0.04, value / full))
    }

    private static let isoDay: DateFormatter = {
        let f = DateFormatter(); f.timeZone = TimeZone(identifier: "UTC")
        f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "yyyy-MM-dd"; return f
    }()
    private static let dayFormatter: DateFormatter = {
        let f = DateFormatter(); f.timeZone = TimeZone(identifier: "UTC")
        f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "EEE d"; return f
    }()
}

// MARK: - Windy link (port of web buildWindyUrl)

nonisolated enum WindyLink {
    /// Windy names for our models; ECMWF and consensus modes open Windy's default.
    private static let modelMap = ["gfs": "gfs", "icon": "icon"]

    /// A Windy meteogram at the airport and slot. Same URL as the web panel's
    /// "Open in Windy" (`buildWindyUrl` in `web/ts/utils.ts`).
    static func meteogramURL(lat: Double, lon: Double, time: Date, model: String?, zoom: Int = 8) -> URL? {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = TimeZone(identifier: "UTC")!
        let c = cal.dateComponents([.year, .month, .day, .hour], from: time)
        let timePart = String(format: "%04d-%02d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0, c.hour ?? 0)
        let latStr = String(format: "%.3f", lat)
        let lonStr = String(format: "%.3f", lon)
        let windy = model.flatMap { modelMap[$0] }
        let pathModel = windy.map { "\($0)/" } ?? ""
        let queryModel = windy.map { "\($0)," } ?? ""
        return URL(string: "https://www.windy.com/\(latStr)/\(lonStr)/\(pathModel)meteogram?\(queryModel)\(timePart),\(latStr),\(lonStr),\(zoom),i:pressure,p:metars")
    }
}
