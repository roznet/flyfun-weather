//
//  ObservedRadarProfileTests.swift
//  flyfun-weatherTests
//
//  Radar heights from the volume scans (#1093): decode of the server's
//  run-length grid (snake_case keys, nulls inside arrays) and the cursor chips.
//  Mirrors web/tests/unit/observed-radar.test.ts.
//

import Testing
import Foundation
@testable import flyfun_weather

@MainActor @Suite struct ObservedRadarProfileTests {

    static let payloadJSON = """
    {
      "computed_at": "2026-12-13T21:10:00Z",
      "corridor_nm": 20.0,
      "radii_nm": [5.0, 10.0, 20.0],
      "stations": [],
      "reflectivity": null, "rain_rate": null, "cloud_tops": null, "lightning": null,
      "summary": "", "summary_entries": [], "summary_lines": [], "sources": [],
      "radar_profile": {
        "valid_time": "2026-12-13T21:05:00Z",
        "oldest_scan_time": "2026-12-13T20:58:00Z",
        "age_minutes": 6.0,
        "alt_step_ft": 500,
        "alt_top_ft": 40000,
        "distances_nm": [0.0, 1.0, 2.0],
        "columns": [
          [[-128, 80]],
          [[-128, 1], [-127, 79]],
          [[-128, 2], [-127, 4], [40, 6], [46, 4], [-127, 4], [-128, 60]]
        ],
        "echo_top_dbz": 18.0,
        "core_dbz": 45.0,
        "echo_top_ft": [null, null, 8000],
        "echo_top_capped": [false, false, false],
        "core_top_ft": [null, null, 8000],
        "core_top_capped": [false, false, true],
        "column_age_minutes": [null, 3.2, 7.4],
        "seen_fraction": 0.667,
        "radars": [{"id": "zzrad", "name": "Test", "lat": 50.0, "lon": 2.0, "height_m": 100.0,
                    "newest_scan_time": null, "oldest_scan_time": null, "sweeps": 4,
                    "max_elevation_deg": 6.0}],
        "attribution": {"producer": null, "license": null, "url": null, "text": "Radar volumes"}
      },
      "radar_profile_reason": null
    }
    """

    static func decoded() throws -> ObservedConditions {
        try JSONDecoder.weatherBrief.decode(ObservedConditions.self, from: Data(payloadJSON.utf8))
    }

    @Test func decodesRunLengthColumnsKeepingNotSeenApartFromClear() throws {
        let profile = try #require(VizRadarProfile.decode(try Self.decoded().radarProfile))
        #expect(profile.cells.count == 3)
        #expect(profile.cells[0].allSatisfy { $0 == ObservedRadarProfile.radarNotSeen })
        #expect(profile.cells[1][0] == ObservedRadarProfile.radarNotSeen)
        #expect(profile.cells[1][1] == ObservedRadarProfile.radarClear)
        #expect(Array(profile.cells[2][5..<17]) == [-127, 40, 40, 40, 40, 40, 40, 46, 46, 46, 46, -127])
        #expect(profile.echoTopFt == [nil, nil, 8000])
        #expect(profile.columnAgeMinutes[0] == nil)
        #expect(VizRadarProfile.decode(nil) == nil)
    }

    @Test func columnMatchesWithinOneNm() throws {
        let profile = try #require(VizRadarProfile.decode(try Self.decoded().radarProfile))
        #expect(profile.column(at: 2.4) == 2)
        #expect(profile.column(at: 9) == nil)
    }

    @Test func cursorChipsNameTheThreeStatesAndTops() throws {
        let profile = try #require(VizRadarProfile.decode(try Self.decoded().radarProfile))
        #expect(CrossSectionReadoutView.radarHeightChips(profile, distanceNm: 2, altitudeFt: 500)
                == ["Obs radar here: not seen", "Obs echo top 8,000 ft", "Obs core top 8,000 ft+"])
        #expect(CrossSectionReadoutView.radarHeightChips(profile, distanceNm: 2, altitudeFt: 2000).first
                == "Obs radar here: no echo")
        #expect(CrossSectionReadoutView.radarHeightChips(profile, distanceNm: 2, altitudeFt: 6000).first
                == "Obs radar here: 46 dBZ")
    }

    @Test func layerIsRegisteredOffByDefault() {
        #expect(CrossSectionLayer.allLayers.contains { $0.id == "observed-radar" })
        #expect(!CrossSectionLayer.defaultEnabled.contains("observed-radar"))
        #expect(CrossSectionLayer.metricIds["observed-radar"] == "observed_radar")
    }
}
