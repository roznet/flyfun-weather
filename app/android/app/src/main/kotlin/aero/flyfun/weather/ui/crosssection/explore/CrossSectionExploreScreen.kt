package aero.flyfun.weather.ui.crosssection.explore

import android.content.Context
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowLeft
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.ScreenRotation
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material.icons.filled.Visibility
import androidx.compose.material.icons.filled.VisibilityOff
import androidx.compose.material.icons.filled.ZoomOutMap
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.SmallFloatingActionButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import aero.flyfun.weather.model.InspectorRows
import aero.flyfun.weather.model.SoundingProfileResponse
import aero.flyfun.weather.model.viz.CloudStyle
import aero.flyfun.weather.model.viz.CoordTransform
import aero.flyfun.weather.model.viz.CrossSectionTheme
import aero.flyfun.weather.model.viz.CrossSectionViewport
import aero.flyfun.weather.model.viz.ExploreMath
import aero.flyfun.weather.model.viz.VizRouteData
import aero.flyfun.weather.ui.crosssection.CrossSectionCanvas
import aero.flyfun.weather.ui.crosssection.CrossSectionReadoutBar
import aero.flyfun.weather.ui.crosssection.crossSectionTransform
import java.util.Locale
import kotlin.math.max
import kotlin.math.roundToInt

/** Margins of the Explore chart, the same as the tab's chart (see [CrossSectionCanvas]). */
private val MARGIN_LEFT = 46.dp
private val MARGIN_RIGHT = 38.dp
private val MARGIN_TOP = 20.dp
private val MARGIN_BOTTOM = 30.dp

private const val PREFS = "cross_section_explore"
private const val KEY_ROTATE_HINT = "rotate_hint_shown"

/**
 * Full-screen Explore view for the cross-section and the Skew-T (#963), shown in a
 * full-screen dialog with the system bars hidden. It follows the device orientation and
 * never forces it.
 *
 * - One finger moves the cursor, two fingers pinch and pan, a double tap zooms 2× or back.
 * - Zoom redraws the chart at the new window ([CrossSectionViewport]); while the fingers
 *   move, the last drawing is scaled as a graphics layer and redrawn when they lift.
 * - The inspector lists the server's rows for the column under the cursor
 *   ([InspectorRows]); without them (an older server) the chip readout shows instead.
 *
 * Layouts: phone portrait = chart, control row, inspector; phone landscape = chart edge to
 * edge, a floating controls button and a collapsible side inspector; tablet (≥ 600 dp wide
 * and ≥ 480 dp tall) = controls on top, chart and a persistent inspector panel.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CrossSectionExploreScreen(
    vizData: VizRouteData,
    effectiveLayers: Map<String, Boolean>,
    cloudStyle: CloudStyle,
    theme: CrossSectionTheme,
    selectedModel: String,
    showAdvisoryHighlight: Boolean,
    selectedPointIndex: Int,
    onSelectPointIndex: (Int) -> Unit,
    inspectorRows: InspectorRows?,
    inspectorLoading: Boolean,
    soundingProfile: SoundingProfileResponse?,
    /** The layer bar, shown in the controls sheet (or on top on a tablet). */
    controls: @Composable () -> Unit,
    onClose: () -> Unit,
) {
    Dialog(
        onDismissRequest = onClose,
        properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false),
    ) {
        HideSystemBars()
        Surface(modifier = Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
            ExploreContent(
                vizData, effectiveLayers, cloudStyle, theme, selectedModel, showAdvisoryHighlight,
                selectedPointIndex, onSelectPointIndex, inspectorRows, inspectorLoading, soundingProfile,
                controls, onClose,
            )
        }
    }
}

