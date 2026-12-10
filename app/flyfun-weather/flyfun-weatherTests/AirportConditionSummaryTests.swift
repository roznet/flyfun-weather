//
//  AirportConditionSummaryTests.swift
//  flyfun-weatherTests
//
//  #1068 — the departure/arrival condition card's summary line follows the
//  briefing's worst/majority aggregation exactly like the web's
//  `computeSummaryCondition`, pinned to the same shared vectors as the web and
//  the server (tests/fixtures/consensus_vectors.json), and renders the web's
//  ceiling / visibility / runway-component text.
//

import Testing
import Foundation
@testable import flyfun_weather

private typealias S = AirportConditionSummary

private func cond(_ model: String, _ cat: String, ceil: Int? = nil, visM: Double? = nil,
                  visSm: Double? = nil, wind: Double? = nil, dir: Double? = nil,
                  gust: Double? = nil, rwy: RunwayWind? = nil) -> AirportModelCondition {
    AirportModelCondition(model: model, flightCategory: cat, ceilingFt: ceil, visibilityM: visM,
                          visibilitySm: visSm, windSpeedKt: wind, windDirectionDeg: dir,
                          windGustKt: gust, bestRunway: rwy, allRunways: [])
}

private func rwy(_ id: String, heading: Double, xw: Double, hw: Double) -> RunwayWind {
    RunwayWind(runwayId: id, headingDeg: heading, crosswindKt: xw, headwindKt: hw)
}

struct AirportConditionSummaryTests {

    nonisolated static let vectorsURL = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().appendingPathComponent("tests/fixtures/consensus_vectors.json")

    // MARK: Shared vectors

    @Test func matchesSharedConsensusVectors() throws {
        let data = try Data(contentsOf: Self.vectorsURL)
        let root = try #require(try JSONSerialization.jsonObject(with: data) as? [String: Any])
        let cases = try #require(root["cases"] as? [[String: Any]])
        #expect(!cases.isEmpty)
        for c in cases {
            let name = c["name"] as? String ?? "?"
            // JSONSerialization keeps key order unspecified; the vectors' outcomes
            // don't depend on model order (ties resolve on value, not position).
            let models = try #require(c["models"] as? [String: [String: Any]])
            let conds = models.sorted { $0.key < $1.key }.map { key, f in
                cond(key, f["flight_category"] as! String,
                     ceil: (f["ceiling_ft"] as? NSNumber)?.intValue,
                     visM: (f["visibility_m"] as? NSNumber)?.doubleValue,
                     wind: (f["wind_speed_kt"] as? NSNumber)?.doubleValue)
            }
            let expected = try #require(c["expected"] as? [String: [String: Any]])
            for mode in ["worst", "majority"] {
                let e = try #require(expected[mode])
                let s = try #require(S.summarize(conds, aggregation: mode))
                #expect(s.flightCategory == e["flight_category"] as? String, "\(mode): \(name)")
                #expect(abs(s.ceilingFt! - (e["ceiling_ft"] as! NSNumber).doubleValue) < 1e-4, "\(mode): \(name)")
                #expect(abs(s.visibilityM! - (e["visibility_m"] as! NSNumber).doubleValue) < 1e-4, "\(mode): \(name)")
                #expect(abs(s.windSpeedKt! - (e["wind_speed_kt"] as! NSNumber).doubleValue) < 1e-4, "\(mode): \(name)")
            }
        }
    }

    // MARK: Aggregation

