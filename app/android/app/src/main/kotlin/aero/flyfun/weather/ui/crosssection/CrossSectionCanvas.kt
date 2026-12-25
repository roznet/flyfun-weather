package aero.flyfun.weather.ui.crosssection

import android.graphics.Paint
import android.graphics.Typeface
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.PathOperation
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipPath
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalViewConfiguration
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import aero.flyfun.weather.model.AdvisoryHighlights
import aero.flyfun.weather.model.FrontChain
import aero.flyfun.weather.model.ObservedRadarProfile
import aero.flyfun.weather.model.rules.RadarProfileRules
import aero.flyfun.weather.model.rules.VizRadarProfile
import aero.flyfun.weather.model.viz.CloudStyle
import aero.flyfun.weather.model.viz.ColorScales
import aero.flyfun.weather.model.viz.CoordTransform
import aero.flyfun.weather.model.viz.CrossSectionTheme
import aero.flyfun.weather.model.viz.CrossSectionViewport
import aero.flyfun.weather.model.viz.FlightPathDisplay
import aero.flyfun.weather.model.viz.MonotoneCubicSpline
import aero.flyfun.weather.model.viz.VizCloudLayer
import aero.flyfun.weather.model.viz.VizCurrentConditions
import aero.flyfun.weather.model.viz.VizNightInterval
import aero.flyfun.weather.model.viz.VizPoint
import aero.flyfun.weather.model.viz.VizRouteData
import aero.flyfun.weather.model.viz.MetarColumnRules
import aero.flyfun.weather.model.viz.ObservedLayerRules
import aero.flyfun.weather.model.viz.VizDataExtractor
import aero.flyfun.weather.model.viz.VizObserved
import aero.flyfun.weather.model.viz.VizTerrainPoint
import aero.flyfun.weather.model.viz.corridorZoneShade
import java.util.Locale
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.floor
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * Full Jetpack Compose [Canvas] renderer drawing all cross-section layers in exact back-to-front order:
 * 1. Sky gradient + `night-shading` (twilight & night column washes)
 * 2. Altitude horizontal grid lines (left: `ft`/`FL`, right: `hPa`), top waypoint ICAO markers, and bottom distance/time labels
 * 3. Cloud bands (`square`, `soft`, and `natural` styles for NWP & DD clouds)
 * 4. Convective backgrounds (`nwp-convective-bg` + `thermo-convective-bg` CAPE towers with hatching & `TCU`/`CB`/`+TS` top pill)
 * 5. Icing bands (`icing-ogimet-nwp-bands`, `icing-bands`, `sfip-bands`, `ieng-icing-bands`, `sld-bands`)
 * 6. Turbulence & Stability bands (`cat-bands`, `e-shear-bands`, `inversion-bands`, `surface-obscuration-bands`)
 * 7. Terrain fill (`terrain-fill`): smooth SRTM polygon down to `plotBottom` masking below-ground artifacts + ridge stroke
 * 8. Current conditions (`current-conditions`: D-0 METAR flight-category columns + SIGMET hatched boxes) & Front markers (`fronts-markers`)
 * 9. Smooth monotone cubic spline lines (`0°C`, `-10°C`, `-20°C`, `lcl`, `lfc`, `el`, `cruise-altitude`, `flight-ceiling`)
 * 10. Advisory Highlight (`highlight-layer`): translucent dim scrim with cutout windows + 6dp bottom verdict ribbon
 * 11. Top waypoint markers, active scrub vertical crosshair, selected route point indicator, and linked Skew-T hover altitude dashed line.
 */
@Composable
fun CrossSectionCanvas(
    vizData: VizRouteData,
    effectiveLayers: Map<String, Boolean>,
    cloudStyle: CloudStyle,
    theme: CrossSectionTheme,
    selectedModel: String,
    scrubDistanceNm: Double?,
    selectedPointIndex: Int,
    hoverAltitudeFt: Double?,
    onScrubDistanceChanged: (Double?) -> Unit,
    onSelectPointIndex: (Int) -> Unit,
    onHoverAltitudeChanged: ((Double?) -> Unit)? = null,
    showAdvisoryHighlight: Boolean = true,
    /** Compare mode (#1044): draw this layer from the server's agreement instead of the
     *  single-model weather layers. Sky, axes, terrain and the cruise line stay. */
    compare: CompareCanvasLayer? = null,
    /** Full-screen Explore (#963): the zoom / pan window. Null shows the whole route. */
    window: CrossSectionViewport? = null,
    /** Fixed chart height; null fills the parent (Explore). */
    chartHeight: Dp? = 295.dp,
    /** False when the parent owns the gestures (Explore): no scrub handler here. */
    handleGestures: Boolean = true,
    modifier: Modifier = Modifier,
) {
    val drawnLayers = if (compare != null) compareChromeLayers(effectiveLayers) else effectiveLayers
    val viewConfig = LocalViewConfiguration.current
    val touchSlop = viewConfig.touchSlop
    val density = androidx.compose.ui.platform.LocalDensity.current
    val marginLeftPx = with(density) { 46.dp.toPx() }
    val marginRightPx = with(density) { 38.dp.toPx() }
    val marginTopPx = with(density) { 20.dp.toPx() }
    val marginBottomPx = with(density) { 30.dp.toPx() }
    val axisTextColor = MaterialTheme.colorScheme.onSurfaceVariant
    val waypointTextColor = MaterialTheme.colorScheme.onSurface
    // One transform for drawing and for the gesture handler, so a tap maps to the
    // point under the finger at any zoom.
    val makeTransform = { w: Float, h: Float ->
        crossSectionTransform(vizData, w, h, window, marginLeftPx, marginRightPx, marginTopPx, marginBottomPx)
    }
    val heightModifier = if (chartHeight != null) Modifier.height(chartHeight) else Modifier.fillMaxSize()

    Surface(
        modifier = modifier.fillMaxWidth(),
        shape = RoundedCornerShape(10.dp),
        color = MaterialTheme.colorScheme.surfaceContainerLow,
        border = BorderStroke(0.5.dp, MaterialTheme.colorScheme.outlineVariant),
    ) {
        Canvas(
            modifier = Modifier
                .fillMaxWidth()
                .then(heightModifier)
                .pointerInput(vizData.totalDistanceNm, vizData.maxAltitudeFt, vizData.points.size, window, handleGestures) {
                    if (!handleGestures) return@pointerInput
                    awaitEachGesture {
                        val down = awaitFirstDown(requireUnconsumed = false)
                        val startPos = down.position
                        var lockedHorizontal: Boolean? = null
                        var lastPos = startPos

                        val transform = makeTransform(size.width.toFloat(), size.height.toFloat())

                        while (true) {
                            val event = awaitPointerEvent()
                            val change = event.changes.firstOrNull { it.id == down.id } ?: break
                            if (!change.pressed) {
                                if (lockedHorizontal == true) {
                                    val finalDist = transform.xToDistance(lastPos.x)
                                    val nearestIdx = vizData.points.indices.minByOrNull { idx ->
                                        abs(vizData.points[idx].distanceNm - finalDist)
                                    }
                                    if (nearestIdx != null) {
                                        onSelectPointIndex(nearestIdx)
                                    }
                                    onScrubDistanceChanged(null)
                                    onHoverAltitudeChanged?.invoke(null)
                                } else if (lockedHorizontal == null) {
                                    if (startPos.x in transform.plotLeft..transform.plotRight) {
                                        val tapDist = transform.xToDistance(startPos.x)
                                        val nearestIdx = vizData.points.indices.minByOrNull { idx ->
                                            abs(vizData.points[idx].distanceNm - tapDist)
                                        }
                                        if (nearestIdx != null) {
                                            onSelectPointIndex(nearestIdx)
                                        }
                                        onScrubDistanceChanged(null)
                                    }
                                }
                                break
                            }

                            val dx = abs(change.position.x - startPos.x)
                            val dy = abs(change.position.y - startPos.y)
                            if (lockedHorizontal == null && (dx > touchSlop || dy > touchSlop)) {
                                lockedHorizontal = dx >= dy * 1.1f
                            }

                            if (lockedHorizontal == true) {
                                change.consume()
                                lastPos = change.position
                                onScrubDistanceChanged(transform.xToDistance(lastPos.x))
                                if (lastPos.y in transform.plotTop..transform.plotBottom) {
                                    onHoverAltitudeChanged?.invoke(transform.yToAltitude(lastPos.y))
                                }
                            } else if (lockedHorizontal == false) {
                                // Let vertical scroll pass through to parent scroll container
                                break
                            }
                        }
                    }
                },
        ) {
            val transform = makeTransform(size.width, size.height)

            // 1. Sky gradient + Night shading (clipped: a zoomed night column may start off-plot)
            clipRect(
                left = transform.plotLeft,
                top = transform.plotTop,
                right = transform.plotRight,
                bottom = transform.plotBottom,
            ) {
                drawSkyAndNightShading(
                    transform = transform,
                    nightIntervals = vizData.nightIntervals,
                    showNightShading = isLayerOn(drawnLayers, "night-shading", "day-night"),
                    theme = theme,
                )
            }

            // 2. Grid lines & Left/Right/Bottom Axis Labels
            drawGridAndAxes(
                transform = transform,
                vizData = vizData,
                theme = theme,
                axisTextColor = axisTextColor,
            )

            // Clip all weather layers to the plot rectangle
            clipRect(
                left = transform.plotLeft,
                top = transform.plotTop,
                right = transform.plotRight,
                bottom = transform.plotBottom,
            ) {
                // 3. Cloud bands (NWP & DD in Square, Soft, or Natural style)
                drawAllCloudLayers(
                    transform = transform,
                    points = vizData.points,
                    effectiveLayers = drawnLayers,
                    cloudStyle = cloudStyle,
                    theme = theme,
                )

                // 3b. Observed satellite cloud tops (#574, #1139), right over the
                // model clouds they are compared with (web order).
                if (isLayerOn(drawnLayers, "observed-tops")) {
                    vizData.observed?.let { drawObservedTopsLayer(transform, it, theme) }
                }

                // 4. Convective backgrounds (NWP column + Thermo CAPE tower)
                if (isLayerOn(drawnLayers, "nwp-convective-bg", "convective-nwp")) {
                    drawNwpConvectiveBg(
                        transform = transform,
                        points = vizData.points,
                        theme = theme,
                    )
                }
                if (isLayerOn(drawnLayers, "thermo-convective-bg", "convective")) {
                    drawThermoConvectiveBg(
                        transform = transform,
                        points = vizData.points,
                        theme = theme,
                    )
                }

                // 5. Icing bands (Ogimet-NWP, Ogimet-DD, SFIP, IENG, SLD)
                if (isLayerOn(drawnLayers, "icing-ogimet-nwp-bands", "icing-ogimet-nwp")) {
                    drawHazardBands(
                        transform = transform,
                        points = vizData.points,
                        extractZones = { pt ->
                            pt.icingOgimetNwpZones.map { BandZone(it.baseFt, it.topFt, it.risk, it.corridorShade) }
                        },
                        colorForRisk = { risk -> ColorScales.icingRiskColor(risk, theme.id) },
                    )
                }
                if (isLayerOn(drawnLayers, "icing-bands", "icing")) {
                    drawHazardBands(
                        transform = transform,
                        points = vizData.points,
                        extractZones = { pt ->
                            pt.icingZones.map { BandZone(it.baseFt, it.topFt, it.risk) }
                        },
                        colorForRisk = { risk -> ColorScales.icingRiskColor(risk, theme.id) },
                    )
                }
                if (isLayerOn(drawnLayers, "sfip-bands", "icing-sfip")) {
                    drawHazardBands(
                        transform = transform,
                        points = vizData.points,
                        extractZones = { pt ->
                            pt.sfipZones.map { BandZone(it.baseFt, it.topFt, it.risk, it.corridorShade) }
                        },
                        colorForRisk = { risk -> ColorScales.sfipRiskColor(risk, theme.id) },
                    )
                }
                if (isLayerOn(drawnLayers, "ieng-icing-bands", "icing-ieng")) {
                    drawHazardBands(
                        transform = transform,
                        points = vizData.points,
                        extractZones = { pt ->
                            pt.iengIcingZones.map { BandZone(it.baseFt, it.topFt, it.risk) }
                        },
                        colorForRisk = { risk -> ColorScales.icingRiskColor(risk, theme.id) },
                    )
                }
                if (isLayerOn(drawnLayers, "sld-bands", "sld")) {
                    drawHazardBands(
                        transform = transform,
                        points = vizData.points,
                        extractZones = { pt ->
                            pt.sldZones.map { BandZone(it.baseFt, it.topFt, it.risk) }
                        },
                        colorForRisk = { risk -> ColorScales.sldRiskColor(risk) },
                        hatched = true,
                    )
                }

                // 6. Turbulence & Stability bands (CAT, E-Shear, Inversions, Surface Obscuration)
                if (isLayerOn(drawnLayers, "cat-bands", "cat")) {
                    drawHazardBands(
                        transform = transform,
                        points = vizData.points,
                        extractZones = { pt ->
                            pt.catLayers.map { BandZone(it.baseFt, it.topFt, it.risk) }
                        },
                        colorForRisk = { risk -> ColorScales.catRiskColor(risk, theme.id) },
                    )
                }
                if (isLayerOn(drawnLayers, "e-shear-bands", "vertical-motion")) {
                    drawHazardBands(
                        transform = transform,
                        points = vizData.points,
                        extractZones = { pt ->
                            pt.eShearLayers.map { BandZone(it.baseFt, it.topFt, it.risk) }
                        },
                        colorForRisk = { risk -> ColorScales.catRiskColor(risk, theme.id) },
                    )
                }
                if (isLayerOn(drawnLayers, "inversion-bands", "inversions")) {
                    drawInversionBands(
                        transform = transform,
                        points = vizData.points,
                        theme = theme,
                    )
                }
                if (isLayerOn(drawnLayers, "surface-obscuration-bands")) {
                    drawSurfaceObscurationBands(
                        transform = transform,
                        points = vizData.points,
                    )
                }

                // 6b. Compare mode's one layer, painted from the server's agreement (#1044)
                compare?.let { drawCompareLayer(transform, it, theme) }

                // 6c. Observed radar heights (#1093) over the model bands, under the
                // terrain fill so cells below the surface are masked (web order).
                if (isLayerOn(drawnLayers, "observed-radar")) {
                    vizData.radarProfile?.let { drawObservedRadarLayer(transform, it) }
                }

                // 7. Terrain fill (masks below-ground band artifacts + ridge stroke)
                if (isLayerOn(drawnLayers, "terrain-fill", "terrain", defaultOn = true)) {
                    drawTerrainLayer(
                        transform = transform,
                        vizData = vizData,
                        theme = theme,
                    )
                }

                // 8. Current conditions (METAR columns + SIGMET hatched boxes) & Front markers
                if (isLayerOn(drawnLayers, "current-conditions")) {
                    vizData.currentConditions?.let { cond ->
                        drawCurrentConditionsLayer(
                            transform = transform,
                            conditions = cond,
                        )
                    }
                }
                // 8b. Observed radar + lightning strip on the terrain (#574, #1139)
                if (isLayerOn(drawnLayers, "observed-surface")) {
                    vizData.observed?.let { drawObservedSurfaceLayer(transform, it, vizData.terrainProfile, theme) }
                }
                if (isLayerOn(drawnLayers, "fronts-markers", "fronts")) {
                    drawFrontMarkersLayer(
                        transform = transform,
                        chains = vizData.frontChains,
                    )
                }

                // 9. Smooth monotone cubic spline lines (Temperature, Stability, Reference)
                drawAltitudeLinesLayer(
                    transform = transform,
                    vizData = vizData,
                    effectiveLayers = drawnLayers,
                    theme = theme,
                )

                // 10. Advisory Highlight scrim + cutout windows
                vizData.advisoryHighlights?.takeIf { showAdvisoryHighlight && compare == null }?.let { highlights ->
                    drawAdvisoryHighlightRegions(
                        transform = transform,
                        highlights = highlights,
                        selectedModel = selectedModel,
                    )
                }
            }

            // 10b. Advisory Highlight 6dp bottom verdict ribbon (just below plotBottom)
            vizData.advisoryHighlights?.takeIf { showAdvisoryHighlight && compare == null }?.let { highlights ->
                clipRect(left = transform.plotLeft, top = 0f, right = transform.plotRight, bottom = size.height) {
                    drawAdvisoryRibbon(
                        transform = transform,
                        highlights = highlights,
                        selectedModel = selectedModel,
                    )
                }
            }

            // 11. Top waypoint markers, selected point indicator, active scrub crosshair, and linked Skew-T hover altitude line
            drawWaypointsAndOverlays(
                transform = transform,
                vizData = vizData,
                scrubDistanceNm = scrubDistanceNm,
                selectedPointIndex = selectedPointIndex,
                hoverAltitudeFt = hoverAltitudeFt,
                waypointTextColor = waypointTextColor,
            )

            compare?.let { drawCompareMessage(transform, it, axisTextColor) }
        }
    }
}

