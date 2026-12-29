// SYNC: iOS app/flyfun-weather/flyfun-weather/Views/ForecastMap/AirportDaysView.swift
//       web web/ts/visualization/airport-days-view.ts
package aero.flyfun.weather.ui.map

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.SegmentedButton
import androidx.compose.material3.SegmentedButtonDefaults
import androidx.compose.material3.SingleChoiceSegmentedButtonRow
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import aero.flyfun.weather.data.MapMetricsCatalog
import aero.flyfun.weather.model.AirportDaysDay
import aero.flyfun.weather.model.AirportDaysResponse
import aero.flyfun.weather.model.AirportDaysSlotValues
import aero.flyfun.weather.viewmodel.ForecastMapViewModel

/**
 * The Days view of the forecast-map airport card (#1158): one airport over every forecast day, from
 * `GET /maps/airport-days`. The server computes every mode and every summary; this only lays it
 * out. Mirrors web `airport-days-view.ts` (agreed design "E, vertical meteogram"):
 *
 * - A folded day is one row: the date, the numbers (lowest ceiling with its hour, strongest wind
 *   with gust), then the category strip on the right under one shared hour header, so hours line up
 *   like a calendar. D+6 (06/12/18Z only) leaves gaps.
 * - Every day starts folded. Tapping the row opens the day (the strip cells are too small to be tap
 *   targets on a phone): hour rows (category, ceiling, visibility and wind as bars on the map's
 *   scales) and per-model strips. Tapping an hour row moves the map to that slot; the card stays on
 *   Days.
 *
 * No grade and no "best window": the rows say what the models show.
 */