    @Test func majorityAndWorstDisagreeLikeTheWebCard() throws {
        // The reported EHSE case: two VFR, one MVFR.
        let r24 = rwy("24", heading: 240, xw: 10, hw: 6)
        let conds = [
            cond("ecmwf", "VFR", visM: 20000, wind: 11, dir: 305, gust: 22, rwy: r24),
            cond("gfs", "MVFR", ceil: 2500, visM: 9000, wind: 14, dir: 308, gust: 21, rwy: r24),
            cond("icon", "VFR", visM: 20000, wind: 9, dir: 289, gust: 18, rwy: r24),
        ]
        let majority = try #require(S.summarize(conds, aggregation: "majority"))
        #expect(majority.flightCategory == "VFR")
        #expect(majority.ceilingFt == nil)         // both VFR models are clear
        #expect(majority.windSpeedKt == 10)        // median of 11 and 9
        #expect(majority.windDirectionDeg == 305)  // tie → earliest model (ecmwf)

        let worst = try #require(S.summarize(conds, aggregation: "worst"))
        #expect(worst.flightCategory == "MVFR")
        #expect(worst.ceilingFt == 2500)
        #expect(worst.visibilityM == 9000)
        #expect(worst.windSpeedKt == 14)
        #expect(worst.windDirectionDeg == 308)
    }

    @Test func unknownAggregationFallsBackToMajorityAsTheWebDefault() throws {
        let conds = [cond("a", "VFR"), cond("b", "VFR"), cond("c", "IFR")]
        #expect(S.summarize(conds, aggregation: "")?.flightCategory == "VFR")
        #expect(S.summarize([], aggregation: "worst") == nil)
    }

    // MARK: Text

    @Test func ceilingAndVisibilityText() {
        let line = AirportConditionLine(cond("x", "VFR", ceil: 18137, visM: 25000))
        #expect(S.ceilingVisibilityText(line) == "ceil 18137ft · vis >10 km")
        let clear = AirportConditionLine(cond("x", "VFR", visM: 3000))
        #expect(S.ceilingVisibilityText(clear) == "CLR · vis 3000 m")
        let legacy = AirportConditionLine(cond("x", "VFR", ceil: 800, visSm: 3))
        #expect(S.ceilingVisibilityText(legacy) == "ceil 800ft · vis 3 SM")
        #expect(S.visibilityMetres(7400) == "7 km")
        #expect(S.visibilityMetres(9999) == ">10 km")
        #expect(S.visibilityMetres(9998) == "10 km")
        let decimal = AirportConditionLine(cond("x", "VFR", visSm: 6.2))
        #expect(S.visibilityText(decimal) == "vis 6.2 SM")
    }

    @Test func runwayComponentsMatchTheWebArrows() {
        // EGSY 317@7 on RW25 (heading ~250): wind from the right → drift left.
        #expect(S.runwayComponents(rwy("25", heading: 250, xw: 6.4, hw: 2.7), windDirectionDeg: 317)
                == "RW25 ↓3 ←6")
        // Wind from the left of the runway → →.
        #expect(S.runwayComponents(rwy("25", heading: 250, xw: 5, hw: 5), windDirectionDeg: 200)
                == "RW25 ↓5 →5")
        // Tailwind → ↑.
        #expect(S.runwayComponents(rwy("07", heading: 70, xw: 0, hw: -8), windDirectionDeg: 250)
                == "RW07 ↑8 ←0")
    }

    @Test func visibilityMetresDecodesAndOldPacksStillDecode() throws {
        let new = #"{"model":"ecmwf","flight_category":"VFR","ceiling_ft":null,"visibility_m":9999,"visibility_sm":6.2,"wind_speed_kt":5,"wind_direction_deg":250,"wind_gust_kt":null,"best_runway":null,"all_runways":[]}"#
        let c = try JSONDecoder.weatherBrief.decode(AirportModelCondition.self, from: Data(new.utf8))
        #expect(c.visibilityM == 9999)
        let old = #"{"model":"ecmwf","flight_category":"VFR","ceiling_ft":null,"visibility_sm":6.2,"wind_speed_kt":5,"wind_direction_deg":250,"wind_gust_kt":null,"best_runway":null,"all_runways":[]}"#
        let o = try JSONDecoder.weatherBrief.decode(AirportModelCondition.self, from: Data(old.utf8))
        #expect(o.visibilityM == nil)
    }
}