/**
 * The transform for a chart of [w] × [h] px showing [window] (or the whole route).
 * Shared by [CrossSectionCanvas]'s drawing, its gesture handler and the Explore screen.
 */
internal fun crossSectionTransform(
    vizData: VizRouteData,
    w: Float,
    h: Float,
    window: CrossSectionViewport?,
    marginLeft: Float,
    marginRight: Float,
    marginTop: Float,
    marginBottom: Float,
): CoordTransform {
    val totalNm = max(1.0, vizData.totalDistanceNm)
    val maxFt = max(5000.0, vizData.maxAltitudeFt)
    return CoordTransform(
        width = w,
        height = h,
        totalDistanceNm = totalNm,
        maxAltitudeFt = maxFt,
        marginLeft = marginLeft,
        marginRight = marginRight,
        marginTop = marginTop,
        marginBottom = marginBottom,
        distanceStartNm = window?.distanceStartNm ?: 0.0,
        distanceEndNm = window?.distanceEndNm ?: totalNm,
        altitudeStartFt = window?.altitudeStartFt ?: 0.0,
        altitudeEndFt = window?.altitudeEndFt ?: maxFt,
    )
}

/** Compare mode keeps only the chart's frame: day/night, terrain and the cruise / ceiling lines. */
private val COMPARE_CHROME_LAYERS = setOf(
    "night-shading", "day-night", "terrain-fill", "terrain",
    "cruise-altitude", "cruise", "reference-lines", "flight-ceiling",
)

private fun compareChromeLayers(effectiveLayers: Map<String, Boolean>): Map<String, Boolean> =
    effectiveLayers.filterKeys { it in COMPARE_CHROME_LAYERS }

private fun isLayerOn(
    effectiveLayers: Map<String, Boolean>,
    vararg keys: String,
    defaultOn: Boolean = false,
): Boolean {
    for (k in keys) {
        if (effectiveLayers[k] == true) return true
    }
    if (defaultOn && keys.none { it in effectiveLayers }) return true
    return false
}

// ============================================================================
// 1. Sky Gradient & Night Shading
// ============================================================================

private fun DrawScope.drawSkyAndNightShading(
    transform: CoordTransform,
    nightIntervals: List<VizNightInterval>,
    showNightShading: Boolean,
    theme: CrossSectionTheme,
) {
    val skyBrush = Brush.verticalGradient(
        colors = listOf(Color(theme.skyTopColor), Color(theme.skyBottomColor)),
        startY = transform.plotTop,
        endY = transform.plotBottom,
    )
    drawRect(
        brush = skyBrush,
        topLeft = Offset(transform.plotLeft, transform.plotTop),
        size = Size(transform.plotWidth, transform.plotHeight),
    )

    if (!showNightShading || nightIntervals.isEmpty()) return

    for (interval in nightIntervals) {
        val x1 = transform.distanceToX(interval.startDistanceNm)
        val x2 = transform.distanceToX(interval.endDistanceNm)
        if (x2 <= x1) continue
        val tint = if (interval.kind.equals("twilight", ignoreCase = true)) {
            Color(theme.twilightTintColor)
        } else {
            Color(theme.nightTintColor)
        }
        drawRect(
            color = tint,
            topLeft = Offset(x1, transform.plotTop),
            size = Size(x2 - x1, transform.plotHeight),
        )

        // Draw subtle dashed boundary line at sunrise/sunset transition inside plot
        if (interval.startDistanceNm > 0.5) {
            drawLine(
                color = Color(0x88F59E0B),
                start = Offset(x1, transform.plotTop),
                end = Offset(x1, transform.plotBottom),
                strokeWidth = 1f,
                pathEffect = PathEffect.dashPathEffect(floatArrayOf(3f, 4f), 0f),
            )
        }
        if (interval.endDistanceNm < transform.totalDistanceNm - 0.5) {
            drawLine(
                color = Color(0x88F59E0B),
                start = Offset(x2, transform.plotTop),
                end = Offset(x2, transform.plotBottom),
                strokeWidth = 1f,
                pathEffect = PathEffect.dashPathEffect(floatArrayOf(3f, 4f), 0f),
            )
        }
    }
}

// ============================================================================
// 2. Grid Lines & Left/Right/Bottom Axes
// ============================================================================

private fun DrawScope.drawGridAndAxes(
    transform: CoordTransform,
    vizData: VizRouteData,
    theme: CrossSectionTheme,
    axisTextColor: Color,
) {
    val gridColor = Color(theme.gridLineColor)
    val altStep = if (transform.isZoomed) {
        CoordTransform.altitudeTickInterval(transform.altitudeSpanFt)
    } else if (vizData.maxAltitudeFt <= 10000.0) 2000.0 else 5000.0
    val altTicks = if (transform.isZoomed) {
        CoordTransform.ticks(transform.altitudeStartFt, transform.altitudeEndFt, altStep)
    } else {
        CoordTransform.ticks(0.0, vizData.maxAltitudeFt, altStep)
    }
    val axisArgb = axisTextColor.toArgb()
    val mutedAxisArgb = axisTextColor.copy(alpha = 0.78f).toArgb()

    val leftTextPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = axisArgb
        textSize = 9.sp.toPx()
        textAlign = Paint.Align.RIGHT
        typeface = Typeface.MONOSPACE
    }
    val rightTextPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = mutedAxisArgb
        textSize = 9.sp.toPx()
        textAlign = Paint.Align.LEFT
        typeface = Typeface.MONOSPACE
    }
    val headerPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = mutedAxisArgb
        textSize = 8.5.sp.toPx()
        typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
    }

    // Top axis headers: "ft" on left, "hPa" on right (matching Web axes.ts)
    headerPaint.textAlign = Paint.Align.RIGHT
    drawContext.canvas.nativeCanvas.drawText("ft", transform.plotLeft - 8.dp.toPx(), transform.plotTop - 4.dp.toPx(), headerPaint)
    headerPaint.textAlign = Paint.Align.LEFT
    drawContext.canvas.nativeCanvas.drawText("hPa", transform.plotRight + 6.dp.toPx(), transform.plotTop - 4.dp.toPx(), headerPaint)

    // Altitude horizontal grid lines + Left (ft / FL) and Right (ISA hPa) labels.
    // The hPa scale is the ISA standard atmosphere (as Web axes.ts), not model or
    // QNH pressure, so it is a reading aid rather than the actual pressure level.
    for (alt in altTicks) {
        val y = transform.altitudeToY(alt)
        drawLine(
            color = gridColor,
            start = Offset(transform.plotLeft, y),
            end = Offset(transform.plotRight, y),
            strokeWidth = if (alt == 0.0) 1.2f else 0.8f,
        )
        val hpa = (1013.25 * (1.0 - 6.8755856e-6 * alt).pow(5.2558797)).roundToInt()
        drawContext.canvas.nativeCanvas.drawText(
            hpa.toString(),
            transform.plotRight + 5f,
            y + 3.5f,
            rightTextPaint,
        )
        if (alt > 0.0) {
            val leftLabel = if (alt >= 10000.0) {
                String.format(Locale.US, "FL%03d", (alt / 100.0).roundToInt())
            } else {
                String.format(Locale.US, "%,d", alt.roundToInt())
            }
            drawContext.canvas.nativeCanvas.drawText(
                leftLabel,
                transform.plotLeft - 5f,
                y + 3.5f,
                leftTextPaint,
            )
        }
    }

    // Distance vertical grid lines + Bottom distance ticks ("0 nm", "25 nm", "50 nm"...)
    val distStep = if (transform.isZoomed) {
        CoordTransform.distanceTickInterval(transform.distanceSpanNm)
    } else when {
        vizData.totalDistanceNm <= 80.0 -> 10.0
        vizData.totalDistanceNm <= 200.0 -> 25.0
        vizData.totalDistanceNm <= 500.0 -> 50.0
        else -> 100.0
    }
    val distTicks = if (transform.isZoomed) {
        CoordTransform.ticks(transform.distanceStartNm, transform.distanceEndNm, distStep)
    } else {
        CoordTransform.ticks(0.0, vizData.totalDistanceNm, distStep)
    }
    val distPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = axisArgb
        textSize = 8.5.sp.toPx()
        textAlign = Paint.Align.CENTER
        typeface = Typeface.MONOSPACE
    }
    val timePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = mutedAxisArgb
        textSize = 8.sp.toPx()
        textAlign = Paint.Align.CENTER
        typeface = Typeface.MONOSPACE
    }

    val distBaselineY = transform.plotBottom + 12.dp.toPx()
    for (dist in distTicks) {
        val x = transform.distanceToX(dist)
        if (dist > transform.distanceStartNm && dist < transform.distanceEndNm) {
            drawLine(
                color = gridColor,
                start = Offset(x, transform.plotTop),
                end = Offset(x, transform.plotBottom),
                strokeWidth = 0.8f,
            )
        }
        val clampedX = x.coerceIn(transform.plotLeft + 14f, transform.plotRight - 14f)
        drawContext.canvas.nativeCanvas.drawText(
            "${dist.roundToInt()} nm",
            clampedX,
            distBaselineY,
            distPaint,
        )
    }

    // Bottom waypoint UTC times ("08:00Z", "08:10Z", "08:45Z") with greedy non-overlapping culling
    val timeBaselineY = transform.plotBottom + 24.dp.toPx()
    var lastTimeRightX = -1000f
    val minTimeGapPx = 6.dp.toPx()
    for (wp in vizData.waypoints) {
        val wpPoint = vizData.points.minByOrNull { abs(it.distanceNm - wp.distanceNm) } ?: continue
        val iso = wpPoint.flightTimeIso.orEmpty()
        val tIdx = iso.indexOf('T')
        val timeText = if (tIdx >= 0 && iso.length >= tIdx + 6) {
            iso.substring(tIdx + 1, tIdx + 6) + "Z"
        } else {
            ""
        }
        if (timeText.isEmpty() || !transform.isDistanceVisible(wp.distanceNm)) continue
        val halfW = timePaint.measureText(timeText) * 0.5f
        val x = transform.distanceToX(wp.distanceNm)
            .coerceIn(transform.plotLeft + halfW, transform.plotRight - halfW)
        if (x - halfW >= lastTimeRightX + minTimeGapPx) {
            drawContext.canvas.nativeCanvas.drawText(timeText, x, timeBaselineY, timePaint)
            lastTimeRightX = x + halfW
        }
    }

    // Plot outline
    drawRect(
        color = gridColor.copy(alpha = 0.75f),
        topLeft = Offset(transform.plotLeft, transform.plotTop),
        size = Size(transform.plotWidth, transform.plotHeight),
        style = Stroke(width = 1f),
    )
}

