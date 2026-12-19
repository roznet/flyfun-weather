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
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import kotlin.math.hypot
import kotlin.random.Random

/**
 * #1111 — the seasonal visitor's pure rules (day gate, level, flight) and model: the same cases as
 * the web's atmos3d-seasonal.test.ts and the iOS A3DSeasonalTests.swift.
 */
class A3DSeasonalTest {
    private val g = A3DGrid(35.0, -17.5, 0.25, 0.25, 99, 229)
    private fun field(v: Float) = FloatArray(g.nlat * g.nlon) { v }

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

    @Test fun rides300OrTheHighestWindLevel() {
        assertEquals(300, A3DSeasonalPath.pickLevel(listOf(925, 850, 300, 250)))
        assertEquals(500, A3DSeasonalPath.pickLevel(listOf(925, 850, 500)))
        assertNull(A3DSeasonalPath.pickLevel(emptyList()))
    }

    @Test fun driftsWithTheWind() {
        val s = A3DSeasonalPath.start(g)
        val lon0 = s.lon
        A3DSeasonalPath.step(s, g, field(60f), field(0f), 1.0) { 0.5 }
        assertTrue(s.lon > lon0 + 0.5)
        assertTrue(s.track > 0)
    }

    @Test fun staysInTheLatticeInAGaleAndComesBack() {
        val s = A3DSeasonalPath.start(g)
        val rng = Random(7)
        val u = field(90f)
        val v = field(-40f)
        var inner = 0
        repeat(20_000) {
            A3DSeasonalPath.step(s, g, u, v, 0.03) { rng.nextDouble() }
            assertTrue(s.lat >= g.lat0 && s.lat <= g.latMax && s.lon >= g.lon0 && s.lon <= g.lonMax)
            if (s.lon < g.lonMax - A3DSeasonalPath.EDGE_DEG && s.lat > g.lat0 + A3DSeasonalPath.EDGE_DEG) inner++
        }
        assertTrue(inner > 5_000)
    }

    @Test fun keepsFlyingWithoutWindData() {
        val s = A3DSeasonalPath.start(g)
        val nan = field(Float.NaN)
        val lat0 = s.lat
        val lon0 = s.lon
        repeat(50) { A3DSeasonalPath.step(s, g, nan, nan, 0.05) { 0.5 } }
        assertTrue(s.lat.isFinite() && s.lon.isFinite())
        assertTrue(hypot(s.lat - lat0, s.lon - lon0) > 0)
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
