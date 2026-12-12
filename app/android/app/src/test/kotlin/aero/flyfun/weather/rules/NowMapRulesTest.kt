package aero.flyfun.weather.rules

import aero.flyfun.weather.model.MapViewport
import aero.flyfun.weather.model.rules.LatLonBox
import aero.flyfun.weather.model.rules.NowLayer
import aero.flyfun.weather.model.rules.NowMapRules
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Ports web/tests/unit/now-layers-url.test.ts, plus the share URL and flash box (#1074). */
class NowMapRulesTest {

    @Test
    fun `elides the default set so a bare link stays bare`() {
        assertEquals("", NowMapRules.encode(NowMapRules.DEFAULT_LAYERS))
    }

    @Test
    fun `carries a custom set in a fixed order`() {
        val layers = NowMapRules.DEFAULT_LAYERS - NowLayer.SATELLITE + NowLayer.RAIN
        assertEquals("airports,radar,lightning,cells,rain", NowMapRules.encode(layers))
    }

    @Test
    fun `distinguishes everything off from no key`() {
        assertEquals("none", NowMapRules.encode(emptySet()))
        assertEquals(emptySet<NowLayer>(), NowMapRules.decode("none"))
        assertNull(NowMapRules.decode(null))
    }

    @Test
    fun `round trips`() {
        val layers = setOf(NowLayer.RADAR, NowLayer.LIGHTNING, NowLayer.CELLS)
        assertEquals(layers, NowMapRules.decode(NowMapRules.encode(layers)))
    }

    @Test
    fun `drops unknown names next to known ones and rejects only unknowns`() {
        assertEquals(setOf(NowLayer.RADAR), NowMapRules.decode("radar,hail"))
        assertNull(NowMapRules.decode("hail,fog"))
    }

    @Test
    fun `a link spelling out the default set decodes to it and explicit keeps it spelled out`() {
        assertEquals(NowMapRules.DEFAULT_LAYERS, NowMapRules.decode("cells,radar,airports,lightning,satellite"))
        assertEquals("airports,radar,satellite,lightning,cells", NowMapRules.explicit(NowMapRules.DEFAULT_LAYERS))
    }

    @Test
    fun `rain needs the cells overlay`() {
        assertFalse(NowMapRules.showsRain(setOf(NowLayer.RAIN)))
        assertTrue(NowMapRules.showsRain(setOf(NowLayer.CELLS, NowLayer.RAIN)))
    }

    @Test
    fun `share url has the web shape`() {
        assertEquals(
            "https://weather.flyfun.aero/maps.html?tab=now&now.view=45.00,6.00,8",
            NowMapRules.shareUrl(MapViewport(45.0, 6.0, 8), NowMapRules.DEFAULT_LAYERS, null),
        )
        assertEquals(
            "https://weather.flyfun.aero/maps.html?tab=now&now.view=0.00,-1.25,5&now.layers=radar,rain&now.apt=LFLL",
            NowMapRules.shareUrl(MapViewport(-0.001, -1.25, 5), setOf(NowLayer.RADAR, NowLayer.RAIN), "LFLL"),
        )
        assertEquals(
            "https://weather.flyfun.aero/maps.html?tab=now&now.layers=none",
            NowMapRules.shareUrl(null, emptySet(), ""),
        )
    }

    @Test
    fun `flash box keeps a small view and caps a wide one around its middle`() {
        val small = LatLonBox(south = 43.0, west = 3.0, north = 47.0, east = 9.0)
        assertEquals(small, NowMapRules.flashBox(small))
        val wide = NowMapRules.flashBox(LatLonBox(south = -80.0, west = -180.0, north = 80.0, east = 180.0))
        assertEquals(LatLonBox(south = -40.0, west = -40.0, north = 40.0, east = 40.0), wide)
    }
}