// ============================================================================
// 3. Cloud Bands (Square, Soft, and Natural styles for NWP & DD)
// ============================================================================

private fun DrawScope.drawAllCloudLayers(
    transform: CoordTransform,
    points: List<VizPoint>,
    effectiveLayers: Map<String, Boolean>,
    cloudStyle: CloudStyle,
    theme: CrossSectionTheme,
) {
    if (points.isEmpty()) return

    val nwpOn = effectiveLayers["clouds-nwp"] == true ||
        effectiveLayers["clouds-icing-nwp"] == true ||
        effectiveLayers["clouds-diag-nwp"] == true ||
        effectiveLayers["clouds-band-nwp"] == true ||
        effectiveLayers["nwp-cloud-bands"] == true ||
        effectiveLayers["soft-nwp-clouds"] == true ||
        effectiveLayers["soft-nwp-cloud-bands"] == true ||
        effectiveLayers["square-nwp-clouds"] == true ||
        effectiveLayers["square-nwp-cloud-bands"] == true

    val ddOn = effectiveLayers["clouds"] == true ||
        effectiveLayers["clouds-icing"] == true ||
        effectiveLayers["clouds-diag"] == true ||
        effectiveLayers["clouds-band"] == true ||
        effectiveLayers["dd-cloud-bands"] == true ||
        effectiveLayers["cloud-bands"] == true ||
        effectiveLayers["soft-dd-clouds"] == true ||
        effectiveLayers["soft-cloud-bands"] == true ||
        effectiveLayers["square-dd-clouds"] == true ||
        effectiveLayers["square-cloud-bands"] == true

    when (cloudStyle) {
        CloudStyle.SQUARE -> {
            if (nwpOn) drawSquareCloudBands(transform, points, useNwp = true, theme = theme)
            if (ddOn) drawSquareCloudBands(transform, points, useNwp = false, theme = theme)
        }
        CloudStyle.SOFT -> {
            if (nwpOn) drawSoftCloudBands(transform, points, useNwp = true, theme = theme)
            if (ddOn) drawSoftCloudBands(transform, points, useNwp = false, theme = theme)
        }
        CloudStyle.NATURAL -> {
            if (nwpOn) drawNaturalCloudBands(transform, points, useNwp = true, theme = theme)
            if (ddOn) drawNaturalCloudBands(transform, points, useNwp = false, theme = theme)
        }
    }
}

private fun extractCloudList(point: VizPoint, useNwp: Boolean): List<VizCloudLayer> =
    if (useNwp) {
        point.nwpCloudLayers.ifEmpty { point.cloudLayers }
    } else {
        point.cloudLayers
    }

private fun DrawScope.drawSquareCloudBands(
    transform: CoordTransform,
    points: List<VizPoint>,
    useNwp: Boolean,
    theme: CrossSectionTheme,
) {
    for (i in points.indices) {
        val pt = points[i]
        val xLeft = if (i == 0) {
            transform.plotLeft
        } else {
            transform.distanceToX((points[i - 1].distanceNm + pt.distanceNm) * 0.5)
        }
        val xRight = if (i == points.lastIndex) {
            transform.plotRight
        } else {
            transform.distanceToX((pt.distanceNm + points[i + 1].distanceNm) * 0.5)
        }
        val w = max(1f, xRight - xLeft)

        val layers = extractCloudList(pt, useNwp)
        for (layer in layers) {
            if (layer.topFt <= layer.baseFt) continue
            val fill = ColorScales.cloudFillColor(
                coverage = layer.coverage,
                dewpointDepressionC = layer.meanDewpointDepressionC,
                coveragePct = layer.coveragePct,
                theme = theme,
            ).shaded(layer.corridorShade)
            if (fill.alpha <= 0.01f) continue
            val yTop = transform.altitudeToY(layer.topFt)
            val yBot = transform.altitudeToY(layer.baseFt)
            val h = max(1.5f, yBot - yTop)
            drawRect(
                color = fill,
                topLeft = Offset(xLeft, yTop),
                size = Size(w, h),
            )
        }
    }
}

private data class MatchedCloudBand(
    val points: MutableList<Triple<Double, Double, Double>>, // (distanceNm, baseFt, topFt)
    var coverage: String,
    var meanDd: Double?,
    var coveragePct: Double?,
    /** Graded corridor view (#1131): the band's opacity factor, null for full strength. */
    var shade: Double? = null,
)

/** Graded corridor view (#1131, #1137): fade a cloud or icing fill by the server's shade. */
private fun Color.shaded(shade: Double?): Color =
    if (shade == null || shade >= 1.0) this else copy(alpha = (alpha * shade.toFloat()).coerceIn(0f, 1f))

private fun buildMatchedCloudBands(
    points: List<VizPoint>,
    useNwp: Boolean,
): List<MatchedCloudBand> {
    val completed = mutableListOf<MatchedCloudBand>()
    var active = mutableListOf<MatchedCloudBand>()

    for (i in points.indices) {
        val pt = points[i]
        val d = pt.distanceNm
        val prevD = if (i > 0) points[i - 1].distanceNm else d
        val layers = extractCloudList(pt, useNwp).filter { it.topFt > it.baseFt }
        val usedLayerIndices = mutableSetOf<Int>()
        val nextActive = mutableListOf<MatchedCloudBand>()

        for (band in active) {
            val last = band.points.last()
            var bestIdx = -1
            var bestOverlap = 0.0
            for (lIdx in layers.indices) {
                if (lIdx in usedLayerIndices) continue
                val l = layers[lIdx]
                val overlap = min(last.third, l.topFt) - max(last.second, l.baseFt)
                if (overlap > -400.0 && overlap > bestOverlap - 400.0) {
                    bestOverlap = overlap
                    bestIdx = lIdx
                }
            }
            if (bestIdx >= 0) {
                usedLayerIndices.add(bestIdx)
                val l = layers[bestIdx]
                band.points.add(Triple(d, l.baseFt, l.topFt))
                if (ColorScales.coverageToPct(l.coverage) > ColorScales.coverageToPct(band.coverage)) {
                    band.coverage = l.coverage
                }
                if (l.coveragePct != null) {
                    band.coveragePct = max(band.coveragePct ?: 0.0, l.coveragePct)
                }
                if (l.corridorShade != null) {
                    band.shade = max(band.shade ?: 0.0, l.corridorShade)
                }
                nextActive.add(band)
            } else {
                // Taper unmatched band to midpoint toward current point
                val midD = (prevD + d) * 0.5
                val midAlt = (last.second + last.third) * 0.5
                band.points.add(Triple(midD, midAlt, midAlt))
                completed.add(band)
            }
        }

        // Start new bands for unmatched layers at this point
        for (lIdx in layers.indices) {
            if (lIdx in usedLayerIndices) continue
            val l = layers[lIdx]
            val bandPoints = mutableListOf<Triple<Double, Double, Double>>()
            if (i > 0) {
                val midD = (prevD + d) * 0.5
                val midAlt = (l.baseFt + l.topFt) * 0.5
                bandPoints.add(Triple(midD, midAlt, midAlt))
            }
            bandPoints.add(Triple(d, l.baseFt, l.topFt))
            nextActive.add(
                MatchedCloudBand(
                    points = bandPoints,
                    coverage = l.coverage,
                    meanDd = l.meanDewpointDepressionC,
                    coveragePct = l.coveragePct,
                    shade = l.corridorShade,
                ),
            )
        }

        active = nextActive
    }

    completed.addAll(active)
    return completed
}

private fun DrawScope.drawSoftCloudBands(
    transform: CoordTransform,
    points: List<VizPoint>,
    useNwp: Boolean,
    theme: CrossSectionTheme,
) {
    val bands = buildMatchedCloudBands(points, useNwp)
    for (band in bands) {
        if (band.points.size < 2) continue
        val fill = ColorScales.cloudFillColor(
            coverage = band.coverage,
            dewpointDepressionC = band.meanDd,
            coveragePct = band.coveragePct,
            theme = theme,
        ).shaded(band.shade)
        if (fill.alpha <= 0.01f) continue

        val stepCount = max(16, band.points.size * 5)
        val topCurve = MonotoneCubicSpline.sampleCurve(
            band.points.map { it.first to it.third },
            stepCount = stepCount,
        )
        val baseCurve = MonotoneCubicSpline.sampleCurve(
            band.points.map { it.first to it.second },
            stepCount = stepCount,
        )

        val path = Path()
        var minY = Float.POSITIVE_INFINITY
        var maxY = Float.NEGATIVE_INFINITY

        topCurve.forEachIndexed { idx, (d, alt) ->
            val x = transform.distanceToX(d)
            val y = transform.altitudeToY(alt)
            minY = min(minY, y)
            maxY = max(maxY, y)
            if (idx == 0) path.moveTo(x, y) else path.lineTo(x, y)
        }
        for (idx in baseCurve.indices.reversed()) {
            val (d, alt) = baseCurve[idx]
            val x = transform.distanceToX(d)
            val y = transform.altitudeToY(alt)
            minY = min(minY, y)
            maxY = max(maxY, y)
            path.lineTo(x, y)
        }
        path.close()

        if (maxY - minY < 1f) maxY = minY + 2f
        val featherBrush = Brush.verticalGradient(
            0.0f to fill.copy(alpha = 0f),
            0.18f to fill,
            0.82f to fill,
            1.0f to fill.copy(alpha = 0f),
            startY = minY,
            endY = maxY,
        )
        drawPath(path = path, brush = featherBrush)
    }
}

private fun hash01(a: Int, b: Int, c: Int): Float {
    var h = a * 374761393 + b * 668265263 + c * 2147483647
    h = (h xor (h ushr 13)) * 1274126177
    h = h xor (h ushr 16)
    return ((h and 0x7fffffff).toFloat() / Int.MAX_VALUE.toFloat())
}

