package aero.flyfun.weather.atmos3d

import aero.flyfun.weather.model.atmos3d.A3DGrid
import aero.flyfun.weather.model.atmos3d.A3DSeasonal
import aero.flyfun.weather.model.atmos3d.A3DSeasonalPath
import aero.flyfun.weather.model.atmos3d.A3DStep
import aero.flyfun.weather.model.atmos3d.A3DStepData
import aero.flyfun.weather.model.atmos3d.decodeA3D
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min
import kotlin.random.Random

/**
 * #1111 — the seasonal visitor's pure rules (day gate, level, flight) and model: the same cases as
 * the web's atmos3d-seasonal.test.ts and the iOS A3DSeasonalTests.swift.
 */
class A3DSeasonalTest {
    private val g = A3DGrid(35.0, -17.5, 0.25, 0.25, 99, 229)

    private fun fixture(name: String): File =
        listOf("../../../web/tests/fixtures/atmos3d/$name", "../../web/tests/fixtures/atmos3d/$name")
            .map { File(it) }.firstOrNull { it.exists() }
            ?: error("web/tests/fixtures/atmos3d/$name not found from ${File(".").absolutePath}")

    private fun step(valid: String): A3DStepData {
        val raw = decodeA3D(fixture("step.a3d").readBytes())
        return A3DStepData(A3DStep(raw.header.copy(valid = valid), raw.arrays))
    }

    @Test fun fliesOnly24And25DecemberUtc() {
        assertTrue(A3DSeasonalPath.isDay("2026-12-24T00:00:00Z"))
        assertTrue(A3DSeasonalPath.isDay("2026-12-25T21:00:00Z"))
        assertFalse(A3DSeasonalPath.isDay("2026-12-23T21:00:00Z"))
        assertFalse(A3DSeasonalPath.isDay("2026-12-26T00:00:00Z"))
        assertFalse(A3DSeasonalPath.isDay("2026-11-24T12:00:00Z"))
        assertFalse(A3DSeasonalPath.isDay(null))
        assertFalse(A3DSeasonalPath.isDay("not a date"))
    }

    @Test fun fliesAtASteadyPaceAlongItsHeading() {
        val s = A3DSeasonalPath.start(g)
        val lon0 = s.lon
        A3DSeasonalPath.step(s, g, 1.0) { 0.5 } // heading east, no wander
        assertTrue(s.lon > lon0 + 0.5)
        assertTrue(s.track > 0)
    }

    @Test fun neverLeavesTheLatticeRoamsAndNeverFlickersAtAnEdge() {
        val s = A3DSeasonalPath.start(g)
        val rng = Random(7)
        var inner = 0
        var pinned = 0
        var flips = 0
        var minLon = s.lon
        var maxLon = s.lon
        repeat(20_000) {
            val before = s.track
            A3DSeasonalPath.step(s, g, 1.0 / 60) { rng.nextDouble() }
            assertTrue(s.lat >= g.lat0 && s.lat <= g.latMax && s.lon >= g.lon0 && s.lon <= g.lonMax)
            val e = A3DSeasonalPath.edgeness(g, s.lat, s.lon)
            if (e < 0.5) inner++
            if (e > 0.9) pinned++
            if (abs(A3DSeasonalPath.angleTo(before, s.track)) > 0.2) flips++
            minLon = min(minLon, s.lon)
            maxLon = max(maxLon, s.lon)
        }
        assertTrue("inner $inner", inner > 15_000)
        assertTrue("pinned $pinned", pinned < 1_000)
        assertEquals(0, flips)
        assertTrue(maxLon - minLon > 20)
    }

    @Test fun cruisesAboveTheHighestCloudLevelAndEveryTowerTop() {
        val gh = floatArrayOf(11800f, Float.NaN, 12350f, 11900f)
        val c = A3DSeasonalPath.CLEARANCE_M
        assertEquals(12350 + c, A3DSeasonalPath.cruiseM(gh, listOf(9000.0, 10500.0)), 0.0)
        assertEquals(13600 + c, A3DSeasonalPath.cruiseM(gh, listOf(13600.0, Double.NaN)), 0.0)
        assertEquals(A3DSeasonalPath.FALLBACK_M + c, A3DSeasonalPath.cruiseM(null, emptyList()), 0.0)
    }

    @Test fun modelIsActiveOnItsDaysAndStillWithReducedMotion() {
        val live = A3DSeasonal(still = false)
        assertTrue(live.mesh.indices!!.all { it < live.mesh.vertexCount })
        live.set(step("2026-12-20T12:00:00Z")) { _, _, m -> m / 1000 }
        assertFalse(live.active)
        assertFalse(live.step(0.1))
        live.set(step("2026-12-24T12:00:00Z")) { _, _, m -> m / 1000 }
        assertTrue(live.active && live.moving)
        val p0 = live.mesh.positions.copyOf()
        repeat(20) { live.step(0.05) }
        assertFalse(p0.contentEquals(live.mesh.positions))
        assertTrue(live.mesh.positions.all { it.isFinite() })

        val still = A3DSeasonal(still = true)
        still.set(step("2026-12-25T06:00:00Z")) { _, _, m -> m / 1000 }
        assertTrue(still.active && !still.moving)
        val q0 = still.mesh.positions.copyOf()
        assertFalse(still.step(0.05))
        assertArrayEquals(q0, still.mesh.positions, 0f)
    }
}
