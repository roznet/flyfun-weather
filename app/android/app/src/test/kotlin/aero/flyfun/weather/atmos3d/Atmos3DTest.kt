package aero.flyfun.weather.atmos3d

import aero.flyfun.weather.model.ForecastDayEntry
import aero.flyfun.weather.model.ForecastMapAirport
import aero.flyfun.weather.model.ForecastMapResponse
import aero.flyfun.weather.model.ForecastModelEntry
import aero.flyfun.weather.model.IsoTime
import aero.flyfun.weather.model.atmos3d.A3DAirportDot
import aero.flyfun.weather.model.atmos3d.A3DFormatException
import aero.flyfun.weather.model.atmos3d.A3DGrid
import aero.flyfun.weather.model.atmos3d.A3DLayer
import aero.flyfun.weather.model.atmos3d.A3DLegend
import aero.flyfun.weather.model.atmos3d.A3DOrbit
import aero.flyfun.weather.model.atmos3d.A3DPreset
import aero.flyfun.weather.model.atmos3d.A3DPrimitive
import aero.flyfun.weather.model.atmos3d.A3DProjection
import aero.flyfun.weather.model.atmos3d.A3DSceneBuilder
import aero.flyfun.weather.model.atmos3d.A3DSettings
import aero.flyfun.weather.model.atmos3d.A3DStepData
import aero.flyfun.weather.model.atmos3d.A3DWind
import aero.flyfun.weather.model.atmos3d.Atmos3DLink
import aero.flyfun.weather.model.atmos3d.Atmos3DLru
import aero.flyfun.weather.model.atmos3d.Atmos3DManifest
import aero.flyfun.weather.model.atmos3d.Atmos3DRun
import aero.flyfun.weather.model.atmos3d.Atmos3DStepChoice
import aero.flyfun.weather.model.atmos3d.Atmos3DStepEntry
import aero.flyfun.weather.model.atmos3d.atmos3dModel
import aero.flyfun.weather.model.atmos3d.bilinear
import aero.flyfun.weather.model.atmos3d.cellInside
import aero.flyfun.weather.model.atmos3d.chooseStepAtValid
import aero.flyfun.weather.model.atmos3d.chooseStepForLink
import aero.flyfun.weather.model.atmos3d.contourSegments
import aero.flyfun.weather.model.atmos3d.decodeA3D
import aero.flyfun.weather.model.atmos3d.longestFrontNear
import aero.flyfun.weather.model.atmos3d.lowestLow
import aero.flyfun.weather.model.atmos3d.presetsFor
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * The Android `.a3d` reader and the 3D Synoptic scene's pure parts (#1088) on the fixture the
 * server's encoder writes (`scripts/export_atmos3d_fixture.py`), the same file the web and iOS
 * readers are tested on, so the four readers cannot drift apart.
 */
class Atmos3DTest {
    private fun fixture(name: String): File =
        listOf("../../../web/tests/fixtures/atmos3d/$name", "../../web/tests/fixtures/atmos3d/$name")
            .map { File(it) }.firstOrNull { it.exists() }
            ?: error("web/tests/fixtures/atmos3d/$name not found from ${File(".").absolutePath}")

    private val bytes: ByteArray by lazy { fixture("step.a3d").readBytes() }
    private val expected: JsonObject by lazy { Json.parseToJsonElement(fixture("step.expected.json").readText()).jsonObject }

    private fun step() = A3DStepData(decodeA3D(bytes))

    private fun assertThrowsFormat(match: String, block: () -> Unit) {
        try {
            block()
            fail("expected A3DFormatException ($match)")
        } catch (e: A3DFormatException) {
            assertTrue("'${e.message}' should mention '$match'", e.message!!.contains(match))
        }
    }

    // --- reader ------------------------------------------------------------------------------

