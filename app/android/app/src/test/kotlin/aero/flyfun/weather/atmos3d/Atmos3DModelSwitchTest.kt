package aero.flyfun.weather.atmos3d

import aero.flyfun.weather.data.MapsApi
import aero.flyfun.weather.model.ForecastDaysResponse
import aero.flyfun.weather.model.ForecastMapResponse
import aero.flyfun.weather.model.FrequentAirportsResponse
import aero.flyfun.weather.model.HistoricalMapResponse
import aero.flyfun.weather.model.HistoricalRangeResponse
import aero.flyfun.weather.model.IsoTime
import aero.flyfun.weather.model.atmos3d.A3DLayer
import aero.flyfun.weather.model.atmos3d.A3DLegend
import aero.flyfun.weather.model.atmos3d.A3DSettings
import aero.flyfun.weather.model.atmos3d.Atmos3DManifest
import aero.flyfun.weather.model.atmos3d.Atmos3DRun
import aero.flyfun.weather.model.atmos3d.Atmos3DStepEntry
import aero.flyfun.weather.viewmodel.Atmos3DOpen
import aero.flyfun.weather.viewmodel.Atmos3DViewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.File

/**
 * The 3D Synoptic view's ECMWF / ICON-EU switch (#1096): it keeps the valid time on screen and
 * takes the newest run of the other model with that step; with none it shows the chooser's
 * message, draws nothing under it, and switching back restores the scene. Mirrors the iOS
 * `Atmos3DModelSwitchTests.swift`.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Atmos3DModelSwitchTest {
    private val dispatcher = StandardTestDispatcher()

    @Before fun setUp() = Dispatchers.setMain(dispatcher)

    @After fun tearDown() = Dispatchers.resetMain()

    private val bytes: ByteArray by lazy {
        listOf("../../../web/tests/fixtures/atmos3d/step.a3d", "../../web/tests/fixtures/atmos3d/step.a3d")
            .map { File(it) }.first { it.exists() }.readBytes()
    }

    private class FakeApi(val manifests: Map<String, Atmos3DManifest>, val step: ByteArray) : MapsApi {
        val manifestRequests = ArrayList<String>()
        val stepRequests = ArrayList<String>()
        override suspend fun getForecastDays(): ForecastDaysResponse = error("not stubbed")
        override suspend fun getForecastMap(day: Int, hourUtc: Int): ForecastMapResponse = error("not stubbed")
        override suspend fun getFrequentAirports(): FrequentAirportsResponse = error("not stubbed")
        override suspend fun getHistoricalRange(): HistoricalRangeResponse = error("not stubbed")
        override suspend fun getHistoricalMap(at: String, lead: Int): HistoricalMapResponse = error("not stubbed")
        override suspend fun getNowMap(): HistoricalMapResponse = error("not stubbed")
        override suspend fun getAtmos3dManifest(model: String): Atmos3DManifest {
            manifestRequests += model
            return manifests[model] ?: error("no $model manifest")
        }
        override suspend fun getAtmos3dStep(model: String, init: String, hour: Int): ByteArray {
            stepRequests += "$model|$init|$hour"
            return step
        }
        override suspend fun getAtmos3dBasemap(): String = error("not stubbed")
    }

    private val valid = "2026-12-12T12:00:00Z"

    private fun api(icon: List<Atmos3DRun>?) = FakeApi(
        listOfNotNull(
            "ecmwf" to Atmos3DManifest("ecmwf", listOf(
                Atmos3DRun(model = "ecmwf", init = "2026-12-12T00:00:00Z", steps = listOf(
                    Atmos3DStepEntry(9, "2026-12-12T09:00:00Z"), Atmos3DStepEntry(12, valid),
                )),
            )),
            icon?.let { "icon" to Atmos3DManifest("icon", it) },
        ).toMap(),
        bytes,
    )

    private fun TestScope.opened(api: FakeApi): Atmos3DViewModel {
        val vm = Atmos3DViewModel(api, clock = { 0L }, work = dispatcher)
        vm.open(Atmos3DOpen.AtValid("ecmwf", IsoTime.parseEpochMs(valid)!!))
        advanceUntilIdle()
        val s = vm.state.value
        assertEquals(12, s.step?.hour)
        assertNotNull(s.stepData)
        assertNull(s.message)
        return vm
    }

    @Test
    fun `switching keeps the valid time and takes the newest run with that step`() = runTest(dispatcher) {
        val api = api(listOf(
            Atmos3DRun(model = "icon", init = "2026-12-12T00:00:00Z", steps = listOf(Atmos3DStepEntry(12, valid))),
            Atmos3DRun(model = "icon", init = "2026-12-12T06:00:00Z", steps = listOf(Atmos3DStepEntry(6, valid))),
            // Newest run, but no step at the valid time: never a neighbouring hour.
            Atmos3DRun(model = "icon", init = "2026-12-12T09:00:00Z", steps = listOf(Atmos3DStepEntry(6, "2026-12-12T15:00:00Z"))),
        ))
        val vm = opened(api)
        val settings = vm.state.value.settings.toggled(A3DLayer.FRONTS)
        vm.setSettings(settings)
        vm.selectModel("icon")
        advanceUntilIdle()
        val s = vm.state.value
        assertEquals("icon", s.model)
        assertEquals("icon", s.run?.model)
        assertEquals("2026-12-12T06:00:00Z", s.run?.init)
        assertEquals(6, s.step?.hour)
        assertEquals(valid, s.step?.valid)
        assertNull(s.message)
        assertNotNull(s.stepData)
        assertNotNull(s.scene)
        assertEquals(settings, s.settings)
        assertEquals("icon|2026-12-12T06:00:00Z|6", api.stepRequests.last())
        // Each model's list is fetched once, then kept.
        vm.selectModel("ecmwf")
        advanceUntilIdle()
        assertEquals("ecmwf", vm.state.value.run?.model)
        assertEquals(12, vm.state.value.step?.hour)
        assertEquals(listOf("ecmwf", "icon"), api.manifestRequests)
    }

    @Test
    fun `no cover shows the message and switching back restores the scene`() = runTest(dispatcher) {
        val api = api(listOf(
            Atmos3DRun(model = "icon", init = "2026-12-12T00:00:00Z", steps = listOf(Atmos3DStepEntry(9, "2026-12-12T09:00:00Z"))),
        ))
        val vm = opened(api)
        vm.selectModel("icon")
        advanceUntilIdle()
        var s = vm.state.value
        assertEquals("icon", s.model)
        assertEquals("icon", s.drawnModel)
        assertTrue(s.message!!.startsWith("No 3D snapshot covers this valid time"))
        // Nothing of the other model or another hour under the message, and no picker.
        assertNull(s.stepData)
        assertNull(s.scene)
        assertNull(s.run)
        assertTrue(vm.pickerSteps().isEmpty())
        assertFalse(s.loading)
        assertEquals(IsoTime.parseEpochMs(valid), s.validMs)
        vm.selectModel("ecmwf")
        advanceUntilIdle()
        s = vm.state.value
        assertEquals("ecmwf", s.model)
        assertNull(s.message)
        assertEquals("2026-12-12T00:00:00Z", s.run?.init)
        assertEquals(12, s.step?.hour)
        assertNotNull(s.scene)
    }

    @Test
    fun `a failed list shows why and switching back restores the scene`() = runTest(dispatcher) {
        val vm = opened(api(null))
        vm.selectModel("icon")
        advanceUntilIdle()
        var s = vm.state.value
        assertTrue(s.message!!.startsWith("The 3D snapshot list did not load"))
        assertNull(s.stepData)
        assertNull(s.scene)
        assertFalse(s.loading)
        vm.selectModel("ecmwf")
        advanceUntilIdle()
        s = vm.state.value
        assertNull(s.message)
        assertEquals(12, s.step?.hour)
        assertNotNull(s.scene)
    }

    @Test
    fun `a quick switch back never draws the model left behind`() = runTest(dispatcher) {
        val api = api(listOf(
            Atmos3DRun(model = "icon", init = "2026-12-12T06:00:00Z", steps = listOf(Atmos3DStepEntry(6, valid))),
        ))
        val vm = opened(api)
        vm.selectModel("icon")
        vm.selectModel("ecmwf")
        advanceUntilIdle()
        val s = vm.state.value
        assertEquals("ecmwf", s.model)
        assertEquals("ecmwf", s.run?.model)
        assertEquals(12, s.step?.hour)
        assertNull(s.message)
        assertTrue(api.stepRequests.none { it.startsWith("icon|") })
    }

    @Test
    fun `legend follows the model when nothing is drawn`() {
        val icing = { m: String? -> A3DLegend.items(null, A3DSettings(), m).first { it.title == "Icing proxy" }.text }
        assertTrue(icing("icon").startsWith("Not available for ICON-EU"))
        assertFalse(icing("ecmwf").startsWith("Not available"))
    }
}
