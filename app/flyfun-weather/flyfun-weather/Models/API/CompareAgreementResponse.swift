import Foundation

/// Server-computed model agreement for the cross-section compare mode (#1043,
/// phones #1044). Mirrors `GET /flights/{id}/packs/{ts}/compare-agreement`
/// (`weatherbrief.analysis.compare_agreement`) and web `types/compare.ts`.
///
/// The phone only paints this: tiers, majority severity, worst value, the
/// turbulence tolerance and the icing worst-case outline are all decided on the
/// server, so every client draws the same picture. Nothing here is recounted.
///
/// Decoded with `JSONDecoder.weatherBrief` like every other DTO. Its snake-case
/// strategy also rewrites dictionary keys, which is harmless here: layer ids use
/// hyphens (`square-cloud-bands`) and model keys (`ecmwf`, `ukmo`, …) carry no
/// underscore.
nonisolated struct CompareAgreement: Codable, Sendable, Equatable {
    let models: [String]
    let toleranceFt: [String: Double]
    let bands: [String: [AgreementBandPoint]]
    let lines: [String: [AgreementLinePoint]]
}

/// `all` / `most` / `some` (one or a minority).
nonisolated enum AgreementTier: String, Codable, Sendable, Equatable {
    case all, most, some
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
}

nonisolated struct AgreementLinePoint: Codable, Sendable, Equatable {
    let pointIndex: Int
    let distanceNm: Double
    let withData: Int
    let minFt: Double?
    let maxFt: Double?
    let meanFt: Double?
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
