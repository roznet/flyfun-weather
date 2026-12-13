package aero.flyfun.weather.rules

import aero.flyfun.weather.model.ObservedConditions
import aero.flyfun.weather.model.ObservedRadarProfile
import aero.flyfun.weather.model.WbJson
import aero.flyfun.weather.model.rules.RadarProfileRules
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Radar heights from the volume scans (#1093): decode of the server's
 * run-length grid and the drawing helpers. Mirrors
 * web/tests/unit/observed-radar.test.ts and the iOS ObservedRadarProfileTests.
 */
class RadarProfileRulesTest {

    private val json = """
        {
          "computed_at": "2026-12-13T21:10:00Z",
          "radii_nm": [5.0, 10.0, 20.0],
          "radar_profile": {
            "valid_time": "2026-12-13T21:05:00Z",
            "age_minutes": 6.0,
            "alt_step_ft": 500,
            "alt_top_ft": 40000,
            "distances_nm": [0.0, 1.0, 2.0],
            "columns": [
              [[-128, 80]],
              [[-128, 1], [-127, 79]],
              [[-128, 2], [-127, 4], [40, 6], [46, 4], [-127, 4], [-128, 60]]
            ],
            "echo_top_ft": [null, null, 8000],
            "echo_top_capped": [false, false, false],
            "core_top_ft": [null, null, 8000],
            "core_top_capped": [false, false, true],
            "column_age_minutes": [null, 3.2, 7.4],
            "seen_fraction": 0.667,
            "radars": [{"id": "zzrad", "name": "Test", "lat": 50.0, "lon": 2.0}],
            "attribution": {"producer": null, "license": null, "url": null, "text": "Radar volumes"}
          }
        }
    """.trimIndent()

    @Test
    fun decodesRunLengthColumnsKeepingNotSeenApartFromClear() {
        val observed = WbJson.decodeFromString(ObservedConditions.serializer(), json)
        val profile = RadarProfileRules.decode(observed.radarProfile)
        assertNotNull(profile)
        profile!!
        assertEquals(3, profile.cells.size)
        assertEquals(80, profile.cells[0].count { it == ObservedRadarProfile.RADAR_NOT_SEEN })
        assertEquals(ObservedRadarProfile.RADAR_NOT_SEEN, profile.cells[1][0])
        assertEquals(ObservedRadarProfile.RADAR_CLEAR, profile.cells[1][1])
        assertEquals(
            listOf(-127, 40, 40, 40, 40, 40, 40, 46, 46, 46, 46, -127),
            profile.cells[2].slice(5 until 17),
        )
        assertEquals(listOf(null, null, 8000), profile.echoTopFt)
        assertNull(RadarProfileRules.decode(null))
    }

    @Test
    fun columnMatchAndEdges() {
        val profile = RadarProfileRules.decode(
            WbJson.decodeFromString(ObservedConditions.serializer(), json).radarProfile,
        )!!
        assertEquals(2, RadarProfileRules.columnAt(profile, 2.4))
        assertNull(RadarProfileRules.columnAt(profile, 9.0))
        assertEquals(0.5 to 1.5, RadarProfileRules.columnEdges(profile, 1))
        assertEquals(1.5 to 2.5, RadarProfileRules.columnEdges(profile, 2))
    }

    @Test
    fun oneCaretPerCappedRunAtItsHighestTop() {
        val tops = listOf(8000, 9000, 8500, null, 4000, 4000)
        val capped = listOf(true, true, true, false, true, false)
        assertEquals(listOf(1, 4), RadarProfileRules.caretColumns(tops, capped))
    }

    @Test
    fun badgeText() {
        assertEquals("Radar volumes 21:05Z · 6 min old", RadarProfileRules.badgeText("2026-12-13T21:05:00Z", 6.0))
        assertEquals("Radar volumes 21:05Z · just now", RadarProfileRules.badgeText("2026-12-13T21:05:00Z", 0.4))
    }
}
