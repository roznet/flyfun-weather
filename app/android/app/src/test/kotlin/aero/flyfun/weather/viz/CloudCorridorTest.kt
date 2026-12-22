package aero.flyfun.weather.viz

import aero.flyfun.weather.data.FixtureBriefingData
import aero.flyfun.weather.model.CloudCorridorInfo
import aero.flyfun.weather.model.EnhancedCloudLayer
import aero.flyfun.weather.model.RouteAnalysesResponse
import aero.flyfun.weather.model.WbJson
import aero.flyfun.weather.model.viz.CloudView
import aero.flyfun.weather.model.viz.VizDataExtractor
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Corridor cloud view (#1131). Same cases as web `cloud-corridor.test.ts` and iOS `CloudCorridorTests`. */
class CloudCorridorTest {

    private val old = FixtureBriefingData.routeAnalyses

    /** Server field names, decoded as in production. */
    private val layer = WbJson.decodeFromString(
        EnhancedCloudLayer.serializer(),
        """{"base_ft": 2500, "top_ft": 7000, "coverage": "bkn", "mean_cloud_cover_pct": 70,
            "source": "nwp_3d_corridor", "cloudy_share_pct": 40, "bkn_share_pct": 20, "shade": 0.55}""",
    )

    private val with = old.copy(
        cloudCorridor = CloudCorridorInfo(widthKm = 30.0),
        analyses = old.analyses.map { it.copy(corridorCloudLayers = mapOf("ecmwf" to listOf(layer))) },
    )

    @Test
    fun availableOnlyForAModelWithCorridorData() {
        assertTrue(VizDataExtractor.hasCorridorCloud(with, "ecmwf"))
        assertFalse(VizDataExtractor.hasCorridorCloud(with, "gfs"))
        assertFalse(VizDataExtractor.hasCorridorCloud(old, "ecmwf"))
    }

    @Test
    fun layersSwapInOnlyInThe30KmViews() {
        fun layers(view: CloudView, from: RouteAnalysesResponse = with) =
            requireNotNull(VizDataExtractor.extractVizData(from, selectedModel = "ecmwf", cloudView = view))
                .points[0].nwpCloudLayers
        assertEquals(layers(CloudView.ROUTE, old), layers(CloudView.ROUTE))
        val max = layers(CloudView.MAX).single()
        assertEquals(2500.0, max.baseFt, 1e-9)
        assertEquals(7000.0, max.topFt, 1e-9)
        assertEquals(40.0, max.corridorSharePct!!, 1e-9)
        assertEquals(20.0, max.corridorBknSharePct!!, 1e-9)
        assertNull(max.corridorShade) // full strength
        assertEquals(0.55, layers(CloudView.GRADED).single().corridorShade!!, 1e-9)
    }
}
