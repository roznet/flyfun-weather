package aero.flyfun.weather.rules

import aero.flyfun.weather.data.ApiError
import aero.flyfun.weather.data.FixtureBriefingData
import aero.flyfun.weather.model.AgreementBandPoint
import aero.flyfun.weather.model.AgreementInterval
import aero.flyfun.weather.model.AgreementLinePoint
import aero.flyfun.weather.model.AgreementValue
import aero.flyfun.weather.model.CompareAgreement
import aero.flyfun.weather.model.WbJson
import aero.flyfun.weather.model.rules.CompareLayer
import aero.flyfun.weather.model.rules.CompareLayers
import aero.flyfun.weather.model.rules.CompareReadout
import aero.flyfun.weather.model.rules.CompareSelection
import aero.flyfun.weather.model.rules.CompareStatus
import aero.flyfun.weather.model.rules.CompareTiers
import aero.flyfun.weather.model.viz.LayerFamily
import aero.flyfun.weather.viewmodel.CompareModeController
import aero.flyfun.weather.viewmodel.CompareStore
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Cross-section compare mode on Android (#1044). The phone only paints the server's agreement
 * (#1043), so this pins the plumbing around it, with the same cases as the iOS
 * `CompareModeTests`: the shared fixture decodes, the readout words what the server said, the
 * model subset keeps two, the state survives a relaunch, and each tier maps to the web texture.
 */
class CompareRulesTest {

    private fun interval(
        tier: String,
        agree: Int = 2,
        withData: Int = 3,
        severity: AgreementValue = AgreementValue.Label("moderate"),
        byModel: Map<String, AgreementValue> = emptyMap(),
    ) = AgreementInterval(
        baseFt = 4000.0, topFt = 8000.0, withData = withData, agree = agree, tier = tier,
        severity = severity, worst = AgreementValue.Label("severe"), byModel = byModel,
    )

    private fun point(index: Int, distance: Double, intervals: List<AgreementInterval> = emptyList(), noData: List<String> = emptyList()) =
        AgreementBandPoint(pointIndex = index, distanceNm = distance, withData = 3, noData = noData, intervals = intervals)

    private val shortName: (String) -> String = { it.uppercase() }

    private class MapStore : CompareStore {
        val values = mutableMapOf<String, String?>()
        override fun getString(key: String): String? = values[key]
        override fun putString(key: String, value: String?) { values[key] = value }
    }

    // Payload

    @Test
    fun `the shared fixture decodes with every compare layer`() {
        val a = FixtureBriefingData.compareAgreement
        assertEquals(listOf("ecmwf", "gfs"), a.models)
        for (layer in CompareLayers.ALL) {
            when (layer.kind) {
                CompareLayer.Kind.BAND -> assertNotNull("${layer.id} missing", a.bands[layer.id])
                CompareLayer.Kind.LINE -> assertNotNull("${layer.id} missing", a.lines[layer.id])
            }
        }
    }

    @Test
    fun `values decode as label or percent`() {
        val json = """{"models":["ecmwf","gfs"],"tolerance_ft":{"cat-bands":1000},"lines":{},"bands":{"square-cloud-bands":[{"point_index":0,"distance_nm":0,"with_data":2,"no_data":[],"intervals":[{"base_ft":1000,"top_ft":3000,"with_data":2,"agree":2,"tier":"all","severity":62.5,"worst":"80","by_model":{"ecmwf":62.5,"gfs":80}}]}]}}"""
        val a = WbJson.decodeFromString(CompareAgreement.serializer(), json)
        val iv = a.bands["square-cloud-bands"]!!.first().intervals.first()
        assertEquals(AgreementValue.Percent(62.5), iv.severity)
        assertEquals(AgreementValue.Percent(80.0), iv.byModel["gfs"])
        // A quoted value stays a label, as the server would send a risk.
        assertEquals(AgreementValue.Label("80"), iv.worst)
        assertNull(iv.worseOutline)
        assertEquals(1000.0, a.toleranceFt["cat-bands"]!!, 0.0)
        assertEquals("compare-agreement-ecmwf-gfs", CompareAgreement.cacheEndpoint(listOf("ecmwf", "gfs")))
    }

    // Layers and readout

    @Test
    fun `families skip observed and the default is icing`() {
        assertFalse(LayerFamily.OBSERVED in CompareLayers.FAMILIES)
        assertEquals(LayerFamily.CLOUDS, CompareLayers.FAMILIES.first())
        assertEquals(LayerFamily.ICING, CompareLayers.layer(CompareLayers.DEFAULT_LAYER_ID)?.family)
        assertEquals(LayerFamily.ICING, CompareLayers.familyForLens("icing"))
        assertNull(CompareLayers.familyForLens("basic"))
        assertEquals("sfip-bands", CompareLayers.preferredLayer(LayerFamily.ICING, icingMethod = "sfip_nwp")?.id)
        assertEquals("square-cloud-bands", CompareLayers.preferredLayer(LayerFamily.CLOUDS, cloudExtent = "dd")?.id)
        assertEquals("cat-bands", CompareLayers.preferredLayer(LayerFamily.TURBULENCE)?.id)
    }

    @Test
    fun `interval summary reads like the web`() {
        assertEquals("2 of 3, most agree, most reach moderate, worst severe", CompareReadout.summary(interval("most"), "icing-bands"))
        assertEquals("1 of 3, few agree, worst severe", CompareReadout.summary(interval("some", agree = 1), "icing-bands"))
        assertEquals("3 of 3, all agree", CompareReadout.summary(interval("all", agree = 3), "inversion-bands"))
    }

    @Test
    fun `values print as percent tick or label`() {
        assertEquals("35%", CompareReadout.value(AgreementValue.Percent(34.6), "square-cloud-bands"))
        assertEquals("✓", CompareReadout.value(AgreementValue.Label("present"), "inversion-bands"))
        assertEquals("✗", CompareReadout.value(AgreementValue.Label("none"), "inversion-bands"))
        assertEquals("light", CompareReadout.value(AgreementValue.Label("light"), "icing-bands"))
    }

    @Test
    fun `band chips at a cursor`() {
        val icing = CompareLayers.layer("icing-bands")!!
        val iv = interval("most", byModel = mapOf("gfs" to AgreementValue.Label("light"), "ecmwf" to AgreementValue.Label("moderate")))
        val a = CompareAgreement(
            models = listOf("ecmwf", "gfs", "icon"),
            bands = mapOf("icing-bands" to listOf(point(4, 20.0, listOf(iv), noData = listOf("icon")))),
        )
        val inside = CompareReadout.chips(a, icing, 4, 6000.0, shortName)
        assertEquals("Ogimet-DD icing: 2 of 3, most agree, most reach moderate, worst severe", inside[0])
        assertEquals("ECMWF moderate · GFS light", inside[1])
        assertEquals("No data: ICON", inside[2])
        assertEquals("Ogimet-DD icing: none of 3", CompareReadout.chips(a, icing, 4, 12000.0, shortName)[0])
    }

    @Test
    fun `line chips give range and mean`() {
        val fz = CompareLayers.layer("freezing-level")!!
        val a = CompareAgreement(
            models = listOf("ecmwf", "gfs"),
            lines = mapOf("freezing-level" to listOf(AgreementLinePoint(0, 0.0, 2, 4000.0, 11000.0, 7500.0))),
        )
        assertEquals(listOf("0°C level: 4,000 ft–FL110, mean 7,500 ft (2 models)"), CompareReadout.chips(a, fz, 0, null, shortName))
    }

    // Model subset

    @Test
    fun `keeps at least two models`() {
        val all = listOf("ecmwf", "gfs", "icon")
        var choices = emptyMap<String, Boolean>()
        assertEquals(all, CompareSelection.includedModels(choices, all))
        choices = CompareSelection.toggle(choices, "icon", all)
        assertEquals(listOf("ecmwf", "gfs"), CompareSelection.includedModels(choices, all))
        assertFalse(CompareSelection.canExclude(choices, "gfs", all))
        assertEquals(choices, CompareSelection.toggle(choices, "gfs", all))
        choices = CompareSelection.toggle(choices, "icon", all)
        assertEquals(all, CompareSelection.includedModels(choices, all))
    }

    @Test
    fun `a new model joins and a choice that leaves one falls back to all`() {
        val choices = CompareSelection.toggle(emptyMap(), "icon", listOf("ecmwf", "gfs", "icon"))
        assertEquals(listOf("ecmwf", "gfs", "ukmo"), CompareSelection.includedModels(choices, listOf("ecmwf", "gfs", "icon", "ukmo")))
        assertEquals(listOf("ecmwf", "icon"), CompareSelection.includedModels(choices, listOf("ecmwf", "icon")))
        assertEquals(choices, CompareSelection.decode(CompareSelection.encode(choices)))
    }

    // Compare state

    @Test
    fun `mode layer and models survive a relaunch`() {
        val store = MapStore()
        val m = CompareModeController(store)
        m.enter(null) { null }
        m.selectLayer("sfip-bands")
        m.toggleModel("icon", listOf("ecmwf", "gfs", "icon"))
        val again = CompareModeController(store)
        assertTrue(again.isOn.value)
        assertEquals("sfip-bands", again.layerId.value)
        assertEquals(listOf("ecmwf", "gfs"), again.includedModels(listOf("ecmwf", "gfs", "icon")))
        again.exit()
        assertFalse(CompareModeController(store).isOn.value)
    }

    @Test
    fun `an unknown stored layer falls back to the default`() {
        val store = MapStore().apply { values[CompareModeController.KEY_LAYER] = "not-a-layer" }
        assertEquals(CompareLayers.DEFAULT_LAYER_ID, CompareModeController(store).layerId.value)
    }

    @Test
    fun `entering from a lens picks its family and a family keeps its last method`() {
        val m = CompareModeController(MapStore())
        m.selectLayer("square-cloud-bands")
        m.enter("icing") { CompareLayers.preferredLayer(it, icingMethod = "sfip_nwp") }
        assertEquals("sfip-bands", m.layerId.value)
        m.selectFamily(LayerFamily.CLOUDS) { null }
        assertEquals("square-cloud-bands", m.layerId.value)
        m.selectFamily(LayerFamily.ICING) { null }
        assertEquals("sfip-bands", m.layerId.value)
    }

    @Test
    fun `loads once per key and maps failures`() = runTest {
        val m = CompareModeController(MapStore())
        var calls = 0
        val payload = CompareAgreement(models = listOf("ecmwf", "gfs"))
        m.load("a") { calls++; payload }
        m.load("a") { calls++; payload }
        assertEquals(1, calls)
        assertEquals(CompareStatus.READY, m.status.value)
        assertNull(m.emptyMessage)

        m.load("b") { throw ApiError.NotFound }
        assertEquals(CompareStatus.UNAVAILABLE, m.status.value)
        assertNull(m.agreement.value)
        assertNotNull(m.emptyMessage)
        m.load("c") { throw ApiError.OfflineNotCached() }
        assertEquals(CompareStatus.OFFLINE, m.status.value)
    }

    // Painting

    @Test
    fun `cells reach the midpoints`() {
        val spans = CompareTiers.cellSpans(listOf(point(0, 0.0), point(1, 10.0), point(2, 30.0)))
        assertEquals(listOf(0.0, 5.0, 20.0), spans.map { it.left })
        assertEquals(listOf(5.0, 20.0, 30.0), spans.map { it.right })
    }

    @Test
    fun `tiers map to the web textures`() {
        assertEquals(CompareTiers.Fill.SOLID, CompareTiers.style("icing-bands", "all").fill)
        assertEquals(CompareTiers.Fill.STRIPES, CompareTiers.style("icing-bands", "most").fill)
        assertEquals(CompareTiers.Fill.HATCH, CompareTiers.style("icing-bands", "some").fill)
        assertEquals(CompareTiers.Fill.DOTS, CompareTiers.style("square-cloud-bands", "some").fill)
        // Turbulence is a hue ramp: opacity tiers, never a texture.
        val cat = CompareTiers.style("cat-bands", "some")
        assertEquals(CompareTiers.Fill.SOLID, cat.fill)
        assertEquals(0.18f, cat.alpha!!, 0f)
        assertEquals(1f, CompareTiers.textureInkAlpha(0.9f), 0f)
    }


    /** #1046: the default set goes as [], the cache entry the offline bundle carries. */
    @Test
    fun `all models request as empty so the bundle serves them`() {
        val all = listOf("ecmwf", "gfs", "icon")
        var choices = emptyMap<String, Boolean>()
        assertEquals(emptyList<String>(), CompareSelection.requestModels(choices, all))
        assertEquals("compare-agreement", CompareAgreement.cacheEndpoint(CompareSelection.requestModels(choices, all)))
        choices = CompareSelection.toggle(choices, "icon", all)
        assertTrue(CompareSelection.isSubset(choices, all))
        assertEquals(listOf("ecmwf", "gfs"), CompareSelection.requestModels(choices, all))
        choices = CompareSelection.includeAll(choices, all)
        assertFalse(CompareSelection.isSubset(choices, all))
        assertEquals(emptyList<String>(), CompareSelection.requestModels(choices, all))
    }

    @Test
    fun `offline with a subset says so`() {
        assertEquals("Needs a connection to compare models", CompareReadout.emptyMessage(CompareStatus.OFFLINE))
        assertEquals(
            "Needs a connection to compare this set",
            CompareReadout.emptyMessage(CompareStatus.OFFLINE, subset = true),
        )
        assertNull(CompareReadout.emptyMessage(CompareStatus.READY, subset = true))
    }
}
