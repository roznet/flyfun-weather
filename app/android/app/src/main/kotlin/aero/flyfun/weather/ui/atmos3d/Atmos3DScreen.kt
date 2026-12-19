package aero.flyfun.weather.ui.atmos3d

import aero.flyfun.weather.data.MapsApi
import aero.flyfun.weather.model.atmos3d.A3DLayer
import aero.flyfun.weather.model.atmos3d.A3DLegend
import aero.flyfun.weather.model.atmos3d.A3DPreset
import aero.flyfun.weather.model.atmos3d.A3DRoute3D
import aero.flyfun.weather.model.atmos3d.A3DSeasonal
import aero.flyfun.weather.model.atmos3d.A3DSeasonalPath
import aero.flyfun.weather.model.atmos3d.A3DSettings
import aero.flyfun.weather.model.atmos3d.A3DWind
import aero.flyfun.weather.model.atmos3d.presetsFor
import aero.flyfun.weather.viewmodel.Atmos3DOpen
import aero.flyfun.weather.viewmodel.Atmos3DViewModel
import android.content.Context
import android.graphics.Paint
import android.graphics.Typeface
import android.opengl.GLSurfaceView
import android.provider.Settings
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowLeft
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.ArrowDropDown
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.Layers
import androidx.compose.material.icons.filled.Remove
import androidx.compose.material.icons.filled.Videocam
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.viewmodel.compose.viewModel
import kotlin.math.hypot

/** The 3D Synoptic view (#1088) as a full-screen dialog over the forecast map. */
@Composable
fun Atmos3DDialog(api: MapsApi, open: Atmos3DOpen, onDismiss: () -> Unit) {
    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false),
    ) {
        Atmos3DScreen(api, open, onDismiss)
    }
}

