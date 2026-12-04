package aero.flyfun.weather.ui.crosssection.explore

import android.os.SystemClock
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.PointerEvent
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import kotlin.math.max

/** Phase of a pan or two-finger gesture. */
enum class TwoFingerPhase { BEGAN, CHANGED, ENDED }

/** Hold still this long (ms) before moving to scrub the cursor instead of panning. */
const val EXPLORE_HOLD_MS = 350L

/**
 * The Explore chart's gestures (#963), in one handler so they never fight. Touch model as in
 * Maps / Photos (owner's pick after the iPhone test, 2026-12-04):
 * - a tap places the cursor ([onScrub], then [onScrubEnd] on release);
 * - a drag pans the window ([onPan]) when [panEnabled] says there is somewhere to pan (zoomed);
 *   at full extent it scrubs the cursor instead;
 * - touch, hold [EXPLORE_HOLD_MS] still ([onHold], for a haptic), then drag scrubs the cursor
 *   at any zoom;
 * - a double tap toggles 2× / full ([onDoubleTap]);
 * - two fingers pinch and pan together ([onTwoFinger]: the centroid when the fingers landed,
 *   the centroid now, and the spread since they landed).
 *
 * [panEnabled] and the callbacks must read live state when they fire, so the caller can key
 * this on things that never change mid-gesture: keying it on the window would restart (and
 * drop) a pan on every frame of it. Without [onScrub] (the Skew-T pane) one finger only
 * double-taps.
 *
 * Read on the Initial pass and consumed, so a child (the Skew-T's own tap / drag handlers)
 * never sees a two-finger gesture as a drag.
 */
fun Modifier.exploreGestures(
    key: Any?,
    panEnabled: () -> Boolean = { false },
    onPan: ((TwoFingerPhase, Offset, Offset) -> Unit)? = null,
    onScrub: ((Offset) -> Unit)? = null,
    onScrubEnd: ((Offset) -> Unit)? = null,
    onHold: (() -> Unit)? = null,
    onDoubleTap: (Offset) -> Unit,
    onTwoFinger: (TwoFingerPhase, Offset, Offset, Double) -> Unit,
): Modifier = pointerInput(key) {
    val slop = viewConfiguration.touchSlop
    val doubleTapTimeout = viewConfiguration.doubleTapTimeoutMillis
    var lastTapUpMs = 0L
    var lastTapPos = Offset.Zero

    awaitEachGesture {
        val down = awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial)
        val oneFinger = onScrub != null
        if (oneFinger) down.consume()

        // One finger: PENDING until it moves (PAN / SCRUB), holds (SCRUB) or lifts (tap).
        var one = OneFinger.PENDING
        // 0 = no second finger yet, 1 = two fingers, 2 = finishing after two fingers.
        var two = 0
        var lastPos = down.position
        var startCentroid = Offset.Zero
        var startSpread = 1f
        var lastCentroid = Offset.Zero
        var lastScale = 1.0

        fun endOneFinger() {
            when (one) {
                OneFinger.PAN -> onPan?.invoke(TwoFingerPhase.ENDED, down.position, lastPos)
                OneFinger.SCRUB -> onScrubEnd?.invoke(lastPos)
                else -> Unit
            }
            one = OneFinger.CANCELLED
        }

        while (true) {
            val event: PointerEvent? = if (oneFinger && one == OneFinger.PENDING && two == 0) {
                // Waiting to see if this is a hold: time out at the hold delay.
                val left = EXPLORE_HOLD_MS - (SystemClock.uptimeMillis() - down.uptimeMillis)
                if (left > 0) withTimeoutOrNull(left) { awaitPointerEvent(PointerEventPass.Initial) } else null
            } else {
                awaitPointerEvent(PointerEventPass.Initial)
            }
            if (event == null) {
                // Held still: scrub from here.
                one = OneFinger.SCRUB
                onHold?.invoke()
                onScrub?.invoke(lastPos)
                continue
            }
            val pressed = event.changes.filter { it.pressed }

            if (pressed.size >= 2 && two != 2) {
                val a = pressed[0].position
                val b = pressed[1].position
                val centroid = (a + b) / 2f
                val spread = (a - b).getDistance()
                if (two == 0) {
                    // Two fingers take over from a one-finger pan / scrub in progress.
                    endOneFinger()
                    two = 1
                    startCentroid = centroid
                    startSpread = max(spread, 1f)
                    lastCentroid = centroid
                    lastScale = 1.0
                    onTwoFinger(TwoFingerPhase.BEGAN, startCentroid, centroid, 1.0)
                } else {
                    lastCentroid = centroid
                    lastScale = (spread / startSpread).toDouble()
                    onTwoFinger(TwoFingerPhase.CHANGED, startCentroid, centroid, lastScale)
                }
                event.changes.forEach { it.consume() }
                continue
            }
            if (two == 1) {
                // A finger lifted: the gesture ends; ignore the rest until all fingers are up.
                onTwoFinger(TwoFingerPhase.ENDED, startCentroid, lastCentroid, lastScale)
                two = 2
            }
            if (two == 2) {
                event.changes.forEach { it.consume() }
                if (pressed.isEmpty()) break
                continue
            }

            val change = event.changes.firstOrNull { it.id == down.id } ?: break
            if (!change.pressed) {
                if (one == OneFinger.PENDING) {
                    val isDouble = change.uptimeMillis - lastTapUpMs < doubleTapTimeout &&
                        (change.position - lastTapPos).getDistance() < slop * 4
                    if (isDouble) {
                        lastTapUpMs = 0L
                        change.consume()
                        onDoubleTap(change.position)
                        break
                    }
                    lastTapUpMs = change.uptimeMillis
                    lastTapPos = change.position
                    // A tap places the cursor.
                    onScrub?.invoke(change.position)
                    onScrubEnd?.invoke(change.position)
                } else {
                    lastPos = change.position
                    endOneFinger()
                }
                if (oneFinger) change.consume()
                break
            }
            if (!oneFinger) {
                // Skew-T pane: a moved finger is not a tap (no double tap from it).
                if ((change.position - down.position).getDistance() > slop) one = OneFinger.CANCELLED
                continue
            }
            lastPos = change.position
            change.consume()
            if (one == OneFinger.PENDING && (change.position - down.position).getDistance() > slop) {
                one = if (onPan != null && panEnabled()) {
                    onPan(TwoFingerPhase.BEGAN, down.position, down.position)
                    OneFinger.PAN
                } else {
                    OneFinger.SCRUB
                }
            }
            when (one) {
                OneFinger.PAN -> onPan?.invoke(TwoFingerPhase.CHANGED, down.position, lastPos)
                OneFinger.SCRUB -> onScrub(lastPos)
                else -> Unit
            }
        }
    }
}

private enum class OneFinger { PENDING, PAN, SCRUB, CANCELLED }
