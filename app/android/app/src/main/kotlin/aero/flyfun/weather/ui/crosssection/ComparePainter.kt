package aero.flyfun.weather.ui.crosssection

import android.graphics.Paint
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.toArgb
import aero.flyfun.weather.model.AgreementBandPoint
import aero.flyfun.weather.model.AgreementLinePoint
import aero.flyfun.weather.model.AgreementValue
import aero.flyfun.weather.model.CompareAgreement
import aero.flyfun.weather.model.rules.CompareLayer
import aero.flyfun.weather.model.rules.CompareLayers
import aero.flyfun.weather.model.rules.CompareTiers
import aero.flyfun.weather.model.viz.ColorScales
import aero.flyfun.weather.model.viz.CoordTransform
import aero.flyfun.weather.model.viz.CrossSectionTheme
import aero.flyfun.weather.ui.briefing.shortModelName
import kotlin.math.ceil
import kotlin.math.floor

/**
 * What the canvas draws in compare mode (#1044): one layer from the server's agreement, or a
 * message where there is none yet. The single-model weather layers are not drawn under it.
 */
data class CompareCanvasLayer(
    val layer: CompareLayer,
    val agreement: CompareAgreement?,
    val message: String?,
)

/**
 * Paints compare mode's layer: colour = what the models say, texture = how many agree. Port of
 * web `compare-renderer.ts` + `compare-paint.ts` and iOS `CompareSectionPainter`. Nothing about
 * agreement is counted here: tiers, severity, worst and the outline flag come from the server.
 * Draw inside the plot clip, before terrain.
 */
internal fun DrawScope.drawCompareLayer(
    transform: CoordTransform,
    compare: CompareCanvasLayer,
    theme: CrossSectionTheme,
) {
    val agreement = compare.agreement ?: return
    val id = compare.layer.id
    when (compare.layer.kind) {
        CompareLayer.Kind.BAND -> {
            val points = agreement.bands[id].orEmpty()
            if (CompareLayers.isConvection(id)) {
                drawCompareConvection(transform, id, points, agreement.models, theme)
            } else {
                drawCompareTierBands(transform, id, points, theme)
            }
        }
        CompareLayer.Kind.LINE -> drawCompareLineEnvelope(transform, id, agreement.lines[id].orEmpty(), theme)
    }
}

/** The "why is it empty" line, centred over the plot. */
internal fun DrawScope.drawCompareMessage(transform: CoordTransform, compare: CompareCanvasLayer, textColor: Color) {
    val message = compare.message ?: return
    val paint = Paint().apply {
        isAntiAlias = true
        color = textColor.toArgb()
        textSize = 12f * density
        textAlign = Paint.Align.CENTER
    }
    drawContext.canvas.nativeCanvas.drawText(
        message,
        (transform.plotLeft + transform.plotRight) / 2,
        (transform.plotTop + transform.plotBottom) / 2,
        paint,
    )
}

private fun DrawScope.drawCompareTierBands(
    t: CoordTransform,
    id: String,
    points: List<AgreementBandPoint>,
    theme: CrossSectionTheme,
) {
    data class Cell(val rect: Rect, val tier: String, val color: Color, val outline: Boolean)
    val cells = mutableListOf<Cell>()
    for (span in CompareTiers.cellSpans(points)) {
        val x0 = t.distanceToX(span.left)
        val x1 = t.distanceToX(span.right)
        for (iv in span.point.intervals) {
            val yTop = t.altitudeToY(iv.topFt)
            val yBase = t.altitudeToY(iv.baseFt)
            if (yBase <= yTop) continue
            cells += Cell(Rect(x0, yTop, x1, yBase), iv.tier, severityColor(id, iv.severity, theme), iv.worseOutline == true)
        }
    }
    // Fills, then edges, then the worst-case outlines on top of everything.
    for (c in cells) fillTier(c.rect, CompareTiers.style(id, c.tier), c.color)
    for (c in cells) {
        CompareTiers.style(id, c.tier).edge?.let { strokeTopAndBase(c.rect, c.color.copy(alpha = it.alpha), it.width, it.dash) }
    }
    for (c in cells.filter { it.outline }) {
        strokeTopAndBase(c.rect, Color(CompareTiers.WORST_OUTLINE_ARGB), CompareTiers.WORST_OUTLINE_WIDTH, CompareTiers.WORST_OUTLINE_DASH)
    }
}