/**
 * One forecast step of the server's 3D snapshot over Europe, drawn as the web's 3D Synoptic tab
 * draws it: ground with relief and the pressure dip, isobars and H/L, fronts with bands and
 * symbols, cloud by okta band, convective columns with lightning, freezing levels, precipitation,
 * airports and wind ribbons. Drag rotates, two fingers move and pinch, double tap zooms in.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun Atmos3DScreen(api: MapsApi, open: Atmos3DOpen, onClose: () -> Unit) {
    val vm: Atmos3DViewModel = viewModel(key = "atmos3d-$open") { Atmos3DViewModel(api) }
    LaunchedEffect(open) { vm.open(open) }
    val state by vm.state.collectAsState()
    val context = LocalContext.current
    val density = LocalDensity.current.density
    val reducedMotion = remember {
        Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f
    }
    val camera = remember { A3DCamera().also { it.density = density } }
    val tick = remember { mutableIntStateOf(0) }
    var fps by remember { mutableIntStateOf(0) }
    val viewRef = remember { arrayOfNulls<GLSurfaceView>(1) }
    val renderer = remember {
        A3DGlRenderer(camera, requestRender = { viewRef[0]?.requestRender() }) { f ->
            // GL thread: snapshot state writes are thread-safe; the overlay redraws on the next frame.
            tick.intValue++
            if (fps != f) fps = f
        }.also { it.reducedMotion = reducedMotion }
    }
    val wind = remember { A3DWind(A3DWind.particles(reducedMotion)) }
    // The seasonal visitor (#1111): only on steps valid on 24 / 25 Dec; the user's switch is kept.
    val seasonal = remember { A3DSeasonal(reducedMotion).also { renderer.seasonal = it } }
    val prefs = remember { context.getSharedPreferences(SEASONAL_PREFS, Context.MODE_PRIVATE) }
    var seasonalOn by remember { mutableStateOf(prefs.getBoolean(SEASONAL_KEY, true)) }
    val seasonalDay = state.scene != null && A3DSeasonalPath.isDay(state.stepData?.header?.valid)

    // Scene (with the seasonal visitor's step) and wind into the renderer.
    LaunchedEffect(state.scene) {
        val sc = state.scene
        val data = state.stepData
        viewRef[0]?.queueEvent { seasonal.set(if (sc != null) data else null, sc?.heightAt ?: { _, _, _ -> 0.0 }) }
        if (sc == null) renderer.clearScene() else renderer.setScene(sc)
    }
    LaunchedEffect(state.scene, state.settings.wind) {
        val sc = state.scene
        val data = state.stepData
        val level = state.settings.wind
        viewRef[0]?.queueEvent {
            if (sc != null && data != null && level > 0) wind.set(data, level, sc.heightAt)
            renderer.wind = if (level > 0) wind else null
        }
        viewRef[0]?.requestRender()
    }
    LaunchedEffect(state.settings, seasonalDay, seasonalOn) {
        val next = visibleLayers(state.settings) + (if (seasonalDay && seasonalOn) setOf(A3DSeasonal.LAYER) else emptySet())
        // Shown again after being hidden: no trail streak from where it flew meanwhile.
        if (A3DSeasonal.LAYER in next && A3DSeasonal.LAYER !in renderer.visible) viewRef[0]?.queueEvent { seasonal.resetTrail() }
        renderer.visible = next
        viewRef[0]?.requestRender()
    }

    var showLayers by remember { mutableStateOf(false) }
    var showLegend by remember { mutableStateOf(false) }
    var presetsOpen by remember { mutableStateOf(false) }
    var tip by remember { mutableStateOf<String?>(null) }

    // The route cameras (#1089) frame the route for the canvas aspect.
    val presets = {
        val aspect = if (camera.viewHeightPx > 1) camera.aspect else vm.aspect
        presetsFor(state.stepData, camera.orbit, state.scene?.routeFrame, aspect)
    }
    // The camera flies to "Route: side" once, when the first step with the route is drawn.
    LaunchedEffect(state.routeFlyRequest) {
        if (state.routeFlyRequest == 0) return@LaunchedEffect
        presets()[A3DPreset.ROUTE_SIDE]?.let {
            camera.fly(it)
            viewRef[0]?.requestRender()
        }
    }

    Box(
        Modifier.fillMaxSize().background(Color(0xFF10191E))
            .onSizeChanged { if (it.width > 0 && it.height > 0) vm.aspect = it.width.toDouble() / it.height },
    ) {
        AndroidView(
            modifier = Modifier.fillMaxSize().testTag("atmos3dCanvas"),
            factory = { ctx ->
                GLSurfaceView(ctx).apply {
                    setEGLContextClientVersion(3)
                    setEGLConfigChooser(8, 8, 8, 8, 24, 0)
                    preserveEGLContextOnPause = true
                    setRenderer(renderer)
                    renderMode = GLSurfaceView.RENDERMODE_WHEN_DIRTY
                    viewRef[0] = this
                }
            },
        )
        DisposableEffect(Unit) { onDispose { viewRef[0] = null } }

        // Labels (H/L, CB tops): 2D overlay at projected points, as the web's sprites draw on top.
        val labelPaint = remember {
            Paint(Paint.ANTI_ALIAS_FLAG).apply { typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD); textAlign = Paint.Align.CENTER }
        }
        val boxPaint = remember { Paint().apply { color = android.graphics.Color.argb(140, 16, 25, 30) } }
        Canvas(Modifier.fillMaxSize()) {
            tick.intValue // redraw with every GL frame
            val sc = state.scene ?: return@Canvas
            val vis = renderer.visible
            val vp = camera.viewProjection()
            for (l in sc.labels) {
                if (l.layer !in vis) continue
                val p = camera.project(vp, l.x, l.y, l.z) ?: continue
                labelPaint.textSize = l.size * 0.8f * density
                labelPaint.color = android.graphics.Color.rgb((l.colour shr 16) and 255, (l.colour shr 8) and 255, l.colour and 255)
                val w = labelPaint.measureText(l.text) + 8 * density
                val h = labelPaint.textSize * 1.3f
                drawContext.canvas.nativeCanvas.apply {
                    drawRect(p[0] - w / 2, p[1] - h / 2, p[0] + w / 2, p[1] + h / 2, boxPaint)
                    drawText(l.text, p[0], p[1] + labelPaint.textSize * 0.35f, labelPaint)
                }
            }
        }

        // Gestures: one finger rotates, two fingers pan and pinch, tap picks an airport, double tap zooms in.
        var lastTap by remember { mutableStateOf(0L to Offset.Zero) }
        Box(
            Modifier.fillMaxSize().pointerInput(Unit) {
                awaitEachGesture {
                    val down = awaitFirstDown(requireUnconsumed = false)
                    camera.cancelFlight()
                    var moved = false
                    var multi = false
                    var prevCentroid: Offset? = null
                    var prevDist = 0f
                    do {
                        val ev = awaitPointerEvent()
                        val pressed = ev.changes.filter { it.pressed }
                        if (pressed.size >= 2) {
                            multi = true
                            val a = pressed[0].position
                            val b = pressed[1].position
                            val c = (a + b) / 2f
                            val d = hypot(a.x - b.x, a.y - b.y)
                            if (prevCentroid != null && prevDist > 0f) {
                                camera.pan(c.x - prevCentroid.x, c.y - prevCentroid.y)
                                if (d > 0f) camera.zoom((prevDist / d).toDouble())
                            }
                            prevCentroid = c
                            prevDist = d
                            moved = true
                        } else if (pressed.size == 1) {
                            prevCentroid = null
                            prevDist = 0f
                            val ch = pressed[0]
                            val delta = ch.position - ch.previousPosition
                            if (!moved && (ch.position - down.position).getDistance() > viewConfiguration.touchSlop) moved = true
                            if (moved && !multi) camera.rotate(delta.x, delta.y)
                        }
                        ev.changes.forEach { it.consume() }
                        viewRef[0]?.requestRender()
                    } while (ev.changes.any { it.pressed })
                    if (!moved && !multi) {
                        val now = System.currentTimeMillis()
                        val (t, at) = lastTap
                        if (now - t < 350 && (at - down.position).getDistance() < 30 * density) {
                            lastTap = 0L to Offset.Zero
                            tip = null
                            camera.flyToPoint(down.position.x, down.position.y)
                        } else {
                            lastTap = now to down.position
                            tip = pickAirport(state, camera, down.position, 24 * density)
                        }
                        viewRef[0]?.requestRender()
                    }
                }
            },
        )

        // Top bar.
        Row(
            Modifier.fillMaxWidth().statusBarsPadding().padding(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            RoundButton(onClose, "Close 3D view") { Icon(Icons.Default.Close, null) }
            Column(Modifier.weight(1f).padding(horizontal = 8.dp)) {
                Text("3D Synoptic", color = Color.White, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                Row(verticalAlignment = Alignment.CenterVertically) {
                    ModelMenu(state.model, state.drawnModel, enabled = state.validMs != null) {
                        tip = null
                        vm.selectModel(it)
                    }
                    // The drawn step's valid time, or the kept one while the model has no step there.
                    val valid = state.stepData?.header?.valid?.let { A3DLegend.fmtUtc(it) }
                        ?: state.validMs?.let { A3DLegend.fmtUtc(java.time.Instant.ofEpochMilli(it).toString()) }
                    if (valid != null) {
                        Text(" · valid $valid", color = Color(0xFFC9D3D8), style = MaterialTheme.typography.labelSmall)
                    }
                }
            }
            Box {
                RoundButton({ presetsOpen = true }, "Camera presets") { Icon(Icons.Default.Videocam, null) }
                DropdownMenu(expanded = presetsOpen, onDismissRequest = { presetsOpen = false }) {
                    val available = presets()
                    for (p in A3DPreset.entries) {
                        val o = available[p] ?: continue
                        DropdownMenuItem(text = { Text(p.label) }, onClick = {
                            presetsOpen = false
                            camera.fly(o)
                            viewRef[0]?.requestRender()
                        })
                    }
                }
            }
            Spacer(Modifier.width(6.dp))
            RoundButton({ showLayers = true }, "Layers") { Icon(Icons.Default.Layers, null) }
            Spacer(Modifier.width(6.dp))
            RoundButton({ showLegend = true }, "What each mark is") { Icon(Icons.Default.Info, null) }
        }

        // Notes that change the meaning (another hour's airports, fronts or wide frame missing).
        val notes = state.stepData?.header?.let { A3DLegend.notes(it, state.airportSlot) }.orEmpty()
        if (notes.isNotEmpty()) {
            Surface(
                color = Color(0xCC10191E), shape = RoundedCornerShape(8.dp),
                modifier = Modifier.align(Alignment.TopCenter).statusBarsPadding().padding(top = 64.dp, start = 16.dp, end = 16.dp),
            ) {
                Text(notes.joinToString(" "), color = Color(0xFFE9EEF1), style = MaterialTheme.typography.labelSmall, modifier = Modifier.padding(8.dp))
            }
        }

        // Zoom buttons.
        Column(Modifier.align(Alignment.CenterEnd).padding(end = 8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            RoundButton({ camera.zoomBy(0.75); viewRef[0]?.requestRender() }, "Zoom in") { Icon(Icons.Default.Add, null) }
            RoundButton({ camera.zoomBy(1 / 0.75); viewRef[0]?.requestRender() }, "Zoom out") { Icon(Icons.Default.Remove, null) }
        }

        // Bottom stack: airport tip, route chip, step picker.
        Column(
            Modifier.align(Alignment.BottomCenter).navigationBarsPadding().padding(12.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            // Airport tip.
            tip?.let { text ->
                Surface(color = Color(0xEE10191E), shape = RoundedCornerShape(6.dp)) {
                    Text(text, color = Color.White, style = MaterialTheme.typography.labelMedium, modifier = Modifier.padding(8.dp))
                }
            }

            // Route chip (#1089): "ZZAA → ZZBB · scene 09:00Z · aircraft at +0:40 ×", or why there is no path.
            state.routeChipText?.let { text -> RouteChip(state.route, text) { vm.clearRoute() } }

            // Step picker.
            val steps = vm.pickerSteps()
            if (steps.isNotEmpty()) {
                val idx = steps.indexOfFirst { it.hour == state.step?.hour }
                Row(
                    Modifier.clip(RoundedCornerShape(20.dp)).background(Color(0xCC10191E)).padding(horizontal = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    IconButton(onClick = { vm.stepBy(-1) }, enabled = idx > 0) {
                        Icon(Icons.AutoMirrored.Filled.KeyboardArrowLeft, "Earlier step", tint = Color.White)
                    }
                    Text(
                        state.step?.let { "${A3DLegend.fmtUtc(it.valid)} (+${it.hour} h)" } ?: "",
                        color = Color.White, style = MaterialTheme.typography.labelLarge,
                        modifier = Modifier.testTag("atmos3dStepLabel"),
                    )
                    IconButton(onClick = { vm.stepBy(1) }, enabled = idx in 0 until steps.size - 1) {
                        Icon(Icons.AutoMirrored.Filled.KeyboardArrowRight, "Later step", tint = Color.White)
                    }
                }
            }
        }

        if (state.loading) CircularProgressIndicator(Modifier.align(Alignment.Center), color = Color.White)
        state.message?.let {
            Surface(color = Color(0xEE10191E), shape = RoundedCornerShape(8.dp), modifier = Modifier.align(Alignment.Center).padding(24.dp)) {
                Text(it, color = Color.White, modifier = Modifier.padding(16.dp))
            }
        }
    }

    if (showLayers) {
        ModalBottomSheet(onDismissRequest = { showLayers = false }) {
            LayersSheet(
                state.settings, seasonal = if (seasonalDay) seasonalOn else null,
                onSeasonal = { on ->
                    seasonalOn = on
                    prefs.edit().putBoolean(SEASONAL_KEY, on).apply()
                },
            ) { vm.setSettings(it) }
        }
    }
    if (showLegend) {
        ModalBottomSheet(onDismissRequest = { showLegend = false }) {
            LegendSheet(state, fps)
        }
    }
}

private const val SEASONAL_PREFS = "atmos3d"
private const val SEASONAL_KEY = "seasonal"

/** Layer keys the renderer shows (web `applyLayerVisibility`): raw cells replace the puffs. */
private fun visibleLayers(s: A3DSettings): Set<String> = buildSet {
    add("base")
    for (l in A3DLayer.entries) if (s.on(l)) add(l.key)
    if (s.on(A3DLayer.CELLS)) remove("clouds")
    if (!(s.on(A3DLayer.CELLS) && s.on(A3DLayer.CLOUDS))) remove("cells")
    if (s.wind > 0) add("wind")
    add("route")
}

