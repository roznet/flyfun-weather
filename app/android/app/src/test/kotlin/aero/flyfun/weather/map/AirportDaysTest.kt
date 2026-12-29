package aero.flyfun.weather.map

import aero.flyfun.weather.data.MapsApi
import aero.flyfun.weather.model.AirportDaysResponse
import aero.flyfun.weather.model.ForecastDaysResponse
import aero.flyfun.weather.model.ForecastMapResponse
import aero.flyfun.weather.model.ForecastModelMode
import aero.flyfun.weather.model.FrequentAirportsResponse
import aero.flyfun.weather.model.HistoricalMapResponse
import aero.flyfun.weather.model.HistoricalRangeResponse
import aero.flyfun.weather.model.NavigationTarget
import aero.flyfun.weather.model.UniversalLinkRouter
import aero.flyfun.weather.model.WbJson
import aero.flyfun.weather.ui.map.AirportDaysFormat
import aero.flyfun.weather.ui.map.WindyLink
import aero.flyfun.weather.viewmodel.ForecastMapViewModel
import java.time.Instant
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The forecast-map airport card's Days view (#1158): decoding the shared server fixture
 * (`app/fixtures/api/airport-days.json`, the file web and iOS tests read), the layout rules ported
 * from web `airport-days-view.ts`, the Windy link, `fc.apView`, and the view model's fetch.
 */
class AirportDaysTest {

    private fun fixture(): AirportDaysResponse {
        val text = requireNotNull(javaClass.classLoader?.getResource("api/airport-days.json")) {
            "missing shared fixture api/airport-days.json"
        }.readText()
        return WbJson.decodeFromString(AirportDaysResponse.serializer(), text)
    }

    @Test
    fun `decodes the shared fixture`() {
        val d = fixture()
        assertEquals("EGTF", d.icao)
        assertEquals(listOf(6, 9, 12, 15, 18), d.hours)
        assertEquals(7, d.days.size)
        assertEquals(listOf(6, 12, 18), d.days[6].hours)
        // ICON stops at D+4: no block on D+6, so the view says "no data"
        assertNull(d.days[6].modes["icon"])
        assertTrue(d.days[0].slots[0].past)
        assertFalse(d.days[0].slots[0].isDaylight)
        val s = d.days[2].modes.getValue("majority").summary!!
        assertEquals(450.0, s.lowestCeilingFt!!, 0.0)
        assertEquals(15, s.lowestCeilingHour)
        assertEquals(36.0, s.maxWind!!.gustKt!!, 0.0)
    }

    @Test
    fun `folded row numbers match the web`() {
        val d = fixture()
        assertEquals("450 ft 15Z · 22G36 kt", AirportDaysFormat.summaryText(d.days[2].modes["majority"]?.summary))
        assertEquals("Thu 31", AirportDaysFormat.dayLabel("2026-12-31"))
        assertEquals("none", AirportDaysFormat.ceilingText(null))
        assertEquals("CAVOK", AirportDaysFormat.ceilingText(12000.0))
        assertEquals("CAVOK", AirportDaysFormat.ceilingWithUnit(12000.0))
        assertEquals("450 ft", AirportDaysFormat.ceilingWithUnit(450.0))
    }

    @Test
    fun `the last day leaves gaps under the shared hours`() {
        val d = fixture()
        val cells = AirportDaysFormat.stripCells(d.days[6], d.hours, "majority")
        assertEquals(listOf(6, null, 12, null, 18), cells.map { it?.hour })
        assertEquals(1, cells[2]?.index)
    }

    @Test
    fun `mode defaults to majority unless the map shows one model`() {
        val d = fixture()
        assertEquals("majority", AirportDaysFormat.defaultMode(ForecastModelMode.Worst))
        assertEquals("ecmwf", AirportDaysFormat.defaultMode(ForecastModelMode.Model("ecmwf")))
        assertEquals("icon", AirportDaysFormat.resolveMode(d, "icon"))
        assertEquals("majority", AirportDaysFormat.resolveMode(d, "arome"))
    }

    @Test
    fun `windy link matches the web builder`() {
        val t = Instant.parse("2026-12-31T15:00:00Z")
        assertEquals(
            "https://www.windy.com/51.348/-0.559/gfs/meteogram?gfs,2026-12-31-15,51.348,-0.559,8,i:pressure,p:metars",
            WindyLink.meteogramUrl(51.348, -0.559, t, "gfs"),
        )
        assertEquals(
            "https://www.windy.com/51.348/-0.559/meteogram?2026-12-31-15,51.348,-0.559,8,i:pressure,p:metars",
            WindyLink.meteogramUrl(51.348, -0.559, t, "ecmwf"),
        )
    }

    @Test
    fun `fc apView days opens the card on its Days view`() {
        val target = UniversalLinkRouter.navigationTarget(
            "https://weather.flyfun.aero/maps.html?fc.apt=EGTF&fc.apView=days",
        ) as NavigationTarget.ForecastMap
        assertEquals("days", target.airportView)
        val vm = ForecastMapViewModel(api = FakeApi(fixture()), scopeOverride = scope)
        vm.applyDeepLinkTarget(target)
        assertEquals(ForecastMapViewModel.AirportCardView.Days, vm.airportCardView.value)
    }

    @Test
    fun `view model fetches once per airport and drops a late answer`() {
        val api = FakeApi(fixture())
        val vm = ForecastMapViewModel(api = api, scopeOverride = scope)
        vm.select("EGTF")
        vm.loadAirportDays("EGTF")
        assertEquals("EGTF", vm.airportDays.value?.icao)
        assertEquals("majority", vm.daysMode())
        vm.loadAirportDays("EGTF")
        assertEquals(listOf("EGTF"), api.daysCalls)
        vm.setDaysMode("gfs")
        assertEquals("gfs", vm.daysMode())
        vm.toggleDay("2026-12-31")
        assertEquals(setOf("2026-12-31"), vm.openDays.value)

        val other = ForecastMapViewModel(api = FakeApi(fixture()), scopeOverride = scope)
        other.select("LFPG")
        other.loadAirportDays("EGTF")
        assertNull(other.airportDays.value)
    }

    private val scope = CoroutineScope(Dispatchers.Unconfined)

    private class FakeApi(private val days: AirportDaysResponse) : MapsApi {
        val daysCalls = mutableListOf<String>()
        override suspend fun getForecastDays() = ForecastDaysResponse()
        override suspend fun getForecastMap(day: Int, hourUtc: Int): ForecastMapResponse = ForecastMapResponse()
        override suspend fun getFrequentAirports() = FrequentAirportsResponse()
        override suspend fun getHistoricalRange() = HistoricalRangeResponse()
        override suspend fun getHistoricalMap(at: String, lead: Int) = HistoricalMapResponse()
        override suspend fun getNowMap() = HistoricalMapResponse()
        override suspend fun getAirportDays(icao: String): AirportDaysResponse {
            daysCalls += icao
            return days
        }
    }
}