@Composable
internal fun AirportDaysView(viewModel: ForecastMapViewModel, icao: String, catalog: MapMetricsCatalog?) {
    val data by viewModel.airportDays.collectAsState()
    val error by viewModel.airportDaysError.collectAsState()
    // Read so a mode or slot change recomposes.
    val override by viewModel.daysModeOverride.collectAsState()
    val mapMode by viewModel.mode.collectAsState()
    val openDays by viewModel.openDays.collectAsState()
    val selectedDay by viewModel.selectedDay.collectAsState()
    val selectedHour by viewModel.selectedHour.collectAsState()

    LaunchedEffect(icao) { viewModel.loadAirportDays(icao) }

    val shown = data?.takeIf { it.icao == icao }
    when {
        shown != null -> {
            DaysContent(
                data = shown,
                // Same rule as viewModel.daysMode(), read from the collected states so a switch recomposes
                mode = AirportDaysFormat.resolveMode(shown, override ?: AirportDaysFormat.defaultMode(mapMode)),
                openDays = openDays,
                selected = selectedDay to selectedHour,
                catalog = catalog,
                onMode = viewModel::setDaysMode,
                onToggle = viewModel::toggleDay,
                onSlot = viewModel::selectSlot,
            )
        }
        error != null -> Text(
            "Couldn't load the days: $error",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        else -> Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier.fillMaxWidth().heightIn(min = 72.dp),
        ) {
            CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp)
            Text("Loading the days…", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

private val DATE_WIDTH = 58.dp
private val CELL_WIDTH = 26.dp
private val CELL_HEIGHT = 20.dp

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun DaysContent(
    data: AirportDaysResponse,
    mode: String,
    openDays: Set<String>,
    selected: Pair<Int, Int>,
    catalog: MapMetricsCatalog?,
    onMode: (String) -> Unit,
    onToggle: (String) -> Unit,
    onSlot: (Int, Int) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp), modifier = Modifier.testTag("airportDaysView")) {
        SingleChoiceSegmentedButtonRow(modifier = Modifier.fillMaxWidth()) {
            AirportDaysFormat.MODES.forEachIndexed { idx, m ->
                SegmentedButton(
                    selected = m == mode,
                    onClick = { onMode(m) },
                    shape = SegmentedButtonDefaults.itemShape(index = idx, count = AirportDaysFormat.MODES.size),
                    icon = {},
                ) {
                    Text(AirportDaysFormat.modeLabel(m), style = MaterialTheme.typography.labelSmall, maxLines = 1)
                }
            }
        }
        // Shared hour header over every strip
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Spacer(Modifier.width(DATE_WIDTH))
            Text(
                "Lowest ceiling · max wind",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.weight(1f),
            )
            Row(horizontalArrangement = Arrangement.spacedBy(1.dp)) {
                data.hours.forEach { h ->
                    Text(
                        AirportDaysFormat.hh(h),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.width(CELL_WIDTH),
                        textAlign = androidx.compose.ui.text.style.TextAlign.Center,
                    )
                }
            }
        }
        data.days.forEach { day ->
            DayBlock(day, data.hours, mode, day.date in openDays, selected, catalog, onToggle, onSlot)
        }
        if (data.missingSlots.isNotEmpty()) {
            Text(
                "No data yet for ${data.missingSlots.joinToString(", ")}.",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Text(
            "Darker: night or twilight. Faded: already passed. Bars use the map's colours; ceiling to 5000 ft, " +
                "visibility to 10 km, wind to 40 kt (tick = gust).",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

@Composable
private fun DayBlock(
    day: AirportDaysDay,
    grid: List<Int>,
    mode: String,
    isOpen: Boolean,
    selected: Pair<Int, Int>,
    catalog: MapMetricsCatalog?,
    onToggle: (String) -> Unit,
    onSlot: (Int, Int) -> Unit,
) {
    val block = day.modes[mode]
    Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 40.dp)
                .clickable(role = Role.Button, onClickLabel = if (isOpen) "Fold the day" else "Open the day's hours") { onToggle(day.date) }
                .testTag("airportDaysRow_${day.date}"),
        ) {
            Text(
                (if (isOpen) "▾ " else "▸ ") + AirportDaysFormat.dayLabel(day.date),
                style = MaterialTheme.typography.labelMedium,
                fontWeight = FontWeight.SemiBold,
                modifier = Modifier.width(DATE_WIDTH),
                maxLines = 1,
            )
            if (block != null) {
                Text(
                    AirportDaysFormat.summaryText(block.summary),
                    style = MaterialTheme.typography.labelMedium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Strip(day, grid, mode, labels = true, selected = selected, catalog = catalog)
            } else {
                Text(
                    "No ${AirportDaysFormat.modeLabel(mode)} data",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.weight(1f),
                )
            }
        }
        if (isOpen && block != null) {
            HourRows(day, mode, selected, catalog, onSlot)
            ModelStrips(day, grid, mode, catalog)
            AirportDaysFormat.dayNote(day, mode).takeIf { it.isNotEmpty() }?.let {
                Text(it, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    }
}

@Composable
private fun Strip(
    day: AirportDaysDay,
    grid: List<Int>,
    mode: String,
    labels: Boolean,
    selected: Pair<Int, Int>?,
    catalog: MapMetricsCatalog?,
) {
    Row(horizontalArrangement = Arrangement.spacedBy(1.dp)) {
        AirportDaysFormat.stripCells(day, grid, mode).forEach { cell ->
            if (cell == null) {
                Spacer(Modifier.size(CELL_WIDTH, CELL_HEIGHT))
            } else {
                CategoryCell(
                    day, cell.index, cell.category, labels, catalog,
                    isSelected = selected != null && selected.first == day.day && selected.second == cell.hour,
                )
            }
        }
    }
}

@Composable
private fun CategoryCell(
    day: AirportDaysDay,
    index: Int,
    category: String?,
    label: Boolean,
    catalog: MapMetricsCatalog?,
    isSelected: Boolean,
) {
    val meta = day.slots.getOrNull(index)
    val bg = category?.let { categoryColor(catalog, it) }
    var m = Modifier
        .size(CELL_WIDTH, CELL_HEIGHT)
        .alpha(if (meta?.past == true) 0.4f else 1f)
    m = if (bg != null) m.background(bg) else m.border(1.dp, MaterialTheme.colorScheme.outlineVariant)
    if (isSelected) m = m.border(2.dp, MaterialTheme.colorScheme.onSurface)
    Box(m, contentAlignment = Alignment.Center) {
        if (meta?.isDaylight == false) Box(Modifier.size(CELL_WIDTH, CELL_HEIGHT).background(Color.Black.copy(alpha = 0.25f)))
        if (label && category != null && bg != null) {
            Text(
                category,
                fontSize = 8.sp,
                fontWeight = FontWeight.SemiBold,
                color = if (bg.luminance() > 0.5f) Color(0xFF111111) else Color.White,
                maxLines = 1,
            )
        }
    }
}

@Composable
private fun HourRows(
    day: AirportDaysDay,
    mode: String,
    selected: Pair<Int, Int>,
    catalog: MapMetricsCatalog?,
    onSlot: (Int, Int) -> Unit,
) {
    val values = day.modes[mode]?.slots.orEmpty()
    Column(verticalArrangement = Arrangement.spacedBy(2.dp), modifier = Modifier.padding(start = 8.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            listOf("Time" to 34, "Cat" to 30).forEach { (t, w) ->
                Text(t, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.width(w.dp))
            }
            listOf("Ceiling", "Vis", "Wind").forEach { t ->
                Text(t, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.weight(1f))
            }
        }
        day.hours.forEachIndexed { i, hour ->
            values.getOrNull(i)?.let { v -> HourRow(day, i, hour, v, selected, catalog, onSlot) }
        }
    }
}

@Composable
private fun HourRow(
    day: AirportDaysDay,
    index: Int,
    hour: Int,
    v: AirportDaysSlotValues,
    selected: Pair<Int, Int>,
    catalog: MapMetricsCatalog?,
    onSlot: (Int, Int) -> Unit,
) {
    val meta = day.slots.getOrNull(index)
    val isSel = selected.first == day.day && selected.second == hour
    val wind = MapWindFormat.wind(v.windSpeedKt, v.windDirDeg, v.windGustKt) ?: "—"
    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(4.dp),
        modifier = Modifier
            .fillMaxWidth()
            .heightIn(min = 32.dp)
            .background(if (isSel) MaterialTheme.colorScheme.primary.copy(alpha = 0.12f) else Color.Transparent)
            .clickable(role = Role.Button, onClickLabel = "Show this hour on the map") { onSlot(day.day, hour) }
            .alpha(if (meta?.past == true) 0.5f else 1f)
            .testTag("airportDaysHour_${day.date}_$hour"),
    ) {
        Text(
            "${AirportDaysFormat.hh(hour)}Z",
            style = MaterialTheme.typography.labelSmall,
            color = if (meta?.isDaylight == false) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.onSurface,
            modifier = Modifier.width(34.dp),
        )
        Box(Modifier.width(30.dp)) { CategoryCell(day, index, v.flightCategory, label = true, catalog = catalog, isSelected = false) }
        ValueBar(
            AirportDaysFormat.barFraction(v.ceilingFt, AirportDaysFormat.BAR_FULL_CEILING_FT, nullIsFull = true),
            valueColor(catalog, "ceiling_ft", v.ceilingFt),
            AirportDaysFormat.ceilingText(v.ceilingFt),
            modifier = Modifier.weight(1f),
        )
        ValueBar(
            AirportDaysFormat.barFraction(v.visibilityM ?: AirportDaysFormat.BAR_FULL_VISIBILITY_M, AirportDaysFormat.BAR_FULL_VISIBILITY_M),
            valueColor(catalog, "visibility_m", v.visibilityM),
            v.visibilityM?.let(AirportDaysFormat::visibilityText) ?: "—",
            modifier = Modifier.weight(1f),
        )
        ValueBar(
            AirportDaysFormat.barFraction(v.windSpeedKt ?: 0.0, AirportDaysFormat.BAR_FULL_WIND_KT),
            valueColor(catalog, "wind_speed_kt", v.windSpeedKt),
            wind,
            tick = v.windGustKt?.let { (it / AirportDaysFormat.BAR_FULL_WIND_KT).coerceAtMost(1.0).toFloat() },
            modifier = Modifier.weight(1f),
        )
    }
}

/** A coloured fill to [fraction] of the column with the value written over it, plus a gust tick. */
@Composable
private fun ValueBar(fraction: Float, color: Color, text: String, modifier: Modifier = Modifier, tick: Float? = null) {
    BoxWithConstraints(modifier.height(16.dp), contentAlignment = Alignment.CenterStart) {
        val track = maxWidth * 0.6f
        Box(Modifier.width(track * fraction).height(16.dp).background(color.copy(alpha = 0.85f), RoundedCornerShape(2.dp)))
        tick?.let {
            Box(Modifier.offset(x = track * it).width(1.5.dp).height(10.dp).background(MaterialTheme.colorScheme.onSurface))
        }
        Text(text, fontSize = 10.sp, maxLines = 1, modifier = Modifier.padding(start = 2.dp))
    }
}

@Composable
private fun ModelStrips(day: AirportDaysDay, grid: List<Int>, mode: String, catalog: MapMetricsCatalog?) {
    val consensus = if (mode == "worst") "worst" else "majority"
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        (AirportDaysFormat.MODEL_ROWS + consensus).forEach { m ->
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(
                    AirportDaysFormat.modeLabel(m),
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = if (m == consensus) FontWeight.SemiBold else FontWeight.Normal,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.width(DATE_WIDTH),
                )
                val block = day.modes[m]
                val note = when {
                    block == null -> "no data"
                    block.summary?.lowestCeilingFt == null -> "no ceiling"
                    else -> "${AirportDaysFormat.ceilingText(block.summary?.lowestCeilingFt)} ft"
                }
                Text(note, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.weight(1f))
                Strip(day, grid, m, labels = false, selected = null, catalog = catalog)
            }
        }
    }
}

/** A flight category's colour from the map's own table. */
private fun categoryColor(catalog: MapMetricsCatalog?, category: String): Color =
    catalog?.scales?.categorical?.get("flight_category")?.get(category)?.let(::parseCatalogColor) ?: AirportMapCatalog.MUTED

/** A bare value on a metric's band scale (web `metricValueColor`). */
private fun valueColor(catalog: MapMetricsCatalog?, metric: String, value: Double?): Color {
    val spec = catalog?.metrics?.get(metric)?.color ?: return AirportMapCatalog.MUTED
    if (spec.kind != "band") return AirportMapCatalog.MUTED
    val band = catalog.scales.bands[spec.scale] ?: return AirportMapCatalog.MUTED
    return AirportMapCatalog.bandColor(band, value, spec.fallbackNumber)
}
