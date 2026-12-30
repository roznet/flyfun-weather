/** Zustand vanilla store for the Briefing report page. */

import { createStore } from 'zustand/vanilla';
import type { DataStatus, ElevationProfile, FlightResponse, ForecastSnapshot, LiveLayer, LiveTickEntry, PackMeta, RecapForecast, RecapResponse, RouteAnalysesManifest, WeatherDigest } from './types';
import type { AltitudeTableResult, RouteAdvisoriesManifest } from '../types/advisories';
import type { RouteFrontsManifest } from '../types/fronts';
import type { CompareAgreement } from '../types/compare';
import type { RouteWindOverlay, TimeOptionsResponse } from '../adapters/api-adapter';
import type { DisplayMode, Tier } from '../types/metrics';
import type { CloudView, VizLayout, VizSettings } from '../visualization/types';
import { getTierDefaults } from '../helpers/metrics-helper';
import { getDefaultEnabled, getPreset } from '../visualization/cross-section/layer-registry';
import type { ResolvedView } from '../visualization/cross-section/advisory-presets';
import { HIGHLIGHT_LAYER_ID } from '../visualization/cross-section/advisory-highlights';
import { DEFAULT_MAP_METRIC_ID } from '../visualization/route-map/metrics';
import { setActiveTheme, type ThemeId, THEMES } from '../visualization/cross-section/theme';
import { RefreshStreamError } from '../adapters/api-adapter';
import * as api from '../adapters/api-adapter';
import { errorToMessage } from '../utils';
import { t } from '../i18n/i18n';
import { addsTrails, applyLiveToSnapshot, highlightChanged, isInLiveWindow, isoToMs, liveDeparture, sameInstant } from '../helpers/live-layer';
import { REPLAY_BASE, startTick, tickFailed, tickLoaded, type ReplayState } from '../helpers/debrief-replay';

/** Sequence of `loadRecapForecast` picks (#769): only the latest applies. */
let recapForecastSeq = 0;

/** The recap the section shows when `/recap` failed (#769). */
function recapLoadFailed(flightId: string): RecapResponse {
  return {
    flight_id: flightId, note: '', status: 'load_failed', cancelled: false, ticks: 0, capped: false,
    message: t('debrief.recapLoadFailed'),
    alerts: [], waypoints: [], segments: [], weather: [], storms: [], packs: [],
  };
}

// --- localStorage persistence helpers ---

function loadDisplayMode(): DisplayMode {
  try {
    const v = localStorage.getItem('wb_displayMode');
    if (v === 'compact') return v;
    if (v === 'full' || v === 'annotated') return 'full';
  } catch { /* ignore */ }
  return 'compact';
}

function loadSelectedModel(): string {
  try {
    const v = localStorage.getItem('wb_selectedModel');
    if (v) return v;
  } catch { /* ignore */ }
  return 'gfs';
}

function loadTierVisibility(): Record<Tier, boolean> {
  try {
    const v = localStorage.getItem('wb_tierVisibility');
    if (v) return { ...getTierDefaults(), ...JSON.parse(v) };
  } catch { /* ignore */ }
  return getTierDefaults();
}

/** Bring a persisted settings blob up to the current shape.
 *
 *  `activePreset` used to hold both kinds of preset — the tool emulations
 *  (GRAMET / Windy / ForeFlight) and the advisory lenses — because there was
 *  one dropdown for both. Splitting them into Focus and Emulate (#591) means a
 *  stored emulation has to move to its own field, or every existing user opens
 *  the page to a Lens reading "Custom" and an Emulate reading "FlyFun" while
 *  the chart is still drawn GRAMET-style.
 *
 *  Runs on every load, so each step must be idempotent or gated on
 *  `settingsVersion`. Exported for test: it is invisible when it fails.
 */
/** Bump when a migration below must run exactly once per saved state.
 *  1 = #597 theme ownership. 2 = #998 lightning becomes its own toggle. */
export const VIZ_SETTINGS_VERSION = 2;

export function migrateVizSettings(settings: VizSettings): VizSettings {
  let out = settings;
  if (out.activePreset && getPreset(out.activePreset)) {
    out = { ...out, activeEmulation: out.activePreset, activePreset: null };
  }
  // Before #597 an emulation wrote its theme into `vizTheme`, so a saved
  // "GRAMET emulation + GRAMET theme" is almost certainly that write, not a
  // choice. Clear it so going back to FlyFun lands on the default theme.
  //
  // ONCE only: this function runs on every load, and after #597 the same
  // shape is a real choice (pick Light, then Windy — whose theme is light).
  // Re-running it would silently undo that pick on each reload.
  if ((out.settingsVersion ?? 0) < 1) {
    const emulation = out.activeEmulation ? getPreset(out.activeEmulation) : undefined;
    if (emulation && out.vizTheme === emulation.themeId) {
      out = { ...out, vizTheme: undefined };
    }
  }
  // #998: lightning was one of the "one at a time" imagery choices; it is now
  // a toggle drawn with the radar. A saved lightning pick becomes no imagery
  // with lightning on, which is what the pilot was looking at.
  if ((out.settingsVersion ?? 0) < 2 && (out as { observedOverlay?: string }).observedOverlay === 'eumetsat_li') {
    out = { ...out, observedOverlay: '', observedLightning: true };
  }
  // The Width metric is gone (#998): line width follows the colour metric.
  if ('mapWidthMetric' in out) {
    const { mapWidthMetric: _drop, ...rest } = out as VizSettings & { mapWidthMetric?: string };
    out = rest as VizSettings;
  }
  if (out.settingsVersion !== VIZ_SETTINGS_VERSION) {
    out = { ...out, settingsVersion: VIZ_SETTINGS_VERSION };
  }
  return out;
}

/** The theme the cross-section draws with: the active emulation's, else the
 *  user's own (#597).
 *
 *  `vizTheme` is the USER's choice and an emulation never writes it. Before
 *  #597 GRAMET overwrote it, so going back to FlyFun had nothing to restore and
 *  left GRAMET's look on our methods. Deriving the theme instead means FlyFun
 *  restores it for free — nothing extra to store. */
export function effectiveThemeId(settings: VizSettings): ThemeId {
  const emulation = settings.activeEmulation ? getPreset(settings.activeEmulation) : undefined;
  if (emulation && emulation.themeId in THEMES) return emulation.themeId as ThemeId;
  if (settings.vizTheme && settings.vizTheme in THEMES) return settings.vizTheme as ThemeId;
  return 'standard';
}

function loadVizSettings(): VizSettings {
  const defaults: VizSettings = {
    layout: 'cross-section',
    enabledLayers: getDefaultEnabled(),
    // The served catalog's default (#998), one place for every client.
    mapColorMetric: DEFAULT_MAP_METRIC_ID,
    // Radar reflectivity by default: highest cadence, and the one that answers
    // "is that cell on my route". Falls back at render time to whatever was
    // actually collected.
    observedOverlay: 'opera_dbzh',
    observedOverlayOpacity: 0.75,
    // On by default: radar over the satellite picture is the view pilots know
    // from Windy, and the radar alone hides where the cloud is.
    observedSatellite: true,
    // Off by default: the cell overlay is experimental (#656).
    observedCells: false,
    // On by default, drawn with the radar (#998), as on the apps.
    observedLightning: true,
    mapAltitudeFt: null,
    routeGraphVisible: true,
    routeGraphLeftMetric: 'headwind',
    // null = widest sampled corridor (#574).
    observedRadiusNm: null,
    routeGraphRightMetric: 'temperature',
    compareLayer: 'icing-bands',
    compareModels: {},
    cloudStyle: 'square',
    mapFrontsVisible: false,
    mapForecastOverlayVisible: true,
    mapForecastMetric: 'flight_category',
    activePreset: null,
    activeEmulation: null,
    activeHighlightAdvisoryId: null,
    // A fresh state has nothing to migrate.
    settingsVersion: VIZ_SETTINGS_VERSION,
  };
  try {
    const v = localStorage.getItem('wb_vizSettings');
    if (v) {
      const saved = JSON.parse(v);
      const migrated = migrateVizSettings({
        ...defaults,
        ...saved,
        enabledLayers: { ...defaults.enabledLayers, ...saved.enabledLayers },
        compareModels: { ...defaults.compareModels, ...saved.compareModels },
        // The saved version, not the default's: a state saved before versions
        // existed must read as 0, or its one-shot migrations would be skipped.
        settingsVersion: saved.settingsVersion ?? 0,
      });
      // Persist straight away so the version sticks even if nothing else saves.
      if (migrated.settingsVersion !== saved.settingsVersion) saveVizSettings(migrated);
      return migrated;
    }
  } catch { /* ignore */ }
  return defaults;
}

/** When the last transient compare-agreement failure happened (retry guard). */
let compareAgreementErrorAt = 0;

function saveVizSettings(settings: VizSettings): void {
  try { localStorage.setItem('wb_vizSettings', JSON.stringify(settings)); } catch { /* ignore */ }
}

