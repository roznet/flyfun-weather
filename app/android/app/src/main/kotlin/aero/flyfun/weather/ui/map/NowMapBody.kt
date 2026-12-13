// SYNC: iOS app/flyfun-weather/flyfun-weather/Views/ForecastMap/NowMapView.swift (#1074)
package aero.flyfun.weather.ui.map

import android.content.Intent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Share
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import aero.flyfun.weather.data.ApiClient
import aero.flyfun.weather.data.MapMetricsCatalog
import aero.flyfun.weather.model.DisplayCell
import aero.flyfun.weather.model.HistoricalMapAirport
import aero.flyfun.weather.model.HistoricalSource
import aero.flyfun.weather.model.MapViewport
import aero.flyfun.weather.model.rules.CellsOverlayRules
import aero.flyfun.weather.model.rules.LatLonBox
import aero.flyfun.weather.model.rules.NowLayer
import aero.flyfun.weather.model.rules.NowMapRules
import aero.flyfun.weather.model.AirportObservation
import aero.flyfun.weather.model.LiveGlanceTerminal
import aero.flyfun.weather.model.rules.AirportCardRules
import aero.flyfun.weather.ui.observed.AirportCard
import aero.flyfun.weather.viewmodel.NowCardState
import aero.flyfun.weather.viewmodel.NowMapViewModel
import kotlin.math.ln
import kotlin.math.roundToInt

/**
 * The map's **Now** mode (#1074), the web "Now" tab (#656): the latest METAR per airport as
 * flight-category markers, radar over satellite IR, lightning and the experimental radar cells (rain
 * areas as a sub-toggle), each layer switched from the bottom panel and labelled by its own age.
 * Refreshes every 5 min while on screen; stops when the app is in the background.
 */