private fun DrawScope.drawNaturalCloudBands(
    transform: CoordTransform,
    points: List<VizPoint>,
    useNwp: Boolean,
    theme: CrossSectionTheme,
) {
    for (i in points.indices) {
        val pt = points[i]
        val xLeft = if (i == 0) {
            transform.plotLeft
        } else {
            transform.distanceToX((points[i - 1].distanceNm + pt.distanceNm) * 0.5)
        }
        val xRight = if (i == points.lastIndex) {
            transform.plotRight
        } else {
            transform.distanceToX((pt.distanceNm + points[i + 1].distanceNm) * 0.5)
        }
        val spanW = max(2f, xRight - xLeft)
        val layers = extractCloudList(pt, useNwp)

        layers.forEachIndexed { layerIdx, layer ->
            if (layer.topFt <= layer.baseFt) return@forEachIndexed
            val fill = ColorScales.cloudFillColor(
                coverage = layer.coverage,
                dewpointDepressionC = layer.meanDewpointDepressionC,
                coveragePct = layer.coveragePct,
                theme = theme,
            ).shaded(layer.corridorShade)
            if (fill.alpha <= 0.01f) return@forEachIndexed

            val covLower = layer.coverage.lowercase(Locale.US)
            val subSlots = when (covLower) {
                "few" -> 3
                "sct" -> 3
                else -> 1
            }
            val subW = spanW / subSlots.toFloat()

            for (slot in 0 until subSlots) {
                val keepThreshold = when (covLower) {
                    "few" -> 0.42f
                    "sct" -> 0.68f
                    else -> 1.0f
                }
                if (subSlots > 1 && hash01(i, layerIdx, slot) > keepThreshold && slot != 1) continue

                val sLeft = xLeft + slot * subW
                val sRight = sLeft + subW
                val yTop = transform.altitudeToY(layer.topFt)
                val yBot = transform.altitudeToY(layer.baseFt)
                val h = max(3f, yBot - yTop)
                val bumpAmp = min(8f, max(2.5f, h * 0.22f))
                val bumps = max(2, (subW / 10f).roundToInt())
                val bumpW = subW / bumps.toFloat()

                val puffPath = Path().apply {
                    // Flat bottom
                    moveTo(sLeft, yBot)
                    lineTo(sLeft, yTop + bumpAmp * 0.5f)
                    // Scalloped bumpy cloud top
                    for (b in 0 until bumps) {
                        val bx0 = sLeft + b * bumpW
                        val bx1 = bx0 + bumpW
                        val bxMid = (bx0 + bx1) * 0.5f
                        val peakOffset = bumpAmp * (0.65f + 0.35f * hash01(i + b, layerIdx, slot))
                        quadraticTo(bxMid, yTop - peakOffset, bx1, yTop + bumpAmp * 0.4f)
                    }
                    lineTo(sRight, yBot)
                    close()
                }

                drawPath(path = puffPath, color = fill)
                drawPath(
                    path = puffPath,
                    color = Color(theme.cloudStrokeColor).copy(alpha = fill.alpha * 0.7f),
                    style = Stroke(width = 1f, join = StrokeJoin.Round),
                )
            }
        }
    }
}

// ============================================================================
// 4. Convective Backgrounds (NWP column + Thermo CAPE tower)
// ============================================================================

private fun DrawScope.drawNwpConvectiveBg(
    transform: CoordTransform,
    points: List<VizPoint>,
    theme: CrossSectionTheme,
) {
    for (i in points.indices) {
        val pt = points[i]
        val conv = pt.nwpConvective ?: continue
        val risk = conv.riskLevel.lowercase(Locale.US)
        if (risk == "none" || risk.isBlank()) continue

        val xLeft = if (i == 0) {
            transform.plotLeft
        } else {
            transform.distanceToX((points[i - 1].distanceNm + pt.distanceNm) * 0.5)
        }
        val xRight = if (i == points.lastIndex) {
            transform.plotRight
        } else {
            transform.distanceToX((pt.distanceNm + points[i + 1].distanceNm) * 0.5)
        }
        val w = max(2f, xRight - xLeft)
        val baseColor = ColorScales.convectiveRiskColor(risk, theme.id)

        if (conv.isDepthUnresolved || conv.baseFt == null || conv.topFt == null || conv.topFt <= conv.baseFt) {
            // Unresolved depth ghost column from terrain to top of plot
            val yTop = transform.plotTop
            val yBot = transform.altitudeToY(pt.terrainElevationFt)
            drawRect(
                color = baseColor.copy(alpha = 0.16f),
                topLeft = Offset(xLeft, yTop),
                size = Size(w, max(2f, yBot - yTop)),
            )
            val dash = PathEffect.dashPathEffect(floatArrayOf(5f, 4f), 0f)
            drawLine(
                color = baseColor.copy(alpha = 0.65f),
                start = Offset(xLeft, yTop),
                end = Offset(xLeft, yBot),
                strokeWidth = 1.2f,
                pathEffect = dash,
            )
            drawLine(
                color = baseColor.copy(alpha = 0.65f),
                start = Offset(xRight, yTop),
                end = Offset(xRight, yBot),
                strokeWidth = 1.2f,
                pathEffect = dash,
            )
            drawPillLabel(
                text = "?",
                centerX = (xLeft + xRight) * 0.5f,
                topY = yTop + 4f,
                bgColor = baseColor.copy(alpha = 0.85f),
            )
        } else {
            val yTop = transform.altitudeToY(conv.topFt)
            val yBot = transform.altitudeToY(conv.baseFt)
            val h = max(3f, yBot - yTop)
            drawRect(
                color = baseColor.copy(alpha = 0.42f),
                topLeft = Offset(xLeft, yTop),
                size = Size(w, h),
            )
            drawRect(
                color = baseColor.copy(alpha = 0.8f),
                topLeft = Offset(xLeft, yTop),
                size = Size(w, h),
                style = Stroke(width = 1f),
            )
        }
    }
}

// Mirrors Web layers/thermo-convective-bg.ts: points without a base and top are
// skipped rather than drawn full-height, and a shallow EL is stretched to a
// freezing / −10 / −20 °C proxy top.
private fun estimateThermoTowerTop(pt: VizPoint, baseFt: Double, thermodynamicElFt: Double): Double {
    val towerDepth = thermodynamicElFt - baseFt
    if (towerDepth >= 3000.0) return thermodynamicElFt

    val alt = pt.altitudeLines
    val risk = pt.thermoConvective.riskLevel.lowercase(Locale.US)
    if (risk == "low") {
        alt.freezingLevelFt?.let { fz ->
            return max(thermodynamicElFt, fz + 2000.0)
        }
    }
    if (risk == "moderate" || risk == "high" || risk == "extreme") {
        alt.minus20cLevelFt?.let { return max(thermodynamicElFt, it) }
        alt.minus10cLevelFt?.let { return max(thermodynamicElFt, it) }
    }
    return max(thermodynamicElFt, baseFt + 4000.0)
}

private fun DrawScope.drawThermoConvectiveBg(
    transform: CoordTransform,
    points: List<VizPoint>,
    theme: CrossSectionTheme,
) {
    for (i in points.indices) {
        val pt = points[i]
        val conv = pt.thermoConvective
        val risk = conv.riskLevel.lowercase(Locale.US)
        if (risk == "none" || risk == "marginal" || risk.isBlank()) continue

        val rawBaseFt = conv.baseFt ?: conv.lfcFt ?: continue
        val rawTopFt = conv.topFt ?: conv.elFt ?: continue
        val topFt = estimateThermoTowerTop(pt, rawBaseFt, rawTopFt)
        if (topFt <= rawBaseFt) continue

        val xLeft = if (i == 0) {
            transform.plotLeft
        } else {
            transform.distanceToX((points[i - 1].distanceNm + pt.distanceNm) * 0.5)
        }
        val xRight = if (i == points.lastIndex) {
            transform.plotRight
        } else {
            transform.distanceToX((pt.distanceNm + points[i + 1].distanceNm) * 0.5)
        }
        val w = max(2f, xRight - xLeft)
        val baseColor = ColorScales.convectiveRiskColor(risk, theme.id)

        val washAlpha = when (risk) {
            "low" -> 0.06f
            "moderate" -> 0.08f
            "high", "severe" -> 0.10f
            "extreme" -> 0.14f
            else -> 0.06f
        }
        val fillAlpha = when (risk) {
            "low" -> 0.18f
            "moderate" -> 0.25f
            "high", "severe" -> 0.30f
            "extreme" -> 0.35f
            else -> 0.18f
        }
        val hatchAlpha = when (risk) {
            "low" -> 0.22f
            "moderate" -> 0.35f
            "high", "severe" -> 0.42f
            "extreme" -> 0.50f
            else -> 0.22f
        }
        val edgeAlpha = when (risk) {
            "low" -> 0.30f
            "moderate" -> 0.50f
            "high", "severe" -> 0.60f
            "extreme" -> 0.70f
            else -> 0.30f
        }
        val stripAlpha = when (risk) {
            "low" -> 0.50f
            "moderate" -> 0.75f
            "high", "severe" -> 0.85f
            "extreme" -> 0.90f
            else -> 0.50f
        }

        // 1. Subtle column background wash
        drawRect(
            color = baseColor.copy(alpha = washAlpha),
            topLeft = Offset(xLeft, transform.plotTop),
            size = Size(w, transform.plotHeight),
        )

        val yTop = transform.altitudeToY(topFt)
        val yBot = transform.altitudeToY(rawBaseFt)
        val h = max(4f, yBot - yTop)

        val towerRect = Rect(xLeft, yTop, xRight, yBot)
        val towerPath = Path().apply { addRect(towerRect) }

        // 2. Tower body fill + 3. Diagonal hatching
        drawRect(
            color = baseColor.copy(alpha = fillAlpha),
            topLeft = Offset(xLeft, yTop),
            size = Size(w, h),
        )
        drawDiagonalHatching(
            bounds = towerRect,
            clip = towerPath,
            color = baseColor.copy(alpha = hatchAlpha),
            spacingPx = 6.dp.toPx(),
        )
        // 4. Tower edge outline
        drawRect(
            color = baseColor.copy(alpha = edgeAlpha),
            topLeft = Offset(xLeft, yTop),
            size = Size(w, h),
            style = Stroke(width = 1f),
        )

        // 5. Anvil top indicator strip at EL
        val anvilExtend = min(w * 0.2f, 6.dp.toPx())
        drawRect(
            color = baseColor.copy(alpha = stripAlpha),
            topLeft = Offset(max(transform.plotLeft, xLeft - anvilExtend), yTop),
            size = Size(min(transform.plotRight - transform.plotLeft, w + anvilExtend * 2f), 4.dp.toPx()),
        )

        // 6. Convection label inside tower (moderate+ only — low towers don't warrant marking, matching Web)
        if (risk != "low" && risk != "marginal" && w > 18f) {
            val badgeLabel = when (risk) {
                "extreme" -> "+TS"
                "high", "severe" -> "CB"
                else -> "TCU"
            }
            val visTop = max(yTop, transform.plotTop)
            val visBase = min(yBot, transform.plotBottom)
            val cy = visTop + (visBase - visTop) * 0.25f
            drawPillLabel(
                text = badgeLabel,
                centerX = (xLeft + xRight) * 0.5f,
                topY = max(transform.plotTop + 2f, cy - 7.dp.toPx()),
                bgColor = baseColor.copy(alpha = 0.88f),
            )
        }
    }
}

// ============================================================================
// 5 & 6. Icing, Turbulence, Inversion & Surface Obscuration Bands
// ============================================================================

private data class BandZone(
    val baseFt: Double,
    val topFt: Double,
    val risk: String,
    /** Graded corridor icing (#1137): the server's opacity factor, null for full strength. */
    val shade: Double? = null,
)

private data class MatchedHazardBand(
    val points: MutableList<Triple<Double, Double, Double>>,
    var risk: String,
    /** Graded corridor icing (#1137): the most visible shade of the zones it matched. */
    var shade: Double? = null,
)

private fun riskPriority(risk: String): Int = when (risk.lowercase(Locale.US)) {
    "severe", "high", "extreme" -> 3
    "moderate" -> 2
    "light", "low", "marginal" -> 1
    else -> 0
}

private fun buildMatchedHazardBands(
    points: List<VizPoint>,
    extractZones: (VizPoint) -> List<BandZone>,
): List<MatchedHazardBand> {
    val completed = mutableListOf<MatchedHazardBand>()
    var active = mutableListOf<MatchedHazardBand>()

    for (i in points.indices) {
        val pt = points[i]
        val d = pt.distanceNm
        val prevD = if (i > 0) points[i - 1].distanceNm else d
        val zones = extractZones(pt).filter { it.topFt > it.baseFt && riskPriority(it.risk) > 0 }
        val usedIndices = mutableSetOf<Int>()
        val nextActive = mutableListOf<MatchedHazardBand>()

        for (band in active) {
            val last = band.points.last()
            var bestIdx = -1
            var bestOverlap = 0.0
            for (zIdx in zones.indices) {
                if (zIdx in usedIndices) continue
                val z = zones[zIdx]
                val overlap = min(last.third, z.topFt) - max(last.second, z.baseFt)
                if (overlap > -300.0 && overlap > bestOverlap - 300.0) {
                    bestOverlap = overlap
                    bestIdx = zIdx
                }
            }
            if (bestIdx >= 0) {
                usedIndices.add(bestIdx)
                val z = zones[bestIdx]
                band.points.add(Triple(d, z.baseFt, z.topFt))
                if (riskPriority(z.risk) > riskPriority(band.risk)) {
                    band.risk = z.risk
                }
                if (band.shade != null || z.shade != null) {
                    band.shade = corridorZoneShade(band.shade, z.shade)
                }
                nextActive.add(band)
            } else {
                val midD = (prevD + d) * 0.5
                val midAlt = (last.second + last.third) * 0.5
                band.points.add(Triple(midD, midAlt, midAlt))
                completed.add(band)
            }
        }

        for (zIdx in zones.indices) {
            if (zIdx in usedIndices) continue
            val z = zones[zIdx]
            val pts = mutableListOf<Triple<Double, Double, Double>>()
            if (i > 0) {
                val midD = (prevD + d) * 0.5
                val midAlt = (z.baseFt + z.topFt) * 0.5
                pts.add(Triple(midD, midAlt, midAlt))
            }
            pts.add(Triple(d, z.baseFt, z.topFt))
            if (i == points.lastIndex && pts.size == 1) {
                val prevMid = if (i > 0) (prevD + d) * 0.5 else max(0.0, d - 2.0)
                pts.add(0, Triple(prevMid, z.baseFt, z.topFt))
            }
            nextActive.add(MatchedHazardBand(points = pts, risk = z.risk, shade = z.shade))
        }

        active = nextActive
    }

    // Ensure single-point bands at route start have width
    for (band in active) {
        if (band.points.size == 1 && points.size > 1) {
            val first = band.points.first()
            val nextMid = (first.first + points[1].distanceNm) * 0.5
            band.points.add(Triple(nextMid, first.second, first.third))
        }
    }
    completed.addAll(active)
    return completed
}

