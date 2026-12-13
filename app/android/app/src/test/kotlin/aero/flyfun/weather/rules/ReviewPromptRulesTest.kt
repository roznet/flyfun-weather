package aero.flyfun.weather.rules

import aero.flyfun.weather.data.ReviewPromptStore
import aero.flyfun.weather.model.FlightResponse
import aero.flyfun.weather.model.FlightRole
import aero.flyfun.weather.model.rules.ReviewPromptRules
import aero.flyfun.weather.model.rules.ReviewPromptState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** When the Play rating prompt may ask. iOS twin: `ReviewPromptTests.swift`, same cases. */
class ReviewPromptRulesTest {

    private val day = 86_400_000L
    private val t0 = 1_800_000_000_000L // 2027-01-15 08:00 UTC

    private fun opened(vararg opens: Pair<String, Int>): ReviewPromptState =
        opens.fold(ReviewPromptState()) { state, (id, dayOffset) ->
            ReviewPromptRules.recordingBriefingOpened(state, id, isOwnFlight = true, nowMs = t0 + dayOffset * day)
        }

    private val qualified get() = opened("a" to 0, "b" to 0, "c" to 1)

    @Test
    fun `asks once three flights over two days`() {
        assertTrue(ReviewPromptRules.shouldAsk(qualified, t0 + 2 * day, "1.5", inFlight = false))
    }

    @Test
    fun `two flights do not qualify`() {
        assertFalse(ReviewPromptRules.isQualified(opened("a" to 0, "b" to 1)))
    }

    @Test
    fun `three flights on one day do not qualify`() {
        assertFalse(ReviewPromptRules.isQualified(opened("a" to 0, "b" to 0, "c" to 0)))
    }

    @Test
    fun `reopening a flight does not count twice`() {
        val state = opened("a" to 0, "a" to 1, "b" to 2)
        assertEquals(2, state.flightFirstOpenDays.size)
        assertEquals(ReviewPromptRules.dayKey(t0), state.flightFirstOpenDays["a"])
    }

    @Test
    fun `shared flights do not count`() {
        val state = ReviewPromptRules.recordingBriefingOpened(ReviewPromptState(), "x", isOwnFlight = false, nowMs = t0)
        assertTrue(state.flightFirstOpenDays.isEmpty())
    }

    @Test
    fun `never in flight`() {
        assertFalse(ReviewPromptRules.shouldAsk(qualified, t0 + 2 * day, "1.5", inFlight = true))
    }

    @Test
    fun `quiet after thumb down`() {
        val state = qualified.copy(lastThumbDownMs = t0 + 2 * day)
        assertFalse(ReviewPromptRules.shouldAsk(state, t0 + 15 * day, "1.5", inFlight = false))
        assertTrue(ReviewPromptRules.shouldAsk(state, t0 + 17 * day, "1.5", inFlight = false))
    }

    @Test
    fun `once per version and spaced`() {
        val state = qualified.copy(lastPromptMs = t0, lastPromptVersion = "1.5")
        assertFalse(ReviewPromptRules.shouldAsk(state, t0 + 300 * day, "1.5", inFlight = false))
        assertFalse(ReviewPromptRules.shouldAsk(state, t0 + 100 * day, "1.6", inFlight = false))
        assertTrue(ReviewPromptRules.shouldAsk(state, t0 + 121 * day, "1.6", inFlight = false))
    }

    @Test
    fun `tracked flights are capped`() {
        val opens = (0 until 60).map { "f$it" to it % 3 }.toTypedArray()
        assertEquals(ReviewPromptRules.MAX_TRACKED_FLIGHTS, opened(*opens).flightFirstOpenDays.size)
    }

    @Test
    fun `day key is UTC`() {
        assertEquals("2027-01-15", ReviewPromptRules.dayKey(t0 + (15.5 * 3_600_000).toLong()))
    }
}

class ReviewPromptStoreTest {

