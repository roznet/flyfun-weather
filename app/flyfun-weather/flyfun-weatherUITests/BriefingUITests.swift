import XCTest
import UIKit

final class BriefingUITests: FlyfunUITestCase {

    /// Journey 3 (#318) — briefing → advisory drill-down. Open fixture-1, tap the
    /// RED convective advisory's "Why it's RED", and confirm the detail sheet
    /// shows the per-model split (GFS + ECMWF rows). iPhone + iPad.
    @MainActor
    func testBriefingAdvisoryDrillDown() throws {
        let app = launchMockApp()
        openFixture1Briefing(app)

        // Advisory is the default tab. The RED convective card offers the
        // "Why it's RED" drill-down (AMBER/RED only).
        let why = app.buttons["advisoryWhy-convective"].firstMatch
        XCTAssertTrue(why.waitForExistence(timeout: Self.uiTimeout),
                      "RED convective advisory should offer a 'Why it's RED' drill-down")
        // Coordinate tap: the button renders on-screen but XCUI reports it "not
        // hittable" (a thin control inside the scroll view); hitting its centre
        // point directly is reliable.
        why.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()

        // The detail sheet shows the per-model reconciliation.
        XCTAssertTrue(app.descendants(matching: .any)["advisoryDetail"].waitForExistence(timeout: Self.uiTimeout),
                      "advisory detail sheet should open")
        XCTAssertTrue(app.descendants(matching: .any)["advisoryDetailModel-gfs"].waitForExistence(timeout: Self.uiTimeout),
                      "per-model GFS row (the RED driver) should be shown")
        XCTAssertTrue(app.descendants(matching: .any)["advisoryDetailModel-ecmwf"].exists,
                      "per-model ECMWF row should be shown")
    }

    /// The card's lightbulb opens the "Options to improve" sheet (#330, #1157),
    /// and only an advisory that carries mitigations has one.
    @MainActor
    func testAdvisoryLightbulbOpensTips() throws {
        let app = launchMockApp()
        openFixture1Briefing(app)

        let bulb = app.buttons["advisoryTips-icing"].firstMatch
        XCTAssertTrue(bulb.waitForExistence(timeout: Self.uiTimeout),
                      "the icing advisory carries a mitigation, so its card should offer the lightbulb")
        XCTAssertFalse(app.buttons["advisoryTips-convective"].exists,
                       "an advisory without mitigations should have no lightbulb")
        // On iPhone the icing card starts under the floating tab bar.
        tapAfterScrolling(app, bulb)

        let tip = app.staticTexts["Cruise at 5,000 ft to stay below the icing layer."].firstMatch
        XCTAssertTrue(tip.waitForExistence(timeout: Self.uiTimeout), "the sheet should list the tip")
        let sheet = XCTAttachment(screenshot: app.screenshot())
        sheet.name = "advisory-lightbulb-sheet"
        sheet.lifetime = .keepAlways
        add(sheet)

        app.buttons["Done"].firstMatch.tap()
        XCTAssertTrue(tip.waitForNonExistence(timeout: Self.uiTimeout), "Done should close the sheet")
        let card = XCTAttachment(screenshot: app.screenshot())
        card.name = "advisory-lightbulb-card"
        card.lifetime = .keepAlways
        add(card)
    }

    /// Journey 4 (#318) — cross-section renders. Open fixture-1, switch to the
    /// Cross-Section tab, and confirm the canvas (not the loading/error
    /// placeholder) renders from the fixture's route analyses. iPhone + iPad.
    @MainActor
    func testCrossSectionRenders() throws {
        let app = launchMockApp()
        openFixture1Briefing(app)
        switchToBriefingTab(app, "Cross-Section")

        // The canvas element only exists once the cross-section actually draws
        // (its absence is the "Loading…"/"No Data" placeholder), so finding it
        // confirms both the tab switch and a successful render from the fixture.
        XCTAssertTrue(app.descendants(matching: .any)["crossSectionCanvas"].waitForExistence(timeout: Self.uiTimeout),
                      "cross-section canvas should render for the fixture (ECMWF has data)")

        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "CrossSection-Mock"
        shot.lifetime = .keepAlways
        add(shot)
    }

