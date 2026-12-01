package aero.flyfun.weather

import aero.flyfun.weather.data.ShowcaseFixture
import aero.flyfun.weather.model.rules.CellsOverlayRules
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.ZoneOffset
import java.time.ZonedDateTime

/**
 * The store-screenshot showcase (`app/fixtures/showcase/`) still decodes through the production
 * DTOs and shifts its dates — the Android twin of iOS `FixtureShowcaseTests`. The journey runs only
 * on demand, so this is what tells CI a fixture drifted from the models; rerun
 * `scripts/export_showcase_fixture_ios.py trim [--live]` then.
 */
class ShowcaseFixtureTest {

    private fun text(name: String): String =
        javaClass.classLoader!!.getResourceAsStream("showcase/$name")!!.bufferedReader().use { it.readText() }

    private val now = ZonedDateTime.of(2027, 3, 31, 22, 0, 0, 0, ZoneOffset.UTC).toInstant().toEpochMilli()

    @Test
    fun briefingDepartsTomorrowWithNoClock() {
        val s = ShowcaseFixture.parse(text("showcase.json"), now)
        assertEquals("2027-04-01", s.flight.targetDate)
        assertTrue(s.flight.departureTime.contains("2027-04-01T13:00:00"))
        assertEquals(listOf("ecmwf"), s.routeAnalyses.models)
        assertTrue(s.soundingProfiles.isNotEmpty())
        assertNotNull(s.advisoryDetails["vfr_feasibility"])
        assertNull(s.clockEpochMs)
        assertNull(s.cellFrames)
    }

    @Test
    fun liveShowcaseFliesTodayWithItsTickAndCells() {
        val s = ShowcaseFixture.parse(text("showcase-live.json"), now)
        assertEquals("2027-03-31", s.flight.targetDate)
        assertEquals("ZZ-DEMO", s.flight.aircraft?.tailNumber)
        assertNotNull(s.liveLayer.glance)
        assertNotNull(s.liveLayer.ribbon)
        assertNotNull(s.clockEpochMs)
        val clock = s.clockEpochMs!!
        // The cell frame is current at the pinned clock, so the map draws it…
        val match = CellsOverlayRules.match(s.cellFrames, nowMs = clock)
        assertTrue("cell frame should be current at the pinned clock, got $match", match is CellsOverlayRules.Match.Ok)
        assertFalse(s.cellDisplay!!.cells.isEmpty())
        // …and the flight is inside its live window, so Observed is offered.
        assertTrue(s.flight.isInLiveObservationWindow(nowEpochMs = clock))
    }

    @Test
    fun shiftsEveryDateAcrossMonthEnds() {
        val dec30 = ZonedDateTime.of(2026, 12, 30, 0, 0, 0, 0, ZoneOffset.UTC).toInstant().toEpochMilli()
        val text = """{"target_date": "2026-10-12", "a": "2026-10-11T23:00:00Z", "b": "on 2026-10-13 18Z"}"""
        assertEquals(
            """{"target_date": "2026-12-31", "a": "2026-12-30T23:00:00Z", "b": "on 2027-01-01 18Z"}""",
            ShowcaseFixture.shiftDates(text, 1, dec30),
        )
        assertNull(ShowcaseFixture.shiftDates("""{"a": "2026-10-12"}""", 1, dec30))
    }
}