/** The flight's chip (#1089): its airports, the scene time and where the aircraft is, and an × to drop it. */
@Composable
private fun RouteChip(route: A3DRoute3D?, text: String, onClear: () -> Unit) {
    Row(
        Modifier.clip(RoundedCornerShape(8.dp)).background(Color(0xCC10191E))
            .border(1.dp, Color(0xFF8A6B12), RoundedCornerShape(8.dp))
            .padding(start = 10.dp, end = 4.dp, top = 4.dp, bottom = 4.dp)
            .testTag("atmos3dRouteChip"),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        if (route != null) {
            Text(
                "${route.origin ?: "?"} → ${route.destination ?: "?"}",
                color = Color(0xFFFFC21A), style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.SemiBold,
            )
        }
        Text(
            text, color = Color.White, style = MaterialTheme.typography.labelMedium, maxLines = 2,
            modifier = Modifier.weight(1f, fill = false),
        )
        IconButton(onClick = onClear, modifier = Modifier.size(32.dp).testTag("atmos3dRouteClear")) {
            Icon(Icons.Default.Close, "Remove the route", tint = Color.White, modifier = Modifier.size(16.dp))
        }
    }
}

/** The airport dot nearest a tap within [radiusPx], as its tip text. */
private fun pickAirport(state: Atmos3DViewModel.UiState, camera: A3DCamera, at: Offset, radiusPx: Float): String? {
    val sc = state.scene ?: return null
    if (!state.settings.on(A3DLayer.AIRPORTS)) return null
    val vp = camera.viewProjection()
    var best: Int? = null
    var bestD = radiusPx
    for (k in sc.airports.indices) {
        val p = camera.project(vp, sc.airportPositions[k * 3], sc.airportPositions[k * 3 + 1], sc.airportPositions[k * 3 + 2]) ?: continue
        val d = hypot(p[0] - at.x, p[1] - at.y)
        if (d <= bestD) { bestD = d; best = k }
    }
    return best?.let { A3DLegend.airportTip(sc.airports[it], state.airportBorrowedHour) }
}

