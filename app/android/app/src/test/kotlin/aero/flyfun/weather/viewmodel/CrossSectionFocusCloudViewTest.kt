package aero.flyfun.weather.viewmodel

import aero.flyfun.weather.data.FixtureBriefingData
import aero.flyfun.weather.model.AdvisoriesResponse
import aero.flyfun.weather.model.CloudCorridorInfo
import aero.flyfun.weather.model.EnhancedCloudLayer
import aero.flyfun.weather.model.ModelAdvisoryResult
import aero.flyfun.weather.model.RouteAdvisoryResult
import aero.flyfun.weather.model.WbJson
import aero.flyfun.weather.model.viz.CloudView
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** While a card is focused, the cross-section draws the cloud view it was graded on (#1173),
 *  same rule as web `effectiveCloudView` and iOS `CrossSectionViewModel.effectiveCloudView`. */
class CrossSectionFocusCloudViewTest {

    private class MapStore(vararg initial: Pair<String, String?>) : CompareStore {
        val values = mutableMapOf(*initial)
        override fun getString(key: String): String? = values[key]
        override fun putString(key: String, value: String?) { values[key] = value }
    }

    private val key = CrossSectionViewModel.KEY_CLOUD_VIEW

    private val layer = WbJson.decodeFromString(
        EnhancedCloudLayer.serializer(),
        """{"base_ft": 2500, "top_ft": 7000, "coverage": "bkn", "mean_cloud_cover_pct": 70,
            "source": "nwp_3d_corridor", "cloudy_share_pct": 40, "bkn_share_pct": 20, "shade": 0.55}""",
    )

    private val withCorridor = FixtureBriefingData.routeAnalyses.let { base ->
        base.copy(
            cloudCorridor = CloudCorridorInfo(widthKm = 30.0),
            analyses = base.analyses.map { it.copy(corridorCloudLayers = mapOf("ecmwf" to listOf(layer))) },
        )
    }

    private fun line(model: String, gradedOn: String?) = ModelAdvisoryResult(model = model, gradedOn = gradedOn)

    private val advisories = AdvisoriesResponse(
        advisories = listOf(
            RouteAdvisoryResult(advisoryId = "aircraft_icing", perModel = listOf(line("ecmwf", "corridor"), line("gfs", "route"))),
            RouteAdvisoryResult(advisoryId = "cloud_top", perModel = listOf(line("ecmwf", "route"))),
            RouteAdvisoryResult(advisoryId = "turbulence", perModel = listOf(line("ecmwf", null))),
        ),
    )

    private fun viewModel(saved: String) = CrossSectionViewModel().apply {
        attachCloudViewStore(MapStore(key to saved))
        selectModel("ecmwf")
        updateBriefingData(analyses = withCorridor, elevationProfile = null, advisories = advisories)
    }

    @Test
    fun decodesGradedOnAndOlderPacks() {
        val json = """{"model": "ecmwf", "status": "amber", "graded_on": "corridor"}"""
        assertEquals("corridor", WbJson.decodeFromString(ModelAdvisoryResult.serializer(), json).gradedOn)
        assertNull(WbJson.decodeFromString(ModelAdvisoryResult.serializer(), """{"model": "ecmwf"}""").gradedOn)
    }

    @Test
    fun theRuleFollowsGradedOnPerModel() {
        fun eff(saved: CloudView, id: String?, model: String = "ecmwf", manual: String? = null, available: Boolean = true) =
            CrossSectionViewModel.effectiveCloudView(saved, id, manual, advisories, model, available)
        assertEquals(CloudView.GRADED, eff(CloudView.ROUTE, "aircraft_icing"))
        assertEquals(CloudView.ROUTE, eff(CloudView.MAX, "cloud_top"))
        assertEquals(CloudView.ROUTE, eff(CloudView.MAX, "aircraft_icing", model = "gfs"))
        assertEquals(CloudView.ROUTE, eff(CloudView.MAX, "aircraft_icing", available = false))
        assertEquals(CloudView.MAX, eff(CloudView.MAX, "turbulence"))
        assertEquals(CloudView.MAX, eff(CloudView.MAX, null))
        assertEquals(CloudView.ROUTE, eff(CloudView.ROUTE, "aircraft_icing", manual = "aircraft_icing"))
        assertEquals(CloudView.GRADED, eff(CloudView.ROUTE, "aircraft_icing", manual = "cloud_top"))
    }

    @Test
    fun focusDrawsTheGradedViewAndHidingTheHighlightBringsThePickBack() {
        val vm = viewModel("route")
        vm.applyAdvisoryFocus("aircraft_icing")
        assertEquals(CloudView.GRADED, vm.drawnCloudView.value)
        assertEquals(0.55, vm.vizRouteData.value!!.points[0].nwpCloudLayers.single().corridorShade!!, 1e-9)
        assertEquals(CloudView.ROUTE, vm.cloudView.value)
        vm.toggleAdvisoryHighlightVisible()
        assertEquals(CloudView.ROUTE, vm.drawnCloudView.value)
    }

    @Test
    fun aCardThatReadsNeitherLeavesTheViewAlone() {
        val vm = viewModel("max")
        vm.applyAdvisoryFocus("turbulence")
        assertEquals(CloudView.MAX, vm.drawnCloudView.value)
    }

    @Test
    fun aManualPickDuringTheFocusWinsAndIsSaved() {
        val store = MapStore(key to "route")
        val vm = CrossSectionViewModel().apply {
            attachCloudViewStore(store)
            selectModel("ecmwf")
            updateBriefingData(analyses = withCorridor, elevationProfile = null, advisories = advisories)
        }
        vm.applyAdvisoryFocus("aircraft_icing")
        // Picking the saved view while the card shows its own still counts.
        vm.setCloudView(CloudView.ROUTE)
        assertEquals(CloudView.ROUTE, vm.drawnCloudView.value)
        vm.setCloudView(CloudView.MAX)
        assertEquals(CloudView.MAX, vm.drawnCloudView.value)
        assertEquals("max", store.values[key])
        // Another card starts on its own view again.
        vm.applyAdvisoryFocus("cloud_top")
        assertEquals(CloudView.ROUTE, vm.drawnCloudView.value)
        assertEquals(CloudView.MAX, vm.cloudView.value)
    }
}
