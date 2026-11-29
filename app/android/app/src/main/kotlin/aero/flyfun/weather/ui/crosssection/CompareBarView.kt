package aero.flyfun.weather.ui.crosssection

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import aero.flyfun.weather.model.rules.CompareLayer
import aero.flyfun.weather.model.rules.CompareLayers
import aero.flyfun.weather.model.rules.CompareTexture
import aero.flyfun.weather.model.viz.LayerFamily
import aero.flyfun.weather.ui.briefing.shortModelName

/**
 * Compare mode's controls under the chart (#1044, option B): the legend, the family chips as a
 * pick-one (each naming its method, `Icing · SFIP`), and the model chips. Same rule as the
 * single-model bar: nothing a pilot flips to compare covers the chart. A tap on a family changes
 * the chart in place; a long press opens that family's methods in a row below the chips.
 */
@OptIn(ExperimentalLayoutApi::class, ExperimentalFoundationApi::class)
@Composable
fun CompareBarView(
    layer: CompareLayer,
    availableModels: List<String>,
    includedModels: List<String>,
    canExclude: (String) -> Boolean,
    openFamily: LayerFamily?,
    onSelectFamily: (LayerFamily) -> Unit,
    onOpenFamily: (LayerFamily?) -> Unit,
    onSelectLayer: (String) -> Unit,
    onToggleModel: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    Surface(
        modifier = modifier
            .fillMaxWidth()
            .testTag("compareBar"),
        shape = RoundedCornerShape(10.dp),
        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f),
        border = BorderStroke(0.5.dp, MaterialTheme.colorScheme.outlineVariant),
    ) {
        Column(
            modifier = Modifier.padding(horizontal = 8.dp, vertical = 6.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            CompareLegend(layer)
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                CompareLayers.FAMILIES.forEach { family ->
                    FamilyChip(
                        family = family,
                        selected = layer.family == family,
                        open = openFamily == family,
                        method = layer.method,
                        onTap = {
                            onSelectFamily(family)
                            if (openFamily != null && openFamily != family) onOpenFamily(null)
                        },
                        onHold = {
                            onSelectFamily(family)
                            onOpenFamily(if (openFamily == family) null else family)
                        },
                    )
                }
            }
            openFamily?.let { family ->
                MethodRow(family, layer, onSelectLayer, onClose = { onOpenFamily(null) })
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Text(
                    text = "MODELS",
                    style = MaterialTheme.typography.labelSmall.copy(fontWeight = FontWeight.SemiBold, fontSize = 9.5.sp),
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Row(
                    modifier = Modifier.horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    availableModels.forEach { model ->
                        val on = model in includedModels
                        ModelChip(model, on = on, locked = on && !canExclude(model), onClick = { onToggleModel(model) })
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun FamilyChip(
    family: LayerFamily,
    selected: Boolean,
    open: Boolean,
    method: String,
    onTap: () -> Unit,
    onHold: () -> Unit,
) {
    val primary = MaterialTheme.colorScheme.primary
    val muted = MaterialTheme.colorScheme.onSurfaceVariant
    val shape = RoundedCornerShape(14.dp)
    Row(
        modifier = Modifier
            .clip(shape)
            .background(if (selected) primary.copy(alpha = 0.12f) else MaterialTheme.colorScheme.surface, shape)
            .border(
                width = if (open) 1.5.dp else 1.dp,
                color = when {
                    open -> primary
                    selected -> primary.copy(alpha = 0.6f)
                    else -> MaterialTheme.colorScheme.outlineVariant
                },
                shape = shape,
            )
            .combinedClickable(onClick = onTap, onLongClick = onHold)
            .semantics {
                this.selected = selected
                contentDescription = if (selected) "${family.label}, $method" else family.label
            }
            .testTag("compareFamily-${family.id}")
            .padding(horizontal = 10.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        // A radio dot: the chips are a pick-one here, not the single-model show/hide.
        Box(
            modifier = Modifier
                .size(11.dp)
                .border(1.5.dp, if (selected) primary else muted, CircleShape)
                .padding(2.5.dp)
                .background(if (selected) primary else Color.Transparent, CircleShape),
        )
        Text(
            text = family.label,
            style = MaterialTheme.typography.labelMedium.copy(
                fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
            ),
            color = if (selected) MaterialTheme.colorScheme.onSurface else muted,
        )
        if (selected) {
            Text(text = "· $method", style = MaterialTheme.typography.labelMedium, color = primary)
        }
    }
}

@Composable
private fun MethodRow(
    family: LayerFamily,
    layer: CompareLayer,
    onSelectLayer: (String) -> Unit,
    onClose: () -> Unit,
) {
    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            text = family.label,
            style = MaterialTheme.typography.labelMedium.copy(fontWeight = FontWeight.SemiBold),
        )
        Row(
            modifier = Modifier
                .weight(1f)
                .horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            CompareLayers.layers(family).forEach { option ->
                val on = option.id == layer.id
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = if (on) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.surface,
                    border = BorderStroke(1.dp, if (on) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.outlineVariant),
                    modifier = Modifier
                        .clip(RoundedCornerShape(12.dp))
                        .clickable { onSelectLayer(option.id) }
                        .semantics { selected = on }
                        .testTag("compareMethod-${option.id}"),
                ) {
                    Text(
                        text = option.method,
                        style = MaterialTheme.typography.labelMedium.copy(
                            fontWeight = if (on) FontWeight.SemiBold else FontWeight.Normal,
                        ),
                        color = if (on) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurface,
                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp),
                    )
                }
            }
        }
        Icon(
            imageVector = Icons.Default.Close,
            contentDescription = "Close ${family.label.lowercase()} methods",
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier
                .size(18.dp)
                .clip(CircleShape)
                .clickable(onClick = onClose),
        )
    }
}

@Composable
private fun ModelChip(model: String, on: Boolean, locked: Boolean, onClick: () -> Unit) {
    val primary = MaterialTheme.colorScheme.primary
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = if (on) primary.copy(alpha = 0.12f) else MaterialTheme.colorScheme.surface,
        border = BorderStroke(1.dp, if (on) primary.copy(alpha = 0.6f) else MaterialTheme.colorScheme.outlineVariant),
        modifier = Modifier
            .alpha(if (locked) 0.7f else 1f)
            .clip(RoundedCornerShape(12.dp))
            .clickable(onClick = onClick)
            .semantics {
                contentDescription = "${model.shortModelName()}, " +
                    (if (on) "included" else "not included") +
                    (if (locked) ". At least two models stay in the comparison" else "")
            }
            .testTag("compareModel-$model"),
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 9.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(3.dp),
        ) {
            Icon(
                imageVector = if (on) Icons.Default.Check else Icons.Default.Add,
                contentDescription = null,
                modifier = Modifier.size(12.dp),
            )
            Text(
                text = model.shortModelName(),
                style = MaterialTheme.typography.labelMedium.copy(
                    fontWeight = if (on) FontWeight.SemiBold else FontWeight.Normal,
                ),
                color = if (on) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/**
 * The key to the textures, worded for the layer shown: bands read all / most / one (plus the
 * icing worst-case outline); level lines read range + mean.
 */
@Composable
private fun CompareLegend(layer: CompareLayer) {
    val ink = MaterialTheme.colorScheme.onSurfaceVariant
    Row(
        modifier = Modifier.semantics {
            contentDescription = if (layer.kind == CompareLayer.Kind.LINE) {
                "Band: range across the models. Line: their mean."
            } else {
                "Solid: all models agree. Stripes: most. Light texture: one or a few."
            }
        },
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        when (layer.kind) {
            CompareLayer.Kind.LINE -> {
                Swatch(LegendSwatch.RANGE, "range", ink)
                Swatch(LegendSwatch.MEAN, "mean", ink)
            }
            CompareLayer.Kind.BAND -> when (CompareLayers.texture(layer.id)) {
                CompareTexture.OPACITY -> {
                    Swatch(LegendSwatch.OPACITY_ALL, "all", ink)
                    Swatch(LegendSwatch.OPACITY_MOST, "most", ink)
                    Swatch(LegendSwatch.OPACITY_ONE, "one", ink)
                }
                else -> {
                    Swatch(LegendSwatch.SOLID, "all", ink)
                    Swatch(LegendSwatch.STRIPES, "most", ink)
                    Swatch(
                        if (CompareLayers.texture(layer.id) == CompareTexture.DOTS) LegendSwatch.DOTS else LegendSwatch.HATCH,
                        "one or few",
                        ink,
                    )
                    if (layer.family == LayerFamily.ICING) Swatch(LegendSwatch.WORST, "worst case", ink)
                }
            }
        }
    }
}

private enum class LegendSwatch { SOLID, STRIPES, HATCH, DOTS, WORST, RANGE, MEAN, OPACITY_ALL, OPACITY_MOST, OPACITY_ONE }

@Composable
private fun Swatch(kind: LegendSwatch, label: String, ink: Color) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(3.dp)) {
        Canvas(modifier = Modifier.size(width = 16.dp, height = 9.dp)) {
            val w = size.width
            val h = size.height
            when (kind) {
                LegendSwatch.SOLID -> drawRect(ink)
                LegendSwatch.OPACITY_ALL -> drawRect(ink.copy(alpha = 0.85f))
                LegendSwatch.OPACITY_MOST -> drawRect(ink.copy(alpha = 0.48f))
                LegendSwatch.OPACITY_ONE -> drawRect(ink.copy(alpha = 0.18f))
                LegendSwatch.STRIPES, LegendSwatch.HATCH -> {
                    clipRect {
                        var c = -h
                        while (c < w + h) {
                            drawLine(
                                ink,
                                Offset(c, h),
                                Offset(c + h, 0f),
                                strokeWidth = (if (kind == LegendSwatch.STRIPES) 2.4f else 1f) * density,
                            )
                            c += 5f * density
                        }
                    }
                    drawRect(ink.copy(alpha = 0.5f), style = Stroke(width = 0.5f * density))
                }
                LegendSwatch.DOTS -> {
                    var y = 2f * density
                    while (y < h) {
                        var x = 2f * density
                        while (x < w) {
                            drawCircle(ink, 1f * density, Offset(x, y))
                            x += 4f * density
                        }
                        y += 4f * density
                    }
                    drawRect(ink.copy(alpha = 0.5f), style = Stroke(width = 0.5f * density))
                }
                LegendSwatch.WORST -> drawRect(
                    ink,
                    style = Stroke(
                        width = 1.4f * density,
                        pathEffect = PathEffect.dashPathEffect(floatArrayOf(3f * density, 2f * density)),
                    ),
                )
                LegendSwatch.RANGE -> drawRect(ink.copy(alpha = 0.25f))
                LegendSwatch.MEAN -> drawLine(ink, Offset(0f, h / 2), Offset(w, h / 2), strokeWidth = 2f * density)
            }
        }
        Text(text = label, style = MaterialTheme.typography.labelSmall.copy(fontSize = 9.5.sp), color = ink)
    }
}
