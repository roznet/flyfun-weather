package aero.flyfun.weather.model.rules

import aero.flyfun.weather.model.AppClock
import aero.flyfun.weather.model.DebriefAnswerItem
import aero.flyfun.weather.model.DebriefQuestion
import aero.flyfun.weather.model.DebriefReport
import aero.flyfun.weather.model.DebriefRequest
import aero.flyfun.weather.model.DebriefResponse
import aero.flyfun.weather.model.FlightResponse
import aero.flyfun.weather.model.FlightSection

/**
 * The Debrief section (#1024): layout decisions only. Which questions are asked, their wording
 * and their options are the server's (#1023 report); nothing here judges the weather.
 * Twins: web `components/debrief-section.ts`, iOS `DebriefSectionViewModel`.
 */
object DebriefSectionRules {
    enum class Decision(val wire: String, val label: String, val tag: String) {
        FLOWN("flown", "I flew it", "debriefFlown"),
        CANCELLED("cancelled", "I cancelled", "debriefCancelled"),
        MONITORING("monitoring", "Monitor only", "debriefMonitoring"),
    }

    /**
     * The decisions offered, in order (#1062): all three in the section and on a past flight;
     * before departure the list's quick debrief offers only cancelled and monitor only, which a
     * pilot knows ahead.
     */
    fun offered(isPast: Boolean): List<Decision> =
        if (isPast) Decision.entries else listOf(Decision.CANCELLED, Decision.MONITORING)

    /**
     * The list offers a quick debrief (#1062): owner only; before departure, or a recent past
     * flight, or one whose report still has open questions. Twins: web `flights-ui.ts`, iOS
     * `FlightResponse.offersQuickDebrief`.
     */
    fun offersQuickDebrief(flight: FlightResponse, nowEpochMs: Long = AppClock.nowMs()): Boolean {
        if (!flight.isEditable) return false
        return !flight.isPast(nowEpochMs) || flight.flightSection == FlightSection.RECENT || flight.questionsOpen > 0
    }

    const val MONITORING_NOTE =
        "Set up to watch the weather, not to fly. It stays out of the flown and cancelled stats."

    /**
     * The body of a decision save. A note on an old-form flown debrief keeps its graded outcomes:
     * the questions form would re-derive them from (absent) answers.
     */
    fun request(decision: Decision, reasons: List<String>, note: String?, stored: DebriefResponse?): DebriefRequest {
        val trimmed = note?.trim()?.takeIf { it.isNotEmpty() }
        val keepLegacy = decision == Decision.FLOWN && stored?.decision == "flown" && stored.form == "legacy"
        return if (keepLegacy) {
            DebriefRequest(decision = decision.wire, reasons = reasons, outcomes = stored!!.outcomes, note = trimmed, form = "legacy")
        } else {
            DebriefRequest(decision = decision.wire, reasons = reasons, note = trimmed)
        }
    }

    /**
     * Cancel reasons, in the server's taxonomy order with its labels (`debriefs/taxonomy.py`
     * `TAG_LABELS`). A hand copy, like the web's `debrief-taxonomy.ts`: Android does not read
     * the help catalog's `debrief` key yet. Drift fails `tests/test_debrief_taxonomy_copies.py`.
     */
    val CANCEL_REASONS: List<Pair<String, String>> = listOf(
        "IMC" to "IMC",
        "ICE" to "Icing",
        "WIND" to "Wind",
        "TS" to "Thunderstorm",
        "TURB" to "Turbulence",
        "FRZ" to "Freezing precip",
        "VIS" to "Visibility",
        "OPS" to "Operational",
    )

    const val NOTE_MAX_LENGTH = 300

    /**
     * The note as typed (trimmed) differs from the one stored with a decision. The list's quick
     * debrief saves it on Done rather than drop it. A note over the limit is never sent.
     */
    fun hasUnsavedNote(typed: String, debrief: DebriefResponse?): Boolean {
        if (debrief == null || debrief.decision.isBlank() || typed.length > NOTE_MAX_LENGTH) return false
        return typed.trim().ifEmpty { null } != debrief.note
    }

    /** The stored decision, else flown once any question has an answer. */
    fun decision(debrief: DebriefResponse?, report: DebriefReport?): Decision? = when (debrief?.decision) {
        "flown" -> Decision.FLOWN
        "cancelled" -> Decision.CANCELLED
        "monitoring" -> Decision.MONITORING
        else -> if (report?.questions?.any { it.answer != null } == true) Decision.FLOWN else null
    }

    /** Whether the section is due (#1024): owner, and the report is built or the window is over. */
    fun isDue(flight: FlightResponse?, nowEpochMs: Long = AppClock.nowMs(), started: Boolean = false): Boolean {
        if (flight == null || !flight.isEditable) return false
        return flight.debriefReady || flight.hasLiveObservationWindowEnded(nowEpochMs, started)
    }

    /** The avoided toggle as shown: the stored answer's, else what was ticked before answering. */
    fun isAvoided(question: DebriefQuestion, pending: Map<String, Boolean>): Boolean =
        question.answer?.avoided ?: pending[question.id] ?: false

    /** Tapping an option: answer it, or clear it when it is the stored answer. */
    fun answerTap(question: DebriefQuestion, option: String, pending: Map<String, Boolean>): DebriefAnswerItem =
        DebriefAnswerItem(
            questionId = question.id,
            answer = if (question.answer?.answer == option) null else option,
            avoided = isAvoided(question, pending),
        )

    /** The reasons after toggling [tag], in taxonomy order. */
    fun toggledReasons(current: List<String>, tag: String): List<String> {
        val set = current.toMutableSet()
        if (!set.add(tag)) set.remove(tag)
        return CANCEL_REASONS.map { it.first }.filter { it in set }
    }

    /** Open questions in the loaded report (the server's `questions_open` once re-read). */
    fun openQuestions(report: DebriefReport?): Int = report?.questions?.count { it.answer == null } ?: 0
}