private fun DrawScope.drawHazardBands(
    transform: CoordTransform,
    points: List<VizPoint>,
    extractZones: (VizPoint) -> List<BandZone>,
    colorForRisk: (String) -> Color,
    hatched: Boolean = false,
) {
    val bands = buildMatchedHazardBands(points, extractZones)
    for (band in bands) {
        if (band.points.size < 2) continue
        val fill = colorForRisk(band.risk).shaded(band.shade)
        if (fill.alpha <= 0.01f) continue

        val stepCount = max(14, band.points.size * 5)
        val topCurve = MonotoneCubicSpline.sampleCurve(
            band.points.map { it.first to it.third },
            stepCount = stepCount,
        )
        val baseCurve = MonotoneCubicSpline.sampleCurve(
            band.points.map { it.first to it.second },
            stepCount = stepCount,
        )

        val path = Path()
        var minX = Float.POSITIVE_INFINITY
        var maxX = Float.NEGATIVE_INFINITY
        var minY = Float.POSITIVE_INFINITY
        var maxY = Float.NEGATIVE_INFINITY

        topCurve.forEachIndexed { idx, (d, alt) ->
            val x = transform.distanceToX(d)
            val y = transform.altitudeToY(alt)
            minX = min(minX, x)
            maxX = max(maxX, x)
            minY = min(minY, y)
            maxY = max(maxY, y)
            if (idx == 0) path.moveTo(x, y) else path.lineTo(x, y)
        }
        for (idx in baseCurve.indices.reversed()) {
            val (d, alt) = baseCurve[idx]
            val x = transform.distanceToX(d)
            val y = transform.altitudeToY(alt)
            minX = min(minX, x)
            maxX = max(maxX, x)
            minY = min(minY, y)
            maxY = max(maxY, y)
            path.lineTo(x, y)
        }
        path.close()

        drawPath(path = path, color = fill)
        if (hatched && maxX > minX && maxY > minY) {
            drawDiagonalHatching(
                bounds = Rect(minX, minY, maxX, maxY),
                clip = path,
                color = fill.copy(alpha = min(1f, fill.alpha + 0.25f)),
                spacingPx = 6.dp.toPx(),
            )
        }
        drawPath(
            path = path,
            color = fill.copy(alpha = min(1f, fill.alpha + 0.25f)),
            style = Stroke(width = 1f),
        )
    }
}

private fun DrawScope.drawInversionBands(
    transform: CoordTransform,
    points: List<VizPoint>,
    theme: CrossSectionTheme,
) {
    for (i in points.indices) {
        val pt = points[i]
        if (pt.inversionLayers.isEmpty()) continue
        val xLeft = if (i == 0) {
            transform.plotLeft
        } else {
            transform.distanceToX((points[i - 1].distanceNm + pt.distanceNm) * 0.5)
        }
        val xRight = if (i == points.lastIndex) {
            transform.plotRight
        } else {
            transform.distanceToX((pt.distanceNm + points[i + 1].distanceNm) * 0.5)
        }
        val w = max(2f, xRight - xLeft)
        for (inv in pt.inversionLayers) {
            if (inv.topFt <= inv.baseFt) continue
            val color = ColorScales.inversionColor(inv.strengthC, theme.id)
            val yTop = transform.altitudeToY(inv.topFt)
            val yBot = transform.altitudeToY(inv.baseFt)
            drawRect(
                color = color,
                topLeft = Offset(xLeft, yTop),
                size = Size(w, max(2f, yBot - yTop)),
            )
        }
    }
}

private fun DrawScope.drawSurfaceObscurationBands(
    transform: CoordTransform,
    points: List<VizPoint>,
) {
    for (i in points.indices) {
        val pt = points[i]
        val visM = pt.visibilityMeters
        val ceilAgl = pt.soundingCeilingFt?.let { it - pt.terrainElevationFt }
            ?: pt.nwpCeilingFt?.let { it - pt.terrainElevationFt }

        val isLifr = (visM != null && visM < 1600.0) || (ceilAgl != null && ceilAgl < 500.0)
        val isIfr = (visM != null && visM < 5000.0) || (ceilAgl != null && ceilAgl < 1000.0)
        if (!isLifr && !isIfr) continue

        val xLeft = if (i == 0) {
            transform.plotLeft
        } else {
            transform.distanceToX((points[i - 1].distanceNm + pt.distanceNm) * 0.5)
        }
        val xRight = if (i == points.lastIndex) {
            transform.plotRight
        } else {
            transform.distanceToX((pt.distanceNm + points[i + 1].distanceNm) * 0.5)
        }
        val yTop = transform.altitudeToY(pt.terrainElevationFt + 900.0)
        val yBot = transform.altitudeToY(pt.terrainElevationFt)
        val bandColor = if (isLifr) Color(0x88D946EF) else Color(0x77EF4444)
        val rect = Rect(xLeft, yTop, xRight, max(yTop + 3f, yBot))
        val path = Path().apply { addRect(rect) }
        drawRect(
            color = bandColor,
            topLeft = rect.topLeft,
            size = rect.size,
        )
        drawDiagonalHatching(
            bounds = rect,
            clip = path,
            color = bandColor.copy(alpha = 0.9f),
            spacingPx = 5.dp.toPx(),
        )
    }
}

// ============================================================================
// 7. Terrain Fill & Ridge Stroke
// ============================================================================

private fun DrawScope.drawTerrainLayer(
    transform: CoordTransform,
    vizData: VizRouteData,
    theme: CrossSectionTheme,
) {
    val rawTerrain: List<Pair<Double, Double>> = if (vizData.terrainProfile.isNotEmpty()) {
        vizData.terrainProfile.map { it.distanceNm to it.elevationFt }
    } else {
        vizData.points.map { it.distanceNm to it.terrainElevationFt }
    }
    if (rawTerrain.size < 2) return

    val fillPath = Path()
    val ridgePath = Path()
    var minRidgeY = transform.plotBottom

    rawTerrain.forEachIndexed { idx, (d, elevFt) ->
        val x = transform.distanceToX(d)
        val y = transform.altitudeToY(elevFt.coerceAtLeast(0.0))
        minRidgeY = min(minRidgeY, y)
        if (idx == 0) {
            fillPath.moveTo(x, transform.plotBottom)
            fillPath.lineTo(x, y)
            ridgePath.moveTo(x, y)
        } else {
            fillPath.lineTo(x, y)
            ridgePath.lineTo(x, y)
        }
    }
    val lastX = transform.distanceToX(rawTerrain.last().first)
    fillPath.lineTo(lastX, transform.plotBottom)
    fillPath.close()

    val terrainBrush = Brush.verticalGradient(
        colors = listOf(Color(theme.terrainFillTopColor), Color(theme.terrainFillBottomColor)),
        startY = min(minRidgeY, transform.plotBottom - 10f),
        endY = transform.plotBottom,
    )
    drawPath(path = fillPath, brush = terrainBrush)
    drawPath(
        path = ridgePath,
        color = Color(theme.terrainStrokeColor),
        style = Stroke(width = 1.8f, join = StrokeJoin.Round),
    )
}

// ============================================================================
// 6c. Observed radar heights (#1093)
// ============================================================================

/** Web `echoColor` (observed-surface.ts), the NWS VIP ramp. */
private fun radarEchoColor(dbz: Int): Color = when {
    dbz >= 50 -> Color(0xFFBE3CBE)
    dbz >= 46 -> Color(0xFFE13C3C)
    dbz >= 41 -> Color(0xFFF08C28)
    dbz >= 30 -> Color(0xFFF0D23C)
    dbz >= 18 -> Color(0xFF3CBE5A)
    else -> Color(0xFF5AA0DC)
}

/**
 * SYNC: port of web/ts/visualization/cross-section/layers/observed-radar.ts.
 * Draws the server's grid only. Three states: echo in the VIP colours, clear
 * left empty, not seen as a grey wash with a sparse hatch (never clear air).
 * Dashed 18 dBZ echo top, solid 45 dBZ core top, a caret where nothing is
 * seen above the top. An echo top is never a cloud top.
 */
private fun DrawScope.drawObservedRadarLayer(
    transform: CoordTransform,
    profile: VizRadarProfile,
) {
    val notSeenColor = Color(0xFF96A0AF)
    val notSeen = Path()
    var anyNotSeen = false
    profile.cells.forEachIndexed { i, col ->
        val (d0, d1) = RadarProfileRules.columnEdges(profile, i)
        val x0 = transform.distanceToX(d0)
        val width = max(1f, transform.distanceToX(d1) - x0 + 0.5f)
        val age = profile.columnAgeMinutes.getOrNull(i)
        val alpha = if (age != null && age > RadarProfileRules.STALE_AFTER_MIN) 0.35f else 0.7f
        var r = 0
        while (r < col.size) {
            val code = col[r]
            var end = r + 1
            while (end < col.size && col[end] == code) end++
            val yTop = transform.altitudeToY(end * profile.altStepFt)
            val yBottom = transform.altitudeToY(r * profile.altStepFt)
            if (code == ObservedRadarProfile.RADAR_NOT_SEEN) {
                notSeen.addRect(Rect(x0, yTop, x0 + width, yBottom))
                anyNotSeen = true
            } else if (code >= RadarProfileRules.DRAW_MIN_DBZ) {
                drawRect(
                    color = radarEchoColor(code).copy(alpha = alpha),
                    topLeft = Offset(x0, yTop),
                    size = Size(width, yBottom - yTop),
                )
            }
            r = end
        }
    }
    if (anyNotSeen) {
        drawPath(notSeen, color = notSeenColor.copy(alpha = 0.1f))
        drawDiagonalHatching(
            bounds = Rect(transform.plotLeft, transform.plotTop, transform.plotRight, transform.plotBottom),
            clip = notSeen,
            color = notSeenColor.copy(alpha = 0.35f),
            spacingPx = 14.dp.toPx(),
        )
    }
    drawRadarTopLine(transform, profile, profile.echoTopFt, profile.echoTopCapped, Color(0xFF374151), dashed = true)
    drawRadarTopLine(transform, profile, profile.coreTopFt, profile.coreTopCapped, Color(0xFF9D174D), dashed = false)
    drawPillLabelRightAligned(
        text = RadarProfileRules.badgeText(profile.validTime, profile.ageMinutes),
        rightX = transform.plotRight - 4f,
        topY = transform.plotTop + 4f,
        bgColor = Color(0xCC374151),
    )
}

private fun DrawScope.drawRadarTopLine(
    transform: CoordTransform,
    profile: VizRadarProfile,
    tops: List<Int?>,
    capped: List<Boolean>,
    color: Color,
    dashed: Boolean,
) {
    val line = Path()
    var drawing = false
    tops.forEachIndexed { i, top ->
        if (top == null) { drawing = false; return@forEachIndexed }
        val (d0, d1) = RadarProfileRules.columnEdges(profile, i)
        val y = transform.altitudeToY(top.toDouble())
        val x0 = transform.distanceToX(d0)
        if (drawing) line.lineTo(x0, y) else line.moveTo(x0, y)
        line.lineTo(transform.distanceToX(d1), y)
        drawing = true
    }
    drawPath(
        line,
        color = color,
        style = Stroke(
            width = 1.6.dp.toPx(),
            pathEffect = if (dashed) PathEffect.dashPathEffect(floatArrayOf(5.dp.toPx(), 3.dp.toPx())) else null,
        ),
    )
    val caret = 4.dp.toPx()
    for (i in RadarProfileRules.caretColumns(tops, capped)) {
        val x = transform.distanceToX(profile.distancesNm[i])
        val y = transform.altitudeToY(tops[i]!!.toDouble()) - 2f
        val path = Path().apply {
            moveTo(x - caret, y)
            lineTo(x, y - caret)
            lineTo(x + caret, y)
        }
        drawPath(path, color = color, style = Stroke(width = 1.6.dp.toPx()))
    }
}

// ============================================================================
// 8. Current Conditions (METAR columns + SIGMET hatched boxes) & Front Markers
// ============================================================================