    /// Journey (#654) — the route map's observed imagery controls. The pack has
    /// no observed conditions, so a live layer supplies a radar sample (the
    /// same patch path a D-0 briefing takes); the map then offers the Observed
    /// menu. The fixture repository serves no frame listings, so the badge must
    /// say the imagery is unavailable rather than leaving a blank map that reads
    /// as "no echoes"; the same for lightning (#665), on by default. iPhone + iPad.
    @MainActor
    func testRouteMapObservedImageryControls() throws {
        let live = """
        {"flight_id": "fixture-1", "pack_timestamp": "2099-06-30T06:00:00+00:00",
         "live_updated_at": "2099-06-30T08:10:00Z",
         "observed_conditions": {"radii_nm": [5, 10, 20],
           "reflectivity": {"source": "opera_dbzh", "quantity": "DBZH", "units": "dBZ",
             "valid_time": "2099-06-30T08:05:00Z", "age_minutes": 5, "window_minutes": 10,
             "stations": []},
           "lightning": {"source": "eumetsat_li", "quantity": "flashes", "units": null,
             "valid_time": "2099-06-30T08:05:00Z", "age_minutes": 5, "window_minutes": 10,
             "stations": []}}}
        """
        let app = launchMockApp(environment: ["FLYFUN_MOCK_LIVE_JSON": live])
        openFixture1Briefing(app)
        switchToBriefingTab(app, "Map")

        // #998: the observed layers live in the bottom panel's LAYERS menu,
        // beside SHOWING (one metric list) and MODEL.
        let menu = app.buttons["map.layersMenu"].firstMatch
        XCTAssertTrue(menu.waitForExistence(timeout: Self.uiTimeout),
                      "the route map should offer the Layers menu for a briefing with observed data")
        XCTAssertTrue(app.buttons["map.metricMenu"].firstMatch.exists, "the Showing pick should be in the panel")
        XCTAssertTrue(app.buttons["map.fitRoute"].firstMatch.exists, "the Fit route button should be on the map")
        let badge = app.descendants(matching: .any)["map.observedBadge"].firstMatch
        XCTAssertTrue(badge.waitForExistence(timeout: Self.uiTimeout),
                      "a failed frame listing should be named on the map, not left blank")
        XCTAssertTrue(badge.label.contains("imagery unavailable"), "badge was: \(badge.label)")
        // #665: lightning is on by default; with no server it says so rather
        // than drawing nothing silently.
        let lightningNamed = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "label CONTAINS %@", "Lightning unavailable"), object: badge)
        XCTAssertEqual(XCTWaiter.wait(for: [lightningNamed], timeout: Self.uiTimeout), .completed,
                       "the lightning layer should say it is unavailable, got: \(badge.label)")

        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "RouteMap-Observed-Mock"
        shot.lifetime = .keepAlways
        add(shot)

        menu.tap()
        XCTAssertTrue(app.buttons["Satellite infrared"].firstMatch.waitForExistence(timeout: Self.uiTimeout),
                      "the menu should offer the satellite underlay toggle")
        XCTAssertTrue(menuItem(app, "map.observedLightningToggle", label: "Lightning").exists,
                      "the menu should offer the lightning toggle")
        let open = XCTAttachment(screenshot: app.screenshot())
        open.name = "RouteMap-Observed-Menu-Mock"
        open.lifetime = .keepAlways
        add(open)
        // Close the menu, then Hide leaves only the pill. Tap the upper map,
        // not the screen centre: on iPhone the menu covers the centre, and a
        // centre tap opened its "Radar opacity" submenu, which then ate the
        // Hide tap.
        app.coordinate(withNormalizedOffset: CGVector(dx: 0.3, dy: 0.22)).tap()
        let menuGone = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "exists == false"),
            object: app.buttons["Satellite infrared"].firstMatch)
        XCTAssertEqual(XCTWaiter.wait(for: [menuGone], timeout: Self.uiTimeout), .completed,
                       "tapping the map should close the Layers menu")
        let hide = app.buttons["map.hideControls"].firstMatch
        XCTAssertTrue(hide.waitForExistence(timeout: Self.uiTimeout), "the map should offer Hide")
        hide.tap()
        XCTAssertTrue(app.buttons["mapShowControlsButton"].firstMatch.waitForExistence(timeout: Self.uiTimeout),
                      "hidden controls leave the Show pill")
        XCTAssertFalse(app.buttons["map.layersMenu"].firstMatch.exists, "hidden controls hide the panel")
        app.buttons["mapShowControlsButton"].firstMatch.tap()
        XCTAssertTrue(app.buttons["map.layersMenu"].firstMatch.waitForExistence(timeout: Self.uiTimeout),
                      "Show brings the panel back")
    }

    /// Journey (#605) — the cross-section layer bar in each layout mode, and the
    /// scroll-trap fix. iPhone portrait: a compact chip switches its family in
    /// place and press-and-hold opens the methods row. iPad: a full chip opens
    /// its detail row. Both: a vertical swipe that starts ON the chart scrolls
    /// the page — it used to be swallowed as a scrub. Then landscape. The
    /// screenshots are the real check; an existence assertion passes on a
    /// layout that is visibly broken.
    @MainActor
    func testCrossSectionLayerBar() throws {
        let app = launchMockApp()
        openFixture1Briefing(app)
        switchToBriefingTab(app, "Cross-Section")
        let canvas = app.descendants(matching: .any)["crossSectionCanvas"]
        XCTAssertTrue(canvas.waitForExistence(timeout: Self.uiTimeout), "cross-section canvas should render")
        let isPad = UIDevice.current.userInterfaceIdiom == .pad
        attachScreenshot(app, "LayerBar-1-initial")

        let icing = app.descendants(matching: .any)["layerFamily-icing"].firstMatch
        XCTAssertTrue(icing.waitForExistence(timeout: Self.uiTimeout), "the icing chip should be on the layer bar")
        if isPad {
            icing.tap()  // full chip: opens the family's detail row
            XCTAssertTrue(app.descendants(matching: .any)["layerFamilyDetail-icing"].waitForExistence(timeout: Self.uiTimeout),
                          "tapping a family chip should open its detail row")
        } else {
            icing.tap()  // compact chip: switches the family off in place
            let clouds = app.descendants(matching: .any)["layerFamily-clouds"].firstMatch
            clouds.press(forDuration: 0.8)
            XCTAssertTrue(app.descendants(matching: .any)["layerFamilyDetail-clouds"].waitForExistence(timeout: Self.uiTimeout),
                          "press-and-hold on a chip should open its methods row")
        }
        attachScreenshot(app, "LayerBar-2-detail")

        // Scroll trap: a vertical swipe starting on the chart must move the page.
        let before = canvas.frame.minY
        canvas.swipeUp()
        XCTAssertLessThan(canvas.frame.minY, before - 20,
                          "a vertical swipe on the chart should scroll the page, not scrub")
        attachScreenshot(app, "LayerBar-3-scrolled")

        // Back to the top before rotating, so iPad's bar is on screen to measure.
        app.swipeDown()
        app.swipeDown()

        XCUIDevice.shared.orientation = .landscapeLeft
        if !isPad {
            // iPhone landscape is the full-screen Explore view (#963): the
            // chart edge to edge, no control rows, a floating button for the
            // controls sheet, and the tab bar gone.
            let explore = app.descendants(matching: .any)["exploreCanvas"]
            XCTAssertTrue(explore.waitForExistence(timeout: Self.uiTimeout), "landscape should show the Explore chart")
            let tabGone = XCTNSPredicateExpectation(
                predicate: NSPredicate(format: "exists == false"),
                object: app.tabBars.buttons["Cross-Section"])
            XCTAssertEqual(XCTWaiter.wait(for: [tabGone], timeout: Self.uiTimeout), .completed,
                           "landscape should hide the tab bar")
            // Let the rotation animation finish before measuring.
            Thread.sleep(forTimeInterval: 2)
            // Asserted on FRAMES: XCUI's landscape screenshots come back rotated
            // and cropped to the left half.
            let controls = app.buttons["exploreControlsButton"].firstMatch
            let frames = [
                "window \(app.windows.firstMatch.frame)",
                "controls \(controls.frame) hittable=\(controls.isHittable)",
                "canvas \(explore.frame)",
            ].joined(separator: "\n")
            let layout = XCTAttachment(string: frames)
            layout.name = "LayerBar-4-landscape-frames"
            layout.lifetime = .keepAlways
            add(layout)
            XCTAssertTrue(controls.isHittable, "the controls button should be reachable in landscape")
            XCTAssertFalse(app.descendants(matching: .any)["layerFamily-clouds"].firstMatch.isHittable,
                           "landscape carries no chip row over the chart")
            XCTAssertLessThanOrEqual(explore.frame.maxY, app.windows.firstMatch.frame.maxY + 1,
                                     "the whole chart, axis included, should be on screen")
            controls.tap()
            XCTAssertTrue(app.descendants(matching: .any)["layerFamily-clouds"].firstMatch
                .waitForExistence(timeout: Self.uiTimeout), "the controls sheet holds the layer chips")
            app.buttons["Done"].firstMatch.tap()

            // Hiding the controls leaves one way back (owner hit a dead end).
            let hide = app.buttons["exploreHideChrome"].firstMatch
            XCTAssertTrue(hide.waitForExistence(timeout: Self.uiTimeout), "landscape should offer Hide controls")
            hide.tap()
            let show = app.buttons["exploreShowChrome"].firstMatch
            XCTAssertTrue(show.waitForExistence(timeout: Self.uiTimeout), "hidden controls need a Show button")
            XCTAssertFalse(controls.exists, "the controls button should be hidden")
            show.tap()
            XCTAssertTrue(controls.waitForExistence(timeout: Self.uiTimeout), "Show should bring the controls back")
        } else {
            XCTAssertTrue(canvas.waitForExistence(timeout: Self.uiTimeout), "canvas should render in landscape")
            Thread.sleep(forTimeInterval: 2)
        }

        attachScreenshot(app, "LayerBar-4-landscape")
        let screen = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        screen.name = "LayerBar-4-landscape-screen"
        screen.lifetime = .keepAlways
        add(screen)
        XCUIDevice.shared.orientation = .portrait
    }

    /// Journey (#963) — the full-screen Explore view from the expand button:
    /// a tap pins the crosshair and the inspector lists the column (rows from
    /// the server fixture), a double-tap zooms, ‹ › steps the point, the
    /// Skew-T toggle shows the sounding at the same point, and Close returns.
    /// The screenshots are the real check of crisp labels at zoom.
    @MainActor
    func testCrossSectionExplore() throws {
        let app = launchMockApp()
        openFixture1Briefing(app)
        switchToBriefingTab(app, "Cross-Section")
        let expand = app.buttons["crossSectionExpand"].firstMatch
        XCTAssertTrue(expand.waitForExistence(timeout: Self.uiTimeout), "the chart should offer Explore")
        expand.tap()

        let canvas = app.descendants(matching: .any)["exploreCanvas"]
        XCTAssertTrue(canvas.waitForExistence(timeout: Self.uiTimeout), "Explore should show the chart")
        canvas.coordinate(withNormalizedOffset: CGVector(dx: 0.3, dy: 0.6)).tap()
        let inspector = app.descendants(matching: .any)["exploreInspector"]
        XCTAssertTrue(inspector.waitForExistence(timeout: Self.uiTimeout), "a tap should list the column")
        XCTAssertTrue(app.staticTexts.containing(NSPredicate(format: "label CONTAINS 'Terrain'")).firstMatch
            .waitForExistence(timeout: Self.uiTimeout), "the inspector lists the server's rows")
        attachScreenshot(app, "Explore-1-inspector")

        canvas.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).doubleTap()
        let zoomed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value BEGINSWITH 'zoomed'"),
                                               object: canvas)
        XCTAssertEqual(XCTWaiter.wait(for: [zoomed], timeout: Self.uiTimeout), .completed,
                       "a double-tap should zoom")
        attachScreenshot(app, "Explore-2-zoomed")
        canvas.pinch(withScale: 2, velocity: 1)
        attachScreenshot(app, "Explore-3-pinched")

        let header = app.descendants(matching: .any)["exploreInspectorHeader"].firstMatch
        let before = header.label
        app.buttons["exploreNextPoint"].firstMatch.tap()
        let moved = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label != %@", before), object: header)
        XCTAssertEqual(XCTWaiter.wait(for: [moved], timeout: Self.uiTimeout), .completed, "› should step the point")

        app.buttons["exploreSkewTToggle"].firstMatch.tap()
        XCTAssertTrue(app.descendants(matching: .any)["exploreSkewT"].waitForExistence(timeout: Self.uiTimeout),
                      "the toggle should show the sounding")
        attachScreenshot(app, "Explore-4-skewt")
        app.buttons["exploreSkewTToggle"].firstMatch.tap()

        app.buttons["exploreClose"].firstMatch.tap()
        XCTAssertTrue(app.descendants(matching: .any)["crossSectionCanvas"].waitForExistence(timeout: Self.uiTimeout),
                      "Close should return to the briefing page")
    }

    /// Journey (#1044) — cross-section compare mode. The Model menu's last
    /// entry turns it on: the family chips become a pick-one over the server's
    /// agreement (the fixture's ECMWF + GFS), Focus is hidden, and picking a
    /// model in the same menu leaves it. The screenshots are the real check of
    /// the textures.
    @MainActor
    func testCrossSectionCompareMode() throws {
        let app = launchMockApp()
        openFixture1Briefing(app)
        switchToBriefingTab(app, "Cross-Section")
        XCTAssertTrue(app.descendants(matching: .any)["crossSectionCanvas"].waitForExistence(timeout: Self.uiTimeout),
                      "cross-section canvas should render")

        let menu = app.descendants(matching: .any)["crossSectionModelMenu"].firstMatch
        XCTAssertTrue(menu.waitForExistence(timeout: Self.uiTimeout), "the Model menu should be on the chrome bar")
        menu.tap()
        let entry = app.buttons["Compare models"].firstMatch
        XCTAssertTrue(entry.waitForExistence(timeout: Self.uiTimeout), "the Model menu should offer Compare models")
        entry.tap()

        let bar = app.descendants(matching: .any)["compareBar"].firstMatch
        XCTAssertTrue(bar.waitForExistence(timeout: Self.uiTimeout), "compare mode should show its bar")
        XCTAssertTrue(app.descendants(matching: .any)["compareModel-gfs"].firstMatch.exists,
                      "the model chips should list the briefing's models")
        attachScreenshot(app, "Compare-1-icing")

        let clouds = app.descendants(matching: .any)["compareFamily-clouds"].firstMatch
        XCTAssertTrue(clouds.waitForExistence(timeout: Self.uiTimeout), "the clouds chip should be on the compare bar")
        clouds.tap()
        attachScreenshot(app, "Compare-2-clouds")

        // Press and hold opens the family's methods.
        clouds.press(forDuration: 0.8)
        let nwp = app.descendants(matching: .any)["compareMethod-square-nwp-cloud-bands"].firstMatch
        XCTAssertTrue(nwp.waitForExistence(timeout: Self.uiTimeout), "press-and-hold should open the methods row")
        nwp.tap()
        attachScreenshot(app, "Compare-3-nwp-clouds")

        // Picking a model leaves compare.
        menu.tap()
        let gfs = app.buttons["GFS"].firstMatch
        XCTAssertTrue(gfs.waitForExistence(timeout: Self.uiTimeout), "the Model menu should list GFS")
        gfs.tap()
        let gone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: bar)
        XCTAssertEqual(XCTWaiter.wait(for: [gone], timeout: Self.uiTimeout), .completed,
                       "picking a model should leave compare mode")
        XCTAssertTrue(app.descendants(matching: .any)["layerFamily-icing"].firstMatch.waitForExistence(timeout: Self.uiTimeout),
                      "the single-model layer bar should be back")
    }

    /// Journey 6 (#492) — Current Observations section. Open fixture-1, jump to
    /// the Observations scroll-spy section, and confirm the METAR/TAF/model
    /// comparison table renders. Also pins the responsive contract: the
    /// Condition/Wind axis picker exists only in compact width (iPhone), because
    /// regular width (iPad) shows both groups at once.
    @MainActor
    func testRouteObservationsSectionRenders() throws {
        let app = launchMockApp()
        openFixture1Briefing(app)

        // The D-0 observations live on the Observed tab (#661); its spy pill
        // only exists when an airport actually reported, so finding it also
        // confirms the `hasObservations` gate and the spy wiring.
        switchToBriefingTab(app, "Observed")
        let pill = app.buttons["METAR/TAF"].firstMatch
        XCTAssertTrue(pill.waitForExistence(timeout: Self.uiTimeout),
                      "the Observations spy pill should be present for the D-0 fixture")
        pill.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()

        XCTAssertTrue(app.descendants(matching: .any)["observationsSection"].waitForExistence(timeout: Self.uiTimeout),
                      "observations section should render")

        // Fixture airports appear as rows (the ⓘ button carries the label).
        XCTAssertTrue(app.buttons["LFMD details"].firstMatch.waitForExistence(timeout: Self.uiTimeout),
                      "LFMD row should render")
        XCTAssertTrue(app.buttons["LFTH details"].firstMatch.exists,
                      "LFTH row (the CONFLICTING case) should render")

        // Responsive contract: an axis *picker* on iPhone, both groups at once on
        // iPad. Keyed off the segment buttons rather than the picker's
        // accessibilityIdentifier — SwiftUI doesn't surface that identifier on a
        // `.segmented` Picker. This is also the sharper assertion: in regular
        // width "Condition"/"Wind" appear as group *headers* (static text), so
        // their presence as buttons is exactly what distinguishes the two layouts.
        let conditionSegment = app.buttons["Condition"].firstMatch
        if UIDevice.current.userInterfaceIdiom == .pad {
            XCTAssertFalse(conditionSegment.exists,
                           "regular width shows both axes, so there should be no axis picker")
            XCTAssertTrue(app.staticTexts["Condition"].firstMatch.exists,
                          "regular width should render the Condition group header")
            XCTAssertTrue(app.staticTexts["Wind"].firstMatch.exists,
                          "regular width should render the Wind group header")
        } else {
            XCTAssertTrue(conditionSegment.exists,
                          "compact width should offer the Condition/Wind axis picker")
        }

        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "Observations-Condition"
        shot.lifetime = .keepAlways
        add(shot)

        // Switch to the Wind axis (compact only) and capture that too, so the
        // crosswind capsules are covered by a visual record.
        if UIDevice.current.userInterfaceIdiom != .pad {
            let wind = app.buttons["Wind"].firstMatch
            if wind.waitForExistence(timeout: Self.probeTimeout) {
                wind.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
                let windShot = XCTAttachment(screenshot: app.screenshot())
                windShot.name = "Observations-Wind"
                windShot.lifetime = .keepAlways
                add(windShot)
            }
        }
    }

    /// Journey 6b (#492) — the per-airport ⓘ drill-down opens and shows the raw
    /// METAR/TAF plus the runway-wind breakdown (the web's obs popup).
    @MainActor
    func testRouteObservationsDetailSheet() throws {
        let app = launchMockApp()
        openFixture1Briefing(app)

        switchToBriefingTab(app, "Observed")
        let pill = app.buttons["METAR/TAF"].firstMatch
        XCTAssertTrue(pill.waitForExistence(timeout: Self.uiTimeout), "METAR/TAF spy pill should be present")
        pill.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()

        let info = app.buttons["LFTH details"].firstMatch
        XCTAssertTrue(info.waitForExistence(timeout: Self.uiTimeout), "LFTH row should render")
        info.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()

        // The sheet is titled with the ICAO and shows the raw METAR text.
        XCTAssertTrue(app.staticTexts["METAR"].firstMatch.waitForExistence(timeout: Self.uiTimeout),
                      "detail sheet should show a METAR block")
        XCTAssertTrue(app.staticTexts["Runway wind"].firstMatch.exists,
                      "detail sheet should show the runway-wind breakdown")

        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "Observations-DetailSheet"
        shot.lifetime = .keepAlways
        add(shot)
    }

    /// Journey 7 (#493) — Area Hazards (route SIGMET) section. Open fixture-1,
    /// jump to the Hazards scroll-spy section, and confirm the table renders with
    /// the severe row present. Also pins the responsive contract: the movement
    /// column is inline in regular width (iPad) and folded into the detail sheet
    /// in compact width (iPhone).
    @MainActor
    func testRouteSigmetsSectionRenders() throws {
        let app = launchMockApp()
        openFixture1Briefing(app)

        // On the Observed tab (#661). The spy pill only exists when a SIGMET
        // actually matched the corridor, so finding it also confirms the
        // `hasSigmets` gate and the spy wiring.
        switchToBriefingTab(app, "Observed")
        let pill = app.buttons["SIGMET"].firstMatch
        XCTAssertTrue(pill.waitForExistence(timeout: Self.uiTimeout),
                      "the Hazards spy pill should be present for the D-0 fixture")
        pill.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()

        XCTAssertTrue(app.descendants(matching: .any)["sigmetsSection"].waitForExistence(timeout: Self.uiTimeout),
                      "SIGMET section should render")

        // Both fixture bulletins appear as rows (the ⓘ button carries the label).
        XCTAssertTrue(app.buttons["LFMM EMBD TS details"].firstMatch.waitForExistence(timeout: Self.uiTimeout),
                      "the embedded-TS row should render")
        XCTAssertTrue(app.buttons["LFMM SEV TURB details"].firstMatch.exists,
                      "the SEV row (which drives the severe banner) should render")

        // Responsive contract: "Move" is a column header on iPad only.
        let moveHeader = app.staticTexts["Move"].firstMatch
        if UIDevice.current.userInterfaceIdiom == .pad {
            XCTAssertTrue(moveHeader.exists, "regular width should render the Move column")
        } else {
            XCTAssertFalse(moveHeader.exists,
                           "compact width folds movement into the detail sheet")
        }

        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "Sigmets-Table"
        shot.lifetime = .keepAlways
        add(shot)
    }

    /// Journey 7b (#493) — the per-SIGMET ⓘ drill-down opens and shows the raw
    /// bulletin (the web's SIGMET popup), which is the authoritative text.
    @MainActor
    func testRouteSigmetDetailSheet() throws {
        let app = launchMockApp()
        openFixture1Briefing(app)

        switchToBriefingTab(app, "Observed")
        let pill = app.buttons["SIGMET"].firstMatch
        XCTAssertTrue(pill.waitForExistence(timeout: Self.uiTimeout), "SIGMET spy pill should be present")
        pill.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()

        let info = app.buttons["LFMM SEV TURB details"].firstMatch
        XCTAssertTrue(info.waitForExistence(timeout: Self.uiTimeout), "SEV TURB row should render")
        info.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()

        XCTAssertTrue(app.staticTexts["Raw bulletin"].firstMatch.waitForExistence(timeout: Self.uiTimeout),
                      "detail sheet should show the raw bulletin block")
        XCTAssertTrue(app.staticTexts["Hazard"].firstMatch.exists,
                      "detail sheet should show the hazard meta block")

        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "Sigmets-DetailSheet"
        shot.lifetime = .keepAlways
        add(shot)
    }
}
