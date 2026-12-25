//
//  CorridorIcingTests.swift
//  flyfun-weatherTests
//
//  Corridor icing view (#1137): the server's JSON decodes, and its bands stand
//  in for Ogimet-NWP and SFIP only in the 30 km views. Same cases as web
//  `corridor-icing.test.ts` and Android `CorridorIcingTest`.
//

import Testing
import Foundation
@testable import flyfun_weather

@MainActor
@Suite("Corridor icing")
struct CorridorIcingTests {

    private func manifest(withIcing: Bool = true) throws -> RouteAnalysesResponse {
        var root = try #require(JSONSerialization.jsonObject(with: FixtureFiles.data("route-analyses")) as? [String: Any])
        root["cloud_corridor"] = ["width_km": 30, "sample_spacing_km": 2.143, "samples_per_point": 15,
                                  "version": 3, "icing_models": withIcing ? ["ecmwf"] : []]
        let band: [String: Any] = [
            "base_ft": 3000, "top_ft": 6000, "risk": "moderate", "icing_type": "mixed",
            "mean_temperature_c": -6, "light_share_pct": 40, "moderate_share_pct": 6.7, "shade": 0.627,
        ]
        let points = try #require(root["analyses"] as? [[String: Any]])
        root["analyses"] = points.map { p -> [String: Any] in
            var extra: [String: Any] = ["corridor_cloud_layers": ["ecmwf": [[String: Any]]()]]
            if withIcing { extra["corridor_icing"] = ["ecmwf": ["ogimet_nwp": [band], "sfip": [band]]] }
            return p.merging(extra) { _, new in new }
        }
        return try JSONDecoder.weatherBrief.decode(
            RouteAnalysesResponse.self, from: JSONSerialization.data(withJSONObject: root))
    }

    @Test func availableOnlyForAModelWithCorridorIcing() throws {
        #expect(CrossSectionViewModel.hasCorridorIcing(try manifest(), model: "ecmwf"))
        #expect(!CrossSectionViewModel.hasCorridorIcing(try manifest(), model: "gfs"))
        #expect(!CrossSectionViewModel.hasCorridorIcing(try manifest(withIcing: false), model: "ecmwf"))
    }

    @Test func bandsSwapInOnlyInThe30KmViews() throws {
        let m = try manifest()
        func point(_ view: CloudView) -> VizPoint {
            CrossSectionViewModel.extractVizData(from: m, model: "ecmwf", elevation: nil, cloudView: view).points[0]
        }
        let route = CrossSectionViewModel.extractVizData(
            from: FixtureBriefingData.routeAnalyses, model: "ecmwf", elevation: nil, cloudView: .route).points[0]
        #expect(point(.route).icingOgimetNwpZones.map(\.baseFt) == route.icingOgimetNwpZones.map(\.baseFt))
        let graded = point(.graded)
        let og = try #require(graded.icingOgimetNwpZones.first)
        #expect(og.risk == "moderate" && og.corridorShade == 0.627 && og.corridorModerateSharePct == 6.7)
        #expect(graded.sfipZones.first?.variant == "corridor")
        #expect(point(.max).icingOgimetNwpZones.first?.corridorShade == nil)  // full strength
    }

    @Test func briefingWithoutCorridorIcingKeepsTheRoute() throws {
        let m = try manifest(withIcing: false)
        let graded = CrossSectionViewModel.extractVizData(from: m, model: "ecmwf", elevation: nil, cloudView: .graded).points[0]
        let route = CrossSectionViewModel.extractVizData(from: m, model: "ecmwf", elevation: nil, cloudView: .route).points[0]
        #expect(graded.icingOgimetNwpZones.map(\.risk) == route.icingOgimetNwpZones.map(\.risk))
    }

    @Test func moderateInOneSampleOfFifteenStaysVisible() {
        #expect(corridorZoneShade(0.627, nil) >= 0.6)
        #expect(corridorZoneShade(nil, nil) == 1)
        #expect(corridorZoneShade(0.4, 0.9) == 0.9)
    }
}
