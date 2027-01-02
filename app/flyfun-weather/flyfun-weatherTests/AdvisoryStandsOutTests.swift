//
//  AdvisoryStandsOutTests.swift
//  flyfun-weatherTests
//
//  #1179 B — which green cards leave the "All clear" strip. The server decides
//  (`stands_out`); the app only reads it. Pinned to the vectors shared with the
//  web and Android (tests/fixtures/advisory_stands_out_vectors.json).
//

import Testing
import Foundation
@testable import flyfun_weather

private func line(_ status: String) -> ModelAdvisoryResult {
    let json = """
    {"model": "m", "status": "\(status)", "detail": "", "affected_points": 0,
     "total_points": 1, "affected_pct": 0, "affected_nm": 0, "total_nm": 100}
    """
    let decoder = JSONDecoder()
    decoder.keyDecodingStrategy = .convertFromSnakeCase
    return try! decoder.decode(ModelAdvisoryResult.self, from: Data(json.utf8))
}

struct AdvisoryStandsOutTests {

    nonisolated static let vectorsURL = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().appendingPathComponent("tests/fixtures/advisory_stands_out_vectors.json")

    @Test func matchesSharedVectors() throws {
        let data = try Data(contentsOf: Self.vectorsURL)
        let root = try #require(try JSONSerialization.jsonObject(with: data) as? [String: Any])
        let cases = try #require(root["cases"] as? [[String: Any]])
        #expect(!cases.isEmpty)
        for c in cases {
            let name = c["name"] as? String ?? "?"
            let statuses = c["per_model"] as? [String] ?? []
            var advisory = RouteAdvisoryResult(
                advisoryId: name, aggregateStatus: c["aggregate_status"] as? String ?? "",
                aggregateDetail: "", perModel: statuses.map(line), parametersUsed: [:],
                aggregateMitigations: nil, representativeModel: nil)
            advisory.standsOut = c["stands_out"] as? Bool
            let expected = c["phone"] as? String
            let place = advisory.showsAsFullCard ? "full" : (advisory.sitsInAllClear ? "all_clear" : "none")
            #expect(place == expected, "\(name)")
        }
    }

    @Test func decodesTheFieldAndItsAbsence() throws {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let with = """
        {"advisory_id": "frost", "aggregate_status": "green", "aggregate_detail": "",
         "per_model": [], "parameters_used": {}, "stands_out": true}
        """
        let without = """
        {"advisory_id": "frost", "aggregate_status": "green", "aggregate_detail": "",
         "per_model": [], "parameters_used": {}}
        """
        let a = try decoder.decode(RouteAdvisoryResult.self, from: Data(with.utf8))
        let b = try decoder.decode(RouteAdvisoryResult.self, from: Data(without.utf8))
        #expect(a.standsOut == true)
        #expect(a.showsAsFullCard)
        #expect(b.standsOut == nil)
        #expect(b.sitsInAllClear)
    }
}
