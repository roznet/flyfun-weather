package aero.flyfun.weather.rules

import aero.flyfun.weather.model.AirportModelCondition
import aero.flyfun.weather.model.RunwayWind
import aero.flyfun.weather.model.WbJson
import aero.flyfun.weather.model.rules.AirportConditionLine
import aero.flyfun.weather.model.rules.AirportConditionRules
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.double
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test
import java.io.File

/**
 * #1068 — the airport condition card's summary follows the briefing's
 * worst/majority aggregation exactly like the web's `computeSummaryCondition`,
 * pinned to the vectors the web and server share, and renders the web's
 * ceiling / visibility / runway-component text. Mirrors iOS
 * `AirportConditionSummaryTests`.
 */
class AirportConditionRulesTest {

    private fun cond(
        model: String, cat: String, ceil: Int? = null, visM: Double? = null, visSm: Double? = null,
        wind: Double? = null, dir: Double? = null, gust: Double? = null, rwy: RunwayWind? = null,
    ) = AirportModelCondition(
        model = model, flightCategory = cat, ceilingFt = ceil, visibilityM = visM, visibilitySm = visSm,
        windSpeedKt = wind, windDirectionDeg = dir, windGustKt = gust, bestRunway = rwy,
    )

    private fun rwy(id: String, heading: Double, xw: Double, hw: Double) =
        RunwayWind(runwayId = id, headingDeg = heading, crosswindKt = xw, headwindKt = hw)

    @Test
    fun `matches shared consensus vectors`() {
        val file = listOf("../../../tests/fixtures/consensus_vectors.json", "../../tests/fixtures/consensus_vectors.json")
            .map { File(it) }
            .firstOrNull { it.exists() }
        assertNotNull("shared fixture tests/fixtures/consensus_vectors.json is missing", file)
        val cases = WbJson.parseToJsonElement(file!!.readText()).jsonObject["cases"]!!.jsonArray
        check(cases.isNotEmpty())
        for (case in cases) {
            val c = case.jsonObject
            val name = c["name"]!!.jsonPrimitive.content
            val conds = (c["models"] as JsonObject).map { (model, f) ->
                val o = f.jsonObject
                cond(
                    model, o["flight_category"]!!.jsonPrimitive.content,
                    ceil = o["ceiling_ft"]!!.jsonPrimitive.double.toInt(),
                    visM = o["visibility_m"]!!.jsonPrimitive.double,
                    wind = o["wind_speed_kt"]!!.jsonPrimitive.double,
                )
            }
            for (mode in listOf("worst", "majority")) {
                val e = c["expected"]!!.jsonObject[mode]!!.jsonObject
                val s = AirportConditionRules.summarize(conds, mode)!!
                assertEquals("$mode: $name", e["flight_category"]!!.jsonPrimitive.content, s.flightCategory)
                assertEquals("$mode: $name", e["ceiling_ft"]!!.jsonPrimitive.double, s.ceilingFt!!, 1e-4)
                assertEquals("$mode: $name", e["visibility_m"]!!.jsonPrimitive.double, s.visibilityM!!, 1e-4)
                assertEquals("$mode: $name", e["wind_speed_kt"]!!.jsonPrimitive.double, s.windSpeedKt!!, 1e-4)
            }
        }
    }

    @Test
    fun `majority and worst disagree like the web card`() {
        // The reported EHSE case: two VFR, one MVFR.
        val r24 = rwy("24", 240.0, 10.0, 6.0)
        val conds = listOf(
            cond("ecmwf", "VFR", visM = 20000.0, wind = 11.0, dir = 305.0, gust = 22.0, rwy = r24),
            cond("gfs", "MVFR", ceil = 2500, visM = 9000.0, wind = 14.0, dir = 308.0, gust = 21.0, rwy = r24),
            cond("icon", "VFR", visM = 20000.0, wind = 9.0, dir = 289.0, gust = 18.0, rwy = r24),
        )
        val majority = AirportConditionRules.summarize(conds, "majority")!!
        assertEquals("VFR", majority.flightCategory)
        assertNull(majority.ceilingFt)
        assertEquals(10.0, majority.windSpeedKt!!, 1e-9)
        assertEquals(305.0, majority.windDirectionDeg!!, 1e-9) // tie → earliest model

        val worst = AirportConditionRules.summarize(conds, "worst")!!
        assertEquals("MVFR", worst.flightCategory)
        assertEquals(2500.0, worst.ceilingFt!!, 1e-9)
        assertEquals(9000.0, worst.visibilityM!!, 1e-9)
        assertEquals(14.0, worst.windSpeedKt!!, 1e-9)
        assertEquals(308.0, worst.windDirectionDeg!!, 1e-9)
    }

    @Test
    fun `unknown aggregation falls back to majority as the web default`() {
        val conds = listOf(cond("a", "VFR"), cond("b", "VFR"), cond("c", "IFR"))
        assertEquals("VFR", AirportConditionRules.summarize(conds, "")!!.flightCategory)
        assertNull(AirportConditionRules.summarize(emptyList(), "worst"))
    }

    @Test
    fun `ceiling and visibility text`() {
        val r = AirportConditionRules
        assertEquals("ceil 18137ft · vis >10 km", r.ceilingVisibilityText(AirportConditionLine.of(cond("x", "VFR", ceil = 18137, visM = 25000.0))))
        assertEquals("CLR · vis 3000 m", r.ceilingVisibilityText(AirportConditionLine.of(cond("x", "VFR", visM = 3000.0))))
        assertEquals("ceil 800ft · vis 3 SM", r.ceilingVisibilityText(AirportConditionLine.of(cond("x", "VFR", ceil = 800, visSm = 3.0))))
        assertEquals("7 km", r.visibilityMetres(7400.0))
        assertEquals(">10 km", r.visibilityMetres(9999.0))
        assertEquals("10 km", r.visibilityMetres(9998.0))
        assertEquals("vis 6.2 SM", r.visibilityText(AirportConditionLine.of(cond("x", "VFR", visSm = 6.2))))
    }

    @Test
    fun `runway components match the web arrows`() {
        val r = AirportConditionRules
        // EGSY 317@7 on RW25 (~250°): wind from the right → drift left.
        assertEquals("RW25 ↓3 ←6", r.runwayComponents(rwy("25", 250.0, 6.4, 2.7), 317.0))
        assertEquals("RW25 ↓5 →5", r.runwayComponents(rwy("25", 250.0, 5.0, 5.0), 200.0))
        assertEquals("RW07 ↑8 ←0", r.runwayComponents(rwy("07", 70.0, 0.0, -8.0), 250.0))
    }

    @Test
    fun `visibility_m decodes and old packs still decode`() {
        val new = WbJson.decodeFromString(
            AirportModelCondition.serializer(),
            """{"model":"ecmwf","flight_category":"VFR","visibility_m":9999,"visibility_sm":6.2}""",
        )
        assertEquals(9999.0, new.visibilityM!!, 1e-9)
        val old = WbJson.decodeFromString(
            AirportModelCondition.serializer(),
            """{"model":"ecmwf","flight_category":"VFR","visibility_sm":6.2}""",
        )
        assertNull(old.visibilityM)
    }
}
