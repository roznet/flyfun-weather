package aero.flyfun.weather.atmos3d

import aero.flyfun.weather.model.atmos3d.A3DCloudRules
import aero.flyfun.weather.model.atmos3d.A3DClouds
import aero.flyfun.weather.model.atmos3d.A3DStepData
import aero.flyfun.weather.model.atmos3d.decodeA3D
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.double
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import kotlin.math.abs
import kotlin.math.max

/**
 * #1162: cloud puffs (extra cloud levels, lifting off the model ground, merging over the cap) give
 * the same puffs as the web (`web/tests/fixtures/atmos3d/puffs.expected.json`, written by the web's
 * `atmos3d-clouds.test.ts`) and as iOS.
 */
class A3DCloudsTest {
    private fun fixture(name: String): File =
        listOf("../../../web/tests/fixtures/atmos3d/$name", "../../web/tests/fixtures/atmos3d/$name")
            .map { File(it) }.firstOrNull { it.exists() }
            ?: error("web/tests/fixtures/atmos3d/$name not found from ${File(".").absolutePath}")

    private fun step(): A3DStepData = A3DStepData(decodeA3D(fixture("step.a3d").readBytes()))

    @Test
    fun `draws the header cloud levels with levels, bottom up`() {
        val s = step()
        assertEquals(listOf(925, 850, 700), s.levels)
        assertEquals(listOf(925, 850, 800, 700), s.cloudLevels)
        assertEquals(listOf(800), s.header.cloudLevels)
    }

    @Test
    fun `lifts the buried cell and counts every cloud cell`() {
        val s = step()
        val d = A3DClouds.candidates(s, 30f)
        assertEquals(1, d.count { it.l == s.cloudLevels.size })
        assertEquals(s.cloudCc.sumOf { cc -> cc.count { it >= 30f } }, d.sumOf { it.w })
        val zs = s.zs!!
        for (c in d) {
            val z = zs[c.i * s.grid.nlon + c.j].toDouble()
            if (!z.isNaN()) assertTrue(c.jh >= z + A3DCloudRules.GROUND_CLEARANCE_M - 1e-9)
        }
    }

    @Test
    fun `matches the web puffs`() {
        val cases = Json.parseToJsonElement(fixture("puffs.expected.json").readText()).jsonArray
        val s = step()
        assertEquals(4, cases.size)
        for (e in cases) {
            val c = e.jsonObject
            val cloudMin = c.getValue("cloudMin").jsonPrimitive.double
            val cap = c.getValue("max").jsonPrimitive.int
            val blocks = c.getValue("blocks").jsonObject
            val want = c.getValue("puffs").jsonArray
            val got = A3DClouds.puffs(s, cloudMin.toFloat(), cap)
            assertEquals("low block $cap", blocks.getValue("low").jsonPrimitive.int, got.blockLow)
            assertEquals("high block $cap", blocks.getValue("high").jsonPrimitive.int, got.blockHigh)
            assertEquals(c.getValue("cellCount").jsonPrimitive.int, got.cellCount)
            assertEquals("count $cloudMin $cap", want.size, got.count)
            for ((k, w) in want.withIndex()) {
                val row = doubleArrayOf(
                    got.at[k * 3], got.at[k * 3 + 1], got.at[k * 3 + 2], got.cover[k], got.grey[k], got.span[k],
                    got.box[k * 4 + 2], got.box[k * 4 + 3],
                )
                for ((x, y) in row.zip(w.jsonArray.map { it.jsonPrimitive.double })) {
                    assertTrue("puff $k of $cap: $x vs $y", abs(x - y) <= 2e-4 * max(1.0, abs(y)))
                }
            }
        }
    }
}
