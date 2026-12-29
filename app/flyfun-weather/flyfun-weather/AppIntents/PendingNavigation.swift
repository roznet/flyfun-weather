import Foundation

/// A navigation target requested from outside the SwiftUI view tree — today only
/// App Intents (Siri / Shortcuts / Spotlight), reusing the same seam `onOpenURL`
/// already relies on. Foregrounding intents set one of these; the UI consumes it
/// on the next `.active` scene phase and routes.
nonisolated enum PendingNavigation: Equatable, Sendable {
    /// Show the flight list root (no selection).
    case flightList
    /// Open a specific flight's briefing by id.
    case briefing(flightId: String)
    /// Open a flight's briefing on its Observed tab (#754): the tap target of a
    /// flight-day push (`live_alert` / `live_clear` / `flight_day`). Explicit,
    /// so it applies even after the once-per-open flight-day default has run.
    case briefingObserved(flightId: String)
    /// Open the forecast map, optionally in a shared `fc.*` state (#420). A map
    /// link shared from desktop opens the phone on the same day/hour/metric/airport.
    case forecastMap(MapDeepLink)
    /// Open the historical map (#629), optionally in a shared `hist.*` state
    /// (`/maps.html?tab=historical&hist.date=…`).
    case historicalMap(HistoricalMapDeepLink)
    /// Open the map's Now mode (#1074), optionally in a shared `now.*` state
    /// (`/maps.html?tab=now&now.view=…&now.layers=…`).
    case nowMap(NowMapDeepLink)
    /// Open a shared flight by its share code (`/s/{code}`) as a preview with a
    /// Subscribe banner (#446). The flight isn't in `/api/flights` until the
    /// viewer subscribes, so the UI resolves the code via the by-share endpoint.
    case share(code: String)
    /// Open a trip's screen by id (#607). Reached from the coalesced trip push —
    /// which carries `trip_id` and deliberately no `flight_id`, because the chain
    /// rather than one leg is the unit of attention — and from a `/trip.html?id=`
    /// Universal Link.
    case trip(id: String)
    /// Open a shared trip by its share code (`/t/{code}`). The sibling of
    /// ``share(code:)``, and deliberately simpler: a trip needs no
    /// preview-before-subscribe screen, because the trip screen itself *is* the
    /// read-only view. The code resolves to a trip id, then this becomes an
    /// ordinary ``trip(id:)``.
    case tripShare(code: String)

    /// The target flight id, when this navigation names one.
    var flightId: String? {
        switch self {
        case .briefing(let id), .briefingObserved(let id): return id
        default: return nil
        }
    }

    /// The target trip id, when this navigation names one.
    var tripId: String? {
        if case .trip(let id) = self { return id }
        return nil
    }
}

/// Forecast-map deep-link state parsed from `/maps.html?fc.*`. All fields are
/// optional — an unqualified `/maps.html` opens the map at its cold-open default.
nonisolated struct MapDeepLink: Equatable, Sendable {
    var day: Int?
    var hour: Int?
    var model: String?
    var metric: String?
    var airport: String?
    /// The shared map position (`fc.view`, or the linked tab's own `*.view`).
    var view: MapViewport?
    /// Absolute UTC date `YYYY-MM-DD` (`fc.date`, #840). Wins over the relative
    /// `day` so a link opened later still shows the same calendar date.
    var date: String?
    /// A Synoptic link in 3D mode (`tab=synoptic&syn.mode=3d`, #1088): the map opens the 3D view.
    var synoptic3d: Atmos3DLink?
    /// The airport card's view (`fc.apView`, #1158): `days` opens the Days view;
    /// the web's other values (card, cross, skewt) open the hour card.
    var airportView: String?

    var isEmpty: Bool {
        day == nil && hour == nil && model == nil && metric == nil && airport == nil && view == nil
            && date == nil && synoptic3d == nil
    }
}

/// A web map viewport from a `*.view` key (#796): `lat,lon,zoom`, Leaflet zoom.
/// Validated like the web's `parseMapView` (lat/lon in range, zoom 1…18), so a
/// garbage value is nil and the map keeps its own opening view, as on the web.
nonisolated struct MapViewport: Equatable, Sendable {
    var lat: Double
    var lon: Double
    var zoom: Int

    init(lat: Double, lon: Double, zoom: Int) {
        self.lat = lat
        self.lon = lon
        self.zoom = zoom
    }

    init?(token: String) {
        let parts = token.split(separator: ",", omittingEmptySubsequences: false)
            .map { Double($0.trimmingCharacters(in: .whitespaces)) }
        guard parts.count == 3, let lat = parts[0], let lon = parts[1], let zoom = parts[2],
              lat.isFinite, lon.isFinite, zoom.isFinite,
              (-90...90).contains(lat), (-180...180).contains(lon) else { return nil }
        let z = Int(zoom.rounded())
        guard (1...18).contains(z) else { return nil }
        self.init(lat: lat, lon: lon, zoom: z)
    }

    /// The web's canonical form (`formatMapView`, -0.00 normalised to 0.00),
    /// also the pending-navigation encoding.
    var token: String {
        func fix(_ v: Double) -> Double { abs(v) < 0.005 ? 0 : v }
        return String(format: "%.2f,%.2f,%d", fix(lat), fix(lon), zoom)
    }
}