private fun DrawScope.drawCurrentConditionsLayer(
    transform: CoordTransform,
    conditions: VizCurrentConditions,
) {
    // SIGMET hatched boxes
    for (sigmet in conditions.sigmets) {
        val midNm = (sigmet.startDistanceNm + sigmet.endDistanceNm) * 0.5
        val spanNm = max(5.0, sigmet.endDistanceNm - sigmet.startDistanceNm)
        val xLeft = transform.distanceToX(midNm - spanNm * 0.5)
        val xRight = transform.distanceToX(midNm + spanNm * 0.5)
        val yTop = transform.altitudeToY(sigmet.topFt)
        val yBot = transform.altitudeToY(sigmet.baseFt)
        if (xRight <= xLeft || yBot <= yTop) continue

        val rect = Rect(xLeft, yTop, xRight, yBot)
        val clip = Path().apply { addRect(rect) }
        val sigColor = Color(0xFFEF4444)

        drawRect(
            color = sigColor.copy(alpha = 0.16f),
            topLeft = rect.topLeft,
            size = rect.size,
        )
        drawDiagonalHatching(
            bounds = rect,
            clip = clip,
            color = sigColor.copy(alpha = 0.55f),
            spacingPx = 8.dp.toPx(),
        )
        drawRect(
            color = sigColor.copy(alpha = 0.85f),
            topLeft = rect.topLeft,
            size = rect.size,
            style = Stroke(
                width = 1.3f,
                pathEffect = PathEffect.dashPathEffect(floatArrayOf(6f, 4f), 0f),
            ),
        )
        drawPillLabel(
            text = sigmet.hazard.uppercase(Locale.US),
            centerX = (xLeft + xRight) * 0.5f,
            topY = max(transform.plotTop + 2f, yTop + 3f),
            bgColor = sigColor.copy(alpha = 0.9f),
        )
    }

    // METAR columns (#1139): ±2 NM, 5,000 ft above the airport's ground, outlined
    // in the flight-category colour with no fill. Inside, one grey band per
    // reported layer from its base fading upwards, denser FEW < SCT < BKN < OVC;
    // VV fills from the surface to the vertical visibility. Nothing above the column.
    for (airport in conditions.airports) {
        val xCenter = transform.distanceToX(airport.distanceNm)
        val xLeft = transform.distanceToX(airport.distanceNm - MetarColumnRules.COLUMN_HALF_WIDTH_NM)
        val xRight = transform.distanceToX(airport.distanceNm + MetarColumnRules.COLUMN_HALF_WIDTH_NM)
        val colW = max(6f, xRight - xLeft)
        val x0 = xCenter - colW * 0.5f
        val yBase = transform.altitudeToY(airport.baseFt)
        val yTop = transform.altitudeToY(airport.baseFt + MetarColumnRules.COLUMN_HEIGHT_FT)
        val catColor = ColorScales.flightCategoryColor(airport.flightCategory)
        val grey = Color(MetarColumnRules.CLOUD_GREY_ARGB)

        for (band in MetarColumnRules.bands(airport)) {
            val yLo = transform.altitudeToY(band.loFt)
            val yHi = transform.altitudeToY(band.hiFt)
            if (yLo <= yHi) continue
            if (band.fade) {
                val yFadeEnd = transform.altitudeToY(band.loFt + MetarColumnRules.FADE_FT)
                drawRect(
                    brush = Brush.verticalGradient(
                        colors = listOf(grey.copy(alpha = band.alpha.toFloat()), grey.copy(alpha = 0f)),
                        startY = yLo,
                        endY = yFadeEnd,
                    ),
                    topLeft = Offset(x0, yHi),
                    size = Size(colW, yLo - yHi),
                )
            } else {
                drawRect(grey.copy(alpha = band.alpha.toFloat()), Offset(x0, yHi), Size(colW, yLo - yHi))
            }
        }
        drawRect(
            color = catColor,
            topLeft = Offset(x0, yTop),
            size = Size(colW, max(4f, yBase - yTop)),
            style = Stroke(width = 2f),
        )
        drawPillLabel(
            text = "${airport.icao} ${airport.flightCategory}",
            centerX = xCenter,
            topY = max(transform.plotTop + 4f, yTop - 12f),
            bgColor = catColor.copy(alpha = 0.88f),
        )
    }
}

// ============================================================================
// Observed satellite cloud tops & observed radar + lightning strip (#574, #1139)
// ============================================================================

/** Age badges stack under the radar-heights badge: each source keeps its own age. */
private fun DrawScope.drawObservedBadge(transform: CoordTransform, text: String, row: Int) {
    drawPillLabelRightAligned(
        text = text,
        rightX = transform.plotRight - 4f,
        topY = transform.plotTop + 20.dp.toPx() + row * 15.dp.toPx(),
        bgColor = Color(0xCC374151),
    )
}

/** Hatched mark: "the sensor does not look here", never the same as a gap (which reads clear). */
private fun DrawScope.drawNoCoverageHatch(x0: Float, width: Float, yTop: Float, heightPx: Float, color: Color) {
    var offset = 0f
    while (offset < width) {
        drawLine(color, Offset(x0 + offset, yTop + heightPx), Offset(x0 + offset + 3f, yTop), strokeWidth = 1f)
        offset += 4f
    }
}

/**
 * SYNC: port of web `layers/observed-tops.ts` / iOS `ObservedTopsLayer.swift`.
 * Per route point, each significant 10-FL band of satellite cloud tops drawn as
 * ruled ticks (a tally, not a solid layer), short hatching under each deck's
 * base (cloud continues below, unseen), a solid cap at the highest top, an
 * off-scale box with an arrow when that top is above the chart, and a hatched
 * mark at the top where the retrieval could not answer.
 */
private fun DrawScope.drawObservedTopsLayer(
    transform: CoordTransform,
    observed: VizObserved,
    theme: CrossSectionTheme,
) {
    val tops = observed.cloudTops ?: return
    val light = theme.id == "light"
    val capColor = if (light) Color(0xFF1F2937) else Color(0xFFE8EEF8)
    val capMultiColor = if (light) Color(0xFFB45309) else Color(0xFFF0A94C)
    val hatchColor = if (light) Color(0x99465F82) else Color(0x8CBED2EB)
    val noCoverage = if (light) Color(0xCC6B7280) else Color(0xBF96A0AF)
    val ceilingFt = transform.yToAltitude(transform.plotTop)

    for (point in ObservedLayerRules.drawableTopsPoints(observed)) {
        val x0 = transform.distanceToX(point.distanceNm - ObservedLayerRules.MARK_HALF_WIDTH_NM)
        val x1 = transform.distanceToX(point.distanceNm + ObservedLayerRules.MARK_HALF_WIDTH_NM)
        val width = max(2f, x1 - x0)
        if (point.topsNoCoverage) {
            drawNoCoverageHatch(x0, width, transform.plotTop + 6f, 6f, noCoverage)
            continue
        }
        val bins = ObservedLayerRules.significantBins(point)
        val peak = max(bins.maxOfOrNull { it.fraction } ?: 0.0, Double.MIN_VALUE)
        for (run in ObservedLayerRules.bandRuns(bins)) {
            for (bin in run) {
                val yLo = transform.altitudeToY(bin.loFt)
                if (yLo < transform.plotTop) continue
                val top = max(transform.altitudeToY(bin.hiFt), transform.plotTop)
                val height = max(1.5f, yLo - top)
                val share = (bin.fraction / peak).toFloat()
                val color = Color(ObservedLayerRules.shareColorArgb(bin.fraction, light))
                // Rule density as well as colour carries the share.
                val spacing = max(0.5f, 7f - (7f - 2.5f) * share)
                var y = top + 0.5f
                do {
                    drawLine(color.copy(alpha = 0.85f), Offset(x0, y), Offset(x0 + width, y), strokeWidth = 1f)
                    y += spacing
                } while (y < top + height)
                drawRect(color.copy(alpha = 0.51f), Offset(x0, top), Size(width, height), style = Stroke(1f))
            }
            // Only under the base of the deck: the one edge where cloud continues
            // down into air the satellite cannot see.
            val base = ObservedLayerRules.deckBase(run) ?: continue
            val yBase = transform.altitudeToY(base.loFt)
            if (yBase >= transform.plotTop) {
                var offset = 0f
                while (offset < width) {
                    drawLine(
                        hatchColor.copy(alpha = hatchColor.alpha * 0.45f),
                        Offset(x0 + offset, yBase),
                        Offset(x0 + offset - 4.5f, yBase + 9f),
                        strokeWidth = 1f,
                    )
                    offset += 4f
                }
            }
        }
        val highestFt = point.topsHighestFt ?: continue
        val cap = if (point.topsMultiLayerFraction > 0.1) capMultiColor else capColor
        val yTop = transform.altitudeToY(highestFt)
        if (yTop >= transform.plotTop) {
            drawLine(cap, Offset(x0, yTop), Offset(x1, yTop), strokeWidth = 2f)
            continue
        }
        // Off-scale: a fixed-height box at the chart ceiling, coloured by the share of
        // the sky whose tops are above it; the badge carries the number.
        val aboveShare = point.topsBins.filter { it.loFt >= ceilingFt }.sumOf { it.fraction }
        val boxColor = if (aboveShare > 0) Color(ObservedLayerRules.shareColorArgb(aboveShare, light)) else cap
        val yBox = transform.plotTop + 1f
        val boxH = 14f
        drawRect(boxColor, Offset(x0, yBox), Size(width, boxH), style = Stroke(1f))
        clipRect(left = x0, top = yBox, right = x0 + width, bottom = yBox + boxH) {
            var sx = x0
            while (sx < x0 + width + boxH) {
                drawLine(boxColor.copy(alpha = 0.5f), Offset(sx, yBox), Offset(sx - boxH, yBox + boxH), strokeWidth = 1f)
                sx += 4f
            }
        }
        val cx = (x0 + x1) / 2f
        drawPath(
            Path().apply {
                moveTo(cx, yBox + 2f)
                lineTo(cx - 4f, yBox + 6f)
                lineTo(cx + 4f, yBox + 6f)
                close()
            },
            color = cap,
        )
    }

    val highest = ObservedLayerRules.highestTopFt(observed)
    val suffix = if (highest != null && transform.altitudeToY(highest) < transform.plotTop) {
        " · tops to ${ObservedLayerRules.flLabel(highest)}"
    } else ""
    drawObservedBadge(transform, ObservedLayerRules.ageText(tops) + suffix, row = 0)
}

/**
 * SYNC: port of web `layers/observed-surface.ts` / iOS `ObservedSurfaceLayer.swift`.
 * A thin strip on the terrain line, coloured by the peak echo on the VIP ramp
 * (hatched where the radar does not see), and violet lightning ticks above it.
 */
private fun DrawScope.drawObservedSurfaceLayer(
    transform: CoordTransform,
    observed: VizObserved,
    terrain: List<VizTerrainPoint>,
    theme: CrossSectionTheme,
) {
    if (observed.reflectivity == null && observed.lightning == null) return
    val stripPx = 10f
    val noCoverage = if (theme.id == "light") Color(0xCC6B7280) else Color(0xBF96A0AF)
    val flashColor = Color(0xFF7C3AED)
    for (point in observed.points) {
        val x0 = transform.distanceToX(point.distanceNm - ObservedLayerRules.MARK_HALF_WIDTH_NM)
        val x1 = transform.distanceToX(point.distanceNm + ObservedLayerRules.MARK_HALF_WIDTH_NM)
        val width = max(2f, x1 - x0)
        val yBase = transform.altitudeToY(VizDataExtractor.interpolateTerrainElevation(terrain, point.distanceNm))
        if (point.radarNoCoverage) {
            drawNoCoverageHatch(x0, width, yBase - stripPx, stripPx, noCoverage)
        } else {
            point.dbz?.let { dbz ->
                drawRect(
                    Color(ObservedLayerRules.echoColorArgb(dbz)).copy(alpha = 0.75f),
                    Offset(x0, yBase - stripPx),
                    Size(width, stripPx),
                )
            }
        }
        val ticks = ObservedLayerRules.flashTickCount(point.flashCount)
        if (ticks > 0) {
            val cx = transform.distanceToX(point.distanceNm)
            val yTop = yBase - stripPx - 3f
            for (i in 0 until ticks) {
                val x = cx + (i - (ticks - 1) / 2f) * 3f
                drawLine(flashColor, Offset(x, yTop), Offset(x, yTop - 9f), strokeWidth = 1.6f)
            }
        }
    }
    val source = observed.reflectivity ?: observed.lightning ?: return
    drawObservedBadge(transform, ObservedLayerRules.ageText(source), row = if (observed.cloudTops != null) 1 else 0)
}

/** Pressure level → representative MSL altitude (ft), matching the backend
 *  `_LEVEL_FT` in `tasks/fronts.py`. */
private val FRONT_LEVEL_FT = mapOf(925 to 2_500.0, 850 to 5_000.0, 700 to 10_000.0)

private const val KM_PER_NM = 1.852

/** Surface-analysis convention (web `FRONT_KIND_COLOR`). */
private fun frontKindColor(kind: String): Color = when (kind) {
    "cold" -> Color(0xFF2563EBL)
    "warm" -> Color(0xFFDC2626L)
    else -> Color(0xFF7C3AEDL)
}