/** Hide the status and navigation bars while the dialog shows; a swipe shows them briefly. */
@Composable
private fun HideSystemBars() {
    val view = LocalView.current
    val window = (view.parent as? DialogWindowProvider)?.window
    DisposableEffect(window) {
        val controller = window?.let { WindowCompat.getInsetsController(it, view) }
        controller?.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        controller?.hide(WindowInsetsCompat.Type.systemBars())
        onDispose { controller?.show(WindowInsetsCompat.Type.systemBars()) }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ExploreContent(
    vizData: VizRouteData,
    effectiveLayers: Map<String, Boolean>,
    cloudStyle: CloudStyle,
    theme: CrossSectionTheme,
    selectedModel: String,
    showAdvisoryHighlight: Boolean,
    selectedPointIndex: Int,
    onSelectPointIndex: (Int) -> Unit,
    inspectorRows: InspectorRows?,
    inspectorLoading: Boolean,
    soundingProfile: SoundingProfileResponse?,
    controls: @Composable () -> Unit,
    onClose: () -> Unit,
) {
    val density = LocalDensity.current
    val totalNm = max(1.0, vizData.totalDistanceNm)
    val maxFt = max(5000.0, vizData.maxAltitudeFt)
    val distances = remember(vizData.points) { vizData.points.map { it.distanceNm } }

    // The drawn window, updated live as a pan or pinch moves; the window it started from.
    var viewport by remember(totalNm, maxFt) { mutableStateOf(CrossSectionViewport(totalNm, maxFt)) }
    var gestureStart by remember { mutableStateOf<CrossSectionViewport?>(null) }
    val haptic = LocalHapticFeedback.current
    // Landscape "chart only": the floating buttons and side inspector hidden, one faded
    // button left to bring them back.
    var controlsHidden by rememberSaveable { mutableStateOf(false) }
    var cursorNm by remember { mutableStateOf<Double?>(null) }
    var cursorFt by rememberSaveable { mutableStateOf(vizData.cruiseAltitudeFt.takeIf { it > 0 }) }
    var chartSize by remember { mutableStateOf(IntSize.Zero) }
    var showSkewT by rememberSaveable { mutableStateOf(false) }
    var showControls by remember { mutableStateOf(false) }
    var sideInspectorOpen by rememberSaveable { mutableStateOf(true) }

    val marginsPx = with(density) {
        listOf(MARGIN_LEFT.toPx(), MARGIN_RIGHT.toPx(), MARGIN_TOP.toPx(), MARGIN_BOTTOM.toPx())
    }
    fun transformFor(window: CrossSectionViewport): CoordTransform = crossSectionTransform(
        vizData, chartSize.width.toFloat(), chartSize.height.toFloat(), window,
        marginsPx[0], marginsPx[1], marginsPx[2], marginsPx[3],
    )

    val pointIndex = selectedPointIndex.coerceIn(0, (vizData.points.size - 1).coerceAtLeast(0))
    val point = vizData.points.getOrNull(pointIndex)
    val selectPoint = { idx: Int ->
        onSelectPointIndex(idx)
        vizData.points.getOrNull(idx)?.let { viewport = viewport.reveal(it.distanceNm) }
    }

    // The inspector column: the server's rows at the selected point, limited to the window.
    val column = remember(inspectorRows, point, selectedModel, effectiveLayers, viewport) {
        val p = point ?: return@remember emptyList()
        inspectorRows?.column(p.pointIndex, selectedModel, effectiveLayers)
            ?.filter { it.overlaps(viewport.altitudeStartFt, viewport.altitudeEndFt) }
            .orEmpty()
    }
    val header = point?.let { p ->
        buildString {
            append(p.waypointIcao?.takeIf { it.isNotBlank() } ?: "${p.distanceNm.roundToInt()} nm")
            p.flightTimeIso?.let { iso ->
                val t = iso.indexOf('T')
                if (t >= 0 && iso.length >= t + 6) append("  ").append(iso.substring(t + 1, t + 6)).append("Z")
            }
            cursorFt?.let { append("  ·  ").append(ExploreMath.flightLevelText(it)) }
        }
    }.orEmpty()
    val emptyMessage = when {
        inspectorLoading -> "Loading the column…"
        inspectorRows == null -> "The point inspector needs a newer server."
        else -> "Nothing drawn in this column."
    }

    val chart: @Composable (Modifier) -> Unit = { mod ->
        Box(
            modifier = mod
                .clipToBounds()
                .onSizeChanged { chartSize = it }
                .testTag("exploreCanvas")
                .semantics {
                    stateDescription = if (viewport.isFullExtent) "full route"
                    else String.format(Locale.US, "zoomed %.1fx", viewport.zoomFactor)
                }
                .exploreGestures(
                    // Not keyed on the window: the lambdas read it live (see exploreGestures).
                    key = Pair(chartSize, vizData),
                    panEnabled = { !viewport.isFullExtent },
                    onPan = { phase, start, now ->
                        when (phase) {
                            TwoFingerPhase.BEGAN -> gestureStart = viewport
                            TwoFingerPhase.CHANGED -> gestureStart?.let { s ->
                                viewport = s.gesture(transformFor(s), start.x, start.y, now.x, now.y, 1.0)
                            }
                            TwoFingerPhase.ENDED -> gestureStart = null
                        }
                    },
                    onHold = { haptic.performHapticFeedback(HapticFeedbackType.LongPress) },
                    onScrub = { pos ->
                        val t = transformFor(viewport)
                        cursorNm = t.xToDistance(pos.x)
                        cursorFt = t.yToAltitude(pos.y)
                    },
                    onScrubEnd = { pos ->
                        val t = transformFor(viewport)
                        ExploreMath.nearestIndex(distances, t.xToDistance(pos.x))?.let(onSelectPointIndex)
                        cursorNm = null
                    },
                    onDoubleTap = { pos ->
                        val t = transformFor(viewport)
                        viewport = viewport.toggleZoom(t.xToDistance(pos.x), t.yToAltitude(pos.y))
                    },
                    onTwoFinger = { phase, start, now, scale ->
                        when (phase) {
                            TwoFingerPhase.BEGAN -> {
                                gestureStart = viewport
                                cursorNm = null
                            }
                            TwoFingerPhase.CHANGED -> gestureStart?.let { s ->
                                viewport = s.gesture(transformFor(s), start.x, start.y, now.x, now.y, scale)
                            }
                            TwoFingerPhase.ENDED -> gestureStart = null
                        }
                    },
                ),
        ) {
            CrossSectionCanvas(
                vizData = vizData,
                effectiveLayers = effectiveLayers,
                cloudStyle = cloudStyle,
                theme = theme,
                selectedModel = selectedModel,
                scrubDistanceNm = cursorNm,
                selectedPointIndex = pointIndex,
                hoverAltitudeFt = cursorFt,
                onScrubDistanceChanged = {},
                onSelectPointIndex = {},
                showAdvisoryHighlight = showAdvisoryHighlight,
                window = viewport,
                chartHeight = null,
                handleGestures = false,
                modifier = Modifier.fillMaxSize(),
            )
        }
    }

    val skewT: @Composable (Modifier) -> Unit = { mod ->
        SkewTExplorePane(
            profile = soundingProfile,
            cursorAltitudeFt = cursorFt,
            onCursorAltitudeChanged = { cursorFt = it },
            modifier = mod,
        )
    }

    val inspector: @Composable (Modifier) -> Unit = { mod ->
        if (inspectorRows == null && !inspectorLoading) {
            // Older server: the tab's chip readout at the cursor.
            Column(mod.verticalScroll(rememberScrollState()).padding(8.dp)) {
                CrossSectionReadoutBar(
                    vizData = vizData,
                    selectedPointIndex = pointIndex,
                    scrubDistanceNm = cursorNm,
                    hoverAltitudeFt = cursorFt,
                    effectiveLayers = effectiveLayers,
                )
            }
        } else {
            InspectorList(header, column, cursorFt, theme, emptyMessage, mod)
        }
    }

    val controlRow: @Composable (Boolean) -> Unit = { showControlsButton ->
        ExploreControlRow(
            canStepBack = pointIndex > 0,
            canStepForward = pointIndex < vizData.points.size - 1,
            onStep = { dir ->
                ExploreMath.step(distances, point?.distanceNm ?: 0.0, dir)?.let(selectPoint)
            },
            zoomed = !viewport.isFullExtent,
            onResetZoom = { viewport = viewport.full() },
            showSkewT = showSkewT,
            onToggleSkewT = { showSkewT = !showSkewT },
            onControls = if (showControlsButton) ({ showControls = true }) else null,
            onClose = onClose,
        )
    }

    BoxWithConstraints(Modifier.fillMaxSize()) {
        val isTablet = maxWidth >= 600.dp && maxHeight >= 480.dp
        val isLandscape = maxWidth > maxHeight
        when {
            isTablet -> Column(Modifier.fillMaxSize()) {
                controlRow(false)
                Box(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surfaceContainerLow)) { controls() }
                Row(Modifier.weight(1f)) {
                    chart(Modifier.weight(1f).fillMaxHeight())
                    if (showSkewT) skewT(Modifier.weight(0.8f).fillMaxHeight())
                    inspector(Modifier.width(320.dp).fillMaxHeight())
                }
            }
            isLandscape -> Box(Modifier.fillMaxSize()) {
                Row(Modifier.fillMaxSize()) {
                    if (showSkewT) skewT(Modifier.weight(1f).fillMaxHeight())
                    else chart(Modifier.weight(1f).fillMaxHeight())
                    if (sideInspectorOpen && !controlsHidden) inspector(Modifier.width(280.dp).fillMaxHeight())
                }
                if (controlsHidden) {
                    // The one way back: everything else is reached from the buttons it hid.
                    SmallFloatingActionButton(
                        onClick = { controlsHidden = false },
                        modifier = Modifier.align(Alignment.TopStart).padding(8.dp).alpha(0.6f)
                            .testTag("exploreShowChrome"),
                    ) {
                        Icon(Icons.Default.Visibility, contentDescription = "Show controls")
                    }
                } else Column(
                    modifier = Modifier.align(Alignment.TopStart).padding(8.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    SmallFloatingActionButton(onClick = onClose, modifier = Modifier.testTag("exploreClose")) {
                        Icon(Icons.Default.Close, contentDescription = "Close")
                    }
                    SmallFloatingActionButton(
                        onClick = { showControls = true },
                        modifier = Modifier.testTag("exploreControlsButton"),
                    ) {
                        Icon(Icons.Default.Tune, contentDescription = "Layers and controls")
                    }
                    SmallFloatingActionButton(
                        onClick = { sideInspectorOpen = !sideInspectorOpen },
                        modifier = Modifier.testTag("exploreToggleInspector"),
                    ) {
                        Icon(
                            if (sideInspectorOpen) Icons.AutoMirrored.Filled.KeyboardArrowRight
                            else Icons.AutoMirrored.Filled.KeyboardArrowLeft,
                            contentDescription = if (sideInspectorOpen) "Hide inspector" else "Show inspector",
                        )
                    }
                    SmallFloatingActionButton(
                        onClick = { controlsHidden = true },
                        modifier = Modifier.testTag("exploreHideChrome"),
                    ) {
                        Icon(Icons.Default.VisibilityOff, contentDescription = "Hide controls")
                    }
                }
            }
            else -> Column(Modifier.fillMaxSize()) {
                RotateHint()
                if (showSkewT) skewT(Modifier.weight(0.55f).fillMaxWidth())
                else chart(Modifier.weight(0.55f).fillMaxWidth())
                controlRow(true)
                inspector(Modifier.weight(0.45f).fillMaxWidth())
            }
        }
    }

    if (showControls) {
        ModalBottomSheet(onDismissRequest = { showControls = false }) {
            Column(Modifier.padding(horizontal = 10.dp).padding(bottom = 24.dp).testTag("exploreOptions")) {
                controlRow(false)
                controls()
            }
        }
    }
}

@Composable
private fun ExploreControlRow(
    canStepBack: Boolean,
    canStepForward: Boolean,
    onStep: (Int) -> Unit,
    zoomed: Boolean,
    onResetZoom: () -> Unit,
    showSkewT: Boolean,
    onToggleSkewT: () -> Unit,
    onControls: (() -> Unit)?,
    onClose: () -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        IconButton(onClick = onClose, modifier = Modifier.testTag("exploreClose")) {
            Icon(Icons.Default.Close, contentDescription = "Close")
        }
        IconButton(onClick = { onStep(-1) }, enabled = canStepBack, modifier = Modifier.testTag("explorePrevPoint")) {
            Icon(Icons.AutoMirrored.Filled.KeyboardArrowLeft, contentDescription = "Previous point")
        }
        IconButton(onClick = { onStep(1) }, enabled = canStepForward, modifier = Modifier.testTag("exploreNextPoint")) {
            Icon(Icons.AutoMirrored.Filled.KeyboardArrowRight, contentDescription = "Next point")
        }
        FilterChip(
            selected = showSkewT,
            onClick = onToggleSkewT,
            label = { Text("Skew-T") },
            modifier = Modifier.testTag("exploreSkewTToggle"),
        )
        if (zoomed) {
            TextButton(onClick = onResetZoom, modifier = Modifier.testTag("exploreOverview")) {
                Icon(Icons.Default.ZoomOutMap, contentDescription = null)
                Text("Full route", modifier = Modifier.padding(start = 4.dp))
            }
        }
        Box(Modifier.weight(1f))
        if (onControls != null) {
            IconButton(onClick = onControls, modifier = Modifier.testTag("exploreControlsButton")) {
                Icon(Icons.Default.Tune, contentDescription = "Layers and controls")
            }
        }
    }
}

/** One-time hint in portrait on a phone: turning sideways gives a wider chart. Never forced. */
@Composable
private fun RotateHint() {
    val context = LocalContext.current
    val prefs = remember(context) { context.getSharedPreferences(PREFS, Context.MODE_PRIVATE) }
    var visible by remember { mutableStateOf(!prefs.getBoolean(KEY_ROTATE_HINT, false)) }
    LaunchedEffect(Unit) { prefs.edit().putBoolean(KEY_ROTATE_HINT, true).apply() }
    if (!visible) return
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(8.dp)
            .background(MaterialTheme.colorScheme.secondaryContainer, RoundedCornerShape(8.dp))
            .clickable { visible = false }
            .padding(horizontal = 12.dp, vertical = 8.dp)
            .testTag("exploreRotateHint"),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Icon(Icons.Default.ScreenRotation, contentDescription = null)
        Text(
            "Turn your phone sideways for a wider chart.",
            style = MaterialTheme.typography.bodySmall,
            fontWeight = FontWeight.Medium,
            modifier = Modifier.weight(1f),
        )
        Icon(Icons.Default.Close, contentDescription = "Dismiss")
    }
}