export interface BriefingState {
  // Data
  flight: FlightResponse | null;
  packs: PackMeta[];
  currentPack: PackMeta | null;
  snapshot: ForecastSnapshot | null;
  digest: WeatherDigest | null;
  routeAnalyses: RouteAnalysesManifest | null;
  /** Server-computed model agreement for the compare view (#1043), for the
   *  model set in `compareAgreementKey`. Fetched on demand in compare layout. */
  compareAgreement: CompareAgreement | null;
  /** `<pack timestamp>|<models>` the agreement above (or the fetch in flight) is for. */
  compareAgreementKey: string | null;
  /** Fetch state of the agreement above, so the view can say why it is empty. */
  compareAgreementStatus: 'idle' | 'loading' | 'ready' | 'unavailable' | 'error';
  routeAdvisories: RouteAdvisoriesManifest | null;
  /** Hewson front-detection artifact (#196). null unless the
   *  "Auto Front Detection" pref was on at generation time. Feeds the route-map
   *  + cross-section front overlays. */
  routeFronts: RouteFrontsManifest | null;
  altAdvisories: RouteAdvisoriesManifest | null;
  /** Per-route-point wind components at the advisoryAltitudeOverride.
   * null when no override is active (manifest values are correct). */
  windOverlay: RouteWindOverlay | null;
  showingAlt: boolean;
  elevationProfile: ElevationProfile | null;
  freshness: DataStatus | null;
  freshnessLoading: boolean;

  // UI state
  selectedModel: string;
  selectedPointIndex: number | null;
  displayMode: DisplayMode;
  tierVisibility: Record<Tier, boolean>;
  vizSettings: VizSettings;
  /** The focused card under which the pilot picked a cloud view themselves
   *  (#1173), so their pick wins over the card's graded view until the
   *  highlight is cleared or another card is focused. In memory only: a
   *  reload with a persisted highlight follows the card again. */
  cloudViewManualFor: string | null;
  loading: boolean;
  refreshing: boolean;
  refreshStatus: 'queued' | 'refreshing' | null;
  refreshStage: string | null;
  refreshDetail: string | null;
  refreshProgress: number;
  refreshElapsed: number | null;
  avgRefreshSeconds: number | null;
  /** True between the SSE `briefing_ready` and `complete` events: the visible
   * briefing is rendered but the LLM digest is still being generated. The UI
   * uses this to show a "Generating summary…" placeholder in the digest panel
   * instead of the default "Summary not available" copy. */
  digestPending: boolean;
  advisoryAltitudeOverride: number | null;
  altitudeTable: AltitudeTableResult | null;
  altitudeTableLoading: boolean;
  emailing: boolean;
  error: string | null;
  /** Timing-scenario scan (Flexibility): status + result from the background
   * job, polled after pack load until the status is terminal. null when the
   * flight has Flexibility "none" (section hidden). */
  timeOptions: TimeOptionsResponse | null;
  /** Last live layer (#637) applied on top of the current pack's snapshot.
   *  null until `loadLive` applies one (the latest pack's snapshot already
   *  carries the server-side overlay at load time). */
  live: LiveLayer | null;
  /** #881: the last live read (`/live` or the latest-pack poll) failed, or
   *  the browser went offline. The Observed section says it is showing the
   *  data from `live.live_updated_at`; cleared by the next successful read. */
  liveOffline: boolean;
  /** Debrief replay (#769): the recorded ticks of the live window (oldest
   *  first; null until loaded), the recap (after the window), the forecast
   *  row the pilot picked from the pack list (null = the recap's default),
   *  and what the Observed section is showing. Flight-level: a pack switch
   *  keeps them. */
  ticks: LiveTickEntry[] | null;
  recap: RecapResponse | null;
  recapForecast: RecapForecast | null;
  replay: ReplayState;

  // Actions
  loadFlight: (id: string) => Promise<void>;
  loadPacks: () => Promise<void>;
  selectPack: (timestamp: string) => Promise<void>;
  selectLatest: () => Promise<void>;
  /** One-shot on-open auto-generate: if the flight has no pack yet and is within
   *  the forecast horizon (not pending coverage), start its first briefing —
   *  unless one is already running. Called once from loadFlight. */
  maybeAutoRefreshOnOpen: () => Promise<void>;
  refresh: (asOfDate?: string) => Promise<void>;
  forceRefresh: () => Promise<void>;
  checkActiveRefresh: () => Promise<void>;
  checkFreshness: () => Promise<void>;
  setSelectedModel: (model: string) => void;
  setSelectedPoint: (index: number) => void;
  setDisplayMode: (mode: DisplayMode) => void;
  toggleTier: (tier: Tier) => void;
  toggleVizLayer: (layerId: string) => void;
  setLayersBatch: (overrides: Record<string, boolean>) => void;
  /** A user edit of several layers at once (`None`, a compact family chip off).
   *  Same lens semantics as {@link toggleVizLayer}, one store update (#597). */
  setVizLayers: (overrides: Record<string, boolean>) => void;
  setCloudStyle: (style: 'natural' | 'soft' | 'square') => void;
  /** NWP cloud view (#1131): route / corridor max / graded. A display
   *  choice, so it leaves the focus lens alone. */
  setCloudView: (view: CloudView) => void;
  setAdvisoryAltitudeOverride: (alt: number | null) => void;
  recalculateAdvisories: () => Promise<void>;
  /** Lever move (#259): set the override and index the cached altitude table
   *  for instant advisory statuses; the route-graph wind overlay still needs
   *  the server, so it's fetched debounced + stale-guarded (no out-of-order). */
  probeAltitude: (alt: number) => void;
  /** Re-anchor advisories to a new planned altitude via the cheap recalc path
   *  (used by the altitude-only stale-pack banner). Never saves the altitude. */
  reanchorAdvisories: (alt: number) => Promise<void>;
  changeFlightProfile: (profileId: number) => Promise<void>;
  fetchAltitudeTable: () => Promise<void>;
  refreshObservations: () => Promise<void>;
  /** Fetch the live layer (#637) and fold it into the snapshot when it is for
   *  the pack being viewed and newer than what is applied. Out-of-order and
   *  stale responses are dropped. */
  loadLive: () => Promise<void>;
  /** Poll step (#637): re-read the latest pack meta. A new pack → select it;
   *  same pack with a different live_updated_at or highlight_updated_at
   *  (#815) → `loadLive()`. No-op unless
   *  the user is viewing the latest pack. */
  syncLatest: () => Promise<void>;
  /** #881: the browser's own offline / online event. */
  setLiveOffline: (offline: boolean) => void;
  /** Re-read the recorded ticks (`segments` for the distance × time grid). */
  loadTicks: (segments?: boolean) => Promise<void>;
  /** Load the recap with the server's default forecast pack. */
  loadRecap: () => Promise<void>;
  /** Re-fetch the recap for another pack's forecast row; only the forecast
   *  lane changes (`recapForecast`). */
  loadRecapForecast: (packTimestamp: string) => Promise<void>;
  /** Show the Observed section as it stood at a recorded tick. */
  viewTick: (tick: string) => Promise<void>;
  /** Back to live (in the window) or the recap (after it). */
  backToBase: () => void;
  /** Generate the AI summary on demand for a pack whose profile had AI off. */
  generateDigest: () => Promise<void>;
  sendEmail: () => Promise<void>;
  loadAltAdvisories: () => Promise<void>;
  /** Fetch the compare-view agreement for `models` unless it is already
   *  loaded (or loading) for this pack and model set. */
  loadCompareAgreement: (models: string[]) => Promise<void>;
  computeAltAdvisories: () => Promise<void>;
  toggleAltView: () => void;
  /** Poll the timing-scenario scan for the current pack (backoff, stops on
   * terminal status or pack change). Safe to call unconditionally. */
  loadTimeOptions: () => Promise<void>;
  /** Queue the multi-model check of one provisional candidate (slice 3);
   * the result arrives via the loadTimeOptions poll. */
  confirmTimeOption: (departureTime: string) => Promise<void>;
  /** "Set as alternate time": pin a discovered scenario as the flight's
   * alternate — full advisory detail then flows through the existing
   * planned↔alt view once the re-queued scan persists the alt artifacts. */
  setScenarioAsAlternate: (departureTime: string) => Promise<void>;
  updateFlightAutoRefresh: (autoRefresh: boolean, hour: number | null) => void;
  updateFlightPrivacy: (isPrivate: boolean) => void;
  updateFlightNotifyOverride: (value: 'default' | 'notify' | 'mute') => void;
  subscribe: () => Promise<void>;
  unsubscribe: () => Promise<void>;
  setLayout: (layout: VizLayout) => void;
  setMapColorMetric: (metricId: string) => void;
  /** Which observed layer the map draws (#574), or '' for none. */
  setObservedOverlay: (source: string) => void;
  setObservedOverlayOpacity: (opacity: number) => void;
  setObservedSatellite: (show: boolean) => void;
  setObservedCells: (show: boolean) => void;
  setObservedLightning: (show: boolean) => void;
  setMapAltitude: (altitudeFt: number | null) => void;
  setMapFrontsVisible: (visible: boolean) => void;
  setMapForecastOverlayVisible: (visible: boolean) => void;
  setMapForecastMetric: (metricId: string) => void;
  setRouteGraphVisible: (visible: boolean) => void;
  setRouteGraphMetric: (axis: 'left' | 'right', metricId: string) => void;
  /** Pick the corridor width the observed layers resolve at (#574). All
   *  sampled radii are already in the payload, so this re-extracts from
   *  memory — it never re-fetches. */
  setObservedRadius: (radiusNm: number | null) => void;
  setCompareLayer: (layerId: string) => void;
  setCompareModel: (model: string, enabled: boolean) => void;
  initCompareModels: (models: string[]) => void;
  /** Set the user's own theme. A hand-picked theme drops any active emulation,
   *  so the caller passes FlyFun's resolved methods exactly as for
   *  `setVizPreset(null, …)` (#597). */
  setVizTheme: (themeId: string, ownMethodOverrides?: Record<string, boolean>) => void;
  /** Apply a tool emulation (GRAMET / Windy / ForeFlight), or `null` for
   *  FlyFun — our own conventions, which the caller resolves into
   *  `ownMethodOverrides` because the graded methods come from the advisories
   *  manifest rather than from the store (#591). */
  setVizPreset: (presetId: string | null, ownMethodOverrides?: Record<string, boolean>) => void;
  /** Apply a pre-resolved advisory preset view (issue #219). The caller
   *  resolves the preset → concrete layer IDs where preferredMethods is in
   *  scope, and hands this a {@link ResolvedView}. Does not touch the theme. */
  /** `persist: false` shows the lens without saving it (#1139: a stored
   *  Observed focus on a flight with no observed data shows Overview there,
   *  and stays Observed for the next flight). */
  applyAdvisoryPreset: (presetId: string, view: ResolvedView, opts?: { persist?: boolean }) => void;
  /** Drop the active-preset label to "Custom" after a user-initiated Skew-T
   *  edit (overlay toggle / side-panel change). No-op when already Custom. */
  markVizCustom: () => void;
  /** Set (or clear with null) the advisory whose cross-section highlight is
   *  tracked (#373). Setting a non-null id force-enables the Highlight layer
   *  toggle (fresh intent). Model/point changes do NOT clear it. */
  setHighlightAdvisory: (advisoryId: string | null) => void;
}

