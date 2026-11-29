import Foundation

/// Server-computed model agreement for the cross-section compare mode (#1043,
/// phones #1044). Mirrors `GET /flights/{id}/packs/{ts}/compare-agreement`
/// (`weatherbrief.analysis.compare_agreement`) and web `types/compare.ts`.
///
/// The phone only paints this: tiers, majority severity, worst value, the
/// turbulence tolerance and the icing worst-case outline are all decided on the
/// server, so every client draws the same picture. Nothing here is recounted.
///
/// Decode with `CompareAgreement.decode(from:)`, a plain decoder with explicit
/// snake-case keys, never `JSONDecoder.weatherBrief`: `.convertFromSnakeCase`
/// also rewrites dictionary keys, so `by_model["icon_d2"]` would arrive as
/// `iconD2` and that model would silently drop out of the chips and strips
/// (same trap as `ForecastMapResponse.decode(from:)`).
nonisolated struct CompareAgreement: Codable, Sendable, Equatable {
    let models: [String]
    let toleranceFt: [String: Double]
    let bands: [String: [AgreementBandPoint]]
    let lines: [String: [AgreementLinePoint]]

    enum CodingKeys: String, CodingKey {
        case models, bands, lines
        case toleranceFt = "tolerance_ft"
    }

    /// Decode a raw `compare-agreement` body with dictionary keys verbatim.
    static func decode(from data: Data) throws -> CompareAgreement {
        try JSONDecoder().decode(CompareAgreement.self, from: data)
    }
}

/// `all` / `most` / `some` (one or a minority). An unknown value from a newer
/// server reads as `some`, the weakest claim, instead of failing the payload.
nonisolated enum AgreementTier: String, Codable, Sendable, Equatable {
    case all, most, some

    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self = AgreementTier(rawValue: raw) ?? .some
    }
}

/// A severity as the server sends it: a risk label for icing / CAT /
/// convection, a cover % for clouds, `"present"` / `"none"` for inversions.
nonisolated enum AgreementValue: Codable, Sendable, Equatable, Hashable {
    case label(String)
    case percent(Double)

    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let n = try? c.decode(Double.self) {
            self = .percent(n)
        } else {
            self = .label(try c.decode(String.self))
        }
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .label(let s): try c.encode(s)
        case .percent(let n): try c.encode(n)
        }
    }

    /// The label, or nil for a percentage.
    var label: String? {
        if case .label(let s) = self { return s }
        return nil
    }

    var percent: Double? {
        if case .percent(let n) = self { return n }
        return nil
    }
}

nonisolated struct AgreementInterval: Codable, Sendable, Equatable {
    let baseFt: Double
    let topFt: Double
    /// Models with data at this point (the tier's denominator).
    let withData: Int
    /// Models that have the layer here (within tolerance for turbulence).
    let agree: Int
    let tier: AgreementTier
    /// The value more than half the models reach; what the fill colour shows.
    let severity: AgreementValue
    let worst: AgreementValue
    /// Each model with data: its own value here (`none` / 0 when it has none).
    let byModel: [String: AgreementValue]
    /// Icing only: draw the dashed worst-case outline.
    var worseOutline: Bool? = nil

    enum CodingKeys: String, CodingKey {
        case agree, tier, severity, worst
        case baseFt = "base_ft", topFt = "top_ft", withData = "with_data"
        case byModel = "by_model", worseOutline = "worse_outline"
    }
}

nonisolated struct AgreementBandPoint: Codable, Sendable, Equatable {
    let pointIndex: Int
    let distanceNm: Double
    let withData: Int
    let noData: [String]
    let intervals: [AgreementInterval]
    /// Convection only: each model's own risk at the point (the top strips).
    var byModel: [String: String]? = nil
    var firing: Int? = nil
    /// Convection only: most models fire here (full-height wash).
    var mostFire: Bool? = nil
    /// Convection only: the risk more than half reach, `none` otherwise.
    var majorityRisk: String? = nil

    enum CodingKeys: String, CodingKey {
        case intervals, firing
        case pointIndex = "point_index", distanceNm = "distance_nm", withData = "with_data"
        case noData = "no_data", byModel = "by_model", mostFire = "most_fire"
        case majorityRisk = "majority_risk"
    }
}

