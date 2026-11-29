//
//  CompareModeTests.swift
//  flyfun-weatherTests
//
//  #1044: cross-section compare mode on iOS. The phone only paints the
//  server's agreement (#1043), so what is tested here is the plumbing around
//  it: the shared fixture still decodes, the readout words what the server
//  said, the compare state keeps at least two models and survives a relaunch,
//  and each tier maps to the texture the web draws.
//

import Testing
import Foundation
import SwiftUI
@testable import flyfun_weather

private func interval(
    tier: AgreementTier, agree: Int = 2, withData: Int = 3,
    severity: AgreementValue = .label("moderate"), worst: AgreementValue = .label("severe"),
    byModel: [String: AgreementValue] = [:], base: Double = 4000, top: Double = 8000
) -> AgreementInterval {
    AgreementInterval(baseFt: base, topFt: top, withData: withData, agree: agree, tier: tier,
                      severity: severity, worst: worst, byModel: byModel)
}

private func point(_ index: Int, _ distance: Double, intervals: [AgreementInterval] = [],
                   noData: [String] = []) -> AgreementBandPoint {
    AgreementBandPoint(pointIndex: index, distanceNm: distance, withData: 3, noData: noData, intervals: intervals)
}

// MARK: - Payload

@MainActor @Suite struct CompareAgreementDecodingTests {

    @Test func theSharedFixtureDecodes() {
        let a = FixtureBriefingData.compareAgreement
        #expect(a.models == ["ecmwf", "gfs"])
        // Every layer compare offers is in the payload, under the server's ids.
        for layer in CompareLayers.all {
            switch layer.kind {
            case .band: #expect(a.bands[layer.id] != nil, "\(layer.id) missing from bands")
            case .line: #expect(a.lines[layer.id] != nil, "\(layer.id) missing from lines")
            }
        }
    }

    @Test func valuesDecodeAsLabelOrPercent() throws {
        let json = #"{"models":["ecmwf","gfs"],"tolerance_ft":{"cat-bands":1000},"lines":{},"bands":{"square-cloud-bands":[{"point_index":0,"distance_nm":0,"with_data":2,"no_data":[],"intervals":[{"base_ft":1000,"top_ft":3000,"with_data":2,"agree":2,"tier":"all","severity":62.5,"worst":80,"by_model":{"ecmwf":62.5,"gfs":80}}]}]}}"#
        let a = try CompareAgreement.decode(from: Data(json.utf8))
        let iv = try #require(a.bands["square-cloud-bands"]?.first?.intervals.first)
        #expect(iv.severity == .percent(62.5))
        #expect(iv.byModel["gfs"] == .percent(80))
        #expect(iv.worseOutline == nil)
        #expect(a.toleranceFt["cat-bands"] == 1000)
    }

    /// A newer server (a new tier, a dropped field) draws an emptier picture,
    /// never fails the whole payload into "could not be loaded".
    @Test func unknownTierAndMissingFieldsStillDecode() throws {
        let json = #"{"models":["ecmwf","gfs"],"bands":{"icing-bands":[{"point_index":3,"intervals":[{"base_ft":1000,"top_ft":3000,"tier":"half","severity":"light"}]}]}}"#
        let a = try CompareAgreement.decode(from: Data(json.utf8))
        let point = try #require(a.bands["icing-bands"]?.first)
        #expect(point.pointIndex == 3)
        #expect(point.noData.isEmpty)
        let iv = try #require(point.intervals.first)
        #expect(iv.tier == .some)
        #expect(iv.worst == .label("none"))
        #expect(iv.byModel.isEmpty)
        #expect(a.lines.isEmpty && a.toleranceFt.isEmpty)
    }