@Composable
internal fun NowMapBody(
    viewModel: NowMapViewModel,
    cameraState: SlippyMapCameraState,
    defaultBounds: GeoBounds,
    catalog: MapMetricsCatalog?,
    apiClient: ApiClient?,
    controlsHidden: Boolean,
    modifier: Modifier = Modifier,
) {
    val layers by viewModel.layers.collectAsState()
    val payload by viewModel.payload.collectAsState()
    val mapPayload by viewModel.mapPayload.collectAsState()
    val selectedIcao by viewModel.selectedIcao.collectAsState()
    val airportsError by viewModel.airportsError.collectAsState()
    val isRefreshing by viewModel.isRefreshing.collectAsState()
    val nowMs by viewModel.nowMs.collectAsState()
    val focusRequest by viewModel.focusRequest.collectAsState()
    val imageryState by viewModel.imagery.state.collectAsState()
    val cellsState by viewModel.cells.state.collectAsState()
    val lightningState by viewModel.lightning.state.collectAsState()

    // Polls only while the mode is composed and the app is in the foreground (web: tab and page visible)
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(viewModel, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) { viewModel.run() }
    }

    val composition = remember(imageryState, layers, nowMs) { viewModel.composition() }
    val chips = remember(composition, cellsState, lightningState, airportsError, layers) { viewModel.chips() }
    val badges = remember(composition, cellsState, lightningState, airportsError, payload, mapPayload, layers) { viewModel.badges() }
    val showsCells = NowLayer.CELLS in layers
    val showsRain = NowMapRules.showsRain(layers)
    val showsLightning = NowLayer.LIGHTNING in layers
    val cellsDisplay = if (showsCells) cellsState.display else null
    val flashes = if (showsLightning) lightningState.drawable else emptyList()

    var showDetails by remember { mutableStateOf(false) }
    var tappedCell by remember { mutableStateOf<DisplayCell?>(null) }
    val density = LocalDensity.current
    val log2Density = (ln(density.density.toDouble()) / ln(2.0)).toFloat()
    val context = LocalContext.current
    val selectedAirport = remember(payload, selectedIcao) { viewModel.selectedAirport() }
    val cards by viewModel.cards.collectAsState()
    val failedCards by viewModel.failedCards.collectAsState()
    val selectedCard = remember(selectedAirport, cards, failedCards) { viewModel.selectedCard(cards, failedCards) }

    Column(
        modifier = modifier.padding(horizontal = 12.dp, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        // Each layer's age stays on screen even with the controls hidden: at 120 kt, minutes are miles
        ObservedLayersFooter(chips = chips, badges = badges, onClick = { showDetails = true })

        AirportMarkerMap(
            payload = mapPayload,
            catalog = catalog,
            metric = "flight_category",
            mode = HistoricalSource.METAR.mapMode,
            selectedIcao = selectedIcao,
            cameraState = cameraState,
            defaultBounds = defaultBounds,
            focusRequest = focusRequest,
            onFocusApplied = viewModel::focusApplied,
            onSelect = { icao -> if (icao == null) viewModel.deselect() else viewModel.select(icao) },
            onUserInteraction = {},
            modifier = Modifier
                .fillMaxWidth()
                .weight(1f)
                .testTag("nowMap"),
            observedTileLayers = composition.layers,
            apiClient = apiClient,
            overDraw = { proj ->
                cellsDisplay?.let { drawCellsOverlayOnMap(it, proj, showsRain) }
                if (flashes.isNotEmpty()) drawLightningOnMap(flashes, proj)
            },
            onEmptyTap = { tap, proj ->
                hitCell(cellsDisplay, tap, proj, with(density) { 14.dp.toPx() }, showsRain)?.let { tappedCell = it }
            },
            onViewportChange = { b ->
                viewModel.viewportChanged(LatLonBox(south = b.minLat, west = b.minLon, north = b.maxLat, east = b.maxLon))
            },
        )

        if (!controlsHidden) {
            BottomPanel(legend = { if (NowLayer.AIRPORTS in layers) CatalogLegend(catalog, "flight_category") }) {
                val on = NowLayer.entries.count { it in layers }
                MenuButton(
                    text = if (on == 0) "All off" else "$on of ${NowLayer.entries.size} on",
                    caption = "Layers",
                    testTag = "nowLayersMenu",
                    modifier = Modifier.weight(1f),
                    sections = listOf(
                        MenuSection(
                            null,
                            NowLayer.entries.map { layer ->
                                // Rain areas are part of the cell overlay (web: disabled without it)
                                MenuChoice(layer.label, layer in layers, enabled = layer != NowLayer.RAIN || showsCells) {
                                    viewModel.setLayer(layer, layer !in layers)
                                }
                            },
                        ),
                    ),
                )
                IconButton(
                    onClick = viewModel::refreshNow,
                    enabled = !isRefreshing,
                    modifier = Modifier.testTag("nowRefreshButton"),
                ) {
                    if (isRefreshing) {
                        CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp)
                    } else {
                        Icon(Icons.Default.Refresh, contentDescription = "Refresh")
                    }
                }
                IconButton(
                    onClick = {
                        val view = MapViewport(
                            lat = cameraState.centerLat,
                            lon = cameraState.centerLon,
                            zoom = (cameraState.zoom - log2Density).roundToInt().coerceIn(1, 18),
                        )
                        val url = NowMapRules.shareUrl(view, layers, selectedIcao)
                        val send = Intent(Intent.ACTION_SEND).apply {
                            type = "text/plain"
                            putExtra(Intent.EXTRA_TEXT, url)
                        }
                        context.startActivity(Intent.createChooser(send, "Share map"))
                    },
                    modifier = Modifier.testTag("nowShareButton"),
                ) {
                    Icon(Icons.Default.Share, contentDescription = "Share this map")
                }
            }
        }

        selectedAirport?.let { airport ->
            NowAirportCard(
                airport = airport,
                catalog = catalog,
                card = selectedCard,
                onDismiss = viewModel::deselect,
                modifier = Modifier.heightIn(max = if (selectedCard is NowCardState.Card) 520.dp else 300.dp),
            )
        }
    }

    if (showDetails) {
        ObservedLayersDetailsDialog(
            badges = badges,
            showsCells = showsCells,
            showsLightning = showsLightning,
            onDismiss = { showDetails = false },
            lightningArea = "in the area on screen",
            showsRain = showsRain,
        )
    }

    tappedCell?.let { cell ->
        AlertDialog(
            onDismissRequest = { tappedCell = null },
            confirmButton = { TextButton(onClick = { tappedCell = null }) { Text("Done") } },
            title = { Text(CellsOverlayRules.tierLabel(cell.tier) + " · experimental") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    CellsOverlayRules.detailLines(cell).forEach { Text(it, style = MaterialTheme.typography.bodySmall) }
                    Text(
                        CellsOverlayRules.CAVEAT,
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            },
        )
    }
}