    private val day = 86_400_000L
    private fun flight(id: String, role: FlightRole? = null) =
        FlightResponse(id = id, waypoints = listOf("EGTF", "LFAT"), departureTime = "2026-11-21T10:00:00Z", role = role)

    private class Prefs { var value: String? = null }

    private fun store(prefs: Prefs, clock: () -> Long, inFlight: (FlightResponse) -> Boolean = { false }) =
        ReviewPromptStore(load = { prefs.value }, save = { prefs.value = it }, appVersion = "1.5",
            nowMs = clock, inFlight = inFlight).also { it.enabled = true }

    @Test
    fun `asks at the third flight on a second day then not again`() {
        var now = 1_800_000_000_000L
        val prefs = Prefs()
        val store = store(prefs, { now })
        listOf("a", "b").forEach { store.briefingOpened(flight(it)); store.briefingClosed(flight(it)) }
        assertEquals(0, store.requests.value)
        now += day
        store.briefingOpened(flight("c"))
        store.briefingClosed(flight("c"))
        assertEquals(1, store.requests.value)
        // A second moment before the presenter runs does not ask twice.
        store.thumbUp(flight("c"))
        assertEquals(1, store.requests.value)
        // The ask is recorded only when the presenter takes it.
        assertEquals(null, store.state.lastPromptVersion)
        assertTrue(store.takeRequest())
        assertFalse(store.takeRequest())
        store.thumbUp(flight("c"))
        assertEquals(1, store.requests.value)
        // Persisted: a new store over the same prefs remembers the ask.
        val reloaded = store(prefs, { now })
        assertEquals("1.5", reloaded.state.lastPromptVersion)
        assertEquals(3, reloaded.state.flightFirstOpenDays.size)
    }

    @Test
    fun `thumb up in flight does not ask`() {
        var now = 1_800_000_000_000L
        val store = store(Prefs(), { now }, inFlight = { it.id == "c" })
        store.briefingOpened(flight("a"))
        store.briefingOpened(flight("b"))
        now += day
        store.briefingOpened(flight("c"))
        store.thumbUp(flight("c"))
        assertEquals(0, store.requests.value)
    }

    @Test
    fun `shared flights and thumb down keep it quiet`() {
        var now = 1_800_000_000_000L
        val store = store(Prefs(), { now })
        store.briefingOpened(flight("a"))
        store.briefingOpened(flight("s", role = FlightRole.SUBSCRIBER))
        now += day
        store.briefingOpened(flight("b"))
        store.debriefedFlown()
        assertEquals(0, store.requests.value) // only two own flights
        store.briefingOpened(flight("c"))
        store.thumbDown()
        store.debriefedFlown()
        assertEquals(0, store.requests.value)
    }

    @Test
    fun `disabled sessions neither count nor ask`() {
        var now = 1_800_000_000_000L
        val store = store(Prefs(), { now })
        store.briefingOpened(flight("a"))
        store.briefingOpened(flight("b"))
        now += day
        store.briefingOpened(flight("c"))
        store.enabled = false
        store.briefingOpened(flight("d"))
        store.thumbUp(flight("c"))
        store.debriefedFlown()
        assertEquals(0, store.requests.value)
        assertEquals(3, store.state.flightFirstOpenDays.size)
        store.enabled = true
        store.debriefedFlown()
        assertEquals(1, store.requests.value)
    }

    @Test
    fun `an unknown flight never asks`() {
        var now = 1_800_000_000_000L
        val store = store(Prefs(), { now })
        store.briefingOpened(flight("a"))
        store.briefingOpened(flight("b"))
        now += day
        store.briefingOpened(flight("c"))
        store.briefingClosed(null)
        store.thumbUp(null)
        assertEquals(0, store.requests.value)
    }

    @Test
    fun `off until the session enables it`() {
        val store = ReviewPromptStore(load = { null }, save = {}, appVersion = "1.5")
        assertFalse(store.enabled)
        store.briefingOpened(flight("a"))
        assertTrue(store.state.flightFirstOpenDays.isEmpty())
    }
}
