import Foundation

// Legend, run details and airport dots of the 3D Synoptic view (#1088): the web's `legend.ts`
// and `airports.ts` as plain text, one legend line per mark stating the rule that drew it.
// Mirrors the Android `A3DLegend.kt`; change both together.

nonisolated struct A3DLegendItem: Sendable, Identifiable {
    let swatches: [Int]
    let title: String
    let text: String

    var id: String { title }
}

nonisolated enum A3DLegend {
    /// The seasonal visitor's line (#1111), shown only on the steps it flies on.
    static func seasonalItem() -> A3DLegendItem {
        A3DLegendItem(
            swatches: [], title: "🎅 Seasonal visitor",
            text: "24 and 25 December only, not weather: he flies a random path above all the weather drawn "
                + "and turns back at the edge of the data. The 🎅 switch in Layers hides him."
        )
    }

    private static let utc: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: "UTC")!
        return c
    }()
    private static let days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    private static let months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

    /// "Sat 12 Dec 12Z" in UTC.
    static func fmtUtc(_ iso: String) -> String {
        guard let ms = A3DTime.ms(iso) else { return iso }
        let d = utc.dateComponents([.weekday, .day, .month, .hour], from: Date(timeIntervalSince1970: Double(ms) / 1000))
        return "\(days[d.weekday! - 1]) \(d.day!) \(months[d.month! - 1]) \(String(format: "%02d", d.hour!))Z"
    }

    private static func grouped(_ n: Int) -> String {
        let f = NumberFormatter()
        f.numberStyle = .decimal
        f.locale = Locale(identifier: "en_GB")
        return f.string(from: NSNumber(value: n)) ?? String(n)
    }

    /// Notes that change what the scene means (web `stampHtml`): empty = no box.
    static func notes(_ h: A3DHeader, airportSlot: String?) -> [String] {
        var out: [String] = []
        if let airportSlot { out.append("Airports from the nearest forecast hour, \(fmtUtc(airportSlot)).") }
        if h.fronts?.status != "ok" { out.append("Fronts unavailable for this run.") }
        if h.provenance["wide_msl"] as? String == "ecpds-europe+nordic" {
            out.append("Wide pressure frame unavailable: isobars stop at the Europe and Nordic grids.")
        }
        return out
    }

    /// The "Run details" lines (web `runDetailsHtml`).
    static func runDetails(
        _ h: A3DHeader, settings: A3DSettings, puffs: Int, airportCount: Int,
        airportNote: String?, airportSlot: String?, fps: Int?
    ) -> [String] {
        let nFronts = h.fronts?.levels.values.reduce(0) { $0 + $1.count } ?? 0
        let model = h.model == "icon" ? "ICON-EU" : "ECMWF"
        let ap: String
        if airportNote == "loading" {
            ap = "Airports loading…"
        } else if let airportNote {
            ap = "Airports: none, \(airportNote)."
        } else {
            ap = "\(airportCount) airports" + (airportSlot.map { " at \(fmtUtc($0)), the nearest forecast-map hour" } ?? "")
        }
        var rows = [
            "\(model) run \(fmtUtc(h.initTime)) · valid \(fmtUtc(h.valid)) (+\(h.step) h)",
            "Vertical ×\(settings.vex)",
            "\(grouped(puffs)) cloud cells ≥ \(settings.cloudMin) %",
            "\(h.towers.count) convective columns",
            h.fronts?.status == "ok" ? "\(nFronts) front lines (\(h.fronts!.gate) gate)" : "Fronts unavailable for this run",
            A3DSettings.windLabel(settings.wind),
            ap,
        ]
        if h.step == 0 { rows.append("No precipitation rate at +0 h.") }
        if let fps, fps > 0 { rows.append("\(fps) fps") }
        return rows
    }

    /// One line per mark, stating its rule (web `legendHtml`).
    /// `model` names the model when no step is drawn (a switch to a model with no step there).
    static func items(_ h: A3DHeader?, _ s: A3DSettings, model: String? = nil) -> [A3DLegendItem] {
        let minTop = A3DDecoder.number(h?.rules["column_min_top_ft"]) ?? 18000
        let gate = h?.fronts?.gate ?? "default"
        let icon = (h?.model ?? model) == "icon"
        let m = icon ? "ICON-EU" : "ECMWF"
        // ICON carries the proxy since #1100 (model-level cloud water); a step built without it
        // says so (`rules.icing_proxy: false`), as does nothing drawn for ICON.
        let noProxy = icon && (h == nil || (h?.rules["icing_proxy"] as? Bool) == false)
        let icing = noProxy
            ? "Not available for ICON-EU at this step: it was built without ICON's cloud water, so cloud phase comes "
                + "from temperature alone (liquid above 0 °C, ice below −20 °C, mixed between), which would mark "
                + "nearly all mid-level cloud, and no cell is tinted. Switch to ECMWF for the proxy; the graded icing "
                + "card on the route stays the authority."
            : "Cloud cell between 0 and −20 °C holding liquid water (liquid or mixed phase)"
                + (icon ? ", from ICON-EU model-level cloud water" : "")
                + ". A proxy only: the graded icing card on the route stays the authority."
        let nCloud = (h?.levels.count ?? 10) + (h?.cloudLevels.count ?? 0)
        let shade = h?.rules["shade"] != nil
            ? " Grey: darker the more cloud water and ice lies above the puff, between it and the sun, so deep fronts "
                + "and showers show grey cores and bases while their tops and thin layers stay white"
                + (icon ? " (ICON-EU counts cloud up to about 300 hPa only)." : ".")
            : " Grey by height (darker low, lit high)."
        return [
            A3DLegendItem(
                swatches: [0x34505f, 0x5f6b52, 0x7d7356], title: "Ground",
                text: "ECMWF 0.25° Europe grid (35–59.5°N, 17.5°W–39.5°E) sampled from \(m), raised by the model's own ground "
                    + "(z at surface pressure); sea slate blue, land sage turning tan then grey with the model's height. "
                    + "The darker frame around it carries pressure only (35–72°N, 45°W–40°E). Land, coastlines and "
                    + "borders: Natural Earth 50 m."
            ),
            A3DLegendItem(
                swatches: [0x2d8a4e, 0x2563eb, 0xc0392b, 0x8e24aa], title: "Airports",
                text: "Our monitored airports, ECMWF flight category (VFR / MVFR / IFR / LIFR) from the forecast map at this "
                    + "valid time, or at the map's nearest sample hour (within 6 h) when it has none at this time, as the "
                    + "note over the scene then says. Tap a dot for ceiling and visibility."
            ),
            A3DLegendItem(
                swatches: [], title: "Isobars and H / L",
                text: "Light lines: \(m) msl every 4 hPa. H / L: extremum of smoothed msl closed by a 250 km ring (≥ 1 hPa) or a "
                    + "450 km ring (≥ 2 hPa); on the frame edge it says \"centre outside\"."
            ),
            A3DLegendItem(
                swatches: [0x4d8bff, 0xe0262e, 0x9b4dca], title: "Fronts",
                text: "Hewson \(gate) gate on \(m) at 925 (thick, with symbols), 850 and 700 hPa (thin), each at its level's "
                    + "height, the same lines as the 2D Synoptic overlay. Band (translucent, lighter top edge): joined where "
                    + "the next level's line of the same type lies within 300 km, so the front's slope shows; gaps left "
                    + "open. Symbols only where the matched upper line gives the cold side. Fronts are drawn over cloud; "
                    + "terrain and CBs still hide them."
            ),
            A3DLegendItem(
                swatches: [], title: "Cloud puff",
                text: "\(m) cloud fraction cc ≥ \(s.cloudMin) % in a 0.25° cell at one of \(nCloud) pressure levels (1000–200 hPa), at "
                    + "the level's height; a cell whose level lies under the model's ground is drawn just above the ground, "
                    + "one puff per column. Size and opacity by aviation cover: FEW (< 38 %) faint, SCT (38–62 %) small "
                    + "separate puffs, BKN (63–87 %) large puffs merging with gaps, OVC (≥ 88 %) fusing into a near-solid "
                    + "deck. Over \(grouped(A3DStyle.maxPuffs)) puffs, neighbouring cells of a level merge into fewer, larger "
                    + "puffs (cloud above FL100 first); none are dropped." + shade + " \"Show cells\" draws the raw boxes instead."
            ),
            A3DLegendItem(
                swatches: [0x959ba1, 0x6f767d, 0x474e56], title: "Convection column (CB)",
                text: "A stylised cumulonimbus, solid grey (dark base, lit top) from cloud base to top with the anvil spread "
                    + "downwind at 300 hPa and its shadow on the ground. Lighter for a weak column (most-unstable CAPE "
                    + "under 300 J/kg and no lightning: cold-air winter showers), darker for moderate (300–999 J/kg, or any "
                    + "ECMWF lightning), darkest for strong (≥ 1000 J/kg), on the briefing's CAPE ladder"
                    + (icon ? " (ICON-EU columns carry no CAPE or lightning: one neutral grey)" : "")
                    + ". Flickering inside: ECMWF's lightning forecast (flash density) is above zero in the column's area; "
                    + "more frequent flashes for a higher density. The label gives the top. Drawn for cells where "
                    + "convective rain exceeds the briefing's firing rate (0.1 mm/h), grouped; drawn only when the highest "
                    + "top (hcct) reaches FL\(Int((minTop / 100).rounded())); base cbh, anvil downwind at 300 hPa. Means "
                    + "\"deep convection signalled\", not a storm cell."
            ),
            A3DLegendItem(
                swatches: [], title: "Wind",
                text: "Particles moved by \(m) u/v at the chosen pressure level, drawn at its height. The flight level shown is "
                    + "that level's pressure altitude (1013.25 hPa datum), the same every day; its true altitude varies "
                    + "with the weather. Speed scaled for display."
            ),
            A3DLegendItem(
                swatches: [A3DStyle.freezingHex, A3DStyle.m10Hex], title: "0 °C and −10 °C levels",
                text: "deg0l and degm10l, both in metres above the sea, on the model's ground."
            ),
            A3DLegendItem(swatches: [0x8cc7f8], title: "Icing proxy", text: icing),
            A3DLegendItem(
                swatches: [0x4f8fe6, 0xffffff, 0xb6d6f2, 0xff3b8a, 0xc58cff], title: "Precip",
                text: "Streaks where the rate over the last step reaches 0.5 mm/h, from the lowest cloud level to the "
                    + "ground; colour by ptype: rain (blue), snow (white), wet snow / mix (pale blue), freezing (pink), "
                    + "ice pellets (violet)."
            ),
            A3DLegendItem(
                swatches: [], title: "Pressure dip (exaggerated)",
                text: "The ground sinks below 1013 hPa and rises above it, so lows sit in hollows (at ×60, 1 hPa ≈ 230 m of "
                    + "drawn height). Never a height; everything else is drawn on the dipped ground. The ground is shaded "
                    + "by slope (light from the north-west), so hollows and mountains read as relief."
            ),
        ]
    }

    // MARK: Airports (web airports.ts)

    static let airportModel = "ecmwf"
    /// Most hours between a valid time and the map hour drawn for it.
    static let maxSlotGapH = 6

    enum MapSlot: Equatable, Sendable {
        case slot(day: Int, hour: Int, slotMs: Int64)
        case none(String)
    }

    /// One row of the forecast map's day grid, as the slot choice needs it.
    struct DayEntry: Sendable {
        let day: Int
        let available: Bool
        let hours: [Int]
        let models: [String]
    }

    /// The forecast-map (day, hour) nearest to a valid time among the hours the map offers with
    /// ECMWF, or why there is none within `maxSlotGapH`. On a tie the earlier hour wins.
    static func nearestMapSlot(validMs: Int64, nowMs: Int64, days: [DayEntry]?) -> MapSlot {
        let dayMs: Int64 = 86_400_000, hourMs: Int64 = 3_600_000
        let today = (nowMs / dayMs) * dayMs
        var best: (day: Int, hour: Int, slotMs: Int64)?
        var bestGap = Int64.max
        for d in days ?? [] {
            if !d.available || d.day < 0 || !d.models.contains(airportModel) { continue }
            for hour in d.hours {
                let slotMs = today + Int64(d.day) * dayMs + Int64(hour) * hourMs
                let gap = abs(slotMs - validMs)
                if best == nil || gap < bestGap || (gap == bestGap && slotMs < best!.slotMs) {
                    best = (d.day, hour, slotMs)
                    bestGap = gap
                }
            }
        }
        guard let best else { return .none("the forecast map has no ECMWF data") }
        if bestGap > Int64(maxSlotGapH) * hourMs { return .none("the forecast map has no ECMWF hour within \(maxSlotGapH) h") }
        return .slot(day: best.day, hour: best.hour, slotMs: best.slotMs)
    }

    /// One airport as the dots need it (ECMWF values of a forecast-map row).
    struct MapAirport: Sendable {
        let icao: String
        let lat, lon: Double
        let flightCategory: String?
        let ceilingFt, visibilityM, cloudCoverPct, temperatureC, windSpeedKt: Double?
    }

    /// ECMWF dots from forecast-map rows; rows whose ECMWF values are all nil are left out.
    static func airportDots(_ rows: [MapAirport]) -> [A3DAirportDot] {
        rows.compactMap { m in
            guard let cat = m.flightCategory else { return nil }
            let hasData = m.ceilingFt != nil || m.visibilityM != nil || m.cloudCoverPct != nil
                || m.temperatureC != nil || m.windSpeedKt != nil
            return hasData ? A3DAirportDot(icao: m.icao, lat: m.lat, lon: m.lon, category: cat, ceilingFt: m.ceilingFt, visibilityM: m.visibilityM) : nil
        }
    }

    /// The answer is for exactly this map hour (the endpoint snaps hours).
    static func responseMatches(forecastTime: String?, slotMs: Int64) -> Bool { A3DTime.ms(forecastTime) == slotMs }

    /// "EGLL · MVFR · ceiling 1,100 ft · vis 6 km (ECMWF)", with the borrowed map hour: "(ECMWF 18Z)".
    static func airportTip(_ a: A3DAirportDot, borrowedHour: Int? = nil) -> String {
        let ceil = a.ceilingFt.map { "\(grouped(Int($0.rounded()))) ft" } ?? "none"
        let vis = a.visibilityM.map { $0 < 5000 ? String(format: "%.1f km", $0 / 1000) : "\(Int(($0 / 1000).rounded())) km" } ?? "n/a"
        let hour = borrowedHour.map { String(format: " %02dZ", $0) } ?? ""
        return "\(a.icao) · \(a.category) · ceiling \(ceil) · vis \(vis) (ECMWF\(hour))"
    }
}