/**
 * ECMWF / ICON-EU (#1096): switching keeps the valid time on screen.
 * Hand-kept in step with iOS `modelMenu` in Atmos3DView.swift (chip, menu, valid-time fallback).
 */
@Composable
private fun ModelMenu(model: String, drawn: String, enabled: Boolean, onPick: (String) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Box {
        Row(
            Modifier.clip(RoundedCornerShape(10.dp)).background(Color(0x24FFFFFF))
                .clickable(enabled = enabled, onClickLabel = "Change model") { open = true }
                .padding(horizontal = 6.dp, vertical = 2.dp)
                .testTag("atmos3dModelMenu"),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                Atmos3DViewModel.modelLabel(drawn), color = Color.White,
                style = MaterialTheme.typography.labelSmall, fontWeight = FontWeight.SemiBold,
            )
            Icon(Icons.Default.ArrowDropDown, null, tint = Color.White, modifier = Modifier.size(14.dp))
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            for (m in Atmos3DViewModel.MODELS) {
                DropdownMenuItem(
                    text = { Text(Atmos3DViewModel.modelLabel(m)) },
                    leadingIcon = { if (m == model) Icon(Icons.Default.Check, null) },
                    onClick = {
                        open = false
                        onPick(m)
                    },
                )
            }
        }
    }
}