    @Test
    fun `reads every array and the header the server decoder reads`() {
        val s = decodeA3D(bytes)
        val want = expected["arrays"]!!.jsonObject
        assertEquals(want.keys.sorted(), s.arrays.keys.sorted())
        for ((name, values) in want) {
            val got = s.arrays.getValue(name)
            val list = values.jsonArray
            assertEquals(name, list.size, got.size)
            list.forEachIndexed { i, w ->
                if (w is JsonNull) assertTrue("$name[$i] is NaN", got[i].isNaN())
                else assertEquals("$name[$i]", w.jsonPrimitive.doubleOrNull!!, got[i].toDouble(), 1e-3)
            }
        }
        val h = expected["header"]!!.jsonObject
        assertEquals(h["model"]!!.jsonPrimitive.content, s.header.model)
        assertEquals(h["init"]!!.jsonPrimitive.content, s.header.init)
        assertEquals(h["valid"]!!.jsonPrimitive.content, s.header.valid)
        assertEquals(h["step"]!!.jsonPrimitive.content.toInt(), s.header.step)
        assertEquals(listOf(925, 850, 700), s.header.levels)
        assertEquals(2, s.header.centres.size)
        assertTrue(s.header.centres[1].outside)
        assertNull(s.header.centres[1].closedBy)
        val t = s.header.towers.single()
        assertEquals("moderate", t.strength)
        assertEquals(true, t.lightning)
        assertEquals(0.31, t.lightningMax!!, 1e-9)
        val fr = s.header.fronts!!
        assertEquals("ok", fr.status)
        val cold = fr.levels.getValue("925").single()
        assertEquals(3, cold.points.size)
        assertNull(cold.points[2].zM)
        assertEquals(0, cold.links.single().upperLine)
        assertEquals(listOf(0 to 1, 1 to 1), cold.symbols)
        assertEquals(18000.0, (s.header.rules["column_min_top_ft"] as JsonPrimitive).doubleOrNull!!, 0.0)
    }

    @Test
    fun `refuses torn and forged files`() {
        assertThrowsFormat("too short") { decodeA3D(bytes.copyOf(6)) }
        assertThrowsFormat("magic") { decodeA3D(bytes.copyOf().also { it[0] = 0x58 }) }
        assertThrowsFormat("outside the file") { decodeA3D(bytes.copyOf(bytes.size - 8)) }
        val huge = bytes.copyOf()
        ByteBuffer.wrap(huge).order(ByteOrder.LITTLE_ENDIAN).putInt(4, 1 shl 30)
        assertThrowsFormat("past end") { decodeA3D(huge) }
    }

