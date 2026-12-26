package aero.flyfun.weather.viewmodel

import aero.flyfun.weather.data.FixtureBriefingData
import aero.flyfun.weather.model.CloudCorridorInfo
import aero.flyfun.weather.model.EnhancedCloudLayer
import aero.flyfun.weather.model.WbJson
import aero.flyfun.weather.model.viz.CloudView
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** The cross-section "Cloud and icing at" pick is saved on the device (#1152), like iOS
 *  `crossSectionCloudView` and web `vizSettings.cloudView`. */
class CrossSectionCloudViewStoreTest {

    private class MapStore(vararg initial: Pair<String, String?>) : CompareStore {
        val values = mutableMapOf(*initial)
        override fun getString(key: String): String? = values[key]
        override fun putString(key: String, value: String?) { values[key] = value }
    }

    private val key = CrossSectionViewModel.KEY_CLOUD_VIEW

    private val noCorridor = FixtureBriefingData.routeAnalyses

    private val layer = WbJson.decodeFromString(
        EnhancedCloudLayer.serializer(),
        """{"base_ft": 2500, "top_ft": 7000, "coverage": "bkn", "mean_cloud_cover_pct": 70,
            "source": "nwp_3d_corridor", "cloudy_share_pct": 40, "bkn_share_pct": 20, "shade": 0.55}""",
    )

    private val withCorridor = noCorridor.copy(
        cloudCorridor = CloudCorridorInfo(widthKm = 30.0),
        analyses = noCorridor.analyses.map { it.copy(corridorCloudLayers = mapOf("ecmwf" to listOf(layer))) },
    )

    private fun viewModel(store: CompareStore) = CrossSectionViewModel().apply {
        attachCloudViewStore(store)
        selectModel("ecmwf")
    }

    private fun CrossSectionViewModel.drawnShade(): Double? =
        vizRouteData.value!!.points[0].nwpCloudLayers.single().corridorShade

    @Test
    fun aPickIsSavedAsItsId() {
        val store = MapStore()
        val vm = viewModel(store)
        vm.setCloudView(CloudView.GRADED)
        assertEquals("graded", store.values[key])
        vm.setCloudView(CloudView.ROUTE)
        assertEquals("route", store.values[key])
    }

    @Test
    fun aSavedPickIsRestoredBeforeTheFirstDraw() {
        val vm = viewModel(MapStore(key to "graded"))
        assertEquals(CloudView.GRADED, vm.cloudView.value)
        vm.updateBriefingData(analyses = withCorridor, elevationProfile = null)
        assertTrue(vm.cloudViewAvailable.value)
        assertEquals(0.55, vm.drawnShade()!!, 1e-9)
    }

    @Test
    fun aMissingOrUnknownSavedValueMeansRouteOnly() {
        assertEquals(CloudView.ROUTE, viewModel(MapStore()).cloudView.value)
        assertEquals(CloudView.ROUTE, viewModel(MapStore(key to "corridor-v9")).cloudView.value)
    }

    @Test
    fun aBriefingWithoutCorridorDataDrawsTheRouteButKeepsThePick() {
        val store = MapStore(key to "graded")
        val vm = viewModel(store)
        vm.updateBriefingData(analyses = noCorridor, elevationProfile = null)
        assertFalse(vm.cloudViewAvailable.value)
        assertEquals(CloudView.GRADED, vm.cloudView.value)
        assertEquals("graded", store.values[key])

        vm.updateBriefingData(analyses = withCorridor, elevationProfile = null)
        assertEquals(0.55, vm.drawnShade()!!, 1e-9)
    }

    @Test
    fun onlyTheFirstStoreCounts() {
        val vm = viewModel(MapStore(key to "max"))
        vm.attachCloudViewStore(MapStore(key to "graded"))
        assertEquals(CloudView.MAX, vm.cloudView.value)
    }
}
