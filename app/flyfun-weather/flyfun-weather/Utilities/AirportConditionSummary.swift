import Foundation

/// One displayable line of a departure/arrival condition card: either a single
/// model's condition or the per-airport summary (`model == nil`).
///
/// Separate from `AirportModelCondition` because a majority summary is a
/// *median*, which can be fractional (e.g. ceiling 4500.5 ft) — the DTO's
/// `ceilingFt: Int` can't hold it.
nonisolated struct AirportConditionLine: Sendable {
    let model: String?
    let flightCategory: String
    let ceilingFt: Double?
    let visibilityM: Double?
    let visibilitySm: Double?
    let windSpeedKt: Double?
    let windDirectionDeg: Double?
    let windGustKt: Double?
    let bestRunway: RunwayWind?

    init(model: String?, flightCategory: String, ceilingFt: Double?, visibilityM: Double?,
         visibilitySm: Double?, windSpeedKt: Double?, windDirectionDeg: Double?,
         windGustKt: Double?, bestRunway: RunwayWind?) {
        self.model = model
        self.flightCategory = flightCategory
        self.ceilingFt = ceilingFt
        self.visibilityM = visibilityM
        self.visibilitySm = visibilitySm
        self.windSpeedKt = windSpeedKt
        self.windDirectionDeg = windDirectionDeg
        self.windGustKt = windGustKt
        self.bestRunway = bestRunway
    }

    init(_ c: AirportModelCondition) {
        self.init(model: c.model, flightCategory: c.flightCategory,
                  ceilingFt: c.ceilingFt.map(Double.init), visibilityM: c.visibilityM,
                  visibilitySm: c.visibilitySm, windSpeedKt: c.windSpeedKt,
                  windDirectionDeg: c.windDirectionDeg, windGustKt: c.windGustKt,
                  bestRunway: c.bestRunway)
    }
}

