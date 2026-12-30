//
//  CloudViewFocusTests.swift
//  flyfun-weatherTests
//
//  The cloud view a focused card draws (#1173): the iOS mirror of the web's
//  `effectiveCloudView` tests. Pure rules only, no UserDefaults.
//

import Testing
import Foundation
@testable import flyfun_weather

private func line(_ model: String, _ gradedOn: String?) -> ModelAdvisoryResult {
    ModelAdvisoryResult(
        model: model, status: "amber", detail: "d",
        affectedPoints: 1, totalPoints: 10, affectedPct: 10,
        affectedNm: 5, totalNm: 50, domainNm: nil,
        affectedDomain: nil, crossCheck: nil, mitigations: nil,
        highlights: nil, primaryMethodId: nil, gradedOn: gradedOn)
}

private func card(_ id: String, _ lines: [ModelAdvisoryResult]) -> RouteAdvisoryResult {
    RouteAdvisoryResult(
        advisoryId: id, aggregateStatus: "amber", aggregateDetail: "d",
        perModel: lines, parametersUsed: [:], aggregateMitigations: nil,
        representativeModel: lines.first?.model)
}

private let views = CrossSectionViewModel.advisoryCloudViews(from: AdvisoriesResponse(
    advisories: [
        card("aircraft_icing", [line("ecmwf", "corridor"), line("gfs", "route")]),
        card("cloud_top", [line("ecmwf", "route")]),
        card("turbulence", [line("ecmwf", nil)]),
    ],
    catalog: [], routeName: "r", cruiseAltitudeFt: 6000, flightCeilingFt: 11000,
    totalDistanceNm: 50, models: ["ecmwf", "gfs"], aggregation: "worst",
    airportConditions: nil))

private func effective(
    saved: CloudView, highlight: String?, manualFor: String? = nil,
    model: String = "ecmwf", available: Bool = true
) -> CloudView {
    CrossSectionViewModel.effectiveCloudView(
        saved: saved, highlightId: highlight, manualFor: manualFor,
        advisoryViews: views, model: model, available: available)
}

@Suite struct CloudViewFocusTests {

    @Test func decodesGradedOnAndOlderPacks() throws {
        let base = """
        "model":"ecmwf","status":"amber","detail":"d","affected_points":1,
        "total_points":10,"affected_pct":10.0,"affected_nm":5.0,"total_nm":50.0
        """
        let with = try JSONDecoder.weatherBrief.decode(
            ModelAdvisoryResult.self, from: Data("{\(base),\"graded_on\":\"corridor\"}".utf8))
        #expect(with.gradedOn == "corridor")
        let old = try JSONDecoder.weatherBrief.decode(
            ModelAdvisoryResult.self, from: Data("{\(base)}".utf8))
        #expect(old.gradedOn == nil)
    }

    @Test func mapsGradedOnPerModel() {
        #expect(views["aircraft_icing"]?["ecmwf"] == .graded)
        #expect(views["aircraft_icing"]?["gfs"] == .route)
        #expect(views["cloud_top"]?["ecmwf"] == .route)
        #expect(views["turbulence"] == nil)
    }

    @Test func corridorCardDrawsGradedAndOffReturnsThePick() {
        #expect(effective(saved: .route, highlight: "aircraft_icing") == .graded)
        #expect(effective(saved: .route, highlight: nil) == .route)
    }

    @Test func routeCardDrawsRouteOnly() {
        #expect(effective(saved: .max, highlight: "cloud_top") == .route)
        #expect(effective(saved: .max, highlight: nil) == .max)
    }

    @Test func modelSwitchAndMissingCorridorData() {
        #expect(effective(saved: .max, highlight: "aircraft_icing", model: "gfs") == .route)
        #expect(effective(saved: .max, highlight: "aircraft_icing", available: false) == .route)
    }

    @Test func cardReadingNeitherKeepsThePick() {
        #expect(effective(saved: .max, highlight: "turbulence") == .max)
        #expect(effective(saved: .max, highlight: "wind") == .max)
    }

    @Test func manualPickWinsOnlyUnderItsOwnCard() {
        #expect(effective(saved: .route, highlight: "aircraft_icing", manualFor: "aircraft_icing") == .route)
        #expect(effective(saved: .route, highlight: "aircraft_icing", manualFor: "cloud_top") == .graded)
    }
}
