package aero.flyfun.weather

import aero.flyfun.weather.model.InspectorRow
import aero.flyfun.weather.model.InspectorRows
import aero.flyfun.weather.model.viz.CoordTransform
import aero.flyfun.weather.model.viz.CrossSectionViewport
import aero.flyfun.weather.model.viz.ExploreMath
import aero.flyfun.weather.model.viz.SkewTWindow
import aero.flyfun.weather.data.FixtureFiles
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.ln

/**
 * #963: the full-screen Explore view's pure parts on Android, the same cases as iOS
 * `CrossSectionExploreTests`: the windowed transform, the zoom / pan window, the pinch
 * preview, point stepping, the Skew-T zoom window and the server inspector rows.
 */
class CrossSectionExploreTest {
    // 400×200 canvas, margins L50/R40/T20/B30 → plot left 50, top 20, width 310, height 150.
    private fun transform(
        d0: Double = 0.0, d1: Double = 100.0, a0: Double = 0.0, a1: Double = 10000.0,
    ) = CoordTransform(
        width = 400f, height = 200f, totalDistanceNm = 100.0, maxAltitudeFt = 10000.0,
        marginLeft = 50f, marginRight = 40f, marginTop = 20f, marginBottom = 30f,
        distanceStartNm = d0, distanceEndNm = d1, altitudeStartFt = a0, altitudeEndFt = a1,
    )

    @Test fun defaultWindowIsTheFullExtentAndClamps() {
        val t = transform()
        assertFalse(t.isZoomed)
        assertEquals(205f, t.distanceToX(50.0), 1e-3f)
        // Full extent keeps the old clamping.
        assertEquals(50f, t.distanceToX(-10.0), 1e-3f)
        assertEquals(20f, t.altitudeToY(20000.0), 1e-3f)
    }

    @Test fun windowMapsItsEdgesToThePlotEdgesAndClips() {
        val t = transform(20.0, 40.0, 2000.0, 6000.0)
        assertTrue(t.isZoomed)
        assertEquals(50f, t.distanceToX(20.0), 1e-3f)
        assertEquals(360f, t.distanceToX(40.0), 1e-3f)
        assertEquals(20f, t.altitudeToY(6000.0), 1e-3f)
        assertEquals(170f, t.altitudeToY(2000.0), 1e-3f)
        // Outside the window maps outside the plot: clipped by the caller, never clamped.
        assertTrue(t.distanceToX(10.0) < 50f)
        assertTrue(t.altitudeToY(8000.0) < 20f)
        for (d in listOf(20.0, 27.5, 40.0)) assertEquals(d, t.xToDistance(t.distanceToX(d)), 1e-3)
        for (a in listOf(2000.0, 4321.0, 6000.0)) assertEquals(a, t.yToAltitude(t.altitudeToY(a)), 1e-1)
        assertFalse(t.isDistanceVisible(41.0))
    }

    @Test fun ticksComeFromTheWindow() {
        assertEquals(5000.0, CoordTransform.altitudeTickInterval(20000.0), 0.0)
        assertEquals(500.0, CoordTransform.altitudeTickInterval(3500.0), 0.0)
        assertEquals(2.0, CoordTransform.distanceTickInterval(8.0), 0.0)
        assertEquals(listOf(25.0, 30.0, 35.0, 40.0), CoordTransform.ticks(23.0, 41.0, 5.0))
        assertEquals(listOf(1000.0, 2000.0, 3000.0), CoordTransform.ticks(0.0, 3000.0, 1000.0, includeLower = false))
    }

    @Test fun zoomKeepsTheAnchorAndRespectsLimits() {
        var vp = CrossSectionViewport(160.0, 15000.0)
        vp = vp.zoom(4.0, 4.0, 80.0, 7500.0)
        assertEquals(60.0, vp.distanceStartNm, 1e-9)
        assertEquals(100.0, vp.distanceEndNm, 1e-9)
        assertEquals(5625.0, vp.altitudeStartFt, 1e-9)
        // Deepest zoom: 8× on distance, ≥ 3,000 ft altitude.
        vp = vp.zoom(100.0, 100.0, 80.0, 7500.0)
        assertEquals(20.0, vp.distanceSpan, 1e-9)
        assertEquals(3000.0, vp.altitudeSpan, 1e-9)
    }

    @Test fun panStaysInsideTheRouteAndToggleRevealWork() {
        var vp = CrossSectionViewport(100.0, 10000.0).zoom(2.0, 1.0, 0.0, 0.0)
        assertEquals(50.0, vp.distanceEndNm, 1e-9)
        vp = vp.pan(-30.0, 0.0)
        assertEquals(0.0, vp.distanceStartNm, 1e-9)
        vp = vp.pan(80.0, 0.0)
        assertEquals(50.0, vp.distanceStartNm, 1e-9)

        var t = CrossSectionViewport(100.0, 10000.0).toggleZoom(50.0, 5000.0)
        assertEquals(25.0, t.distanceStartNm, 1e-9)
        t = t.reveal(90.0)
        assertEquals(50.0, t.distanceStartNm, 1e-9)
        assertTrue(t.toggleZoom(0.0, 0.0).isFullExtent)
    }

