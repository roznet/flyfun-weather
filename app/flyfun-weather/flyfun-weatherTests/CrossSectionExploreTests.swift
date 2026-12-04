//
//  CrossSectionExploreTests.swift
//  flyfun-weatherTests
//
//  #963 — the full-screen Explore view's pure parts: the windowed transform,
//  the zoom / pan window, the pinch preview transform, point stepping, the
//  Skew-T zoom window and the server inspector rows (fixture decode + filters).
//

import CoreGraphics
import Foundation
import Testing
@testable import flyfun_weather

// 400×200 canvas, margins L50/R40/T20/B30 → plot left 50, top 20, width 310, height 150.
private let canvas = CGSize(width: 400, height: 200)

@MainActor @Suite struct WindowedCoordTransformTests {
    @Test func defaultWindowIsTheFullExtent() {
        let t = CoordTransform(size: canvas, maxDistanceNm: 100, maxAltitudeFt: 10000)
        #expect(t.distanceRange == 0...100)
        #expect(t.altitudeRange == 0...10000)
        #expect(!t.isZoomed)
        #expect(abs(t.distanceToX(50) - 205) < 1e-6)
    }

    @Test func windowMapsItsEdgesToThePlotEdges() {
        let t = CoordTransform(size: canvas, maxDistanceNm: 100, maxAltitudeFt: 10000,
                               distanceRange: 20...40, altitudeRange: 2000...6000)
        #expect(t.isZoomed)
        #expect(abs(t.distanceToX(20) - 50) < 1e-6)
        #expect(abs(t.distanceToX(40) - 360) < 1e-6)
        #expect(abs(t.altitudeToY(6000) - 20) < 1e-6)
        #expect(abs(t.altitudeToY(2000) - 170) < 1e-6)
        // Outside the window maps outside the plot: clipped, never clamped.
        #expect(t.distanceToX(10) < 50)
        #expect(t.altitudeToY(8000) < 20)
        for d in [20.0, 27.5, 40.0] { #expect(abs(t.xToDistance(t.distanceToX(d)) - d) < 1e-6) }
        for a in [2000.0, 4321.0, 6000.0] { #expect(abs(t.yToAltitude(t.altitudeToY(a)) - a) < 1e-6) }
    }

    @Test func ticksComeFromTheWindow() {
        // Full chart: the old steps (FL ticks every 5,000 ft above 15,000 ft).
        #expect(CoordTransform.altitudeTickInterval(span: 20000) == 5000)
        #expect(CoordTransform.distanceTickInterval(span: 30) == 10)
        // Zoomed: finer steps.
        #expect(CoordTransform.altitudeTickInterval(span: 3500) == 500)
        #expect(CoordTransform.distanceTickInterval(span: 8, zoomed: true) == 2)
        #expect(CoordTransform.ticks(in: 23...41, step: 5) == [25, 30, 35, 40])
        #expect(CoordTransform.ticks(in: 0...3000, step: 1000, includeLower: false) == [1000, 2000, 3000])
    }
}

@MainActor @Suite struct CrossSectionViewportTests {
    @Test func zoomKeepsTheAnchorAndRespectsLimits() {
        var vp = CrossSectionViewport(maxDistanceNm: 160, maxAltitudeFt: 15000)
        vp.zoom(distanceScale: 4, altitudeScale: 4, anchorNm: 80, anchorFt: 7500)
        #expect(vp.distanceRange == 60...100)
        #expect(vp.altitudeRange == 5625...9375)
        // Deepest zoom: 8× on distance, ≥ 3,000 ft altitude.
        vp.zoom(distanceScale: 100, altitudeScale: 100, anchorNm: 80, anchorFt: 7500)
        #expect(abs(vp.distanceSpan - 20) < 1e-9)
        #expect(abs(vp.altitudeSpan - 3000) < 1e-9)
    }

    @Test func panAndZoomStayInsideTheRoute() {
        var vp = CrossSectionViewport(maxDistanceNm: 100, maxAltitudeFt: 10000)
        vp.zoom(distanceScale: 2, altitudeScale: 1, anchorNm: 0, anchorFt: 0)
        #expect(vp.distanceRange == 0...50)
        vp.pan(distanceNm: -30, altitudeFt: 0)
        #expect(vp.distanceRange == 0...50)
        vp.pan(distanceNm: 80, altitudeFt: 0)
        #expect(vp.distanceRange == 50...100)
    }

    @Test func doubleTapTogglesAndRevealFollowsThePoint() {
        var vp = CrossSectionViewport(maxDistanceNm: 100, maxAltitudeFt: 10000)
        vp.toggleZoom(anchorNm: 50, anchorFt: 5000)
        #expect(vp.distanceRange == 25...75)
        vp.reveal(distanceNm: 90)
        #expect(vp.distanceRange == 50...100)
        vp.toggleZoom(anchorNm: 0, anchorFt: 0)
        #expect(vp.isFullExtent)
    }
}

@MainActor @Suite struct ExploreMathTests {
    private let plot = CoordTransform(size: canvas, maxDistanceNm: 100, maxAltitudeFt: 10000).plotArea

    @Test func pinchWithoutMovingZoomsAroundTheCentroid() {
        let start = CrossSectionViewport(maxDistanceNm: 100, maxAltitudeFt: 10000)
        let mid = CGPoint(x: 205, y: 95)  // 50 nm, 5,000 ft
        let vp = ExploreMath.gestureViewport(start: start, plot: plot, startCentroid: mid, centroid: mid, scale: 2)
        #expect(abs(vp.distanceRange.lowerBound - 25) < 1e-6)
        #expect(abs(vp.distanceRange.upperBound - 75) < 1e-6)
        #expect(abs(vp.altitudeRange.lowerBound - 2500) < 1e-6)
    }

    @Test func movingTwoFingersPans() {
        var start = CrossSectionViewport(maxDistanceNm: 100, maxAltitudeFt: 10000)
        start.zoom(distanceScale: 2, altitudeScale: 1, anchorNm: 50, anchorFt: 0)  // 25…75
        // Fingers move 155 px left (half the plot): the window moves 25 nm right.
        let vp = ExploreMath.gestureViewport(start: start, plot: plot,
                                             startCentroid: CGPoint(x: 205, y: 95),
                                             centroid: CGPoint(x: 50, y: 95), scale: 1)
        #expect(abs(vp.distanceRange.lowerBound - 50) < 1e-6)
    }

    @Test func previewTransformMapsCommittedPixelsToLivePixels() {
        let committed = CoordTransform(size: canvas, maxDistanceNm: 100, maxAltitudeFt: 10000)
        let live = CoordTransform(size: canvas, maxDistanceNm: 100, maxAltitudeFt: 10000,
                                  distanceRange: 30...70, altitudeRange: 1000...6000)
        let m = ExploreMath.previewTransform(committed: committed, live: live)
        for (d, a) in [(30.0, 1000.0), (55.0, 4200.0), (70.0, 6000.0)] {
            let p = CGPoint(x: committed.distanceToX(d), y: committed.altitudeToY(a)).applying(m)
            #expect(abs(p.x - live.distanceToX(d)) < 1e-6)
            #expect(abs(p.y - live.altitudeToY(a)) < 1e-6)
        }
    }

    @Test func pointStepping() {
        let d = [0.0, 20, 40, 60]
        #expect(ExploreMath.nearestIndex(d, to: 33) == 2)
        #expect(ExploreMath.step(d, from: 33, direction: 1) == 3)
        #expect(ExploreMath.step(d, from: 59, direction: 1) == 3)
        #expect(ExploreMath.step(d, from: 0, direction: -1) == 0)
        #expect(ExploreMath.nearestIndex([], to: 1) == nil)
    }

    @Test func flightLevelTextMatchesTheServer() {
        #expect(ExploreMath.flightLevelText(4000) == "4,000 ft")
        #expect(ExploreMath.flightLevelText(5000) == "FL050")
        #expect(ExploreMath.flightLevelText(12345) == "FL123")
    }

    @Test func skewTWindowNarrowsAroundTheCentre() {
        let full = SkewTWindow.make(zoom: 1, centreHPa: 700, centreTempC: 0, fullShiftDeg: 55.5)
        #expect(abs(full.pBottom - 1050) < 1e-6 && abs(full.pTop - 250) < 1e-6)
        let z2 = SkewTWindow.make(zoom: 2, centreHPa: 700, centreTempC: -5, fullShiftDeg: 55.5)
        #expect(z2.pBottom < 1050 && z2.pTop > 250)
        #expect(abs(log(z2.pBottom) - log(z2.pTop) - (log(1050.0) - log(250.0)) / 2) < 1e-9)
        #expect(abs(z2.shiftDeg - 27.75) < 1e-9)
        // Near the surface the window stays inside the full range.
        let low = SkewTWindow.make(zoom: 4, centreHPa: 1040, centreTempC: 10, fullShiftDeg: 55.5)
        #expect(abs(low.pBottom - 1050) < 1e-6)
    }
}

@MainActor @Suite struct InspectorRowsTests {
    private let rows = FixtureBriefingData.inspectorRows

    @Test func fixtureDecodesWithModelKeysVerbatim() {
        #expect(rows.version == 1)
        #expect(rows.models.keys.sorted() == ["ecmwf", "gfs"])
        #expect(rows.points.first?.waypoint == "LFMD")
        #expect(rows.models["gfs"]?.count == rows.points.count)
    }

    @Test func columnFiltersByDrawnLayers() {
        let point = rows.points[1].pointIndex
        let all = rows.column(pointIndex: point, model: "gfs",
                              enabledLayers: ["cloud-bands": true, "nwp-cloud-bands": true, "lcl": true,
                                              "thermo-convective-bg": true, "freezing-level": true])
        #expect(all.contains { $0.layer == "terrain" })  // always drawn
        #expect(all.contains { $0.layer == "lcl" })
        let none = rows.column(pointIndex: point, model: "gfs", enabledLayers: [:])
        #expect(none.map(\.layer) == ["terrain"])
        // A soft / square cloud style draws the same bands as its natural layer.
        let soft = rows.column(pointIndex: point, model: "gfs", enabledLayers: ["square-nwp-cloud-bands": true])
        #expect(soft.contains { $0.layer == "nwp-cloud-bands" })
    }

    @Test func rowsContainTheCursor() {
        let band = InspectorRow(layer: "icing-bands", group: nil, kind: .band, baseFt: 5000, topFt: 8000,
                                text: "", swatch: nil)
        #expect(band.contains(altitudeFt: 6000))
        #expect(!band.contains(altitudeFt: 9000))
        #expect(band.overlaps(altitudeRange: 7000...12000))
        #expect(!band.overlaps(altitudeRange: 9000...12000))
        let line = InspectorRow(layer: "lcl", group: nil, kind: .line, baseFt: 4000, topFt: 4000,
                                text: "", swatch: nil)
        #expect(line.contains(altitudeFt: 5400))
        #expect(!line.contains(altitudeFt: 5600))
        let column = InspectorRow(layer: "observed-surface", group: nil, kind: .column, baseFt: nil, topFt: nil,
                                  text: "", swatch: nil)
        #expect(column.contains(altitudeFt: 0) && column.overlaps(altitudeRange: 30000...40000))
    }
}
