package aero.flyfun.weather.journeys

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.ext.junit.runners.AndroidJUnit4
import aero.flyfun.weather.model.BriefingTab
import aero.flyfun.weather.viewmodel.UiTestLaunch
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

/** The briefing journeys, on the shared `fixture-1` (LFMD → LFML, AMBER with a RED convective). */
@RunWith(AndroidJUnit4::class)
class BriefingUITests : FlyfunUITestCase() {

    /**
     * Every briefing tab opens and shows its own content, not the loading or "no data"
     * placeholder. One smoke test for the whole briefing, where iOS has a test per tab. The live
     * layer is on so that Observed is offered.
     */
    @Test
    fun testEveryBriefingTabShowsContent() {
        launchMockApp(extras = mapOf(UiTestLaunch.EXTRA_MOCK_LIVE to "1"))
        openFixture1Briefing()

        val content = mapOf(
            BriefingTab.DISCUSSION to "discussionSynoptic",
            BriefingTab.CROSS_SECTION to "crossSectionCanvas",
            BriefingTab.MAP to "routeMapCanvas",
            BriefingTab.OBSERVED to "observedStations",
            // Last, so the tab the briefing opened on is also reached by switching to it.
            BriefingTab.ADVISORY to CONVECTIVE_EXPAND,
        )
        // Tabs whose content is an item of a lazy list, maybe below the fold.
        val listTabs = setOf(BriefingTab.OBSERVED, BriefingTab.ADVISORY)
        // A tab added later must be added here too.
        assertTrue(content.keys.containsAll(BriefingTab.entries))
        content.forEach { (tab, tag) ->
            switchToBriefingTab(tab)
            val message = "the ${tab.title} tab should show its content"
            val node = if (tab in listTabs) waitForTagInList(tag, message) else waitForTag(tag, message)
            node.assertIsDisplayed()
        }
    }

    /**
     * Why the convective advisory is RED: expanding its card shows what each model said. Android
     * has no separate detail sheet; this is its counterpart of iOS `testBriefingAdvisoryDrillDown`.
     */
    @Test
    fun testBriefingAdvisoryDrillDown() {
        launchMockApp()
        openFixture1Briefing()

        val expand = waitForTagInList(CONVECTIVE_EXPAND, "the RED convective advisory should be listed")
        assertTrue(
            "the per-model detail should start collapsed",
            compose.onAllNodesWithTag("advisoryDetailModel-gfs").fetchSemanticsNodes().isEmpty(),
        )
        expand.performScrollTo().performClick()

        waitForTag("advisoryDetailModel-gfs", "the GFS row (the RED driver) should be shown")
            .performScrollTo()
            .assertIsDisplayed()
        waitForTag("advisoryDetailModel-ecmwf", "the ECMWF row should be shown")
            .performScrollTo()
            .assertIsDisplayed()
    }
}

private const val CONVECTIVE_EXPAND = "advisoryExpand-convective"