    /// Model keys keep their underscore: a snake-case decoder would turn
    /// `icon_d2` into `iconD2` and drop that model from every lookup.
    @Test func underscoreModelKeysSurvive() throws {
        let json = #"{"models":["ecmwf","icon_d2"],"tolerance_ft":{},"lines":{},"bands":{"thermo-convective-bg":[{"point_index":0,"distance_nm":0,"with_data":2,"no_data":["icon_d2"],"by_model":{"ecmwf":"low","icon_d2":"none"},"intervals":[{"base_ft":0,"top_ft":3000,"with_data":2,"agree":1,"tier":"some","severity":"none","worst":"low","by_model":{"ecmwf":"low","icon_d2":"none"}}]}]}}"#
        let a = try CompareAgreement.decode(from: Data(json.utf8))
        let point = try #require(a.bands["thermo-convective-bg"]?.first)
        #expect(point.byModel?["icon_d2"] == "none")
        #expect(point.intervals.first?.byModel["icon_d2"] == .label("none"))
        #expect(point.noData == ["icon_d2"])
    }

    @Test func pathPreEncodesTheTimestampAndModels() {
        let p = CompareAgreement.path(flightId: "f1", timestamp: "2026-11-29T10:00:00+00:00", models: ["ecmwf", "gfs"])
        #expect(p.hasPrefix("/api/flights/f1/packs/2026-11-29T10%3A00%3A00+00%3A00/"))
        #expect(p.hasSuffix("/compare-agreement?models=ecmwf,gfs"))
        #expect(CompareAgreement.cacheEndpoint(models: ["ecmwf", "gfs"]) == "compare-agreement-ecmwf-gfs")
    }
}

// MARK: - Layers and readout

@MainActor @Suite struct CompareReadoutTests {

    @Test func familiesSkipObserved() {
        #expect(!CompareLayers.families.contains(.observed))
        #expect(CompareLayers.families.first == .clouds)
        #expect(CompareLayers.layer(CompareLayers.defaultLayerId)?.family == .icing)
    }

    @Test func icingLensOpensOnIcing() throws {
        let lens = try #require(CrossSectionPresets.advisory["icing"])
        #expect(CompareLayers.family(forLens: lens) == .icing)
    }

    @Test func intervalSummaryReadsLikeTheWeb() {
        let iv = interval(tier: .most)
        #expect(CompareReadout.summary(iv, layerId: "icing-bands") == "2 of 3, most agree, most reach moderate, worst severe")
        // A minority tier has no majority value to name.
        let few = interval(tier: .some, agree: 1)
        #expect(CompareReadout.summary(few, layerId: "icing-bands") == "1 of 3, few agree, worst severe")
        // Inversions are present or not: no severity words.
        #expect(CompareReadout.summary(interval(tier: .all, agree: 3), layerId: "inversion-bands") == "3 of 3, all agree")
    }

    @Test func valuesPrintAsPercentTickOrLabel() {
        #expect(CompareReadout.value(.percent(34.6), layerId: "square-cloud-bands") == "35%")
        #expect(CompareReadout.value(.label("present"), layerId: "inversion-bands") == "✓")
        #expect(CompareReadout.value(.label("none"), layerId: "inversion-bands") == "✗")
        #expect(CompareReadout.value(.label("light"), layerId: "icing-bands") == "light")
    }

    @Test func perModelFollowsTheAgreementOrder() {
        let s = CompareReadout.perModel(["gfs": .label("light"), "ecmwf": .label("moderate")],
                                        order: ["ecmwf", "gfs"], layerId: "icing-bands")
        #expect(s.hasPrefix("ECMWF moderate"))
        #expect(s.contains(" · "))
    }

    @Test func bandChipsAtACursor() throws {
        let icing = try #require(CompareLayers.layer("icing-bands"))
        let iv = interval(tier: .most, byModel: ["ecmwf": .label("moderate"), "gfs": .label("moderate")])
        let a = CompareAgreement(models: ["ecmwf", "gfs", "icon"], toleranceFt: [:],
                                 bands: ["icing-bands": [point(4, 20, intervals: [iv], noData: ["icon"])]], lines: [:])
        let inside = CompareReadout.chips(agreement: a, layer: icing, pointIndex: 4, altitudeFt: 6000)
        #expect(inside.first == "Ogimet-DD icing: 2 of 3, most agree, most reach moderate, worst severe")
        #expect(inside.last?.hasPrefix("No data:") == true)
        let outside = CompareReadout.chips(agreement: a, layer: icing, pointIndex: 4, altitudeFt: 12000)
        #expect(outside.first == "Ogimet-DD icing: none of 3")
    }

