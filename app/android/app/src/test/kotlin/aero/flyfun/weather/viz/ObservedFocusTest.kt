package aero.flyfun.weather.viz

import aero.flyfun.weather.model.ObservedConditions
import aero.flyfun.weather.model.WbJson
import aero.flyfun.weather.model.viz.CrossSectionPresets
import aero.flyfun.weather.model.viz.MetarColumnRules
import aero.flyfun.weather.model.viz.ObservedLayerRules
import aero.flyfun.weather.model.viz.ObservedResolver
import aero.flyfun.weather.model.viz.RouteGraphMetrics
import aero.flyfun.weather.model.viz.VizCurrentConditions
import aero.flyfun.weather.model.viz.VizCurrentConditionsAirport
import aero.flyfun.weather.model.viz.VizMetarCloud
import aero.flyfun.weather.model.viz.VizObservedTopBin
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * #1139: the observed payload as the server sends it, the Observed focus, strict
 * focuses with their route graphs, and the METAR column's cloud bands.
 */
class ObservedFocusTest {

    /** Written by scripts/export_observed_conditions_fixture.py from the server's own builder. */
    private fun serverPayload(): ObservedConditions {
        val text = requireNotNull(javaClass.classLoader?.getResource("api/observed-conditions.json")) {
            "missing app/fixtures/api/observed-conditions.json"
        }.readText()
        val root = WbJson.parseToJsonElement(text).jsonObject
        return WbJson.decodeFromJsonElement(ObservedConditions.serializer(), root["observed_conditions"] as JsonObject)
    }

    @Test
    fun `a real server payload decodes with rain rate, flash rate and cloud tops`() {
        val observed = serverPayload()
        assertEquals(listOf(5.0, 10.0, 20.0), observed.radiiNm)
        val station = observed.stations!!.first()
        assertTrue(station.id.isNotBlank())
        assertNotNull(station.enrouteDistanceNm)

        val rate = observed.rainRate!!.stations.first().annuli
        assertTrue(rate.any { (it.maxValue ?: 0.0) > 0.0 })
        assertEquals("opera_rate", observed.rainRate!!.source)
        assertTrue(observed.rainRate!!.validTime.isNotBlank())

        val flashes = observed.lightning!!.stations.flatMap { it.annuli }
        assertTrue(flashes.any { (it.flashesPer1000Km2PerMin ?: 0.0) > 0.0 })

        val tops = observed.cloudTops!!.stations.first().annuli.first()
        assertNotNull(tops.highestFl)
        assertTrue(tops.flFine.isNotEmpty())
        assertTrue(tops.validPx > 0)
    }

    @Test
    fun `the resolver gives one sample per station at the widest radius`() {
        val resolved = ObservedResolver.resolve(serverPayload())!!
        assertEquals(20.0, resolved.radiusNm, 0.0)
        assertEquals(4, resolved.points.size)
        val first = resolved.points.first()
        assertNotNull(first.rateMmH)
        assertNotNull(first.dbz)
        assertNotNull(first.topsHighestFt)
        assertTrue(first.topsBins.isNotEmpty())
        assertTrue(resolved.points.any { (it.flashRate ?: 0.0) > 0.0 })

        // A radius the server sampled is honoured; one it did not falls back to the widest.
        assertEquals(5.0, ObservedResolver.resolve(serverPayload(), 5.0)!!.radiusNm, 0.0)
        assertEquals(20.0, ObservedResolver.resolve(serverPayload(), 7.0)!!.radiusNm, 0.0)
    }

    @Test
    fun `route points pick up their observed sample and the new graphs read it`() {
        val resolved = ObservedResolver.resolve(serverPayload())!!
        val point = resolved.points.first()
        assertEquals(point, ObservedResolver.match(resolved, point.distanceNm + 3.0))
        assertNull(ObservedResolver.match(resolved, point.distanceNm - 50.0))

        assertNotNull(RouteGraphMetrics.byId("observed-rain-rate"))
        assertNotNull(RouteGraphMetrics.byId("observed-flash-rate"))
        assertNull(RouteGraphMetrics.byId("obs-cloud-top"))
    }

    @Test
    fun `Observed data means any layer of the conditions group has data`() {
        assertFalse(CrossSectionPresets.hasObservedData(
            setOf("current-conditions", "observed-surface", "observed-radar", "observed-tops")))
        assertTrue(CrossSectionPresets.hasObservedData(setOf("current-conditions", "observed-radar")))
    }

    @Test
    fun `the Observed focus is listed only with observed data, or while it is active`() {
        val allMissing = setOf("current-conditions", "observed-surface", "observed-radar", "observed-tops")
        assertFalse(CrossSectionPresets.listedAdvisoryPresets(allMissing).any { it.id == "observed" })
        assertTrue(CrossSectionPresets.listedAdvisoryPresets(allMissing, "observed").any { it.id == "observed" })
        assertEquals("observed", CrossSectionPresets.listedAdvisoryPresets(emptySet()).last().id)
        assertEquals("Overview", CrossSectionPresets.BASIC.label)
    }

    @Test
    fun `Observed turns on every conditions layer, model clouds and the 0 C line`() {
        val layers = CrossSectionPresets.resolveAdvisoryPreset("observed")
        for (id in listOf("current-conditions", "observed-surface", "observed-radar", "observed-tops")) {
            assertTrue(id, layers[id] == true)
        }
        assertTrue(layers["clouds-nwp"] == true)
        assertTrue(layers["freezing"] == true)
        assertFalse(layers["icing-ogimet-nwp"] == true)
        assertFalse(layers["cat"] == true)
        assertFalse(layers["convective-nwp"] == true)
    }

