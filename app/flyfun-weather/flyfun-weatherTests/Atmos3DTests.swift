//
//  Atmos3DTests.swift
//  flyfun-weatherTests
//
//  #1088 — the 3D Synoptic view's pure layer: the `.a3d` reader against the shared fixture the
//  Python, web and Android readers also read (web/tests/fixtures/atmos3d, written by
//  scripts/export_atmos3d_fixture.py), the rejects for a bad file, step choice, links, the
//  scene builder and the legend. The Metal renderer and the SwiftUI screen are checked on device.
//

import Testing
import Foundation
@testable import flyfun_weather

@Suite struct Atmos3DTests {
    nonisolated static let fixtureDir = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().appendingPathComponent("web/tests/fixtures/atmos3d")

    private func fixture() throws -> Data { try Data(contentsOf: Self.fixtureDir.appendingPathComponent("step.a3d")) }

    private func expected() throws -> [String: Any] {
        let data = try Data(contentsOf: Self.fixtureDir.appendingPathComponent("step.expected.json"))
        return try #require(try JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    // MARK: Reader

    @Test func decodesTheSharedFixtureExactly() throws {
        let step = try A3DDecoder.decode(try fixture())
        let exp = try expected()
        let arrays = try #require(exp["arrays"] as? [String: Any])
        #expect(Set(step.arrays.keys) == Set(arrays.keys))
        for (name, raw) in arrays {
            let want = try #require(raw as? [Any])
            let got = try #require(step.arrays[name])
            #expect(got.count == want.count, "\(name) length")
            for (i, w) in want.enumerated() {
                if let v = w as? Double {
                    #expect(abs(Double(got[i]) - v) <= 1e-3 * max(1, abs(v)), "\(name)[\(i)]")
                } else {
                    #expect(got[i].isNaN, "\(name)[\(i)] nodata")
                }
            }
        }
        let h = step.header
        #expect(h.model == "ecmwf")
        #expect(h.step == 12)
        #expect(h.europe.nLat == 3 && h.europe.nLon == 4)
        #expect(h.wide.nLat == 4 && h.wide.nLon == 6)
        #expect(h.centres.count == 2)
        #expect(h.centres.contains { $0.outside })
        #expect(h.towers.count == 1)
        #expect(h.fronts?.status == "ok")
    }

    @Test func rejectsABadFile() throws {
        let good = try fixture()
        var badMagic = [UInt8](good)
        badMagic[0] = 0x42
        #expect(throws: A3DFormatError.self) { try A3DDecoder.decode(Data(badMagic)) }
        #expect(throws: A3DFormatError.self) { try A3DDecoder.decode(good.prefix(40)) }
        #expect(throws: A3DFormatError.self) { try A3DDecoder.decode(Data()) }
    }

    @Test func rejectsAnArraySpecThatDoesNotMatchTheBuffer() throws {
        // Forge the header in place (same length): an array claims a dtype it is not.
        var bytes = [UInt8](try fixture())
        let headerLen = Int(bytes[4]) | Int(bytes[5]) << 8 | Int(bytes[6]) << 16 | Int(bytes[7]) << 24
        var header = String(decoding: bytes[8..<(8 + headerLen)], as: UTF8.self)
        let range = try #require(header.range(of: "\"uint8\""))
        header.replaceSubrange(range, with: "\"int16\"")
        let forged = Array(header.utf8)
        try #require(forged.count == headerLen)
        bytes.replaceSubrange(8..<(8 + headerLen), with: forged)
        #expect(throws: A3DFormatError.self) { try A3DDecoder.decode(Data(bytes)) }
    }

    // MARK: Step data and geometry

    @Test func stepDataSamplesAndProjects() throws {
        let s = try A3DStepData(try A3DDecoder.decode(try fixture()))
        #expect(s.levels == [925, 850, 700])
        #expect(!s.mslAt(45.5, 1.5).isNaN)
        #expect(!s.mslAt(44.2, -0.8).isNaN) // wide frame only
        #expect(a3dBilinear(s.msl, s.grid, 30, 0).isNaN)
        #expect(abs(A3DProjection.px(11)) < 1e-9 && abs(A3DProjection.pz(47)) < 1e-9)
        #expect(abs(A3DProjection.lonOf(A3DProjection.px(3.5)) - 3.5) < 1e-9)
    }

    @Test func presetsFindTheLowAndTheFront() throws {
        let s = try A3DStepData(try A3DDecoder.decode(try fixture()))
        let names = a3dPresets(s, current: .overview).map(\.0)
        #expect(names == [.overview, .lowestLow, .longestFront])
        #expect(a3dLowestLow(s.header.centres)?.mslHpa == 989)
    }

    @Test func builderDrawsEveryLayerWithFiniteGeometry() throws {
        let s = try A3DStepData(try A3DDecoder.decode(try fixture()))
        var settings = A3DSettings()
        settings.layers = Set(A3DLayer.allCases)
        let dot = A3DAirportDot(icao: "ZZAA", lat: 46, lon: 1, category: "IFR", ceilingFt: 600, visibilityM: 3000)
        let built = A3DSceneBuilder(s, settings: settings, basemap: nil, dots: [dot]).build()
        let layers = Set(built.batches.map(\.layer))
        for want in ["base", "isobars", "fronts", "clouds", "cells", "convection", "freezing", "m10", "precip", "airports"] {
            #expect(layers.contains(want), "\(want)")
        }
        #expect(built.puffCount > 0)
        #expect(built.labels.contains { $0.text.hasPrefix("CB FL") })
        for b in built.batches {
            #expect(b.positions.allSatisfy { $0.isFinite }, "\(b.layer)")
            #expect(b.colors.count == b.vertexCount * 4, "\(b.layer)")
            if let idx = b.indices { #expect(idx.allSatisfy { Int($0) < b.vertexCount }, "\(b.layer)") }
        }
        let wind = A3DWind(40)
        wind.set(s, level: 850, heightAt: built.heightAt)
        #expect(wind.active)
    }

    // MARK: Choice, links, legend

    @Test func choosesTheNewestRunAtTheValidTime() throws {
        let older = Atmos3DRun(model: "ecmwf", initTime: "2026-12-12T00:00:00Z", steps: [
            Atmos3DStepEntry(hour: 12, valid: "2026-12-12T12:00:00Z"),
        ])
        let newer = Atmos3DRun(model: "ecmwf", initTime: "2026-12-12T06:00:00Z", steps: [
            Atmos3DStepEntry(hour: 6, valid: "2026-12-12T12:00:00Z"),
        ])
        let m = Atmos3DManifest(model: "ecmwf", runs: [older, newer])
        let valid = try #require(A3DTime.ms("2026-12-12T12:00:00Z"))
        guard case .step(let run, let entry) = Atmos3DChooser.atValid(m, validMs: valid) else {
            Issue.record("no step")
            return
        }
        #expect(run.initTime == newer.initTime && entry.hour == 6)
        if case .step = Atmos3DChooser.atValid(m, validMs: valid + 3_600_000) { Issue.record("a neighbouring hour was drawn") }
    }

    @Test func plusZeroUsesAnOlderRunAtTheSameHour() throws {
        let older = Atmos3DRun(model: "ecmwf", initTime: "2026-12-12T00:00:00Z", steps: [
            Atmos3DStepEntry(hour: 0, valid: "2026-12-12T00:00:00Z"),
            Atmos3DStepEntry(hour: 6, valid: "2026-12-12T06:00:00Z"),
        ])
        let newer = Atmos3DRun(model: "ecmwf", initTime: "2026-12-12T06:00:00Z", steps: [
            Atmos3DStepEntry(hour: 0, valid: "2026-12-12T06:00:00Z"),
            Atmos3DStepEntry(hour: 3, valid: "2026-12-12T09:00:00Z"),
        ])
        let m = Atmos3DManifest(model: "ecmwf", runs: [older, newer])
        let six = try #require(A3DTime.ms("2026-12-12T06:00:00Z"))
        guard case .step(let run, let entry) = Atmos3DChooser.atValid(m, validMs: six) else {
            Issue.record("no step")
            return
        }
        #expect(run.initTime == older.initTime && entry.hour == 6)
        // Only +0 h covers it: that run's first later step.
        let zero = try #require(A3DTime.ms("2026-12-12T00:00:00Z"))
        guard case .step(_, let first) = Atmos3DChooser.atValid(m, validMs: zero) else {
            Issue.record("no step")
            return
        }
        #expect(first.hour == 6)
    }

    @Test func parsesASynopticLinkInThreeDMode() {
        let q = ["syn.mode": "3d", "syn.model": "icon", "syn.hour": "9", "syn.l3d": "-fronts,icing", "syn.vex": "120"]
        let link = Atmos3DLink.from { q[$0] }
        #expect(link?.model == "icon")
        #expect(link?.hour == 9)
        #expect(link?.settings.on(.fronts) == false)
        #expect(link?.settings.on(.icing) == true)
        #expect(link?.settings.vex == 120)
        #expect(Atmos3DLink.from { ["syn.mode": "2d"][$0] } == nil)
        // The pending-navigation store keeps it whole.
        #expect(link.flatMap { Atmos3DLink(token: $0.token) } == link)
    }

    @Test func legendAndAirportTip() throws {
        let step = try A3DDecoder.decode(try fixture())
        let rows = A3DLegend.runDetails(step.header, settings: A3DSettings(), puffs: 1234, airportCount: 3,
                                        airportNote: nil, airportSlot: nil, fps: nil)
        #expect(rows.first == "ECMWF run Sat 12 Dec 00Z · valid Sat 12 Dec 12Z (+12 h)")
        #expect(rows.contains("1,234 cloud cells ≥ 50 %"))
        #expect(A3DLegend.items(step.header, A3DSettings()).count == 11)
        let dot = A3DAirportDot(icao: "ZZAA", lat: 46, lon: 1, category: "MVFR", ceilingFt: 1100, visibilityM: 6000)
        #expect(A3DLegend.airportTip(dot) == "ZZAA · MVFR · ceiling 1,100 ft · vis 6 km (ECMWF)")
        #expect(A3DLegend.airportTip(dot, borrowedHour: 18).hasSuffix("(ECMWF 18Z)"))
    }

    @Test func airportSlotIsTheNearestEcmwfHourWithinSixHours() {
        let now = A3DTime.ms("2026-12-12T08:00:00Z")!
        let days = [A3DLegend.DayEntry(day: 0, available: true, hours: [6, 12, 18], models: ["ecmwf", "gfs"])]
        #expect(A3DLegend.nearestMapSlot(validMs: A3DTime.ms("2026-12-12T13:00:00Z")!, nowMs: now, days: days)
            == .slot(day: 0, hour: 12, slotMs: A3DTime.ms("2026-12-12T12:00:00Z")!))
        if case .slot = A3DLegend.nearestMapSlot(validMs: A3DTime.ms("2026-12-13T08:00:00Z")!, nowMs: now, days: days) {
            Issue.record("a slot more than 6 h away was used")
        }
    }
}