    /**
     * Rewrite the header, space-padded to a multiple of 4 so the array block stays aligned; array
     * offsets are relative to that block, so the body is kept as is. The fixture's header has no
     * spare room since #1087, so an edit that lengthens it gets a longer header.
     */
    private fun forge(edit: (MutableMap<String, kotlinx.serialization.json.JsonElement>) -> Unit): ByteArray {
        val hlen = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN).getInt(4)
        val h = Json.parseToJsonElement(String(bytes, 8, hlen, Charsets.UTF_8)).jsonObject.toMutableMap()
        edit(h)
        val raw = JsonObject(h).toString().toByteArray(Charsets.UTF_8)
        val newLen = maxOf(hlen, (raw.size + 3) / 4 * 4)
        val text = raw + ByteArray(newLen - raw.size) { ' '.code.toByte() }
        val out = ByteArray(8 + newLen + (bytes.size - 8 - hlen))
        bytes.copyInto(out, 0, 0, 4)
        ByteBuffer.wrap(out).order(ByteOrder.LITTLE_ENDIAN).putInt(4, newLen)
        text.copyInto(out, 8)
        bytes.copyInto(out, 8 + newLen, 8 + hlen)
        return out
    }

    @Test
    fun `refuses a bad array spec and an unknown format`() {
        fun withShape(shape: kotlinx.serialization.json.JsonElement) = forge { h ->
            val arrays = h.getValue("arrays").jsonArray.toMutableList()
            arrays[0] = JsonObject(arrays[0].jsonObject + ("shape" to shape))
            h["arrays"] = JsonArray(arrays)
        }
        assertThrowsFormat("bad shape") { decodeA3D(withShape(JsonPrimitive("3x4"))) }
        assertThrowsFormat("bad shape") { decodeA3D(withShape(JsonArray(listOf(JsonPrimitive(3), JsonPrimitive(4.5))))) }
        assertThrowsFormat("unknown format") { decodeA3D(forge { it["format"] = JsonPrimitive(2) }) }
        val badDtype = forge { h ->
            val arrays = h.getValue("arrays").jsonArray.toMutableList()
            arrays[0] = JsonObject(arrays[0].jsonObject + ("dtype" to JsonPrimitive("float64")))
            h["arrays"] = JsonArray(arrays)
        }
        assertThrowsFormat("unknown dtype") { decodeA3D(badDtype) }
    }

    @Test
    fun `ignores unknown header keys and treats every array but msl as optional`() {
        // Swap a long key for an unknown short one (the header is rewritten in place, same length).
        val extra = forge { h -> h.remove("provenance"); h["future_key"] = JsonPrimitive(1) }
        assertEquals("ecmwf", decodeA3D(extra).header.model)
        // Dropping the specs of every array but msl still reads.
        val few = forge { h ->
            h["arrays"] = JsonArray(h.getValue("arrays").jsonArray.filter { it.jsonObject["name"]!!.jsonPrimitive.content == "msl" })
        }
        val s = A3DStepData(decodeA3D(few))
        assertTrue(s.levels.isEmpty())
        assertNull(s.wide)
        assertTrue(A3DSceneBuilder(s, A3DSettings(), null, emptyList()).build().batches.isNotEmpty())
    }

    // --- step data and geometry --------------------------------------------------------------

    @Test
    fun `exposes levels, winds and the wide frame`() {
        val s = step()
        assertEquals(listOf(925, 850, 700), s.levels)
        assertEquals(listOf(925, 850, 700), s.u.keys.toList())
        assertEquals(A3DGrid(45.0, 0.0, 1.0, 1.0, 3, 4), s.grid)
        assertEquals(1, s.frontLines(925).size)
        assertTrue(s.frontLines(500).isEmpty())
        assertEquals(1000 + 2.5 - 1.3, s.mslAt(46.0, 1.0), 0.05)
        assertEquals(995 + 1 + 0.35, s.mslAt(44.5, -0.5), 0.05)
    }

    @Test
    fun `samples, contours and masks like the web`() {
        val g = A3DGrid(0.0, 0.0, 1.0, 1.0, 2, 2)
        val f = floatArrayOf(0f, 10f, 20f, 30f)
        assertEquals(15.0, bilinear(f, g, 0.5, 0.5), 1e-9)
        assertEquals(30.0, bilinear(f, g, 1.0, 1.0), 1e-9)
        assertTrue(bilinear(f, g, -0.1, 0.0).isNaN())
        val g3 = A3DGrid(0.0, 0.0, 1.0, 1.0, 3, 3)
        val ramp = floatArrayOf(1000f, 1002f, 1004f, 1000f, 1002f, 1004f, 1000f, 1002f, 1004f)
        val seg = contourSegments(ramp, g3, listOf(1003.0))
        assertEquals(8, seg.size)
        for (k in 1 until seg.size step 2) assertEquals(1.5, seg[k], 1e-9)
        assertEquals(0, contourSegments(ramp, g3, listOf(1003.0)) { _, _ -> true }.size)
        assertEquals(0, contourSegments(ramp.copyOf().also { it[4] = Float.NaN }, g3, listOf(1003.0)).size)
        val s = step()
        assertTrue(cellInside(s.wideGrid, s.grid, 1, 1))
        assertFalse(cellInside(s.wideGrid, s.grid, 0, 0))
    }

    @Test
    fun `projection round-trips and north is minus z`() {
        val p = A3DProjection
        assertEquals(-12.5, p.lonOf(p.px(-12.5)), 1e-9)
        assertEquals(63.0, p.latOf(p.pz(63.0)), 1e-9)
        assertTrue(p.pz(50.0) < 0)
    }

    @Test
    fun `presets find the deepest low and the longest nearby front`() {
        val s = step()
        val low = lowestLow(s.header.centres)!!
        assertEquals(989.0, low.mslHpa, 0.0)
        assertTrue(low.outside)
        val near = longestFrontNear(s.frontLines(925), 46.0, 1.5)!!
        assertEquals("cold", near.line.kind)
        assertEquals(46.0, near.lat, 0.0)
        assertNull(longestFrontNear(emptyList(), 46.0, 1.5))
        assertEquals(A3DPreset.entries.toSet(), presetsFor(s, A3DOrbit.OVERVIEW).keys)
        assertEquals(setOf(A3DPreset.OVERVIEW), presetsFor(null, A3DOrbit.OVERVIEW).keys)
    }

    // --- step choice and cache ---------------------------------------------------------------

    private fun run(init: String, hours: List<Int>, model: String = "ecmwf"): Atmos3DRun {
        val initMs = IsoTime.parseEpochMs(init)!!
        return Atmos3DRun(model = model, init = init, steps = hours.map {
            Atmos3DStepEntry(it, java.time.Instant.ofEpochMilli(initMs + it * 3_600_000L).toString())
        })
    }

    @Test
    fun `chooses the newest run with a step at the valid time, never a neighbouring hour`() {
        val m = Atmos3DManifest("ecmwf", listOf(run("2026-12-11T12:00:00Z", listOf(0, 3, 6, 9, 12, 15)), run("2026-12-12T00:00:00Z", listOf(0, 3, 6))))
        val at = { iso: String -> chooseStepAtValid(m, IsoTime.parseEpochMs(iso)!!) }
        val c = at("2026-12-12T03:00:00Z") as Atmos3DStepChoice.Step
        assertEquals("2026-12-12T00:00:00Z", c.run.init)
        assertEquals(3, c.step.hour)
        val older = at("2026-12-12T00:00:00Z") as Atmos3DStepChoice.Step
        // +0 h of the newest run: the older run's +12 h at that exact time, not a neighbouring hour.
        assertEquals("2026-12-11T12:00:00Z", older.run.init)
        assertEquals(12, older.step.hour)
        // Only +0 h covers it: that run's first later step (no rain rate at +0 h).
        val only0 = chooseStepAtValid(Atmos3DManifest("ecmwf", listOf(run("2026-12-12T00:00:00Z", listOf(0, 3, 6)))), IsoTime.parseEpochMs("2026-12-12T00:00:00Z")!!) as Atmos3DStepChoice.Step
        assertEquals(3, only0.step.hour)
        assertEquals("2026-12-11T12:00:00Z", (at("2026-12-11T21:00:00Z") as Atmos3DStepChoice.Step).run.init)
        assertTrue(at("2026-12-12T04:00:00Z") is Atmos3DStepChoice.None)
        assertTrue(chooseStepAtValid(Atmos3DManifest("ecmwf", emptyList()), 0) is Atmos3DStepChoice.None)
        assertEquals("icon", atmos3dModel("icon"))
        assertEquals("ecmwf", atmos3dModel("gfs"))
        assertEquals("ecmwf", atmos3dModel(null))
    }

    @Test
    fun `the step cache keeps the most recent`() {
        val cache = Atmos3DLru<Int>(2)
        cache.put("a", 1)
        cache.put("b", 2)
        assertEquals(1, cache.get("a"))
        cache.put("c", 3)
        assertFalse(cache.contains("b"))
        assertTrue(cache.contains("a"))
        assertEquals(2, cache.size)
    }

    // --- scene ---------------------------------------------------------------------------------

    @Test
    fun `builds every layer of the fixture`() {
        val s = step()
        val dot = A3DAirportDot("ZZAA", 46.0, 1.0, "MVFR", 1100.0, 4200.0)
        val built = A3DSceneBuilder(s, A3DSettings(layers = A3DLayer.entries.toSet()), null, listOf(dot)).build()
        val layers = built.batches.map { it.layer }.toSet()
        for (k in listOf("base", "isobars", "fronts", "clouds", "cells", "convection", "freezing", "m10", "precip", "airports")) {
            assertTrue("layer $k drawn", k in layers)
        }
        // Puffs: one per cell and level with cover >= 50 % (the default threshold).
        val want = s.cc.sumOf { cc -> cc.count { it >= 50f } }
        assertEquals(want, built.puffCount)
        for (b in built.batches) {
            assertEquals(0, b.positions.size % 3)
            assertEquals(b.positions.size / 3 * 4, b.colors.size)
            assertTrue("finite positions in ${b.layer}", b.positions.all { it.isFinite() })
            b.indices?.let { idx -> assertTrue(idx.all { it in 0 until b.vertexCount }) }
            if (b.primitive == A3DPrimitive.POINTS) assertEquals(b.vertexCount, b.pointSizes!!.size)
        }
        // The tower flickers: it has lightning.
        assertNotNull(built.lightning)
        assertTrue(built.labels.any { it.text.startsWith("CB FL") })
        assertTrue(built.labels.any { it.text == "L 989 · centre outside frame" })
        assertEquals(3, built.airportPositions.size)
    }

    @Test
    fun `wind ribbons move and stay finite`() {
        val s = step()
        val built = A3DSceneBuilder(s, A3DSettings(), null, emptyList()).build()
        val w = A3DWind(50)
        w.set(s, 850, built.heightAt)
        assertTrue(w.active)
        w.step(0.05)
        assertTrue(w.batch.positions.all { it.isFinite() })
        assertTrue(w.batch.colors.any { it > 0f })
        w.set(s, 250, built.heightAt)
        assertFalse(w.active)
    }

    // --- legend and airports -------------------------------------------------------------------

    @Test
    fun `wind labels name the flight level`() {
        assertEquals("Wind FL50 (850 hPa)", A3DSettings.windLabel(850))
        assertEquals("Wind FL340 (250 hPa)", A3DSettings.windLabel(250))
        assertEquals("Wind off", A3DSettings.windLabel(0))
        assertEquals("Wind 600 hPa", A3DSettings.windLabel(600))
    }

    @Test
    fun `airport dots use the nearest ECMWF map hour`() {
        val now = IsoTime.parseEpochMs("2026-12-12T08:00:00Z")!!
        val days = listOf(
            ForecastDayEntry(day = 0, date = "2026-12-12", hours = listOf(6, 9, 12, 15, 18), models = listOf("ecmwf", "gfs")),
            ForecastDayEntry(day = 1, date = "2026-12-13", hours = listOf(6, 9, 12, 15, 18), models = listOf("gfs")),
        )
        fun slot(iso: String, d: List<ForecastDayEntry>? = days) = A3DLegend.nearestMapSlot(IsoTime.parseEpochMs(iso)!!, now, d)
        assertEquals(A3DLegend.MapSlot.Slot(0, 12, IsoTime.parseEpochMs("2026-12-12T12:00:00Z")!!), slot("2026-12-12T12:00:00Z"))
        assertEquals(18, (slot("2026-12-12T21:00:00Z") as A3DLegend.MapSlot.Slot).hour)
        assertEquals(12, (slot("2026-12-12T13:30:00Z") as A3DLegend.MapSlot.Slot).hour)
        assertTrue((slot("2026-12-13T03:00:00Z") as A3DLegend.MapSlot.None).reason.contains("within 6 h"))
        assertTrue((slot("2026-12-12T12:00:00Z", null) as A3DLegend.MapSlot.None).reason.contains("no ECMWF data"))

        val resp = ForecastMapResponse(
            forecastTime = "2026-12-12T12:00:00+00:00",
            airports = listOf(
                ForecastMapAirport("ZZAA", 49.0, 2.0, models = mapOf("ecmwf" to ForecastModelEntry(ceilingFt = 1100.0, visibilityM = 4200.0, flightCategory = "MVFR"))),
                ForecastMapAirport("ZZBB", 50.0, 3.0, models = mapOf("ecmwf" to ForecastModelEntry(flightCategory = "VFR"))),
                ForecastMapAirport("ZZCC", 51.0, 4.0, models = mapOf("gfs" to ForecastModelEntry(ceilingFt = 500.0, flightCategory = "IFR"))),
            ),
        )
        val dots = A3DLegend.airportDots(resp)
        assertEquals(listOf("ZZAA"), dots.map { it.icao })
        assertEquals("ZZAA · MVFR · ceiling 1,100 ft · vis 4.2 km (ECMWF)", A3DLegend.airportTip(dots[0]))
        assertEquals("ZZAA · MVFR · ceiling 1,100 ft · vis 4.2 km (ECMWF 18Z)", A3DLegend.airportTip(dots[0], 18))
        assertTrue(A3DLegend.responseMatches(resp, IsoTime.parseEpochMs("2026-12-12T12:00:00Z")!!))
        assertFalse(A3DLegend.responseMatches(resp, IsoTime.parseEpochMs("2026-12-12T15:00:00Z")!!))
    }

    @Test
    fun `legend names the model and run details count the step`() {
        val h = step().header
        val items = A3DLegend.items(h, A3DSettings())
        assertTrue(items.any { it.title == "Fronts (experimental)" && it.text.contains("Hewson default gate on ECMWF") })
        assertTrue(items.first { it.title == "Convection column (CB)" }.text.contains("FL180"))
        val rows = A3DLegend.runDetails(h, A3DSettings(), 1234, 0, "loading", null, null)
        assertEquals("ECMWF run Sat 12 Dec 00Z · valid Sat 12 Dec 12Z (+12 h)", rows[0])
        assertTrue(rows.contains("1,234 cloud cells ≥ 50 %"))
        assertTrue(rows.contains("Airports loading…"))
        assertTrue(A3DLegend.notes(h, null).isEmpty())
    }

    @Test
    fun `a Synoptic 3D link carries model, run, hour and the layer overrides`() {
        val q = mapOf(
            "syn.mode" to "3d", "syn.model" to "icon", "syn.init" to "2026-12-12T00:00:00Z", "syn.hour" to "6",
            "syn.l3d" to "icing,-fronts,bogus", "syn.wind3d" to "300", "syn.cloud3d" to "31", "syn.vex" to "120",
        )
        val link = Atmos3DLink.fromQuery { q[it] }!!
        assertEquals("icon", link.model)
        assertEquals(6, link.hour)
        assertTrue(link.settings.on(A3DLayer.ICING))
        assertFalse(link.settings.on(A3DLayer.FRONTS))
        assertEquals(300, link.settings.wind)
        assertEquals(A3DSettings.DEFAULT_CLOUD_MIN, link.settings.cloudMin) // 31 is not a choice
        assertEquals(120, link.settings.vex)
        assertEquals("-fronts,icing", link.settings.layerOverrides()) // in layer order, as the web
        assertEquals("", A3DSettings().layerOverrides())
        assertNull(Atmos3DLink.fromQuery { if (it == "syn.mode") "2d" else null })

        val m = Atmos3DManifest("ecmwf", listOf(run("2026-12-11T12:00:00Z", listOf(0, 3, 6, 9, 12, 15)), run("2026-12-12T00:00:00Z", listOf(0, 3, 6))))
        val same = chooseStepForLink(m, "ecmwf", "2026-12-11T12:00:00Z", 9) as Atmos3DStepChoice.Step
        assertEquals("2026-12-11T12:00:00Z", same.run.init)
        // Another model's run: the 3D run with that exact valid time after +0 h (12-11 12Z +12 h,
        // not the 12-12 00Z run's +0 h moved to a neighbouring hour).
        val other = chooseStepForLink(m, "icon", "2026-12-11T18:00:00Z", 6) as Atmos3DStepChoice.Step
        assertEquals("2026-12-11T12:00:00Z", other.run.init)
        assertEquals(12, other.step.hour)
        assertEquals("2026-12-12T00:00:00Z", (chooseStepForLink(m, "ecmwf", null, 3) as Atmos3DStepChoice.Step).run.init)
        assertTrue(chooseStepForLink(m, "icon", "2026-12-11T18:00:00Z", 7) is Atmos3DStepChoice.None)
    }
}