/// Port of the web's airport-card summary and formatting (#1068):
/// `computeSummaryCondition` (web/ts/helpers/airport-summary.ts) and the
/// `renderSummaryRow` / `formatRunwayComponents` text (managers/advisories-ui.ts).
/// Pinned to `tests/fixtures/consensus_vectors.json` like the web and server, and
/// mirrored on Android by `AirportConditionRules`.
nonisolated enum AirportConditionSummary {

    /// Flight-category severity (web `CAT_ORDER`). Unknown categories rank below VFR.
    static func severity(_ category: String) -> Int {
        switch category.uppercased() {
        case "VFR": 0
        case "MVFR": 1
        case "IFR": 2
        case "LIFR": 3
        default: -1
        }
    }

    /// Collapse the per-model conditions into one summary under the briefing's
    /// aggregation mode (`AdvisoriesResponse.aggregation`).
    ///
    /// - **worst**: worst category across ALL models; lowest ceiling/vis; wind
    ///   (with its dir/gust/runway, so the vector stays coherent) from the
    ///   strongest-wind model.
    /// - **majority** (anything other than "worst", matching the web's default):
    ///   modal category, ties → worse; then the median ceiling/vis/wind speed
    ///   within that pool, rounded to 0.1, with dir/gust/runway from the pool
    ///   model whose wind speed is nearest that median.
    static func summarize(_ conditions: [AirportModelCondition], aggregation: String) -> AirportConditionLine? {
        guard let first = conditions.first else { return nil }
        let majority = aggregation.lowercased() != "worst"

        var winning = first.flightCategory
        let pool: [AirportModelCondition]
        if majority {
            // Insertion-ordered counts, as the web's Map iteration.
            var order: [String] = []
            var counts: [String: Int] = [:]
            for c in conditions {
                if counts[c.flightCategory] == nil { order.append(c.flightCategory) }
                counts[c.flightCategory, default: 0] += 1
            }
            var bestCount = 0
            var bestSeverity = -1
            for cat in order {
                let count = counts[cat] ?? 0
                let sev = severity(cat)
                if count > bestCount || (count == bestCount && sev > bestSeverity) {
                    bestCount = count
                    bestSeverity = sev
                    winning = cat
                }
            }
            pool = conditions.filter { $0.flightCategory == winning }
        } else {
            for c in conditions where severity(c.flightCategory) > severity(winning) {
                winning = c.flightCategory
            }
            pool = conditions
        }

        var ceiling: Double?
        var visM: Double?
        var visSm: Double?
        var speed: Double?
        var dir: Double?
        var gust: Double?
        var runway: RunwayWind?

        if majority {
            let round1 = { (v: Double) in (v * 10).rounded() / 10 }
            ceiling = median(pool.compactMap { $0.ceilingFt.map(Double.init) }).map(round1)
            visSm = median(pool.compactMap(\.visibilitySm)).map(round1)
            visM = median(pool.compactMap(\.visibilityM)).map(round1)
            let windModels = pool.filter { $0.windSpeedKt != nil }
            if let med = median(windModels.compactMap(\.windSpeedKt)) {
                speed = round1(med)
                // Strict `<` keeps the earliest model on a tie, as the web's reduce.
                var rep = windModels[0]
                for c in windModels.dropFirst()
                where abs(c.windSpeedKt! - med) < abs(rep.windSpeedKt! - med) {
                    rep = c
                }
                dir = rep.windDirectionDeg
                gust = rep.windGustKt
                runway = rep.bestRunway
            }
        } else {
            for c in pool {
                if let v = c.ceilingFt.map(Double.init) { ceiling = min(ceiling ?? v, v) }
                if let v = c.visibilitySm { visSm = min(visSm ?? v, v) }
                if let v = c.visibilityM { visM = min(visM ?? v, v) }
                if let v = c.windSpeedKt, speed == nil || v > speed! {
                    speed = v
                    dir = c.windDirectionDeg
                    gust = c.windGustKt
                    runway = c.bestRunway
                }
            }
        }

        return AirportConditionLine(model: nil, flightCategory: winning, ceilingFt: ceiling,
                                    visibilityM: visM, visibilitySm: visSm, windSpeedKt: speed,
                                    windDirectionDeg: dir, windGustKt: gust, bestRunway: runway)
    }

    static func median(_ values: [Double]) -> Double? {
        guard !values.isEmpty else { return nil }
        let s = values.sorted()
        let mid = s.count / 2
        return s.count % 2 == 1 ? s[mid] : (s[mid - 1] + s[mid]) / 2
    }

    // MARK: - Text

    /// "ceil 4500ft", or "CLR" when the model has no ceiling (web `renderSummaryRow`).
    static func ceilingText(_ ft: Double?) -> String {
        guard let ft else { return "CLR" }
        return "ceil \(Int(ft.rounded()))ft"
    }

    /// "vis >10 km" etc. Prefers metres; falls back to statute miles for old packs.
    /// Metric only: UnitsRegion isn't plumbed into iOS yet (project_unit_system).
    static func visibilityText(_ line: AirportConditionLine) -> String? {
        if let m = line.visibilityM { return "vis \(visibilityMetres(m))" }
        // Fixed format, not locale-aware `.formatted()` ("6,2" in French): matches Android.
        if let sm = line.visibilitySm { return "vis \(sm == sm.rounded() ? String(Int(sm)) : String(sm)) SM" }
        return nil
    }

    /// Web `formatVisibility` (EU region).
    static func visibilityMetres(_ m: Double) -> String {
        if m >= 9999 { return ">10 km" }  // 9999 m: the METAR code for "10 km or more"
        if m >= 5000 { return "\(Int((m / 1000).rounded())) km" }
        return "\(Int(m.rounded())) m"
    }

    /// "ceil 4500ft · vis >10 km" — the cloud/visibility half of the web's line.
    static func ceilingVisibilityText(_ line: AirportConditionLine) -> String {
        [ceilingText(line.ceilingFt), visibilityText(line)].compactMap { $0 }.joined(separator: " · ")
    }

    /// "RW25 ↓3 ←6" (web `formatRunwayComponents`): ↓ headwind / ↑ tailwind, then
    /// the crosswind with an arrow pointing the way the wind pushes the aircraft —
    /// ← for wind from the right, → for wind from the left.
    static func runwayComponents(_ rwy: RunwayWind, windDirectionDeg: Double) -> String {
        let hwArrow = rwy.headwindKt >= 0 ? "↓" : "↑"
        let hw = Int(abs(rwy.headwindKt).rounded())
        let rel = (windDirectionDeg - rwy.headingDeg) * .pi / 180
        let xwArrow = sin(rel) >= 0 ? "←" : "→"
        let xw = Int(abs(rwy.crosswindKt).rounded())
        return "RW\(rwy.runwayId) \(hwArrow)\(hw) \(xwArrow)\(xw)"
    }
}
