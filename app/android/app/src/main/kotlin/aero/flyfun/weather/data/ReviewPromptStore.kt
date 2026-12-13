package aero.flyfun.weather.data

import android.app.Activity
import android.content.Context
import android.util.Log
import aero.flyfun.weather.BuildConfig
import aero.flyfun.weather.model.AppClock
import aero.flyfun.weather.model.FlightResponse
import aero.flyfun.weather.model.WbJson
import aero.flyfun.weather.model.rules.ReviewPromptRules
import aero.flyfun.weather.model.rules.ReviewPromptState
import aero.flyfun.weather.service.FlightTrackingService
import com.google.android.play.core.review.ReviewManagerFactory
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Holds the rating-prompt state and decides when to ask ([ReviewPromptRules]). Screens report
 * moments; the root composable watches [requests] and calls [launch]. iOS twin: `ReviewPromptStore`.
 *
 * [inFlight] answers whether a flight is in its tracking window right now; a moment for such a
 * flight never asks.
 */
class ReviewPromptStore(
    private val load: () -> String?,
    private val save: (String) -> Unit,
    private val appVersion: String,
    private val nowMs: () -> Long = { AppClock.nowMs() },
    private val inFlight: (FlightResponse) -> Boolean = ::defaultInFlight,
) {
    private val _requests = MutableStateFlow(0)
    /** Bumped when a moment decides to ask. */
    val requests: StateFlow<Int> = _requests.asStateFlow()

    var state: ReviewPromptState = load()?.let {
        runCatching { WbJson.decodeFromString(ReviewPromptState.serializer(), it) }.getOrNull()
    } ?: ReviewPromptState()
        private set

    /**
     * True only in a real signed-in session, set by the root composable: until then, and in demo
     * and guest sessions, flights don't count and moments don't ask.
     */
    @Volatile
    var enabled: Boolean = false

    fun briefingOpened(flight: FlightResponse) {
        if (!enabled) return
        update(ReviewPromptRules.recordingBriefingOpened(state, flight.id, flight.isEditable, nowMs()))
    }

    fun thumbDown() = update(state.copy(lastThumbDownMs = nowMs()))

    /** A thumbs-up was sent from this flight's briefing. An unknown flight never asks (it could be in flight). */
    fun thumbUp(flight: FlightResponse?) = momentReached(flight?.let(inFlight) ?: true)

    /** Back on the flight list from this flight's briefing. An unknown flight never asks. */
    fun briefingClosed(flight: FlightResponse?) = momentReached(flight?.let(inFlight) ?: true)

    /** The flight list's quick debrief closed with the flight saved as flown. */
    fun debriefedFlown() = momentReached(false)

    /**
     * A request waits for the presenter. The ask is recorded only when the presenter takes it, so
     * a request that is never shown (no Activity, the effect cancelled) does not use up this
     * version's ask. Kept here, at process level, so a rotation does not ask twice.
     */
    private var requestPending = false

    /** The presenter is about to show the sheet: true once per request, and records the ask then. */
    @Synchronized
    fun takeRequest(): Boolean {
        if (!requestPending) return false
        requestPending = false
        update(state.copy(lastPromptMs = nowMs(), lastPromptVersion = appVersion))
        return true
    }

    @Synchronized
    private fun momentReached(inFlight: Boolean) {
        if (!enabled || requestPending) return
        if (!ReviewPromptRules.shouldAsk(state, nowMs(), appVersion, inFlight)) return
        requestPending = true
        _requests.value += 1
    }

    @Synchronized
    private fun update(next: ReviewPromptState) {
        if (next == state) return
        state = next
        save(WbJson.encodeToString(ReviewPromptState.serializer(), next))
    }

    companion object {
        private const val TAG = "ReviewPrompt"
        private const val PREFS = "review_prompt"
        private const val KEY = "state"

        /** The app's store, set in `FlyFunWeatherApp.onCreate`. Null in JVM tests. */
        @Volatile
        var shared: ReviewPromptStore? = null
            private set

        fun install(context: Context) {
            val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            shared = ReviewPromptStore(
                load = { prefs.getString(KEY, null) },
                save = { prefs.edit().putString(KEY, it).apply() },
                appVersion = BuildConfig.VERSION_NAME,
            )
        }

        private fun defaultInFlight(flight: FlightResponse): Boolean {
            val started = FlightTrackingService.isTracking.value &&
                FlightTrackingService.activeFlightId.value == flight.id
            return started || flight.isInTrackingWindow(started = started)
        }

        /** Shows Play's in-app review sheet. Play decides whether it appears (quota, installs from Play only). */
        fun launch(activity: Activity) {
            val manager = ReviewManagerFactory.create(activity)
            manager.requestReviewFlow().addOnCompleteListener { request ->
                if (request.isSuccessful) {
                    manager.launchReviewFlow(activity, request.result)
                } else {
                    Log.w(TAG, "Review flow unavailable", request.exception)
                }
            }
        }
    }
}
