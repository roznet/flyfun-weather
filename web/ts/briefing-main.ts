/** Briefing page entry point — wires store, UI manager, and event handlers. */

import { fetchCurrentUser } from './adapters/auth-adapter';
import { briefingStore, effectiveThemeId, type BriefingState } from './store/briefing-store';
import * as api from './adapters/api-adapter';
import * as ui from './managers/briefing-ui';
import { fetchDebriefReport } from './adapters/debrief-adapter';
import { mountDebriefSection, type DebriefSectionHandle } from './components/debrief-section';
import { initDonateNudge } from './managers/donate-nudge-ui';
import { renderAdvisories, renderAltitudeTablePopup, setLiveAdvisoryCatalog, type AltitudeOverrideConfig, type AltTimeToggleConfig, type ProfileSelectorConfig } from './managers/advisories-ui';
import { overlayAltitudeStatuses } from './helpers/altitude-diff';
import { improvingCount, invertAdvisoryStatus, isWorseCandidate } from './helpers/time-scenario-display';
import { departureMs, formatHhmmZ, isInLiveWindow, isLiveWindowPast, isoToMs, lateLiveWindowEndMs, LIVE_WINDOW_BEFORE_H, liveDeparture } from './helpers/live-layer';
import type { FlightResponse, ForecastSnapshot, LiveFocus, LiveLayer, LiveTickResponse, RecapResponse } from './store/types';
import {
  forecastLaneBands,
  isReplaying,
  modeBarText,
  observedLive,
  recapTimePoints,
  snapshotAtTick,
  tickForRoutePoint,
  tickTimePoints,
} from './helpers/debrief-replay';
import { GRID_WIDE_PX, modeBarHtml, mountRecap, tickStepperHtml, type RecapHandle } from './visualization/observed/recap-view';
import { fetchProfiles, type ProfileResponse } from './adapters/profiles-adapter';
import { fetchAdvisoryCatalog, foldBriefingUpdates, ENGINE_METHOD_DEFAULTS_FALLBACK, type BriefingUpdates, type EngineMethodDefaults } from './adapters/preferences-adapter';
import type { DisplayMode } from './types/metrics';
import { API_BASE, copyFlightShareLink, redirectToLogin, renderUserInfo, initModelCatalog, isFlightPast, formatDepartureTime, escapeHtml } from './utils';
import { pressureToAltitudeFt } from './utils/atmo';
import { SKEWT_OVERLAYS } from './visualization/skewt/overlay-bands';
import { getVariableById } from './visualization/skewt/variable-panel';
import { getMetric, renderCompactThresholdStrip } from './helpers/metrics-helper';
import { hideMetricInfo, initInfoPopup, showMetricInfo, showPopupContent } from './components/info-popup';
import { highlightRatingKey, mountNutshell } from './visualization/observed/nutshell-view';
import { mountRibbon, stormDetailHtml } from './visualization/observed/ribbon-view';
import { openFlexibilityExplainer } from './components/flexibility-explainer';
import { CrossSectionRenderer } from './visualization/cross-section/renderer';
import type { LayerGroup, VizRouteData } from './visualization/types';
import { extractVizData, getUnavailableLayers, hasCorridorCloud, hasCorridorIcing } from './visualization/data-extract';
import { getAllLayers, getCompactLayerOverrides, getPreset, methodsFromPreset } from './visualization/cross-section/layer-registry';
import {
  isAdvisoryPreset,
  getAdvisoryPreset,
  getPresetForAdvisory,
  resolveAdvisoryPreset,
  advisoryPresetInterpretation,
  hasObservedData,
} from './visualization/cross-section/advisory-presets';
import { applyNwpFallback, getSubstitutedLayers } from './visualization/cross-section/nwp-fallback';
import {
  advisoryMethodOverrides,
  deriveGradedMethods,
  deriveHighlights,
  effectiveCloudView,
  findAdvisory,
  peakPointPosition,
  representativeModel,
} from './visualization/cross-section/advisory-highlights';
import { renderVizControls, renderRouteGraphControls, renderCompareControls, type MapForecastOverlayControls } from './visualization/controls/panel';
import { corridorBounds, fetchObservedFlashes, fetchObservedFrames, fetchObservedLegends, type ObservedFlashPoint } from './visualization/route-map/observed-overlay';
import { SATELLITE_SOURCE, OBSERVED_OVERLAY_OPTIONS, isTiledSource, resolveObservedSelection, type ObservedFramesInfo } from './visualization/route-map/observed-overlay-geometry';
import { attachInteraction, type InteractionHandle } from './visualization/cross-section/interaction';
import { CompareSectionRenderer, type CompareModelData } from './visualization/cross-section/compare-renderer';
import { attachCompareInteraction, type CompareInteractionHandle } from './visualization/cross-section/compare-interaction';
import { getComparableLayer } from './visualization/cross-section/compare-layers';
import { RouteGraphRenderer } from './visualization/route-graph/renderer';
import { getMetricById, METRIC_NONE } from './visualization/route-graph/metrics';
import { attachRouteGraphInteraction, type RouteGraphInteractionHandle } from './visualization/route-graph/interaction';
import { RouteMapRenderer, type MapFrontLine } from './visualization/route-map/renderer';
import { fetchHewsonFronts } from './adapters/hewson-map-adapter';
import type { RouteFrontsManifest } from './types/fronts';
import { resolveMapMetric } from './visualization/route-map/metrics';
import { fetchForecastMap, fetchAvailableDays, type ForecastMapResponse, type DayAvailability } from './adapters/maps-adapter';
import { FORECAST_METRICS, type ForecastMetric } from './visualization/weather-map-format';
import { resolveOverlaySlot, formatForecastTime, forecastMapUrl } from './visualization/route-map/forecast-overlay';
import { route3dMapUrl } from './visualization/synoptic-url';
import { fetchRoute3D, routeCovered } from './visualization/atmos3d/route';
import { attachMapInteraction, type MapInteractionHandle } from './visualization/route-map/interaction';
import { renderMapChrome, type MapChromeObserved } from './visualization/route-map/map-chrome';
import { forecastLegend } from './visualization/weather-map';
import { initTheme } from './theme';
import { setUnitsPreference, setFlightRegion, regionFromIcaos } from './units';
import { track, trackOncePerBriefing, setBriefingContext, EVENTS } from './analytics/track';
import { initI18n, t } from './i18n/i18n';
import { SkewTRenderer } from './visualization/skewt/renderer';
import { renderSkewtOverlayControls, renderSkewtCompareControls } from './visualization/skewt/overlay-controls';
import { attachSkewTInteraction, attachSkewTCompareInteraction, type SkewTInteractionHandle, type SkewTCompareInteractionHandle } from './visualization/skewt/interaction';
import { SkewTCompareRenderer, type CompareModelDataset as SkewtCompareModelDataset } from './visualization/skewt/compare-renderer';
import { getActiveTheme } from './visualization/cross-section/theme';
import { startBriefingTour, maybeAutoStartBriefingTour } from './tour/briefing-tour';
import { maybeOfferTour } from './tour/tour-offer';
import { initBriefingLayout, initSectionFocus, focusedSection } from './managers/sidebar-layout';


// --- Cross-section config snapshot (analytics, #232) -----------------------
// Build the ``xsection.viewed`` snapshot props from current store state. Read
// at the briefing.opened lifecycle point (after vizSettings hydrated from
// localStorage + preset resolved) so it reflects what's actually on screen,
// not defaults. All values are low-cardinality enums/ids/bools; ``layers`` is
// the bounded set of enabled layer ids. Keep keys in sync with
// ``XSECTION_SCALAR_DIMENSIONS`` / ``XSECTION_SET_DIMENSIONS`` in events.py.
function buildXsectionSnapshotProps(
  s: BriefingState,
): Record<string, string | number | boolean | string[]> {
  const v = s.vizSettings;
  // A layer is enabled unless explicitly set to ``false`` (mirrors the store's
  // own toggle semantics in toggleLayer).
  const layers = Object.keys(v.enabledLayers).filter(
    (id) => v.enabledLayers[id] !== false,
  );
  return {
    // What is drawn, not the stored preference: an emulation supplies its own.
    theme: effectiveThemeId(v),
    preset: v.activePreset ?? 'custom',
    layout: v.layout,
    cloud_style: v.cloudStyle ?? 'square',
    display_mode: s.displayMode,
    model: s.selectedModel,
    route_graph_visible: v.routeGraphVisible,
    map_fronts_visible: v.mapFrontsVisible ?? false,
    route_graph_left_metric: v.routeGraphLeftMetric,
    route_graph_right_metric: v.routeGraphRightMetric,
    map_color_metric: v.mapColorMetric,
    layers,
  };
}


// --- Route-map gated front lines (#196) -----------------------
// The 2-D TFP=0 front axes for the *selected* model, drawn on the route map when
// the fronts layer is on. Reuses the same precomputed Hewson snapshot + the same
// FrontGateConfig the advisory used (recorded in route_fronts.json), so the line
// and the advisory grade share a gate. Drawn across ALL stored levels (so a low
// warm front at 850/925 gets a line, not just the mid cold front at the primary
// level) and clipped to the route corridor by the renderer. Switching the model
// re-fetches.
let lastFrontLinesKey = '';

// Account-level "Briefing updates" setting, folded from notify_scope +
// notify_change_only once preferences load. Drives the per-flight bell's
// "Default resolves to…" hint. Defaults to the account default until prefs land.
let accountBriefingUpdates: BriefingUpdates = 'changes';

// Cross-surface badge: fire `POST /flights/{id}/seen` once per (flight, pack)
// when the owner opens a briefing, so the badge clears and a silent badge-sync
// push drops it on the user's devices. Guarded because the render block below
// runs on every store update — without this we'd POST on every re-render.
let lastMarkedSeenKey: string | null = null;
function maybeMarkFlightSeen(flightId: string, packTimestamp: string): void {
  const key = `${flightId}:${packTimestamp}`;
  if (key === lastMarkedSeenKey) return;
  lastMarkedSeenKey = key; // optimistic: don't retry-storm on a flaky POST
  void api.markFlightSeen(flightId).catch(() => {
    // Best-effort — a missed mark-seen just leaves the badge until the next
    // open (a fresh page load resets this guard).
  });
}

interface FrontLevelSpec { level: number; hour: number; }

/** Resolve the per-level fetch plan for one model from the manifest, or null if
 *  it can't pin a snapshot. One entry per stored level (each carries its own
 *  forecast hour). */
function frontLineSpec(
  routeFronts: RouteFrontsManifest | null,
  model: string,
): { init: string; gate: string; levels: FrontLevelSpec[] } | null {
  if (!routeFronts) return null;
  const init = routeFronts.snapshot_inits?.[model];
  if (!init) return null;
  const analyses = routeFronts.per_model?.[model] ?? [];
  if (analyses.length === 0) return null;
  const gate = typeof routeFronts.gate_config?.name === 'string'
    ? routeFronts.gate_config.name : 'default';
  const levels = analyses.map(a => ({ level: a.level_hPa, hour: Math.round(a.hour) }));
  return { init, gate, levels };
}

/** Fetch + draw the selected model's gated front lines across all stored levels
 *  (cached by snapshot slice so unrelated re-renders don't refetch). Clears
 *  stale lines on model switch. */
function updateMapFrontLines(
  routeFronts: RouteFrontsManifest | null,
  model: string,
  visible: boolean,
  renderer: RouteMapRenderer,
): void {
  // Layer off: renderer.showFronts already suppresses drawing; keep any cached
  // lines so re-enabling is instant (no refetch).
  if (!visible) return;
  const spec = frontLineSpec(routeFronts, model);
  if (!spec) {
    if (lastFrontLinesKey !== '') {
      lastFrontLinesKey = '';
      renderer.setFrontLines(null);
      renderer.refreshFronts();
    }
    return;
  }
  const key = `${model}|${spec.init}|${spec.gate}|`
    + spec.levels.map(l => `${l.level}@${l.hour}`).join(',');
  if (key === lastFrontLinesKey) return;  // already fetched/drawn for this slice
  lastFrontLinesKey = key;
  renderer.setFrontLines(null);
  renderer.refreshFronts();  // drop the previous model's lines immediately
  // One request per level; tag each axis with its level for altitude styling.
  Promise.all(spec.levels.map(l =>
    fetchHewsonFronts({ model, init: spec.init, level: l.level, hour: l.hour, gate: spec.gate, minLengthKm: 150 })
      .then(resp => resp.fronts.map((f): MapFrontLine => ({ ...f, level_hPa: l.level })))
      .catch(() => [] as MapFrontLine[]),
  )).then((perLevel) => {
    if (lastFrontLinesKey !== key) return;  // superseded by a newer selection
    const all = perLevel.flat();
    renderer.setFrontLines(all.length ? all : null);
    renderer.refreshFronts();
  });
}

// --- Airport forecast overlay (#424) ---
//
// The forecast horizon and the sample hours each day offers are read from the
// server's grid (`fetchAvailableDays`), not restated here — the grid is not
// rectangular and designs/forecast-page.md is explicit that the client must not
// hardcode it. The pure slot/hour/url math lives in route-map/forecast-overlay.ts
// (unit-tested). The snapshot payload holds every model per airport, so switching
// the briefing model or the overlay metric is a pure client recolour — only a new
// day/hour slice hits the API, cached by slice.
let availableDaysCache: DayAvailability[] | null = null;
let availableDaysPending = false;

interface ForecastOverlayCache { key: string; data: ForecastMapResponse | null; }
let forecastOverlayCache: ForecastOverlayCache | null = null;

// After a fetch failure, back off instead of caching a permanent "gave up"
// sentinel — so a transient network blip during load doesn't disable the
// overlay for the rest of the session, but a persistent error doesn't hammer
// the endpoint on every re-render (e.g. an altitude-slider drag).
const FORECAST_RETRY_BACKOFF_MS = 30_000;
// Two independent retry policies: the one-shot day-grid load and the per-slice
// forecast fetch back off separately so one's failure never inherits the other's
// window (e.g. if day-grid revalidation is ever added).
let dayGridRetryAt = 0;
let sliceRetryAt = 0;

/** The overlay metric, validated against the served catalog. A persisted
 *  localStorage value that no longer matches a catalog metric (e.g. after a
 *  rename) resets to the default instead of indexing into `undefined` and
 *  crashing the marker loop — mirrors the `getMapMetricById(id) ?? null`
 *  fallback the sibling map metrics use. */
function overlayMetric(raw: string | undefined): ForecastMetric {
  return raw && (FORECAST_METRICS as readonly string[]).includes(raw)
    ? (raw as ForecastMetric)
    : 'flight_category';
}

/** Overlay control state for the current flight, or `undefined` when the flight
 *  is outside the server-advertised horizon (the control cluster is then hidden).
 *  `undefined` too until the day grid has loaded. */
function forecastOverlayControls(state: BriefingState): MapForecastOverlayControls | undefined {
  if (!availableDaysCache) return undefined;
  const slot = resolveOverlaySlot(state.flight?.departure_time, availableDaysCache, new Date());
  if (!slot) return undefined;
  const metric = overlayMetric(state.vizSettings.mapForecastMetric);
  const key = `${slot.day}:${slot.hour}`;
  const data = forecastOverlayCache?.key === key ? forecastOverlayCache.data : null;
  return {
    available: true,
    visible: state.vizSettings.mapForecastOverlayVisible ?? true,
    metric,
    timeLabel: data ? formatForecastTime(data.forecast_time) : undefined,
    fullMapUrl: forecastMapUrl(slot, state.selectedModel, metric),
    modelSupported: slot.models.includes(state.selectedModel),
    model: state.selectedModel,
  };
}

/** Patch the forecast-time label on the live controls row once the snapshot
 *  loads, without re-rendering the whole row. */
function patchForecastTimeLabel(label: string): void {
  const el = document.getElementById('map-forecast-time');
  if (el) el.textContent = label;
}

/** Fetch (once, cached) + draw the airport forecast overlay for the flight's
 *  nearest snapshot time. Sets the model/metric every call (cheap recolour);
 *  only a new day/hour slice triggers a request. `requestRerender` fires once,
 *  when the day grid first lands, so the overlay + its controls appear. */
// --- Observed overlay (#574) ---
//
// Flashes are fetched once per corridor and cached: the payload changes only
// when a new frame lands, and re-requesting on every map re-render (altitude
// slider drags, model switches) would spend a request per frame of a drag.
let observedFlashCache: ObservedFlashPoint[] | null = null;
let observedFlashKey: string | null = null;
let observedFlashPending = false;

// Frame listings for the tiled layers (#652): the last one received per source
// keeps drawing while a refresh is in flight, so a TTL expiry never flickers
// the map back to the corridor image. Refreshed on render (60 s TTL inside
// fetchObservedFrames) and by a light visible-tab tick, so a new radar frame
// (every 5 min) appears without waiting for some other re-render.
const observedFramesLast = new Map<string, ObservedFramesInfo>();
// Per source: a refresh in flight for the radar must not swallow a request for
// the satellite made by toggling it on mid-fetch.
const observedFramesPending = new Set<string>();
const observedFramesFetchedAt = new Map<string, number>();
let observedFramesTimer: ReturnType<typeof setInterval> | null = null;
// What the latest render wanted, for the tick (which has no render context).
let observedFramesWanted: string[] = [];
let observedFramesRerender: () => void = () => {};
// The renderer to re-check the cell overlay on (null when cells are off).
let observedCellsRenderer: RouteMapRenderer | null = null;
const OBSERVED_FRAMES_REFRESH_MS = 60_000;
const OBSERVED_FRAMES_TICK_MS = 120_000;

function refreshObservedFrames(sources: string[], requestRerender: () => void): void {
  const now = Date.now();
  const due = sources.filter((source) => !observedFramesPending.has(source)
    && (!observedFramesLast.has(source)
      || now - (observedFramesFetchedAt.get(source) ?? 0) >= OBSERVED_FRAMES_REFRESH_MS));
  for (const source of due) {
    observedFramesPending.add(source);
    fetchObservedFrames(source)
      .then((info) => {
        observedFramesFetchedAt.set(source, Date.now());
        if (!info) return;  // keep the last listing over a failed refresh
        const before = observedFramesLast.get(source);
        observedFramesLast.set(source, info);
        if (before?.frames[0]?.stamp !== info.frames[0]?.stamp || before?.stale !== info.stale) {
          requestRerender();
        }
      })
      .finally(() => { observedFramesPending.delete(source); });
  }
}

/** Which imagery sources this briefing carries, keyed by source id. */
function observedAvailability(data: VizRouteData): Record<string, boolean> {
  const o = data.observed;
  return {
    opera_dbzh: !!o?.reflectivity,
    opera_rate: !!o?.rainRate,
    eumetsat_ctth: !!o?.cloudTops,
    eumetsat_ctth_temp: !!o?.cloudTops,
  };
}

/** The LAYERS menu's Observed section, or `null` when nothing was collected. */
function observedChromeState(data: VizRouteData, settings: BriefingState['vizSettings']): MapChromeObserved | null {
  const o = data.observed;
  if (!o || !(o.reflectivity || o.rainRate || o.cloudTops || o.lightning)) return null;
  const available = observedAvailability(data);
  const needs: Record<string, boolean> = {
    reflectivity: !!o.reflectivity, rainRate: !!o.rainRate, cloudTops: !!o.cloudTops,
  };
  return {
    options: OBSERVED_OVERLAY_OPTIONS
      .filter((opt) => !opt.needs || needs[opt.needs])
      .map((opt) => ({ id: opt.id, label: t(opt.labelKey) })),
    selected: resolveObservedSelection(settings.observedOverlay, available),
    satellite: settings.observedSatellite !== false,
    lightning: o.lightning ? settings.observedLightning !== false : null,
    cells: settings.observedCells === true,
    opacity: settings.observedOverlayOpacity ?? 0.75,
  };
}

// Hide on the route map (#998): this page view only, not persisted. Hidden
// also widens the map (the cross-section steps aside), Show restores it.
let mapChromeHidden = false;

