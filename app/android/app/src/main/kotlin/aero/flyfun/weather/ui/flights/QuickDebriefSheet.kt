package aero.flyfun.weather.ui.flights

import aero.flyfun.weather.data.ReviewPromptStore
import aero.flyfun.weather.model.DebriefRequest
import aero.flyfun.weather.model.DebriefResponse
import aero.flyfun.weather.model.FlightResponse
import aero.flyfun.weather.model.rules.DebriefSectionRules
import aero.flyfun.weather.ui.briefing.BriefingPalette
import aero.flyfun.weather.ui.briefing.DebriefMonitoringNote
import aero.flyfun.weather.ui.briefing.DebriefNote
import aero.flyfun.weather.ui.briefing.DebriefReasonChips
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

/**
 * Quick debrief from the flight list (#1062): flown / cancelled / monitor only, the cancel
 * reasons and the note, in a bottom sheet. Each tap saves, like the briefing's Debrief section,
 * whose pieces it reuses. Before departure only cancelled and monitor only are offered. The
 * report's questions stay in the briefing: "Open debrief" goes there.
 * Twins: web `components/quick-debrief.ts`, iOS `QuickDebriefSheet`.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun QuickDebriefSheet(
    flight: FlightResponse,
    save: (DebriefRequest, (DebriefResponse?) -> Unit) -> Unit,
    onOpenBriefing: () -> Unit,
    onClose: (saved: Boolean) -> Unit,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    val isPast = remember(flight.id) { flight.isPast() }
    var debrief by remember(flight.id) { mutableStateOf(flight.debrief) }
    var note by remember(flight.id) { mutableStateOf(flight.debrief?.note.orEmpty()) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var saved by remember { mutableStateOf(false) }
    val decision = DebriefSectionRules.decision(debrief, null)

    fun send(d: DebriefSectionRules.Decision, reasons: List<String>, text: String?, after: () -> Unit = {}) {
        if (busy) return
        busy = true
        error = null
        save(DebriefSectionRules.request(d, reasons, text, debrief)) { stored ->
            busy = false
            if (stored != null) {
                debrief = stored
                saved = true
                after()
            } else {
                error = "Could not save. Check your connection and try again."
            }
        }
    }

    // A flight saved as flown: a moment the rating prompt may ask.
    fun close(didSave: Boolean) {
        if (didSave && debrief?.decision == "flown") ReviewPromptStore.shared?.debriefedFlown()
        onClose(didSave)
    }

    // The typed note when it fits, else the stored one (a decision tap never drops a draft).
    fun noteToSend(): String? =
        note.takeIf { it.isNotBlank() && it.length <= DebriefSectionRules.NOTE_MAX_LENGTH } ?: debrief?.note

    ModalBottomSheet(
        onDismissRequest = { close(saved) },
        sheetState = sheetState,
        modifier = Modifier.testTag("quickDebriefSheet"),
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(
                if (isPast) "Debrief" else "Not flying?",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
            )
            if (!isPast) {
                Text(
                    "Not flying this one? Mark it now: no debrief reminder after the planned time.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                DebriefSectionRules.offered(isPast).forEach { d ->
                    FilterChip(
                        selected = decision == d,
                        onClick = { if (decision != d) send(d, emptyList(), noteToSend()) },
                        enabled = !busy,
                        label = { Text(d.label) },
                        modifier = Modifier.testTag(d.tag),
                    )
                }
            }
            when {
                decision == DebriefSectionRules.Decision.CANCELLED -> {
                    DebriefReasonChips(debrief, busy) { tag ->
                        val current = debrief?.takeIf { it.decision == "cancelled" }?.reasons.orEmpty()
                        send(DebriefSectionRules.Decision.CANCELLED, DebriefSectionRules.toggledReasons(current, tag), noteToSend())
                    }
                    DebriefNote(note, { note = it }, busy) { send(DebriefSectionRules.Decision.CANCELLED, debrief?.reasons.orEmpty(), it) }
                }
                decision == DebriefSectionRules.Decision.MONITORING -> {
                    DebriefMonitoringNote()
                    DebriefNote(note, { note = it }, busy) { send(DebriefSectionRules.Decision.MONITORING, emptyList(), it) }
                }
                decision == DebriefSectionRules.Decision.FLOWN && isPast -> {
                    DebriefNote(note, { note = it }, busy) { send(DebriefSectionRules.Decision.FLOWN, emptyList(), it) }
                }
            }
            error?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = BriefingPalette.Red) }
            Row(modifier = Modifier.fillMaxWidth()) {
                if (isPast) {
                    TextButton(onClick = onOpenBriefing, modifier = Modifier.testTag("quickDebriefOpenBriefing")) {
                        val open = flight.questionsOpen
                        Text(
                            when {
                                decision != DebriefSectionRules.Decision.FLOWN || open == 0 -> "Open debrief"
                                open == 1 -> "1 question to answer in the briefing"
                                else -> "$open questions to answer in the briefing"
                            },
                        )
                    }
                }
                Spacer(Modifier.weight(1f))
                TextButton(
                    onClick = {
                        // A note typed but not saved goes in first; a failed save keeps the sheet open.
                        val stored = debrief
                        if (decision != null && DebriefSectionRules.hasUnsavedNote(note, stored)) {
                            val reasons = if (decision == DebriefSectionRules.Decision.CANCELLED) stored?.reasons.orEmpty() else emptyList()
                            send(decision, reasons, note.trim().ifEmpty { null }) { close(true) }
                        } else {
                            close(saved)
                        }
                    },
                    enabled = !busy,
                    modifier = Modifier.testTag("quickDebriefDone"),
                ) { Text("Done") }
            }
        }
    }
}
