package aero.flyfun.weather.ui.crosssection

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Fullscreen
import androidx.compose.material.icons.filled.ShowChart
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.style.TextAlign
import androidx.lifecycle.viewmodel.compose.viewModel
import aero.flyfun.weather.model.InspectorRows
import aero.flyfun.weather.model.SoundingProfileResponse
import aero.flyfun.weather.ui.crosssection.explore.CrossSectionExploreScreen
import aero.flyfun.weather.model.atmos3d.A3DRouteRef
import aero.flyfun.weather.model.atmos3d.atmos3dModel
import aero.flyfun.weather.ui.atmos3d.Atmos3DDialog
import aero.flyfun.weather.viewmodel.Atmos3DOpen
import android.content.res.Configuration
import aero.flyfun.weather.model.rules.CompareLayers
import aero.flyfun.weather.model.rules.CompareReadout
import aero.flyfun.weather.model.rules.CompareSelection
import aero.flyfun.weather.model.rules.CompareStatus
import aero.flyfun.weather.model.viz.CloudView
import aero.flyfun.weather.model.viz.CrossSectionPresets
import aero.flyfun.weather.model.viz.LayerFamily
import aero.flyfun.weather.ui.briefing.shortModelName
import aero.flyfun.weather.ui.skewt.SkewTDetailSection
import aero.flyfun.weather.viewmodel.BriefingViewModel
import aero.flyfun.weather.viewmodel.CompareModeController
import aero.flyfun.weather.viewmodel.CrossSectionViewModel
import aero.flyfun.weather.viewmodel.SharedPreferencesCompareStore
import android.content.Context
import kotlinx.coroutines.launch

/**
 * Full Cross-Section & Skew-T tab screen inside the 5-tab Briefing container:
 * - Syncs [BriefingViewModel] state (`routeAnalyses`, `elevation`, `snapshot`, `advisories`, `flight`,
 *   `selectedModel`, `focusIntent`) into [CrossSectionViewModel].
 * - Loads [SoundingProfileResponse] via [BriefingViewModel.loadSoundingProfile] when `selectedPointIndex`
 *   or `selectedModel` changes.
 * - Renders Model selector chips (`ECMWF`, `GFS`, `ICON-EU`, etc.), adaptive [LayerBarView],
 *   [CrossSectionReadoutBar], [CrossSectionCanvas], [RouteGraphSection], and [SkewTDetailSection]
 *   with bidirectional hover altitude sync between Cross-Section and Skew-T.
 */
