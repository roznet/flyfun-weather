package aero.flyfun.weather.viz

import aero.flyfun.weather.data.FixtureBriefingData
import aero.flyfun.weather.model.CloudCorridorInfo
import aero.flyfun.weather.model.CorridorIcing
import aero.flyfun.weather.model.RouteAnalysesResponse
import aero.flyfun.weather.model.WbJson
import aero.flyfun.weather.model.viz.CloudView
import aero.flyfun.weather.model.viz.VizDataExtractor
import aero.flyfun.weather.model.viz.corridorZoneShade
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Corridor icing (#1137). Same cases as web `corridor-icing.test.ts` and iOS `CorridorIcingTests`. */
class CorridorIcingTest {

    private val old = FixtureBriefingData.routeAnalyses

    /** Server field names, decoded as in production: moderate in 1 of 15 samples. */
    private val icing = WbJson.decodeFromString(
        CorridorIcing.serializer(),
        """{"ogimet_nwp": [{"base_ft": 6000, "top_ft": 9000, "risk": "moderate", "icing_type": "rime",
              "mean_temperature_c": -6, "light_share_pct": 40, "moderate_share_pct": 6.7, "shade": 0.627}],
            "sfip": [{"base_ft": 6500, "top_ft": 8500, "risk": "light", "icing_type": "rime",
              "light_share_pct": 20, "moderate_share_pct": 0, "shade": 0.4}]}""",
    )

    private val with = old.copy(
        cloudCorridor = CloudCorridorInfo(widthKm = 30.0),
        analyses = old.analyses.map { it.copy(corridorIcing = mapOf("ecmwf" to icing)) },
    )

    private fun point(view: CloudView, from: RouteAnalysesResponse = with) =
        requireNotNull(VizDataExtractor.extractVizData(from, selectedModel = "ecmwf", cloudView = view)).points[0]

    @Test
    fun availableOnlyForAModelWithCorridorIcing() {
        assertTrue(VizDataExtractor.hasCorridorIcing(with, "ecmwf"))
        assertFalse(VizDataExtractor.hasCorridorIcing(with, "gfs"))
        assertFalse(VizDataExtractor.hasCorridorIcing(old, "ecmwf"))
    }

    @Test
    fun routeViewKeepsTheRouteZones() {
        assertEquals(point(CloudView.ROUTE, old).icingOgimetNwpZones, point(CloudView.ROUTE).icingOgimetNwpZones)
        assertEquals(point(CloudView.ROUTE, old).sfipZones, point(CloudView.ROUTE).sfipZones)
    }

    @Test
    fun worstCaseShowsModerateAtFullStrength() {
        val p = point(CloudView.MAX)
        val z = p.icingOgimetNwpZones.single()
        assertEquals("moderate", z.risk)
        assertEquals(6.7, z.corridorModerateSharePct!!, 1e-9)
        assertNull(z.corridorShade)
        val s = p.sfipZones.single()
        assertEquals("corridor", s.variant)
        assertNull(s.meanSfip)
    }

    @Test
    fun gradedKeepsModerateClearlyVisible() {
        val p = point(CloudView.GRADED)
        assertTrue(p.icingOgimetNwpZones.single().corridorShade!! >= 0.6)
        assertEquals(0.4, p.sfipZones.single().corridorShade!!, 1e-9)
    }

    @Test
    fun matchedBandsTakeTheMostVisibleShade() {
        assertEquals(1.0, corridorZoneShade(null, null), 1e-9)
        assertEquals(0.7, corridorZoneShade(0.3, 0.7), 1e-9)
        assertEquals(0.3, corridorZoneShade(0.3, null), 1e-9)
    }

    @Test
    fun noteSaysWhatStaysOnTheRoute() {
        assertNull(VizDataExtractor.corridorIcingNote(CloudView.ROUTE, true, true, setOf("icing-bands")))
        assertEquals(
            "Icing: route only for this briefing",
            VizDataExtractor.corridorIcingNote(CloudView.MAX, true, false, emptySet()),
        )
        assertEquals(
            "Ogimet-DD and IENG show the route only",
            VizDataExtractor.corridorIcingNote(CloudView.GRADED, true, true, setOf("icing-bands")),
        )
        assertNull(VizDataExtractor.corridorIcingNote(CloudView.GRADED, true, true, setOf("sfip-bands")))
    }
}