/** Build the SSE event handler shared by `refresh` and `forceRefresh`.
 *
 * Three event types:
 * - `progress`: update stage label / detail / fraction.
 * - `briefing_ready`: provisional pack with `has_digest=false` is in the DB and
 *   the visible artifacts are on disk. Reload the pack list and select the new
 *   pack so the UI renders the briefing immediately, while the digest stage
 *   continues in the background. `digestPending=true` tells the synopsis
 *   renderer to show "Generating summary…" instead of "not available".
 * - `complete`: capture elapsed time. The post-stream code paths reload+reselect
 *   to pick up the final assessment + digest. Backward-compatible: if the
 *   server doesn't emit `briefing_ready` (older deploy), the store sees only
 *   `progress` + `complete` and behaves exactly as before.
 */
function makeRefreshEventHandler(
  set: (partial: Partial<BriefingState>) => void,
  get: () => BriefingState,
  tracker: { elapsed: number | null },
): (event: import('../adapters/api-adapter').RefreshStreamEvent) => void {
  return (event) => {
    if (event.type === 'progress') {
      set({
        refreshStatus: 'refreshing',
        refreshStage: event.label || event.stage || null,
        refreshDetail: event.detail || null,
        refreshProgress: event.progress || 0,
      });
    } else if (event.type === 'briefing_ready' && event.pack) {
      const ts = event.pack.fetch_timestamp;
      set({ digestPending: true });
      // Render the visible briefing while the digest stage continues.
      // selectPack fetches the pack + snapshot + advisories directly via its
      // timestamp, so we don't need a fresh /packs list here — the
      // post-stream code path runs `loadPacks()` once `complete` arrives,
      // which is when the dropdown actually needs the new entry.
      get().selectPack(ts).catch(() => {
        /* non-critical — final reload after `complete` will recover */
      });
    } else if (event.type === 'complete' && event.elapsed_seconds) {
      tracker.elapsed = event.elapsed_seconds;
    }
  };
}

/**
 * True when a refresh error is a dropped/truncated SSE stream rather than a real
 * failure. The fetch-based refresh stream is held open for the whole ~2min
 * pipeline; Safari and reverse proxies reap idle POST streams, which throws a
 * generic `TypeError` ("Load failed" / "Failed to fetch"), or the stream ends
 * cleanly without a `complete` event. In both cases the refresh keeps running
 * server-side, so we recover by polling instead of showing the error.
 */
function isStreamDrop(err: unknown): boolean {
  if (err instanceof RefreshStreamError) return false;
  if (err instanceof TypeError) return true;
  return err instanceof Error && err.message === 'Refresh stream ended without completion';
}

// Altitude-lever wind-overlay debounce + stale-response guard (#259). Module
// scope (not store state) — purely transient request bookkeeping.
let _windOverlayTimer: number | null = null;
let _windOverlaySeq = 0;
// Timing-scenario poll backoff (3s → ×1.5 → cap 15s); reset on pack change.
let timeOptionsPollDelay = 3_000;
// Consecutive transient poll failures; only give up after a few (404 is the
// sole immediate-terminal answer). Reset on any successful poll / pack change.
let timeOptionsErrorStreak = 0;