function updateObservedOverlay(
  data: VizRouteData,
  renderer: RouteMapRenderer,
  requestRerender: () => void,
): void {
  const observed = data.observed;
  if (!observed) {
    renderer.setObservedSource(null);
    renderer.setObservedCells(false);
    renderer.setObservedFlashes([]);
    renderer.refreshObserved();
    return;
  }

  // The pilot's pick, falling back only when the chosen source is not in this
  // briefing. Reflectivity is the default elsewhere: highest cadence, and the
  // one that answers "is that cell on my route".
  const settings = briefingStore.getState().vizSettings;
  const wanted = resolveObservedSelection(settings.observedOverlay, observedAvailability(data));
  // Lightning is points with its own toggle (#998), drawn with any imagery.
  const showFlashes = settings.observedLightning !== false && !!observed.lightning;
  const imagery = wanted || null;
  renderer.setObservedSource(imagery);
  renderer.setObservedOpacity(briefingStore.getState().vizSettings.observedOverlayOpacity ?? 0.75);

  // Tiled layers (#652): radar tiles + the satellite underlay draw from frame
  // listings fetched here; until one arrives the radar uses the corridor image.
  const showSatellite = briefingStore.getState().vizSettings.observedSatellite !== false;
  renderer.setObservedSatellite(showSatellite);
  renderer.setObservedCells(briefingStore.getState().vizSettings.observedCells === true);
  const tiled = [
    ...(isTiledSource(imagery) ? [imagery as string] : []),
    ...(showSatellite ? [SATELLITE_SOURCE] : []),
  ];
  renderer.setObservedFrames(new Map(
    tiled.filter((s) => observedFramesLast.has(s)).map((s) => [s, observedFramesLast.get(s)!]),
  ));
  observedFramesWanted = tiled;
  observedFramesRerender = requestRerender;
  refreshObservedFrames(tiled, requestRerender);
  observedCellsRenderer = briefingStore.getState().vizSettings.observedCells === true ? renderer : null;
  if (!observedFramesTimer && (tiled.length || observedCellsRenderer)) {
    // Only re-renders when a listing's newest frame actually changed.
    observedFramesTimer = setInterval(() => {
      if (document.visibilityState !== 'visible') return;
      refreshObservedFrames(observedFramesWanted, observedFramesRerender);
      // The cell overlay has its own frames (and can go stale while the radar
      // listing does not change): re-check it on the same visible-tab tick.
      observedCellsRenderer?.refreshObserved();
    }, OBSERVED_FRAMES_TICK_MS);
  }
  // Fetched once and cached; a failure costs the scale, not the overlay.
  void fetchObservedLegends().then((legends) => {
    renderer.setObservedLegends(legends);
    renderer.refreshObserved();
  });

  const bounds = corridorBounds(data, observed.radiusNm);
  if (!showFlashes || !observed.lightning || !bounds) {
    renderer.setObservedFlashes([]);
    renderer.refreshObserved();
    return;
  }

  const key = `${observed.lightning.validTime}|${bounds.toBBoxString()}`;
  if (key !== observedFlashKey && !observedFlashPending) {
    observedFlashPending = true;
    fetchObservedFlashes(bounds)
      .then((flashes) => {
        observedFlashCache = flashes;
        observedFlashKey = key;
      })
      // A flash-fetch failure costs the lightning points, not the overlay:
      // the imagery and its age badge still draw.
      .catch(() => { observedFlashCache = []; })
      .finally(() => { observedFlashPending = false; requestRerender(); });
  }
  renderer.setObservedFlashes(observedFlashCache ?? []);
  renderer.refreshObserved();
}

function updateForecastOverlay(
  state: BriefingState,
  renderer: RouteMapRenderer,
  requestRerender: () => void,
): void {
  renderer.setForecastModel(state.selectedModel);
  renderer.setForecastMetric(overlayMetric(state.vizSettings.mapForecastMetric));

  // Lazy-load the server's day/hour grid once; re-render when it lands. On
  // failure, back off rather than caching an empty "gave up" grid, so the
  // overlay recovers on a later render instead of being dead until reload.
  if (!availableDaysCache) {
    if (!availableDaysPending && Date.now() >= dayGridRetryAt) {
      availableDaysPending = true;
      fetchAvailableDays()
        .then((resp) => { availableDaysCache = resp.days; })
        .catch(() => { dayGridRetryAt = Date.now() + FORECAST_RETRY_BACKOFF_MS; })
        .finally(() => { availableDaysPending = false; requestRerender(); });
    }
    renderer.setShowForecastOverlay(false);
    renderer.refreshForecastOverlay();
    return;
  }

  const slot = resolveOverlaySlot(state.flight?.departure_time, availableDaysCache, new Date());
  // Only draw when the briefing's selected model actually has airport data for
  // this day (server-advertised). Models without it (ukmo/meteofrance/icon_eu,
  // or icon on a far day where it drops out) hide the overlay rather than
  // rendering every marker muted-gray — matching how the fronts layer clears.
  const modelSupported = !!slot && slot.models.includes(state.selectedModel);
  const wantVisible = (state.vizSettings.mapForecastOverlayVisible ?? true) && !!slot && modelSupported;

  if (!wantVisible || !slot) {
    renderer.setShowForecastOverlay(false);
    renderer.refreshForecastOverlay();
    return;
  }

  renderer.setShowForecastOverlay(true);
  const key = `${slot.day}:${slot.hour}`;

  if (forecastOverlayCache?.key === key) {
    renderer.setForecastData(forecastOverlayCache.data);
    renderer.refreshForecastOverlay();
    return;
  }

  // Cache miss. Honour the failure backoff so a persistent error doesn't refetch
  // on every re-render; the slice retries automatically once the window passes.
  if (Date.now() < sliceRetryAt) {
    renderer.setForecastData(null);
    renderer.refreshForecastOverlay();
    return;
  }

  // New slice — clear any stale markers while the fetch is in flight, then draw.
  forecastOverlayCache = { key, data: null };
  renderer.setForecastData(null);
  renderer.refreshForecastOverlay();
  fetchForecastMap(slot.day, slot.hour)
    .then((resp) => {
      if (forecastOverlayCache?.key !== key) return;  // superseded by a newer flight/slice
      forecastOverlayCache = { key, data: resp };
      renderer.setForecastData(resp);
      renderer.refreshForecastOverlay();
      patchForecastTimeLabel(formatForecastTime(resp.forecast_time));
    })
    .catch(() => {
      // Drop the in-flight marker (don't leave a permanent empty entry) and back
      // off, so the slice is retried on a later render instead of stuck empty.
      if (forecastOverlayCache?.key === key) forecastOverlayCache = null;
      sliceRetryAt = Date.now() + FORECAST_RETRY_BACKOFF_MS;
    });
}



