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

    @Test func fliesAtASteadyPaceAlongItsHeading() {
        var s = A3DSeasonalPath.start(g)
        let lon0 = s.lon
        A3DSeasonalPath.step(&s, g, dt: 1) { 0.5 } // heading east, no wander
        #expect(s.lon > lon0 + 0.5)
        #expect(s.track > 0)
    }

    @Test func neverLeavesTheLatticeRoamsAndNeverFlickersAtAnEdge() {
        var s = A3DSeasonalPath.start(g)
        var rng = A3DSeededRandom(seed: 7)
        var inner = 0, pinned = 0, flips = 0, outside = 0
        var minLon = s.lon, maxLon = s.lon
        for _ in 0..<20_000 {
            let before = s.track
            A3DSeasonalPath.step(&s, g, dt: 1.0 / 60) { rng.nextDouble() }
            if s.lat < g.lat0 || s.lat > g.latMax || s.lon < g.lon0 || s.lon > g.lonMax { outside += 1 }
            let e = A3DSeasonalPath.edgeness(g, s.lat, s.lon)
            if e < 0.5 { inner += 1 }
            if e > 0.9 { pinned += 1 }
            if abs(A3DSeasonalPath.angleTo(before, s.track)) > 0.2 { flips += 1 }
            minLon = min(minLon, s.lon); maxLon = max(maxLon, s.lon)
        }
        #expect(outside == 0)
        #expect(inner > 15_000)
        #expect(pinned < 1_000)
        #expect(flips == 0)
        #expect(maxLon - minLon > 20)
    }

    @Test func cruisesAboveTheHighestCloudLevelAndEveryTowerTop() {
        let gh: [Float] = [11800, .nan, 12350, 11900]
        let c = A3DSeasonalPath.clearanceM
        #expect(A3DSeasonalPath.cruiseM(topGh: gh, towerTops: [9000, 10500]) == 12350 + c)
        #expect(A3DSeasonalPath.cruiseM(topGh: gh, towerTops: [13600, .nan]) == 13600 + c)
        #expect(A3DSeasonalPath.cruiseM(topGh: nil, towerTops: []) == A3DSeasonalPath.fallbackM + c)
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
            levels: levels, windLevels: windLevels, frontLevels: frontLevels, cloudLevels: cloudLevels,
            centres: centres, towers: towers,
            fronts: fronts, rules: rules, provenance: provenance, arrays: arrays
        )
    }
}
