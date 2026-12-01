package aero.flyfun.weather.journeys

import aero.flyfun.weather.model.BriefingTab
import aero.flyfun.weather.ui.briefing.briefingTabTestTag
import aero.flyfun.weather.ui.map.RouteMapSession
import aero.flyfun.weather.viewmodel.UiTestLaunch
import android.graphics.Bitmap
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.SemanticsNodeInteraction
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

/**
 * Play Store screenshots of the two showcase flights the App Store set uses
 * (`app/fixtures/showcase/`, see `ShowcaseFixture`), the same six screens with the same names as
 * on iOS (the owner's pick, 2026-12-01): the briefing for tomorrow (01 briefing, 03
 * cross-section, 05 Skew-T, 08 flights) and the flight caught mid-flight today (09 the Observed tab's airport cards and route
 * ribbon, 10 the route map's radar cells alone). Runs only from `scripts/capture/android_store.py`
 * (`flyfunStoreScreenshots=1`), which pulls `files/store-screenshots/` off the device.
 *
 * Every capture is a hard step: a store set missing a screen must fail, not ship short.
 */
@RunWith(AndroidJUnit4::class)
class ShowcaseScreenshotJourney : FlyfunUITestCase() {

    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val outDir = File(instrumentation.targetContext.filesDir, "store-screenshots")

    @Test
    fun captureStoreScreenshots() {
        assumeTrue(
            "store screenshots run only from scripts/capture/android_store.py",
            InstrumentationRegistry.getArguments().getString("flyfunStoreScreenshots") == "1",
        )
        outDir.deleteRecursively()
        outDir.mkdirs()
        val extras = showcaseExtras()
        // The cells layer alone: no radar tiles or satellite (the mock serves no imagery, and the
        // store shows only what the app draws), no lightning. Process-wide, as the map keeps it.
        instrumentation.runOnMainSync {
            RouteMapSession.radarPick = ""
            RouteMapSession.satellite = false
            RouteMapSession.lightning = false
            RouteMapSession.cells = true
        }

        launchMockApp(extras = extras)
        revealFlightList()
        waitForCard(BRIEFING_CARD_PREFIX)
        capture("08-flights")

        openCard(BRIEFING_CARD_PREFIX)
        capture("01-briefing")

        compose.onNodeWithTag(briefingTabTestTag(BriefingTab.CROSS_SECTION)).performClick()
        capture("03-cross-section")

        compose.onAllNodesWithText("Sounding").onFirst().performScrollTo()
        waitForTag(SKEWT_CANVAS, "the Skew-T should render").performScrollTo()
        capture("05-skewt")

        closeApp()

        // The live flight in a fresh launch: the app's clock reads the recorded tick.
        launchMockApp(extras = extras)
        revealFlightList()
        openCard(LIVE_CARD_PREFIX)
        waitForTag(briefingTabTestTag(BriefingTab.OBSERVED), "the live showcase should offer Observed").performClick()
        // The alerts and highlight lead; scroll the ribbon into view, the airport cards above it.
        // (The "Airports" pill is the METAR / runway-wind list, not these cards.)
        waitForTag("airportCards", "the Observed tab should draw its airport cards")
        waitForTag("observedRibbon", "the Observed tab should draw the route ribbon").performScrollTo()
        capture("09-live")

        compose.onNodeWithTag(briefingTabTestTag(BriefingTab.MAP)).performClick()
        capture("10-cells-map", settleMillis = MAP_SETTLE_MS)
    }

    /** Copy the showcase out of the test APK's assets into the app's files dir. */
    private fun showcaseExtras(): Map<String, String> {
        val dir = File(instrumentation.targetContext.filesDir, "showcase").apply { mkdirs() }
        fun copy(name: String): String {
            val dest = File(dir, name)
            instrumentation.context.assets.open(name).use { input -> dest.outputStream().use { input.copyTo(it) } }
            return dest.absolutePath
        }
        return mapOf(
            UiTestLaunch.EXTRA_MOCK_SHOWCASE to copy("showcase.json"),
            UiTestLaunch.EXTRA_MOCK_SHOWCASE_LIVE to copy("showcase-live.json"),
        )
    }

    private fun openCard(prefix: String) {
        waitForCard(prefix).performClick()
        waitForBriefingLoaded()
    }

    /** The flight id carries its (shifted) date: match the card by its route part, as iOS. */
    private fun waitForCard(routePrefix: String): SemanticsNodeInteraction {
        val prefix = "flightCard-$routePrefix"
        val matcher = SemanticsMatcher("testTag starts with $prefix") {
            it.config.getOrNull(SemanticsProperties.TestTag)?.startsWith(prefix) == true
        }
        try {
            compose.waitUntil(UI_TIMEOUT_MS) { compose.onAllNodes(matcher).fetchSemanticsNodes().isNotEmpty() }
        } catch (e: Throwable) {
            throw AssertionError("the showcase flight $routePrefix should be listed", e)
        }
        return compose.onAllNodes(matcher).onFirst()
    }

    private fun capture(screen: String, settleMillis: Long = RENDER_SETTLE_MS) {
        compose.waitForIdle()
        Thread.sleep(settleMillis)
        val shot: Bitmap = instrumentation.uiAutomation.takeScreenshot()
            ?: throw AssertionError("no screenshot for $screen")
        File(outDir, "$screen.png").outputStream().use { shot.compress(Bitmap.CompressFormat.PNG, 100, it) }
    }

    companion object {
        const val BRIEFING_CARD_PREFIX = "egtf_big_rem_sapre_lsgs-"
        const val LIVE_CARD_PREFIX = "egtf_lfmd-"
        const val RENDER_SETTLE_MS = 3_000L
        const val MAP_SETTLE_MS = 6_000L
        const val SKEWT_CANVAS = "skewTCanvas"
    }
}