/// Historical-map deep-link state parsed from `/maps.html?tab=historical&hist.*`.
/// Tokens are the web's verbatim (`hist.date` = `YYYY-MM-DD`, `hist.time` =
/// `HH:MM`, both UTC); an empty date/time means the latest available slot.
nonisolated struct HistoricalMapDeepLink: Equatable, Sendable {
    var date: String?
    var time: String?
    var lead: Int?
    var source: String?
    var metric: String?
    var airport: String?
    /// The shared map position (`hist.view`).
    var view: MapViewport?

    var isEmpty: Bool {
        date == nil && time == nil && lead == nil && source == nil && metric == nil && airport == nil
            && view == nil
    }

    /// The linked instant; nil (→ latest) unless both date and time are given, as on the web.
    var instant: Date? {
        guard let date, let time else { return nil }
        return HistoricalTime.instant(date: date, time: time)
    }
}

/// Cold-launch-safe hand-off for a `PendingNavigation`.
///
/// A foregrounding intent may run *before* `AppState` exists (cold launch, the
/// app process is spun up just to serve the intent), so an in-memory property on
/// `AppState` isn't enough on its own. The intent writes the target here; the app
/// reads + clears it on every `.active` transition — which fires on both cold
/// launch and warm foreground — so a single path covers both.
///
/// Backed by `UserDefaults.standard`: App Intents defined in the main app target
/// run **in-process**, so no App Group container is needed to share this. (When
/// Widgets/Live Activities later run in a separate process, the default `init`
/// argument is the one place that would move to a shared App Group — see the
/// App-Group note in `designs/ios-app-intents.md`.)
///
/// The `UserDefaults` instance is injectable for exactly that reason, and one
/// other: the store is process-global with a single key and a *destructive*
/// `take()`, so two swift-testing suites driving `.standard` in parallel
/// interleave as `set → set → take → take` and hand one test the other's value
/// (#578). Tests build their own instance over a private suite; the app keeps
/// calling the static methods, which use `UserDefaults.standard`.
struct PendingNavigationStore {
    private static let key = "pendingNavigation"

    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    /// Record a target for the app to consume on next activation. Overwrites any
    /// earlier unconsumed target — the most recent user request wins.
    func set(_ nav: PendingNavigation) {
        defaults.set(Self.encode(nav), forKey: Self.key)
    }

    /// Read and clear the pending target, if any.
    func take() -> PendingNavigation? {
        guard let raw = defaults.string(forKey: Self.key) else { return nil }
        defaults.removeObject(forKey: Self.key)
        return Self.decode(raw)
    }

    /// Record a target on the app's store. The call sites are intents, push
    /// handling and `onOpenURL` — all of which mean "the app's store".
    static func set(_ nav: PendingNavigation) {
        PendingNavigationStore().set(nav)
    }

    /// Read and clear the app's store.
    static func take() -> PendingNavigation? {
        PendingNavigationStore().take()
    }

    // Compact string encoding (no Codable ceremony for a few cases).
    private static func encode(_ nav: PendingNavigation) -> String {
        switch nav {
        case .flightList: "flightList"
        case .briefing(let id): "briefing:\(id)"
        case .briefingObserved(let id): "briefingObserved:\(id)"
        case .forecastMap(let dl): "forecastMap:" + encodeMap(dl)
        case .historicalMap(let dl): "historicalMap:" + encodeHistorical(dl)
        case .nowMap(let dl): "nowMap:" + encodeNow(dl)
        case .share(let code): "share:\(code)"
        case .trip(let id): "trip:\(id)"
        case .tripShare(let code): "tripShare:\(code)"
        }
    }