nonisolated struct AgreementLinePoint: Codable, Sendable, Equatable {
    let pointIndex: Int
    let distanceNm: Double
    let withData: Int
    let minFt: Double?
    let maxFt: Double?
    let meanFt: Double?

    enum CodingKeys: String, CodingKey {
        case pointIndex = "point_index", distanceNm = "distance_nm", withData = "with_data"
        case minFt = "min_ft", maxFt = "max_ft", meanFt = "mean_ft"
    }
}

// MARK: - Lenient decoding
//
// Every field the server might omit decodes to a default, as the Android DTOs
// do, so one missing key draws an emptier picture rather than failing the whole
// payload into "could not be loaded". In extensions to keep the memberwise
// initialisers the tests build with.

nonisolated extension CompareAgreement {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        models = try c.decodeIfPresent([String].self, forKey: .models) ?? []
        toleranceFt = try c.decodeIfPresent([String: Double].self, forKey: .toleranceFt) ?? [:]
        bands = try c.decodeIfPresent([String: [AgreementBandPoint]].self, forKey: .bands) ?? [:]
        lines = try c.decodeIfPresent([String: [AgreementLinePoint]].self, forKey: .lines) ?? [:]
    }
}

nonisolated extension AgreementInterval {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        baseFt = try c.decodeIfPresent(Double.self, forKey: .baseFt) ?? 0
        topFt = try c.decodeIfPresent(Double.self, forKey: .topFt) ?? 0
        withData = try c.decodeIfPresent(Int.self, forKey: .withData) ?? 0
        agree = try c.decodeIfPresent(Int.self, forKey: .agree) ?? 0
        tier = try c.decodeIfPresent(AgreementTier.self, forKey: .tier) ?? .some
        severity = try c.decodeIfPresent(AgreementValue.self, forKey: .severity) ?? .label("none")
        worst = try c.decodeIfPresent(AgreementValue.self, forKey: .worst) ?? .label("none")
        byModel = try c.decodeIfPresent([String: AgreementValue].self, forKey: .byModel) ?? [:]
        worseOutline = try c.decodeIfPresent(Bool.self, forKey: .worseOutline)
    }
}

nonisolated extension AgreementBandPoint {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pointIndex = try c.decodeIfPresent(Int.self, forKey: .pointIndex) ?? 0
        distanceNm = try c.decodeIfPresent(Double.self, forKey: .distanceNm) ?? 0
        withData = try c.decodeIfPresent(Int.self, forKey: .withData) ?? 0
        noData = try c.decodeIfPresent([String].self, forKey: .noData) ?? []
        intervals = try c.decodeIfPresent([AgreementInterval].self, forKey: .intervals) ?? []
        byModel = try c.decodeIfPresent([String: String].self, forKey: .byModel)
        firing = try c.decodeIfPresent(Int.self, forKey: .firing)
        mostFire = try c.decodeIfPresent(Bool.self, forKey: .mostFire)
        majorityRisk = try c.decodeIfPresent(String.self, forKey: .majorityRisk)
    }
}

nonisolated extension AgreementLinePoint {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pointIndex = try c.decodeIfPresent(Int.self, forKey: .pointIndex) ?? 0
        distanceNm = try c.decodeIfPresent(Double.self, forKey: .distanceNm) ?? 0
        withData = try c.decodeIfPresent(Int.self, forKey: .withData) ?? 0
        minFt = try c.decodeIfPresent(Double.self, forKey: .minFt)
        maxFt = try c.decodeIfPresent(Double.self, forKey: .maxFt)
        meanFt = try c.decodeIfPresent(Double.self, forKey: .meanFt)
    }
}

nonisolated extension CompareAgreement {
    /// `…/packs/{ts}/compare-agreement?models=a,b`, for `APIClient.requestURL`,
    /// which does not re-encode: the timestamp is pre-encoded here, as
    /// `recalculateAdvisories` does.
    static func path(flightId: String, timestamp: String, models: [String]) -> String {
        let ts = timestamp.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? timestamp
        let q = models.joined(separator: ",")
            .addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? ""
        return "/api/flights/\(flightId)/packs/\(ts)/compare-agreement?models=\(q)"
    }

    /// Cache file name for one model set, in the pack's cache directory.
    static func cacheEndpoint(models: [String]) -> String {
        models.isEmpty ? "compare-agreement" : "compare-agreement-" + models.joined(separator: "-")
    }
}