async function init(): Promise<void> {
  await initI18n();
  // Auth check — redirect to login if not authenticated
  const user = await fetchCurrentUser();
  if (!user) {
    redirectToLogin();
    return;
  }
  initTheme();
  setUnitsPreference(user.units_region);
  renderUserInfo(user, 'briefing');

  // Preferred (graded) methods for the compact cross-section, derived from the
  // loaded advisory manifest + the catalog's engine-method defaults (#410). The
  // manifest's per-model `primary_method_id` is the method each advisory actually
  // graded on (reflecting backend fallback), so a DD-graded profile yields DD
  // layers. Account-level engine methods are retired; this is the honest source.
  let engineDefaults: EngineMethodDefaults = ENGINE_METHOD_DEFAULTS_FALLBACK;
  let preferredMethods: Record<string, string> = deriveGradedMethods(null, engineDefaults);

  /** The methods a lens should resolve against.
   *
   *  Normally the graded profile's, but a tool emulation overrides them: that
   *  is precisely what an emulation IS — GRAMET means Ogimet-NWP icing and
   *  natural NWP cloud. So "GRAMET + Icing" gives GRAMET's methods showing
   *  icing, rather than the two selectors fighting over the same layers (#591).
   *
   *  `methodsFromPreset` reads the emulation's flat layer map back as the
   *  method choices it represents, which is the only reason the composition
   *  works at all. */
  function effectiveMethods(): Record<string, string> {
    const emulation = store.getState().vizSettings.activeEmulation;
    const preset = emulation ? getPreset(emulation) : undefined;
    if (!preset) return preferredMethods;
    return { ...preferredMethods, ...methodsFromPreset(preset).preferredMethods };
  }

  /** The layers "FlyFun" applies: the methods this briefing graded with, one
   *  per family. Used wherever an emulation is left — the Emulate selector, and
   *  a hand-picked theme, which drops the emulation (#597). */
  function flyfunOverrides(): Record<string, boolean> {
    return getCompactLayerOverrides(preferredMethods, store.getState().vizSettings.cloudStyle);
  }

  /** Recompute `preferredMethods` from the current manifest + engine defaults,
   *  then (in compact mode) re-apply the preferred-only layer set so a manifest
   *  that loads after compact was entered still collapses correctly. */
  function refreshPreferredMethods(): void {
    preferredMethods = deriveGradedMethods(store.getState().routeAdvisories, engineDefaults);
    if (store.getState().displayMode === 'compact') {
      store.getState().setLayersBatch(
        getCompactLayerOverrides(preferredMethods, store.getState().vizSettings.cloudStyle),
      );
    }
  }

  // Load model catalog + account notification prefs (non-blocking). Engine
  // methods no longer come from account prefs (#410) — only notify_* is read.
  import('./adapters/preferences-adapter').then(({ fetchModelCatalog, fetchPreferences }) => {
    fetchModelCatalog().then(initModelCatalog).catch(() => {});
    fetchPreferences()
      .then((prefs) => {
        accountBriefingUpdates = foldBriefingUpdates(prefs.notify_scope, prefs.notify_change_only);
      })
      .catch(() => {});
  });

  // Initialize metric info popup
  initInfoPopup();
  initSkewtToggle();
  initSkewtViewTracking();
  document.addEventListener('click', (e) => {
    const btn = (e.target as HTMLElement).closest('.metric-info-btn') as HTMLElement | null;
    if (!btn) return;
    // The Timing Scenarios (i) button reuses .metric-info-btn styling but opens
    // the shared flexibility explainer instead of a metric card (#352).
    if (btn.classList.contains('flex-explainer-btn')) {
      e.preventDefault();
      openFlexibilityExplainer();
      return;
    }
    // advisory-info-btn and advisory-view-btn reuse .metric-info-btn styling but
    // have their own delegated handlers (in advisories-ui.ts) — skip them here.
    if (!btn.classList.contains('advisory-info-btn') && !btn.classList.contains('advisory-view-btn')) {
      e.preventDefault();
      showMetricInfo(btn.dataset.metric!, btn.dataset.value);
    }
  });

  const store = briefingStore;

  // --- Preset wiring (#219) ---
  // Generalized preset dropdown handler: advisory presets are method-resolved
  // here (where `preferredMethods` is in scope) and applied via
  // applyAdvisoryPreset; GRAMET / Custom fall through to setVizPreset.
  function handlePresetChange(presetId: string | null): void {
    if (presetId && isAdvisoryPreset(presetId)) {
      const preset = getAdvisoryPreset(presetId);
      if (preset) {
        store.getState().applyAdvisoryPreset(presetId, resolveAdvisoryPreset(preset, effectiveMethods(), store.getState().vizSettings.cloudStyle));
        return;
      }
    }
    // Focus → "Custom" clears the LENS label only. It must not touch
    // `activeEmulation`: picking Custom in one selector silently dropping the
    // other selector's choice — and with it the methods the lens resolves
    // against — is exactly the confusion the split was meant to end.
    store.getState().markVizCustom();
  }

  // Advisory-card chip handler: resolve the advisory's preset (with any
  // per-advisory override, e.g. FIKI) and apply it. The companion route-map
  // metric is set in state (so it's "made" when the map is shown), but we keep
  // the cross-section as the view rather than forcing split — except when the
  // user is on the map-only layout, where we switch to split so the
  // cross-section the preset configures is actually visible. Then scroll it in.
  function handleAdvisoryChip(advisoryId: string): void {
    const preset = getPresetForAdvisory(advisoryId);
    if (!preset) return;
    const s = store.getState();
    // Same-chip re-click toggles the highlight OFF (lens stays): applyAdvisoryPreset
    // clears the highlight, and we skip re-setting it below (#373).
    const alreadyOn = s.vizSettings.activeHighlightAdvisoryId === advisoryId;
    const adv = findAdvisory(getEffectiveAdvisories(s), advisoryId);
    // Phase 2 (#373): only advisories carrying highlight geometry light up.
    // Old packs (no highlight data) fall through as pure Phase 1.
    const turningOn = !!adv && !alreadyOn && adv.per_model.some((m) => !!m.highlights);
    // Show the configuration the *advisory* was graded under: its representative
    // model, and the analysis methods its evidence actually came from. These
    // usually match the user's settings, and diverge exactly where it matters —
    // when the requested method could not run and the backend fell back. Toggling
    // the highlight back off returns to the user's own methods.
    const rep = turningOn ? representativeModel(adv!) : null;
    const methods = turningOn
      ? advisoryMethodOverrides(adv!, rep, preferredMethods)
      : preferredMethods;
    // Phase 1 (#219): apply the lens (also clears any prior highlight).
    store.getState().applyAdvisoryPreset(preset.id, resolveAdvisoryPreset(preset, methods, s.vizSettings.cloudStyle));
    if (turningOn) {
      if (rep) store.getState().setSelectedModel(rep);
      store.getState().setHighlightAdvisory(advisoryId);
      // Jump to the worst point (#223): the backend already knows which point
      // earned the grade. Move the cursor there so the Skew-T — which follows
      // selectedPointIndex — shows the sounding the verdict actually came from,
      // rather than wherever the cursor happened to be left.
      const peak = peakPointPosition(adv!, rep, s.routeAnalyses?.analyses ?? []);
      if (peak != null) store.getState().setSelectedPoint(peak);
    }
    if (store.getState().vizSettings.layout === 'map') store.getState().setLayout('split');
    document.getElementById('viz-section')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  // URL params — declared before applyDeepLink() so the closure never reads it
  // in its temporal dead zone if a future call-site is added above init's body.
  const params = new URLSearchParams(window.location.search);

  // Deep-link (#308 Phase C): apply ?point=&model=&view=&preset=|advisory= once
  // the briefing is loaded, so an MCP/shared link opens a specific route point
  // with a given model + lens selected on a given surface. Best-effort: each
  // param is validated and silently skipped if it doesn't match this briefing.
  let deepLinkApplied = false;
  function applyDeepLink(): void {
    if (deepLinkApplied) return;
    const s = store.getState();
    // Guard BEFORE consuming the once-flag: if routeAnalyses failed to load
    // (old pack / network error) the link can still be honored on a later call.
    if (!s.routeAnalyses) return;
    deepLinkApplied = true;

    // Model — must be one this briefing actually has.
    const model = params.get('model');
    if (model && s.routeAnalyses.models.includes(model)) {
      store.getState().setSelectedModel(model);
    }

    // Route point — by point_index, clamped to a real analysis entry.
    const pointRaw = params.get('point');
    let explicitPoint = false;
    if (pointRaw != null) {
      const idx = Number.parseInt(pointRaw, 10);
      if (Number.isFinite(idx)) {
        // analyses are addressed by array position elsewhere; map point_index → position.
        const pos = s.routeAnalyses.analyses.findIndex(a => a.point_index === idx);
        if (pos >= 0) {
          store.getState().setSelectedPoint(pos);
          explicitPoint = true;
        }
      }
    }

    // Lens — explicit ?preset= wins; otherwise resolve ?advisory= via the
    // shared advisory→preset mapping (single source of truth, no Python copy).
    const presetId = params.get('preset');
    const advisoryId = params.get('advisory');
    const preset = presetId && isAdvisoryPreset(presetId)
      ? getAdvisoryPreset(presetId)
      : (advisoryId ? getPresetForAdvisory(advisoryId) : undefined);

    // Resolve the advisory before applying the lens, so — exactly like a card
    // chip — the lens can be resolved with the methods the advisory was graded
    // under rather than the user's Settings. A bare `?preset=` link has no
    // advisory instance, so it keeps the user's own methods.
    const adv = advisoryId ? findAdvisory(getEffectiveAdvisories(s), advisoryId) : null;
    const hasHighlights = !!adv && adv.per_model.some((m) => !!m.highlights);
    const explicitModel = !!(model && s.routeAnalyses.models.includes(model));
    // An explicit `?model=` wins, and then the methods must come from *that*
    // model — it is the one whose evidence will be on screen.
    const targetModel = !hasHighlights
      ? null
      : (explicitModel ? model! : representativeModel(adv!));

    if (preset) {
      const methods = hasHighlights
        ? advisoryMethodOverrides(adv!, targetModel, preferredMethods)
        : preferredMethods;
      store.getState().applyAdvisoryPreset(preset.id, resolveAdvisoryPreset(preset, methods, s.vizSettings.cloudStyle));
    }

    // Highlight (#373): an `?advisory=` deep-link behaves like a card chip —
    // enable the scrim/ribbon and switch to the advisory's representative model,
    // UNLESS an explicit `?model=` param was honored above (it wins).
    if (advisoryId && preset && hasHighlights) {
      if (!explicitModel && targetModel) store.getState().setSelectedModel(targetModel);
      store.getState().setHighlightAdvisory(advisoryId);
      // Jump to the worst point (#223), unless the link named a point itself —
      // an explicit `?point=` is the sharer's intent and wins over the derived peak.
      if (!explicitPoint) {
        const peak = peakPointPosition(adv!, targetModel, s.routeAnalyses?.analyses ?? []);
        if (peak != null) store.getState().setSelectedPoint(peak);
      }
    }

    // Surface — focus the Skew-T (or the compare/static variant) and scroll to it.
    // Known limitation: the lens overlay state (applyAdvisoryPreset above) is
    // pushed into the single-model SkewTRenderer via applySkewtPresetState();
    // the compare and static renderers have no applyPreset(), so a
    // ?view=skewt-compare&advisory=… link shades the cross-section but leaves the
    // compare/static Skew-T generic. The MCP only ever emits view=skewt, so this
    // affects only a hand-shared compare/static link — acceptable for now.
    //
    // `view=` keeps its one-shot scroll (shared/MCP links open the full page);
    // with `?section=` (sidebar-layout initSectionFocus) the page is already
    // focused on one section, so the view only picks the mode — no scroll.
    const view = params.get('view');
    const scroll = focusedSection() === null;
    if (view === 'skewt' || view === 'skewt-compare' || view === 'skewt-static') {
      setSkewtViewMode(view === 'skewt-compare' ? 'compare' : view === 'skewt-static' ? 'static' : 'dynamic');
      if (scroll) document.querySelector('[data-section="skewt"]')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    } else if (view === 'cross-section' || presetId || advisoryId) {
      if (store.getState().vizSettings.layout === 'map') store.getState().setLayout('split');
      if (scroll) document.getElementById('viz-section')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }

  // Get flight ID and optional pack timestamp from URL (params declared above)
  const flightId = params.get('flight');
  const packTimestamp = params.get('pack');
  if (!flightId) {
    ui.renderError(t('briefing.noFlightSpecified'));
    return;
  }

  // Dev-only eval labelling workbench (#254): when viewing a corpus pack
  // (flight id in the ``eval-`` namespace), dock the golden-label panel onto
  // the standard briefing view. Lazy-imported so it's tree-shaken out of the
  // normal briefing bundle path until an eval flight is opened.
  if (flightId.startsWith('eval-')) {
    import('./eval/label-panel').then((m) => m.initLabelPanel(flightId)).catch(() => {});
  }

  // --- Apply display mode CSS class ---
  function applyDisplayModeClass(mode: string): void {
    const container = document.querySelector('.container');
    if (container) {
      container.classList.remove('display-compact', 'display-full');
      container.classList.add(`display-${mode}`);
    }
  }

  // --- Update toggle button active state ---
  function updateToggleButtons(mode: string): void {
    const toggle = document.getElementById('display-mode-toggle');
    if (!toggle) return;
    toggle.querySelectorAll('.btn-toggle').forEach((btn) => {
      const el = btn as HTMLElement;
      el.classList.toggle('active', el.dataset.mode === mode);
    });
  }

  // --- Helper to render point-dependent sections ---
  /** Compute the effective cruise altitude relative to the manifest's
   *  baked value. Returns the altitude only when it actually differs
   *  from the manifest (i.e. either the user is probing an override or
   *  the flight was edited post-pack); returns null otherwise so
   *  downstream renderers respect server-computed values
   *  (cruise_in_icing) instead of re-deriving them. */
  function getEffectiveCruiseOverride(state: BriefingState): number | null {
    const manifestAlt = state.routeAnalyses?.cruise_altitude_ft ?? null;
    const raw = state.advisoryAltitudeOverride
      ?? state.flight?.cruise_altitude_ft
      ?? null;
    if (raw === null || raw === manifestAlt) return null;
    return raw;
  }

  function renderPointSections(state: BriefingState): void {
    // Show the Skew-T section wrapper once we have route data
    const skewtWrapper = document.querySelector('[data-section="skewt"]') as HTMLElement | null;
    if (skewtWrapper) skewtWrapper.style.display = state.routeAnalyses ? '' : 'none';
    // Hint nudging the user to click a point. We preview the first route point
    // when nothing is selected yet, so the hint clears once they pick a point.
    const skewtHint = document.getElementById('skewt-point-hint');
    if (skewtHint) {
      if (state.selectedPointIndex == null && state.routeAnalyses) {
        const first = state.routeAnalyses.analyses[0];
        const firstLabel = first?.waypoint_icao || (first ? `point ${first.point_index}` : '');
        skewtHint.textContent = `Showing the first point${firstLabel ? ` ${firstLabel}` : ''}. Click any point on the cross-section above to show the Skew-T there.`;
        skewtHint.style.display = '';
      } else {
        skewtHint.style.display = 'none';
      }
    }
    const effectiveCruiseAlt = getEffectiveCruiseOverride(state);
    ui.renderSoundingAnalysis(state.snapshot, state.routeAnalyses, state.selectedPointIndex, state.displayMode, state.tierVisibility, state.vizSettings.enabledLayers, effectiveCruiseAlt);
    // Dynamic Skew-T (canvas), compare, or static MetPy
    if (skewtViewMode === 'dynamic') {
      lastSkewtPointIndex = null; // force re-fetch when point/model changes
      lastSkewtModel = null;
      loadSkewtData(state);
    } else if (skewtViewMode === 'compare') {
      lastSkewtCompareKey = null; // force re-fetch
      loadSkewtCompareData(state);
    } else {
      ui.renderSkewTs(state.flight, state.currentPack, state.snapshot, state.selectedModel, state.routeAnalyses, state.selectedPointIndex);
    }
    ui.renderModelComparison(state.snapshot, state.routeAnalyses, state.selectedPointIndex, state.displayMode, state.tierVisibility);
    ui.updateWindyLink(state.routeAnalyses, state.selectedPointIndex, state.selectedModel);
  }

  /** Build altitude override config from current state, or undefined if no flight. */
  function getAltitudeOverrideConfig(state: BriefingState): AltitudeOverrideConfig | undefined {
    if (!state.flight) return undefined;
    const defaultAlt = state.flight.cruise_altitude_ft;
    const ceilingFt = state.flight.flight_ceiling_ft;
    return {
      currentAlt: state.advisoryAltitudeOverride ?? defaultAlt,
      defaultAlt,
      ceilingFt,
      // Drag (continuous): cheap local override → cross-section line follows.
      onChange: (alt) => store.getState().setAdvisoryAltitudeOverride(alt === defaultAlt ? null : alt),
      // Release: index the cached table for instant statuses + debounced,
      // stale-guarded wind overlay (#259) — no per-release full reload.
      onProbe: (alt) => store.getState().probeAltitude(alt),
      // The digest's analysis is anchored to the pack's planned altitude; the
      // delta note compares the probed altitude against it.
      plannedAlt: state.routeAnalyses?.cruise_altitude_ft ?? defaultAlt,
      table: state.altitudeTable,
    };
  }

  // Load user profiles for the profile selector on the advisory toolbar.
  // Fire-and-forget: re-render advisories when profiles arrive so the
  // selector appears even if the initial render happened first.
  let profiles: ProfileResponse[] = [];
  fetchProfiles().then(p => {
    profiles = p;
    // Re-render advisories now that profiles are available for the selector
    const s = store.getState();
    if (s.flight) {
      renderAdvisories(getEffectiveAdvisories(s), () => store.getState().recalculateAdvisories(), s.displayMode, getAltitudeOverrideConfig(s), handleAltitudeTable, getAltTimeToggleConfig(s), getProfileSelectorConfig(s), handleAdvisoryChip, isFlightOwner(s));
    }
  }).catch(err => console.error('Failed to fetch profiles:', err));

  // Load the live advisory catalog so the (i) popups show current copy
  // (descriptions / parameter defs) instead of whatever was baked into the pack
  // at generation time. Fire-and-forget: re-render advisories when it arrives.
  fetchAdvisoryCatalog().then(({ advisories: entries, engine_method_defaults }) => {
    setLiveAdvisoryCatalog(entries);
    // Adopt the declared engine-method defaults so the graded-method derivation
    // falls back to the same values the backend grades absence on (#410, #403).
    if (engine_method_defaults) engineDefaults = engine_method_defaults;
    refreshPreferredMethods();
    const s = store.getState();
    if (s.flight) {
      renderAdvisories(getEffectiveAdvisories(s), () => store.getState().recalculateAdvisories(), s.displayMode, getAltitudeOverrideConfig(s), handleAltitudeTable, getAltTimeToggleConfig(s), getProfileSelectorConfig(s), handleAdvisoryChip, isFlightOwner(s));
    }
  }).catch(err => console.error('Failed to fetch advisory catalog:', err));

  /** True when the current viewer owns the loaded flight. Gates owner-only
   *  advisory controls (recalculate button, profile selector). */
  function isFlightOwner(state: BriefingState): boolean {
    return !!user && state.flight?.user_id === user.id;
  }

  /** Build profile selector config for the advisory toolbar. */
  function getProfileSelectorConfig(state: BriefingState): ProfileSelectorConfig | undefined {
    if (!state.flight || profiles.length === 0) return undefined;
    return {
      profiles: profiles.map(p => ({ id: p.id, name: p.name })),
      currentProfileId: state.flight.profile_id,
      isOwner: state.flight.user_id === user!.id,
      onChange: async (profileId: number) => {
        await store.getState().changeFlightProfile(profileId);
        // Re-fetch profiles list isn't needed — IDs don't change
      },
    };
  }

  /** Fetch altitude table and show popup. */
  async function handleAltitudeTable(): Promise<void> {
    // Plain track (not once-per-briefing): each open is a deliberate click,
    // so total_uses reflects real intensity. briefings_with_feature still
    // dedupes by briefing_id server-side for the attachment rate.
    track(EVENTS.ALTITUDE_TABLE_OPENED);
    await store.getState().fetchAltitudeTable();
    const result = store.getState().altitudeTable;
    if (result) {
      showPopupContent(renderAltitudeTablePopup(result));
    }
  }

  // "Show all" reveals worse rows + not-checkable (refused) times (#434).
  // A view-only toggle kept in the init closure so it survives re-renders
  // (the section replaces its innerHTML on every store update).
  let timeScenariosShowAll = false;

  /** Timing-scenario section (Flexibility) — attention-director framing:
   *  candidates are "what changes if you leave at X", never a go/no-go.
   *  Data arrives from the background scan via the polled store state.
   *  Default view is same-or-better (improving+neutral); worse alternate
   *  hours and not-checkable times hide behind a "show all" toggle (#434). */
  function renderTimeScenarios(state: BriefingState): void {
    const wrapper = document.getElementById('time-scenarios-wrapper');
    const section = document.getElementById('time-scenarios-section');
    if (!wrapper || !section) return;

    const flex = state.flight?.flexibility ?? 'none';
    const to = state.timeOptions;
    if (flex === 'none' || !to) {
      wrapper.style.display = 'none';
      return;
    }
    wrapper.style.display = '';

    const status = to.status?.status;
    if (status === 'pending' || status === 'running' || (!status && !to.scan)) {
      section.innerHTML = '<p class="muted">Scenarios running — checking other departure times against this briefing<span class="dots-spinner"></span></p>';
      return;
    }
    if (status === 'failed') {
      section.innerHTML = '<p class="muted">Scenario check failed — it will run again on the next refresh.</p>';
      return;
    }
    if (status === 'skipped' || !to.scan) {
      const reason = to.status?.reason === 'no_alternate_time'
        ? 'Set an alternate departure time to grade it here.'
        : 'No scenario data for this briefing.';
      section.innerHTML = `<p class="muted">${escapeHtml(reason)}</p>`;
      return;
    }

    const scan = to.scan;
    const names = new Map<string, string>(
      (state.routeAdvisories?.catalog ?? []).map((c) => [c.id, c.name]),
    );
    const nameOf = (id: string) => names.get(id) ?? id;
    // Reuse the advisory pill style (`.badge`) so the scenario assessment
    // reads as the same soft filled RED/AMBER/GREEN pill as the advisory
    // dashboard, not a hard-bordered box.
    const chip = (assessment: string) => {
      const cls = assessment === 'GREEN' ? 'badge-green'
        : assessment === 'AMBER' ? 'badge-amber'
        : assessment === 'RED' ? 'badge-red'
        // A departure slot we could not grade (#392). Before this it scored
        // GREEN, which put "we have no data for this time" at the top of a list
        // of times to move the flight to.
        : assessment === 'UNAVAILABLE' ? 'badge-unavailable' : 'badge-none';
      return `<span class="badge ${cls}">${escapeHtml(assessment)}</span>`;
    };

    // One confirm at a time (server enforces with 429; mirror it in the UI):
    // while any candidate is checking, the other check buttons are disabled.
    const anyConfirmPending = scan.candidates.some((c) => c.confirm_pending);

    // Planned (baseline) UTC day — candidates on a different day (prev/next-day
    // scans, or an off-day alternate) must say so, or "09:00" reads as today.
    const baselineC = scan.candidates.find((c) => c.is_baseline);
    const plannedDay = baselineC
      ? new Date(baselineC.departure_time).toISOString().slice(0, 10) : '';
    const dayLabelFor = (iso: string): string => {
      const candDay = new Date(iso).toISOString().slice(0, 10);
      if (!plannedDay || candDay === plannedDay) return '';
      const diff = Math.round((Date.parse(candDay) - Date.parse(plannedDay)) / 86400000);
      if (diff === 1) return ' · next day';
      if (diff === -1) return ' · previous day';
      return ` · ${diff > 0 ? '+' : ''}${diff} days`;
    };

    const renderRow = (c: api.TimeCandidateDTO): string => {
      const time = formatDepartureTime(c.departure_time) + dayLabelFor(c.departure_time);
      const shift = c.is_baseline
        ? 'as planned'
        : `${c.departure_shift_hours >= 0 ? '+' : ''}${c.departure_shift_hours}h`;
      const tag = c.is_baseline ? '' : c.is_alternate ? ' ★ your alternate' : '';
      // Once confirmed, the multi-model diff replaces the provisional one —
      // showing ECMWF-only "improves" next to a "not better after all"
      // verdict would contradict itself.
      const improves = c.confirmed ? c.confirmed.improves : c.improves;
      const worsens = c.confirmed ? c.confirmed.worsens : c.worsens;
      const diffs: string[] = [];
      if (improves.length) diffs.push(`improves: ${improves.map(nameOf).join(', ')}`);
      if (worsens.length) diffs.push(`worsens: ${worsens.map(nameOf).join(', ')}`);

      // Confidence line + the slice-3 confirm affordance for provisional rows.
      let confLine: string;
      let effectiveChip = chip(c.assessment);
      if (c.confirmed) {
        // Multi-model verdict replaces the provisional one. A downgrade
        // ("actually not better") is a designed outcome — say it plainly.
        effectiveChip = chip(c.confirmed.assessment);
        const models = c.confirmed.models_checked.map((m) => m.toUpperCase()).join(', ');
        confLine = c.confirmed.better_than_baseline
          ? `checked with ${escapeHtml(models)} — still looks smoother`
          : `checked with ${escapeHtml(models)} — not clearly better after all`;
      } else if (c.confirm_pending) {
        confLine = 'checking all models<span class="dots-spinner"></span>';
      } else if (c.confidence === 'ecmwf_only') {
        confLine = anyConfirmPending
          ? `ECMWF only · <button type="button" class="btn btn-outline btn-sm time-confirm-btn" disabled title="One model check at a time — another is running">Check all models</button>`
          : `ECMWF only · <button type="button" class="btn btn-outline btn-sm time-confirm-btn" data-departure="${escapeHtml(c.departure_time)}">Check all models</button>`;
      } else {
        confLine = 'all models checked';
      }

      // Progressive depth: an expander with a per-advisory dot table —
      // Current (planned time) vs this hour's ECMWF view vs the all-model
      // check when one has been run. Absent from a reason string = clear
      // (every candidate is graded on the full advisory set).
      const parseReason = (reason: string): Map<string, string> => {
        const map = new Map<string, string>();
        for (const part of reason.split(',')) {
          const [id, st] = part.trim().split('=');
          if (id && st) map.set(id.trim(), st.trim());
        }
        return map;
      };
      // A column may carry a per-model breakdown (model → advisory-status
      // map) — rendered as extra tooltip lines on its dots.
      type DetailCol = {
        label: string;
        map: Map<string, string>;
        perModel?: { model: string; map: Map<string, string> }[];
      };
      const dot = (status: string, col: DetailCol, id: string) => {
        // #392: GREEN is a verdict, not a fallback. The old `else` branch painted
        // every unrecognised status — UNAVAILABLE above all — green, so an
        // advisory we could not grade showed as one we graded clear.
        const cls = status === 'RED' ? 'assessment-red-text'
          : status === 'AMBER' ? 'assessment-amber-text'
          : status === 'GREEN' ? 'assessment-green-text' : 'assessment-muted-text';
        const lines = [`${nameOf(id)} — ${col.label}: ${status}`];
        for (const pm of col.perModel ?? []) {
          lines.push(`${pm.model.toUpperCase()}: ${pm.map.get(id) ?? 'GREEN'}`);
        }
        return `<span class="${cls}" title="${escapeHtml(lines.join('\n'))}">●</span>`;
      };
      // Current column: per-model split straight from the briefing's own
      // advisories manifest. Absent = clear, so UNAVAILABLE has to be recorded
      // explicitly — leaving it out would make the tooltip's `?? 'GREEN'`
      // fallback report a model that graded nothing as a model that graded clear
      // (#392).
      const currentPerModel = (state.routeAdvisories?.models ?? []).map((model) => {
        const map = new Map<string, string>();
        for (const adv of state.routeAdvisories?.advisories ?? []) {
          const pm = adv.per_model.find((m) => m.model === model);
          if (pm && (pm.status === 'red' || pm.status === 'amber' || pm.status === 'unavailable')) {
            map.set(adv.advisory_id, pm.status.toUpperCase());
          }
        }
        return { model, map };
      });
      const baselineReason = scan.candidates.find((b) => b.is_baseline)?.assessment_reason ?? '';
      const cols: DetailCol[] = [
        { label: 'Current', map: parseReason(baselineReason), perModel: currentPerModel },
      ];
      if (!c.is_baseline) {
        // Middle column = this candidate's own grade, per-model dots
        // reconstructed from the persisted advisory_status map (#434/#435).
        // While NOT confirmed the map is the candidate's coverage (ECMWF-only
        // for the sweep, or the full in-window set). Once confirmed the map has
        // been WIDENED to the multi-model set and the provisional ECMWF-only
        // snapshot is gone — so this "ECMWF only" column keeps its aggregate
        // row-status but drops the now-mismatched tooltip; the widened dots move
        // to the "All models" column below (round-3 fix: previously the widened
        // map was filtered back to ['ecmwf'] by a stale models_used and never
        // rendered).
        const midPerModel = c.confirmed
          ? undefined
          : invertAdvisoryStatus(c.advisory_status, c.models_used);
        cols.push({
          label: c.confirmed || c.confidence === 'ecmwf_only' ? 'ECMWF only' : 'All models',
          map: parseReason(c.assessment_reason),
          perModel: midPerModel && midPerModel.length ? midPerModel : undefined,
        });
        if (c.confirmed) {
          // Surface the confirm-widened advisory_status (green included) so the
          // multi-model disagreement that flipped the disposition is visible in
          // the dot table a pilot expands to ask "why was this downgraded?"
          // Fall back to the confirmation's RED/AMBER reason strings for a
          // legacy artifact whose map wasn't widened.
          const confirmedPerModel = invertAdvisoryStatus(
            c.advisory_status, c.confirmed.models_checked,
          );
          cols.push({
            label: 'All models',
            map: parseReason(c.confirmed.assessment_reason),
            perModel: confirmedPerModel.length
              ? confirmedPerModel
              : c.confirmed.models_checked.map((model) => ({
                  model,
                  map: parseReason(c.confirmed?.per_model_reasons?.[model] ?? ''),
                })),
          });
        }
      }
      const rank = (s: string | undefined) => (s === 'RED' ? 2 : s === 'AMBER' ? 1 : 0);
      const worstOf = (id: string) => Math.max(...cols.map((col) => rank(col.map.get(id))));
      const rowIds = [...new Set(cols.flatMap((col) => [...col.map.keys()]))]
        .sort((a, b) => worstOf(b) - worstOf(a) || nameOf(a).localeCompare(nameOf(b)));
      const tableHtml = rowIds.length
        ? `<table class="time-detail-table">
            <thead><tr><th></th>${cols.map((col) => `<th>${escapeHtml(col.label)}</th>`).join('')}</tr></thead>
            <tbody>${rowIds.map((id) => `<tr>
              <td>${escapeHtml(nameOf(id))}</td>
              ${cols.map((col) => `<td>${dot(col.map.get(id) ?? 'GREEN', col, id)}</td>`).join('')}
            </tr>`).join('')}</tbody>
          </table>`
        : '<div class="muted">All advisories clear at every checked view.</div>';
      const etaSpan = c.valid_times.length
        ? `${formatDepartureTime(c.valid_times[0])} → ${formatDepartureTime(c.valid_times[c.valid_times.length - 1])}`
        : '';
      // models_used is the sweep-time set and isn't updated on confirm; show
      // the confirmed model set once a check has run, so the footer doesn't say
      // "Graded with ECMWF" for a multi-model-confirmed row (#435 round-3).
      const gradedWith = (c.confirmed?.models_checked ?? c.models_used)
        .map((m) => m.toUpperCase()).join(', ');
      const detailHtml = `
        <div class="time-detail-box">
          ${tableHtml}
          <div class="muted" style="font-size:0.85em; margin-top:0.35rem;">Graded with ${escapeHtml(gradedWith)}${etaSpan ? ` · route ETAs ${escapeHtml(etaSpan)}` : ''}</div>
        </div>`;

      // "Set as alternate time" — pins this scenario so the full per-advisory
      // detail flows through the existing planned↔alt view. Same-day only
      // (the alternate-time validation) and not for the plan/alternate rows.
      const sameDay = c.departure_time.slice(0, 10) === scan.baseline.departure_time.slice(0, 10);
      // Disabled while any model check runs — pinning an alternate queues a
      // rescan, which isn't a natural thing to do mid-check.
      const setAltBtn = (!c.is_baseline && !c.is_alternate && sameDay)
        ? (anyConfirmPending
          ? ` <button type="button" class="btn btn-outline btn-sm time-setalt-btn" disabled title="Wait for the model check to finish">Set as alternate</button>`
          : ` <button type="button" class="btn btn-outline btn-sm time-setalt-btn" data-departure="${escapeHtml(c.departure_time)}" title="Pin this time as your alternate — full advisory detail appears in the planned/alt view">Set as alternate</button>`)
        : '';

      return `
        <div class="info-row time-scenario-row">
          <span class="info-label">${escapeHtml(time)}</span>
          <span class="info-value">
            ${effectiveChip}
            <span class="muted">${escapeHtml(shift)}${escapeHtml(tag)}</span>
            ${diffs.length ? `<span>${escapeHtml(diffs.join(' · '))}</span>` : ''}
            <span class="muted" style="font-size:0.8em;">${confLine}${setAltBtn}</span>
            <details style="font-size:0.85em;">
              <summary class="muted" style="cursor:pointer;">details</summary>
              ${detailHtml}
            </details>
          </span>
        </div>`;
    };

    // Partition (#434). scan.candidates already arrives ranked
    // improving→neutral→worse; keep baseline + alternate + same-or-better in the
    // default view and hide graded-worse alternate hours behind "show all", so
    // the section can honestly say "the previous day is worse" without leading
    // with it. Old artifacts have no disposition — treat them as not-worse.
    // A *confirmed* row is never hidden: the user paid a tap + a full model
    // check for it, so a confirm-downgrade (disposition flips to worse, #435)
    // stays visible with its "not clearly better after all" verdict rather than
    // vanishing into "show all". Partition rules live in a tested helper.
    const defaultCandidates = scan.candidates.filter((c) => !isWorseCandidate(c));
    const worseCandidates = scan.candidates.filter(isWorseCandidate);

    const nImproving = improvingCount(scan.candidates);
    const headline = nImproving > 0
      ? `${nImproving} departure window${nImproving > 1 ? 's' : ''} look${nImproving === 1 ? 's' : ''} smoother than the planned time — worth a look, not a verdict.`
      : 'No clearly better window found in the hours checkable from this briefing.';

    // Not-checkable (refused) hours — revealed greyed under "show all". The
    // honesty guardrail made visible ("couldn't grade this time"), kept
    // distinct from a graded-worse row (which carries a real RED/AMBER chip).
    const refusedRows = scan.refused_times.map((t) => {
      const rt = formatDepartureTime(t) + dayLabelFor(t);
      return `<div class="info-row time-scenario-row" style="opacity:0.55;">
          <span class="info-label">${escapeHtml(rt)}</span>
          <span class="info-value">
            ${chip('UNAVAILABLE')}
            <span class="muted" style="font-size:0.8em;">not checkable — outside this briefing’s fetched forecast window</span>
          </span>
        </div>`;
    }).join('');

    const hiddenWorse = worseCandidates.length;
    const hiddenRefused = scan.refused_times.length;
    const hasHidden = hiddenWorse > 0 || hiddenRefused > 0;
    const hiddenSummary = [
      hiddenWorse ? `${hiddenWorse} worse` : '',
      hiddenRefused ? `${hiddenRefused} not checkable` : '',
    ].filter(Boolean).join(' · ');
    const showAllBtn = hasHidden
      ? `<button type="button" class="btn btn-link btn-sm time-showall-btn">${
          timeScenariosShowAll ? 'Show fewer' : `Show all (${escapeHtml(hiddenSummary)})`
        }</button>`
      : '';
    const hiddenRows = (hasHidden && timeScenariosShowAll)
      ? worseCandidates.map(renderRow).join('') + refusedRows
      : '';

    // ±day edges (slice 4): explain why the window stops where it does, so a
    // clipped prev/next-day scan doesn't read as a data gap.
    const win = scan.window;
    const pastNote = win?.past_clipped
      ? `<p class="muted" style="font-size:0.85em;">Hours that have already passed were left out — only upcoming departure times are shown.</p>`
      : '';
    const horizonNote = win?.horizon_clipped
      ? `<p class="muted" style="font-size:0.85em;">The window stops where ECMWF forecast fidelity ends — later hours aren’t checkable yet.</p>`
      : '';

    section.innerHTML =
      `<p>${escapeHtml(headline)}</p>`
      + defaultCandidates.map(renderRow).join('')
      + (showAllBtn ? `<div style="margin-top:0.4rem;">${showAllBtn}</div>` : '')
      + hiddenRows
      + pastNote + horizonNote;

    // Product-analytics signal (#352): flexibility used, counted once per
    // briefing and only when actual scan results render (the pending / failed /
    // skipped branches all return above). Mode is a low-cardinality prop.
    trackOncePerBriefing(EVENTS.TIMING_SCENARIOS_USED, { mode: flex });

    // Wire the taps (fresh nodes on every render — no stale handlers).
    section.querySelectorAll<HTMLButtonElement>('.time-confirm-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const dep = btn.dataset.departure;
        if (dep) void store.getState().confirmTimeOption(dep);
      });
    });
    section.querySelectorAll<HTMLButtonElement>('.time-setalt-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const dep = btn.dataset.departure;
        if (dep) void store.getState().setScenarioAsAlternate(dep);
      });
    });
    // "Show all" reveals graded-worse + not-checkable rows (#434). View-only —
    // flip the closure flag and re-render (which re-wires fresh handlers).
    section.querySelector<HTMLButtonElement>('.time-showall-btn')?.addEventListener('click', () => {
      timeScenariosShowAll = !timeScenariosShowAll;
      renderTimeScenarios(store.getState());
    });
  }

  /** Build alt time toggle config if alt advisories are available. */
  function getAltTimeToggleConfig(state: BriefingState): AltTimeToggleConfig | undefined {
    if (!state.flight?.alt_departure_time || !state.altAdvisories) return undefined;
    const primaryTime = formatDepartureTime(state.flight.departure_time);
    const altTime = formatDepartureTime(state.flight.alt_departure_time);
    return {
      primaryLabel: primaryTime,
      altLabel: altTime,
      showingAlt: state.showingAlt,
      onToggle: () => store.getState().toggleAltView(),
    };
  }

  /** Get the effective advisory manifest based on primary/alt toggle state. */
  function getEffectiveAdvisories(state: BriefingState): import('./types/advisories').RouteAdvisoriesManifest | null {
    const base = state.showingAlt && state.altAdvisories ? state.altAdvisories : state.routeAdvisories;
    // Lever moved (#259): overlay the probed altitude's advisory statuses from
    // the cached table so the cards update instantly, before the debounced
    // server recalc lands. Alt-time view keeps its own altitude — don't overlay.
    // Skip the overlay once the base manifest already reflects the override
    // altitude (the reanchor path recomputes routeAdvisories at `alt`):
    // re-overlaying a snapped table row there would clobber the exact live
    // statuses with the nearest 2000ft row's.
    if (
      base && !state.showingAlt && state.advisoryAltitudeOverride != null && state.altitudeTable
      && base.cruise_altitude_ft !== state.advisoryAltitudeOverride
    ) {
      return overlayAltitudeStatuses(base, state.altitudeTable, state.advisoryAltitudeOverride);
    }
    return base;
  }

  // Apply initial display mode
  applyDisplayModeClass(store.getState().displayMode);
  updateToggleButtons(store.getState().displayMode);

  // --- Cross-section visualization + route graph + route map ---
  let vizRenderer: CrossSectionRenderer | null = null;
  let vizInteraction: InteractionHandle | null = null;
  let routeGraphRenderer: RouteGraphRenderer | null = null;
  let routeGraphInteraction: RouteGraphInteractionHandle | null = null;
  let mapRenderer: RouteMapRenderer | null = null;
  let mapInteraction: MapInteractionHandle | null = null;
  let compareRenderer: CompareSectionRenderer | null = null;
  let compareInteraction: CompareInteractionHandle | null = null;

  // --- Dynamic Skew-T renderer ---
  let skewtRenderer: SkewTRenderer | null = null;
  let skewtInteraction: SkewTInteractionHandle | null = null;
  let skewtCompareRenderer: SkewTCompareRenderer | null = null;
  let skewtCompareInteraction: SkewTCompareInteractionHandle | null = null;
  let skewtViewMode: 'dynamic' | 'compare' | 'static' = 'dynamic';
  let lastSkewtPointIndex: number | null = null;
  let lastSkewtModel: string | null = null;
  let lastSkewtCompareKey: string | null = null;

  function initSkewtToggle(): void {
    const dynBtn = document.getElementById('skewt-view-dynamic');
    const cmpBtn = document.getElementById('skewt-view-compare');
    const statBtn = document.getElementById('skewt-view-static');
    if (dynBtn) dynBtn.addEventListener('click', () => setSkewtViewMode('dynamic'));
    if (cmpBtn) cmpBtn.addEventListener('click', () => setSkewtViewMode('compare'));
    if (statBtn) statBtn.addEventListener('click', () => setSkewtViewMode('static'));
  }

  // The skew-T section is expanded by default in the (default) dynamic view,
  // so switching sub-mode is a poor proxy for engagement — most users just
  // scroll down and look. Count "scrolled the skew-T into view" as the open
  // signal. trackOncePerBriefing dedupes against the sub-mode-switch path so
  // a briefing is counted at most once regardless of which happens first.
  function initSkewtViewTracking(): void {
    if (typeof IntersectionObserver === 'undefined') return;
    const skewtWrapper = document.querySelector('[data-section="skewt"]');
    if (!skewtWrapper) return;
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            trackOncePerBriefing(EVENTS.SKEWT_OPENED, { view: skewtViewMode });
          }
        }
      },
      { threshold: 0.25 },
    );
    observer.observe(skewtWrapper);
  }

  function destroySkewtRenderer(): void {
    if (skewtInteraction) { skewtInteraction.destroy(); skewtInteraction = null; }
    if (skewtRenderer) { skewtRenderer.destroy(); skewtRenderer = null; }
    lastSkewtPointIndex = null;
    lastSkewtModel = null;
  }

  function destroySkewtCompareRenderer(): void {
    if (skewtCompareInteraction) { skewtCompareInteraction.destroy(); skewtCompareInteraction = null; }
    if (skewtCompareRenderer) { skewtCompareRenderer.destroy(); skewtCompareRenderer = null; }
    lastSkewtCompareKey = null;
  }

  function setSkewtViewMode(mode: 'dynamic' | 'compare' | 'static'): void {
    const prevMode = skewtViewMode;
    skewtViewMode = mode;
    if (prevMode !== mode) {
      // Once per briefing — toggling between view modes shouldn't inflate
      // the "user engaged with skew-T" signal.
      trackOncePerBriefing(EVENTS.SKEWT_OPENED, { view: mode });
    }

    const dynBtn = document.getElementById('skewt-view-dynamic');
    const cmpBtn = document.getElementById('skewt-view-compare');
    const statBtn = document.getElementById('skewt-view-static');
    const canvasContainer = document.getElementById('skewt-canvas-container');
    const staticSection = document.getElementById('skewt-section');
    const overlayControls = document.getElementById('skewt-overlay-controls');
    const compareControls = document.getElementById('skewt-compare-controls');

    if (dynBtn) dynBtn.classList.toggle('active', mode === 'dynamic');
    if (cmpBtn) cmpBtn.classList.toggle('active', mode === 'compare');
    if (statBtn) statBtn.classList.toggle('active', mode === 'static');

    // Destroy outgoing renderer (canvas container is shared)
    if (prevMode === 'dynamic' && mode !== 'dynamic') destroySkewtRenderer();
    if (prevMode === 'compare' && mode !== 'compare') destroySkewtCompareRenderer();

    // Show/hide containers
    if (canvasContainer) canvasContainer.style.display = (mode === 'dynamic' || mode === 'compare') ? 'block' : 'none';
    if (overlayControls) overlayControls.style.display = mode === 'dynamic' ? 'block' : 'none';
    if (compareControls) compareControls.style.display = mode === 'compare' ? 'block' : 'none';
    if (staticSection) staticSection.style.display = mode === 'static' ? 'block' : 'none';

    const state = store.getState();
    if (mode === 'dynamic') {
      loadSkewtData(state);
    } else if (mode === 'compare') {
      loadSkewtCompareData(state);
    } else {
      ui.renderSkewTs(state.flight, state.currentPack, state.snapshot, state.selectedModel, state.routeAnalyses, state.selectedPointIndex);
    }
  }

  /** (Re)render the single-model Skew-T overlay/side-panel controls, wired so a
   *  manual edit drops the preset to "Custom" and the help button explains the
   *  current view (#308). */
  function renderSkewtControls(): void {
    if (!skewtRenderer) return;
    const controlsEl = document.getElementById('skewt-overlay-controls');
    if (controlsEl) {
      renderSkewtOverlayControls(controlsEl, skewtRenderer, {
        onUserEdit: () => store.getState().markVizCustom(),
        onHelp: () => showSkewtHelp(),
      });
    }
  }

  /** Push the store's preset-driven Skew-T lens (overlay bands + primary
   *  side-panel variable) into the live renderer. Only acts when an advisory
   *  preset is active; re-renders the controls when the lens actually changed
   *  so the checkboxes/dropdowns reflect it (#308 Phase A). */
  function applySkewtPresetState(): void {
    if (!skewtRenderer) return;
    const vs = store.getState().vizSettings;
    if (!isAdvisoryPreset(vs.activePreset)) return;
    const changed = skewtRenderer.applyPreset({
      overlays: vs.skewtOverlays,
      primaryVar: vs.skewtPrimaryVar,
    });
    if (changed) renderSkewtControls();
  }

  /** "Help me read this graph" (#308 Phase B): explain the CURRENT Skew-T view
   *  in plain language — the active lens's interpretation text plus this
   *  sounding's key computed values and which overlay bands are shaded. */
  function showSkewtHelp(): void {
    const data = skewtRenderer?.getData() ?? null;
    const vs = store.getState().vizSettings;
    // Prefer the active advisory preset's interpretation; fall back to Overview's
    // (the neutral "how to read a Skew-T" text) when the view is Custom/null.
    // Observed (#1139) leaves the Skew-T as it was, so its text (about the
    // cross-section) does not explain it either.
    const preset = isAdvisoryPreset(vs.activePreset) && vs.activePreset !== 'observed'
      ? getAdvisoryPreset(vs.activePreset!)
      : getAdvisoryPreset('basic');
    const interpretation = preset ? advisoryPresetInterpretation(preset) : '';

    const fl = (p: number | null | undefined): string =>
      p == null ? '—' : `FL${Math.round(pressureToAltitudeFt(p) / 100)}`;
    const num = (v: unknown, unit: string): string =>
      typeof v === 'number' && isFinite(v) ? `${Math.round(v)}${unit}` : '—';
    const ftStr = (v: unknown): string =>
      typeof v === 'number' && isFinite(v) ? `${Math.round(v).toLocaleString()} ft` : '—';

    let factsHtml = '';
    const ind = data?.indices ?? null;
    if (ind) {
      // Optional 3rd element = metrics-catalog id → renders a drill-down (i) next
      // to the value (CAPE/CIN/LCL/LFC/EL have entries; 0 °C level is skipped).
      const facts: Array<[string, string, string?]> = [
        ['CAPE', num(ind.cape_surface_jkg, ' J/kg'), 'cape_surface_jkg'],
        ['CIN', num(ind.cin_surface_jkg, ' J/kg'), 'cin_surface_jkg'],
        ['0 °C level', ftStr(ind.freezing_level_ft)],
        ['LCL', fl(ind.lcl_pressure_hpa as number | null), 'lcl_altitude_ft'],
        ['LFC', fl(ind.lfc_pressure_hpa as number | null), 'lfc_altitude_ft'],
        ['EL', fl(ind.el_pressure_hpa as number | null), 'el_altitude_ft'],
      ];
      const factInfo = (metricId?: string): string =>
        metricId && getMetric(metricId)
          ? ` <button class="popup-drill-metric skewt-help-fact-info" data-metric="${metricId}"`
            + ` title="${escapeHtml(t('viz.skewtHelp.fullCard'))}" aria-label="${escapeHtml(t('viz.skewtHelp.fullCard'))}">ⓘ</button>`
          : '';
      factsHtml = '<dl class="skewt-help-facts">'
        + facts.map(([k, v, mid]) => `<div><dt>${escapeHtml(k)}${factInfo(mid)}</dt><dd>${escapeHtml(v)}</dd></div>`).join('')
        + '</dl>';
    }

    // Which overlay bands are currently shaded.
    const onIds = skewtRenderer ? skewtRenderer.getOverlayState() : {};
    const activeBands = SKEWT_OVERLAYS.filter(o => onIds[o.id]).map(o => o.label);
    const bandsHtml = activeBands.length
      ? `<p class="skewt-help-bands"><strong>${escapeHtml(t('viz.skewtHelp.shadedNow'))}</strong> ${escapeHtml(activeBands.join(', '))}.</p>`
      : `<p class="skewt-help-bands">${escapeHtml(t('viz.skewtHelp.noBands'))}</p>`;

    // Per-value "what does this mean" cards: for the active side-panel variable
    // and each shaded overlay band, pull the metrics-catalog vibe + interpretation
    // so the help explains the values actually on screen, not just names them.
    const renderVarCard = (kind: string, label: string, metricId?: string): string => {
      const entry = metricId ? getMetric(metricId) : undefined;
      // (i) drills into the full metric card (all fields) inside this same popup,
      // with a Back button — wired generically in info-popup (.popup-drill-metric).
      const info = entry
        ? `<button class="popup-drill-metric skewt-help-info-btn" data-metric="${metricId}"`
          + ` title="${escapeHtml(t('viz.skewtHelp.fullCard'))}" aria-label="${escapeHtml(t('viz.skewtHelp.fullCard'))}">ⓘ</button>`
        : '';
      const head = `<div class="skewt-help-var-head">`
        + `<span class="skewt-help-var-kind">${escapeHtml(kind)}</span> `
        + `<span class="skewt-help-var-name">${escapeHtml(label)}</span>${info}</div>`;
      if (!entry) return `<div class="skewt-help-var">${head}</div>`;
      const vibe = entry.vibe ? `<p class="skewt-help-var-vibe">${escapeHtml(entry.vibe)}</p>` : '';
      const interp = entry.best_used_for ? `<p class="skewt-help-var-interp">${escapeHtml(entry.best_used_for)}</p>` : '';
      const strip = metricId ? renderCompactThresholdStrip(metricId) : '';
      return `<div class="skewt-help-var">${head}${vibe}${interp}${strip}</div>`;
    };
    const cards: string[] = [];
    const primaryVar = skewtRenderer ? getVariableById(skewtRenderer.getPrimaryVar()) : undefined;
    if (primaryVar) cards.push(renderVarCard(t('viz.skewtHelp.sidePanelKind'), primaryVar.label, primaryVar.metricId));
    for (const o of SKEWT_OVERLAYS) {
      if (onIds[o.id]) cards.push(renderVarCard(t('viz.skewtHelp.bandKind'), o.label, o.metricId));
    }
    const onGraphHtml = cards.length
      ? `<div class="skewt-help-vars"><p class="skewt-help-vars-label"><strong>${escapeHtml(t('viz.skewtHelp.onGraphNow'))}</strong></p>${cards.join('')}</div>`
      : '';

    const title = preset
      ? t('viz.skewtHelp.title', { preset: preset.label })
      : t('viz.skewtHelp.title', { preset: t('viz.skewtHelp.titleFallback') });
    const html = `<div class="skewt-help-popup">`
      + `<h3>${escapeHtml(title)}</h3>`
      + `<p>${escapeHtml(interpretation)}</p>`
      + bandsHtml
      + onGraphHtml
      + (factsHtml ? `<p class="skewt-help-facts-label"><strong>${escapeHtml(t('viz.skewtHelp.thisSounding'))}</strong></p>${factsHtml}` : '')
      + `</div>`;
    showPopupContent(html);
  }

  function ensureSkewtRenderer(): SkewTRenderer {
    if (!skewtRenderer) {
      const container = document.getElementById('skewt-canvas-container');
      if (!container) throw new Error('skewt-canvas-container not found');
      skewtRenderer = new SkewTRenderer(container);
      // Render overlay toggle controls
      renderSkewtControls();
      // Seed from the active preset/deep-link lens, if any.
      applySkewtPresetState();
      // Attach hover interaction with linked cursor
      skewtInteraction = attachSkewTInteraction(
        skewtRenderer.getOverlayCanvas(),
        container,
        () => skewtRenderer!.getTransform(),
        () => skewtRenderer!.getData(),
        {
          onHoverAltitude: (altFt) => {
            // Linked cursor: draw horizontal line on cross-section at this altitude
            if (vizRenderer) {
              if (altFt !== undefined) {
                const transform = vizRenderer.createTransform();
                if (transform) {
                  const y = transform.altitudeToY(altFt);
                  vizRenderer.renderOverlay(undefined, y);
                }
              } else {
                vizRenderer.renderOverlay();
              }
            }
          },
        },
      );
    }
    return skewtRenderer;
  }

  async function loadSkewtData(state: BriefingState): Promise<void> {
    if (skewtViewMode !== 'dynamic') return;
    if (!state.flight || !state.currentPack || !state.routeAnalyses) {
      ensureSkewtRenderer().clear();
      return;
    }

    // Find the selected point — any route point works. When the user hasn't
    // clicked a point yet (null), preview the first route point (departure)
    // rather than showing nothing; a hint banner invites them to click.
    const idx = state.selectedPointIndex ?? 0;
    const point = state.routeAnalyses.analyses[idx];
    if (!point) {
      ensureSkewtRenderer().clear();
      return;
    }

    // Avoid re-fetching if same point and model
    if (idx === lastSkewtPointIndex && state.selectedModel === lastSkewtModel) return;
    lastSkewtPointIndex = idx;
    lastSkewtModel = state.selectedModel;

    try {
      const data = await api.fetchSoundingProfile(
        state.flight.id,
        state.currentPack.fetch_timestamp,
        point.point_index,
        state.selectedModel,
      );
      if (data) {
        ensureSkewtRenderer().setData(data);
        skewtInteraction?.update(data);
      } else {
        ensureSkewtRenderer().clear();
        skewtInteraction?.update(null);
      }
    } catch {
      ensureSkewtRenderer().clear();
    }
  }

  function ensureSkewtCompareRenderer(): SkewTCompareRenderer {
    if (!skewtCompareRenderer) {
      const container = document.getElementById('skewt-canvas-container');
      if (!container) throw new Error('skewt-canvas-container not found');
      skewtCompareRenderer = new SkewTCompareRenderer(container);
      // Attach compare interaction with linked cursor
      skewtCompareInteraction = attachSkewTCompareInteraction(
        skewtCompareRenderer.getOverlayCanvas(),
        container,
        () => skewtCompareRenderer!.getTransform(),
        () => skewtCompareRenderer!.getDatasets(),
        {
          onHoverAltitude: (altFt) => {
            if (vizRenderer) {
              if (altFt !== undefined) {
                const transform = vizRenderer.createTransform();
                if (transform) {
                  const y = transform.altitudeToY(altFt);
                  vizRenderer.renderOverlay(undefined, y);
                }
              } else {
                vizRenderer.renderOverlay();
              }
            }
          },
        },
      );
    }
    return skewtCompareRenderer;
  }

  async function loadSkewtCompareData(state: BriefingState): Promise<void> {
    if (skewtViewMode !== 'compare') return;
    if (!state.flight || !state.currentPack || !state.routeAnalyses) {
      ensureSkewtCompareRenderer().clear();
      return;
    }

    // Preview the first route point when nothing is selected yet (see loadSkewtData).
    const idx = state.selectedPointIndex ?? 0;
    const point = state.routeAnalyses.analyses[idx];
    if (!point) {
      ensureSkewtCompareRenderer().clear();
      return;
    }

    // Determine enabled models
    store.getState().initCompareModels(state.routeAnalyses.models);
    const compareModels = store.getState().vizSettings.compareModels;
    const enabledModels = state.routeAnalyses.models.filter(m => compareModels[m] !== false);
    if (enabledModels.length === 0) {
      ensureSkewtCompareRenderer().clear();
      return;
    }

    // Cache check: skip re-fetch if same point + same enabled models
    const cacheKey = JSON.stringify({ idx, models: [...enabledModels].sort() });
    if (cacheKey === lastSkewtCompareKey) return;
    lastSkewtCompareKey = cacheKey;

    // Fetch all models in parallel
    const theme = getActiveTheme();
    const allModels = state.routeAnalyses.models;

    try {
      const results = await Promise.all(
        enabledModels.map(m =>
          api.fetchSoundingProfile(state.flight!.id, state.currentPack!.fetch_timestamp, point.point_index, m)
            .catch(() => null),
        ),
      );

      const datasets: SkewtCompareModelDataset[] = [];
      for (let i = 0; i < enabledModels.length; i++) {
        if (results[i]) {
          // Color by position in full model list for stability
          const modelIndex = allModels.indexOf(enabledModels[i]);
          const colorIndex = modelIndex >= 0 ? modelIndex : i;
          datasets.push({
            model: enabledModels[i],
            data: results[i]!,
            color: theme.compareModelColors[colorIndex % theme.compareModelColors.length],
            isPrimary: enabledModels[i] === state.selectedModel,
          });
        }
      }

      // If primary model isn't in datasets (toggled off), mark first as primary
      if (datasets.length > 0 && !datasets.some(d => d.isPrimary)) {
        datasets[0].isPrimary = true;
      }

      const renderer = ensureSkewtCompareRenderer();
      renderer.setModelData(datasets);
      skewtCompareInteraction?.update(datasets);

      // Build model color map for controls
      const modelColors: Record<string, string> = {};
      for (const ds of datasets) modelColors[ds.model] = ds.color;
      // Include disabled models with their stable color
      for (const m of allModels) {
        if (!modelColors[m]) {
          const mi = allModels.indexOf(m);
          modelColors[m] = theme.compareModelColors[mi % theme.compareModelColors.length];
        }
      }

      // Render compare controls
      const controlsEl = document.getElementById('skewt-compare-controls');
      if (controlsEl) {
        renderSkewtCompareControls(controlsEl, renderer, allModels, compareModels, state.selectedModel, modelColors, {
          onModelToggle: (model, enabled) => {
            store.getState().setCompareModel(model, enabled);
          },
          onCapeCinToggle: () => renderer.toggleCapeCin(),
          onLevelMarkersToggle: () => renderer.toggleLevelMarkers(),
        });
      }
    } catch {
      ensureSkewtCompareRenderer().clear();
    }
  }

  /** Apply the CSS layout class to the layout wrapper. */
  function applyLayoutClass(layout: string): void {
    const wrapper = document.getElementById('viz-layout-wrapper');
    if (wrapper) {
      wrapper.classList.remove('layout-cross-section', 'layout-map', 'layout-split', 'layout-compare');
      wrapper.classList.add(`layout-${layout}`);
    }
  }

  function renderVisualization(state: BriefingState): void {
    const vizSection = document.getElementById('viz-section');
    const canvasContainer = document.getElementById('viz-canvas-container');
    const controlsContainer = document.getElementById('viz-controls');
    const routeGraphContainer = document.getElementById('route-graph-container');
    const routeGraphControlsContainer = document.getElementById('route-graph-controls');
    const mapContainer = document.getElementById('map-container');
    const mapChromeContainer = document.getElementById('map-chrome');
    if (!vizSection || !canvasContainer || !controlsContainer) return;

    if (!state.routeAnalyses) {
      vizSection.style.display = 'none';
      return;
    }
    vizSection.style.display = '';

    const layout = state.vizSettings.layout;
    applyLayoutClass(layout);

    const cloudViewAvailable = hasCorridorCloud(state.routeAnalyses, state.selectedModel);
    const cloudView = effectiveCloudView({
      saved: state.vizSettings.cloudView,
      highlightId: state.vizSettings.activeHighlightAdvisoryId,
      manualForHighlight: state.cloudViewManualFor,
      manifest: getEffectiveAdvisories(state),
      model: state.selectedModel,
      available: cloudViewAvailable,
    });
    // Corridor icing (#1137): same picker; old briefings have cloud only.
    const icingViewAvailable = hasCorridorIcing(state.routeAnalyses, state.selectedModel);
    // While a recorded tick is replayed (#1135) every observed input (METAR
    // columns, SIGMETs, radar heights) comes from that tick, so the
    // cross-section never mixes two times; the model layers stay on the pack.
    const replayAt = isReplaying(state.replay) ? state.replay.view.tick_at : null;
    const observedSnap = observedSnapshot(state);
    const extractOpts = {
      windOverlay: state.windOverlay,
      effectiveCruiseAltitudeFt: getEffectiveCruiseOverride(state),
      routeObservations: observedSnap?.route_observations,
      routeSigmets: observedSnap?.route_sigmets,
      routeFronts: state.routeFronts,
      // Observed radar / lightning / cloud tops (#574). All sampled corridor
      // widths ride in the payload, so switching width re-extracts from the
      // snapshot already in memory rather than asking the server again.
      observedConditions: observedSnap?.observed_conditions,
      observedRadiusNm: state.vizSettings.observedRadiusNm ?? null,
      observedReplayAt: replayAt,
      // A SIGMET not yet valid at the tick stays off the replayed overlay.
      now: replayAt ? isoToMs(replayAt) : undefined,
      // Corridor cloud (#1131): only where this briefing has it for the model.
      // While a card is focused, the view it was graded on (#1173).
      cloudView,
    };
    const data = extractVizData(state.routeAnalyses, state.selectedModel, state.flight?.flight_ceiling_ft, state.elevationProfile, extractOpts);
    // Advisory highlight geometry (#373): derived reactively from the tracked
    // advisory × the rendered model (never stored), so model switches / recalcs /
    // altitude changes update it with no stale-copy bugs. Null → the highlight
    // layer + its panel toggle stay hidden.
    const effectiveAdvisories = getEffectiveAdvisories(state);
    const activeHighlightId = state.vizSettings.activeHighlightAdvisoryId ?? null;
    const derivedHighlights = deriveHighlights(
      effectiveAdvisories,
      activeHighlightId,
      state.selectedModel,
    );
    data.advisoryHighlights = derivedHighlights;
    // The advisory's display name for the ribbon-hover tooltip (#412) — from the
    // pack's catalog (same source the timing grid uses), falling back to the id.
    data.advisoryHighlightName = derivedHighlights && activeHighlightId
      ? (effectiveAdvisories?.catalog.find((c) => c.id === activeHighlightId)?.name
         ?? activeHighlightId)
      : null;
    const unavailable = getUnavailableLayers(data);
    // A stored Observed focus (#1139) on a flight with no observed data shows
    // Overview here, without an empty chart; the stored choice is kept for
    // the next flight. Snapshot and analyses land together, so this is
    // decided on loaded data. The store update re-renders.
    if (state.vizSettings.activePreset === 'observed' && !hasObservedData(unavailable)) {
      // A caller holding a state from before the swap: the swap's own render
      // already drew the chart.
      if (store.getState().vizSettings.activePreset !== 'observed') return;
      const overview = getAdvisoryPreset('basic')!;
      store.getState().applyAdvisoryPreset(
        overview.id, resolveAdvisoryPreset(overview, effectiveMethods(), state.vizSettings.cloudStyle),
        { persist: false },
      );
      return;
    }
    const allLayers = getAllLayers();
    // Render-time map only — never mutates the stored enabledLayers pref.
    const effectiveEnabled = applyNwpFallback(state.vizSettings.enabledLayers, unavailable);
    const substitutedLayers = getSubstitutedLayers(state.vizSettings.enabledLayers, effectiveEnabled);
    // Terrain always renders (toggle removed); force-on overrides stale terrain:false in localStorage.
    effectiveEnabled['terrain'] = true;
    const showCrossSection = layout === 'cross-section' || layout === 'split';
    const showCompare = layout === 'compare';
    const showMap = layout === 'map' || layout === 'split';
    const availableModels = state.routeAnalyses?.models ?? [];

    // --- Compare mode ---
    if (showCompare) {
      // Destroy cross-section renderer if exists
      if (vizInteraction) { vizInteraction.destroy(); vizInteraction = null; }
      if (vizRenderer) { vizRenderer.destroy(); vizRenderer = null; }
      if (routeGraphInteraction) { routeGraphInteraction.destroy(); routeGraphInteraction = null; }
      if (routeGraphRenderer) { routeGraphRenderer.destroy(); routeGraphRenderer = null; }

      // Init compare models if empty
      store.getState().initCompareModels(availableModels);
      const compareModels = store.getState().vizSettings.compareModels;

      // Extract VizRouteData for each active model
      const datasets: CompareModelData[] = [];
      for (const m of availableModels) {
        if (compareModels[m] !== false) {
          datasets.push({
            model: m,
            // Compare paints the route's own cloud and icing: the corridor
            // view (#1131, #1137) is a single-model display choice, and the
            // panel says so.
            data: extractVizData(state.routeAnalyses!, m, state.flight?.flight_ceiling_ft, state.elevationProfile, { ...extractOpts, cloudView: 'route' }),
          });
        }
      }

      // Agreement is computed on the server for exactly these models (#1043);
      // the store skips the fetch when it already has (or is fetching) them.
      const selectedModels = datasets.map((d) => d.model);
      void store.getState().loadCompareAgreement(selectedModels);
      const agreementKey = state.currentPack
        ? `${state.currentPack.fetch_timestamp}|${selectedModels.join(',')}` : null;
      const agreement = state.compareAgreementKey === agreementKey ? state.compareAgreement : null;

      if (datasets.length > 0) {
        // Create/reuse compare renderer
        if (!compareRenderer) {
          compareRenderer = new CompareSectionRenderer(canvasContainer);
        }

        const layer = getComparableLayer(state.vizSettings.compareLayer) ?? null;
        compareRenderer.setModelData(datasets);
        compareRenderer.setCompareLayer(layer);
        compareRenderer.setAgreement(agreement, state.compareAgreementStatus);
        compareRenderer.setSelectedPointIndex(state.selectedPointIndex ?? -1);
        compareRenderer.render();

        // Attach or update compare interaction
        if (compareInteraction) {
          compareInteraction.update(datasets, layer, agreement);
        } else {
          compareInteraction = attachCompareInteraction(
            compareRenderer, datasets, layer, agreement, {
              onSelectPoint: (idx) => store.getState().setSelectedPoint(idx),
            },
          );
        }
      }

      // Hide route graph in compare mode
      if (routeGraphContainer) routeGraphContainer.style.display = 'none';

      // Render compare controls
      renderCompareControls(controlsContainer, state.vizSettings, {
        onLayoutChange: (l) => store.getState().setLayout(l),
        onCompareLayerChange: (layerId) => store.getState().setCompareLayer(layerId),
        onCompareModelToggle: (model, enabled) => store.getState().setCompareModel(model, enabled),
        onThemeChange: (themeId) => store.getState().setVizTheme(themeId, flyfunOverrides()),
        onPresetChange: (presetId) => handlePresetChange(presetId),
      }, availableModels);

      // Hide route graph controls in compare mode
      if (routeGraphControlsContainer) routeGraphControlsContainer.innerHTML = '';

    } else {
      // Not compare — destroy compare renderer if exists
      if (compareInteraction) { compareInteraction.destroy(); compareInteraction = null; }
      if (compareRenderer) { compareRenderer.destroy(); compareRenderer = null; }
    }

    // --- Cross-section ---
    if (showCrossSection) {
      if (!vizRenderer) {
        vizRenderer = new CrossSectionRenderer(canvasContainer);
      }

      vizRenderer.setData(data);
      vizRenderer.setLayers(allLayers, effectiveEnabled);
      vizRenderer.setSelectedPointIndex(state.selectedPointIndex ?? -1);
      vizRenderer.render();

      // --- Route graph ---
      const graphVisible = state.vizSettings.routeGraphVisible;
      if (routeGraphContainer) {
        routeGraphContainer.style.display = graphVisible ? '' : 'none';
      }

      if (graphVisible && routeGraphContainer) {
        if (!routeGraphRenderer) {
          routeGraphRenderer = new RouteGraphRenderer(routeGraphContainer);
        }

        const leftMetric = getMetricById(state.vizSettings.routeGraphLeftMetric) ?? null;
        const rightId = state.vizSettings.routeGraphRightMetric;
        const rightMetric = rightId === METRIC_NONE ? null : (getMetricById(rightId) ?? null);

        routeGraphRenderer.setData(data);
        routeGraphRenderer.setMetrics(leftMetric, rightMetric);
        routeGraphRenderer.setSelectedPointIndex(state.selectedPointIndex ?? -1);
        routeGraphRenderer.render();

        // Attach or update route graph interaction
        if (routeGraphInteraction) {
          routeGraphInteraction.update(data, leftMetric, rightMetric);
        } else {
          routeGraphInteraction = attachRouteGraphInteraction(
            routeGraphRenderer, data, leftMetric, rightMetric, {
              onSelectPoint: (idx) => store.getState().setSelectedPoint(idx),
              onHover: (x) => {
                if (vizRenderer) vizRenderer.renderOverlay(x);
                // Sync hover to map: find nearest point from x
                if (mapRenderer && store.getState().vizSettings.layout !== 'cross-section' && x !== undefined) {
                  const distToX = routeGraphRenderer!.createDistanceToX();
                  if (distToX && data.points.length > 0) {
                    const plotArea = routeGraphRenderer!.getPlotArea();
                    if (plotArea) {
                      const dist = ((x - plotArea.left) / plotArea.width) * data.totalDistanceNm;
                      let bestIdx = 0;
                      let bestDelta = Infinity;
                      for (let i = 0; i < data.points.length; i++) {
                        const d = Math.abs(data.points[i].distanceNm - dist);
                        if (d < bestDelta) { bestDelta = d; bestIdx = i; }
                      }
                      mapRenderer.highlightSegment(bestIdx);
                    }
                  }
                } else if (mapRenderer && x === undefined) {
                  mapRenderer.highlightSegment(-1);
                }
              },
            },
          );
        }
      } else {
        if (routeGraphInteraction) { routeGraphInteraction.destroy(); routeGraphInteraction = null; }
        if (routeGraphRenderer) { routeGraphRenderer.destroy(); routeGraphRenderer = null; }
      }

      // Attach or update cross-section interaction
      if (vizInteraction) {
        vizInteraction.update(data);
      } else {
        vizInteraction = attachInteraction(vizRenderer, data, {
          onSelectPoint: (idx) => store.getState().setSelectedPoint(idx),
          onHover: (x) => {
            const liveState = store.getState();
            if (routeGraphRenderer && liveState.vizSettings.routeGraphVisible) routeGraphRenderer.renderOverlay(x);
            // Sync hover to map
            if (mapRenderer && liveState.vizSettings.layout !== 'cross-section' && x !== undefined) {
              const transform = vizRenderer!.createTransform();
              if (transform) {
                const dist = transform.xToDistance(x);
                let bestIdx = 0;
                let bestDelta = Infinity;
                for (let i = 0; i < data.points.length; i++) {
                  const d = Math.abs(data.points[i].distanceNm - dist);
                  if (d < bestDelta) { bestDelta = d; bestIdx = i; }
                }
                mapRenderer.highlightSegment(bestIdx);
              }
            } else if (mapRenderer && x === undefined) {
              mapRenderer.highlightSegment(-1);
            }
          },
          onHoverAltitude: (altFt) => {
            // Linked cursor: show altitude on Skew-T
            if (skewtInteraction) {
              skewtInteraction.setExternalHoverAlt(altFt ?? null);
            }
          },
        });
      }
    } else {
      // Cross-section not visible — destroy renderers
      if (vizInteraction) { vizInteraction.destroy(); vizInteraction = null; }
      if (vizRenderer) { vizRenderer.destroy(); vizRenderer = null; }
      if (routeGraphInteraction) { routeGraphInteraction.destroy(); routeGraphInteraction = null; }
      if (routeGraphRenderer) { routeGraphRenderer.destroy(); routeGraphRenderer = null; }
    }

    // --- Route map ---
    if (showMap && mapContainer) {
      const metric = resolveMapMetric(state.vizSettings.mapColorMetric);
      const altFt = state.vizSettings.mapAltitudeFt ?? data.cruiseAltitudeFt;

      if (!mapRenderer) {
        mapRenderer = new RouteMapRenderer(mapContainer);
      }

      mapRenderer.setData(data);
      mapRenderer.setColorMetric(metric);
      mapRenderer.setAltitude(altFt);
      mapRenderer.setShowFronts(state.vizSettings.mapFrontsVisible ?? false);
      mapRenderer.setSelectedPointIndex(state.selectedPointIndex ?? -1);
      mapRenderer.render();
      // Gated front axes for the selected model (async; redraws when ready).
      updateMapFrontLines(
        state.routeFronts,
        state.selectedModel,
        state.vizSettings.mapFrontsVisible ?? false,
        mapRenderer,
      );
      // Airport forecast overlay for the flight time (async; cached by slice).
      // Re-render once when the day grid first lands so the overlay + controls appear.
      updateForecastOverlay(state, mapRenderer, () => renderVisualization(store.getState()));
      // Observed conditions overlay (#574): the newest radar frame under the
      // route plus age-faded lightning. Imagery is served, never carried in
      // the briefing payload, so it is requested here when the layer is drawn.
      updateObservedOverlay(data, mapRenderer, () => renderVisualization(store.getState()));

      // Attach or update map interaction
      if (mapInteraction) {
        mapInteraction.update(data, metric, altFt);
      } else {
        mapInteraction = attachMapInteraction(
          mapRenderer, data, metric, altFt, {
            onSelectPoint: (idx) => store.getState().setSelectedPoint(idx),
            onHover: (idx) => {
              const liveState = store.getState();
              const liveShowCrossSection = liveState.vizSettings.layout !== 'map';
              if (idx !== undefined && vizRenderer && liveShowCrossSection) {
                const transform = vizRenderer.createTransform();
                if (transform && data.points[idx]) {
                  const x = transform.distanceToX(data.points[idx].distanceNm);
                  vizRenderer.renderOverlay(x);
                  if (routeGraphRenderer && liveState.vizSettings.routeGraphVisible) {
                    routeGraphRenderer.renderOverlay(x);
                  }
                }
              } else if (idx === undefined) {
                if (vizRenderer) vizRenderer.renderOverlay();
                if (routeGraphRenderer && liveState.vizSettings.routeGraphVisible) routeGraphRenderer.renderOverlay();
              }
            },
          },
        );
      }

      // The #996-style chrome over the map (#998): stepper, Hide, SHOWING /
      // MODEL / LAYERS, legend, Fit route, Open full forecast map.
      if (mapChromeContainer) {
        const fo = forecastOverlayControls(state);
        const renderer = mapRenderer;
        renderMapChrome(mapChromeContainer, {
          hidden: mapChromeHidden,
          metric,
          altitudeFt: altFt,
          ceilingFt: data.flightCeilingFt,
          models: availableModels,
          selectedModel: state.selectedModel,
          airports: fo?.available ? {
            visible: fo.visible,
            metric: fo.metric,
            modelSupported: fo.modelSupported,
            model: fo.model,
            timeLabel: fo.timeLabel,
            fullMapUrl: fo.fullMapUrl,
            legend: forecastLegend(fo.metric as ForecastMetric),
          } : null,
          observed: observedChromeState(data, state.vizSettings),
          fronts: data.fronts != null ? (state.vizSettings.mapFrontsVisible ?? false) : null,
        }, {
          onMetric: (id) => store.getState().setMapColorMetric(id),
          onAltitude: (ft) => store.getState().setMapAltitude(ft),
          onModel: (model) => store.getState().setSelectedModel(model),
          onHidden: (hidden) => {
            mapChromeHidden = hidden;
            document.getElementById('viz-layout-wrapper')?.classList.toggle('map-wide', hidden);
            renderVisualization(store.getState());
          },
          onFitRoute: () => renderer.fitRoute(),
          onAirports: (visible) => store.getState().setMapForecastOverlayVisible(visible),
          onAirportMetric: (m) => store.getState().setMapForecastMetric(m),
          onObservedSource: (source) => store.getState().setObservedOverlay(source),
          onSatellite: (show) => store.getState().setObservedSatellite(show),
          onLightning: (show) => store.getState().setObservedLightning(show),
          onCells: (show) => store.getState().setObservedCells(show),
          onOpacity: (o) => store.getState().setObservedOverlayOpacity(o),
          onFronts: (visible) => store.getState().setMapFrontsVisible(visible),
        });
      }

      // Ensure map size is correct after layout change
      requestAnimationFrame(() => {
        if (mapRenderer) mapRenderer.invalidateSize();
      });
    } else {
      // Map not visible — destroy
      if (mapInteraction) { mapInteraction.destroy(); mapInteraction = null; }
      if (mapRenderer) { mapRenderer.destroy(); mapRenderer = null; }
    }

    // Render cross-section controls (above canvas) — skip in compare mode (rendered above)
    if (!showCompare) {
      // The Highlight group toggle appears only while an advisory highlight is
      // active AND the selected model has highlight data for it (#373).
      const hiddenGroups = derivedHighlights ? undefined : new Set<LayerGroup>(['highlight']);
      // The picker shows the view being drawn (#1173), not only the saved pick.
      renderVizControls(controlsContainer, { ...state.vizSettings, cloudView }, {
        onLayerToggle: (layerId) => store.getState().toggleVizLayer(layerId),
        onLayoutChange: (l) => store.getState().setLayout(l),
        onModelChange: (model) => store.getState().setSelectedModel(model),
        onThemeChange: (themeId) => store.getState().setVizTheme(themeId, flyfunOverrides()),
        onPresetChange: (presetId) => handlePresetChange(presetId),
        // Emulation applies theme + method set; the focus lens above then
        // resolves against those methods rather than the graded defaults.
        // FlyFun (null) is not an absence — it applies OUR conventions, which
        // are the methods this briefing graded with, one layer per family.
        onEmulationChange: (presetId) => store.getState().setVizPreset(
          presetId,
          presetId ? undefined : flyfunOverrides(),
        ),
        onCloudStyleChange: (style) => store.getState().setCloudStyle(style),
        onCloudViewChange: (view) => store.getState().setCloudView(view),
        onLayersSet: (overrides) => store.getState().setVizLayers(overrides),
      }, state.selectedModel, availableModels.length > 0 ? availableModels : undefined, state.displayMode, preferredMethods, unavailable, substitutedLayers, hiddenGroups, cloudViewAvailable, icingViewAvailable);

      // Render route graph controls (below graph)
      if (routeGraphControlsContainer && showCrossSection) {
        renderRouteGraphControls(
          routeGraphControlsContainer,
          state.vizSettings,
          {
            onRouteGraphToggle: (visible) => store.getState().setRouteGraphVisible(visible),
            onRouteGraphMetricChange: (axis, metricId) => store.getState().setRouteGraphMetric(axis, metricId),
            onObservedRadiusChange: (radiusNm) => store.getState().setObservedRadius(radiusNm),
          },
          data.observed?.radiiNm ?? [],
          data.observed?.radiusNm ?? null,
        );
      }
    }
  }

  function updateVizOverlay(state: BriefingState): void {
    if (vizRenderer && state.routeAnalyses) {
      vizRenderer.setSelectedPointIndex(state.selectedPointIndex ?? -1);
    }
    if (compareRenderer && state.routeAnalyses) {
      compareRenderer.setSelectedPointIndex(state.selectedPointIndex ?? -1);
    }
    if (routeGraphRenderer && state.routeAnalyses && state.vizSettings.routeGraphVisible) {
      routeGraphRenderer.setSelectedPointIndex(state.selectedPointIndex ?? -1);
    }
    if (mapRenderer && state.routeAnalyses) {
      mapRenderer.setSelectedPointIndex(state.selectedPointIndex ?? -1);
    }
  }

  // --- Shared handlers for sharing/subscription controls (toolbar + shared-by line). ---
  const sharingHandlers = {
    onSubscribe: () => void store.getState().subscribe(),
    onUnsubscribe: () => void store.getState().unsubscribe(),
    onCopyShareLink: async () => {
      const { flight, currentPack, packs } = store.getState();
      if (!flight) return;
      // Pin the share link to ``currentPack`` only when the user is
      // looking at a non-latest (historical) pack — otherwise the
      // recipient should just see the freshest briefing on open. packs
      // is sorted newest-first by the store, so packs[0] is the latest.
      const latestTs = packs[0]?.fetch_timestamp ?? null;
      const pinTs =
        currentPack && currentPack.fetch_timestamp !== latestTs
          ? currentPack.fetch_timestamp
          : null;
      const copied = await copyFlightShareLink(flight.id, pinTs, flight.share_code);
      if (!copied) return;  // fell back to prompt(); skip the toolbar flash
      const btn = document.getElementById('share-btn') as HTMLButtonElement | null;
      if (btn) {
        const original = btn.title;
        btn.title = t('flightDetail.copyShareLinkCopied');
        btn.classList.add('btn-icon-flash');
        // Re-query in the timeout: renderBriefingSharing may have replaced
        // the button via cloneNode between the click and now, in which case
        // `btn` points to a detached element and the flash would stick on
        // the new clone. Re-querying gets the live element.
        setTimeout(() => {
          const live = document.getElementById('share-btn') as HTMLButtonElement | null;
          if (!live) return;
          live.title = original;
          live.classList.remove('btn-icon-flash');
        }, 1500);
      }
    },
  };

  // --- Stale-pack banner refresh handler (shared by the subscriber and
  // the post-init render so future changes to refresh routing apply
  // in one place). Reads live store state on click so it remains
  // correct even if the flight is reloaded after the banner renders.
  const stalePackOnRefresh = () => {
    const f = store.getState().flight;
    if (!f) return;
    if (isFlightPast(f.target_date, f.target_time_utc, f.flight_duration_hours)) {
      showHistoricalRefreshModal(f);
    } else {
      store.getState().refresh();
    }
  };

  // Altitude-only stale-pack action (#259): re-evaluate advisories at the new
  // planned altitude via the cheap recalc path — no full pipeline refresh, and
  // the flight's saved cruise altitude is never written from here.
  const stalePackOnReanchor = (alt: number) => {
    void store.getState().reanchorAdvisories(alt);
  };

  // --- Subscribe to state changes ---
  // --- Observed nutshell + route ribbon (#690) ---------------------------
  //
  // Both are built on the server once per live tick and ride ONLY on the
  // `/live` response (`state.live`), never on the snapshot — so these render
  // off `state.live`, and are absent outside the live window by design.
  // Every word is the server's: iOS, web and the agent `live` block show the
  // same text (`tasks/live_glance.py`).
  let ribbonTeardown: (() => void) | null = null;

  /** Open the route map framed on what the pilot tapped, with the layers the
   *  focus names switched on. */
  function focusMapOn(focus: LiveFocus | null, layers?: string[]): void {
    // The server names the layers the item needs (`route`, `radar`, `cells`,
    // `lightning`, `sigmets`, `metar`). Honour the ones the web map actually
    // has a switch for; the rest are either always drawn or have no layer:
    //   route    — the track is always on the route map.
    //   lightning— rides with the observed overlay, no separate switch.
    //   sigmets  — no polygon layer on this map (see live-observation-layer.md).
    //   metar    — station markers are not a toggleable layer here.
    // Framing without turning the named layer on was the bug: a radar focus
    // would open the map on a cell with the overlay still set to satellite.
    const want = layers ?? focus?.layers ?? [];
    if (want.includes('cells')) store.getState().setObservedCells(true);
    if (want.includes('radar')) {
      // Only when the pilot is not already looking at a radar product, so a
      // deliberate choice of rain-rate is not reset to reflectivity.
      const current = store.getState().vizSettings.observedOverlay;
      if (current !== 'opera_dbzh' && current !== 'opera_rate') {
        store.getState().setObservedOverlay('opera_dbzh');
      }
    }
    // The map has to be on screen before Leaflet can be framed: in
    // cross-section-only layout there is no map instance at all.
    if (store.getState().vizSettings.layout === 'cross-section') {
      store.getState().setLayout('split');
    }
    const vizWrapper = document.querySelector('[data-section="cross-section"]');
    vizWrapper?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    // After the layout change has been rendered and Leaflet has a size.
    requestAnimationFrame(() => {
      mapRenderer?.invalidateSize();
      if (focus?.bbox) mapRenderer?.focusBbox(focus.bbox);
    });
  }

  /** Highlights already thumb-rated in this page view, keyed flight|facts_hash
   *  (session-only, as for digests): a 10-min poll re-renders the card. */
  const ratedHighlights = new Set<string>();

  // #881: the "Details" fold and each flight's folded departure are
  // remembered (a poll re-renders the card). Storage can throw (private
  // mode, blocked site data): then they simply start closed. One key per
  // flight, written only while its departure is open: small, so never pruned.
  const DETAILS_OPEN_KEY = 'observedDetailsExpanded';
  const departureOpenKey = (flightId: string) => `observedDepartureOpen:${flightId}`;
  const readFlag = (key: string): boolean => {
    try { return localStorage.getItem(key) === '1'; } catch { return false; }
  };
  const writeFlag = (key: string, on: boolean): void => {
    try {
      if (on) localStorage.setItem(key, '1');
      else localStorage.removeItem(key);
    } catch { /* not remembered */ }
  };

  function renderObservedLive(state: BriefingState): void {
    // #769: while a recorded tick is on screen, every Observed renderer reads
    // the tick; the live poll keeps updating `state.live` underneath.
    const liveView = observedLive(state.replay, state.live);
    const glance = liveView?.glance ?? null;
    const ribbon = liveView?.ribbon ?? null;
    const glanceWrapper = document.getElementById('observed-glance-wrapper');
    const ribbonWrapper = document.getElementById('observed-ribbon-wrapper');
    const glanceEl = document.getElementById('observed-glance-section');
    const ribbonEl = document.getElementById('observed-ribbon-section');

    const hasGlance = !!glance && (glance.lines ?? []).length > 0;
    if (glanceWrapper) glanceWrapper.style.display = hasGlance ? '' : 'none';
    if (glanceEl && !hasGlance) glanceEl.innerHTML = '';
    if (hasGlance && glanceEl && glance) {
      const live = liveView!;
      const ratedKey = glance.highlight ? highlightRatingKey(live.flight_id, glance.highlight) : null;
      mountNutshell(glanceEl, glance, !!state.snapshot?.observed_conditions, {
        onFocus: (focus) => focusMapOn(focus),
        onShowMap: () => focusMapOn(null, ['radar', 'cells']),
        // #697: a 👍/👎 on the highlight, with the rated line as its context
        // (the line is regenerated as the weather changes). Not on a replayed
        // tick (#769): the rating log is for the line as the pilot met it.
        onRateHighlight: isReplaying(state.replay) ? undefined : async (highlight, sentiment, comment, contactOk) => {
          await api.submitFeedback({
            flight_id: live.flight_id,
            pack_timestamp: live.pack_timestamp,
            category: 'highlight_rating',
            comment,
            sentiment,
            target: 'live_highlight',
            contact_ok: contactOk,
            context: {
              facts_hash: highlight.facts_hash,
              generated_at: highlight.generated_at,
              model: highlight.model,
              text: highlight.text,
            },
          });
          ratedHighlights.add(highlightRatingKey(live.flight_id, highlight));
        },
        onDetailsToggle: (open) => writeFlag(DETAILS_OPEN_KEY, open),
        onDepartureToggle: (open) => writeFlag(departureOpenKey(live.flight_id), open),
      }, {
        highlightRated: ratedKey != null && ratedHighlights.has(ratedKey),
        detailsOpen: readFlag(DETAILS_OPEN_KEY),
        departureOpen: readFlag(departureOpenKey(live.flight_id)),
        // #881: the last read failed (or the browser is offline). A replayed
        // tick is a recording: no banner there.
        offlineSince: !isReplaying(state.replay) && (state.liveOffline || navigator.onLine === false)
          ? live.live_updated_at ?? glance.as_of
          : null,
      });
      // Fill the "N min ago" the card leaves empty; the poll re-ages it after.
      refreshAges();
    }

    // The ribbon needs the nutshell: without a glance the tick could not
    // build either, and a ribbon on its own has no heading to read it by.
    const hasRibbon = hasGlance && !!ribbon;
    liveRibbonShown = hasRibbon;
    syncRibbonWrapper(ribbonWrapper);
    ribbonTeardown?.();
    ribbonTeardown = null;
    if (hasRibbon && ribbonEl && ribbon) {
      // The tooltips' airports: the ribbon's own tick when the layer has
      // them, else the pack's.
      const airports = liveView?.route_observations?.airports
        ?? state.snapshot?.route_observations?.airports ?? null;
      ribbonTeardown = mountRibbon(ribbonEl, ribbon, liveView?.storms, {
        onFocus: (focus) => focusMapOn(focus),
        onStorm: (storm) => {
          showPopupContent(stormDetailHtml(storm));
          // The popup's own "Show on map": close it, then frame the map.
          document.querySelector<HTMLElement>('.storm-detail [data-storm-map]')
            ?.addEventListener('click', () => {
              hideMetricInfo();
              focusMapOn(storm.focus ?? null);
            });
        },
      }, airports, glance?.flight?.marker_label ?? null);
    }
  }

  // --- Debrief recap + single-tick replay (#769) ----------------------------
  //
  // During the live window the "Along the route" section is live as before,
  // plus a row of recorded tick chips; after it, the section opens on the
  // recap. Picking a tick (chip, recap stretch, alert marker, grid row, a
  // point on the route) re-renders the whole Observed group from
  // `/live/at` until "Back to live / recap". Live polling keeps running
  // meanwhile; it just does not replace the view (`helpers/debrief-replay`).
  let liveRibbonShown = false;
  let replayPanelShown = false;
  let recapHandle: RecapHandle | null = null;
  let recapMounted: { recap: RecapResponse; ticks: unknown } | null = null;
  let recapForecastDrawn: unknown = null;
  /** The grid toggle as the pilot left it; null = default by width. */
  let recapGridOn: boolean | null = null;

  const flightDeparture = (f: FlightResponse) =>
    f.departure_time || { target_date: f.target_date, target_time_utc: f.target_time_utc };
  // A late take-off moves the end (#877): the live layer's progress says so.
  const windowPast = (f: FlightResponse | null, live: LiveLayer | null) =>
    !!f && isLiveWindowPast(flightDeparture(f), f.flight_duration_hours, Date.now(), live?.progress);
  const windowStarted = (f: FlightResponse | null) =>
    !!f && Date.now() >= departureMs(flightDeparture(f)) - LIVE_WINDOW_BEFORE_H * 3600_000;

  function syncRibbonWrapper(wrapper: HTMLElement | null = document.getElementById('observed-ribbon-wrapper')): void {
    if (wrapper) wrapper.style.display = liveRibbonShown || replayPanelShown ? '' : 'none';
  }

  /** The snapshot the snapshot-driven Observed sections render: the tick
   *  folded in while replaying (memoised on the two references). */
  let tickSnapshotMemo: { snap: ForecastSnapshot; view: LiveTickResponse; out: ForecastSnapshot } | null = null;
  function observedSnapshot(state: BriefingState): ForecastSnapshot | null {
    if (!isReplaying(state.replay) || !state.snapshot) return state.snapshot;
    const view = state.replay.view;
    if (tickSnapshotMemo?.snap !== state.snapshot || tickSnapshotMemo.view !== view) {
      tickSnapshotMemo = { snap: state.snapshot, view, out: snapshotAtTick(state.snapshot, view) };
    }
    return tickSnapshotMemo.out;
  }

  /** "N min ago" is measured from the tick while replaying. */
  function agesNow(state: BriefingState): number {
    return isReplaying(state.replay) ? isoToMs(state.replay.view.tick_at) : Date.now();
  }
  function refreshAges(): void {
    ui.refreshLiveAges(agesNow(store.getState()));
  }

  /** Radar & lightning cards, METAR table, SIGMETs and the changes panel. */
  function renderObservedSources(state: BriefingState): void {
    const snap = observedSnapshot(state);
    ui.renderRefreshDelta(snap, state.currentPack?.fetch_timestamp ?? null, agesNow(state));
    ui.renderObservedConditions(snap);
    ui.renderRouteSigmets(snap);
    // No ↻ on a replayed tick: it would refresh live data the view ignores.
    ui.renderRouteObservations(snap, isReplaying(state.replay) ? undefined : () => store.getState().refreshObservations());
    refreshAges();
  }

  /** Route point → tick: the aircraft's time there, then the last tick at
   *  or before it. The recap's times after the window, the ticks' own
   *  positions during it. */
  function tickAtRoutePoint(state: BriefingState, alongNm: number): string | null {
    const ticks = state.ticks ?? [];
    const onRecap = state.recap?.status === 'ok';
    const points = onRecap ? recapTimePoints(state.recap!) : tickTimePoints(ticks);
    // During the window the ticks' own positions are the only times known:
    // a point past the last one has not been reached, so it has no tick
    // (clamping would offer the latest tick as if it were about that point).
    if (!onRecap && points.length > 0 && alongNm > points[points.length - 1].along_nm) return null;
    return tickForRoutePoint(alongNm, points, ticks)?.tick_at ?? null;
  }

  function onPackPicked(ts: string): void {
    void store.getState().selectPack(ts);
    // #769: the pack list also picks the recap's forecast row.
    if (store.getState().recap) void store.getState().loadRecapForecast(ts);
  }

  function renderReplayPanel(state: BriefingState): void {
    const panel = document.getElementById('observed-replay');
    const bar = document.getElementById('observed-mode-bar');
    const ribbonEl = document.getElementById('observed-ribbon-section');
    if (!panel || !bar) return;
    if (!panel.dataset.wired) {
      panel.dataset.wired = '1';
      panel.innerHTML = '<div class="replay-chips-host"></div><div class="recap-host"></div>';
      panel.addEventListener('click', (ev) => {
        const chip = (ev.target as Element | null)?.closest<HTMLElement>('[data-tick]');
        if (chip?.dataset.tick) void store.getState().viewTick(chip.dataset.tick);
      });
      panel.addEventListener('change', (ev) => {
        const sel = (ev.target as Element | null)?.closest<HTMLSelectElement>('[data-testid="tick-select"]');
        if (sel?.value) void store.getState().viewTick(sel.value);
      });
      // ← / → step through the ticks while focus is on a stepper button (the
      // select handles its own arrows).
      panel.addEventListener('keydown', (ev) => {
        if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') return;
        const target = ev.target as Element | null;
        if (!target?.closest('[data-testid="tick-stepper"]') || target.closest('select')) return;
        const btn = panel.querySelector<HTMLElement>(
          `[data-testid="${ev.key === 'ArrowLeft' ? 'tick-prev' : 'tick-next'}"]`);
        if (btn?.dataset.tick) {
          ev.preventDefault();
          void store.getState().viewTick(btn.dataset.tick);
        }
      });
      bar.addEventListener('click', (ev) => {
        if ((ev.target as Element | null)?.closest('[data-testid="mode-bar-back"]')) store.getState().backToBase();
      });
    }
    const chipsHost = panel.querySelector<HTMLElement>('.replay-chips-host')!;
    const recapHost = panel.querySelector<HTMLElement>('.recap-host')!;
    const past = windowPast(state.flight, state.live);
    const ticks = state.ticks ?? [];
    const replay = state.replay;

    const text = modeBarText(replay);
    if (text) {
      bar.innerHTML = modeBarHtml(text, past ? t('debrief.backToRecap') : t('debrief.backToLive'));
      bar.hidden = false;
    } else {
      bar.hidden = true;
      bar.innerHTML = '';
    }

    // Tick chips, plus the route point selected on the cross-section / map.
    let pointChip = '';
    const idx = state.selectedPointIndex;
    const point = idx != null ? state.routeAnalyses?.analyses?.[idx] : null;
    if (point && ticks.length) {
      const tick = tickAtRoutePoint(state, point.distance_from_origin_nm);
      if (tick) {
        pointChip = `<button type="button" class="tick-chip tick-chip-point" data-tick="${escapeHtml(tick)}"`
          + ` data-testid="route-point-tick">${escapeHtml(t('debrief.selectedPointTick', {
            nm: Math.round(point.distance_from_origin_nm), tick: formatHhmmZ(tick),
          }))}</button>`;
      }
    }
    // Re-rendering drops focus: put it back on the same stepper control so
    // ← / → and repeated clicks keep working.
    const focusedId = (document.activeElement as HTMLElement | null)?.closest('[data-testid="tick-stepper"]')
      ? (document.activeElement as HTMLElement).dataset.testid : undefined;
    chipsHost.innerHTML = ticks.length
      ? tickStepperHtml(ticks, replay.kind === 'base' ? null : replay.tick, pointChip)
      : '';
    if (focusedId) chipsHost.querySelector<HTMLElement>(`[data-testid="${focusedId}"]`)?.focus();

    // The recap: after the window, on the base view. Shown before mounting,
    // so the drawing measures a real width.
    const showRecap = past && replay.kind === 'base' && !!state.recap;
    // The last tick's live ribbon would sit under the recap reading "now".
    if (ribbonEl) ribbonEl.style.display = showRecap ? 'none' : '';
    replayPanelShown = ticks.length > 0 || showRecap;
    syncRibbonWrapper();
    if (showRecap && state.recap) {
      const forecast = state.recapForecast ?? state.recap.forecast ?? null;
      const bands = forecastLaneBands(forecast);
      if (recapMounted?.recap !== state.recap || recapMounted.ticks !== state.ticks || !recapHandle) {
        recapHandle?.teardown();
        recapHandle = mountRecap(recapHost, {
          recap: state.recap,
          forecast,
          bands,
          ticks,
          // A collapsed section measures 0: fall back to the window.
          showGrid: recapGridOn ?? (panel.clientWidth || window.innerWidth) >= GRID_WIDE_PX,
        }, {
          onTick: (tick) => { void store.getState().viewTick(tick); },
          onRoutePoint: (nm) => {
            const tick = tickAtRoutePoint(store.getState(), nm);
            if (tick) void store.getState().viewTick(tick);
          },
          onStorm: (storm) => showPopupContent(stormDetailHtml(storm)),
        }, (on) => { recapGridOn = on; });
        recapMounted = { recap: state.recap, ticks: state.ticks };
        recapForecastDrawn = forecast;
      } else if (recapForecastDrawn !== forecast) {
        // Pack picker: only the forecast lane changes. The handle keeps it,
        // so a collapsed section draws it when it is next laid out.
        recapHandle.setForecast(forecast, bands);
        recapForecastDrawn = forecast;
      }
    } else if (recapHandle) {
      recapHandle.teardown();
      recapHandle = null;
      recapMounted = null;
      recapHost.innerHTML = '';
    }
  }

  /** Load the ticks (and the recap after the window) once the window has
   *  opened. `segments` only after it: the grid is a recap view. */
  function loadDebrief(): void {
    const s = store.getState();
    if (!windowStarted(s.flight)) return;
    const past = windowPast(s.flight, s.live);
    void s.loadTicks(past);
    if (past) {
      void s.loadRecap();
      void loadDebriefSection();
    }
  }

  // --- Debrief section (#1024) ------------------------------------------------
  // After the window, the owner's report opens the Observed group: headline,
  // flown / cancelled, the server's questions. Everything is the server's
  // (`/debrief/report`); a save reloads the recap (a cancelled flight's recap
  // reads the planned times).
  let debriefSection: DebriefSectionHandle | null = null;
  let debriefSectionFor: string | null = null;

  async function loadDebriefSection(): Promise<void> {
    const flight = store.getState().flight;
    const wrapper = document.getElementById('debrief-report-wrapper');
    const host = document.getElementById('debrief-report-section');
    if (!flight || !wrapper || !host) return;
    const isOwner = !!user && flight.user_id === user.id;
    if (!isOwner || debriefSectionFor === flight.id) return;
    debriefSectionFor = flight.id;
    let report;
    try {
      report = await fetchDebriefReport(flight.id);
    } catch (err) {
      console.warn('Debrief report failed to load', err);
      debriefSectionFor = null;
      return;
    }
    debriefSection?.teardown();
    wrapper.style.display = '';
    debriefSection = mountDebriefSection(host, flight.id, { report, debrief: flight.debrief ?? null }, () => {
      void store.getState().loadRecap();
    });
    // A push or the flight page's card links here with #debrief.
    if (window.location.hash === '#debrief') wrapper.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  // The 3D route view (#1089): shown when the briefing has a flight path,
  // greyed out with the server's note once no served 3D run covers departure.
  let route3dToken = 0;
  async function renderRoute3dLink(state: BriefingState): Promise<void> {
    const row = document.getElementById('viz-3d-row');
    const link = document.getElementById('viz-3d-link') as HTMLAnchorElement | null;
    const note = document.getElementById('viz-3d-note');
    if (!row || !link || !note) return;
    const my = ++route3dToken;
    const flight = state.flight; const pack = state.currentPack;
    if (!flight || !pack || !state.routeAnalyses?.flight_path) { row.style.display = 'none'; return; }
    let covered = true; let why = '';
    try {
      const R = await fetchRoute3D(API_BASE, flight.id, pack.fetch_timestamp);
      covered = routeCovered(R);
      why = R.atmos3d_note ?? '';
    } catch {
      // Unknown: keep the link usable; the 3D view explains what it can.
    }
    if (my !== route3dToken) return;
    row.style.display = '';
    link.classList.toggle('is-disabled', !covered);
    if (covered) link.href = route3dMapUrl(flight.id, pack.fetch_timestamp);
    else link.removeAttribute('href');
    link.setAttribute('aria-disabled', String(!covered));
    note.textContent = covered ? '' : why;
  }

  store.subscribe((state, prev) => {
    // Resolve 'auto' units against this flight's region (US flights → US units)
    // before any sub-render reads getUnitsRegion(). No-op for a forced pref.
    if (state.snapshot !== prev.snapshot && state.snapshot) {
      setFlightRegion(regionFromIcaos(state.snapshot.route.waypoints.map(w => w.icao)));
    }
    if (state.flight !== prev.flight || state.snapshot !== prev.snapshot || state.routeAnalyses !== prev.routeAnalyses) {
      ui.renderHeader(state.flight, state.snapshot, state.routeAnalyses?.flight_path ?? null);
    }
    if (
      state.flight !== prev.flight
      || state.routeAnalyses !== prev.routeAnalyses
      || state.routeAdvisories !== prev.routeAdvisories
      || state.snapshot !== prev.snapshot
    ) {
      const isOwner = !!user && state.flight?.user_id === user.id;
      ui.renderStalePackBanner(state.flight, state.routeAnalyses, isOwner, stalePackOnRefresh, stalePackOnReanchor, state.routeAdvisories?.cruise_altitude_ft ?? null, state.snapshot?.route?.cruise_altitude_ft ?? null);
    }
    // The manifest carries the profile's graded methods (#410) — recompute the
    // preferred methods that drive the compact cross-section (and re-apply the
    // compact layer set if active) before the render block below reads them.
    if (state.routeAdvisories !== prev.routeAdvisories) {
      refreshPreferredMethods();
    }
    if (state.flight !== prev.flight) {
      ui.renderBriefingSharing(state.flight, sharingHandlers);
    }
    if (state.flight !== prev.flight || state.currentPack !== prev.currentPack || state.routeAnalyses !== prev.routeAnalyses) {
      void renderRoute3dLink(state);
    }
    if (state.packs !== prev.packs || state.currentPack !== prev.currentPack) {
      ui.renderHistoryDropdown(
        state.packs,
        state.currentPack?.fetch_timestamp || null,
        onPackPicked,
      );
    }
    // Re-attach analytics context whenever the selected pack changes —
    // history-dropdown switches and refresh-completed both land here.
    if (state.currentPack !== prev.currentPack && state.flight && state.currentPack) {
      setBriefingContext(state.flight.id, state.currentPack.fetch_timestamp);
      // A new pack timestamp (i.e. one not previously in state.packs) means
      // a refresh just completed. Emit briefing.refreshed once for it.
      // Guard on prev.packs being non-empty: on initial page load it is
      // always empty so ``some()`` returns false and we'd fire refreshed
      // for every first visit, inflating the count 1:1 with briefing.opened.
      const wasNew =
        prev.packs.length > 0 &&
        !prev.packs.some(
          (p: { fetch_timestamp: string }) => p.fetch_timestamp === state.currentPack!.fetch_timestamp,
        );
      if (wasNew) {
        track(EVENTS.BRIEFING_REFRESHED);
      }
    }
    if (
      state.currentPack !== prev.currentPack ||
      state.snapshot !== prev.snapshot ||
      state.digest !== prev.digest ||
      state.digestPending !== prev.digestPending ||
      state.routeAnalyses !== prev.routeAnalyses ||
      state.routeAdvisories !== prev.routeAdvisories ||
      state.altAdvisories !== prev.altAdvisories ||
      state.showingAlt !== prev.showingAlt ||
      state.elevationProfile !== prev.elevationProfile ||
      state.advisoryAltitudeOverride !== prev.advisoryAltitudeOverride ||
      state.windOverlay !== prev.windOverlay
    ) {
      ui.renderAssessment(state.currentPack, state.flight, state.routeAdvisories, state.altAdvisories, state.digestPending, () => store.getState().generateDigest());
      // Re-check here too, not just on first load: the history dropdown swaps
      // packs in place and a refresh lands one, so a chip painted beside a
      // GREEN pack would otherwise still be sitting there on a RED one.
      void initDonateNudge(state.currentPack?.assessment);
      ui.togglePackSections(!!state.currentPack);
      renderAdvisories(getEffectiveAdvisories(state), () => store.getState().recalculateAdvisories(), state.displayMode, getAltitudeOverrideConfig(state), handleAltitudeTable, getAltTimeToggleConfig(state), getProfileSelectorConfig(state), handleAdvisoryChip, isFlightOwner(state));
      ui.renderDigestLiveCaveat(state.currentPack, state.snapshot);
      renderObservedSources(state);
      ui.renderRouteAlternates(state.snapshot);
      ui.renderSynopsis(state.flight, state.currentPack, state.digest, state.displayMode, state.digestPending, state.snapshot?.route?.cruise_altitude_ft ?? null);
      ui.renderDwdCharts(state.flight, state.currentPack, user.is_admin || !!state.currentPack?.metoffice_charts_public);
      ui.renderDWDOverview(state.flight, state.currentPack, user.is_admin);
      ui.renderGramet(state.flight, state.currentPack);
      renderPointSections(state);
      renderVisualization(state);
      ui.updateWindyLink(state.routeAnalyses, state.selectedPointIndex, state.selectedModel);
    }
    // The nutshell + ribbon follow the live layer, which the poll replaces on
    // its own cadence; `currentPack`/`snapshot` may be untouched for an hour.
    // The only thing they take from the snapshot is whether it carries
    // observed conditions (the "Show radar & cells on map" button), so key on
    // that rather than on the snapshot reference: re-mounting rebuilds the
    // card's innerHTML and would drop keyboard focus from a glance line on
    // every unrelated snapshot update (an observations refresh, a ↻).
    const observedNow = !!state.snapshot?.observed_conditions;
    if (
      observedLive(state.replay, state.live) !== observedLive(prev.replay, prev.live)
      || observedNow !== !!prev.snapshot?.observed_conditions
      || state.liveOffline !== prev.liveOffline
    ) {
      renderObservedLive(state);
    }
    // #769: a tick picked or left re-renders the snapshot-driven sections;
    // a live update while replaying leaves them alone (observedSnapshot).
    // The cross-section follows too (#1135): its observed inputs are the tick's.
    if (state.replay !== prev.replay) {
      renderObservedSources(state);
      // Only when the tick on screen changes (not on 'loading': the previous
      // view stays until the next one lands).
      if (observedLive(state.replay, null) !== observedLive(prev.replay, null)) renderVisualization(state);
    }
    if (
      state.replay !== prev.replay
      || state.ticks !== prev.ticks
      || state.recap !== prev.recap
      || state.recapForecast !== prev.recapForecast
      || state.selectedPointIndex !== prev.selectedPointIndex
      || state.routeAnalyses !== prev.routeAnalyses
      // A late take-off learned from /live moves the window end (#877).
      || state.live?.progress?.eta_destination !== prev.live?.progress?.eta_destination
    ) {
      renderReplayPanel(state);
    }
    // During the window each new tick adds a chip: re-read the index only
    // when the layer was rebuilt, not on every poll that touches `live`.
    if (
      state.live !== prev.live && state.live
      && state.live.live_updated_at !== prev.live?.live_updated_at
      && windowStarted(state.flight) && !windowPast(state.flight, state.live)
    ) {
      void store.getState().loadTicks();
    }
    if (
      state.timeOptions !== prev.timeOptions ||
      state.currentPack !== prev.currentPack ||
      state.flight !== prev.flight
    ) {
      renderTimeScenarios(state);
    }
    if (
      state.freshness !== prev.freshness ||
      state.freshnessLoading !== prev.freshnessLoading ||
      state.currentPack !== prev.currentPack ||
      state.refreshing !== prev.refreshing ||
      state.refreshStatus !== prev.refreshStatus ||
      state.refreshStage !== prev.refreshStage ||
      state.refreshDetail !== prev.refreshDetail ||
      state.refreshElapsed !== prev.refreshElapsed ||
      state.avgRefreshSeconds !== prev.avgRefreshSeconds
    ) {
      ui.renderFreshnessBar(
        state.freshness,
        state.freshnessLoading,
        state.currentPack,
        user.is_admin,
        state.refreshing,
        state.refreshStatus,
        state.refreshStage,
        state.refreshDetail,
        () => store.getState().forceRefresh(),
        () => store.getState().checkFreshness(),
        state.refreshElapsed,
        state.avgRefreshSeconds,
      );
    }
    if (state.selectedPointIndex !== prev.selectedPointIndex) {
      renderPointSections(state);
      updateVizOverlay(state);
    }
    if (state.displayMode !== prev.displayMode || state.tierVisibility !== prev.tierVisibility) {
      applyDisplayModeClass(state.displayMode);
      updateToggleButtons(state.displayMode);
      renderPointSections(state);
      if (state.displayMode !== prev.displayMode) {
        renderAdvisories(getEffectiveAdvisories(state), () => store.getState().recalculateAdvisories(), state.displayMode, getAltitudeOverrideConfig(state), handleAltitudeTable, getAltTimeToggleConfig(state), getProfileSelectorConfig(state), handleAdvisoryChip, isFlightOwner(state));
        ui.renderSynopsis(state.flight, state.currentPack, state.digest, state.displayMode, state.digestPending, state.snapshot?.route?.cruise_altitude_ft ?? null);
        // Entering compact: enforce preferred-only layers for clouds/icing
        // (triggers vizSettings change → renderVisualization runs via that subscriber).
        // Runs even with empty preferredMethods — getCompactLayerOverrides falls
        // back to each group's defaultEnabled layer so we never strand non-preferred
        // layers enabled while their checkbox is hidden.
        if (state.displayMode === 'compact') {
          store.getState().setLayersBatch(getCompactLayerOverrides(preferredMethods, state.vizSettings.cloudStyle));
        } else {
          renderVisualization(state);
        }
      }
    }
    if (state.selectedModel !== prev.selectedModel) {
      renderPointSections(state);
      renderVisualization(state);
    }
    // The compare view's server agreement landed (#1043): repaint it.
    if ((state.compareAgreement !== prev.compareAgreement
         || state.compareAgreementStatus !== prev.compareAgreementStatus)
        && state.vizSettings.layout === 'compare' && state.vizSettings === prev.vizSettings) {
      renderVisualization(state);
    }
    // A pick during a highlight can equal the saved one (#1173): only the
    // manual flag moves, and the drawn view changes back to that pick.
    if (state.cloudViewManualFor !== prev.cloudViewManualFor && state.vizSettings === prev.vizSettings) {
      renderVisualization(state);
    }
    if (state.vizSettings !== prev.vizSettings) {
      renderVisualization(state);
      // Apply a newly-selected lens (or deep-link) to the Skew-T too, so the
      // preset is coherent across cross-section + Skew-T (#308).
      if (
        state.vizSettings.activePreset !== prev.vizSettings.activePreset ||
        state.vizSettings.skewtOverlays !== prev.vizSettings.skewtOverlays ||
        state.vizSettings.skewtPrimaryVar !== prev.vizSettings.skewtPrimaryVar
      ) {
        applySkewtPresetState();
      }
      ui.updateWindyLink(state.routeAnalyses, state.selectedPointIndex, state.selectedModel);
      renderPointSections(state);
      // Analytics: emit at most once per briefing on transition into
      // map / compare / split. The user can toggle between layouts
      // freely; counting every toggle would inflate engagement.
      if (state.vizSettings.layout !== prev.vizSettings.layout) {
        const layout = state.vizSettings.layout;
        if (layout === 'map' || layout === 'split') {
          trackOncePerBriefing(EVENTS.FORECAST_MAP_OPENED, { layout });
        } else if (layout === 'compare') {
          trackOncePerBriefing(EVENTS.COMPARE_OPENED);
        }
      }
    }
    if (state.loading !== prev.loading) {
      ui.renderLoading(state.loading);
    }
    if (state.refreshing !== prev.refreshing) {
      ui.renderRefreshing(state.refreshing);
    }
    if (state.emailing !== prev.emailing) {
      ui.renderEmailing(state.emailing);
    }
    if (state.error !== prev.error) {
      ui.renderError(state.error);
    }
    // Offer the tour only once the briefing stream is fully done so all
    // tour targets are rendered. maybeOfferTour short-circuits if the user
    // already accepted or dismissed it.
    if (
      state.currentPack !== prev.currentPack ||
      state.refreshing !== prev.refreshing ||
      state.digestPending !== prev.digestPending
    ) {
      maybeOfferTour({
        currentPack: state.currentPack,
        refreshing: state.refreshing,
        digestPending: state.digestPending,
      });
    }
  });

  // --- Wire refresh button (owner-only) ---
  const refreshBtn = document.getElementById('refresh-btn') as HTMLButtonElement;
  if (refreshBtn) {
    refreshBtn.style.display = 'none'; // hidden until flight loads
    refreshBtn.addEventListener('click', () => {
      const { flight } = store.getState();
      if (!flight) return;
      track(EVENTS.BRIEFING_REFRESH_REQUESTED);
      if (isFlightPast(flight.target_date, flight.target_time_utc, flight.flight_duration_hours)) {
        showHistoricalRefreshModal(flight);
      } else {
        store.getState().refresh();
      }
    });
  }

  function showHistoricalRefreshModal(flight: { target_date: string; id: string }): void {
    // Remove existing modal if any
    document.getElementById('historical-modal')?.remove();

    const overlay = document.createElement('div');
    overlay.id = 'historical-modal';
    overlay.className = 'feedback-modal-overlay';
    overlay.innerHTML = `
      <div class="feedback-modal">
        <h3>${t('historical.title')}</h3>
        <p class="muted" style="margin:0 0 0.75rem;">${t('historical.subtitle')}</p>
        <label for="historical-as-of-date" style="font-weight:500;font-size:0.85rem;">${t('historical.asOfDate')}</label>
        <input type="date" id="historical-as-of-date"
          value="${flight.target_date}"
          max="${flight.target_date}"
          style="width:100%;padding:0.4rem;margin:0.25rem 0 0.75rem;border:1px solid var(--border);border-radius:4px;font-family:inherit;background:var(--surface);color:var(--text);" />
        <div style="display:flex;gap:0.5rem;justify-content:flex-end;margin-top:0.75rem;">
          <button class="btn" id="historical-cancel">${t('historical.cancel')}</button>
          <button class="btn btn-primary" id="historical-refresh">${t('historical.refresh')}</button>
        </div>
      </div>`;

    document.body.appendChild(overlay);

    const dateInput = document.getElementById('historical-as-of-date') as HTMLInputElement;

    function dismiss(): void {
      overlay.remove();
    }

    document.getElementById('historical-cancel')!.addEventListener('click', dismiss);
    overlay.addEventListener('click', (e) => { if (e.target === overlay) dismiss(); });

    function onEsc(e: KeyboardEvent): void {
      if (e.key === 'Escape') { dismiss(); document.removeEventListener('keydown', onEsc); }
    }
    document.addEventListener('keydown', onEsc);

    document.getElementById('historical-refresh')!.addEventListener('click', () => {
      const asOfDate = dateInput.value;
      dismiss();
      store.getState().refresh(asOfDate);
    });

    dateInput.focus();
  }

  // --- Wire download menu (PDF report + FlightExchange export) ---
  const pdfBtn = document.getElementById('pdf-btn') as HTMLButtonElement;
  const downloadMenu = document.getElementById('download-menu');
  const downloadMenuList = document.getElementById('download-menu-list');
  if (pdfBtn && downloadMenu && downloadMenuList) {
    // Localize menu labels (HTML carries English defaults).
    const pdfItem = document.getElementById('download-pdf-item');
    const exchangeItem = document.getElementById('download-exchange-item');
    if (pdfItem) pdfItem.textContent = t('download.pdf');
    if (exchangeItem) exchangeItem.textContent = t('download.flightExchange');
    pdfBtn.setAttribute('aria-label', t('download.menu'));
    pdfBtn.setAttribute('title', t('download.menu'));

    function closeDownloadMenu(): void {
      downloadMenuList!.hidden = true;
      pdfBtn!.setAttribute('aria-expanded', 'false');
      document.removeEventListener('click', onOutsideClick);
    }
    function onOutsideClick(e: MouseEvent): void {
      if (!downloadMenu!.contains(e.target as Node)) closeDownloadMenu();
    }

    pdfBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      const open = downloadMenuList.hidden;
      if (open) {
        downloadMenuList.hidden = false;
        pdfBtn.setAttribute('aria-expanded', 'true');
        // Defer so this same click doesn't immediately close the menu.
        setTimeout(() => document.addEventListener('click', onOutsideClick), 0);
      } else {
        closeDownloadMenu();
      }
    });

    pdfItem?.addEventListener('click', () => {
      closeDownloadMenu();
      const { flight, currentPack } = store.getState();
      if (flight && currentPack) {
        window.open(
          api.reportPdfUrl(flight.id, currentPack.fetch_timestamp),
          '_blank',
        );
      }
    });

    exchangeItem?.addEventListener('click', async () => {
      closeDownloadMenu();
      const { flight } = store.getState();
      if (!flight) return;
      try {
        const exchange = await api.fetchFlightExchange(flight.id);
        const slug = [flight.waypoints[0], flight.waypoints[flight.waypoints.length - 1]]
          .filter(Boolean)
          .join('-')
          .toLowerCase() || 'flight';
        downloadJsonFile(
          exchange,
          `flightexchange_${slug}_${flight.target_date}.json`,
        );
      } catch (err) {
        ui.renderError(
          err instanceof Error ? err.message : t('download.exchangeFailed'),
        );
      }
    });
  }

  /** Trigger a client-side download of a JSON object as a file. */
  function downloadJsonFile(data: unknown, filename: string): void {
    const blob = new Blob([JSON.stringify(data, null, 2)], {
      type: 'application/json',
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  // --- Wire email button ---
  const emailBtn = document.getElementById('email-btn') as HTMLButtonElement;
  if (emailBtn) {
    emailBtn.addEventListener('click', () => {
      store.getState().sendEmail();
    });
  }

  // --- Wire feedback button + modal ---
  const feedbackBtn = document.getElementById('feedback-btn') as HTMLButtonElement;
  if (feedbackBtn) {
    feedbackBtn.addEventListener('click', () => {
      const { flight, currentPack } = store.getState();
      if (!flight) return;
      showFeedbackModal(flight.id, currentPack?.fetch_timestamp ?? '');
    });
  }

  function showFeedbackModal(flightId: string, packTimestamp: string): void {
    // Remove existing modal if any
    document.getElementById('feedback-modal')?.remove();

    const categories = [
      ['data_issue', t('feedback.cat.dataIssue')],
      ['too_conservative', t('feedback.cat.tooConservative')],
      ['too_optimistic', t('feedback.cat.tooOptimistic')],
      ['incorrect_interpretation', t('feedback.cat.incorrectInterpretation')],
      ['other', t('feedback.cat.other')],
    ];
    const optionsHtml = categories
      .map(([val, label]) => `<option value="${val}">${label}</option>`)
      .join('');

    const overlay = document.createElement('div');
    overlay.id = 'feedback-modal';
    overlay.className = 'feedback-modal-overlay';
    overlay.innerHTML = `
      <div class="feedback-modal">
        <h3>${t('feedback.title')}</h3>
        <p class="muted" style="margin:0 0 0.75rem;">${t('feedback.subtitle')}</p>
        <label for="feedback-category" style="font-weight:500;font-size:0.85rem;">${t('feedback.categoryLabel')}</label>
        <select id="feedback-category" style="width:100%;padding:0.4rem;margin:0.25rem 0 0.75rem;border:1px solid var(--border);border-radius:4px;">
          ${optionsHtml}
        </select>
        <label for="feedback-comment" style="font-weight:500;font-size:0.85rem;">${t('feedback.commentLabel')}</label>
        <textarea id="feedback-comment" rows="4" style="width:100%;padding:0.4rem;margin:0.25rem 0 0;border:1px solid var(--border);border-radius:4px;resize:vertical;font-family:inherit;" placeholder="${t('feedback.commentPlaceholder')}"></textarea>
        <label style="display:flex;align-items:center;gap:0.4rem;font-size:0.85rem;margin-top:0.5rem;cursor:pointer;">
          <input type="checkbox" id="feedback-contact-ok" checked> ${t('feedback.contactOk')}
        </label>
        <div id="feedback-error" style="color:#dc3545;font-size:0.8rem;min-height:1.2em;margin-top:0.25rem;"></div>
        <div style="display:flex;gap:0.5rem;justify-content:flex-end;margin-top:0.75rem;">
          <button class="btn" id="feedback-cancel">${t('feedback.cancel')}</button>
          <button class="btn btn-primary" id="feedback-submit">${t('feedback.submit')}</button>
        </div>
      </div>`;

    document.body.appendChild(overlay);

    const commentEl = document.getElementById('feedback-comment') as HTMLTextAreaElement;
    const categoryEl = document.getElementById('feedback-category') as HTMLSelectElement;
    const errorEl = document.getElementById('feedback-error')!;
    const submitBtn = document.getElementById('feedback-submit') as HTMLButtonElement;

    function dismiss(): void {
      overlay.remove();
    }

    document.getElementById('feedback-cancel')!.addEventListener('click', dismiss);
    overlay.addEventListener('click', (e) => { if (e.target === overlay) dismiss(); });

    function onEsc(e: KeyboardEvent): void {
      if (e.key === 'Escape') { dismiss(); document.removeEventListener('keydown', onEsc); }
    }
    document.addEventListener('keydown', onEsc);

    submitBtn.addEventListener('click', async () => {
      const comment = commentEl.value.trim();
      if (!comment) {
        errorEl.textContent = t('feedback.errorEmpty');
        return;
      }
      errorEl.textContent = '';
      submitBtn.disabled = true;
      submitBtn.textContent = t('feedback.submitting');

      try {
        const contactOk = (document.getElementById('feedback-contact-ok') as HTMLInputElement | null)?.checked ?? false;
        await api.submitFeedback({
          flight_id: flightId,
          pack_timestamp: packTimestamp,
          category: categoryEl.value,
          comment,
          target: 'general',
          contact_ok: contactOk,
        });
        // Show success state
        const modal = overlay.querySelector('.feedback-modal')!;
        modal.innerHTML = `
          <h3>${t('feedback.thanks')}</h3>
          <p class="muted">${t('feedback.submitted')}</p>`;
        setTimeout(dismiss, 1500);
      } catch (err) {
        errorEl.textContent = t('feedback.failedSubmit', { error: String(err) });
        submitBtn.disabled = false;
        submitBtn.textContent = t('feedback.submit');
      }
    });

    // Focus textarea
    commentEl.focus();
  }

  // Model selector is now in the cross-section controls panel (viz-model-select)

  // --- Wire display mode toggle ---
  const toggleContainer = document.getElementById('display-mode-toggle');
  if (toggleContainer) {
    toggleContainer.addEventListener('click', (e) => {
      const btn = (e.target as HTMLElement).closest('.btn-toggle') as HTMLElement | null;
      if (btn && btn.dataset.mode) {
        const from = store.getState().displayMode;
        const to = btn.dataset.mode as DisplayMode;
        if (from !== to) {
          track(EVENTS.DISPLAY_MODE_CHANGED, { from, to });
        }
        store.getState().setDisplayMode(to);
      }
    });
  }

  // --- Wire tier toggle buttons (delegated) ---
  document.addEventListener('click', (e) => {
    const btn = (e.target as HTMLElement).closest('.tier-toggle-btn') as HTMLElement | null;
    if (btn && btn.dataset.tier) {
      store.getState().toggleTier(btn.dataset.tier as 'key' | 'useful' | 'advanced');
    }
  });

  // --- Wire collapsible sections ---
  function loadCollapsedSections(): Set<string> {
    try {
      const v = localStorage.getItem('wb_collapsedSections');
      if (v) return new Set(JSON.parse(v));
    } catch { /* ignore */ }
    return new Set();
  }

  function saveCollapsedSections(collapsed: Set<string>): void {
    try { localStorage.setItem('wb_collapsedSections', JSON.stringify([...collapsed])); } catch { /* ignore */ }
  }

  const collapsedSections = loadCollapsedSections();
  // Apply persisted collapsed state
  document.querySelectorAll('.section.collapsible[data-section]').forEach((el) => {
    const key = (el as HTMLElement).dataset.section!;
    if (collapsedSections.has(key)) {
      el.classList.add('collapsed');
    }
  });

  document.addEventListener('click', (e) => {
    const h3 = (e.target as HTMLElement).closest('.section.collapsible > h3');
    if (!h3) return;
    const section = h3.parentElement as HTMLElement;
    const key = section.dataset.section;
    section.classList.toggle('collapsed');
    if (key) {
      if (section.classList.contains('collapsed')) {
        collapsedSections.add(key);
      } else {
        collapsedSections.delete(key);
      }
      saveCollapsedSections(collapsedSections);
    }
    // Re-render viz canvases if cross-section was just expanded (canvas needs size)
    if (key === 'cross-section' && !section.classList.contains('collapsed')) {
      if (vizRenderer) vizRenderer.render();
      if (compareRenderer) compareRenderer.render();
      if (routeGraphRenderer && store.getState().vizSettings.routeGraphVisible) routeGraphRenderer.render();
      if (mapRenderer) {
        mapRenderer.invalidateSize();
        mapRenderer.render();
      }
    }
  });

  // --- Sidebar layout ---
  // Reparents header/freshness/controls into a rail and adds a scroll-spy
  // section nav + focus mode.
  initBriefingLayout();
  // `?section=<key>` opens focused on one section, and a framing page can
  // switch it with `wb-frame:section` messages. Sections exist statically in
  // briefing.html, so this needs no data; renderers fill them in later.
  initSectionFocus(params);

  // --- Wire image lightbox ---
  const lightbox = document.getElementById('lightbox');
  const lightboxImg = document.getElementById('lightbox-img') as HTMLImageElement;
  if (lightbox && lightboxImg) {
    document.addEventListener('click', (e) => {
      const target = e.target as HTMLElement;
      if (target.classList.contains('skewt-img')) {
        lightboxImg.src = (target as HTMLImageElement).src;
        lightbox.classList.add('active');
      }
    });
    lightbox.addEventListener('click', () => {
      lightbox.classList.remove('active');
      lightboxImg.src = '';
    });
  }

  // --- Live observation layer (#637) ---
  // The server refreshes the live layer every ~10 min from departure−3h to
  // arrival+1h. While the page is open in that window, poll the latest pack
  // meta every 5 min (store.syncLatest: a new pack → select it; a newer
  // live_updated_at → fold the live layer into the snapshot). Hidden tabs
  // skip ticks and re-sync as soon as they become visible again.
  const LIVE_POLL_MS = 5 * 60_000;
  const LIVE_AGE_TICK_MS = 60_000;
  // Start the poll a little ahead of the window so a page left open before
  // departure−3h picks the layer up when it begins (ticks no-op until then).
  const LIVE_PREWINDOW_MS = 6 * 3600_000;
  let livePollTimer: ReturnType<typeof setInterval> | null = null;
  let liveAgeTimer: ReturnType<typeof setInterval> | null = null;
  let liveSyncInFlight = false;
  let liveVisibilityWired = false;

  const stopLivePolling = () => {
    if (livePollTimer !== null) { clearInterval(livePollTimer); livePollTimer = null; }
    if (liveAgeTimer !== null) { clearInterval(liveAgeTimer); liveAgeTimer = null; }
  };

  const runLiveSync = async () => {
    if (liveSyncInFlight || document.visibilityState === 'hidden') return;
    const f = store.getState().flight;
    if (!f) return;
    const now = Date.now();
    const progress = store.getState().live?.progress;
    if (isLiveWindowPast(liveDeparture(f), f.flight_duration_hours, now, progress)) {
      stopLivePolling();
      // #769: the window just closed with the page open: open on the recap.
      loadDebrief();
      return;
    }
    if (!isInLiveWindow(liveDeparture(f), f.flight_duration_hours, now, progress)) return;
    liveSyncInFlight = true;
    try {
      await store.getState().syncLatest();
    } catch {
      /* non-critical: next tick retries */
    } finally {
      liveSyncInFlight = false;
    }
    refreshAges();
  };

  /** Resolves once the window is decided: at once, or after the one `/live`
   *  read a flight past its planned window needs first (#877). */
  const startLiveLayer = async (caughtUp = false): Promise<void> => {
    const s = store.getState();
    const f = s.flight;
    if (!f || !s.currentPack) return;
    const now = Date.now();
    const dep = liveDeparture(f);
    const progress = s.live?.progress;
    const inWindow = isInLiveWindow(dep, f.flight_duration_hours, now, progress);
    const viewingLatest = s.packs.length === 0
      || s.packs[0].fetch_timestamp === s.currentPack.fetch_timestamp;
    // Past the planned window with no progress known yet: the flight may have
    // taken off late (#877). Read /live once while the server could still be
    // keeping it live, then decide again from its progress.
    if (viewingLatest && !caughtUp && !s.live
        && isLiveWindowPast(dep, f.flight_duration_hours, now)
        && now <= lateLiveWindowEndMs(dep, f.flight_duration_hours)) {
      await s.loadLive();
      if (store.getState().live) await startLiveLayer(true);
      return;
    }
    // The catch-up read of /live is the store's: `selectPack` does it on
    // every latest-pack selection inside the window (#898).
    if (isLiveWindowPast(dep, f.flight_duration_hours, now, progress)) return;
    const opensSoon = !inWindow && departureMs(dep) - LIVE_WINDOW_BEFORE_H * 3600_000 - now <= LIVE_PREWINDOW_MS;
    if (!inWindow && !opensSoon) return;
    if (livePollTimer === null) {
      livePollTimer = setInterval(() => { void runLiveSync(); }, LIVE_POLL_MS);
      liveAgeTimer = setInterval(() => {
        if (document.visibilityState !== 'hidden') refreshAges();
      }, LIVE_AGE_TICK_MS);
    }
    if (!liveVisibilityWired) {
      liveVisibilityWired = true;
      // #881: the offline banner follows the browser too; back online, read
      // at once (a success clears it).
      window.addEventListener('offline', () => store.getState().setLiveOffline(true));
      // Clear at once: the next read re-raises it if the server still fails,
      // and outside the poll's window there may be no next read.
      window.addEventListener('online', () => {
        store.getState().setLiveOffline(false);
        void runLiveSync();
      });
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState !== 'visible' || livePollTimer === null) return;
        refreshAges();
        void runLiveSync();
      });
    }
  };

  // --- Load flight data, then render even if no packs exist ---
  store.getState().loadFlight(flightId).then(async () => {
    // If a specific pack timestamp was requested via URL, select it
    if (packTimestamp) {
      const s = store.getState();
      const matchingPack = s.packs.find(p => p.fetch_timestamp === packTimestamp);
      if (matchingPack && s.currentPack?.fetch_timestamp !== packTimestamp) {
        await store.getState().selectPack(packTimestamp);
      }
    }
  }).then(() => {
    const s = store.getState();
    ui.renderHeader(s.flight, s.snapshot, s.routeAnalyses?.flight_path ?? null);
    {
      const isOwner = !!user && s.flight?.user_id === user.id;
      ui.renderStalePackBanner(s.flight, s.routeAnalyses, isOwner, stalePackOnRefresh, stalePackOnReanchor, s.routeAdvisories?.cruise_altitude_ft ?? null, s.snapshot?.route?.cruise_altitude_ft ?? null);
    }
    // renderBriefingSharing already ran via the store subscriber above when
    // flight was set; don't re-invoke (it would waste a clone+replace cycle).
    ui.renderHistoryDropdown(s.packs, s.currentPack?.fetch_timestamp || null, onPackPicked);
    // Wire analytics context + emit briefing.opened once the pack is loaded.
    if (s.flight && s.currentPack) {
      setBriefingContext(s.flight.id, s.currentPack.fetch_timestamp);
      track(EVENTS.BRIEFING_OPENED, { days_out: s.currentPack.days_out });
      // Snapshot the cross-section display config as it is right now — the
      // store is hydrated from localStorage and any preset already resolved,
      // so this captures the persisted steady state even for users who never
      // change a setting. One event per view; navigating to another briefing
      // is a fresh page load and re-emits.
      track(EVENTS.XSECTION_VIEWED, buildXsectionSnapshotProps(s));
    }
    ui.renderAssessment(s.currentPack, s.flight, s.routeAdvisories, s.altAdvisories, s.digestPending, () => store.getState().generateDigest());
    // Web-only donate chip. Fire-and-forget after the briefing has painted: it
    // is the least important thing on this page and must never delay it. The
    // assessment goes in because RED suppression is the client's call — the
    // server does not know the grade. Re-entrant: the store subscriber above
    // calls it again on every assessment change.
    void initDonateNudge(s.currentPack?.assessment);
    ui.togglePackSections(!!s.currentPack);
    renderAdvisories(getEffectiveAdvisories(s), () => store.getState().recalculateAdvisories(), s.displayMode, getAltitudeOverrideConfig(s), handleAltitudeTable, getAltTimeToggleConfig(s), getProfileSelectorConfig(s), handleAdvisoryChip, isFlightOwner(s));
    ui.renderDigestLiveCaveat(s.currentPack, s.snapshot);
    renderObservedSources(s);
    ui.renderRouteAlternates(s.snapshot);
    ui.renderSynopsis(s.flight, s.currentPack, s.digest, s.displayMode, s.digestPending, s.snapshot?.route?.cruise_altitude_ft ?? null);
    ui.renderDwdCharts(s.flight, s.currentPack, user.is_admin || !!s.currentPack?.metoffice_charts_public);
    ui.renderDWDOverview(s.flight, s.currentPack, user.is_admin);
    ui.renderGramet(s.flight, s.currentPack);
    renderPointSections(s);
    renderVisualization(s);
    renderObservedLive(s);
    ui.renderLoading(s.loading);

    // Deep-link (#308): now that routeAnalyses is loaded, honor any
    // ?point/model/view/preset/advisory params from an MCP or shared link.
    applyDeepLink();

    // Mark this briefing seen (clears the cross-surface badge). Only for the
    // owner viewing an actual pack; guarded to fire once per (flight, pack).
    if (s.flight && s.flight.user_id === user.id && s.currentPack) {
      maybeMarkFlightSeen(s.flight.id, s.currentPack.fetch_timestamp);
    }

    // Refresh button visibility is handled by renderBriefingSharing above
    // (role-based). Here we only set the disabled/title state for past flights
    // (admins can still refresh past flights for historical briefings).
    const past = s.flight
      ? isFlightPast(s.flight.target_date, s.flight.target_time_utc, s.flight.flight_duration_hours)
      : false;
    if (refreshBtn && s.flight?.user_id === user.id && past) {
      refreshBtn.disabled = !user.is_admin;
      refreshBtn.title = user.is_admin
        ? t('briefing.historicalRefreshTitle')
        : t('briefing.flightPastTitle');
    }

    // A trip leg refreshes on its own like any other flight: on the day, the
    // next leg wants several refreshes (fresh METAR/TAF) and the rest of the
    // chain none, so forcing the whole trip wasted a digest per leg. The server
    // still refuses (409) while a trip run owns this leg — see `leg_is_claimed`.

    // Render privacy toggle
    ui.renderPrivacyToggle(s.flight, user.id, async (isPrivate) => {
      if (!s.flight) return;
      try {
        const updated = await api.updatePrivacy(s.flight.id, isPrivate);
        store.getState().updateFlightPrivacy(updated.private);
      } catch (err) {
        ui.renderError(t('privacy.failedUpdate', { error: String(err) }));
      }
    });

    // Render auto-refresh toggle
    ui.renderAutoRefreshBar(s.flight, user.id, past, async (autoRefresh, hour) => {
      if (!s.flight) return;
      const wasEnabled = s.flight.auto_refresh;
      try {
        const updated = await api.updateAutoRefresh(s.flight.id, {
          auto_refresh: autoRefresh,
          auto_refresh_hour: hour,
        });
        // Update the flight in store with new auto-refresh fields
        store.getState().updateFlightAutoRefresh(updated.auto_refresh, updated.auto_refresh_hour);
        // Enabling auto-refresh may promote the bell to "always" server-side;
        // mirror the returned override so the notification control reflects it
        // live (the server returns the flight's current value either way).
        store.getState().updateFlightNotifyOverride(updated.notify_override ?? 'default');
        if (autoRefresh !== wasEnabled) {
          track(autoRefresh ? EVENTS.AUTO_REFRESH_ENABLED : EVENTS.AUTO_REFRESH_DISABLED);
        }
      } catch (err) {
        ui.renderError(t('autoRefresh.failedUpdate', { error: String(err) }));
      }
    });

    // Render per-flight notification override (bell)
    ui.renderNotifyOverrideBar(s.flight, user.id, past, accountBriefingUpdates, async (value) => {
      if (!s.flight) return;
      try {
        const updated = await api.updateFlight(s.flight.id, { notify_override: value });
        store.getState().updateFlightNotifyOverride(updated.notify_override);
      } catch (err) {
        ui.renderError(t('notify.override.failedUpdate', { error: String(err) }));
      }
    });

    // Auto-refresh on first visit (no packs yet), otherwise check freshness.
    // Subscribers can't trigger refreshes — the owner_id check already gates this.
    if (s.packs.length === 0 && s.flight?.user_id === user.id && !past) {
      store.getState().refresh();
    } else if (s.packs.length > 0) {
      store.getState().checkFreshness();
      // Pick up scheduler or other-tab refreshes
      if (!s.refreshing) {
        store.getState().checkActiveRefresh();
      }
    }

    // Live observation layer (#637): catch up once, then poll while the
    // flight is in its live window.
    // #769: then the recorded ticks (and the recap once the window is past),
    // after a late flight's progress is known so it does not open on the recap.
    void startLiveLayer().then(loadDebrief);

    document.getElementById('tour-btn')?.addEventListener('click', () => startBriefingTour());
    maybeAutoStartBriefingTour();
    // The tour offer is wired into the store subscription so it only fires
    // once the briefing stream is fully complete (currentPack rendered,
    // refresh finished, digest done) — see the subscribe block above.
  });
}

// Boot
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