/** Textured towers per point column, a full-height wash where most models fire, one strip per model. */
private fun DrawScope.drawCompareConvection(
    t: CoordTransform,
    id: String,
    points: List<AgreementBandPoint>,
    models: List<String>,
    theme: CrossSectionTheme,
) {
    val stripH = CompareTiers.STRIP_HEIGHT_DP * density
    val stripGap = CompareTiers.STRIP_GAP_DP * density
    points.forEachIndexed { i, p ->
        val x = t.distanceToX(p.distanceNm)
        val xLeft = if (i == 0) t.plotLeft else (t.distanceToX(points[i - 1].distanceNm) + x) / 2
        val xRight = if (i == points.lastIndex) t.plotRight else (x + t.distanceToX(points[i + 1].distanceNm)) / 2
        if (xRight <= xLeft) return@forEachIndexed
        val majority = p.majorityRisk
        if (p.mostFire == true && majority != null) {
            val wash = ColorScales.convectiveRiskColor(majority, theme.id)
            drawRect(wash.copy(alpha = wash.alpha * 0.5f), Offset(xLeft, t.plotTop), Size(xRight - xLeft, t.plotHeight))
        }
        for (iv in p.intervals) {
            val yTop = t.altitudeToY(iv.topFt)
            val yBase = t.altitudeToY(iv.baseFt)
            if (yBase <= yTop) continue
            val rect = Rect(xLeft, yTop, xRight, yBase)
            val color = severityColor(id, iv.severity, theme)
            val style = CompareTiers.style(id, iv.tier)
            fillTier(rect, style, color)
            style.edge?.let { strokeTopAndBase(rect, color.copy(alpha = it.alpha), it.width, it.dash) }
        }
        models.forEachIndexed { k, m ->
            val y = t.plotTop + k * (stripH + stripGap)
            val strip = Size(xRight - xLeft, stripH)
            when {
                m in p.noData -> drawRect(Color.Gray.copy(alpha = 0.12f), Offset(xLeft, y), strip)
                else -> p.byModel?.get(m)?.takeIf { it != "none" }?.let { risk ->
                    drawRect(ColorScales.convectiveRiskColor(risk, theme.id).copy(alpha = 0.9f), Offset(xLeft, y), strip)
                }
            }
        }
    }
    // Name the strips once, under them: "↑ ECMWF · GFS · ICON".
    if (models.isNotEmpty()) {
        val paint = Paint().apply {
            isAntiAlias = true
            color = Color.Gray.toArgb()
            textSize = 9f * density
        }
        val y = t.plotTop + models.size * (stripH + stripGap) + 10f * density
        drawContext.canvas.nativeCanvas.drawText(
            "↑ " + models.joinToString(" · ") { it.shortModelName() },
            t.plotLeft + 4f * density,
            y,
            paint,
        )
    }
}

/** Level lines: the server's min/max band across models plus the mean. */
private fun DrawScope.drawCompareLineEnvelope(
    t: CoordTransform,
    id: String,
    points: List<AgreementLinePoint>,
    theme: CrossSectionTheme,
) {
    val (color, width, dash) = lineStyle(id, theme)
    // Split into runs where every value is present, so a gap in the data is a gap on the chart.
    val runs = mutableListOf(mutableListOf<AgreementLinePoint>())
    for (p in points) {
        if (p.minFt != null && p.maxFt != null && p.meanFt != null && p.withData > 0) {
            runs.last().add(p)
        } else if (runs.last().isNotEmpty()) {
            runs.add(mutableListOf())
        }
    }
    for (run in runs.filter { it.size >= 2 }) {
        val band = Path()
        run.forEachIndexed { i, p ->
            val x = t.distanceToX(p.distanceNm)
            val y = t.altitudeToY(p.maxFt ?: 0.0)
            if (i == 0) band.moveTo(x, y) else band.lineTo(x, y)
        }
        for (p in run.asReversed()) band.lineTo(t.distanceToX(p.distanceNm), t.altitudeToY(p.minFt ?: 0.0))
        band.close()
        drawPath(band, color.copy(alpha = 0.15f))

        val mean = Path()
        run.forEachIndexed { i, p ->
            val x = t.distanceToX(p.distanceNm)
            val y = t.altitudeToY(p.meanFt ?: 0.0)
            if (i == 0) mean.moveTo(x, y) else mean.lineTo(x, y)
        }
        drawPath(
            mean,
            color,
            style = Stroke(
                width = width * density,
                pathEffect = dash?.let { PathEffect.dashPathEffect(it.map { d -> d * density }.toFloatArray()) },
            ),
        )
    }
}

// Fill + texture

