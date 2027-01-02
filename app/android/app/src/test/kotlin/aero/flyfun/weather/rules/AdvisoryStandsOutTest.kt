package aero.flyfun.weather.rules

import aero.flyfun.weather.model.ModelAdvisoryResult
import aero.flyfun.weather.model.RouteAdvisoryResult
import aero.flyfun.weather.model.WbJson
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * #1179 B — which green cards leave the "All clear" strip. The server decides (`stands_out`);
 * the app only reads it. Pinned to the vectors shared with the web and iOS
 * (`tests/fixtures/advisory_stands_out_vectors.json`). Mirrors iOS `AdvisoryStandsOutTests`.
 */
class AdvisoryStandsOutTest {

    @Test
    fun `matches shared vectors`() {
        val file = listOf(
            "../../../tests/fixtures/advisory_stands_out_vectors.json",
            "../../tests/fixtures/advisory_stands_out_vectors.json",
        ).map { File(it) }.firstOrNull { it.exists() }
        assertNotNull("shared fixture tests/fixtures/advisory_stands_out_vectors.json is missing", file)
        val cases = WbJson.parseToJsonElement(file!!.readText()).jsonObject["cases"]!!.jsonArray
        check(cases.isNotEmpty())
        for (case in cases) {
            val c = case.jsonObject
            val name = c["name"]!!.jsonPrimitive.content
            val standsOut = c["stands_out"].let { if (it == null || it is JsonNull) null else it.jsonPrimitive.boolean }
            val advisory = RouteAdvisoryResult(
                advisoryId = name,
                aggregateStatus = c["aggregate_status"]!!.jsonPrimitive.content,
                perModel = c["per_model"]!!.jsonArray.map {
                    ModelAdvisoryResult(model = "m", status = it.jsonPrimitive.content)
                },
                standsOut = standsOut,
            )
            val place = when {
                advisory.showsAsFullCard -> "full"
                advisory.sitsInAllClear -> "all_clear"
                else -> "none"
            }
            assertEquals(name, c["phone"]!!.jsonPrimitive.content, place)
        }
    }

    @Test
    fun `decodes the field and its absence`() {
        val with = WbJson.decodeFromString(
            RouteAdvisoryResult.serializer(),
            """{"advisory_id": "frost", "aggregate_status": "green", "stands_out": true}""",
        )
        val without = WbJson.decodeFromString(
            RouteAdvisoryResult.serializer(),
            """{"advisory_id": "frost", "aggregate_status": "green"}""",
        )
        assertEquals(true, with.standsOut)
        assertTrue(with.showsAsFullCard)
        assertNull(without.standsOut)
        assertTrue(without.sitsInAllClear)
    }
}
