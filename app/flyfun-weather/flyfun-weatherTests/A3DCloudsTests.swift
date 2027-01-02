//
//  A3DCloudsTests.swift
//  flyfun-weatherTests
//
//  #1162 — cloud puffs: the extra cloud levels, lifting off the model ground and merging over the
//  cap give the same puffs as the web (`web/tests/fixtures/atmos3d/puffs.expected.json`, written by
//  the web's `atmos3d-clouds.test.ts`) and as Android.
//

import Testing
import Foundation
@testable import flyfun_weather

@Suite struct A3DCloudsTests {
    private func step() throws -> A3DStepData {
        let data = try Data(contentsOf: Atmos3DTests.fixtureDir.appendingPathComponent("step.a3d"))
        return try A3DStepData(try A3DDecoder.decode(data))
    }

    @Test func drawsTheHeaderCloudLevelsWithLevelsBottomUp() throws {
        let s = try step()
        #expect(s.levels == [925, 850, 700])
        #expect(s.cloudLevels == [925, 850, 800, 700])
        #expect(s.header.cloudLevels == [800])
    }

    @Test func liftsTheBuriedCellAndCountsEveryCloudCell() throws {
        let s = try step()
        let d = A3DClouds.candidates(s, cloudMin: 30)
        #expect(d.filter { $0.l == s.cloudLevels.count }.count == 1)
        let cells = s.cloudCc.reduce(0) { $0 + $1.filter { $0 >= 30 }.count }
        #expect(d.reduce(0) { $0 + $1.w } == cells)
        for c in d where !s.zs![c.i * s.grid.nlon + c.j].isNaN {
            #expect(c.jh >= Double(s.zs![c.i * s.grid.nlon + c.j]) + A3DCloudRules.groundClearanceM - 1e-9)
        }
    }

    @Test func matchesTheWebPuffs() throws {
        let data = try Data(contentsOf: Atmos3DTests.fixtureDir.appendingPathComponent("puffs.expected.json"))
        let cases = try #require(try JSONSerialization.jsonObject(with: data) as? [[String: Any]])
        let s = try step()
        #expect(cases.count == 4)
        for c in cases {
            let cloudMin = try #require(c["cloudMin"] as? Double), max = try #require(c["max"] as? Int)
            let blocks = try #require(c["blocks"] as? [String: Int])
            let want = try #require(c["puffs"] as? [[Double]])
            let got = A3DClouds.puffs(s, cloudMin: Float(cloudMin), max: max)
            #expect(got.blocks.low == blocks["low"] && got.blocks.high == blocks["high"], "blocks \(max)")
            #expect(got.cellCount == c["cellCount"] as? Int)
            #expect(got.count == want.count, "count \(cloudMin) \(max)")
            for (k, w) in want.enumerated() where k < got.count {
                let row = [got.at[k * 3], got.at[k * 3 + 1], got.at[k * 3 + 2], got.cover[k], got.grey[k], got.span[k],
                           got.box[k * 4 + 2], got.box[k * 4 + 3]]
                for (x, y) in zip(row, w) { #expect(abs(x - y) <= 2e-4 * Swift.max(1, abs(y)), "puff \(k) of \(max)") }
            }
        }
    }
}