export const briefingStore = createStore<BriefingState>((set, get) => ({
  flight: null,
  packs: [],
  currentPack: null,
  snapshot: null,
  digest: null,
  routeAnalyses: null,
  compareAgreement: null,
  compareAgreementKey: null,
  compareAgreementStatus: 'idle',
  routeAdvisories: null,
  routeFronts: null,
  altAdvisories: null,
  timeOptions: null,
  windOverlay: null,
  showingAlt: false,
  elevationProfile: null,
  freshness: null,
  freshnessLoading: false,
  selectedModel: loadSelectedModel(),
  selectedPointIndex: null,
  displayMode: loadDisplayMode(),
  tierVisibility: loadTierVisibility(),
  vizSettings: loadVizSettings(),
  cloudViewManualFor: null,
  loading: false,
  refreshing: false,
  refreshStatus: null,
  refreshStage: null,
  refreshDetail: null,
  refreshProgress: 0,
  refreshElapsed: null,
  avgRefreshSeconds: null,
  digestPending: false,
  advisoryAltitudeOverride: null,
  altitudeTable: null,
  altitudeTableLoading: false,
  emailing: false,
  error: null,
  live: null,
  liveOffline: false,
  ticks: null,
  recap: null,
  recapForecast: null,
  replay: REPLAY_BASE,

  loadFlight: async (id: string) => {
    set({ loading: true, error: null });
    try {
      const flight = await api.fetchFlight(id);
      set({ flight, loading: false, liveOffline: false });
      await get().loadPacks();
      await get().selectLatest();
      await get().maybeAutoRefreshOnOpen();
    } catch (err) {
      set({ loading: false, error: `Failed to load flight: ${err}` });
    }
  },

  loadPacks: async () => {
    const flight = get().flight;
    if (!flight) return;
    try {
      const packs = await api.fetchPacks(flight.id);
      set({ packs });
    } catch (err) {
      set({ error: `Failed to load packs: ${err}` });
    }
  },

  selectPack: async (timestamp: string) => {
    const flight = get().flight;
    if (!flight) return;
    // Cancel any in-flight altitude-probe wind-overlay request and bump the
    // sequence so a slow response from the previous pack can't apply to this
    // one (the per-probe guard alone misses the release-at-default case where
    // override is null on both packs). #259 review follow-up.
    _windOverlaySeq++;
    if (_windOverlayTimer !== null) {
      clearTimeout(_windOverlayTimer);
      _windOverlayTimer = null;
    }
    set({ loading: true, error: null });
    try {
      const pack = await api.fetchPack(flight.id, timestamp);
      let snapshot: ForecastSnapshot | null = null;
      let digest: WeatherDigest | null = null;
      let routeAnalyses: RouteAnalysesManifest | null = null;
      let elevationProfile: ElevationProfile | null = null;
      try {
        snapshot = await api.fetchSnapshot(flight.id, timestamp);
      } catch {
        // Snapshot may not be available
      }
      if (pack.has_digest) {
        try {
          const url = api.digestJsonUrl(flight.id, timestamp);
          const resp = await fetch(url);
          if (resp.ok) digest = await resp.json();
        } catch {
          // Digest fetch is non-critical
        }
      }
      // Fetch route analyses, advisories, elevation, and fronts in parallel.
      // route-fronts can be absent (pref off): fetch it non-blocking and treat any rejection as "no fronts".
      let routeAdvisories: RouteAdvisoriesManifest | null = null;
      let routeFronts: RouteFrontsManifest | null = null;
      // Precomputed altitude table (#259) — cheap, best-effort. Absent on old
      // packs; the lever then falls back to the on-demand sweep endpoint.
      let altitudeTable: AltitudeTableResult | null = null;
      const [raResult, epResult, advResult, frResult, atResult] = await Promise.allSettled([
        api.fetchRouteAnalyses(flight.id, timestamp),
        api.fetchElevationProfile(flight.id, timestamp),
        pack.has_advisories ? api.fetchRouteAdvisories(flight.id, timestamp) : Promise.reject('no advisories'),
        api.fetchRouteFronts(flight.id, timestamp),
        pack.has_advisories ? api.fetchAltitudeTableCached(flight.id, timestamp) : Promise.reject('no advisories'),
      ]);
      if (raResult.status === 'fulfilled') routeAnalyses = raResult.value;
      if (epResult.status === 'fulfilled') elevationProfile = epResult.value;
      if (advResult.status === 'fulfilled') routeAdvisories = advResult.value;
      if (frResult.status === 'fulfilled') routeFronts = frResult.value;
      if (atResult.status === 'fulfilled') altitudeTable = atResult.value;

      // Reconcile selectedModel against this pack's available models.
      // Why: packs fetched with a non-default model set (e.g. ECMWF only) would
      // otherwise leave selectedModel on its stale default ('gfs'), producing empty
      // cross-section layers and 404s on the on-demand Skew-T endpoint.
      const available = routeAnalyses?.models ?? [];
      let selectedModel = get().selectedModel;
      if (available.length > 0 && !available.includes(selectedModel)) {
        selectedModel = available.includes('gfs') ? 'gfs'
                      : available.includes('ecmwf') ? 'ecmwf'
                      : available[0];
      }
      const progress = get().live?.progress;
      set({ currentPack: pack, snapshot, digest, routeAnalyses, compareAgreement: null, compareAgreementKey: null, compareAgreementStatus: 'idle', routeAdvisories, routeFronts, elevationProfile, altitudeTable, selectedModel, advisoryAltitudeOverride: null, altAdvisories: null, windOverlay: null, showingAlt: false, selectedPointIndex: null, timeOptions: null, live: null, liveOffline: false, loading: false });
      // #898: the glance, highlight, storms and ribbon ride only on /live.
      // A full refresh inside the window now writes the new pack's layer
      // before it completes, so the snapshot overlay already carries that
      // stamp and syncLatest would never see it move: read /live once here.
      const latest = get().packs[0];
      const viewingLatest = !latest || sameInstant(latest.fetch_timestamp, pack.fetch_timestamp);
      if (viewingLatest && (pack.days_out === 0
          || isInLiveWindow(liveDeparture(flight), flight.flight_duration_hours, Date.now(), progress))) {
        void get().loadLive();
      }
      // Auto-load alt advisories if available
      if (pack.has_alt_advisories) {
        get().loadAltAdvisories();
      }
      // Timing scenarios (Flexibility): kick off the status poll. The
      // endpoint lazy-schedules the scan if Flexibility was enabled after
      // this pack was generated.
      timeOptionsPollDelay = 3_000;
      timeOptionsErrorStreak = 0;
      if (get().flight?.flexibility && get().flight!.flexibility !== 'none') {
        void get().loadTimeOptions();
      }
    } catch (err) {
      set({ loading: false, error: `Failed to load pack: ${err}` });
    }
  },

  selectLatest: async () => {
    const { packs } = get();
    if (packs.length > 0) {
      await get().selectPack(packs[0].fetch_timestamp);
    }
  },

  maybeAutoRefreshOnOpen: async () => {
    const { flight, packs } = get();
    if (!flight) return;
    // Already has a briefing — selectLatest handled it.
    if (packs.length > 0) return;
    // Beyond the forecast horizon: no model reaches the date yet, so there is
    // nothing to generate. The pending-coverage card renders instead; the
    // flight briefs automatically once it crosses into range.
    if (flight.coverage) return;
    // In range with no pack: generate the first briefing on open — but only if
    // one isn't already running (e.g. triggered from the flights list). The
    // server also dedupes concurrent triggers, so this is belt-and-braces.
    // Fire-and-forget: the refresh streams for ~2 min, so it must NOT block
    // loadFlight (which the page awaits before its first render). The store
    // subscription renders the progress spinner and the resulting pack.
    const status = await api.fetchRefreshStatus(flight.id).catch(() => null);
    if (status?.active) {
      void get().checkActiveRefresh();
      return;
    }
    void get().refresh();
  },

  refresh: async (asOfDate?: string) => {
    const flight = get().flight;
    if (!flight) return;
    set({ refreshing: true, refreshStatus: 'refreshing', refreshStage: null, refreshDetail: null, refreshProgress: 0, refreshElapsed: null, digestPending: false, error: null });
    // Fetch average refresh time for the progress hint (best-effort, non-blocking)
    api.fetchRefreshStats().then(stats => {
      if (stats.avg_elapsed_seconds) set({ avgRefreshSeconds: stats.avg_elapsed_seconds });
    }).catch(() => { /* ignore */ });
    try {
      const tracker: { elapsed: number | null } = { elapsed: null };
      const handleEvent = makeRefreshEventHandler(set, get, tracker);
      const newPack = await api.refreshBriefingStream(
        flight.id, handleEvent, false, asOfDate,
      );
      // Null = gated no-op with no pack (pending coverage — no model reaches
      // the date yet). Nothing new to render; clear the spinner and keep the
      // current pending view (the coverage banner is already shown).
      if (!newPack) {
        set({ refreshing: false, refreshStatus: null, refreshStage: null, refreshDetail: null, refreshProgress: 0, refreshElapsed: null, digestPending: false });
        return;
      }
      // If the server returned a data_status (fresh skip), update freshness
      if (newPack.data_status) {
        set({ freshness: newPack.data_status });
      }
      await get().loadPacks();
      await get().selectPack(newPack.fetch_timestamp);
      set({ refreshing: false, refreshStatus: null, refreshStage: null, refreshDetail: null, refreshProgress: 0, refreshElapsed: tracker.elapsed, digestPending: false });
      // Re-check freshness after a real refresh
      if (!newPack.data_status) {
        get().checkFreshness();
      }
      // Clear elapsed message after 15 seconds
      if (tracker.elapsed) setTimeout(() => set({ refreshElapsed: null }), 15_000);
    } catch (err) {
      // If another refresh is already in progress, poll for its completion
      if (err instanceof RefreshStreamError && /already in progress/i.test(err.message)) {
        get().checkActiveRefresh();
        return;
      }
      // A dropped/truncated stream isn't a real failure — the refresh keeps
      // running server-side, so poll for it instead of surfacing "Load failed".
      if (isStreamDrop(err)) {
        get().checkActiveRefresh();
        return;
      }
      const msg = errorToMessage(err);
      set({ refreshing: false, refreshStatus: null, refreshStage: null, refreshDetail: null, refreshProgress: 0, refreshElapsed: null, digestPending: false, error: msg });
    }
  },

  forceRefresh: async () => {
    const flight = get().flight;
    if (!flight) return;
    set({ refreshing: true, refreshStatus: 'refreshing', refreshStage: null, refreshDetail: null, refreshProgress: 0, refreshElapsed: null, digestPending: false, error: null });
    try {
      const tracker: { elapsed: number | null } = { elapsed: null };
      const handleEvent = makeRefreshEventHandler(set, get, tracker);
      const newPack = await api.refreshBriefingStream(flight.id, handleEvent, true);
      // Null = gated no-op with no pack (pending coverage) even under force —
      // no model reaches the date. Clear the spinner; nothing to select.
      if (!newPack) {
        set({ refreshing: false, refreshStatus: null, refreshStage: null, refreshDetail: null, refreshProgress: 0, refreshElapsed: null, digestPending: false });
        return;
      }
      await get().loadPacks();
      await get().selectPack(newPack.fetch_timestamp);
      set({ refreshing: false, refreshStatus: null, refreshStage: null, refreshDetail: null, refreshProgress: 0, refreshElapsed: tracker.elapsed, digestPending: false });
      get().checkFreshness();
      if (tracker.elapsed) setTimeout(() => set({ refreshElapsed: null }), 15_000);
    } catch (err) {
      if (err instanceof RefreshStreamError && /already in progress/i.test(err.message)) {
        get().checkActiveRefresh();
        return;
      }
      if (isStreamDrop(err)) {
        get().checkActiveRefresh();
        return;
      }
      const msg = errorToMessage(err);
      set({ refreshing: false, refreshStatus: null, refreshStage: null, refreshDetail: null, refreshProgress: 0, refreshElapsed: null, digestPending: false, error: msg });
    }
  },

  checkActiveRefresh: async () => {
    const flight = get().flight;
    if (!flight) return;
    try {
      const status = await api.fetchRefreshStatus(flight.id);
      if (!status.active) {
        // Nothing running. If we still believed a refresh was in flight (e.g.
        // the SSE stream dropped near the end), it finished while we were
        // disconnected — reconcile to the latest pack and clear the spinner.
        if (get().refreshing) {
          set({ refreshing: false, refreshStatus: null, refreshStage: null, refreshDetail: null, refreshProgress: 0, digestPending: false });
          await get().loadPacks();
          await get().selectLatest();
          get().checkFreshness();
        }
        return;
      }

      // A refresh is active — show its progress and poll until done
      set({
        refreshing: true,
        refreshStatus: (status.status as 'queued' | 'refreshing') ?? 'refreshing',
        refreshStage: status.label ?? status.stage ?? null,
        refreshDetail: status.detail ?? null,
        refreshProgress: 0,
        error: null,
      });

      const MAX_POLL_ATTEMPTS = 100; // ~5 minutes at 3s intervals
      const poll = async (attempt = 0): Promise<void> => {
        if (attempt >= MAX_POLL_ATTEMPTS) {
          set({ refreshing: false, refreshStatus: null, refreshStage: null, refreshDetail: null, refreshProgress: 0, digestPending: false, error: 'Refresh timed out' });
          return;
        }
        await new Promise(r => setTimeout(r, 3000));
        const s = await api.fetchRefreshStatus(flight.id);
        if (!s.active) {
          // Done — reload packs and select latest
          set({ refreshing: false, refreshStatus: null, refreshStage: null, refreshDetail: null, refreshProgress: 0, digestPending: false });
          await get().loadPacks();
          await get().selectLatest();
          get().checkFreshness();
          return;
        }
        set({
          refreshStatus: (s.status as 'queued' | 'refreshing') ?? 'refreshing',
          refreshStage: s.label ?? s.stage ?? null,
          refreshDetail: s.detail ?? null,
        });
        return poll(attempt + 1);
      };
      await poll();
    } catch {
      // Non-critical — silently ignore
    }
  },

  checkFreshness: async () => {
    const flight = get().flight;
    if (!flight) return;
    set({ freshnessLoading: true });
    try {
      const status = await api.fetchFreshness(flight.id);
      set({ freshness: status, freshnessLoading: false });
    } catch {
      set({ freshnessLoading: false });
    }
  },

  setSelectedModel: (model: string) => {
    set({ selectedModel: model });
    try { localStorage.setItem('wb_selectedModel', model); } catch { /* ignore */ }
  },

  setSelectedPoint: (index: number) => {
    set({ selectedPointIndex: index });
  },

  setDisplayMode: (mode: DisplayMode) => {
    set({ displayMode: mode });
    try { localStorage.setItem('wb_displayMode', mode); } catch { /* ignore */ }
  },

  toggleTier: (tier: Tier) => {
    const current = get().tierVisibility;
    const updated = { ...current, [tier]: !current[tier] };
    set({ tierVisibility: updated });
    try { localStorage.setItem('wb_tierVisibility', JSON.stringify(updated)); } catch { /* ignore */ }
  },

  toggleVizLayer: (layerId: string) => {
    // User-initiated toggle → the view no longer matches any preset, so the
    // dropdown reflects "Custom". (Programmatic batch updates use
    // setLayersBatch, which deliberately preserves activePreset.)
    const current = get().vizSettings;
    const enabled = { ...current.enabledLayers, [layerId]: !(current.enabledLayers[layerId] !== false) };
    // Exemption (#373): toggling the Highlight layer checkbox is a visibility
    // control for the highlight, not a lens edit — it must NOT mark the view
    // Custom or clear the active highlight advisory. Any OTHER layer toggle is a
    // manual lens edit, so it drops both the preset label and the highlight.
    const updated = layerId === HIGHLIGHT_LAYER_ID
      ? { ...current, enabledLayers: enabled }
      // Only the lens goes dirty. The emulation is a look and a method set;
      // switching one band off does not stop the chart being GRAMET-shaped,
      // and clearing it here would silently drop the methods the lens
      // resolves against.
      : { ...current, enabledLayers: enabled, activePreset: null, activeHighlightAdvisoryId: null };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setLayersBatch: (overrides: Record<string, boolean>) => {
    // Programmatic batch (e.g. compact-mode enforcement). Intentionally leaves
    // activePreset untouched — this is not a user toggle.
    const current = get().vizSettings;
    const enabled = { ...current.enabledLayers, ...overrides };
    const updated = { ...current, enabledLayers: enabled };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setVizLayers: (overrides: Record<string, boolean>) => {
    // The batch twin of toggleVizLayer, NOT of setLayersBatch: a `None` click
    // is a user edit and must dirty the lens, which setLayersBatch deliberately
    // does not. One update instead of one per layer, so one re-render (#597).
    const ids = Object.keys(overrides);
    if (ids.length === 0) return;
    const current = get().vizSettings;
    const enabled = { ...current.enabledLayers, ...overrides };
    // Same Highlight exemption as toggleVizLayer, and only when it is the sole
    // layer touched: mixed with anything else it is a lens edit.
    const onlyHighlight = ids.every((id) => id === HIGHLIGHT_LAYER_ID);
    const updated = onlyHighlight
      ? { ...current, enabledLayers: enabled }
      : { ...current, enabledLayers: enabled, activePreset: null, activeHighlightAdvisoryId: null };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  markVizCustom: () => {
    // A user-initiated Skew-T edit (overlay toggle / side-panel change) means the
    // view no longer matches the applied preset → dropdown reflects "Custom".
    // The Skew-T renderer owns its own overlay/var localStorage, so we only need
    // to drop the preset label here (no enabledLayers change). A manual lens edit
    // also drops the advisory highlight (#373).
    const current = get().vizSettings;
    if (current.activePreset == null && current.activeHighlightAdvisoryId == null) return;
    const updated = { ...current, activePreset: null, activeHighlightAdvisoryId: null };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setHighlightAdvisory: (advisoryId: string | null) => {
    // Store only the advisory id; the scrim/ribbon are derived reactively from
    // it × selectedModel at render time (#373). Setting a non-null id force-
    // enables the Highlight layer toggle so a fresh chip click never produces an
    // invisible highlight; clearing leaves the toggle state alone.
    const current = get().vizSettings;
    const enabled = advisoryId
      ? { ...current.enabledLayers, [HIGHLIGHT_LAYER_ID]: true }
      : current.enabledLayers;
    const updated = { ...current, activeHighlightAdvisoryId: advisoryId, enabledLayers: enabled };
    // Each focus starts on the card's own view (#1173).
    set({ vizSettings: updated, cloudViewManualFor: null });
    saveVizSettings(updated);
  },

  setCloudStyle: (style: 'natural' | 'soft' | 'square') => {
    const current = get().vizSettings;
    if (current.cloudStyle === style) return;
    // Changing the cloud style is a user-initiated view change → Custom.
    const updated = { ...current, cloudStyle: style, activePreset: null };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setCloudView: (view: CloudView) => {
    const current = get().vizSettings;
    // During a highlight the picker shows the card's view, so picking the
    // saved one is still a choice (#1173): it must win over the card's.
    const highlight = current.activeHighlightAdvisoryId ?? null;
    if (highlight && get().cloudViewManualFor !== highlight) set({ cloudViewManualFor: highlight });
    if ((current.cloudView ?? 'route') === view) return;
    const updated = { ...current, cloudView: view };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setAdvisoryAltitudeOverride: (alt: number | null) => {
    // Clearing the override resets the wind overlay too — manifest values
    // now match the effective altitude again.
    if (alt === null) {
      set({ advisoryAltitudeOverride: null, windOverlay: null });
    } else {
      set({ advisoryAltitudeOverride: alt });
    }
  },

  recalculateAdvisories: async () => {
    const { flight, currentPack, advisoryAltitudeOverride } = get();
    if (!flight || !currentPack) return;
    try {
      const result = await api.recalculateAdvisories(
        flight.id,
        currentPack.fetch_timestamp,
        advisoryAltitudeOverride ?? undefined,
      );
      set({ routeAdvisories: result.manifest, windOverlay: result.wind_overlay });
    } catch (err) {
      set({ error: `Advisory recalculation failed: ${err}` });
    }
  },

  probeAltitude: (alt: number) => {
    const { flight, currentPack } = get();
    if (!flight || !currentPack) return;
    // Anchor = the lever's home (the flight's cruise altitude); matches
    // getAltitudeOverrideConfig.defaultAlt so the null/non-null override
    // decision is consistent across drag and release.
    const anchor = flight.cruise_altitude_ft;
    set({ advisoryAltitudeOverride: alt === anchor ? null : alt });

    // The advisory statuses come from the cached table (overlaid client-side in
    // getEffectiveAdvisories — instant, no race). Only the route-graph wind
    // overlay needs the server (it reparses cross_section.json), so debounce it
    // and tag each request so a slow earlier response can't clobber a newer one.
    // We deliberately apply ONLY windOverlay — routeAdvisories stays the pack
    // baseline so resetting the lever to anchor restores the planned statuses
    // instantly (no stale-probe flash during the debounce window).
    if (_windOverlayTimer !== null) clearTimeout(_windOverlayTimer);
    const seq = ++_windOverlaySeq;
    // Back at the anchor the manifest's own winds apply, so no overlay is
    // needed. Skipping the call also keeps the lever a pure what-if: recalc at
    // the flight's own altitude persists route_advisories.json (#871).
    if (alt === anchor) {
      _windOverlayTimer = null;
      set({ windOverlay: null });
      return;
    }
    _windOverlayTimer = window.setTimeout(() => {
      void api.recalculateAdvisories(flight.id, currentPack.fetch_timestamp, alt)
        .then(result => {
          // Drop stale responses: only apply if this is still the latest probe
          // AND the lever hasn't moved away from the altitude we requested.
          if (seq !== _windOverlaySeq) return;
          if ((get().advisoryAltitudeOverride ?? anchor) !== alt) return;
          set({ windOverlay: result.wind_overlay });
        })
        .catch(() => { /* overlay-only failure — cards already updated from table */ });
    }, 300);
  },

  reanchorAdvisories: async (alt: number) => {
    // Altitude-only stale-pack path: re-evaluate at the new planned altitude via
    // the cheap recalc endpoint (no full pipeline re-fetch). The override is set
    // so the displayed cards + cross-section line follow the new altitude; the
    // flight's saved cruise_altitude_ft is never written from here.
    const { flight, currentPack } = get();
    if (!flight || !currentPack) return;
    const packTimestamp = currentPack.fetch_timestamp;
    // Cancel any in-flight probe wind-overlay request + bump the sequence so a
    // slow probe response at a different altitude can't land on top of the
    // reanchored wind overlay (mirrors selectPack).
    if (_windOverlayTimer !== null) {
      clearTimeout(_windOverlayTimer);
      _windOverlayTimer = null;
    }
    _windOverlaySeq++;
    set({ advisoryAltitudeOverride: alt });
    try {
      const result = await api.recalculateAdvisories(flight.id, packTimestamp, alt);
      // Drop the response if the user switched packs while it was in flight,
      // otherwise we'd write a stale manifest into the new pack's state.
      if (get().currentPack?.fetch_timestamp !== packTimestamp) return;
      // routeAdvisories now reflects `alt`; the override stays set so the
      // cross-section cruise line follows, and getEffectiveAdvisories skips the
      // table overlay once base.cruise_altitude_ft === the override (no double
      // overlay — see briefing-main).
      set({ routeAdvisories: result.manifest, windOverlay: result.wind_overlay });
    } catch (err) {
      set({ error: `Advisory recalculation failed: ${err}` });
    }
  },

  changeFlightProfile: async (profileId: number) => {
    const { flight, currentPack, advisoryAltitudeOverride } = get();
    if (!flight || !currentPack) return;
    try {
      // Persist profile change on the flight
      await api.updateFlight(flight.id, { profile_id: profileId });
      const updatedFlight = await api.fetchFlight(flight.id);
      set({ flight: updatedFlight });
      // Recalculate advisories with the new profile's settings
      const result = await api.recalculateAdvisories(
        flight.id,
        currentPack.fetch_timestamp,
        advisoryAltitudeOverride ?? undefined,
      );
      set({ routeAdvisories: result.manifest, windOverlay: result.wind_overlay });
    } catch (err) {
      set({ error: `Profile change failed: ${err}` });
    }
  },

  fetchAltitudeTable: async () => {
    const { flight, currentPack } = get();
    if (!flight || !currentPack) return;
    set({ altitudeTableLoading: true, altitudeTable: null });
    try {
      const result = await api.fetchAltitudeTable(
        flight.id,
        currentPack.fetch_timestamp,
      );
      set({ altitudeTable: result, altitudeTableLoading: false });
    } catch (err) {
      set({ altitudeTableLoading: false, error: `Altitude table failed: ${err}` });
    }
  },

  refreshObservations: async () => {
    const { flight, currentPack } = get();
    if (!flight || !currentPack || !get().snapshot) return;
    try {
      const result = await api.refreshObservations(flight.id, currentPack.fetch_timestamp);
      // Fold into the snapshot as it is NOW (a live poll may have landed
      // meanwhile), and only if the user is still on the same pack.
      const snapshot = get().snapshot;
      if (!snapshot || get().currentPack?.fetch_timestamp !== currentPack.fetch_timestamp) return;
      // Only overwrite SIGMETs when the server actually returned them; a null
      // means the SIGMET fetch failed server-side — keep the existing ones
      // rather than silently blanking the section.
      set({
        snapshot: {
          ...snapshot,
          route_observations: result.observations,
          ...(result.sigmets != null ? { route_sigmets: result.sigmets } : {}),
          // Re-sampled observed conditions (#574). Same null-guard reasoning as
          // SIGMETs: null means the server has the collector switched off (or
          // the re-sample failed), so keep what the pack loaded with rather
          // than blanking the panel. Dropping this field entirely was the bug
          // — the server recomputes it precisely so ↻ refreshes the radar /
          // lightning / cloud-top picture, and the client was discarding it.
          ...(result.observed != null ? { observed_conditions: result.observed } : {}),
          last_refresh_delta: result.delta ?? null,
          // #637: changes since the briefing + the live-layer stamp, so the
          // "Since this briefing" panel and "Observed as of" label follow.
          ...(result.changes !== undefined ? { live_changes: result.changes } : {}),
          ...(result.live_updated_at ? { live_updated_at: result.live_updated_at } : {}),
        },
      });
    } catch (err) {
      set({ error: `Observation refresh failed: ${err}` });
    }
  },

  loadLive: async () => {
    const { flight, currentPack } = get();
    if (!flight || !currentPack) return;
    const flightId = flight.id;
    const packTs = currentPack.fetch_timestamp;
    let live: LiveLayer;
    try {
      live = await api.fetchLive(flightId);
    } catch {
      // Non-critical: the pack's own observations stay on screen, under the
      // Observed section's offline banner (#881).
      if (get().flight?.id === flightId) set({ liveOffline: true });
      return;
    }
    if (get().liveOffline) set({ liveOffline: false });
    // Drop responses for a flight/pack that is no longer the one on screen.
    const now = get();
    if (now.flight?.id !== flightId || now.currentPack?.fetch_timestamp !== packTs || !now.snapshot) return;
    // Drop a response older than (or equal to) the one already applied —
    // a slow poll landing after a newer one must not roll the overlay back.
    // Equal is fine once, when it brings the trails (#669) the snapshot
    // overlay never carries, or a highlight patched in after the tick (#815).
    const appliedMs = isoToMs(now.live?.live_updated_at);
    const liveMs = isoToMs(live.live_updated_at);
    if (!isNaN(appliedMs) && !(liveMs > appliedMs)
        && !(liveMs === appliedMs && (addsTrails(now.snapshot.live_changes, live.changes)
                                      || highlightChanged(now.live, live)))) return;
    // A layer for another pack is not ours to show at all.
    if (!sameInstant(live.pack_timestamp, packTs)) return;
    // `storms` / `glance` / `ribbon` (#688, #690) ride ONLY on this response —
    // `overlay_live` keeps them off the snapshot — so the layer is stored even
    // when the snapshot patch is a no-op (equal tick, no new trails). Dropping
    // it there left the Observed nutshell and ribbon permanently empty.
    const next = applyLiveToSnapshot(now.snapshot, live, packTs);
    set(next ? { snapshot: next, live } : { live });
  },

  syncLatest: async () => {
    const { flight, currentPack, packs, refreshing } = get();
    if (!flight || !currentPack || refreshing) return;
    // Only follow along when the user is on the latest pack — never yank
    // them off an older pack they picked from the dropdown.
    const latestKnown = packs[0]?.fetch_timestamp;
    if (latestKnown && !sameInstant(latestKnown, currentPack.fetch_timestamp)) return;
    let meta: PackMeta;
    try {
      meta = await api.fetchLatestPack(flight.id);
    } catch {
      if (get().flight?.id === flight.id) set({ liveOffline: true });
      return;
    }
    const now = get();
    if (now.flight?.id !== flight.id || now.currentPack?.fetch_timestamp !== currentPack.fetch_timestamp) return;
    if (!sameInstant(meta.fetch_timestamp, currentPack.fetch_timestamp)) {
      // A newer briefing landed (auto-refresh, another device): reload the
      // list and select it via the normal flow.
      await get().loadPacks();
      if (get().currentPack?.fetch_timestamp !== currentPack.fetch_timestamp) return;
      await get().selectPack(meta.fetch_timestamp);
      return;
    }
    const applied = now.snapshot?.live_updated_at ?? null;
    // #815: a highlight patched in after the tick moves only its own stamp.
    const highlightApplied = now.live?.highlight_updated_at ?? null;
    if ((meta.live_updated_at && !sameInstant(meta.live_updated_at, applied))
        || (meta.highlight_updated_at && !sameInstant(meta.highlight_updated_at, highlightApplied))) {
      // `loadLive` clears or raises the offline flag itself: clearing it
      // here first would flash the banner off and on when /live then fails.
      await get().loadLive();
    } else if (get().liveOffline) {
      set({ liveOffline: false });
    }
  },

  setLiveOffline: (offline) => {
    if (get().liveOffline !== offline) set({ liveOffline: offline });
  },

  loadTicks: async (segments = false) => {
    const flightId = get().flight?.id;
    if (!flightId) return;
    try {
      const res = await api.fetchLiveTicks(flightId, segments);
      if (get().flight?.id !== flightId) return;
      // A plain re-read (the window's poll) must not drop the grid's lanes.
      const prev = get().ticks;
      const keepSegments = !segments && prev?.some((t) => t.segments);
      set({ ticks: keepSegments ? res.ticks.map((t) => ({
        ...t, segments: prev!.find((p) => sameInstant(p.tick_at, t.tick_at))?.segments ?? null,
      })) : res.ticks });
    } catch (err) {
      // No chips: the live view is unaffected, and the recap (its own
      // fetch) still says when nothing could be loaded.
      console.warn('Debrief ticks failed to load', err);
    }
  },

  loadRecap: async () => {
    const flightId = get().flight?.id;
    if (!flightId) return;
    try {
      const recap = await api.fetchRecap(flightId);
      if (get().flight?.id !== flightId) return;
      set({ recap });
    } catch (err) {
      console.warn('Debrief recap failed to load', err);
      if (get().flight?.id !== flightId) return;
      // A failure must not read as "not recorded", nor leave the last tick's
      // live ribbon on screen as if it were now: an explicit status.
      set({ recap: recapLoadFailed(flightId) });
    }
  },

  loadRecapForecast: async (packTimestamp: string) => {
    const flightId = get().flight?.id;
    if (!flightId || !get().recap) return;
    // Latest pick wins: A then B in quick succession must not leave A's row
    // beside B's page when A's response lands last.
    const seq = ++recapForecastSeq;
    let forecast: RecapForecast | null;
    try {
      forecast = (await api.fetchRecap(flightId, packTimestamp)).forecast ?? null;
    } catch {
      // Say so rather than keep the previous pack's row under the new page.
      forecast = { pack_timestamp: packTimestamp, chosen_by: 'request', available: false };
    }
    if (seq !== recapForecastSeq || get().flight?.id !== flightId) return;
    set({ recapForecast: forecast });
  },

  viewTick: async (tick: string) => {
    const flightId = get().flight?.id;
    if (!flightId) return;
    const previous = get().replay;
    set({ replay: startTick(previous, tick) });
    try {
      const view = await api.fetchLiveAt(flightId, tick);
      if (get().flight?.id !== flightId) { set({ replay: REPLAY_BASE }); return; }
      set({ replay: tickLoaded(get().replay, tick, view) });
    } catch {
      set({ replay: tickFailed(get().replay, tick, previous) });
    }
  },

  backToBase: () => {
    set({ replay: REPLAY_BASE });
  },

  generateDigest: async () => {
    const { flight, currentPack } = get();
    if (!flight || !currentPack) return;
    // Reuse digestPending so the synopsis renderer shows "Generating summary…"
    // while the (paid) LLM call runs.
    set({ digestPending: true, error: null });
    try {
      await api.generateDigest(flight.id, currentPack.fetch_timestamp);
      // Reload the pack + digest JSON via the normal path so has_digest, the
      // assessment, and the digest body all refresh together.
      await get().selectPack(currentPack.fetch_timestamp);
    } catch (err) {
      set({ error: `Failed to generate summary: ${errorToMessage(err)}` });
    } finally {
      set({ digestPending: false });
    }
  },

  sendEmail: async () => {
    const { flight, currentPack } = get();
    if (!flight || !currentPack) return;
    set({ emailing: true, error: null });
    try {
      await api.sendEmail(flight.id, currentPack.fetch_timestamp);
      set({ emailing: false });
    } catch (err) {
      set({ emailing: false, error: `Email failed: ${errorToMessage(err)}` });
    }
  },

  loadAltAdvisories: async () => {
    const { flight, currentPack } = get();
    if (!flight || !currentPack) return;
    try {
      const altAdv = await api.fetchAltAdvisories(flight.id, currentPack.fetch_timestamp);
      set({ altAdvisories: altAdv });
    } catch {
      // Non-critical — alt advisories may not exist
    }
  },

  computeAltAdvisories: async () => {
    const { flight, currentPack } = get();
    if (!flight || !currentPack) return;
    try {
      const altAdv = await api.computeAltAdvisories(flight.id, currentPack.fetch_timestamp);
      // Re-fetch pack meta to get updated alt_assessment fields
      const updatedPack = await api.fetchPack(flight.id, currentPack.fetch_timestamp);
      set({ altAdvisories: altAdv, currentPack: updatedPack });
    } catch (err) {
      set({ error: `Alt advisories computation failed: ${err}` });
    }
  },

  loadTimeOptions: async () => {
    const { flight, currentPack } = get();
    if (!flight || !currentPack || flight.flexibility === 'none') return;
    const packTs = currentPack.fetch_timestamp;
    try {
      const resp = await api.fetchTimeOptions(flight.id, packTs);
      // Stale-guard: the user may have switched packs while we were fetching.
      if (get().currentPack?.fetch_timestamp !== packTs) return;
      set({ timeOptions: resp });
      timeOptionsErrorStreak = 0;

      const status = resp.status?.status;
      const confirmPending = (resp.scan?.candidates ?? []).some((c) => c.confirm_pending);
      if (status === 'pending' || status === 'running' || confirmPending || (!status && !resp.scan)) {
        // Background job still working — poll with a gentle backoff. The
        // refresh SSE stream is already closed by the time the scan runs, so
        // polling is the delivery channel (see timing-scenario-plan.md).
        timeOptionsPollDelay = Math.min(timeOptionsPollDelay * 1.5, 15_000);
        window.setTimeout(() => {
          if (get().currentPack?.fetch_timestamp === packTs) {
            void get().loadTimeOptions();
          }
        }, timeOptionsPollDelay);
        return;
      }
      timeOptionsPollDelay = 3_000;
      // The scan's pinned alternate row also (re)writes the legacy alt
      // artifact + pack fields — pick them up when we don't have them yet.
      if (status === 'done' && !get().altAdvisories) {
        void get().loadAltAdvisories();
      }
    } catch (err) {
      if (get().currentPack?.fetch_timestamp !== packTs) return;
      // 404 is a real answer (flexibility none / legacy pack) — hide the
      // section. Anything else (network blip, 5xx) is transient: keep the
      // poll cadence alive for a few retries so a single failed request
      // can't make a mid-scan "Scenarios running…" silently vanish.
      const msg = err instanceof Error ? err.message : String(err);
      if (msg.includes('API 404')) {
        set({ timeOptions: null });
        return;
      }
      timeOptionsErrorStreak += 1;
      if (timeOptionsErrorStreak <= 3) {
        timeOptionsPollDelay = Math.min(timeOptionsPollDelay * 1.5, 15_000);
        window.setTimeout(() => {
          if (get().currentPack?.fetch_timestamp === packTs) {
            void get().loadTimeOptions();
          }
        }, timeOptionsPollDelay);
      } else {
        set({ timeOptions: null });
      }
    }
  },

  setScenarioAsAlternate: async (departureTime: string) => {
    const { flight, currentPack } = get();
    if (!flight || !currentPack) return;
    try {
      const updated = await api.updateFlight(flight.id, {
        alt_departure_time: departureTime,
      });
      set({ flight: updated });
      // Re-queue the scan: the changed alternate invalidates the reuse check,
      // so the pinned row re-grades and route_advisories_alt.json persists —
      // full per-advisory detail then appears in the planned↔alt view.
      await api.rescanTimeOptions(flight.id, currentPack.fetch_timestamp);
      timeOptionsPollDelay = 3_000;
      timeOptionsErrorStreak = 0;
      window.setTimeout(() => void get().loadTimeOptions(), 2_000);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      set({ error: msg.replace(/^API \d+:\s*/, '') });
    }
  },

  confirmTimeOption: async (departureTime: string) => {
    const { flight, currentPack, timeOptions } = get();
    if (!flight || !currentPack) return;
    // One confirm at a time per pack (mirrors the server's 429 guard).
    if (timeOptions?.scan?.candidates.some((c) => c.confirm_pending)) return;
    try {
      await api.confirmTimeOption(flight.id, currentPack.fetch_timestamp, departureTime);
      // Optimistically flag the candidate so the UI shows "checking…"
      // immediately; the poll takes over from the server's copy.
      const to = get().timeOptions;
      if (to?.scan) {
        const scan = {
          ...to.scan,
          candidates: to.scan.candidates.map((c) =>
            c.departure_time === departureTime ? { ...c, confirm_pending: true } : c,
          ),
        };
        set({ timeOptions: { ...to, scan } });
      }
      timeOptionsPollDelay = 3_000;
      window.setTimeout(() => void get().loadTimeOptions(), 3_000);
    } catch (err) {
      set({ error: `Confirm failed: ${err}` });
    }
  },

  toggleAltView: () => {
    set({ showingAlt: !get().showingAlt });
  },

  updateFlightAutoRefresh: (autoRefresh: boolean, hour: number | null) => {
    const flight = get().flight;
    if (!flight) return;
    set({ flight: { ...flight, auto_refresh: autoRefresh, auto_refresh_hour: hour } });
  },

  updateFlightPrivacy: (isPrivate: boolean) => {
    const flight = get().flight;
    if (!flight) return;
    set({ flight: { ...flight, private: isPrivate } });
  },

  updateFlightNotifyOverride: (value: 'default' | 'notify' | 'mute') => {
    const flight = get().flight;
    if (!flight) return;
    set({ flight: { ...flight, notify_override: value } });
  },

  subscribe: async () => {
    const flight = get().flight;
    if (!flight) return;
    set({ loading: true, error: null });
    try {
      const updated = await api.subscribeAndRefetch(flight.id);
      set({ flight: updated, loading: false });
    } catch (err) {
      set({ loading: false, error: errorToMessage(err) });
    }
  },

  unsubscribe: async () => {
    const flight = get().flight;
    if (!flight) return;
    set({ loading: true, error: null });
    try {
      const updated = await api.unsubscribeAndRefetch(flight.id);
      set({ flight: updated, loading: false });
    } catch (err) {
      set({ loading: false, error: errorToMessage(err) });
    }
  },

  setLayout: (layout: VizLayout) => {
    const updated = { ...get().vizSettings, layout };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setMapColorMetric: (metricId: string) => {
    const updated = { ...get().vizSettings, mapColorMetric: metricId };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setObservedOverlay: (source: string) => {
    const updated = { ...get().vizSettings, observedOverlay: source };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setObservedOverlayOpacity: (opacity: number) => {
    const clamped = Math.max(0, Math.min(1, opacity));
    const updated = { ...get().vizSettings, observedOverlayOpacity: clamped };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setObservedSatellite: (show: boolean) => {
    const updated = { ...get().vizSettings, observedSatellite: show };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setObservedCells: (show: boolean) => {
    const updated = { ...get().vizSettings, observedCells: show };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setObservedLightning: (show: boolean) => {
    const updated = { ...get().vizSettings, observedLightning: show };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setMapAltitude: (altitudeFt: number | null) => {
    const updated = { ...get().vizSettings, mapAltitudeFt: altitudeFt };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setMapFrontsVisible: (visible: boolean) => {
    const updated = { ...get().vizSettings, mapFrontsVisible: visible };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setMapForecastOverlayVisible: (visible: boolean) => {
    const updated = { ...get().vizSettings, mapForecastOverlayVisible: visible };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setMapForecastMetric: (metricId: string) => {
    const updated = { ...get().vizSettings, mapForecastMetric: metricId };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setRouteGraphVisible: (visible: boolean) => {
    const updated = { ...get().vizSettings, routeGraphVisible: visible };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setObservedRadius: (radiusNm: number | null) => {
    const updated = { ...get().vizSettings, observedRadiusNm: radiusNm };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setRouteGraphMetric: (axis: 'left' | 'right', metricId: string) => {
    const key = axis === 'left' ? 'routeGraphLeftMetric' : 'routeGraphRightMetric';
    const updated = { ...get().vizSettings, [key]: metricId };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setCompareLayer: (layerId: string) => {
    const updated = { ...get().vizSettings, compareLayer: layerId };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setCompareModel: (model: string, enabled: boolean) => {
    const current = get().vizSettings;
    const compareModels = { ...current.compareModels, [model]: enabled };
    const updated = { ...current, compareModels };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  loadCompareAgreement: async (models: string[]) => {
    const { flight, currentPack } = get();
    if (!flight || !currentPack || models.length === 0) return;
    const key = `${currentPack.fetch_timestamp}|${models.join(',')}`;
    if (get().compareAgreementKey === key) {
      // Same pack and models: only a transient failure is worth asking
      // again, and not more often than every 30 s (the repaint after an
      // error would otherwise re-fetch in a loop against a failing server).
      if (get().compareAgreementStatus !== 'error' || Date.now() - compareAgreementErrorAt < 30_000) return;
    }
    set({ compareAgreementKey: key, compareAgreement: null, compareAgreementStatus: 'loading' });
    try {
      const agreement = await api.fetchCompareAgreement(flight.id, currentPack.fetch_timestamp, models);
      // Drop a late answer for a pack or model set the viewer has left.
      if (get().compareAgreementKey === key) set({ compareAgreement: agreement, compareAgreementStatus: 'ready' });
    } catch (err) {
      if (get().compareAgreementKey !== key) return;
      // 404 = this pack has no route analyses: never asked again for it.
      // Anything else (5xx, network) may pass: retried on a later repaint,
      // at most every 30 s (see the guard above).
      const notFound = (err as { status?: number })?.status === 404;
      if (!notFound) compareAgreementErrorAt = Date.now();
      set({ compareAgreement: null, compareAgreementStatus: notFound ? 'unavailable' : 'error' });
    }
  },

  initCompareModels: (models: string[]) => {
    const current = get().vizSettings;
    if (Object.keys(current.compareModels).length > 0) return;
    const compareModels: Record<string, boolean> = {};
    for (const m of models) compareModels[m] = true;
    const updated = { ...current, compareModels };
    set({ vizSettings: updated });
    saveVizSettings(updated);
  },

  setVizTheme: (themeId: string, ownMethodOverrides?: Record<string, boolean>) => {
    if (!(themeId in THEMES)) return;
    const current = get().vizSettings;
    // Picking a theme by hand while emulating drops the emulation, as a manual
    // layer edit drops the Focus lens (#597): the chart is no longer GRAMET-
    // shaped. It lands on FlyFun in full — our methods too — because leaving
    // GRAMET's methods under a "FlyFun" label is the very mismatch #597 fixes.
    const leavingEmulation = current.activeEmulation != null;
    const enabled = leavingEmulation && ownMethodOverrides
      ? { ...current.enabledLayers, ...ownMethodOverrides }
      : current.enabledLayers;
    const updated: VizSettings = leavingEmulation
      ? { ...current, vizTheme: themeId, enabledLayers: enabled, activeEmulation: null, activeHighlightAdvisoryId: null }
      : { ...current, vizTheme: themeId };
    setActiveTheme(effectiveThemeId(updated));
    set({ vizSettings: updated });
    saveVizSettings(updated);
    window.dispatchEvent(new Event('theme-changed'));
  },

  setVizPreset: (presetId: string | null, ownMethodOverrides?: Record<string, boolean>) => {
    // Tool emulations (GRAMET / Windy / ForeFlight) — they replicate another
    // tool in BOTH style and method set, so they set the theme and the layers
    // together and are recorded in `activeEmulation` rather than
    // `activePreset` (#591). Passing null clears the emulation back to our own
    // conventions — our methods and the user's own theme, which the emulation
    // never overwrote (#597, `effectiveThemeId`).
    const current = get().vizSettings;
    if (!presetId) {
      // "FlyFun" — our own conventions. Not an absence: it applies the methods
      // the briefing actually graded with, one layer per family, the same set
      // compact mode resolves to. The caller passes them already resolved
      // because `preferredMethods` is derived from the advisories manifest,
      // which the store does not reach into.
      const enabled = ownMethodOverrides
        ? { ...current.enabledLayers, ...ownMethodOverrides }
        : current.enabledLayers;
      // Dropping the emulation also drops any advisory highlight (#373).
      const updated = {
        ...current,
        enabledLayers: enabled,
        activeEmulation: null,
        activeHighlightAdvisoryId: null,
      };
      setActiveTheme(effectiveThemeId(updated));
      set({ vizSettings: updated });
      saveVizSettings(updated);
      window.dispatchEvent(new Event('theme-changed'));
      return;
    }
    const preset = getPreset(presetId);
    if (!preset) return;
    const enabled = { ...current.enabledLayers, ...preset.enabledLayers };
    // The lens is deliberately left alone: an emulation supplies the methods
    // and a lens supplies which groups are on, so "GRAMET, focused on icing"
    // is a view worth having rather than a contradiction. Applying the
    // emulation first is what makes the lens resolve against its methods.
    const updated = {
      ...current,
      enabledLayers: enabled,
      // `vizTheme` is deliberately NOT written: it is the user's own theme and
      // is what FlyFun goes back to. The emulation's look is derived.
      activeEmulation: presetId,
      activeHighlightAdvisoryId: null,
    };
    setActiveTheme(effectiveThemeId(updated));
    set({ vizSettings: updated });
    saveVizSettings(updated);
    window.dispatchEvent(new Event('theme-changed'));
  },

  applyAdvisoryPreset: (presetId: string, view: ResolvedView, opts?: { persist?: boolean }) => {
    // Apply a PRE-RESOLVED advisory view (method resolution already done by the
    // caller, where preferredMethods is in scope). Dispatches over present
    // directives only; does NOT touch the cross-section theme. New effect types
    // slot in as additional `if (view.X)` branches — existing presets and call
    // sites untouched.
    const cur = get().vizSettings;
    // Applying a lens clears any prior highlight (#373). A bare dropdown/deep-link
    // preset therefore ends with no highlight; the chip/deep-link path re-sets it
    // via setHighlightAdvisory AFTER this call, so same-chip re-click toggles off.
    const next: VizSettings = { ...cur, activePreset: presetId, activeHighlightAdvisoryId: null };
    if (view.enabledLayers) next.enabledLayers = { ...cur.enabledLayers, ...view.enabledLayers };
    // Route-graph metrics are set, but routeGraphVisible is intentionally left
    // as the user had it — applying a preset shouldn't pop open a graph the user
    // collapsed (mirrors the chip's "don't disrupt the user's layout" stance).
    if (view.routeGraph?.left) next.routeGraphLeftMetric = view.routeGraph.left;
    if (view.routeGraph?.right) next.routeGraphRightMetric = view.routeGraph.right;
    if (view.map?.metric) next.mapColorMetric = view.map.metric;
    if (view.map && 'altitudeFt' in view.map) next.mapAltitudeFt = view.map.altitudeFt ?? null;
    // Skew-T directives (#308): the resolver hands a full clean-slate overlay
    // map + the primary side-panel variable. briefing-main pushes these into the
    // live SkewTRenderer when activePreset changes; storing them here is what
    // makes the lens survive reload and lets a deep-link drive the Skew-T.
    if (view.skewtOverlays !== undefined) next.skewtOverlays = view.skewtOverlays;
    if (view.skewtSidePanel !== undefined) next.skewtPrimaryVar = view.skewtSidePanel;
    // future directives: add a branch here, nothing else changes
    set({ vizSettings: next });
    if (opts?.persist !== false) saveVizSettings(next);
    window.dispatchEvent(new Event('theme-changed')); // existing re-render trigger
  },
}));

// Initialize cross-section theme from saved settings — the emulation's if one
// is active, so a reload mid-GRAMET still draws GRAMET (#597).
setActiveTheme(effectiveThemeId(briefingStore.getState().vizSettings));