    @Test fun pinchWithoutMovingZoomsAroundTheCentroid() {
        val start = CrossSectionViewport(100.0, 10000.0)
        val vp = start.gesture(transform(), 205f, 95f, 205f, 95f, 2.0)
        assertEquals(25.0, vp.distanceStartNm, 1e-6)
        assertEquals(75.0, vp.distanceEndNm, 1e-6)
        assertEquals(2500.0, vp.altitudeStartFt, 1e-6)
    }

    @Test fun movingTwoFingersPans() {
        val start = CrossSectionViewport(100.0, 10000.0).zoom(2.0, 1.0, 50.0, 0.0) // 25…75
        val t = transform(start.distanceStartNm, start.distanceEndNm, start.altitudeStartFt, start.altitudeEndFt)
        // Fingers move 155 px left (half the plot): the window moves 25 nm right.
        val vp = start.gesture(t, 205f, 95f, 50f, 95f, 1.0)
        assertEquals(50.0, vp.distanceStartNm, 1e-6)
    }

    @Test fun previewMapsCommittedPixelsToLivePixels() {
        val committed = transform()
        val live = transform(30.0, 70.0, 1000.0, 6000.0)
        val m = ExploreMath.preview(committed, live)
        for ((d, a) in listOf(30.0 to 1000.0, 55.0 to 4200.0, 70.0 to 6000.0)) {
            val x = m.scaleX * committed.distanceToX(d) + m.translationX
            val y = m.scaleY * committed.altitudeToY(a) + m.translationY
            assertEquals(live.distanceToX(d), x, 1e-2f)
            assertEquals(live.altitudeToY(a), y, 1e-2f)
        }
        assertTrue(ExploreMath.preview(committed, committed).isIdentity)
    }

    @Test fun pointSteppingAndFlightLevels() {
        val d = listOf(0.0, 20.0, 40.0, 60.0)
        assertEquals(2, ExploreMath.nearestIndex(d, 33.0))
        assertEquals(3, ExploreMath.step(d, 33.0, 1))
        assertEquals(3, ExploreMath.step(d, 59.0, 1))
        assertEquals(0, ExploreMath.step(d, 0.0, -1))
        assertNull(ExploreMath.nearestIndex(emptyList(), 1.0))
        assertEquals("4,000 ft", ExploreMath.flightLevelText(4000.0))
        assertEquals("FL050", ExploreMath.flightLevelText(5000.0))
        assertEquals("FL123", ExploreMath.flightLevelText(12345.0))
    }

    @Test fun skewTWindowNarrowsAroundTheCentre() {
        val full = SkewTWindow.make(1.0, 700.0, 0.0, 55.5)
        assertEquals(1050.0, full.pBottom, 1e-6)
        assertEquals(250.0, full.pTop, 1e-6)
        val z2 = SkewTWindow.make(2.0, 700.0, -5.0, 55.5)
        assertTrue(z2.pBottom < 1050 && z2.pTop > 250)
        assertEquals((ln(1050.0) - ln(250.0)) / 2, ln(z2.pBottom) - ln(z2.pTop), 1e-9)
        assertEquals(27.75, z2.shiftDeg, 1e-9)
        val low = SkewTWindow.make(4.0, 1040.0, 10.0, 55.5)
        assertEquals(1050.0, low.pBottom, 1e-6)
    }

    @Test fun inspectorRowsDecodeAndFilter() {
        val rows = FixtureFiles.decode(InspectorRows.serializer(), "inspector-rows")
        assertEquals(1, rows.version)
        assertEquals(listOf("ecmwf", "gfs"), rows.models.keys.sorted())
        assertEquals("LFMD", rows.points.first().waypoint)
        assertEquals(rows.points.size, rows.models["gfs"]?.size)

        val point = rows.points[1].pointIndex
        val all = rows.column(point, "gfs", mapOf("cloud-bands" to true, "nwp-cloud-bands" to true,
            "lcl" to true, "thermo-convective-bg" to true, "freezing-level" to true))
        assertTrue(all.any { it.layer == "terrain" })
        assertTrue(all.any { it.layer == "lcl" })
        assertEquals(listOf("terrain"), rows.column(point, "gfs", emptyMap()).map { it.layer })
        // Android's own toggle aliases draw the same bands.
        val alias = rows.column(point, "gfs", mapOf("convective" to true))
        assertTrue(alias.any { it.layer == "thermo-convective-bg" })
    }

    @Test fun rowsContainTheCursor() {
        val band = InspectorRow(layer = "icing-bands", kind = "band", baseFt = 5000.0, topFt = 8000.0)
        assertTrue(band.contains(6000.0))
        assertFalse(band.contains(9000.0))
        assertTrue(band.overlaps(7000.0, 12000.0))
        assertFalse(band.overlaps(9000.0, 12000.0))
        val line = InspectorRow(layer = "lcl", kind = "line", baseFt = 4000.0, topFt = 4000.0)
        assertTrue(line.contains(5400.0))
        assertFalse(line.contains(5600.0))
        val column = InspectorRow(layer = "observed-surface", kind = "column")
        assertTrue(column.contains(0.0) && column.overlaps(30000.0, 40000.0))
        assertTrue(InspectorRow(layer = "x", kind = "mystery").isColumn)
    }
}
