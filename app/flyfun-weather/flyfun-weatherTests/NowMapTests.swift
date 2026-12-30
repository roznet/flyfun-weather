//
//  NowMapTests.swift
//  flyfun-weatherTests
//
//  The map's Now mode (#1074): the `now.layers` codec (port of
//  web/tests/unit/now-layers-url.test.ts), the `tab=now` universal link, the
//  share URL and viewport, the lightning box, and the view model's fetch
//  rules (linked layers win but aren't saved, a pan refetches lightning only).
//

import Foundation
import MapKit
import Testing
@testable import flyfun_weather

@MainActor
@Suite("NowMap")
struct NowMapTests {

    // MARK: now.layers (web now-layers-url.test.ts)

    @Test func elidesTheDefaultSet() {
        #expect(NowMapRules.encode(.defaults) == "")
    }

    @Test func carriesACustomSetInAFixedOrder() {
        var layers = NowLayerSet.defaults
        layers[.satellite] = false
        layers[.rain] = true
        #expect(NowMapRules.encode(layers) == "airports,radar,lightning,cells,rain")
    }

    @Test func distinguishesEverythingOffFromNoKey() {
        #expect(NowMapRules.encode(NowLayerSet.allOff) == "none")
        #expect(NowMapRules.decode("none") == NowLayerSet.allOff)
        #expect(NowMapRules.decode(nil) == nil)
        #expect(NowMapRules.decode("") == nil)
    }

    @Test func roundTrips() {
        let layers = NowLayerSet([.radar, .lightning, .cells])
        #expect(NowMapRules.decode(NowMapRules.encode(layers)) == layers)
    }

    @Test func dropsUnknownNamesAndRejectsOnlyUnknowns() {
        #expect(NowMapRules.decode("radar,hail") == NowLayerSet([.radar]))
        #expect(NowMapRules.decode("hail,fog") == nil)
    }

    @Test func aSpelledOutDefaultSetStaysExplicit() {
        // Decodes to the defaults (not nil), so it still beats the saved set.
        #expect(NowMapRules.decode("cells,radar,airports,lightning,satellite") == .defaults)
    }

    @Test func rainNeedsCells() {
        var layers = NowLayerSet([.rain])
        #expect(!layers.showsRain)
        layers[.cells] = true
        #expect(layers.showsRain)
    }

    @Test func savedSetReadsBack() throws {
        let suite = "NowMapTests.\(#function)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { UserDefaults.standard.removePersistentDomain(forName: suite) }
        #expect(NowMapRules.loadSaved(defaults) == .defaults)
        NowMapRules.save(NowLayerSet([.radar]), defaults)
        #expect(NowMapRules.loadSaved(defaults) == NowLayerSet([.radar]))
        NowMapRules.save(NowLayerSet.allOff, defaults)
        #expect(NowMapRules.loadSaved(defaults) == NowLayerSet.allOff)
    }

    // MARK: Universal link