/**
 * The Now mode's tapped airport (web Now panel): the briefing's airport card with no flight
 * (`/maps/now/airports/{icao}`) once it has loaded, the raw reports folded below it. Until then, or
 * when the server has none, the flight category, when the report was observed and the raw METAR,
 * from the payload the map already holds.
 */
@Composable
private fun NowAirportCard(
    airport: HistoricalMapAirport,
    catalog: MapMetricsCatalog?,
    card: NowCardState,
    onDismiss: () -> Unit,
    modifier: Modifier = Modifier,
) {
    if (card is NowCardState.Card) {
        AirportCardFrame(onDismiss = onDismiss, modifier = modifier.testTag("nowAirportCard")) {
            AirportCard(
                block = LiveGlanceTerminal(icao = card.airport.icao, name = card.airport.name, airport = card.airport),
                role = AirportCardRules.Role.NOW,
                modifier = Modifier.padding(end = 20.dp).testTag("nowAirportCardFull"),
                showBorder = false,
            )
            RawReports(card.airport)
        }
        return
    }
    val metar = airport.metar
    val shown = remember(airport) { airport.forecastAirport(HistoricalSource.METAR) }
    AirportCardFrame(onDismiss = onDismiss, modifier = modifier.testTag("nowAirportCard")) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            CategoryBadge(
                text = metar?.values?.flightCategory ?: "—",
                color = if (shown != null) {
                    AirportMapCatalog.color(catalog, "flight_category", metar?.values, shown, HistoricalSource.METAR.mapMode)
                } else {
                    AirportMapCatalog.MUTED
                },
            )
            Column(modifier = Modifier.weight(1f)) {
                Text(airport.icao, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                Text(
                    observedLabel(airport),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        metar?.raw?.let { raw ->
            Text("METAR", style = MaterialTheme.typography.labelSmall, fontWeight = FontWeight.SemiBold)
            SelectionContainer {
                Text(raw, style = MaterialTheme.typography.bodySmall, fontFamily = FontFamily.Monospace)
            }
        }
        if (card is NowCardState.Loading) {
            CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp)
        }
    }
}

/** The raw METAR and TAF under the card, folded. */
@Composable
private fun RawReports(a: AirportObservation) {
    if (a.metarRaw == null && a.tafRaw == null) return
    var open by remember(a.icao) { mutableStateOf(false) }
    TextButton(onClick = { open = !open }, modifier = Modifier.testTag("nowAirportRaw")) {
        Text(if (open) "Hide raw METAR / TAF" else "Raw METAR / TAF", style = MaterialTheme.typography.labelMedium)
    }
    if (open) {
        listOf("METAR" to a.metarRaw, "TAF" to a.tafRaw).forEach { (label, raw) ->
            raw?.let {
                Text(label, style = MaterialTheme.typography.labelSmall, fontWeight = FontWeight.SemiBold)
                SelectionContainer {
                    Text(it, style = MaterialTheme.typography.bodySmall, fontFamily = FontFamily.Monospace)
                }
            }
        }
    }
}

/** "Observed 14:20Z · 12 min old · SPECI", or that there is no recent report. */
internal fun observedLabel(airport: HistoricalMapAirport): String {
    val metar = airport.metar ?: return "No METAR in the last 90 min"
    return buildString {
        append("Observed ").append(CellsOverlayRules.hhmmZ(metar.observationTime))
        metar.ageMin?.let { append(" · $it min old") }
        if (metar.reportType == "SPECI") append(" · SPECI")
    }
}
