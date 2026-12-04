package aero.flyfun.weather.ui.crosssection.explore

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import aero.flyfun.rzskewt.SKEW_SHIFT_DEG
import aero.flyfun.rzskewt.Thermodynamics
import aero.flyfun.weather.model.SoundingProfileResponse
import aero.flyfun.weather.model.viz.ExploreMath
import aero.flyfun.weather.model.viz.SkewTWindow
import aero.flyfun.weather.ui.skewt.SkewTCanvas
import aero.flyfun.weather.ui.skewt.SkewTOverlayBand
import aero.flyfun.weather.ui.skewt.SkewTVariableCatalog
import java.util.Locale
import kotlin.math.abs
import kotlin.math.roundToInt

/**
 * The Skew-T in Explore (#963 phase 3/4): pinch zooms 1–4× around the cursor level, a double
 * tap toggles 2× / full. Zoom narrows the pressure window and the temperature window with it
 * ([SkewTWindow]), keeping 45° isotherms. The cursor level is shared with the cross-section;
 * below the diagram, every variable at that level (T, Td, wind and the 14 side-panel ones).
 */
@Composable
fun SkewTExplorePane(
    profile: SoundingProfileResponse?,
    cursorAltitudeFt: Double?,
    onCursorAltitudeChanged: (Double?) -> Unit,
    modifier: Modifier = Modifier,
) {
    if (profile == null || profile.levels.isEmpty()) {
        Box(modifier, contentAlignment = Alignment.Center) {
            Text("No sounding at this point.", style = MaterialTheme.typography.bodySmall)
        }
        return
    }
    var zoom by rememberSaveable { mutableStateOf(1.0) }
    var gestureStartZoom by remember { mutableStateOf(1.0) }

    val levels = remember(profile) { profile.levels.sortedByDescending { it.pressureHpa } }
    val cursorHpa = cursorAltitudeFt?.let { Thermodynamics.altitudeToPressureHpa(it) } ?: 700.0
    val level = levels.minByOrNull { abs(it.pressureHpa - cursorHpa) }
    val window = if (zoom > 1.0001) {
        SkewTWindow.make(zoom, cursorHpa, level?.temperatureC ?: 0.0, SKEW_SHIFT_DEG)
    } else {
        null
    }

    Column(modifier) {
        Box(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .testTag("exploreSkewT")
                .semantics {
                    stateDescription = if (window == null) "full diagram"
                    else String.format(Locale.US, "zoomed %.1fx", zoom)
                }
                .exploreGestures(
                    key = profile.pointIndex,
                    onDoubleTap = { zoom = if (zoom > 1.0001) 1.0 else 2.0 },
                    onTwoFinger = { phase, _, _, scale ->
                        when (phase) {
                            TwoFingerPhase.BEGAN -> gestureStartZoom = zoom
                            TwoFingerPhase.CHANGED, TwoFingerPhase.ENDED ->
                                zoom = (gestureStartZoom * scale).coerceIn(1.0, SkewTWindow.MAX_ZOOM)
                        }
                    },
                ),
        ) {
            SkewTCanvas(
                profile = profile,
                enabledOverlays = SkewTOverlayBand.defaultEnabledIds(),
                cruiseAltitudeFt = profile.cruiseAltitudeFt,
                externalHoverAltitudeFt = cursorAltitudeFt,
                onHoverAltitudeChanged = { it?.let(onCursorAltitudeChanged) },
                sidePanelVisible = false,
                zoomWindow = window,
                fillHeight = true,
                modifier = Modifier.fillMaxSize(),
            )
        }
        HorizontalDivider()
        if (level != null) {
            val rows = remember(level, profile) {
                buildList {
                    val alt = level.altitudeFt ?: Thermodynamics.pressureToAltitudeFt(level.pressureHpa)
                    add("Level" to "${level.pressureHpa.roundToInt()} hPa · ${ExploreMath.flightLevelText(alt)}")
                    add("T / Td" to buildString {
                        append(String.format(Locale.US, "%.1f°C", level.temperatureC))
                        level.dewpointC?.let { append(String.format(Locale.US, " / %.1f°C", it)) }
                    })
                    val ws = level.windSpeedKt
                    val wd = level.windDirectionDeg
                    if (ws != null && wd != null) {
                        add("Wind" to String.format(Locale.US, "%03d° / %d kt", wd.roundToInt() % 360, ws.roundToInt()))
                    }
                    for (v in SkewTVariableCatalog.ALL_VARIABLES) {
                        val value = SkewTVariableCatalog.extractLevelValue(v.id, level, levels, profile.trackDeg)
                            ?: continue
                        if (!value.isFinite()) continue
                        add(v.label to String.format(Locale.US, "%.1f %s", value, v.unit).trim())
                    }
                }
            }
            LazyColumn(Modifier.weight(0.6f).fillMaxWidth().testTag("exploreSkewTInspector")) {
                items(rows) { (label, value) ->
                    Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 3.dp)) {
                        Text(
                            label,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.weight(1f),
                        )
                        Text(value, style = MaterialTheme.typography.bodySmall, fontFamily = FontFamily.Monospace,
                            fontWeight = FontWeight.Medium)
                    }
                }
            }
        }
    }
}
