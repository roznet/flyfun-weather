//
//  CloudCorridorTests.swift
//  flyfun-weatherTests
//
//  Corridor cloud view (#1131): the server's JSON decodes, and its layers stand
//  in for the route's only in the 30 km views. Same cases as web
//  `cloud-corridor.test.ts` and Android `CloudCorridorTest`.
//

import Testing
import Foundation
@testable import flyfun_weather

@MainActor
@Suite("Cloud corridor")
struct CloudCorridorTests {

    /// The shared fixture with the server's corridor fields added, through the
    /// production decoder.
    private func manifest() throws -> RouteAnalysesResponse {
        var root = try #require(JSONSerialization.jsonObject(with: FixtureFiles.data("route-analyses")) as? [String: Any])
        root["cloud_corridor"] = ["width_km": 30, "sample_spacing_km": 2.143, "samples_per_point": 15]
        let layer: [String: Any] = [
            "base_ft": 2500, "top_ft": 7000, "coverage": "bkn", "mean_cloud_cover_pct": 70,
            "source": "nwp_3d_corridor", "cloudy_share_pct": 40, "bkn_share_pct": 20, "shade": 0.55,
        ]
        let points = try #require(root["analyses"] as? [[String: Any]])
        root["analyses"] = points.map { $0.merging(["corridor_cloud_layers": ["ecmwf": [layer]]]) { _, new in new } }
        return try JSONDecoder.weatherBrief.decode(
            RouteAnalysesResponse.self, from: JSONSerialization.data(withJSONObject: root))
    }

    @Test func availableOnlyForAModelWithCorridorData() throws {
        let with = try manifest()
        #expect(CrossSectionViewModel.hasCorridorCloud(with, model: "ecmwf"))
        #expect(!CrossSectionViewModel.hasCorridorCloud(with, model: "gfs"))
        #expect(!CrossSectionViewModel.hasCorridorCloud(FixtureBriefingData.routeAnalyses, model: "ecmwf"))
    }

    @Test func layersSwapInOnlyInThe30KmViews() throws {
        let with = try manifest()
        func layers(_ view: CloudView, _ m: RouteAnalysesResponse) -> [VizCloudLayer]? {
            CrossSectionViewModel.extractVizData(from: m, model: "ecmwf", elevation: nil, cloudView: view)
                .points[0].nwpCloudLayers
        }
        #expect(layers(.route, with)?.map(\.baseFt)
                == layers(.route, FixtureBriefingData.routeAnalyses)?.map(\.baseFt))
        let max = try #require(layers(.max, with)?.first)
        #expect(max.baseFt == 2500 && max.topFt == 7000)
        #expect(max.corridorSharePct == 40 && max.corridorBknSharePct == 20)
        #expect(max.corridorShade == nil)  // full strength
        #expect(layers(.graded, with)?.first?.corridorShade == 0.55)
    }

    @Test func bandShadeAveragesTheTwoEnds() {
        func layer(_ shade: Double?) -> VizCloudLayer {
            VizCloudLayer(baseFt: 0, topFt: 1, coverage: "sct", meanDewpointDepressionC: nil,
                          meanCloudCoverPct: nil, corridorShade: shade)
        }
        #expect(VizCloudLayer.shade(layer(nil), nil) == 1)
        #expect(VizCloudLayer.shade(layer(0.5), layer(1)) == 0.75)
    }
}