/** Line weight by intensity (web `FRONT_INTENSITY_WEIGHT`), in dp. */
private fun frontIntensityWeight(intensity: String): Float = when (intensity) {
    "classical" -> 3f
    "sharp" -> 4.5f
    else -> 2f
}

/**
 * Air-mass boundaries (experimental Hewson fronts, #196): one slanted line per
 * chain the server linked across 925/850/700 hPa, tilting back over the cold
 * air with height. Colour = kind, weight = intensity, opacity = depth (a
 * single-level chain is a faint dashed vertical). Node dots per level, a
 * triangle under a convective node, and a kind-initial chip on top. Packs built
 * before vertical linking have no chains and draw nothing.
 *
 * SYNC: `web/ts/visualization/cross-section/layers/fronts-markers.ts`, iOS
 * `FrontsMarkersLayer.swift`.
 */
private fun DrawScope.drawFrontMarkersLayer(
    transform: CoordTransform,
    chains: List<FrontChain>,
) {
    val yTop = transform.plotTop
    val yBottom = transform.plotBottom
    for (chain in chains) {
        val pts = chain.nodes.map {
            Offset(
                transform.distanceToX(it.distanceKm / KM_PER_NM),
                transform.altitudeToY(FRONT_LEVEL_FT[it.levelHpa] ?: 5_000.0),
            )
        }
        if (pts.isEmpty()) continue
        val color = frontKindColor(chain.kind)
        val alpha = if (chain.nLevels >= 2) 0.95f else 0.5f
        val strokeW = (chain.nodes.maxOfOrNull { frontIntensityWeight(it.intensity) } ?: 2f).dp.toPx()
        val dash = PathEffect.dashPathEffect(floatArrayOf(5.dp.toPx(), 5.dp.toPx()), 0f)
        val first = pts.first()
        val last = pts.last()

        if (pts.size == 1) {
            drawLine(
                color = color.copy(alpha = alpha),
                start = Offset(first.x, yTop),
                end = Offset(first.x, yBottom),
                strokeWidth = strokeW,
                pathEffect = dash,
            )
        } else {
            // Dashed extrapolation past the outermost levels, along the end
            // segments' slopes so the dash meets the solid without a kink.
            val topX = extendFrontTo(pts[pts.size - 2], last, yTop)
            val botX = extendFrontTo(pts[1], first, yBottom)
            val faint = color.copy(alpha = alpha * 0.5f)
            drawLine(faint, Offset(topX, yTop), last, strokeWidth = strokeW, pathEffect = dash)
            drawLine(faint, first, Offset(botX, yBottom), strokeWidth = strokeW, pathEffect = dash)
            val path = Path().apply {
                moveTo(first.x, first.y)
                for (i in 1 until pts.size) lineTo(pts[i].x, pts[i].y)
            }
            drawPath(path, color.copy(alpha = alpha), style = Stroke(width = strokeW, join = StrokeJoin.Round))
        }

        val solid = color.copy(alpha = alpha)
        pts.forEachIndexed { i, p ->
            drawCircle(solid, radius = 3.dp.toPx(), center = p)
            if (chain.nodes[i].coLocation == "convective") {
                val ty = p.y + 5.dp.toPx()
                val half = 5.dp.toPx()
                val tri = Path().apply {
                    moveTo(p.x, ty)
                    lineTo(p.x - half, ty + 8.dp.toPx())
                    lineTo(p.x + half, ty + 8.dp.toPx())
                    close()
                }
                drawPath(tri, solid)
            }
        }

        val label = when (chain.kind) {
            "cold" -> "C"
            "warm" -> "W"
            else -> "Q"
        }
        val chipTop = if (pts.size == 1) yTop + 3f else max(yTop + 3f, last.y - 13.dp.toPx() - 4.dp.toPx())
        drawPillLabel(text = label, centerX = last.x, topY = chipTop, bgColor = color.copy(alpha = 0.92f))
    }
}

/** The x where the line through [a] and [b] meets [yEdge]; `b.x` when flat. */
private fun extendFrontTo(a: Offset, b: Offset, yEdge: Float): Float {
    val dy = b.y - a.y
    if (abs(dy) < 1e-6f) return b.x
    val t = (yEdge - a.y) / dy
    return a.x + t * (b.x - a.x)
}

// ============================================================================
// 9. Smooth Monotone Cubic Spline Altitude Lines
// ============================================================================

private fun DrawScope.drawAltitudeLinesLayer(
    transform: CoordTransform,
    vizData: VizRouteData,
    effectiveLayers: Map<String, Boolean>,
    theme: CrossSectionTheme,
) {
    val points = vizData.points
    if (points.isEmpty()) return

    // Temperature lines
    if (isLayerOn(effectiveLayers, "freezing-level", "freezing")) {
        drawSmoothAltitudeLine(
            transform = transform,
            points = points,
            extractAlt = { it.altitudeLines.freezingLevelFt },
            color = Color(theme.freezingLineColor),
            strokeWidth = 2.0f,
            dashPattern = floatArrayOf(8f, 4f),
            label = "0°C",
        )
    }
    if (isLayerOn(effectiveLayers, "minus-10c", "minus-10")) {
        drawSmoothAltitudeLine(
            transform = transform,
            points = points,
            extractAlt = { it.altitudeLines.minus10cLevelFt },
            color = Color(theme.minus10LineColor),
            strokeWidth = 1.7f,
            dashPattern = floatArrayOf(6f, 4f),
            label = "-10°C",
        )
    }
    if (isLayerOn(effectiveLayers, "minus-20c", "minus-20")) {
        drawSmoothAltitudeLine(
            transform = transform,
            points = points,
            extractAlt = { it.altitudeLines.minus20cLevelFt },
            color = Color(theme.minus20LineColor),
            strokeWidth = 1.7f,
            dashPattern = floatArrayOf(4f, 4f),
            label = "-20°C",
        )
    }

    // Stability lines
    if (isLayerOn(effectiveLayers, "lcl")) {
        drawSmoothAltitudeLine(
            transform = transform,
            points = points,
            extractAlt = { it.altitudeLines.lclFt },
            color = Color(theme.lclLineColor),
            strokeWidth = 1.6f,
            dashPattern = floatArrayOf(2f, 4f),
            label = "LCL",
        )
    }
    if (isLayerOn(effectiveLayers, "lfc")) {
        drawSmoothAltitudeLine(
            transform = transform,
            points = points,
            extractAlt = { it.altitudeLines.lfcFt },
            color = Color(theme.lfcLineColor),
            strokeWidth = 1.6f,
            dashPattern = floatArrayOf(6f, 4f),
            label = "LFC",
        )
    }
    if (isLayerOn(effectiveLayers, "el")) {
        drawSmoothAltitudeLine(
            transform = transform,
            points = points,
            extractAlt = { it.altitudeLines.elFt },
            color = Color(theme.elLineColor),
            strokeWidth = 1.6f,
            dashPattern = floatArrayOf(9f, 3f, 2f, 3f),
            label = "EL",
        )
    }
    if (isLayerOn(effectiveLayers, "ceiling")) {
        drawSmoothAltitudeLine(
            transform = transform,
            points = points,
            extractAlt = { it.soundingCeilingFt },
            color = Color(theme.ceilingLineColor),
            strokeWidth = 1.6f,
            dashPattern = floatArrayOf(5f, 4f),
            label = "Ceil DD",
        )
    }
    if (isLayerOn(effectiveLayers, "ceiling-nwp")) {
        drawSmoothAltitudeLine(
            transform = transform,
            points = points,
            extractAlt = { it.nwpCeilingFt },
            color = Color(theme.ceilingLineColor),
            strokeWidth = 1.6f,
            dashPattern = floatArrayOf(8f, 3f),
            label = "Ceil NWP",
        )
    }

    // Reference lines: Cruise Altitude & Flight Ceiling (labels left-aligned inside plotLeft + 6dp, matching Web reference-lines.ts)
    val pillHeightPx = 15.dp.toPx()
    val showCeiling = isLayerOn(effectiveLayers, "flight-ceiling", "reference-lines", "cruise") &&
        vizData.flightCeilingFt > 0.0 && vizData.flightCeilingFt < vizData.maxAltitudeFt - 200.0
    if (isLayerOn(effectiveLayers, "cruise-altitude", "cruise", "reference-lines", defaultOn = true)) {
        val cruiseY = transform.altitudeToY(vizData.cruiseAltitudeFt)
        // Both pills sit above their line at the same x; when the ceiling is
        // within a pill height of cruise, drop the cruise pill below its line.
        val ceilingCollides = showCeiling &&
            abs(cruiseY - transform.altitudeToY(vizData.flightCeilingFt)) < pillHeightPx + 2.dp.toPx()
        val cruiseTopY = if (ceilingCollides) cruiseY + 2.dp.toPx() else cruiseY - pillHeightPx
        val cruiseColor = Color(theme.cruiseLineColor)
        val cruiseDash = PathEffect.dashPathEffect(floatArrayOf(10f, 5f), 0f)
        val cruiseLabel = "Cruise ${String.format(Locale.US, "%,d", vizData.cruiseAltitudeFt.roundToInt())} ft"
        val flightPath = vizData.flightPath
        if (flightPath != null) {
            // The line follows the climb and descent (#1005), labelled at the top of climb.
            val line = Path()
            flightPath.forEachIndexed { index, point ->
                val x = transform.distanceToX(point.distanceNm)
                val y = transform.altitudeToY(point.altitudeFt)
                if (index == 0) line.moveTo(x, y) else line.lineTo(x, y)
            }
            drawPath(path = line, color = cruiseColor, style = Stroke(width = 2.0f, pathEffect = cruiseDash))
            val top = FlightPathDisplay.labelPoint(flightPath, vizData.cruiseAltitudeFt)
            val topY = transform.altitudeToY(top.altitudeFt)
            val labelTopY = if (ceilingCollides) topY + 2.dp.toPx() else topY - pillHeightPx
            drawPillLabelLeftAligned(
                text = cruiseLabel,
                leftX = (transform.distanceToX(top.distanceNm) + 4.dp.toPx())
                    .coerceAtMost(transform.plotRight - pillLabelWidth(cruiseLabel))
                    .coerceAtLeast(transform.plotLeft),
                topY = labelTopY.coerceIn(transform.plotTop + 2f, transform.plotBottom - pillHeightPx),
                bgColor = Color(0xCC0F172A),
                textColor = Color.White,
            )
        } else {
            drawLine(
                color = cruiseColor,
                start = Offset(transform.plotLeft, cruiseY),
                end = Offset(transform.plotRight, cruiseY),
                strokeWidth = 2.0f,
                pathEffect = cruiseDash,
            )
            drawPillLabelLeftAligned(
                text = cruiseLabel,
                leftX = transform.plotLeft + 6.dp.toPx(),
                topY = cruiseTopY.coerceIn(transform.plotTop + 2f, transform.plotBottom - pillHeightPx),
                bgColor = Color(0xCC0F172A),
                textColor = Color.White,
            )
        }
    }

    if (showCeiling) {
        val ceilY = transform.altitudeToY(vizData.flightCeilingFt)
        val ceilColor = Color(0xFF94A3B8)
        drawLine(
            color = ceilColor.copy(alpha = 0.85f),
            start = Offset(transform.plotLeft, ceilY),
            end = Offset(transform.plotRight, ceilY),
            strokeWidth = 1.5f,
            pathEffect = PathEffect.dashPathEffect(floatArrayOf(6f, 5f), 0f),
        )
        val ceilLabel = "Flight ceiling ${String.format(Locale.US, "%,d", vizData.flightCeilingFt.roundToInt())} ft"
        drawPillLabelLeftAligned(
            text = ceilLabel,
            leftX = transform.plotLeft + 6.dp.toPx(),
            topY = (ceilY - pillHeightPx).coerceIn(transform.plotTop + 2f, transform.plotBottom - pillHeightPx),
            bgColor = Color(0xCC0F172A),
            textColor = ceilColor,
        )
    }
}

