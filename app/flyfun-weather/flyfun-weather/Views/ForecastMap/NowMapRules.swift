import Foundation
import MapKit

// =============================================================================
// SYNC: port of web/ts/visualization/now-url.ts (#796) and the layer rules of
// web/ts/visualization/now-tab.ts (#656), for the map's Now mode (#1074).
// Android: `model/rules/NowMapRules.kt`. Tests port
// web/tests/unit/now-layers-url.test.ts.
//
// Pure: the layer set, its `now.layers` encoding, the `now.*` deep link and
// the share URL, and the viewport box lightning is fetched for. `NowMapView`
// and `NowMapViewModel` only apply the result.
// =============================================================================

/// One toggleable layer of the Now mode, in the web's `NOW_LAYERS` order.
nonisolated enum NowLayer: String, CaseIterable, Sendable {
    case airports, radar, satellite, lightning, cells, rain

    var label: String {
        switch self {
        case .airports: "Airports (METAR)"
        case .radar: "Radar"
        case .satellite: "Satellite infrared"
        case .lightning: "Lightning"
        case .cells: "Radar cells (experimental)"
        case .rain: "Rain areas"
        }
    }
}

/// Which Now layers are on (web `NowLayers`).
nonisolated struct NowLayerSet: Equatable, Sendable {
    private(set) var enabled: Set<NowLayer>

    init(_ enabled: Set<NowLayer>) { self.enabled = enabled }

    /// Web `DEFAULT_NOW_LAYERS`: everything but rain areas, which would bury
    /// the cores under dozens of frontal outlines.
    static let defaults = NowLayerSet([.airports, .radar, .satellite, .lightning, .cells])
    static let allOff = NowLayerSet([])

    subscript(_ layer: NowLayer) -> Bool {
        get { enabled.contains(layer) }
        set { if newValue { enabled.insert(layer) } else { enabled.remove(layer) } }
    }

    /// Rain areas are drawn inside the cell overlay, so they need it on.
    var showsRain: Bool { self[.cells] && self[.rain] }
}

nonisolated enum NowMapRules {

    /// Every layer off: a distinct token, since "" means "no key".
    static let noneToken = "none"

    /// Web `NOW_REFRESH_MS`: everything is refreshed every 5 min while shown.
    static let refreshInterval: Duration = .seconds(300)
    /// Coming back to the mode refreshes unless it just did (web `SHOW_REFRESH_MS`).
    static let showRefreshSeconds: TimeInterval = 60
    /// Lightning follows the viewport: refetch this long after the map stops moving.
    static let panDebounce: Duration = .milliseconds(400)
    /// Web `MAX_FLASH_SPAN_DEG`: a whole-world view asks for a bounded box.
    static let maxFlashSpanDeg = 80.0

    /// `UserDefaults` key of the pilot's own layer set (web `wb.now.layers`).
    static let storageKey = "mapNowLayers"

    // MARK: now.layers

    /// Enabled layers in `NowLayer` order (`none` when all are off), or "" when
    /// the set is the default one (web `encodeNowLayers`).
    static func encode(_ layers: NowLayerSet) -> String {
        if layers == .defaults { return "" }
        let on = NowLayer.allCases.filter { layers[$0] }
        return on.isEmpty ? noneToken : on.map(\.rawValue).joined(separator: ",")
    }

    /// The set a `now.layers` value names, or nil when it names nothing valid
    /// (absent, garbage): the caller then keeps the pilot's saved set. Unknown
    /// names beside known ones are dropped, so a link from a build with an
    /// extra layer still opens (web `decodeNowLayers`).
    static func decode(_ raw: String?) -> NowLayerSet? {
        guard let raw else { return nil }
        if raw == noneToken { return NowLayerSet.allOff }
        let names = Set(raw.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) })
        let layers = Set(NowLayer.allCases.filter { names.contains($0.rawValue) })
        return layers.isEmpty ? nil : NowLayerSet(layers)
    }

    /// The pilot's saved set, else the defaults. Stored in the `now.layers`
    /// form ("" = defaults), so it reads back through `decode`.
    static func loadSaved(_ defaults: UserDefaults = .standard) -> NowLayerSet {
        decode(defaults.string(forKey: storageKey)) ?? .defaults
    }

    static func save(_ layers: NowLayerSet, _ defaults: UserDefaults = .standard) {
        defaults.set(encode(layers), forKey: storageKey)
    }

    // MARK: Share

    /// `https://weather.flyfun.aero/maps.html?tab=now&now.view=…&now.layers=…&now.apt=…`,
    /// the web's URL shape; default layers and no airport leave their keys out.
    static func shareURL(view: MapViewport?, layers: NowLayerSet, airport: String?) -> URL? {
        var comps = URLComponents()
        comps.scheme = "https"
        comps.host = "weather.flyfun.aero"
        comps.path = "/maps.html"
        var items = [URLQueryItem(name: "tab", value: "now")]
        if let view { items.append(URLQueryItem(name: "now.view", value: view.token)) }
        let encoded = encode(layers)
        if !encoded.isEmpty { items.append(URLQueryItem(name: "now.layers", value: encoded)) }
        if let airport, !airport.isEmpty { items.append(URLQueryItem(name: "now.apt", value: airport)) }
        comps.queryItems = items
        return comps.url
    }

    /// The web `*.view` for a map region: the inverse of
    /// `ForecastMapViewModel.region(for:)` (zoom 5 = the Europe span, each step halves it).
    static func viewport(for region: MKCoordinateRegion) -> MapViewport {
        let ratio = ForecastMapViewModel.europeRegion.span.longitudeDelta / max(region.span.longitudeDelta, 0.0001)
        // Clamp before the Int conversion: a degenerate region gives NaN or ±inf, which traps.
        let raw = 5 + log2(ratio)
        let zoom = raw.isFinite ? Int(min(18, max(1, raw.rounded()))) : 5
        return MapViewport(lat: region.center.latitude, lon: region.center.longitude, zoom: zoom)
    }

    // MARK: Lightning box

    /// The visible region as the flashes endpoint's box, each side capped at
    /// `maxFlashSpanDeg` around its middle (web `flashBox`).
    static func flashBox(_ region: MKCoordinateRegion,
                         maxSpan: Double = maxFlashSpanDeg) -> ObservedMapImagery.LatLonBox {
        func clamp(_ lo: Double, _ hi: Double) -> (Double, Double) {
            if hi - lo <= maxSpan { return (lo, hi) }
            let mid = (lo + hi) / 2
            return (mid - maxSpan / 2, mid + maxSpan / 2)
        }
        let c = region.center, s = region.span
        let (south, north) = clamp(max(-89, c.latitude - s.latitudeDelta / 2),
                                   min(89, c.latitude + s.latitudeDelta / 2))
        let (west, east) = clamp(c.longitude - s.longitudeDelta / 2, c.longitude + s.longitudeDelta / 2)
        return ObservedMapImagery.LatLonBox(south: south, west: west, north: north, east: east)
    }
}

/// Now-map deep-link state parsed from `/maps.html?tab=now&now.*` (#1074).
nonisolated struct NowMapDeepLink: Equatable, Sendable {
    /// The linked layer set; nil keeps the pilot's own (no key, or garbage).
    var layers: NowLayerSet?
    /// The shared map position (`now.view`).
    var view: MapViewport?
    /// Open airport card (`now.apt`).
    var airport: String?

    var isEmpty: Bool { layers == nil && view == nil && airport == nil }
}
