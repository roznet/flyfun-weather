import XCTest

/// App Store screenshots of two real flights (`app/fixtures/showcase/`, see
/// `FixtureShowcase`): a briefing for tomorrow (`showcase.json`, 01–08) and one
/// caught mid-flight today (`showcase-live.json`, 09–10: the Observed tab's
/// airport cards and route ribbon, then the route map's radar cells). Not a regression journey, but every capture is a hard
/// assertion — a store set missing a screen must fail, not ship short — and
/// it runs only when asked —
/// `scripts/ios_screenshots.py` sets `TEST_RUNNER_FLYFUN_SCREENSHOTS=1` and
/// collects the attachments, named `NN-screen`, from the result bundle.
final class ScreenshotUITests: FlyfunUITestCase {

    /// The fixture's absolute path on the host, which the simulator app can
    /// read: nothing is copied into the app bundle.
    static let showcaseDir = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent()  // → flyfun-weatherUITests/
        .deletingLastPathComponent()  // → app/flyfun-weather/
        .deletingLastPathComponent()  // → app/
        .appendingPathComponent("fixtures/showcase")
    static let showcaseEnvironment = [
        "FLYFUN_MOCK_SHOWCASE": showcaseDir.appendingPathComponent("showcase.json").path,
        "FLYFUN_MOCK_SHOWCASE_LIVE": showcaseDir.appendingPathComponent("showcase-live.json").path,
    ]
    static let liveCardPrefix = "flightCard-egtf_lfmd-"
    /// The route map's Observed layers for 10: the cells alone over the base
    /// map — no radar tiles or satellite (the mock serves no imagery, and the
    /// store shows only what the app draws), no lightning. `@AppStorage` reads
    /// the launch-argument domain.
    static let cellsMapDefaults = [
        "-mapObservedOverlay", "",
        "-mapObservedSatellite", "NO",
        "-mapObservedCells", "YES",
        "-mapObservedLightning", "NO",
    ]
    /// The flight id carries its date, which the date shift moves with the
    /// rest: match the card by the route part only.
    static let cardPrefix = "flightCard-egtf_big_rem_sapre_lsgs-"

    /// Let charts and maps finish drawing before a capture.
    static let renderSettle: UInt32 = 3

    @MainActor
    override func setUpWithError() throws {
        try XCTSkipUnless(ProcessInfo.processInfo.environment["FLYFUN_SCREENSHOTS"] == "1",
                          "screenshots run only from scripts/ios_screenshots.py")
        try super.setUpWithError()
    }

    @MainActor
    func testCaptureStoreScreenshots() throws {
        let app = launchMockApp(environment: Self.showcaseEnvironment, arguments: Self.cellsMapDefaults)

        revealFlightList(app)
        let card = app.descendants(matching: .any)
            .matching(NSPredicate(format: "identifier BEGINSWITH %@", Self.cardPrefix)).firstMatch
        XCTAssertTrue(card.waitForExistence(timeout: Self.uiTimeout), "the showcase flight should be listed")
        capture(app, "08-flights")

        card.tap()
        waitForBriefingLoaded(app)
        capture(app, "01-briefing")

        let advisories = app.buttons["Advisories"].firstMatch
        XCTAssertTrue(advisories.waitForExistence(timeout: Self.uiTimeout), "the Advisories pill should be shown")
        advisories.tap()
        // The iPad's summary already shows the whole advisory list, so the pill
        // doesn't scroll and this would be 01 again.
        if UIDevice.current.userInterfaceIdiom != .pad {
            capture(app, "02-advisories")
        }

        let why = app.buttons["advisoryWhy-vfr_feasibility"].firstMatch
        XCTAssertTrue(why.waitForExistence(timeout: Self.uiTimeout), "VFR Feasibility should offer 'Why it's RED'")
        why.tap()
        capture(app, "04-why-red")
        app.swipeDown(velocity: .fast)
        sleep(1)

        switchToBriefingTab(app, "Cross-Section")
        XCTAssertTrue(app.descendants(matching: .any)["crossSectionCanvas"].firstMatch
                        .waitForExistence(timeout: Self.uiTimeout), "the cross-section should render")
        capture(app, "03-cross-section")

        let sounding = app.buttons["Sounding"].firstMatch
        XCTAssertTrue(sounding.waitForExistence(timeout: Self.uiTimeout), "the cross-section should offer the Sounding")
        sounding.tap()
        capture(app, "05-skewt")

        switchToBriefingTab(app, "Map")
        capture(app, "06-map")

        switchToBriefingTab(app, "Discussion")
        capture(app, "07-discussion")
        app.terminate()

        try captureLiveFlight()
    }

    /// 09–10 from the in-flight showcase, in a fresh launch: the app's clock
    /// reads the recorded tick, so the briefing opens on Observed by itself.
    @MainActor
    private func captureLiveFlight() throws {
        let app = launchMockApp(environment: Self.showcaseEnvironment, arguments: Self.cellsMapDefaults)
        revealFlightList(app)
        let card = app.descendants(matching: .any)
            .matching(NSPredicate(format: "identifier BEGINSWITH %@", Self.liveCardPrefix)).firstMatch
        XCTAssertTrue(card.waitForExistence(timeout: Self.uiTimeout), "the live showcase flight should be listed")
        card.tap()
        waitForBriefingLoaded(app)
        switchToBriefingTab(app, "Observed")

        // The highlight leads; the airport cards and the ribbon follow it.
        let airports = app.buttons["Airports"].firstMatch
        XCTAssertTrue(airports.waitForExistence(timeout: Self.uiTimeout), "the Observed tab should offer its airport cards")
        airports.tap()
        XCTAssertTrue(app.descendants(matching: .any)["airportCards"].firstMatch
                        .waitForExistence(timeout: Self.uiTimeout), "the airport cards should render")
        capture(app, "09-live")

        switchToBriefingTab(app, "Map")
        capture(app, "10-cells-map")
    }

    @MainActor
    private func capture(_ app: XCUIApplication, _ name: String) {
        sleep(Self.renderSettle)
        attachScreenshot(app, name)
    }
}