    @Test func lineChipsGiveRangeAndMean() throws {
        let fz = try #require(CompareLayers.layer("freezing-level"))
        let a = CompareAgreement(models: ["ecmwf", "gfs"], toleranceFt: [:], bands: [:], lines: [
            "freezing-level": [AgreementLinePoint(pointIndex: 0, distanceNm: 0, withData: 2,
                                                  minFt: 4000, maxFt: 11000, meanFt: 7500)],
        ])
        let chips = CompareReadout.chips(agreement: a, layer: fz, pointIndex: 0, altitudeFt: nil)
        #expect(chips == ["0°C level: 4,000 ft–FL110, mean 7,500 ft (2 models)"])
    }
}

// MARK: - Compare state

extension CrossSectionSharedStateTests {
    /// Serialized with the other cross-section suites: compare state lives in
    /// UserDefaults, and these tests use a private suite so they never touch
    /// the keys a UI journey reads.
    @MainActor @Suite(.serialized) final class CompareModeModelTests {
        let suiteName = "CompareModeModelTests-\(UUID().uuidString)"
        let defaults: UserDefaults

        init() { defaults = UserDefaults(suiteName: suiteName)! }
        deinit { UserDefaults().removePersistentDomain(forName: suiteName) }

        @Test func keepsAtLeastTwoModels() {
            let m = CompareModeModel(defaults: defaults)
            let all = ["ecmwf", "gfs", "icon"]
            #expect(m.includedModels(from: all) == all)
            m.toggleModel("icon", available: all)
            #expect(m.includedModels(from: all) == ["ecmwf", "gfs"])
            // Two left: neither can go.
            #expect(!m.canExclude("gfs", available: all))
            m.toggleModel("gfs", available: all)
            #expect(m.includedModels(from: all) == ["ecmwf", "gfs"])
            m.toggleModel("icon", available: all)
            #expect(m.includedModels(from: all) == all)
        }

        @Test func aModelNewToTheBriefingJoins() {
            let m = CompareModeModel(defaults: defaults)
            m.toggleModel("icon", available: ["ecmwf", "gfs", "icon"])
            #expect(m.includedModels(from: ["ecmwf", "gfs", "icon", "ukmo"]) == ["ecmwf", "gfs", "ukmo"])
        }

        @Test func aStoredChoiceThatLeavesOneFallsBackToAll() {
            let m = CompareModeModel(defaults: defaults)
            m.toggleModel("icon", available: ["ecmwf", "gfs", "icon"])
            // This briefing has no gfs: only ecmwf would be left.
            #expect(m.includedModels(from: ["ecmwf", "icon"]) == ["ecmwf", "icon"])
        }

        @Test func modeLayerAndModelsSurviveARelaunch() {
            let m = CompareModeModel(defaults: defaults)
            m.enter(lens: nil, gradedMethods: [:])
            m.selectLayer("sfip-bands")
            m.toggleModel("icon", available: ["ecmwf", "gfs", "icon"])
            let again = CompareModeModel(defaults: defaults)
            #expect(again.isOn)
            #expect(again.layerId == "sfip-bands")
            #expect(again.includedModels(from: ["ecmwf", "gfs", "icon"]) == ["ecmwf", "gfs"])
            again.exit()
            #expect(!CompareModeModel(defaults: defaults).isOn)
        }

        @Test func anUnknownStoredLayerFallsBackToTheDefault() {
            defaults.set("not-a-layer", forKey: CompareModeModel.layerDefaultsKey)
            #expect(CompareModeModel(defaults: defaults).layerId == CompareLayers.defaultLayerId)
        }

