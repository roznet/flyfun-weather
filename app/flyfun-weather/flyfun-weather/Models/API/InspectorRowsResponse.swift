import Foundation

/// Point-inspector rows for the full-screen Explore view (#963). Mirrors
/// `GET /flights/{id}/packs/{ts}/inspector-rows` (server
/// `weatherbrief.storage.inspector_rows`) and the bundle's `inspector-rows`.
///
/// Every row is worded on the server (the same lines as the web hover
/// tooltip), so the phone only filters and lists them: by the layers that are
/// on, and by the cursor altitude for highlighting. Nothing is recomputed here.
///
/// Decode with `InspectorRows.decode(from:)`, a plain decoder with explicit
/// keys: `models` is keyed by model id (`icon_d2`), which
/// `.convertFromSnakeCase` would rewrite (same trap as `CompareAgreement`).
nonisolated struct InspectorRows: Codable, Sendable, Equatable {
    let version: Int
    let points: [InspectorPoint]
    /// model → per-point rows (same order as `points`).
    let models: [String: [[InspectorRow]]]
    /// Observed rows per point, from the live layer when the pack has one.
    let observed: [[InspectorRow]]?

    static func decode(from data: Data) throws -> InspectorRows {
        try JSONDecoder().decode(InspectorRows.self, from: data)
    }

    static func path(flightId: String, timestamp: String) -> String {
        "/api/flights/\(flightId)/packs/\(timestamp)/inspector-rows"
    }

    static let cacheEndpoint = "inspector-rows"

    /// Index into `points` of the route point at `pointIndex`.
    func position(ofPoint pointIndex: Int) -> Int? {
        points.firstIndex { $0.pointIndex == pointIndex }
    }

    /// The column at `pointIndex` for `model`: the model's rows then the
    /// observed rows, filtered to the layers that are drawn. Terrain always
    /// shows (it is always drawn).
    func column(pointIndex: Int, model: String, enabledLayers: [String: Bool]) -> [InspectorRow] {
        guard let i = position(ofPoint: pointIndex) else { return [] }
        let modelRows = models[model].flatMap { $0.indices.contains(i) ? $0[i] : nil } ?? []
        let observedRows = observed.flatMap { $0.indices.contains(i) ? $0[i] : nil } ?? []
        return (modelRows + observedRows).filter { row in
            InspectorRows.isShown(layer: row.layer, enabledLayers: enabledLayers)
        }
    }

    /// Row layer id → the chart toggles that draw it. The soft / square cloud
    /// styles draw the same bands as their natural layer (web `enabledBy`).
    static let enabledBy: [String: [String]] = [
        "cloud-bands": ["cloud-bands", "soft-cloud-bands", "square-cloud-bands"],
        "nwp-cloud-bands": ["nwp-cloud-bands", "soft-nwp-cloud-bands", "square-nwp-cloud-bands"],
    ]

    static func isShown(layer: String, enabledLayers: [String: Bool]) -> Bool {
        if layer == "terrain" { return true }
        // Like the web tooltip: a row shows only while its layer is drawn, so
        // every row can be matched to something on the chart. Layers iOS does
        // not draw (IENG, E-shear, SLD, obscuration, sun) have no toggle and
        // stay out until a layer for them lands.
        let toggles = enabledBy[layer] ?? [layer]
        return toggles.contains { enabledLayers[$0] == true }
    }
}

nonisolated struct InspectorPoint: Codable, Sendable, Equatable {
    let pointIndex: Int
    let distanceNm: Double
    let time: String?
    let waypoint: String?
    let terrainFt: Double

    enum CodingKeys: String, CodingKey {
        case time, waypoint
        case pointIndex = "point_index"
        case distanceNm = "distance_nm"
        case terrainFt = "terrain_ft"
    }
}

nonisolated struct InspectorRow: Codable, Sendable, Equatable, Hashable {
    enum Kind: String, Codable, Sendable {
        case band, line, column

        init(from decoder: Decoder) throws {
            let raw = try decoder.singleValueContainer().decode(String.self)
            self = Kind(rawValue: raw) ?? .column
        }
    }

    let layer: String
    let group: String?
    let kind: Kind
    let baseFt: Double?
    let topFt: Double?
    let text: String
    let swatch: InspectorSwatch?

    enum CodingKeys: String, CodingKey {
        case layer, group, kind, text, swatch
        case baseFt = "base_ft"
        case topFt = "top_ft"
    }

    /// Feet a reference line "contains" the cursor within (server
    /// `LINE_TOLERANCE_FT`, web `altNearLine`).
    static let lineToleranceFt: Double = 1500

    /// Does this row cover the cursor altitude? Column rows always do.
    func contains(altitudeFt: Double) -> Bool {
        switch kind {
        case .column:
            return true
        case .line:
            guard let base = baseFt else { return false }
            return abs(altitudeFt - base) <= Self.lineToleranceFt
        case .band:
            guard let base = baseFt, let top = topFt else { return false }
            return altitudeFt >= base && altitudeFt <= top
        }
    }

    /// Inside the visible altitude window (a band overlapping it, a line in
    /// it); column rows always are. The inspector lists only what the chart
    /// can show at the current zoom.
    func overlaps(altitudeRange: ClosedRange<Double>) -> Bool {
        switch kind {
        case .column:
            return true
        case .line:
            return baseFt.map { altitudeRange.contains($0) } ?? false
        case .band:
            guard let base = baseFt, let top = topFt else { return false }
            return top >= altitudeRange.lowerBound && base <= altitudeRange.upperBound
        }
    }
}

/// A colour *scale* and its input, never a colour: the chart is themeable, so
/// the phone resolves it with the scale it paints the band with
/// (`InspectorSwatchResolver`).
nonisolated struct InspectorSwatch: Codable, Sendable, Equatable, Hashable {
    let scale: String
    let value: SwatchValue?
    let coverage: String?

    nonisolated enum SwatchValue: Codable, Sendable, Equatable, Hashable {
        case number(Double)
        case label(String)

        init(from decoder: Decoder) throws {
            let c = try decoder.singleValueContainer()
            if let n = try? c.decode(Double.self) {
                self = .number(n)
            } else {
                self = .label(try c.decode(String.self))
            }
        }

        func encode(to encoder: Encoder) throws {
            var c = encoder.singleValueContainer()
            switch self {
            case .number(let n): try c.encode(n)
            case .label(let s): try c.encode(s)
            }
        }

        var number: Double? { if case .number(let n) = self { return n } else { return nil } }
        var label: String? { if case .label(let s) = self { return s } else { return nil } }
    }
}