    @Test
    fun `a focus turns off what it does not list, conditions and fronts included, background stays`() {
        val before = CrossSectionPresets.defaultEnabledLayers().toMutableMap().apply {
            this["current-conditions"] = true
            this["observed-tops"] = true
            this["fronts"] = true
            this["day-night"] = true
        }
        val icing = CrossSectionPresets.resolveAdvisoryPreset("icing", current = before)
        assertFalse(icing["current-conditions"] == true)
        assertFalse(icing["observed-tops"] == true)
        assertFalse(icing["fronts"] == true)
        assertFalse(icing["cat"] == true)
        assertTrue(icing["terrain"] == true)
        assertTrue(icing["cruise"] == true)
        assertTrue(icing["day-night"] == true)

        // VFR no longer forces the airport layer on (#1139: strict).
        val vfr = CrossSectionPresets.resolveAdvisoryPreset("vfr")
        assertFalse(vfr["current-conditions"] == true)
        assertFalse(vfr["convective-nwp"] == true)
    }

    @Test
    fun `each focus carries the agreed route graph`() {
        val expected = mapOf(
            "basic" to ("headwind" to "precipitation"),
            "icing" to ("temperature" to "ceiling-nwp"),
            "clouds" to ("cloud-cover" to "ceiling-nwp"),
            "convective" to ("cape" to "precipitation"),
            "turbulence" to ("headwind" to "crosswind"),
            "vfr" to ("precipitation" to "ceiling-nwp"),
            "ifr" to ("cape" to "ceiling-nwp"),
            "observed" to ("observed-rain-rate" to "observed-flash-rate"),
        )
        assertEquals(expected.keys.toList(), CrossSectionPresets.ADVISORY_PRESETS.map { it.id })
        for (preset in CrossSectionPresets.ADVISORY_PRESETS) {
            assertEquals(preset.id, expected[preset.id], preset.routeGraphLeft to preset.routeGraphRight)
            assertNotNull(preset.id, RouteGraphMetrics.byId(preset.routeGraphLeft))
            assertNotNull(preset.id, RouteGraphMetrics.byId(preset.routeGraphRight))
        }
    }

    @Test
    fun `advisories map to the web focus and FIKI adds its lines`() {
        assertEquals("vfr", CrossSectionPresets.ADVISORY_TO_PRESET["enroute_precip"])
        assertEquals("turbulence", CrossSectionPresets.ADVISORY_TO_PRESET["mountain_wind"])
        val fiki = CrossSectionPresets.resolveAdvisoryPreset("fiki_icing")
        assertTrue(fiki["minus-10"] == true && fiki["minus-20"] == true && fiki["sld"] == true)
        val plain = CrossSectionPresets.resolveAdvisoryPreset("icing")
        assertFalse(plain["sld"] == true)
    }

    private fun column(vararg layers: Pair<String, Int?>) = VizCurrentConditionsAirport(
        icao = "ZZAA", distanceNm = 10.0, flightCategory = "MVFR", baseFt = 300.0,
        cloudLayers = layers.map { VizMetarCloud(it.first, it.second) },
    )

    @Test
    fun `METAR bands start at each base, fade over 1500 ft, denser with coverage`() {
        val bands = MetarColumnRules.bands(column("FEW" to 1200, "BKN" to 2500, "OVC" to 4800))
        assertEquals(3, bands.size)
        assertEquals(1500.0, bands[0].loFt, 0.0)
        assertEquals(3000.0, bands[0].hiFt, 0.0)
        assertTrue(bands[0].alpha < bands[1].alpha && bands[1].alpha < bands[2].alpha)
        // The OVC at 4,800 ft is clipped at the column top (300 + 5,000 ft).
        assertEquals(5300.0, bands[2].hiFt, 0.0)
        assertTrue(bands.all { it.fade })
    }

    @Test
    fun `nothing above the column, VV fills from the ground, no layers draws outline only`() {
        assertTrue(MetarColumnRules.bands(column("BKN" to 6000)).isEmpty())
        val vv = MetarColumnRules.bands(column("VV" to 200)).single()
        assertEquals(300.0, vv.loFt, 0.0)
        assertEquals(500.0, vv.hiFt, 0.0)
        assertFalse(vv.fade)
        assertEquals(0.85, vv.alpha, 0.0)
        assertTrue(MetarColumnRules.bands(column()).isEmpty())
        assertTrue(MetarColumnRules.bands(column("SCT" to null)).isEmpty())
        val noReport = VizCurrentConditions(airports = listOf(column().copy(cloudLayers = null)))
        assertTrue(MetarColumnRules.bands(noReport.airports.first()).isEmpty())
    }

    @Test
    fun `flash ticks grow with log2 of the count and cap at four`() {
        assertEquals(0, ObservedLayerRules.flashTickCount(0))
        assertEquals(1, ObservedLayerRules.flashTickCount(1))
        assertEquals(2, ObservedLayerRules.flashTickCount(2))
        assertEquals(3, ObservedLayerRules.flashTickCount(7))
        assertEquals(4, ObservedLayerRules.flashTickCount(500))
    }

    /** The "depth unknown" hatching hangs under the lowest band of each deck, as on web and iOS. */
    @Test
    fun deckBaseIsTheLowestBandOfEachDeck() {
        fun band(lo: Double) = VizObservedTopBin("", loFt = lo, hiFt = lo + 1_000, fraction = 0.1, count = 5)
        val runs = ObservedLayerRules.bandRuns(listOf(band(7_000.0), band(0.0), band(6_000.0), band(1_000.0)))
        assertEquals(listOf(0.0, 6_000.0), runs.map { ObservedLayerRules.deckBase(it)?.loFt })
    }
}