@Composable
private fun RoundButton(onClick: () -> Unit, label: String, content: @Composable () -> Unit) {
    Surface(color = Color(0xCC10191E), contentColor = Color.White, shape = CircleShape, modifier = Modifier.size(40.dp)) {
        IconButton(onClick = onClick, modifier = Modifier.testTag("atmos3d:$label")) { content() }
    }
}

@Composable
private fun LayersSheet(
    settings: A3DSettings,
    /** The seasonal visitor's switch (#1111), null when the step is not one it flies on. */
    seasonal: Boolean? = null,
    onSeasonal: (Boolean) -> Unit = {},
    onChange: (A3DSettings) -> Unit,
) {
    LazyColumn(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp)) {
        items(A3DLayer.entries) { layer ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                Checkbox(checked = settings.on(layer), onCheckedChange = { onChange(settings.toggled(layer)) })
                Text(layer.label)
            }
        }
        if (seasonal != null) {
            item {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(checked = seasonal, onCheckedChange = onSeasonal, modifier = Modifier.testTag("atmos3d:seasonal"))
                    Text("🎅", Modifier.semantics { contentDescription = "Seasonal visitor" })
                }
            }
        }
        item {
            HorizontalDivider(Modifier.padding(vertical = 8.dp))
            ChoiceRow("Wind", A3DSettings.WIND_CHOICES, settings.wind, { if (it == 0) "Off" else "FL${A3DSettings.LEVEL_FL[it]}" }) {
                onChange(settings.copy(wind = it))
            }
            ChoiceRow("Cloud from", A3DSettings.CLOUD_CHOICES, settings.cloudMin, { "$it %" }) { onChange(settings.copy(cloudMin = it)) }
            ChoiceRow("Vertical", A3DSettings.VEX_CHOICES, settings.vex, { "×$it" }) { onChange(settings.copy(vex = it)) }
            Spacer(Modifier.size(24.dp))
        }
    }
}