    @Test func nowLinkOpensNowWithViewLayersAndAirport() {
        let url = URL(string: "https://weather.flyfun.aero/maps.html?tab=now&now.view=45.00,6.00,8&now.layers=radar,rain&now.apt=LSGG&fc.view=50.00,2.00,5")!
        #expect(AppState.navigationTarget(for: url) == .nowMap(NowMapDeepLink(
            layers: NowLayerSet([.radar, .rain]),
            view: MapViewport(lat: 45, lon: 6, zoom: 8),
            airport: "LSGG")))
    }

    @Test func bareNowLinkKeepsThePilotsLayers() {
        let url = URL(string: "https://weather.flyfun.aero/maps.html?tab=now&now.layers=hail")!
        guard case .nowMap(let dl) = AppState.navigationTarget(for: url) else {
            Issue.record("expected nowMap"); return
        }
        #expect(dl.layers == nil)
        #expect(dl.isEmpty)
    }

    // MARK: Share

    @Test func shareURLHasTheWebShape() {
        let url = NowMapRules.shareURL(view: MapViewport(lat: 45, lon: 6, zoom: 8),
                                       layers: .defaults, airport: nil)
        #expect(url?.absoluteString == "https://weather.flyfun.aero/maps.html?tab=now&now.view=45.00,6.00,8")
        let custom = NowMapRules.shareURL(view: nil, layers: NowLayerSet([.radar, .rain]), airport: "LSGG")
        #expect(custom?.absoluteString == "https://weather.flyfun.aero/maps.html?tab=now&now.layers=radar,rain&now.apt=LSGG")
    }

    @Test func sharedLinkRoundTripsThroughTheRouter() throws {
        let layers = NowLayerSet([.airports, .lightning])
        let view = MapViewport(lat: 51.5, lon: -0.12, zoom: 7)
        let url = try #require(NowMapRules.shareURL(view: view, layers: layers, airport: "EGLL"))
        #expect(AppState.navigationTarget(for: url) == .nowMap(NowMapDeepLink(layers: layers, view: view, airport: "EGLL")))
    }

    @Test func viewportInvertsTheRegionCalibration() {
        for zoom in [3, 5, 7, 9] {
            let view = MapViewport(lat: 48, lon: 10, zoom: zoom)
            #expect(NowMapRules.viewport(for: ForecastMapViewModel.region(for: view)) == view)
        }
    }

    // MARK: Lightning box

    @Test func flashBoxIsTheViewportCappedAroundItsMiddle() {
        let small = MKCoordinateRegion(center: .init(latitude: 48, longitude: 10),
                                       span: .init(latitudeDelta: 10, longitudeDelta: 20))
        #expect(NowMapRules.flashBox(small) == .init(south: 43, west: 0, north: 53, east: 20))
        let world = MKCoordinateRegion(center: .init(latitude: 0, longitude: 0),
                                       span: .init(latitudeDelta: 170, longitudeDelta: 360))
        let box = NowMapRules.flashBox(world)
        #expect(box.north - box.south == NowMapRules.maxFlashSpanDeg)
        #expect(box.east - box.west == NowMapRules.maxFlashSpanDeg)
    }

    // MARK: View model

    static let payloadJSON = """
    {
      "at": "2026-12-12T10:02:00+00:00",
      "sources": { "metar": { "available": true, "count": 1, "max_age_min": 90 } },
      "airports": [
        { "icao": "LSGG", "lat": 46.24, "lon": 6.11, "models": {}, "consensus": null,
          "observed": { "metar": { "flight_category": "MVFR", "observation_time": "2026-12-12T09:50:00+00:00",
                                   "age_min": 12, "report_type": "METAR", "raw": "LSGG 120950Z 22010KT 4000 BR BKN012 05/04 Q1012" } } }
      ]
    }
    """

    private func makeDefaults(_ name: String) -> UserDefaults {
        let suite = "NowMapTests.\(name)"
        UserDefaults.standard.removePersistentDomain(forName: suite)
        return UserDefaults(suiteName: suite)!
    }

    @Test func linkedLayersWinButAreNotSaved() {
        let defaults = makeDefaults(#function)
        NowMapRules.save(NowLayerSet([.airports]), defaults)
        let vm = NowMapViewModel(repository: MockBriefingRepository(),
                                 deepLink: NowMapDeepLink(layers: NowLayerSet([.radar])), defaults: defaults)
        #expect(vm.layers == NowLayerSet([.radar]))
        #expect(NowMapRules.loadSaved(defaults) == NowLayerSet([.airports]))
        vm.setLayer(.lightning, true)
        #expect(NowMapRules.loadSaved(defaults) == NowLayerSet([.radar, .lightning]))
    }

    @Test func refreshLoadsMetarsAndOpensTheLinkedAirport() async throws {
        let repo = MockBriefingRepository()
        let data = Data(Self.payloadJSON.utf8)
        repo.nowMapHandler = { try HistoricalMapResponse.decode(from: data) }
        let defaults = makeDefaults(#function)
        // Airports only: no imagery, cells or lightning requests.
        let vm = NowMapViewModel(repository: repo,
                                 deepLink: NowMapDeepLink(layers: NowLayerSet([.airports]), airport: "LSGG"),
                                 defaults: defaults)
        await vm.refresh()
        #expect(repo.nowMapCallCount == 1)
        #expect(vm.mapPayload?.airports.map(\.icao) == ["LSGG"])
        #expect(vm.selectedIcao == "LSGG")
        #expect(vm.airportsBadge?.contains("1 airports") == true)
        #expect(repo.observedFramesRequests.isEmpty)
        #expect(repo.observedFlashesRequests.isEmpty)
        #expect(repo.observedCellFramesCallCount == 0)

        // Airports off: the markers go, the payload stays.
        vm.setLayer(.airports, false)
        try await Task.sleep(for: .milliseconds(50))
        #expect(vm.mapPayload?.airports.isEmpty == true)
        #expect(vm.selectedIcao == nil)
    }

    @Test func selectingLoadsTheCardOncePerMetar() async throws {
        let repo = MockBriefingRepository()
        let data = Data(Self.payloadJSON.utf8)
        repo.nowMapHandler = { try HistoricalMapResponse.decode(from: data) }
        let card = #"{"icao": "LSGG", "metar_flight_category": "MVFR", "metar_wind_short": "220/10"}"#
        repo.nowAirportCardHandler = { _ in
            try JSONDecoder.weatherBrief.decode(AirportObservation.self, from: Data(card.utf8))
        }
        let vm = NowMapViewModel(repository: repo, deepLink: NowMapDeepLink(layers: NowLayerSet([.airports])),
                                 defaults: makeDefaults(#function))
        await vm.refresh()
        vm.select(icao: "LSGG", biasForSheet: false)
        #expect(vm.selectedCard == .loading)
        try await Task.sleep(for: .milliseconds(100))
        guard case .card(let a) = vm.selectedCard else { Issue.record("no card"); return }
        #expect(a.metarWindShort == "220/10")
        // Same METAR on the next refresh and a re-tap: no refetch.
        await vm.refresh()
        vm.select(icao: "LSGG", biasForSheet: false)
        try await Task.sleep(for: .milliseconds(50))
        #expect(repo.nowAirportCardRequests == ["LSGG"])
    }

    @Test func aNewHourRefetchesTheCardForItsTafStrip() async throws {
        let repo = MockBriefingRepository()
        let data = Data(Self.payloadJSON.utf8)
        repo.nowMapHandler = { try HistoricalMapResponse.decode(from: data) }
        let card = #"{"icao": "LSGG", "metar_wind_short": "220/10"}"#
        repo.nowAirportCardHandler = { _ in
            try JSONDecoder.weatherBrief.decode(AirportObservation.self, from: Data(card.utf8))
        }
        let clock = TestClock(Date(timeIntervalSince1970: 1_797_000_000))
        let vm = NowMapViewModel(repository: repo, deepLink: NowMapDeepLink(layers: NowLayerSet([.airports])),
                                 defaults: makeDefaults(#function), clock: { clock.now })
        await vm.refresh()
        vm.select(icao: "LSGG", biasForSheet: false)
        try await Task.sleep(for: .milliseconds(100))
        guard case .card = vm.selectedCard else { Issue.record("no card"); return }
        // Same METAR, next hour: the held card is stale, the strip refetched.
        clock.now = clock.now.addingTimeInterval(3600)
        #expect(vm.selectedCard == .loading)
        vm.select(icao: "LSGG", biasForSheet: false)
        try await Task.sleep(for: .milliseconds(100))
        #expect(repo.nowAirportCardRequests == ["LSGG", "LSGG"])
    }

    @Test func aFailedCardFetchIsNotCachedAndRetries() async throws {
        let repo = MockBriefingRepository()
        let data = Data(Self.payloadJSON.utf8)
        repo.nowMapHandler = { try HistoricalMapResponse.decode(from: data) }
        repo.nowAirportCardHandler = { _ in throw URLError(.notConnectedToInternet) }
        let vm = NowMapViewModel(repository: repo, deepLink: NowMapDeepLink(layers: NowLayerSet([.airports])),
                                 defaults: makeDefaults(#function))
        await vm.refresh()
        vm.select(icao: "LSGG", biasForSheet: false)
        try await Task.sleep(for: .milliseconds(100))
        // The raw panel, not a spinner, and nothing cached.
        #expect(vm.selectedCard == NowMapViewModel.CardState.none)
        #expect(vm.cards["LSGG"] == nil)
        let card = #"{"icao": "LSGG", "metar_wind_short": "220/10"}"#
        repo.nowAirportCardHandler = { _ in
            try JSONDecoder.weatherBrief.decode(AirportObservation.self, from: Data(card.utf8))
        }
        vm.select(icao: "LSGG", biasForSheet: false)
        try await Task.sleep(for: .milliseconds(100))
        guard case .card = vm.selectedCard else { Issue.record("no card after retry"); return }
        #expect(repo.nowAirportCardRequests == ["LSGG", "LSGG"])
    }

    @Test func noCardOnTheServerKeepsTheRawPanel() async throws {
        let repo = MockBriefingRepository()
        let data = Data(Self.payloadJSON.utf8)
        repo.nowMapHandler = { try HistoricalMapResponse.decode(from: data) }
        repo.nowAirportCardHandler = { _ in nil }
        let vm = NowMapViewModel(repository: repo, deepLink: NowMapDeepLink(layers: NowLayerSet([.airports])),
                                 defaults: makeDefaults(#function))
        await vm.refresh()
        vm.select(icao: "LSGG", biasForSheet: false)
        try await Task.sleep(for: .milliseconds(100))
        #expect(vm.selectedCard == NowMapViewModel.CardState.none)
    }

    @Test func aFailedMetarLoadSaysSo() async {
        let repo = MockBriefingRepository()
        let vm = NowMapViewModel(repository: repo, deepLink: NowMapDeepLink(layers: NowLayerSet([.airports])),
                                 defaults: makeDefaults(#function))
        await vm.refresh()
        #expect(vm.airportsError != nil)
        #expect(vm.chips.contains { $0.name == "METAR" && $0.isWarning })
    }

    @Test func aFailedRefreshKeepsTheLastMetars() async {
        let repo = MockBriefingRepository()
        let data = Data(Self.payloadJSON.utf8)
        repo.nowMapHandler = { try HistoricalMapResponse.decode(from: data) }
        let vm = NowMapViewModel(repository: repo, deepLink: NowMapDeepLink(layers: NowLayerSet([.airports])),
                                 defaults: makeDefaults(#function))
        await vm.refresh()
        repo.nowMapHandler = { throw URLError(.notConnectedToInternet) }
        await vm.refresh()
        #expect(vm.airportsError != nil)
        #expect(vm.mapPayload?.airports.map(\.icao) == ["LSGG"])
    }

    @Test func aDegenerateRegionGivesAFiniteZoom() {
        let region = MKCoordinateRegion(center: .init(latitude: 46, longitude: 6),
                                        span: .init(latitudeDelta: .nan, longitudeDelta: .nan))
        #expect((1...18).contains(NowMapRules.viewport(for: region).zoom))
    }

    @Test func aPanRefetchesLightningForTheNewViewportOnly() async throws {
        let repo = MockBriefingRepository()
        repo.observedFlashesHandler = { _ in
            ObservedFlashesResponse(flashes: [], count: 0, newestValidTime: nil, windowMinutes: 10,
                                    retentionMinutes: 180, attribution: nil)
        }
        let vm = NowMapViewModel(repository: repo,
                                 deepLink: NowMapDeepLink(layers: NowLayerSet([.lightning, .cells])),
                                 defaults: makeDefaults(#function))
        await vm.refresh()
        let cellListings = repo.observedCellFramesCallCount
        #expect(repo.observedFlashesRequests.count == 1)

        vm.regionChanged(MKCoordinateRegion(center: .init(latitude: 45, longitude: 6),
                                            span: .init(latitudeDelta: 4, longitudeDelta: 6)))
        // Wait for the debounced refetch itself: a fixed sleep lost the race on a
        // slow CI runner (nightly of 2026-12-30).
        let deadline = ContinuousClock.now + .seconds(15)
        while repo.observedFlashesRequests.count < 2, ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(20))
        }
        #expect(repo.observedFlashesRequests.count == 2)
        #expect(repo.observedFlashesRequests.last?.contains("south=43.0000&west=3.0000&north=47.0000&east=9.0000") == true)
        // Cells (and tiles) are Europe-wide: a pan does not refetch them.
        #expect(repo.observedCellFramesCallCount == cellListings)
    }
}

/// A settable clock for the view model's `clock:` (the hour a card was built in).
private final class TestClock: @unchecked Sendable {
    var now: Date
    init(_ now: Date) { self.now = now }
}
