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

    /// Falling precipitation (#1099): the same drops as the web's `precipDrops` on the shared
    /// fixture, flat paper (dip and terrain off), vex 60 (web tests/unit/atmos3d-precip.test.ts).
    @Test func precipDropsMatchTheWeb() throws {
        let s = try A3DStepData(try A3DDecoder.decode(try fixture()))
        var settings = A3DSettings()
        settings.layers.remove(.dip)
        settings.layers.remove(.terrain)
        settings.vex = 60
        let built = A3DSceneBuilder(s, settings: settings, basemap: nil, dots: []).build()
        let precip = built.batches.filter { $0.layer == "precip" }
        #expect(built.dropCount == 24)
        #expect(precip.map { $0.vertexCount }.reduce(0, +) == 48)
        let steady = try #require(precip.first { $0.fallSway == 0 })
        #expect(steady.vertexCount == 12)
        let want: [Float] = [2.325, 0.5764, 4.5, 0, 2.325, 0.5764, 4.5, 1.1625]
        let fall = try #require(steady.fall)
        for (k, w) in want.enumerated() { #expect(abs(fall[k] - w) < 1e-3, "fall[\(k)]") }
        let spans = precip.flatMap { b in stride(from: 0, to: b.fall!.count, by: 4).map { Double(b.fall![$0]) } }
        #expect(abs(spans.reduce(0, +) - 178.2) < 1e-2)
        for b in precip {
            #expect(b.fall!.count == b.vertexCount * 4)
            #expect(b.positions.allSatisfy { $0.isFinite })
        }
        #expect(A3DStyle.dropsPerCell(0.4) == 0 && A3DStyle.dropsPerCell(2.5) == 6 && A3DStyle.dropsPerCell(12) == 12)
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

    /// #1100: the server's cloud shade greys puffs; levels or cells without it keep the height rule.
    @Test func cloudShadeGreysPuffsFromTheServer() throws {
        let step = try A3DDecoder.decode(try fixture())
        let s = try A3DStepData(step)
        #expect(s.shade.map { $0 != nil } == [true, true, false])
        #expect(abs(A3DStyle.puffGrey(s.shade[0], 0, 500) - A3DStyle.shadeGreyLit) < 1e-5)
        #expect(abs(A3DStyle.puffGrey(s.shade[0], 11, 500) - A3DStyle.shadeGreyDark) < 1e-5)
        #expect(abs(A3DStyle.puffGrey(s.shade[2], 0, 9000) - 1) < 1e-5)
        #expect(abs(A3DStyle.puffGrey(s.shade[1], 11, 0) - 0.76) < 1e-5)
        let puff = { (h: A3DHeader?) in A3DLegend.items(h, A3DSettings()).first { $0.title == "Cloud puff" }?.text ?? "" }
        #expect(puff(step.header).contains("Grey: darker the more cloud water"))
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

    // MARK: Route (#1089), on the fixture the web and Android also read

    private struct RouteFixture: Decodable {
        struct At: Decodable { let lat: Double; let lon: Double; let alt_ft: Double }
        struct Position: Decodable { let t: Double; let at: At? }
        struct Step: Decodable { let `init`: String; let target: String; let stride: Int; let max: Int; let hour: Int? }
        struct Aircraft: Decodable { let valid: String; let text: String }
        struct DepartureCase: Decodable { let departure: String; let `init`: String?; let hour: Int? }
        struct Departure: Decodable { let manifest: Atmos3DManifest; let cases: [DepartureCase] }
        let route: A3DRoute3D
        let positions: [Position]
        let steps: [Step]
        let aircraft: [Aircraft]
        let departure: Departure
    }

    private func routeFixture() throws -> RouteFixture {
        let data = try Data(contentsOf: Self.fixtureDir.appendingPathComponent("route.json"))
        return try JSONDecoder().decode(RouteFixture.self, from: data)
    }

    @Test func routePlacesTheAircraftWhereTheServerPathIsAtThatTime() throws {
        let f = try routeFixture()
        #expect(f.route.samples.count > 1 && f.route.origin == "ZZAA" && f.route.destination == "ZZBB")
        #expect(!f.positions.isEmpty)
        for p in f.positions {
            let got = A3DRoute.positionAt(f.route, p.t)
            guard let at = p.at else {
                #expect(got == nil, "t=\(p.t)")
                continue
            }
            let g = try #require(got, "t=\(p.t)")
            #expect(abs(g.lat - at.lat) < 1e-6 && abs(g.lon - at.lon) < 1e-6, "t=\(p.t)")
            #expect(abs(g.altFt - at.alt_ft) < 1e-3, "t=\(p.t)")
        }
    }

    @Test func routeOpensOnTheStepNearestDepartureTiesEarlier() throws {
        let f = try routeFixture()
        #expect(!f.steps.isEmpty)
        for s in f.steps {
            let got = A3DRoute.nearestStepHour(
                initMs: try #require(A3DTime.ms(s.`init`)), targetMs: try #require(A3DTime.ms(s.target)), stride: s.stride, maxH: s.max)
            #expect(got == s.hour, "\(s.target)")
        }
        // On a manifest: the newest run's step nearest the departure, ties earlier.
        let run = Atmos3DRun(model: "ecmwf", initTime: "2026-12-15T00:00:00Z", steps: (0...39).map {
            Atmos3DStepEntry(hour: $0 * 3, valid: A3DTime.iso(A3DTime.ms("2026-12-15T00:00:00Z")! + Int64($0 * 3) * 3_600_000))
        })
        let m = Atmos3DManifest(model: "ecmwf", runs: [run])
        guard case .step(_, let e) = Atmos3DChooser.nearDeparture(m, departureMs: A3DTime.ms("2026-12-15T10:30:00Z")!) else {
            Issue.record("no step")
            return
        }
        #expect(e.hour == 9)
        #expect(Atmos3DChooser.nearDeparture(m, departureMs: A3DTime.ms("2026-12-25T00:00:00Z")!) == nil)
    }

    @Test func routeSaysWhereTheAircraftIs() throws {
        let f = try routeFixture()
        #expect(!f.aircraft.isEmpty)
        for a in f.aircraft {
            #expect(A3DRoute.aircraftText(f.route, sceneValidMs: try #require(A3DTime.ms(a.valid))) == a.text)
        }
        #expect(A3DRoute.chipText(f.route, sceneValid: "2026-12-15T10:15:00Z") == "scene 10:15Z · aircraft at +0:15")
        let empty = A3DRoute3D(origin: "ZZAA", destination: "ZZBB", departureTime: "2026-12-15T10:00:00Z", samples: [],
                               note: "no flight path")
        #expect(A3DRoute.chipText(empty, sceneValid: "2026-12-15T10:15:00Z") == "no flight path")
    }

    /// #1142: the run and step the server counts as covered, on every kept run (past flights).
    @Test func routeOpensOnTheKeptRunTheServerCountsAsCovered() throws {
        let f = try routeFixture()
        #expect(f.departure.cases.count > 5)
        for c in f.departure.cases {
            let got = Atmos3DChooser.nearDeparture(f.departure.manifest, departureMs: try #require(A3DTime.ms(c.departure)))
            switch got {
            case .step(let run, let e)?:
                #expect(run.initTime == c.`init` && e.hour == c.hour, "\(c.departure)")
            default:
                #expect(c.`init` == nil && c.hour == nil, "\(c.departure)")
            }
        }
    }

    @Test func routeReadsKeptCoverageBeforeTheOldField() throws {
        let base = #""origin":"ZZAA","destination":"ZZBB","departure_time":"2026-12-15T10:00:00Z","samples":[[50,1,0,0,0],[50.5,1.5,3000,1800,40]],"note":null"#
        let past = try JSONDecoder().decode(A3DRoute3D.self, from: Data(
            "{\(base),\"atmos3d_covered\":false,\"atmos3d_kept_covered\":true,\"atmos3d_note\":\"Update the app\"}".utf8))
        #expect(past.atmos3dKeptCovered == true && past.uncoveredNote == nil)
        let gone = try JSONDecoder().decode(A3DRoute3D.self, from: Data(
            "{\(base),\"atmos3d_covered\":false,\"atmos3d_kept_covered\":false,\"atmos3d_note\":\"no longer kept\"}".utf8))
        #expect(gone.uncoveredNote == "no longer kept")
    }

    @Test func routeDecodesThe3DCoverageAndTreatsItsAbsenceAsCovered() throws {
        let base = #""origin":"ZZAA","destination":"ZZBB","departure_time":"2026-12-15T10:00:00Z","samples":[[50,1,0,0,0],[50.5,1.5,3000,1800,40]],"note":null"#
        let plain = try JSONDecoder().decode(A3DRoute3D.self, from: Data("{\(base)}".utf8))
        #expect(plain.atmos3dCovered == nil && plain.atmos3dNote == nil && plain.uncoveredNote == nil)
        let covered = try JSONDecoder().decode(
            A3DRoute3D.self, from: Data("{\(base),\"atmos3d_covered\":true,\"atmos3d_note\":null}".utf8))
        #expect(covered.atmos3dCovered == true && covered.uncoveredNote == nil)
        let note = "3D weather is kept for 2 days: this flight's is no longer available."
        let old = try JSONDecoder().decode(
            A3DRoute3D.self, from: Data("{\(base),\"atmos3d_covered\":false,\"atmos3d_note\":\"\(note)\"}".utf8))
        #expect(old.atmos3dCovered == false && old.atmos3dNote == note && old.uncoveredNote == note)
    }

    @Test func routeChipShowsTheNoteWhenNo3DRunCoversTheFlight() throws {
        let f = try routeFixture()
        let note = "3D weather is kept for 2 days: this flight's is no longer available."
        let old = A3DRoute3D(origin: "ZZAA", destination: "ZZBB", departureTime: f.route.departureTime,
                             samples: f.route.samples, atmos3dCovered: false, atmos3dNote: note)
        #expect(A3DRoute.chipText(old, sceneValid: "2026-12-15T10:15:00Z") == note)
        let noNote = A3DRoute3D(origin: "ZZAA", destination: "ZZBB", departureTime: f.route.departureTime,
                                samples: f.route.samples, atmos3dCovered: false)
        #expect(A3DRoute.chipText(noNote, sceneValid: nil) == "3D weather for this flight is no longer available")
        // Covered (or unknown): the aircraft text, as before.
        let fresh = A3DRoute3D(origin: "ZZAA", destination: "ZZBB", departureTime: f.route.departureTime,
                               samples: f.route.samples, atmos3dCovered: true)
        #expect(A3DRoute.chipText(fresh, sceneValid: "2026-12-15T10:15:00Z") == "scene 10:15Z · aircraft at +0:15")
        // No path still says why there is none.
        let empty = A3DRoute3D(origin: "ZZAA", destination: "ZZBB", departureTime: f.route.departureTime, samples: [],
                               note: "no flight path", atmos3dCovered: false, atmos3dNote: note)
        #expect(A3DRoute.chipText(empty, sceneValid: nil) == "no flight path")
    }

    @Test func routeFadesSamplesMoreThanNinetyMinutesFromTheScene() {
        #expect(A3DRoute.nearSceneTime(0, 5400))
        #expect(!A3DRoute.nearSceneTime(0, 5401))
        #expect(A3DRoute.nearSceneTime(100, nil))
    }

    @Test func routeCamerasFrameAShortRouteAsTwoHundredFiftyNm() throws {
        let f = try routeFixture()
        let p = A3DProjection.self
        let a = try #require(f.route.samples.first), b = try #require(f.route.samples.last)
        let aspect = 1.6
        let o = A3DRoute.orbits(p.px(a.lon), p.pz(a.lat), p.px(b.lon), p.pz(b.lat), yLo: 0, yHi: 2, aspect: aspect)
        let width = 2 * o.side.r * tan(A3DOrbit.fovDeg * Double.pi / 360) * aspect
        #expect(abs(width * A3DRoute.frameFraction * A3DProjection.kmPerUnit - A3DRoute.minFrameNm * 1.852) < 1e-3)
        #expect(abs(90 - o.side.ph * 180 / Double.pi - A3DRoute.sideElevationDeg) < 1e-6)
        #expect(o.above.ph < o.side.ph)
        // Eastbound: the camera sits south of the route (+z), so departure is on the left.
        #expect(o.side.position.z > o.side.tz)
        // A long route is framed by its own length.
        let long = A3DRoute.orbits(0, 0, 60, 0, yLo: 0, yHi: 5, aspect: 1.6).side
        let w = 2 * long.r * tan(A3DOrbit.fovDeg * Double.pi / 360) * 1.6
        #expect(abs(w * A3DRoute.frameFraction - 60) < 1e-6)
    }

    @Test func routeBatchesBuildWithAnXrayCopyAndTheAircraft() throws {
        let s = try A3DStepData(try A3DDecoder.decode(try fixture()))
        let f = try routeFixture()
        // Depart 10 min before the step's valid time, so the aircraft is in the scene.
        let validMs = try #require(A3DTime.ms(s.header.valid))
        let r = A3DRoute3D(origin: f.route.origin, destination: f.route.destination,
                           departureTime: A3DTime.iso(validMs - 600_000), samples: f.route.samples)
        let built = A3DSceneBuilder(s, settings: A3DSettings(), basemap: nil, dots: [], route: r, aspect: 0.5).build()
        let route = built.batches.filter { $0.layer == "route" }
        #expect(!route.isEmpty)
        #expect(built.routeFrame != nil)
        #expect(route.contains { !$0.depthTest && $0.primitive == .triangles })
        #expect(route.contains { $0.primitive == .lines })
        // The aircraft sphere: an opaque white batch.
        #expect(route.contains { !$0.transparent && $0.colors.first == 1 && $0.colors[1] == 1 })
        for b in route {
            #expect(b.vertexCount > 0)
            #expect(b.positions.allSatisfy { $0.isFinite })
            #expect(b.colors.count == b.vertexCount * 4)
            if let idx = b.indices { #expect(idx.allSatisfy { Int($0) < b.vertexCount }) }
        }
        let names = a3dPresets(s, current: .overview, routeFrame: built.routeFrame, aspect: 0.5).map(\.0)
        #expect(names.contains(.routeSide) && names.contains(.routeAbove))
        // No route: no route batches, no route presets.
        let plain = A3DSceneBuilder(s, settings: A3DSettings(), basemap: nil, dots: []).build()
        #expect(!plain.batches.contains { $0.layer == "route" } && plain.routeFrame == nil)
    }

    @Test func parsesARouteLinkWithTheDipOffByDefault() {
        let q = ["syn.mode": "3d", "syn.route": "zz-flight/2026-12-15T08:00:00+00:00"]
        let link = Atmos3DLink.from { q[$0] }
        #expect(link?.route == A3DRouteRef(flightId: "zz-flight", packTimestamp: "2026-12-15T08:00:00+00:00"))
        #expect(link?.settings.on(.dip) == false)
        #expect(link.flatMap { Atmos3DLink(token: $0.token) } == link)
        let withDip = Atmos3DLink.from { (q.merging(["syn.l3d": "dip"]) { a, _ in a })[$0] }
        #expect(withDip?.settings.on(.dip) == true)
        #expect(Atmos3DLink.from { ["syn.mode": "3d"][$0] }?.settings.on(.dip) == true)
    }
}