@Composable
private fun ChoiceRow(title: String, values: List<Int>, current: Int, label: (Int) -> String, onPick: (Int) -> Unit) {
    Text(title, style = MaterialTheme.typography.labelLarge, modifier = Modifier.padding(top = 8.dp))
    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        for (v in values) FilterChip(selected = v == current, onClick = { onPick(v) }, label = { Text(label(v)) })
    }
}

@Composable
private fun LegendSheet(state: Atmos3DViewModel.UiState, fps: Int) {
    val h = state.stepData?.header
    LazyColumn(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp)) {
        if (h != null) {
            item { Text("Run details", style = MaterialTheme.typography.titleSmall) }
            items(
                A3DLegend.runDetails(
                    h, state.settings, state.scene?.puffCount ?: 0, state.airportCount,
                    state.airportNote, state.airportSlot, fps,
                ),
            ) { Text("· $it", style = MaterialTheme.typography.bodySmall) }
            item { HorizontalDivider(Modifier.padding(vertical = 8.dp)) }
        }
        item { Text("What each mark is", style = MaterialTheme.typography.titleSmall) }
        val seasonalItems = if (state.scene != null && A3DSeasonalPath.isDay(h?.valid)) listOf(A3DLegend.seasonalItem()) else emptyList()
        items(A3DLegend.items(h, state.settings, state.model) + seasonalItems) { item ->
            Column(Modifier.padding(vertical = 6.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    for (c in item.swatches) {
                        Box(Modifier.padding(end = 3.dp).size(10.dp).clip(RoundedCornerShape(2.dp)).background(Color(0xFF000000.toInt() or c)))
                    }
                    Text(item.title, style = MaterialTheme.typography.labelLarge, modifier = Modifier.padding(start = if (item.swatches.isEmpty()) 0.dp else 4.dp))
                }
                Text(item.text, style = MaterialTheme.typography.bodySmall)
            }
        }
        item {
            Text(
                "How to move around: drag to rotate, two fingers to move and pinch to zoom, double tap to zoom in on a point. " +
                    "Camera presets: ${A3DPreset.entries.joinToString(", ") { it.label }}.",
                style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(vertical = 8.dp),
            )
            Spacer(Modifier.size(24.dp))
        }
    }
}