@Composable
fun CrossSectionTabScreen(
    briefingViewModel: BriefingViewModel,
    crossSectionViewModel: CrossSectionViewModel = viewModel(),
    modifier: Modifier = Modifier,
) {
    val flight by briefingViewModel.flight.collectAsState()
    val selectedPack by briefingViewModel.selectedPack.collectAsState()
    val routeAnalyses by briefingViewModel.routeAnalyses.collectAsState()
    val elevation by briefingViewModel.elevation.collectAsState()
    val routeFronts by briefingViewModel.routeFronts.collectAsState()
    val snapshot by briefingViewModel.snapshot.collectAsState()
    val advisories by briefingViewModel.advisories.collectAsState()
    val briefingModel by briefingViewModel.selectedModel.collectAsState()
    val briefingModels by briefingViewModel.availableModels.collectAsState()
    val focusIntent by briefingViewModel.focusIntent.collectAsState()
    val isLoading by briefingViewModel.isLoading.collectAsState()

    val vizData by crossSectionViewModel.vizRouteData.collectAsState()
    val selectedModel by crossSectionViewModel.selectedModel.collectAsState()
    val csModels by crossSectionViewModel.availableModels.collectAsState()
    val enabledLayers by crossSectionViewModel.enabledLayers.collectAsState()
    val effectiveLayers by crossSectionViewModel.effectiveLayers.collectAsState()
    val unavailableLayers by crossSectionViewModel.unavailableLayers.collectAsState()
    val substitutedLayers by crossSectionViewModel.substitutedLayers.collectAsState()
    val cloudStyle by crossSectionViewModel.cloudStyle.collectAsState()
    // The view being drawn (#1173): a focused card's, else the pilot's pick.
    val cloudView by crossSectionViewModel.drawnCloudView.collectAsState()
    val cloudViewAvailable by crossSectionViewModel.cloudViewAvailable.collectAsState()
    val icingViewAvailable by crossSectionViewModel.icingViewAvailable.collectAsState()
    val advisoryHighlightVisible by crossSectionViewModel.advisoryHighlightVisible.collectAsState()
    val effectiveTheme by crossSectionViewModel.selectedTheme.collectAsState()
    val activePresetId by crossSectionViewModel.activePresetId.collectAsState()
    val activeEmulationId by crossSectionViewModel.activeEmulationId.collectAsState()
    val expandedFamily by crossSectionViewModel.expandedFamily.collectAsState()
    val selectedPointIndex by crossSectionViewModel.selectedPointIndex.collectAsState()
    val routeGraphVisible by crossSectionViewModel.isRouteGraphVisible.collectAsState()
    val leftMetricId by crossSectionViewModel.leftMetricId.collectAsState()
    val rightMetricId by crossSectionViewModel.rightMetricId.collectAsState()

    var scrubDistanceNm by remember { mutableStateOf<Double?>(null) }
    var hoverAltitudeFt by remember { mutableStateOf<Double?>(null) }
    var soundingProfile by remember { mutableStateOf<SoundingProfileResponse?>(null) }
    var compareProfiles by remember { mutableStateOf<Map<String, SoundingProfileResponse>>(emptyMap()) }

    // Compare mode (#1044): its own small state, persisted, never written into the shared
    // selected model (the Map tab, advisories and route graph keep reading one model).
    val context = LocalContext.current
    val compare = remember(context) {
        CompareModeController(
            SharedPreferencesCompareStore(
                context.getSharedPreferences(CompareModeController.PREFS_NAME, Context.MODE_PRIVATE),
            ),
        )
    }
    // Cloud and icing view (#1152): the saved pick is restored when the first composition is
    // applied, before the briefing-data effect below loads the route, so the first draw already
    // uses it; later picks are saved by the view model. Repeat calls are ignored.
    val cloudViewStore = remember(context) {
        SharedPreferencesCompareStore(
            context.getSharedPreferences(CrossSectionViewModel.PREFS_NAME, Context.MODE_PRIVATE),
        )
    }
    SideEffect { crossSectionViewModel.attachCloudViewStore(cloudViewStore) }
    val compareIsOn by compare.isOn.collectAsState()
    val compareLayerId by compare.layerId.collectAsState()
    val compareChoices by compare.modelChoices.collectAsState()
    val compareAgreement by compare.agreement.collectAsState()
    val compareStatus by compare.status.collectAsState()
    var compareOpenFamily by remember { mutableStateOf<LayerFamily?>(null) }
    // Bumped by Retry after an offline / error answer: the load is keyed on it too.
    var compareRetry by remember { mutableStateOf(0) }

    // 1. Sync briefing data into CrossSectionViewModel
    LaunchedEffect(routeAnalyses, elevation, selectedPack, flight, snapshot, advisories, routeFronts) {
        crossSectionViewModel.updateBriefingData(
            analyses = routeAnalyses,
            elevationProfile = elevation,
            briefingPack = selectedPack,
            flight = flight,
            snapshot = snapshot,
            advisories = advisories,
            routeFronts = routeFronts,
        )
    }

    // 2. Sync model selection from BriefingViewModel -> CrossSectionViewModel
    LaunchedEffect(briefingModel) {
        if (briefingModel.isNotBlank() && briefingModel != selectedModel) {
            crossSectionViewModel.selectModel(briefingModel)
        }
    }

    // 3. Apply any pending FocusIntent from Advisory / Observed / Digest navigation
    LaunchedEffect(focusIntent, vizData) {
        val intent = focusIntent
        if (intent != null && vizData != null) {
            // An advisory link shows one model's evidence, so it leaves compare mode (#1044).
            compare.exit()
            crossSectionViewModel.applyFocusIntent(intent)
            briefingViewModel.clearFocusIntent()
        }
    }

    val currentVizData = vizData
    val availableModels = csModels.ifEmpty { briefingModels }
    val activeModel = selectedModel.ifBlank { briefingModel.ifBlank { availableModels.firstOrNull().orEmpty() } }
    val pointIndex = (selectedPointIndex ?: 0).coerceIn(
        0,
        ((currentVizData?.points?.size ?: 1) - 1).coerceAtLeast(0),
    )

    // 4. Load SoundingProfileResponse for the selected route point and model(s). Keyed on the viz
    // data too: on a live server it arrives after the first composition, and an effect that ran
    // before it returned early and was never re-run, leaving the Skew-T empty until a point or
    // model change.
    LaunchedEffect(selectedPack, pointIndex, activeModel, availableModels, currentVizData) {
        if (activeModel.isBlank() || currentVizData == null || currentVizData.points.isEmpty()) {
            soundingProfile = null
            compareProfiles = emptyMap()
            return@LaunchedEffect
        }
        val rawPointIdx = currentVizData.points.getOrNull(pointIndex)?.pointIndex ?: pointIndex
        soundingProfile = briefingViewModel.loadSoundingProfile(rawPointIdx, activeModel)

        val compareMap = mutableMapOf<String, SoundingProfileResponse>()
        soundingProfile?.let { compareMap[activeModel] = it }
        for (m in availableModels) {
            if (m != activeModel) {
                briefingViewModel.loadSoundingProfile(rawPointIdx, m)?.let { prof ->
                    compareMap[m] = prof
                }
            }
        }
        compareProfiles = compareMap
    }

    // 5. Compare: one request per pack × model set, re-run when either changes (or compare turns
    // on); switching layer needs none. A briefing with one model keeps the stored choice but
    // shows the single-model view.
    val compareOn = compareIsOn && availableModels.size >= CompareSelection.MINIMUM_MODELS
    val compareModels = CompareSelection.includedModels(compareChoices, availableModels)
    val compareKey = if (compareOn) briefingViewModel.compareRequestKey(compareModels) else null
    // All models go as [], the entry the offline bundle carries (#1046).
    val compareRequestModels = CompareSelection.requestModels(compareChoices, availableModels)
    val compareSubset = CompareSelection.isSubset(compareChoices, availableModels)
    LaunchedEffect(compareKey, compareRetry) {
        val key = compareKey ?: return@LaunchedEffect
        compare.load(key) { briefingViewModel.loadCompareAgreement(compareRequestModels) }
    }
    val preferredCompareLayer = { family: LayerFamily ->
        val graded = CrossSectionPresets.deriveGradedMethods(enabledLayers)
        CompareLayers.preferredLayer(family, graded.cloudExtent, graded.icing, graded.convective)
    }
    val compareLayer = CompareLayers.layerOrDefault(compareLayerId)

    if (currentVizData == null || currentVizData.points.isEmpty()) {
        Box(
            modifier = modifier
                .fillMaxSize()
                .padding(24.dp),
            contentAlignment = Alignment.Center,
        ) {
            if (isLoading) {
                Column(
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    CircularProgressIndicator()
                    Text(
                        text = "Loading route cross-section…",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            } else {
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f),
                    border = BorderStroke(0.5.dp, MaterialTheme.colorScheme.outlineVariant),
                ) {
                    Column(
                        modifier = Modifier.padding(20.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Icon(
                            imageVector = Icons.Default.ShowChart,
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.primary,
                            modifier = Modifier.size(32.dp),
                        )
                        Text(
                            text = "No Cross-Section Data Available",
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = FontWeight.Bold,
                        )
                        Text(
                            text = "Refresh the briefing pack to generate vertical atmospheric cross-sections and Skew-T soundings.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
        }
        return
    }

    val activePresetInterpretation = CrossSectionPresets.ADVISORY_PRESETS
        .firstOrNull { it.id == activePresetId }
        ?.interpretation

    val waypointLabels = remember(currentVizData.points, currentVizData.waypoints) {
        currentVizData.points.map { pt ->
            pt.waypointIcao?.takeIf { it.isNotBlank() }
                ?: currentVizData.waypoints
                    .firstOrNull { kotlin.math.abs(it.distanceNm - pt.distanceNm) <= 1.5 }
                    ?.icao
                ?: ""
        }
    }

    // Full-screen Explore (#963): opened by the expand button, and on a phone by turning it
    // sideways (it closes again when turned back). Never forces the orientation.
    val configuration = LocalConfiguration.current
    val isPhone = configuration.smallestScreenWidthDp < 600
    val isLandscape = configuration.orientation == Configuration.ORIENTATION_LANDSCAPE
    var exploreOpen by rememberSaveable { mutableStateOf(false) }
    // The 3D Synoptic view with this flight's route (#1089), opened by the 3D button: shown when
    // the briefing has a flight path and the pack a timestamp.
    var open3D by remember { mutableStateOf<Atmos3DOpen?>(null) }
    val atmos3dApi = briefingViewModel.apiClient
    val packTimestamp = selectedPack?.fetchTimestamp.orEmpty()
    val route3DOpen = flight?.id?.takeIf {
        atmos3dApi != null && routeAnalyses?.flightPath != null && packTimestamp.isNotEmpty()
    }?.let { Atmos3DOpen.Route(atmos3dModel(activeModel), A3DRouteRef(it, packTimestamp)) }
    open3D?.let { at ->
        if (atmos3dApi != null) Atmos3DDialog(atmos3dApi, at) { open3D = null }
    }
    // Whether a served 3D run still has this flight's departure step (runs are kept ~2 days):
    // asked once per pack. Keyed by the route it was asked for, so a stale answer never shows;
    // a failure leaves the button usable (the 3D view explains what it can).
    val route3DToken = route3DOpen?.ref?.token
    var route3DUncovered by remember { mutableStateOf<Pair<String, String>?>(null) }
    LaunchedEffect(route3DToken) {
        val ref = route3DOpen?.ref
        if (ref == null || atmos3dApi == null) {
            route3DUncovered = null
            return@LaunchedEffect
        }
        if (route3DUncovered?.first != ref.token) route3DUncovered = null
        val r = runCatching { atmos3dApi.getRoute3d(ref.flightId, ref.packTimestamp) }
            .onFailure { if (it is kotlinx.coroutines.CancellationException) throw it }
            .getOrNull() ?: return@LaunchedEffect
        route3DUncovered = r.uncoveredNote?.let { ref.token to it }
    }
    val route3DNote = route3DUncovered?.takeIf { it.first == route3DToken }?.second
    LaunchedEffect(isLandscape, isPhone) {
        if (isPhone) exploreOpen = isLandscape
    }
    var inspectorRows by remember { mutableStateOf<InspectorRows?>(null) }
    var inspectorLoading by remember { mutableStateOf(false) }
    val inspectorKey = briefingViewModel.inspectorRequestKey()
    LaunchedEffect(inspectorKey, exploreOpen) {
        if (!exploreOpen || inspectorKey == null) return@LaunchedEffect
        inspectorLoading = true
        inspectorRows = try {
            briefingViewModel.loadInspectorRows()
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (_: Exception) {
            null // older server or offline without a cached copy: the chip readout shows instead
        }
        inspectorLoading = false
    }

    val scrollState = rememberScrollState()
    val coroutineScope = androidx.compose.runtime.rememberCoroutineScope()

    // What the agreement says at the cursor, or null outside compare mode.
    val compareChips: List<String>? = if (!compareOn) {
        null
    } else {
        val agreement = compareAgreement
        if (agreement == null) {
            listOfNotNull(CompareReadout.emptyMessage(compareStatus, compareSubset))
        } else {
            val scrub = scrubDistanceNm
            val point = if (scrub != null) {
                currentVizData.points.minByOrNull { kotlin.math.abs(it.distanceNm - scrub) }
            } else {
                currentVizData.points.getOrNull(pointIndex)
            }
            point?.let {
                CompareReadout.chips(agreement, compareLayer, it.pointIndex, hoverAltitudeFt) { m -> m.shortModelName() }
            }.orEmpty()
        }
    }

    // The layer bar, shared by the tab and the full-screen Explore controls (#963).
    val layerBar: @Composable () -> Unit = {
        LayerBarView(
            enabledLayers = enabledLayers,
            effectiveLayers = effectiveLayers,
            unavailableLayers = unavailableLayers,
            substitutedLayers = substitutedLayers,
            cloudStyle = cloudStyle,
            userThemeId = effectiveTheme.id,
            activeEmulationId = activeEmulationId,
            activePresetId = activePresetId,
            expandedFamily = expandedFamily,
            availableModels = availableModels,
            selectedModel = activeModel,
            onSelectModel = { model ->
                // Picking a model always leaves compare and shows that model.
                compare.exit()
                crossSectionViewModel.selectModel(model)
                briefingViewModel.selectModel(model)
            },
            compareOn = compareOn,
            compareCount = compareModels.size,
            onEnterCompare = {
                compare.enter(activePresetId, preferredCompareLayer)
                compareOpenFamily = null
            },
            onApplyAdvisoryPreset = { presetId ->
                val preset = CrossSectionPresets.ADVISORY_PRESETS.firstOrNull { it.id == presetId }
                if (preset != null) {
                    crossSectionViewModel.applyAdvisoryPreset(preset)
                }
            },
            onApplyEmulation = { emulationId ->
                crossSectionViewModel.applyEmulationById(emulationId)
            },
            onSetUserTheme = { themeId ->
                crossSectionViewModel.setThemeById(themeId)
            },
            onToggleExpandedFamily = { family ->
                crossSectionViewModel.toggleExpandedFamily(family)
            },
            onSelectFamilyMethod = { family, methodOrLayer ->
                crossSectionViewModel.selectFamilyMethod(family, methodOrLayer)
            },
            onSetCloudStyle = { style ->
                crossSectionViewModel.setCloudStyle(style)
            },
            onToggleLayer = { layerId ->
                crossSectionViewModel.toggleLayer(layerId)
            },
            cloudView = cloudView,
            cloudViewAvailable = cloudViewAvailable,
            icingViewAvailable = icingViewAvailable,
            onSetCloudView = { view -> crossSectionViewModel.setCloudView(view) },
            hasAdvisoryHighlight = currentVizData.advisoryHighlights != null,
            advisoryHighlightOn = advisoryHighlightVisible,
            onToggleAdvisoryHighlight = { crossSectionViewModel.toggleAdvisoryHighlightVisible() },
        )
    }

    Column(
        modifier = modifier
            .fillMaxSize()
            .verticalScroll(scrollState)
            .padding(horizontal = 10.dp, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        // 1. Unified Layer Bar (Model pills + Focus/Emulate/Theme + Pinned Options button + Wrapping 7-Family Grid)
        layerBar()

        // 2. Cockpit Readout Strip (with Sounding › quick-jump pill)
        CrossSectionReadoutBar(
            vizData = currentVizData,
            selectedPointIndex = pointIndex,
            scrubDistanceNm = scrubDistanceNm,
            hoverAltitudeFt = hoverAltitudeFt,
            effectiveLayers = effectiveLayers,
            compareChips = compareChips,
            onOpenSounding = {
                coroutineScope.launch {
                    scrollState.animateScrollTo(scrollState.maxValue)
                }
            },
        )

        // 3. The route in the 3D Synoptic view (#1089), and full-screen Explore (#963).
        // Compare mode is not in Explore v1.
        if (route3DOpen != null || !compareOn) {
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                route3DOpen?.let { open ->
                    // Greyed out (not tappable) when no 3D run covers the flight any more, with
                    // the server's note under the row.
                    TextButton(
                        onClick = { open3D = open },
                        enabled = route3DNote == null,
                        modifier = Modifier.testTag("crossSection3DButton")
                            .semantics {
                                contentDescription = "Route in the 3D Synoptic view"
                                route3DNote?.let { stateDescription = it }
                            },
                    ) {
                        Text("3D")
                    }
                }
                if (!compareOn) {
                    TextButton(
                        onClick = { exploreOpen = true },
                        modifier = Modifier.testTag("crossSectionExpand"),
                    ) {
                        Icon(Icons.Default.Fullscreen, contentDescription = null, modifier = Modifier.size(18.dp))
                        Text("Explore", modifier = Modifier.padding(start = 4.dp))
                    }
                }
            }
            route3DNote?.let { note ->
                Text(
                    note,
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    textAlign = TextAlign.End,
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp)
                        .padding(bottom = 4.dp).testTag("crossSection3DNote"),
                )
            }
        }

        // 4. Interactive Cross-Section Canvas
        CrossSectionCanvas(
            vizData = currentVizData,
            effectiveLayers = effectiveLayers,
            cloudStyle = cloudStyle,
            theme = effectiveTheme,
            selectedModel = activeModel,
            scrubDistanceNm = scrubDistanceNm,
            selectedPointIndex = pointIndex,
            hoverAltitudeFt = hoverAltitudeFt,
            onScrubDistanceChanged = { distNm ->
                scrubDistanceNm = distNm
            },
            onSelectPointIndex = { idx ->
                crossSectionViewModel.selectPoint(idx)
                briefingViewModel.setActivePointIndex(idx)
            },
            onHoverAltitudeChanged = { altFt ->
                hoverAltitudeFt = altFt
            },
            showAdvisoryHighlight = advisoryHighlightVisible,
            compare = if (compareOn) {
                CompareCanvasLayer(
                    compareLayer, compareAgreement, CompareReadout.emptyMessage(compareStatus, compareSubset),
                )
            } else {
                null
            },
            modifier = Modifier.testTag("crossSectionCanvas"),
        )

        // 4b. Compare mode's controls under the chart (#1044): legend, family chips as a
        // pick-one, the model chips. The route graph and Skew-T below still show one model.
        if (compareOn) {
            CompareBarView(
                layer = compareLayer,
                availableModels = availableModels,
                includedModels = compareModels,
                canExclude = { m -> CompareSelection.canExclude(compareChoices, m, availableModels) },
                openFamily = compareOpenFamily,
                onSelectFamily = { family -> compare.selectFamily(family, preferredCompareLayer) },
                onOpenFamily = { family -> compareOpenFamily = family },
                onSelectLayer = { id -> compare.selectLayer(id) },
                onToggleModel = { m -> compare.toggleModel(m, availableModels) },
            )
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    // Compare draws the route only, whatever the corridor picker says (#1137).
                    text = "Route graph and sounding below: ${activeModel.shortModelName()}" +
                        if (cloudViewAvailable && cloudView != CloudView.ROUTE) " · Compare shows the route only" else "",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(horizontal = 4.dp).weight(1f),
                )
                if (compareStatus == CompareStatus.OFFLINE && compareSubset) {
                    // Only the default set is in the offline bundle (#1046).
                    TextButton(onClick = { compare.includeAll(availableModels) }) { Text("Use all models") }
                }
                if (compareStatus == CompareStatus.OFFLINE || compareStatus == CompareStatus.ERROR) {
                    TextButton(onClick = { compareRetry++ }) { Text("Retry") }
                }
            }
        }

        // 5. Pixel-Aligned Route Graph Canvas + Controls
        RouteGraphSection(
            vizData = currentVizData,
            visible = routeGraphVisible,
            leftMetricId = leftMetricId,
            rightMetricId = rightMetricId,
            scrubDistanceNm = scrubDistanceNm,
            selectedPointIndex = pointIndex,
            theme = effectiveTheme,
            onToggleVisible = { visible ->
                crossSectionViewModel.setRouteGraphVisible(visible)
            },
            onSelectMetrics = { leftId, rightId ->
                if (leftId != null) crossSectionViewModel.setLeftMetric(leftId)
                if (rightId != null) crossSectionViewModel.setRightMetric(rightId)
            },
            onScrubDistanceChanged = { distNm ->
                scrubDistanceNm = distNm
            },
            onSelectPointIndex = { idx ->
                crossSectionViewModel.selectPoint(idx)
                briefingViewModel.setActivePointIndex(idx)
            },
        )

        // 6. Interactive Skew-T Log-P Detail Section (with bidirectional hover altitude sync)
        SkewTDetailSection(
            profile = soundingProfile,
            compareProfiles = compareProfiles,
            waypoints = waypointLabels,
            selectedPointIndex = pointIndex,
            totalPoints = currentVizData.points.size,
            selectedModel = activeModel,
            availableModels = availableModels,
            cruiseAltitudeFt = currentVizData.cruiseAltitudeFt.toInt(),
            externalHoverAltitudeFt = hoverAltitudeFt,
            activePresetInterpretation = activePresetInterpretation,
            onSelectPointIndex = { idx ->
                crossSectionViewModel.selectPoint(idx)
                briefingViewModel.setActivePointIndex(idx)
            },
            onSelectModel = { model ->
                crossSectionViewModel.selectModel(model)
                briefingViewModel.selectModel(model)
            },
            onHoverAltitudeChanged = { altFt ->
                hoverAltitudeFt = altFt
            },
        )

        Spacer(modifier = Modifier.height(16.dp))
    }

    if (exploreOpen && !compareOn) {
        CrossSectionExploreScreen(
            vizData = currentVizData,
            effectiveLayers = effectiveLayers,
            cloudStyle = cloudStyle,
            theme = effectiveTheme,
            selectedModel = activeModel,
            showAdvisoryHighlight = advisoryHighlightVisible,
            selectedPointIndex = pointIndex,
            onSelectPointIndex = { idx ->
                crossSectionViewModel.selectPoint(idx)
                briefingViewModel.setActivePointIndex(idx)
            },
            inspectorRows = inspectorRows,
            inspectorLoading = inspectorLoading,
            soundingProfile = soundingProfile,
            controls = layerBar,
            onClose = { exploreOpen = false },
        )
    }
}