        @Test func enteringFromALensPicksItsFamily() {
            let m = CompareModeModel(defaults: defaults)
            m.selectLayer("square-cloud-bands")
            m.enter(lens: CrossSectionPresets.advisory["icing"], gradedMethods: [.icing: "sfip"])
            #expect(m.layer.family == .icing)
        }

        @Test func aFamilyComesBackToItsLastMethod() {
            let m = CompareModeModel(defaults: defaults)
            m.selectLayer("sfip-bands")
            m.selectFamily(.clouds, gradedMethods: [:])
            #expect(m.layer.family == .clouds)
            m.selectFamily(.icing, gradedMethods: [:])
            #expect(m.layerId == "sfip-bands")
        }

        @Test func loadsOncePerKeyAndMapsFailures() async {
            let m = CompareModeModel(defaults: defaults)
            var calls = 0
            let payload = CompareAgreement(models: ["ecmwf", "gfs"], toleranceFt: [:], bands: [:], lines: [:])
            await m.load(key: "a") { calls += 1; return payload }
            await m.load(key: "a") { calls += 1; return payload }
            #expect(calls == 1)
            #expect(m.status == .ready)
            #expect(m.emptyMessage == nil)

            await m.load(key: "b") { throw APIError.notFound }
            #expect(m.status == .unavailable)
            #expect(m.agreement == nil)
            #expect(m.emptyMessage != nil)
        }

        /// #1046: the default set goes as `[]`, the cache entry the offline
        /// bundle carries; a subset goes by name.
        @Test func allModelsRequestAsEmptySoTheBundleServesThem() {
            let m = CompareModeModel(defaults: defaults)
            let all = ["ecmwf", "gfs", "icon"]
            #expect(m.requestModels(from: all) == [])
            #expect(CompareAgreement.cacheEndpoint(models: m.requestModels(from: all)) == "compare-agreement")
            m.toggleModel("icon", available: all)
            #expect(m.isSubset(of: all))
            #expect(m.requestModels(from: all) == ["ecmwf", "gfs"])
            m.includeAll(available: all)
            #expect(!m.isSubset(of: all))
            #expect(m.requestModels(from: all) == [])
        }

        @Test func offlineWithASubsetSaysSo() async {
            let m = CompareModeModel(defaults: defaults)
            let all = ["ecmwf", "gfs", "icon"]
            let offline = APIError.networkError(URLError(.notConnectedToInternet))
            await m.load(key: "all") { throw offline }
            #expect(m.status == .offline)
            #expect(m.emptyMessage(available: all) == "Needs a connection to compare models")
            m.toggleModel("icon", available: all)
            await m.load(key: "subset") { throw offline }
            #expect(m.emptyMessage(available: all) == "Needs a connection to compare this set")
        }
    }
}

// MARK: - Painting

@MainActor @Suite struct CompareStyleTests {

    @Test func cellsReachTheMidpoints() {
        let spans = CompareSectionPainter.cellSpans([point(0, 0), point(1, 10), point(2, 30)])
        // Each point owns out to the midpoints; the first and last stop at
        // their own distance.
        #expect(spans.map(\.left) == [0, 5, 20])
        #expect(spans.map(\.right) == [5, 20, 30])
    }

    @Test func tiersMapToTheWebTextures() {
        func fill(_ id: String, _ tier: AgreementTier) -> String {
            switch CompareStyle.tier(id, interval(tier: tier)).fill {
            case .solid: "solid"
            case .texture(let t, _): "\(t)"
            }
        }
        #expect(fill("icing-bands", .all) == "solid")
        #expect(fill("icing-bands", .most) == "stripes")
        #expect(fill("icing-bands", .some) == "hatch")
        #expect(fill("square-cloud-bands", .some) == "dots")
        // Turbulence is a hue ramp: opacity tiers, never a texture.
        #expect(fill("cat-bands", .some) == "solid")
        #expect(CompareStyle.turbulenceAlpha(.all) > CompareStyle.turbulenceAlpha(.most))
        #expect(CompareStyle.turbulenceAlpha(.most) > CompareStyle.turbulenceAlpha(.some))
    }
}
