//
//  AirportDaysTests.swift
//  flyfun-weatherTests
//
//  The forecast-map airport card's Days view (#1158): decoding the shared
//  server fixture (app/fixtures/api/airport-days.json, written by
//  scripts/export_airport_days_fixture.py, the same file the web and Android
//  tests read), the layout rules ported from web airport-days-view.ts, the
//  Windy link, fc.apView, and the view model's fetch and slot moves.
//

import Foundation
import Testing
@testable import flyfun_weather

@MainActor
@Suite("AirportDays")
struct AirportDaysTests {

    static func fixture() throws -> AirportDaysResponse {
        try AirportDaysResponse.decode(from: FixtureFiles.data("airport-days"))
    }

    @Test func decodesTheSharedFixture() throws {
        let d = try Self.fixture()
        #expect(d.icao == "EGTF")
        #expect(d.hours == [6, 9, 12, 15, 18])
        #expect(d.days.count == 7)
        #expect(d.days[6].hours == [6, 12, 18])
        // ICON stops at D+4: no block on D+5 / D+6, so the view says "no data".
        #expect(d.days[6].modes["icon"] == nil)
        #expect(d.days[0].slots[0].past)
        #expect(d.days[0].slots[0].phase == "night")
        let s = try #require(d.days[2].modes["majority"]?.summary)
        #expect(s.lowestCeilingFt == 450)
        #expect(s.lowestCeilingHour == 15)
        #expect(s.maxWind?.speedKt == 22)
        #expect(s.maxWind?.gustKt == 36)
    }

    @Test func foldedRowNumbersMatchTheWeb() throws {
        let d = try Self.fixture()
        #expect(AirportDaysFormat.summaryText(d.days[2].modes["majority"]?.summary) == "450 ft 15Z · 22G36 kt")
        #expect(AirportDaysFormat.dayLabel("2026-12-31") == "Thu 31")
        #expect(AirportDaysFormat.ceilingText(nil) == "none")
        #expect(AirportDaysFormat.ceilingText(12000) == "CAVOK")
        #expect(AirportDaysFormat.ceilingWithUnit(12000) == "CAVOK")
        #expect(AirportDaysFormat.ceilingWithUnit(450) == "450 ft")
        #expect(AirportDaysFormat.ceilingText(450) == "450")
    }

    @Test func theLastDayLeavesGapsUnderTheSharedHours() throws {
        let d = try Self.fixture()
        let cells = AirportDaysFormat.stripCells(d.days[6], gridHours: d.hours, mode: "majority")
        #expect(cells.count == 5)
        #expect(cells.map { $0?.hour } == [6, nil, 12, nil, 18])
        #expect(cells[2]?.index == 1)
    }

    @Test func modeDefaultsToMajorityUnlessTheMapShowsOneModel() throws {
        let d = try Self.fixture()
        #expect(AirportDaysFormat.defaultMode(mapMode: .worst) == "majority")
        #expect(AirportDaysFormat.defaultMode(mapMode: .majority) == "majority")
        #expect(AirportDaysFormat.defaultMode(mapMode: .model("ecmwf")) == "ecmwf")
        #expect(AirportDaysFormat.resolveMode(d, wanted: "icon") == "icon")
        #expect(AirportDaysFormat.resolveMode(d, wanted: "arome") == "majority")
    }

    @Test func noVerdictWordsInTheWording() throws {
        let d = try Self.fixture()
        let words = d.days.flatMap { day in
            AirportDaysFormat.modes.map { m in
                AirportDaysFormat.summaryText(day.modes[m]?.summary) + " " + AirportDaysFormat.dayNote(day, mode: m)
            }
        }.joined(separator: " ").lowercased()
        for banned in ["go/no-go", "no-go", "verdict", "promising", "unlikely"] {
            #expect(!words.contains(banned))
        }
    }

    @Test func windyLinkMatchesTheWebBuilder() throws {
        let t = try #require(ISO8601DateFormatter().date(from: "2026-12-31T15:00:00Z"))
        #expect(WindyLink.meteogramURL(lat: 51.348, lon: -0.559, time: t, model: "gfs")?.absoluteString
                == "https://www.windy.com/51.348/-0.559/gfs/meteogram?gfs,2026-12-31-15,51.348,-0.559,8,i:pressure,p:metars")
        #expect(WindyLink.meteogramURL(lat: 51.348, lon: -0.559, time: t, model: "ecmwf")?.absoluteString
                == "https://www.windy.com/51.348/-0.559/meteogram?2026-12-31-15,51.348,-0.559,8,i:pressure,p:metars")
    }

    @Test func apViewLinkOpensTheDaysView() {
        let items = [URLQueryItem(name: "fc.apt", value: "EGTF"), URLQueryItem(name: "fc.apView", value: "days")]
        let link = AppState.mapDeepLink(from: items)
        #expect(link.airportView == "days")
        let vm = ForecastMapViewModel(repository: MockBriefingRepository(), deepLink: link)
        #expect(vm.airportCardView == .days)
        let card = ForecastMapViewModel(repository: MockBriefingRepository(),
                                        deepLink: AppState.mapDeepLink(from: [URLQueryItem(name: "fc.apView", value: "skewt")]))
        #expect(card.airportCardView == .hour)
    }

    @Test func viewModelFetchesOncePerAirportAndCaches() async throws {
        let repo = MockBriefingRepository()
        repo.airportDaysResult = .success(try Self.fixture())
        let vm = ForecastMapViewModel(repository: repo)
        vm.select(icao: "EGTF", biasForSheet: false)
        await vm.loadAirportDays(icao: "EGTF")
        #expect(vm.airportDays?.icao == "EGTF")
        #expect(vm.daysMode == "majority")
        await vm.loadAirportDays(icao: "EGTF")
        #expect(repo.airportDaysRequests == ["EGTF"])
        vm.daysModeOverride = "gfs"
        #expect(vm.daysMode == "gfs")
        vm.toggleDay("2026-12-31")
        #expect(vm.openDays == ["2026-12-31"])
    }

    @Test func aLateAnswerForAnotherAirportIsDropped() async throws {
        let repo = MockBriefingRepository()
        repo.airportDaysResult = .success(try Self.fixture())
        let vm = ForecastMapViewModel(repository: repo)
        vm.select(icao: "LFPG", biasForSheet: false)
        await vm.loadAirportDays(icao: "EGTF")
        #expect(vm.airportDays == nil)
    }
}