private fun DrawScope.drawSmoothAltitudeLine(
    transform: CoordTransform,
    points: List<VizPoint>,
    extractAlt: (VizPoint) -> Double?,
    color: Color,
    strokeWidth: Float,
    dashPattern: FloatArray,
    label: String,
) {
    val runs = mutableListOf<MutableList<Pair<Double, Double>>>()
    var currentRun = mutableListOf<Pair<Double, Double>>()

    for (pt in points) {
        val alt = extractAlt(pt)
        if (alt != null && alt.isFinite()) {
            currentRun.add(pt.distanceNm to alt)
        } else if (currentRun.isNotEmpty()) {
            runs.add(currentRun)
            currentRun = mutableListOf()
        }
    }
    if (currentRun.isNotEmpty()) {
        runs.add(currentRun)
    }

    var lastPointOffset: Offset? = null

    for (run in runs) {
        if (run.size == 1) {
            val (d, alt) = run.first()
            val offset = Offset(transform.distanceToX(d), transform.altitudeToY(alt))
            drawCircle(color = color, radius = 2.5f, center = offset)
            lastPointOffset = offset
        } else if (run.size >= 2) {
            val sampled = MonotoneCubicSpline.sampleCurve(
                points = run,
                stepCount = max(20, run.size * 5),
            )
            val path = Path()
            sampled.forEachIndexed { idx, (d, alt) ->
                val x = transform.distanceToX(d)
                val y = transform.altitudeToY(alt)
                if (idx == 0) path.moveTo(x, y) else path.lineTo(x, y)
                if (idx == sampled.lastIndex) {
                    lastPointOffset = Offset(x, y)
                }
            }
            drawPath(
                path = path,
                color = color,
                style = Stroke(
                    width = strokeWidth,
                    cap = StrokeCap.Round,
                    join = StrokeJoin.Round,
                    pathEffect = PathEffect.dashPathEffect(dashPattern, 0f),
                ),
            )
        }
    }

    lastPointOffset?.let { endOffset ->
        drawPillLabelRightAligned(
            text = label,
            rightX = (endOffset.x - 4.dp.toPx()).coerceIn(transform.plotLeft + 36.dp.toPx(), transform.plotRight - 4.dp.toPx()),
            topY = (endOffset.y - 14.dp.toPx()).coerceIn(transform.plotTop + 2f, transform.plotBottom - 15.dp.toPx()),
            bgColor = Color(0xCC0F172A),
            textColor = color,
        )
    }
}

// ============================================================================
// 10. Advisory Highlight Scrim + Cutout Windows + 6dp Bottom Verdict Ribbon
// ============================================================================

private fun DrawScope.drawAdvisoryHighlightRegions(
    transform: CoordTransform,
    highlights: AdvisoryHighlights,
    selectedModel: String,
) {
    val regionsMap = highlights.regions ?: return
    val modelRegions = regionsMap[selectedModel]
        ?: regionsMap.entries.firstOrNull { it.key.equals(selectedModel, ignoreCase = true) }?.value
        ?: regionsMap.values.firstOrNull()
        ?: return

    if (modelRegions.isEmpty()) return

    val fullPlotPath = Path().apply {
        addRect(Rect(transform.plotLeft, transform.plotTop, transform.plotRight, transform.plotBottom))
    }
    val cutoutsPath = Path()

    for (region in modelRegions) {
        val x1 = transform.distanceToX(region.fromNm)
        val x2 = transform.distanceToX(region.toNm)
        val yTop = region.topFt?.let { transform.altitudeToY(it) } ?: transform.plotTop
        val yBot = region.baseFt?.let { transform.altitudeToY(it) } ?: transform.plotBottom
        if (x2 > x1 && yBot > yTop) {
            cutoutsPath.addRect(Rect(x1, yTop, x2, yBot))
        }
    }

    val scrimPath = Path().apply {
        op(fullPlotPath, cutoutsPath, PathOperation.Difference)
    }
    drawPath(
        path = scrimPath,
        color = Color(0x73000000),
    )

    // Outline each highlight window in its status color
    for (region in modelRegions) {
        val x1 = transform.distanceToX(region.fromNm)
        val x2 = transform.distanceToX(region.toNm)
        val yTop = region.topFt?.let { transform.altitudeToY(it) } ?: transform.plotTop
        val yBot = region.baseFt?.let { transform.altitudeToY(it) } ?: transform.plotBottom
        if (x2 <= x1 || yBot <= yTop) continue
        val statusColor = ColorScales.assessmentColor(region.status)
        drawRect(
            color = statusColor,
            topLeft = Offset(x1, yTop),
            size = Size(x2 - x1, yBot - yTop),
            style = Stroke(width = 1.8f),
        )
    }
}

private fun DrawScope.drawAdvisoryRibbon(
    transform: CoordTransform,
    highlights: AdvisoryHighlights,
    selectedModel: String,
) {
    val ribbonMap = highlights.ribbon ?: return
    val segments = ribbonMap[selectedModel]
        ?: ribbonMap.entries.firstOrNull { it.key.equals(selectedModel, ignoreCase = true) }?.value
        ?: ribbonMap.values.firstOrNull()
        ?: return

    if (segments.isEmpty()) return
    val ribbonTop = transform.plotBottom + 2f
    val ribbonH = 6.dp.toPx()

    for (seg in segments) {
        val x1 = transform.distanceToX(seg.fromNm)
        val x2 = transform.distanceToX(seg.toNm)
        if (x2 <= x1) continue
        drawRect(
            color = ColorScales.assessmentColor(seg.status),
            topLeft = Offset(x1, ribbonTop),
            size = Size(x2 - x1, ribbonH),
        )
    }
}

// ============================================================================
// 11. Top Waypoint Markers, Scrub Crosshair, Selected Point & Skew-T Hover Altitude
// ============================================================================

private fun DrawScope.drawWaypointsAndOverlays(
    transform: CoordTransform,
    vizData: VizRouteData,
    scrubDistanceNm: Double?,
    selectedPointIndex: Int,
    hoverAltitudeFt: Double?,
    waypointTextColor: Color,
) {
    // Top waypoint ICAO markers + vertical dashed drop lines (matching Web axes.ts)
    val wpPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = waypointTextColor.toArgb()
        textSize = 9.5.sp.toPx()
        textAlign = Paint.Align.CENTER
        typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
    }

    var lastWpRightX = -1000f
    val minWpGapPx = 4.dp.toPx()
    val wpBaselineY = transform.plotTop - 5.dp.toPx()
    for (wp in vizData.waypoints) {
        if (!transform.isDistanceVisible(wp.distanceNm)) continue
        val x = transform.distanceToX(wp.distanceNm)
        drawLine(
            color = Color(0x55E2E8F0),
            start = Offset(x, transform.plotTop),
            end = Offset(x, transform.plotBottom),
            strokeWidth = 0.9f,
            pathEffect = PathEffect.dashPathEffect(floatArrayOf(4f, 4f), 0f),
        )
        // Small tick at top of plot
        drawLine(
            color = waypointTextColor.copy(alpha = 0.7f),
            start = Offset(x, transform.plotTop - 3.dp.toPx()),
            end = Offset(x, transform.plotTop),
            strokeWidth = 1.2f,
        )
        val halfW = wpPaint.measureText(wp.icao) * 0.5f
        val clampedX = x.coerceIn(transform.plotLeft + halfW, transform.plotRight - halfW)
        if (clampedX - halfW >= lastWpRightX + minWpGapPx) {
            drawContext.canvas.nativeCanvas.drawText(
                wp.icao,
                clampedX,
                wpBaselineY,
                wpPaint,
            )
            lastWpRightX = clampedX + halfW
        }
    }

    // Selected route point indicator (when not actively scrubbing or alongside scrub)
    val points = vizData.points
    if (points.isNotEmpty() && selectedPointIndex in points.indices &&
        transform.isDistanceVisible(points[selectedPointIndex].distanceNm)
    ) {
        val selPt = points[selectedPointIndex]
        val selX = transform.distanceToX(selPt.distanceNm)
        drawLine(
            color = Color(0xAA38BDF8),
            start = Offset(selX, transform.plotTop),
            end = Offset(selX, transform.plotBottom),
            strokeWidth = 1.2f,
            pathEffect = PathEffect.dashPathEffect(floatArrayOf(4f, 4f), 0f),
        )
        // Downward pointer triangle at plotTop
        val tri = Path().apply {
            moveTo(selX - 4.5f, transform.plotTop - 5f)
            lineTo(selX + 4.5f, transform.plotTop - 5f)
            lineTo(selX, transform.plotTop + 1f)
            close()
        }
        drawPath(path = tri, color = Color(0xFF38BDF8))
    }

    // Active scrub vertical crosshair
    if (scrubDistanceNm != null && transform.isDistanceVisible(scrubDistanceNm)) {
        val scrubX = transform.distanceToX(scrubDistanceNm)
        drawLine(
            color = Color(0xFF38BDF8),
            start = Offset(scrubX, transform.plotTop),
            end = Offset(scrubX, transform.plotBottom),
            strokeWidth = 1.8f,
        )
        drawPillLabel(
            text = "${scrubDistanceNm.roundToInt()} NM",
            centerX = scrubX.coerceIn(transform.plotLeft + 24f, transform.plotRight - 24f),
            topY = transform.plotTop + 2f,
            bgColor = Color(0xEE0284C7),
        )
    }

    // Linked Skew-T / Cross-section hover altitude horizontal dashed line
    if (hoverAltitudeFt != null && hoverAltitudeFt in transform.altitudeStartFt..transform.altitudeEndFt) {
        val hoverY = transform.altitudeToY(hoverAltitudeFt)
        drawLine(
            color = Color(0xFFFACC15),
            start = Offset(transform.plotLeft, hoverY),
            end = Offset(transform.plotRight, hoverY),
            strokeWidth = 1.5f,
            pathEffect = PathEffect.dashPathEffect(floatArrayOf(6f, 4f), 0f),
        )
        val altText = String.format(Locale.US, "%,d ft", ((hoverAltitudeFt / 100.0).roundToInt() * 100))
        drawPillLabelRightAligned(
            text = altText,
            rightX = transform.plotRight - 4.dp.toPx(),
            topY = (hoverY - 14.dp.toPx()).coerceIn(transform.plotTop + 2f, transform.plotBottom - 16f),
            bgColor = Color(0xDD854D0E),
            textColor = Color(0xFFFEF08A),
        )
    }
}

// ============================================================================
// Shared Drawing Utilities (Hatching & Pill Labels)
// ============================================================================

private fun DrawScope.drawDiagonalHatching(
    bounds: Rect,
    clip: Path,
    color: Color,
    spacingPx: Float,
) {
    val step = max(4f, spacingPx)
    clipPath(clip) {
        var xStart = bounds.left - bounds.height
        while (xStart < bounds.right + bounds.height) {
            drawLine(
                color = color,
                start = Offset(xStart, bounds.bottom),
                end = Offset(xStart + bounds.height, bounds.top),
                strokeWidth = 1.0f,
            )
            xStart += step
        }
    }
}

private fun DrawScope.drawPillLabel(
    text: String,
    centerX: Float,
    topY: Float,
    bgColor: Color,
    textColor: Color = Color.White,
) {
    val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = textColor.toArgb()
        textSize = 8.5.sp.toPx()
        typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
    }
    val textW = paint.measureText(text)
    val padH = 4.dp.toPx()
    val pillW = textW + padH * 2f
    val pillH = 13.dp.toPx()
    val left = centerX - pillW * 0.5f

    drawRoundRect(
        color = bgColor,
        topLeft = Offset(left, topY),
        size = Size(pillW, pillH),
        cornerRadius = CornerRadius(3.5.dp.toPx(), 3.5.dp.toPx()),
    )
    drawContext.canvas.nativeCanvas.drawText(
        text,
        left + padH,
        topY + pillH - 3.5f,
        paint,
    )
}

/** Width of the pill [drawPillLabelLeftAligned] draws for [text]. */
private fun DrawScope.pillLabelWidth(text: String): Float {
    val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        textSize = 8.5.sp.toPx()
        typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
    }
    return paint.measureText(text) + 4.dp.toPx() * 2f
}

private fun DrawScope.drawPillLabelLeftAligned(
    text: String,
    leftX: Float,
    topY: Float,
    bgColor: Color,
    textColor: Color = Color.White,
) {
    val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = textColor.toArgb()
        textSize = 8.5.sp.toPx()
        typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
    }
    val textW = paint.measureText(text)
    val padH = 4.dp.toPx()
    val pillW = textW + padH * 2f
    val pillH = 13.dp.toPx()

    drawRoundRect(
        color = bgColor,
        topLeft = Offset(leftX, topY),
        size = Size(pillW, pillH),
        cornerRadius = CornerRadius(3.5.dp.toPx(), 3.5.dp.toPx()),
    )
    drawContext.canvas.nativeCanvas.drawText(
        text,
        leftX + padH,
        topY + pillH - 3.5f,
        paint,
    )
}

private fun DrawScope.drawPillLabelRightAligned(
    text: String,
    rightX: Float,
    topY: Float,
    bgColor: Color,
    textColor: Color = Color.White,
) {
    val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = textColor.toArgb()
        textSize = 8.5.sp.toPx()
        typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
    }
    val textW = paint.measureText(text)
    val padH = 4.dp.toPx()
    val pillW = textW + padH * 2f
    val pillH = 13.dp.toPx()
    val leftX = rightX - pillW

    drawRoundRect(
        color = bgColor,
        topLeft = Offset(leftX, topY),
        size = Size(pillW, pillH),
        cornerRadius = CornerRadius(3.5.dp.toPx(), 3.5.dp.toPx()),
    )
    drawContext.canvas.nativeCanvas.drawText(
        text,
        leftX + padH,
        topY + pillH - 3.5f,
        paint,
    )
}