    private static func decode(_ raw: String) -> PendingNavigation? {
        if raw == "flightList" { return .flightList }
        if raw.hasPrefix("briefingObserved:") {
            let id = String(raw.dropFirst("briefingObserved:".count))
            return id.isEmpty ? nil : .briefingObserved(flightId: id)
        }
        if raw.hasPrefix("briefing:") {
            let id = String(raw.dropFirst("briefing:".count))
            return id.isEmpty ? nil : .briefing(flightId: id)
        }
        if raw.hasPrefix("forecastMap:") {
            return .forecastMap(decodeMap(String(raw.dropFirst("forecastMap:".count))))
        }
        if raw.hasPrefix("historicalMap:") {
            return .historicalMap(decodeHistorical(String(raw.dropFirst("historicalMap:".count))))
        }
        if raw.hasPrefix("nowMap:") {
            return .nowMap(decodeNow(String(raw.dropFirst("nowMap:".count))))
        }
        if raw.hasPrefix("share:") {
            let code = String(raw.dropFirst("share:".count))
            return code.isEmpty ? nil : .share(code: code)
        }
        // Before the `trip:` check — "tripShare:" also starts with "trip".
        if raw.hasPrefix("tripShare:") {
            let code = String(raw.dropFirst("tripShare:".count))
            return code.isEmpty ? nil : .tripShare(code: code)
        }
        if raw.hasPrefix("trip:") {
            let id = String(raw.dropFirst("trip:".count))
            return id.isEmpty ? nil : .trip(id: id)
        }
        return nil
    }

    private static func encodeMap(_ dl: MapDeepLink) -> String {
        var parts: [String] = []
        if let d = dl.day { parts.append("day=\(d)") }
        if let h = dl.hour { parts.append("hour=\(h)") }
        if let m = dl.model { parts.append("model=\(m)") }
        if let mt = dl.metric { parts.append("metric=\(mt)") }
        if let a = dl.airport { parts.append("apt=\(a)") }
        if let v = dl.view { parts.append("view=\(v.token)") }
        if let dt = dl.date { parts.append("date=\(dt)") }
        if let s3 = dl.synoptic3d { parts.append("syn3d=\(s3.token)") }
        if let av = dl.airportView { parts.append("apview=\(av)") }
        return parts.joined(separator: "&")
    }

    private static func encodeHistorical(_ dl: HistoricalMapDeepLink) -> String {
        var parts: [String] = []
        if let d = dl.date { parts.append("date=\(d)") }
        if let t = dl.time { parts.append("time=\(t)") }
        if let l = dl.lead { parts.append("lead=\(l)") }
        if let s = dl.source { parts.append("source=\(s)") }
        if let m = dl.metric { parts.append("metric=\(m)") }
        if let a = dl.airport { parts.append("apt=\(a)") }
        if let v = dl.view { parts.append("view=\(v.token)") }
        return parts.joined(separator: "&")
    }

    /// Layers always spelled out (or `none`): a linked default set must stay a
    /// linked set, so it still beats the pilot's saved one.
    private static func encodeNow(_ dl: NowMapDeepLink) -> String {
        var parts: [String] = []
        if let layers = dl.layers {
            let on = NowLayer.allCases.filter { layers[$0] }.map(\.rawValue)
            parts.append("layers=" + (on.isEmpty ? NowMapRules.noneToken : on.joined(separator: ",")))
        }
        if let v = dl.view { parts.append("view=\(v.token)") }
        if let a = dl.airport { parts.append("apt=\(a)") }
        return parts.joined(separator: "&")
    }

    private static func decodeNow(_ query: String) -> NowMapDeepLink {
        var dl = NowMapDeepLink()
        for pair in query.split(separator: "&") {
            let kv = pair.split(separator: "=", maxSplits: 1)
            guard kv.count == 2 else { continue }
            let value = String(kv[1])
            switch String(kv[0]) {
            case "layers": dl.layers = NowMapRules.decode(value)
            case "view": dl.view = MapViewport(token: value)
            case "apt": dl.airport = value
            default: break
            }
        }
        return dl
    }

    private static func decodeHistorical(_ query: String) -> HistoricalMapDeepLink {
        var dl = HistoricalMapDeepLink()
        for pair in query.split(separator: "&") {
            let kv = pair.split(separator: "=", maxSplits: 1)
            guard kv.count == 2 else { continue }
            let value = String(kv[1])
            switch String(kv[0]) {
            case "date": dl.date = value
            case "time": dl.time = value
            case "lead": dl.lead = Int(value)
            case "source": dl.source = value
            case "metric": dl.metric = value
            case "apt": dl.airport = value
            case "view": dl.view = MapViewport(token: value)
            default: break
            }
        }
        return dl
    }

    private static func decodeMap(_ query: String) -> MapDeepLink {
        var dl = MapDeepLink()
        for pair in query.split(separator: "&") {
            let kv = pair.split(separator: "=", maxSplits: 1)
            guard kv.count == 2 else { continue }
            let value = String(kv[1])
            switch String(kv[0]) {
            case "day": dl.day = Int(value)
            case "hour": dl.hour = Int(value)
            case "model": dl.model = value
            case "metric": dl.metric = value
            case "apt": dl.airport = value
            case "view": dl.view = MapViewport(token: value)
            case "date": dl.date = value
            case "syn3d": dl.synoptic3d = Atmos3DLink(token: value)
            case "apview": dl.airportView = value
            default: break
            }
        }
        return dl
    }
}
