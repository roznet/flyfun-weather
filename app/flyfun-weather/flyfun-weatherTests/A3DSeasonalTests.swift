//
//  A3DSeasonalTests.swift
//  flyfun-weatherTests
//
//  #1111 — the seasonal visitor's pure rules (day gate, level, flight) and model, the same cases
//  as the web's atmos3d-seasonal.test.ts and the Android A3DSeasonalTest.kt.
//

import Testing
import Foundation
@testable import flyfun_weather

@Suite struct A3DSeasonalTests {
    private let g = A3DGrid(lat0: 35, lon0: -17.5, dlat: 0.25, dlon: 0.25, nlat: 99, nlon: 229)
    private func field(_ v: Float) -> [Float] { Array(repeating: v, count: g.nlat * g.nlon) }

    private func step(valid: String) throws -> A3DStepData {
        let data = try Data(contentsOf: Atmos3DTests.fixtureDir.appendingPathComponent("step.a3d"))
        let raw = try A3DDecoder.decode(data)
        let h = raw.header
        return try A3DStepData(A3DStep(header: h.withValid(valid), arrays: raw.arrays))
    }

    @Test func fliesOnly24And25DecemberUtc() {
        #expect(A3DSeasonalPath.isDay("2026-12-24T00:00:00Z"))
        #expect(A3DSeasonalPath.isDay("2026-12-25T21:00:00Z"))
        #expect(!A3DSeasonalPath.isDay("2026-12-23T21:00:00Z"))
        #expect(!A3DSeasonalPath.isDay("2026-12-26T00:00:00Z"))
        #expect(!A3DSeasonalPath.isDay("2026-11-24T12:00:00Z"))
        #expect(!A3DSeasonalPath.isDay(nil))
        #expect(!A3DSeasonalPath.isDay("not a date"))
    }

    @Test func rides300OrTheHighestWindLevel() {
        #expect(A3DSeasonalPath.pickLevel([925, 850, 300, 250]) == 300)
        #expect(A3DSeasonalPath.pickLevel([925, 850, 500]) == 500)
        #expect(A3DSeasonalPath.pickLevel([Int]()) == nil)
    }

    @Test func driftsWithTheWind() {
        var s = A3DSeasonalPath.start(g)
        let lon0 = s.lon
        A3DSeasonalPath.step(&s, g, u: field(60), v: field(0), dt: 1) { 0.5 }
        #expect(s.lon > lon0 + 0.5)
        #expect(s.track > 0)
    }

    @Test func staysInTheLatticeInAGaleAndComesBack() {
        var s = A3DSeasonalPath.start(g)
        var rng = A3DSeededRandom(seed: 7)
        let u = field(90), v = field(-40)
        var inner = 0
        for _ in 0..<20_000 {
            A3DSeasonalPath.step(&s, g, u: u, v: v, dt: 0.03) { rng.nextDouble() }
            #expect(s.lat >= g.lat0 && s.lat <= g.latMax && s.lon >= g.lon0 && s.lon <= g.lonMax)
            if s.lon < g.lonMax - A3DSeasonalPath.edgeDeg && s.lat > g.lat0 + A3DSeasonalPath.edgeDeg { inner += 1 }
        }
        #expect(inner > 5_000)
    }

    @Test func keepsFlyingWithoutWindData() {
        var s = A3DSeasonalPath.start(g)
        let nan = field(.nan)
        let before = s
        for _ in 0..<50 { A3DSeasonalPath.step(&s, g, u: nan, v: nan, dt: 0.05) { 0.5 } }
        #expect(s.lat.isFinite && s.lon.isFinite)
        #expect(hypot(s.lat - before.lat, s.lon - before.lon) > 0)
    }

    @Test func modelIsActiveOnItsDaysAndStillWithReducedMotion() throws {
        let live = A3DSeasonal(reducedMotion: false)
        #expect(live.mesh.indices!.allSatisfy { Int($0) < live.mesh.vertexCount })
        live.set(try step(valid: "2026-12-20T12:00:00Z")) { _, _, m in m / 1000 }
        #expect(!live.active)
        #expect(!live.step(0.1))
        live.set(try step(valid: "2026-12-24T12:00:00Z")) { _, _, m in m / 1000 }
        #expect(live.active && live.moving)
        let p0 = live.mesh.positions
        for _ in 0..<20 { live.step(0.05) }
        #expect(live.mesh.positions != p0)
        #expect(live.mesh.positions.allSatisfy { $0.isFinite })

        let still = A3DSeasonal(reducedMotion: true)
        still.set(try step(valid: "2026-12-25T06:00:00Z")) { _, _, m in m / 1000 }
        #expect(still.active && !still.moving)
        let q0 = still.mesh.positions
        #expect(!still.step(0.05))
        #expect(still.mesh.positions == q0)
    }
}

private extension A3DHeader {
    /// The same header at another valid time.
    func withValid(_ v: String) -> A3DHeader {
        A3DHeader(
            format: format, model: model, initTime: initTime, valid: v, step: step, europe: europe, wide: wide,
            levels: levels, windLevels: windLevels, frontLevels: frontLevels, centres: centres, towers: towers,
            fronts: fronts, rules: rules, provenance: provenance, arrays: arrays
        )
    }
}
