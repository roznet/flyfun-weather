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
import aero.flyfun.weather.model.atmos3d.A3DRoute
import aero.flyfun.weather.model.atmos3d.A3DRoute3D
import aero.flyfun.weather.model.atmos3d.A3DRouteRef
import aero.flyfun.weather.model.atmos3d.A3DSceneBuilder
import aero.flyfun.weather.model.atmos3d.A3DSettings
import aero.flyfun.weather.model.atmos3d.A3DStyle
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
import aero.flyfun.weather.model.atmos3d.chooseStepNearDeparture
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
        assertEquals(setOf(A3DPreset.OVERVIEW, A3DPreset.LOWEST_LOW, A3DPreset.LONGEST_FRONT), presetsFor(s, A3DOrbit.OVERVIEW).keys)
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

    /** Falling precipitation (#1099): the same drops as the web's `precipDrops` on the shared
     *  fixture, flat paper (dip and terrain off), vex 60 (web tests/unit/atmos3d-precip.test.ts). */
    @Test
    fun `precip drops match the web`() {
        val s = step()
        val layers = A3DSettings().layers - A3DLayer.DIP - A3DLayer.TERRAIN
        val built = A3DSceneBuilder(s, A3DSettings(layers = layers, vex = 60), null, emptyList()).build()
        val precip = built.batches.filter { it.layer == "precip" }
        assertEquals(24, built.dropCount)
        assertEquals(48, precip.sumOf { it.vertexCount })
        val steady = precip.first { it.fallSway == 0f }
        assertEquals(12, steady.vertexCount)
        val want = floatArrayOf(2.325f, 0.5764f, 4.5f, 0f, 2.325f, 0.5764f, 4.5f, 1.1625f)
        val fall = steady.fall!!
        for (k in want.indices) assertEquals("fall[$k]", want[k], fall[k], 1e-3f)
        val spans = precip.flatMap { b -> (0 until b.fall!!.size step 4).map { b.fall!![it].toDouble() } }
        assertEquals(178.2, spans.sum(), 1e-2)
        for (b in precip) {
            assertEquals(b.vertexCount * 4, b.fall!!.size)
            assertTrue(b.positions.all { it.isFinite() })
        }
        assertEquals(0, A3DStyle.dropsPerCell(0.4f))
        assertEquals(6, A3DStyle.dropsPerCell(2.5f))
        assertEquals(12, A3DStyle.dropsPerCell(12f))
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
    fun `the server cloud shade greys puffs and the legend says so`() {
        // #1100: levels or cells without shade keep the height rule.
        val s = step()
        assertEquals(listOf(true, true, false), s.shade.map { it != null })
        assertEquals(A3DStyle.SHADE_GREY_LIT, A3DStyle.puffGrey(s.shade[0], 0, 500.0), 1e-5f)
        assertEquals(A3DStyle.SHADE_GREY_DARK, A3DStyle.puffGrey(s.shade[0], 11, 500.0), 1e-5f)
        assertEquals(1f, A3DStyle.puffGrey(s.shade[2], 0, 9000.0), 1e-5f)
        assertEquals(0.76f, A3DStyle.puffGrey(s.shade[1], 11, 0.0), 1e-5f)
        val puff = A3DLegend.items(s.header, A3DSettings()).first { it.title == "Cloud puff" }.text
        assertTrue(puff.contains("Grey: darker the more cloud water"))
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

    // --- route (#1089), on the fixture the web and iOS also read ---------------------------------

    private val routeJson = Json { ignoreUnknownKeys = true }
    private val routeFixture: JsonObject by lazy { Json.parseToJsonElement(fixture("route.json").readText()).jsonObject }
    private val fixtureRoute: A3DRoute3D by lazy { routeJson.decodeFromJsonElement(A3DRoute3D.serializer(), routeFixture["route"]!!) }

    @Test
    fun `route places the aircraft where the server path is at that time`() {
        val r = fixtureRoute
        assertTrue(r.samples.size > 1 && r.origin == "ZZAA" && r.destination == "ZZBB")
        val positions = routeFixture["positions"]!!.jsonArray
        assertTrue(positions.isNotEmpty())
        for (p in positions) {
            val t = p.jsonObject["t"]!!.jsonPrimitive.doubleOrNull!!
            val got = A3DRoute.positionAt(r, t)
            val at = p.jsonObject["at"]
            if (at == null || at is JsonNull) {
                assertNull("t=$t", got)
                continue
            }
            val o = at.jsonObject
            assertNotNull("t=$t", got)
            assertEquals("t=$t", o["lat"]!!.jsonPrimitive.doubleOrNull!!, got!!.lat, 1e-6)
            assertEquals("t=$t", o["lon"]!!.jsonPrimitive.doubleOrNull!!, got.lon, 1e-6)
            assertEquals("t=$t", o["alt_ft"]!!.jsonPrimitive.doubleOrNull!!, got.altFt, 1e-3)
        }
    }

    @Test
    fun `route opens on the step nearest departure, ties earlier`() {
        val steps = routeFixture["steps"]!!.jsonArray
        assertTrue(steps.isNotEmpty())
        for (e in steps) {
            val o = e.jsonObject
            val got = A3DRoute.nearestStepHour(
                IsoTime.parseEpochMs(o["init"]!!.jsonPrimitive.content)!!,
                IsoTime.parseEpochMs(o["target"]!!.jsonPrimitive.content)!!,
                o["stride"]!!.jsonPrimitive.content.toInt(), o["max"]!!.jsonPrimitive.content.toInt(),
            )
            val want = o["hour"]?.takeIf { it !is JsonNull }?.jsonPrimitive?.content?.toInt()
            assertEquals(o["target"].toString(), want, got)
        }
        // On a manifest: the newest run's step nearest the departure, ties earlier.
        val m = Atmos3DManifest("ecmwf", listOf(run("2026-12-15T00:00:00Z", (0..39).map { it * 3 })))
        val c = chooseStepNearDeparture(m, IsoTime.parseEpochMs("2026-12-15T10:30:00Z")!!)
        assertEquals(9, c!!.step.hour)
        assertNull(chooseStepNearDeparture(m, IsoTime.parseEpochMs("2026-12-25T00:00:00Z")!!))
    }

    @Test
    fun `route says where the aircraft is`() {
        val aircraft = routeFixture["aircraft"]!!.jsonArray
        assertTrue(aircraft.isNotEmpty())
        for (a in aircraft) {
            val o = a.jsonObject
            assertEquals(
                o["text"]!!.jsonPrimitive.content,
                A3DRoute.aircraftText(fixtureRoute, IsoTime.parseEpochMs(o["valid"]!!.jsonPrimitive.content)!!),
            )
        }
        assertEquals("scene 10:15Z · aircraft at +0:15", A3DRoute.chipText(fixtureRoute, "2026-12-15T10:15:00Z"))
        val empty = A3DRoute3D(origin = "ZZAA", destination = "ZZBB", departureTime = "2026-12-15T10:00:00Z", note = "no flight path")
        assertEquals("no flight path", A3DRoute.chipText(empty, "2026-12-15T10:15:00Z"))
    }

    /** #1142: the run and step the server counts as covered, on every kept run (past flights). */
    @Test
    fun `route opens on the kept run the server counts as covered`() {
        val dep = routeFixture["departure"]!!.jsonObject
        val m = routeJson.decodeFromJsonElement(Atmos3DManifest.serializer(), dep["manifest"]!!)
        val cases = dep["cases"]!!.jsonArray
        assertTrue(cases.size > 5)
        for (e in cases) {
            val o = e.jsonObject
            val at = o["departure"]!!.jsonPrimitive.content
            val c = chooseStepNearDeparture(m, IsoTime.parseEpochMs(at)!!)
            val wantInit = o["init"]?.takeIf { it !is JsonNull }?.jsonPrimitive?.content
            val wantHour = o["hour"]?.takeIf { it !is JsonNull }?.jsonPrimitive?.content?.toInt()
            assertEquals(at, wantInit, c?.run?.init)
            assertEquals(at, wantHour, c?.step?.hour)
        }
    }

    @Test
    fun `route reads kept coverage before the old field`() {
        val base = """"origin":"ZZAA","destination":"ZZBB","departure_time":"2026-12-15T10:00:00Z",""" +
            """"samples":[[50,1,0,0,0],[50.5,1.5,3000,1800,40]],"note":null"""
        val past = routeJson.decodeFromString(
            A3DRoute3D.serializer(), """{$base,"atmos3d_covered":false,"atmos3d_kept_covered":true,"atmos3d_note":"Update the app"}""",
        )
        assertEquals(true, past.atmos3dKeptCovered)
        assertNull(past.uncoveredNote)
        val gone = routeJson.decodeFromString(
            A3DRoute3D.serializer(), """{$base,"atmos3d_covered":false,"atmos3d_kept_covered":false,"atmos3d_note":"no longer kept"}""",
        )
        assertEquals("no longer kept", gone.uncoveredNote)
    }

    @Test
    fun `route decodes the 3D coverage and treats its absence as covered`() {
        val base = """"origin":"ZZAA","destination":"ZZBB","departure_time":"2026-12-15T10:00:00Z",""" +
            """"samples":[[50,1,0,0,0],[50.5,1.5,3000,1800,40]],"note":null"""
        val plain = routeJson.decodeFromString(A3DRoute3D.serializer(), "{$base}")
        assertNull(plain.atmos3dCovered)
        assertNull(plain.atmos3dNote)
        assertNull(plain.uncoveredNote)
        val covered = routeJson.decodeFromString(A3DRoute3D.serializer(), """{$base,"atmos3d_covered":true,"atmos3d_note":null}""")
        assertEquals(true, covered.atmos3dCovered)
        assertNull(covered.uncoveredNote)
        val note = "3D weather is kept for 2 days: this flight's is no longer available."
        val old = routeJson.decodeFromString(A3DRoute3D.serializer(), """{$base,"atmos3d_covered":false,"atmos3d_note":"$note"}""")
        assertEquals(false, old.atmos3dCovered)
        assertEquals(note, old.atmos3dNote)
        assertEquals(note, old.uncoveredNote)
    }

    @Test
    fun `route chip shows the note when no 3D run covers the flight`() {
        val note = "3D weather is kept for 2 days: this flight's is no longer available."
        val old = fixtureRoute.copy(atmos3dCovered = false, atmos3dNote = note)
        assertEquals(note, A3DRoute.chipText(old, "2026-12-15T10:15:00Z"))
        assertEquals(
            "3D weather for this flight is no longer available",
            A3DRoute.chipText(fixtureRoute.copy(atmos3dCovered = false), null),
        )
        // Covered (or unknown): the aircraft text, as before.
        assertEquals(
            "scene 10:15Z · aircraft at +0:15",
            A3DRoute.chipText(fixtureRoute.copy(atmos3dCovered = true), "2026-12-15T10:15:00Z"),
        )
        // No path still says why there is none.
        val empty = A3DRoute3D(
            origin = "ZZAA", destination = "ZZBB", departureTime = "2026-12-15T10:00:00Z", note = "no flight path",
            atmos3dCovered = false, atmos3dNote = note,
        )
        assertEquals("no flight path", A3DRoute.chipText(empty, null))
    }

    @Test
    fun `route fades samples more than ninety minutes from the scene`() {
        assertTrue(A3DRoute.nearSceneTime(0.0, 5400.0))
        assertFalse(A3DRoute.nearSceneTime(0.0, 5401.0))
        assertTrue(A3DRoute.nearSceneTime(100.0, null))
    }

    @Test
    fun `route cameras frame a short route as 250 nm`() {
        val p = A3DProjection
        val a = fixtureRoute.samples.first()
        val b = fixtureRoute.samples.last()
        val aspect = 1.6
        val o = A3DRoute.orbits(p.px(a.lon), p.pz(a.lat), p.px(b.lon), p.pz(b.lat), 0.0, 2.0, aspect)
        val width = 2 * o.side.r * kotlin.math.tan(A3DOrbit.FOV_DEG * Math.PI / 360) * aspect
        assertEquals(A3DRoute.MIN_FRAME_NM * 1.852, width * A3DRoute.FRAME_FRACTION * A3DProjection.KM_PER_UNIT, 1e-3)
        assertEquals(A3DRoute.SIDE_ELEVATION_DEG, 90 - o.side.ph * 180 / Math.PI, 1e-6)
        assertTrue(o.above.ph < o.side.ph)
        // Eastbound: the camera sits south of the route (+z), so departure is on the left.
        assertTrue(o.side.position()[2] > o.side.tz)
        // A long route is framed by its own length.
        val long = A3DRoute.orbits(0.0, 0.0, 60.0, 0.0, 0.0, 5.0, 1.6).side
        val w = 2 * long.r * kotlin.math.tan(A3DOrbit.FOV_DEG * Math.PI / 360) * 1.6
        assertEquals(60.0, w * A3DRoute.FRAME_FRACTION, 1e-6)
    }

    @Test
    fun `route batches build with an x-ray copy and the aircraft`() {
        val s = step()
        // Depart 10 min before the step's valid time, so the aircraft is in the scene.
        val validMs = IsoTime.parseEpochMs(s.header.valid)!!
        val r = A3DRoute3D(
            origin = fixtureRoute.origin, destination = fixtureRoute.destination,
            departureTime = IsoTime.formatUtc(validMs - 600_000), samples = fixtureRoute.samples,
        )
        val built = A3DSceneBuilder(s, A3DSettings(), null, emptyList(), r, 0.5).build()
        val route = built.batches.filter { it.layer == "route" }
        assertTrue(route.isNotEmpty())
        assertNotNull(built.routeFrame)
        assertTrue(route.any { !it.depthTest && it.primitive == A3DPrimitive.TRIANGLES })
        assertTrue(route.any { it.primitive == A3DPrimitive.LINES })
        // The aircraft sphere: an opaque white batch.
        assertTrue(route.any { !it.transparent && it.colors[0] == 1f && it.colors[1] == 1f })
        for (b in route) {
            assertTrue(b.vertexCount > 0)
            assertTrue(b.positions.all { it.isFinite() })
            assertEquals(b.vertexCount * 4, b.colors.size)
            b.indices?.let { idx -> assertTrue(idx.all { it in 0 until b.vertexCount }) }
        }
        val names = presetsFor(s, A3DOrbit.OVERVIEW, built.routeFrame, 0.5).keys
        assertTrue(A3DPreset.ROUTE_SIDE in names && A3DPreset.ROUTE_ABOVE in names)
        // No route: no route batches, no route presets.
        val plain = A3DSceneBuilder(s, A3DSettings(), null, emptyList()).build()
        assertTrue(plain.batches.none { it.layer == "route" } && plain.routeFrame == null)
        assertFalse(A3DPreset.ROUTE_SIDE in presetsFor(s, A3DOrbit.OVERVIEW, plain.routeFrame).keys)
    }

    @Test
    fun `parses a route link with the dip off by default`() {
        val q = mapOf("syn.mode" to "3d", "syn.route" to "zz-flight/2026-12-15T08:00:00+00:00")
        val link = Atmos3DLink.fromQuery { q[it] }!!
        assertEquals(A3DRouteRef("zz-flight", "2026-12-15T08:00:00+00:00"), link.route)
        assertFalse(link.settings.on(A3DLayer.DIP))
        // The pending-navigation store keeps the link as JSON: the route survives it.
        assertEquals(link, Json.decodeFromString(Atmos3DLink.serializer(), Json.encodeToString(Atmos3DLink.serializer(), link)))
        val withDip = Atmos3DLink.fromQuery { (q + ("syn.l3d" to "dip"))[it] }!!
        assertTrue(withDip.settings.on(A3DLayer.DIP))
        assertTrue(Atmos3DLink.fromQuery { mapOf("syn.mode" to "3d")[it] }!!.settings.on(A3DLayer.DIP))
        assertNull(A3DRouteRef.fromToken("/2026"))
        assertNull(A3DRouteRef.fromToken("zz-flight/"))
        assertEquals("zz-flight/2026-12-15T08:00:00+00:00", link.route!!.token)
    }
}
