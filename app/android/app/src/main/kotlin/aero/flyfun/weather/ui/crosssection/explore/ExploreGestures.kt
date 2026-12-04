package aero.flyfun.weather.ui.crosssection.explore

import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import kotlin.math.max

/** Phase of a two-finger gesture. */
enum class TwoFingerPhase { BEGAN, CHANGED, ENDED }

/**
 * The Explore chart's gestures (#963), in one handler so they never fight:
 * - one finger moves the cursor ([onCursor]) and picks the nearest point on release
 *   ([onCursorEnd]);
 * - a double tap toggles 2× / full ([onDoubleTap]);
 * - two fingers pinch and pan together ([onTwoFinger]: the centroid when the fingers
 *   landed, the centroid now, and the spread since they landed). Moving the fingers without
 *   spreading them pans.
 *
 * Read on the Initial pass and consumed, so a child (the Skew-T's own tap / drag handlers)
 * never sees a two-finger gesture as a drag.
 */
fun Modifier.exploreGestures(
    key: Any?,
    onCursor: ((Offset) -> Unit)? = null,
    onCursorEnd: ((Offset) -> Unit)? = null,
    onDoubleTap: (Offset) -> Unit,
    onTwoFinger: (TwoFingerPhase, Offset, Offset, Double) -> Unit,
): Modifier = pointerInput(key) {
    val slop = viewConfiguration.touchSlop
    val doubleTapTimeout = viewConfiguration.doubleTapTimeoutMillis
    var lastTapUpMs = 0L
    var lastTapPos = Offset.Zero

    awaitEachGesture {
        val down = awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial)
        val oneFinger = onCursor != null
        if (oneFinger) {
            down.consume()
            onCursor?.invoke(down.position)
        }
        // 0 = one finger, 1 = two fingers, 2 = finishing after two fingers.
        var mode = 0
        var moved = false
        var lastPos = down.position
        var startCentroid = Offset.Zero
        var startSpread = 1f
        var lastCentroid = Offset.Zero
        var lastScale = 1.0

        while (true) {
            val event = awaitPointerEvent(PointerEventPass.Initial)
            val pressed = event.changes.filter { it.pressed }

            if (pressed.size >= 2 && mode != 2) {
                val a = pressed[0].position
                val b = pressed[1].position
                val centroid = (a + b) / 2f
                val spread = (a - b).getDistance()
                if (mode == 0) {
                    mode = 1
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
            if (mode == 1) {
                // A finger lifted: the gesture ends; ignore the rest until all fingers are up.
                onTwoFinger(TwoFingerPhase.ENDED, startCentroid, lastCentroid, lastScale)
                mode = 2
            }
            if (mode == 2) {
                event.changes.forEach { it.consume() }
                if (pressed.isEmpty()) break
                continue
            }

            val change = event.changes.firstOrNull { it.id == down.id } ?: break
            if (!change.pressed) {
                if (!moved) {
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
                }
                if (oneFinger) {
                    change.consume()
                    onCursorEnd?.invoke(lastPos)
                }
                break
            }
            if ((change.position - down.position).getDistance() > slop) moved = true
            if (oneFinger) {
                lastPos = change.position
                change.consume()
                onCursor?.invoke(lastPos)
            }
        }
    }
}