private fun DrawScope.fillTier(rect: Rect, style: CompareTiers.Style, color: Color) {
    val base = style.alpha?.let { color.copy(alpha = it) } ?: color
    val ink = base.copy(alpha = CompareTiers.textureInkAlpha(base.alpha))
    when (style.fill) {
        CompareTiers.Fill.SOLID -> drawRect(base, rect.topLeft, rect.size)
        CompareTiers.Fill.STRIPES -> diagonalLines(rect, tile = 6f, width = 3.3f, ink = ink)
        CompareTiers.Fill.HATCH -> diagonalLines(rect, tile = 6f, width = 1.2f, ink = ink)
        CompareTiers.Fill.DOTS -> dots(rect, tile = 5f, radius = 1.15f, ink = ink)
    }
}

/**
 * Lines x + y = k·tile (bottom-left to top-right, as the web tile draws), anchored to the
 * canvas so adjacent cells continue the same stripes. Sizes are in dp.
 */
private fun DrawScope.diagonalLines(r: Rect, tile: Float, width: Float, ink: Color) {
    val step = tile * density
    clipRect(r.left, r.top, r.right, r.bottom) {
        val kMin = floor((r.left + r.top) / step).toInt() - 1
        val kMax = ceil((r.right + r.bottom) / step).toInt() + 1
        for (k in kMin..kMax) {
            val c = k * step
            drawLine(ink, Offset(c - r.bottom, r.bottom), Offset(c - r.top, r.top), strokeWidth = width * density)
        }
    }
}

private fun DrawScope.dots(r: Rect, tile: Float, radius: Float, ink: Color) {
    val step = tile * density
    val rad = radius * density
    clipRect(r.left, r.top, r.right, r.bottom) {
        var y = floor(r.top / step) * step + step / 2
        while (y < r.bottom + step) {
            var x = floor(r.left / step) * step + step / 2
            while (x < r.right + step) {
                drawCircle(ink, rad, Offset(x, y))
                x += step
            }
            y += step
        }
    }
}

private fun DrawScope.strokeTopAndBase(r: Rect, color: Color, width: Float, dash: List<Float>) {
    val effect = if (dash.isEmpty()) null else PathEffect.dashPathEffect(dash.map { it * density }.toFloatArray())
    drawLine(color, Offset(r.left, r.top), Offset(r.right, r.top), strokeWidth = width * density, pathEffect = effect)
    drawLine(color, Offset(r.left, r.bottom), Offset(r.right, r.bottom), strokeWidth = width * density, pathEffect = effect)
}

/** Fill colour for a majority severity, from the single-model scales. */
private fun severityColor(id: String, value: AgreementValue, theme: CrossSectionTheme): Color = when (id) {
    "square-cloud-bands", "square-nwp-cloud-bands" ->
        ColorScales.cloudFillColor(coveragePct = value.percent ?: 35.0, theme = theme)
    "icing-bands", "icing-ogimet-nwp-bands" -> ColorScales.icingRiskColor(value.label ?: "none", theme.id)
    "sfip-bands" -> ColorScales.sfipRiskColor(value.label ?: "none", theme.id)
    "cat-bands" -> ColorScales.catRiskColor(value.label ?: "none", theme.id)
    "inversion-bands" -> ColorScales.inversionColor(2.0, theme.id).copy(alpha = 0.6f)
    "thermo-convective-bg", "nwp-convective-bg" -> ColorScales.convectiveRiskColor(value.label ?: "none", theme.id)
    else -> Color(0x996495EDL)
}

private data class CompareLineStyle(val color: Color, val width: Float, val dash: FloatArray?)

private fun lineStyle(id: String, theme: CrossSectionTheme): CompareLineStyle = when (id) {
    "freezing-level" -> CompareLineStyle(Color(theme.freezingLineColor), 2f, null)
    "minus-10c-level" -> CompareLineStyle(Color(theme.minus10LineColor), 1.5f, floatArrayOf(6f, 3f))
    "minus-20c-level" -> CompareLineStyle(Color(theme.minus20LineColor), 1.5f, floatArrayOf(6f, 3f))
    "lcl-line" -> CompareLineStyle(Color(theme.lclLineColor), 1.5f, floatArrayOf(4f, 4f))
    "lfc-line" -> CompareLineStyle(Color(theme.lfcLineColor), 1.5f, floatArrayOf(4f, 4f))
    "el-line" -> CompareLineStyle(Color(theme.elLineColor), 1.5f, floatArrayOf(4f, 4f))
    else -> CompareLineStyle(Color(0xFF2563EBL), 2f, null)
}
