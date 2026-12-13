package aero.flyfun.weather.model.rules

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import java.time.Instant
import java.time.ZoneOffset

/** What the Play rating prompt has seen on this device. Kept in SharedPreferences; nothing goes to the server. */
@Serializable
data class ReviewPromptState(
    /** Own flights whose briefing was opened, flight id → UTC day (`yyyy-MM-dd`) of the first open. */
    @SerialName("flight_first_open_days")
    val flightFirstOpenDays: Map<String, String> = emptyMap(),
    @SerialName("last_thumb_down_ms")
    val lastThumbDownMs: Long? = null,
    @SerialName("last_prompt_ms")
    val lastPromptMs: Long? = null,
    /** versionName the last prompt was asked on. */
    @SerialName("last_prompt_version")
    val lastPromptVersion: String? = null,
)

/**
 * When to ask for a Play / App Store rating.
 * SYNC: iOS `ReviewPromptRules` in `app/flyfun-weather/flyfun-weather/Services/ReviewPrompt.swift`
 * (tests: `ReviewPromptTests.swift`). Keep the numbers, rules and test cases identical.
 *
 * A pilot qualifies once they have opened the briefing of at least [MIN_FLIGHTS] of their
 * own flights, first opened on at least [MIN_DAYS] different days: they came back and used the
 * app for new flights. The moments that may ask are positive or at the end of a task (a
 * thumbs-up, a quick debrief marked flown, back to the flight list from a briefing), and never
 * while a flight is in its tracking window.
 */
object ReviewPromptRules {
    const val MIN_FLIGHTS = 3
    const val MIN_DAYS = 2
    /** No ask within this many days of a thumbs-down. */
    const val THUMB_DOWN_QUIET_DAYS = 14
    /** Days between two asks (the store caps on its side as well). */
    const val MIN_DAYS_BETWEEN_PROMPTS = 120
    const val MAX_TRACKED_FLIGHTS = 50
    private const val DAY_MS = 86_400_000L

    fun dayKey(epochMs: Long): String =
        Instant.ofEpochMilli(epochMs).atOffset(ZoneOffset.UTC).toLocalDate().toString()

    /** The state after opening a flight's briefing. Only own flights count: a shared one was planned by someone else. */
    fun recordingBriefingOpened(state: ReviewPromptState, flightId: String, isOwnFlight: Boolean, nowMs: Long): ReviewPromptState {
        if (!isOwnFlight || flightId in state.flightFirstOpenDays ||
            state.flightFirstOpenDays.size >= MAX_TRACKED_FLIGHTS
        ) return state
        return state.copy(flightFirstOpenDays = state.flightFirstOpenDays + (flightId to dayKey(nowMs)))
    }

    fun isQualified(state: ReviewPromptState): Boolean =
        state.flightFirstOpenDays.size >= MIN_FLIGHTS &&
            state.flightFirstOpenDays.values.toSet().size >= MIN_DAYS

    /** Whether a prompt moment should ask now. */
    fun shouldAsk(state: ReviewPromptState, nowMs: Long, appVersion: String, inFlight: Boolean): Boolean {
        if (inFlight || !isQualified(state)) return false
        state.lastThumbDownMs?.let { if (nowMs - it < THUMB_DOWN_QUIET_DAYS * DAY_MS) return false }
        if (state.lastPromptVersion == appVersion) return false
        state.lastPromptMs?.let { if (nowMs - it < MIN_DAYS_BETWEEN_PROMPTS * DAY_MS) return false }
        return true
    }
}
