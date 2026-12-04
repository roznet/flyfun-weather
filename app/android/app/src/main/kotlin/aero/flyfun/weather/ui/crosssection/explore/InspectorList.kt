package aero.flyfun.weather.ui.crosssection.explore

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import aero.flyfun.weather.model.InspectorRow
import aero.flyfun.weather.model.InspectorSwatch
import aero.flyfun.weather.model.viz.ColorScales
import aero.flyfun.weather.model.viz.CrossSectionTheme

/**
 * Resolves a server swatch (a colour *scale* and its input) with the active chart theme, so a
 * row's square matches the band on the chart (#963). Unknown scales (a newer server) get no
 * swatch: the row's text still says what it is.
 */
object InspectorSwatchResolver {
    fun color(swatch: InspectorSwatch?, theme: CrossSectionTheme): Color? {
        swatch ?: return null
        val label = swatch.value?.label
        val number = swatch.value?.number
        return when (swatch.scale) {
            "cloud_dd" -> ColorScales.cloudFillColor(
                coverage = swatch.coverage ?: "bkn", dewpointDepressionC = number, theme = theme,
            )
            "nwp_cloud" -> ColorScales.cloudFillColor(
                coveragePct = number ?: swatch.coverage?.let { ColorScales.coverageToPct(it) } ?: 50.0,
                theme = theme,
            )
            "icing" -> label?.let { ColorScales.icingRiskColor(it, theme.id) }
            "sfip" -> label?.let { ColorScales.sfipRiskColor(it, theme.id) }
            "sld" -> label?.let { ColorScales.sldRiskColor(it) }
            "cat" -> label?.let { ColorScales.catRiskColor(it, theme.id) }
            "convective_tower", "convective_wash" -> label?.let { ColorScales.convectiveRiskColor(it, theme.id) }
            "inversion" -> number?.let { ColorScales.inversionColor(it, theme.id) }
            "line" -> when (label) {
                "freezing-level" -> Color(theme.freezingLineColor)
                "minus-10c" -> Color(theme.minus10LineColor)
                "minus-20c" -> Color(theme.minus20LineColor)
                "lcl" -> Color(theme.lclLineColor)
                "lfc" -> Color(theme.lfcLineColor)
                "el" -> Color(theme.elLineColor)
                else -> null
            }
            else -> null
        }
    }
}

/**
 * The point inspector (#963): every band in the column under the cursor, top-down like the
 * chart, with the rows containing the cursor altitude highlighted and scrolled into view.
 * Rows come from the server; this only lists them.
 */
@Composable
fun InspectorList(
    header: String,
    rows: List<InspectorRow>,
    cursorAltitudeFt: Double?,
    theme: CrossSectionTheme,
    emptyMessage: String,
    modifier: Modifier = Modifier,
) {
    val isHit = { row: InspectorRow -> cursorAltitudeFt != null && !row.isColumn && row.contains(cursorAltitudeFt) }
    val firstHit = rows.indexOfFirst(isHit).takeIf { it >= 0 }
    val listState = rememberLazyListState()
    LaunchedEffect(firstHit) {
        firstHit?.let { listState.animateScrollToItem(maxOf(0, it - 1)) }
    }

    Column(modifier = modifier.background(MaterialTheme.colorScheme.surface)) {
        Text(
            text = header,
            style = MaterialTheme.typography.titleSmall,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier
                .padding(horizontal = 12.dp, vertical = 8.dp)
                .testTag("exploreInspectorHeader"),
        )
        HorizontalDivider()
        if (rows.isEmpty()) {
            Text(
                text = emptyMessage,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(12.dp),
            )
        } else {
            LazyColumn(state = listState, modifier = Modifier.fillMaxSize().testTag("exploreInspector")) {
                itemsIndexed(rows) { _, row ->
                    val hit = isHit(row)
                    InspectorRowItem(row, hit, theme)
                }
            }
        }
    }
}

@Composable
private fun InspectorRowItem(row: InspectorRow, highlighted: Boolean, theme: CrossSectionTheme) {
    val color = InspectorSwatchResolver.color(row.swatch, theme)
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .background(if (highlighted) MaterialTheme.colorScheme.primary.copy(alpha = 0.12f) else Color.Transparent)
            .padding(horizontal = 12.dp, vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.Top,
    ) {
        Box(modifier = Modifier.padding(top = 3.dp).size(12.dp), contentAlignment = Alignment.Center) {
            if (color != null) {
                if (row.isLine) {
                    Box(Modifier.size(width = 12.dp, height = 3.dp).background(color, RoundedCornerShape(2.dp)))
                } else {
                    Box(
                        Modifier
                            .size(12.dp)
                            .background(Color(theme.skyBottomColor), RoundedCornerShape(2.dp))
                            .background(color, RoundedCornerShape(2.dp))
                            .border(0.5.dp, MaterialTheme.colorScheme.outlineVariant, RoundedCornerShape(2.dp)),
                    )
                }
            }
        }
        Column(modifier = Modifier.weight(1f)) {
            row.group?.let {
                Text(it, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Text(
                text = row.text,
                style = MaterialTheme.typography.bodySmall,
                fontFamily = FontFamily.Monospace,
                fontWeight = if (highlighted) FontWeight.SemiBold else FontWeight.Normal,
            )
        }
    }
}
