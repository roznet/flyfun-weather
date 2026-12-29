/** Maps page — forecast overview + historical + synoptic forecast + accuracy stats. */

import { fetchCurrentUser } from './adapters/auth-adapter';
import {
  fetchForecastMap, fetchAvailableDays, FORECAST_INDIVIDUAL_MODELS,
  type ForecastMapResponse, type DayAvailability, type ForecastAirport, type AirportDaysMode,
} from './adapters/maps-adapter';
import { isConsensusMode, type ConsensusMode } from './visualization/weather-map-consensus';
import {
  fetchHewsonManifest, fetchHewsonSlice, fetchHewsonAllMetrics, fetchHewsonFronts,
  type HewsonManifest, type HewsonManifestSnapshot,
  type HewsonAllMetricsSlice,
} from './adapters/hewson-map-adapter';
import { WeatherMap, type ForecastMetric } from './visualization/weather-map';
import {
  AirportProfilePanel,
  type AirportSummaryInput, type ViewMode as ApViewMode,
} from './visualization/airport-profile-panel';
import { SynopticMap, type ChartImage, type GeoView, type ScreenOffset } from './visualization/synoptic-map';
import {
  WIDE_FRAME, decodeTerrain, frameBounds, reliefGroundPixels, reliefGroundUrl, snapReliefWidthKm,
  type ReliefTerrain, type TerrainResponse,
} from './visualization/relief-basemap';
import {
  CHART_FRONT_MAX_GAP_H, chartRunForInit, chartTimeLabel, chartTimesForInit, chartGapLabel, fetchChartFrontIndex, fetchChartFronts, pickChartFrontTime,
  type ChartFront, type ChartFrontIndex, type ChartFrontPick, type ChartFrontSource, type ChartFrontTime,
} from './adapters/chart-fronts-adapter';
import { parseBasemap, type Basemap } from './visualization/atmos3d/ground';
import { atmos3dModel, departureStep, fetchAtmos3DManifest, type Atmos3DRun } from './visualization/atmos3d/loader';
import { departureMs, fetchRoute3D, nearestStepHour, type Route3D } from './visualization/atmos3d/route';
import {
  fetchSynopticChartsManifest, synopticChartUrl, projectionKeyFor,
  pickChartForValidTime,
  type SynopticChartsManifest, type SynopticChartSource, type SynopticChartEntry,
} from './adapters/synoptic-charts-adapter';
import { makeChartProjection } from './visualization/chart-projection';
import { ClimatologyTab } from './visualization/climatology-tab';
import { NowTab } from './visualization/now-tab';
import { HistoricalTab } from './visualization/historical-tab';
import { FORECAST_URL_SCHEMA, forecastDayIsoDate, resolveLinkedDate, type LinkedDateFallback } from './visualization/forecast-url';
import { HISTORICAL_URL_SCHEMA, type HistoricalUrlValues } from './visualization/historical-url';
import { NOW_URL_SCHEMA, type NowUrlValues } from './visualization/now-url';
import { SYNOPTIC_URL_SCHEMA, type SynopticMode, type SynopticUrlValues } from './visualization/synoptic-url';
import {
  formatLayerOverrides, parseLayerOverrides, defaultSettings, type Scene3DSettings,
} from './visualization/atmos3d/state';
import { CLIMATOLOGY_URL_SCHEMA, type ClimatologyUrlValues } from './visualization/climatology-url';
import { type HewsonMetric } from './visualization/hewson-colormaps';
import { initInfoPopup, showPopupContent } from './components/info-popup';
import { TimeStepper, type TimeAxis, type TimeDate, type TimeSlot } from './components/time-stepper';
import {
  utcDateLabel, utcDateMs, utcDayOptionLabel, utcIsoDate, utcRunLabel, utcTimeLabel,
} from './utils/utc-format';
import { renderHewsonInfo } from './helpers/hewson-info';
import { API_BASE, redirectToLogin, renderUserInfo, $ } from './utils';
import { initI18n, t } from './i18n/i18n';
import { setUnitsPreference } from './units';
import { createUrlState, composeUrlSchemas, type UrlValues } from './utils/url-state';
import { bindMapView, type MapViewBinding } from './utils/map-view';
import { shareCurrentUrl } from './utils/share-link';
import { track, EVENTS } from './analytics/track';

let forecastMap: WeatherMap | null = null;
let synopticMap: SynopticMap | null = null;
let climatologyTab: ClimatologyTab | null = null;
let historicalTab: HistoricalTab | null = null;
let nowTab: NowTab | null = null;
type Tab = 'forecast' | 'historical' | 'now' | 'synoptic' | 'climatology' | 'stats';
let currentTab: Tab = 'forecast';
let statsLoaded = false;

// Synoptic state
let synManifest: HewsonManifest | null = null;
let synModel = 'ecmwf';
let synInit: string | null = null;       // ISO 8601 with Z, picked from manifest
// True once the init is a choice (picked, or from a link) rather than "Latest":
// only then does `syn.init` go in the URL, so an untouched tab stays bare and a
// link to the latest run keeps meaning the latest run.
let synInitPinned = false;
let synLevel = 850;
let synMetric: HewsonMetric = 'tfp';
let synHour = 0;
// True while the hour follows the clock: a tab opened without `syn.hour` starts
// on the step nearest the browser's now (when the run covers it) and keeps
// `syn.hour` out of the URL, like an unpinned init. Stepping the time, or a
// link with an hour, ends it.
let synHourAuto = true;
// A flight's route in the 3D view (#1089), from `syn.route`
// (`<flight_id>/<pack timestamp>`). While the hour is not pinned, the time
// starts on the step nearest its departure (ties earlier) instead of the clock.
let synRoute = '';
let synRouteData: Route3D | null = null;
/** The route view turns the pressure dip off, unless the link says otherwise. */
let synRouteDipOff = false;
let synRouteApplied = false;
// The kept 3D run the route opens on for the picker's model (#1142), from
// `departureStep`. Used only when the newest Hewson run does not reach the
// departure (a past flight): it then stands in for "Latest", as a run kept
// for the 3D view only when the Hewson snapshots no longer have it.
let synRouteRun: { model: string; run: Atmos3DRun } | null = null;
// The picker entry made from a 3D run the Hewson snapshots no longer have (no
// Hewson grids). Kept out of `synManifest`, which holds only real snapshots.
let syn3dOnly: { model: string; snap: HewsonManifestSnapshot } | null = null;
let synOpacity = SYNOPTIC_URL_SCHEMA['syn.opacity'].default / 100;
// Gate-detected front overlay: 'off' or a gate preset name. Dev/calibration —
// draws TFP=0 axes on top of the grid for the current (model, init, level, hour).
let synFrontsGate = 'default';
// Cached multi-metric grid for the active (model, init, level, hour) — used
// by the cursor tooltip and (when present) lets metric-change skip a
// network call. Fetched in the background after the fast initial render.
let synActiveGrid: HewsonAllMetricsSlice | null = null;
// "Token" identifying the current (model, init, level, hour) request. Async
// fetches check this on completion and discard their results if the user
// has moved on — prevents a stale all-metrics response from poisoning the
// hover cache after the user changed hour mid-fetch.
let synLoadToken = 0;

// 3D view (#1072). The three.js chunk (dist/atmos3d.js) is imported only on the
// first switch to 3D, so 2D users never download it; only its types are
// imported here (erased at build).
type Atmos3DModule = typeof import('./visualization/atmos3d/view');
type Atmos3DView = import('./visualization/atmos3d/view').Atmos3DView;
const ATMOS3D_BUNDLE = '/dist/atmos3d.js';
const ATMOS3D_BASEMAP = '/geo/atmos3d-basemap.json';
let synMode: SynopticMode = '2d';
let syn3d: Scene3DSettings = defaultSettings();
let atmos3dModule: Promise<Atmos3DModule> | null = null;
let atmos3dView: Atmos3DView | null = null;
let synStepper: TimeStepper | null = null;
// Fronts traced from a DWD or Met Office chart (2D and 3D): which source, its
// charts' times and the lines per chart. Fetched again after a while, since
// charts arrive, and forecasts are replaced, while the page is open.
let synChartFronts: 'off' | ChartFrontSource = 'off';
let chartFrontsShown: ChartFront[] = [];
const CHART_FRONTS_TTL_MS = 10 * 60_000;
let chartFrontIndex: { source: ChartFrontSource; at: number; data: Promise<ChartFrontIndex> } | null = null;
const chartFrontLines = new Map<string, Promise<ChartFront[]>>();
let chartFrontToken = 0;

function currentLoadKey(): string {
  return `${synModel}|${synInit}|${synLevel}|${synHour}`;
}

// Basemap state: 'relief' (the 3D view's ground, #1080, default), 'osm'
// (tiles) or a chart source slug ('dwd' / 'metoffice'). The charts manifest is
// fetched lazily on the first switch to a chart basemap and cached for the
// session.
let synBasemap: 'osm' | 'relief' | string = 'relief';
// Relief basemap data: coast / border lines and land mask (the 3D view's
// file), model terrain per 3D model, and the drawn ground per model + 3D
// settings that shade it.
let reliefLines: Promise<Basemap | null> | null = null;
const reliefTerrain = new Map<string, Promise<ReliefTerrain | null>>();
const reliefGrounds = new Map<string, string>();
let reliefGroundKey = '';
let reliefToken = 0;
// A linked `syn.view` for the first relief build (a link naming the relief
// basemap); whichever call builds it uses it, since a later call supersedes
// an earlier one still waiting for data.
let reliefLinkView = '';
let synChartsManifest: SynopticChartsManifest | null = null;
// The ChartProjectionKey + chart-id currently shown, so an hour change can
// decide between a cheap image swap (same projection) and a full rebuild
// (chart_type changed, e.g. DWD ana<->icon).
let synChartKey: string | null = null;
let synChartId: string | null = null;

// Forecast state
let forecastData: ForecastMapResponse | null = null;
let fcDay = 0;
let fcHour = 12;
let fcStepper: TimeStepper | null = null;
let fcModel = 'worst';
let fcMetric: ForecastMetric = 'flight_category';
// `fc.date` (#840): written whenever `fc.day` is (day != 0), and also for
// today once pinned (the link carried a date, or the view was shared), so a
// shared "today" doesn't become tomorrow. A bare URL stays bare and means
// "today, whenever opened".
let fcDatePinned = false;
// A linked `fc.date`, resolved against the day grid once it loads.
let fcLinkedDate = '';

// Number of forward hours the airport-profile panel requests beyond the
// selected start hour. Mirror of `_DEFAULT_WINDOW_H` in the Python
// endpoint — both must agree, otherwise the cross-section X-axis would
// show fewer/more time ticks than the streamed payload contains.
const AIRPORT_PROFILE_WINDOW_H = 3;

// Airport profile panel state (left-click / tap on a forecast marker)
let airportPanel: AirportProfilePanel | null = null;
let airportPanelIcao: string | null = null;
// Panel's current view (Card / Cross-section / Skew-T), tracked for deep-linking.
let airportPanelView: ApViewMode = 'card';

// --- URL state ---
//
// Each tab owns a prefixed slice of the query string (#796): its schema lives
// in a leaflet-free `visualization/<tab>-url.ts` module, and the tab class
// implements `UrlStateful` (`urlValues()`), taking its URL-hydrated slice at
// construction and calling `syncUrl` when a URL-relevant control changes.
// This page only composes them and writes the union. The Forecast and
// Synoptic tabs keep their state in this module, so their `urlValues` are the
// two functions below rather than tab classes.
//
// Rule: any control that changes what a tab renders goes through its tab's
// schema, or shared links silently drop it.
//
// Defaults are elided, so an untouched view yields a bare `/maps.html`.
const mapsUrlState = createUrlState(composeUrlSchemas(
  { tab: { default: 'forecast' as Tab, values: ['forecast', 'historical', 'now', 'synoptic', 'climatology', 'stats'] as readonly Tab[] } },
  FORECAST_URL_SCHEMA,
  HISTORICAL_URL_SCHEMA,
  NOW_URL_SCHEMA,
  SYNOPTIC_URL_SCHEMA,
  CLIMATOLOGY_URL_SCHEMA,
));
type MapsUrlValues = Parameters<typeof mapsUrlState.write>[0];

// URL-hydrated slices for the lazily created tabs; each tab owns its state
// once created, and until then its slice is written back unchanged, so a
// round trip through other tabs keeps it.
let urlInit: MapsUrlValues | null = null;

function initSlice<K extends keyof MapsUrlValues>(keys: readonly K[]): Pick<MapsUrlValues, K> {
  const src = urlInit ?? mapsUrlState.read();
  const out = {} as Pick<MapsUrlValues, K>;
  for (const k of keys) out[k] = src[k];
  return out;
}

const keysOf = <S extends object>(schema: S) => Object.keys(schema) as (keyof S & keyof MapsUrlValues)[];
const historicalInit = (): HistoricalUrlValues => initSlice(keysOf(HISTORICAL_URL_SCHEMA));
const nowInit = (): NowUrlValues => initSlice(keysOf(NOW_URL_SCHEMA));
const climatologyInit = (): ClimatologyUrlValues => initSlice(keysOf(CLIMATOLOGY_URL_SCHEMA));

let fcView: MapViewBinding | null = null;
let synViewInit = '';

function forecastUrlValues(): UrlValues<typeof FORECAST_URL_SCHEMA> {
  return {
    'fc.day':    fcDay,
    'fc.hour':   fcHour,
    'fc.date':   fcDay !== 0 || fcDatePinned ? forecastDayIsoDate(fcDay, new Date()) : '',
    'fc.model':  fcModel,
    'fc.metric': fcMetric,
    'fc.apt':    airportPanelIcao ?? '',
    'fc.apModel': airportPanel?.getModel() ?? 'ecmwf',
    'fc.apView': airportPanelView,
    'fc.view':   fcView?.current() ?? '',
  };
}

function synopticUrlValues(): SynopticUrlValues {
  return {
    'syn.model':   synModel,
    'syn.init':    synInitPinned && synInit ? synInit : '',
    'syn.level':   synLevel,
    'syn.metric':  synMetric,
    'syn.hour':    synHourAuto ? 0 : synHour,
    'syn.opacity': Math.round(synOpacity * 100),
    'syn.fronts':  synFrontsGate,
    'syn.cfronts': synChartFronts,
    'syn.view':    synopticMap?.currentView() ?? synViewInit,
    'syn.mode':    synMode,
    // Charts are not linked (they depend on the viewer's access).
    'syn.base':    synBasemap === 'relief' ? 'relief' : 'osm',
    'syn.l3d':     formatLayerOverrides(syn3d.layers),
    'syn.wind3d':  syn3d.wind,
    'syn.cloud3d': syn3d.cloudMin,
    'syn.vex':     syn3d.vex,
    'syn.route':   synRoute,
  };
}

function syncUrl(): void {
  mapsUrlState.write({
    tab: currentTab,
    ...forecastUrlValues(),
    ...(historicalTab?.urlValues() ?? historicalInit()),
    ...(nowTab?.urlValues() ?? nowInit()),
    ...synopticUrlValues(),
    ...(climatologyTab?.urlValues() ?? climatologyInit()),
  });
}

// --- Helpers ---

function setActive(groupId: string, value: string, attr: string): void {
  const group = $(groupId);
  if (!group) return;
  for (const btn of group.querySelectorAll('button')) {
    btn.classList.toggle('active', btn.dataset[attr] === value);
  }
}

function showInfo(text: string, targetId: string = 'map-info'): void {
  const el = $(targetId);
  if (el) el.textContent = text;
}

/** The UTC calendar date `day` offsets from today. Mirrors the server's
 *  `now + day` mapping, so every label derived from it stays consistent with
 *  the forecast data resolved for that (day, hour). */
function dayOffsetDate(day: number): Date {
  const now = new Date();
  return new Date(Date.UTC(
    now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() + day, 0, 0, 0,
  ));
}

/** "Sat 13-Jun-26" — the full valid-date readout used in messages. */
function dayDateLabel(day: number): string {
  return utcDateLabel(dayOffsetDate(day));
}

/** `dayDateLabel` for a `YYYY-MM-DD` (a linked `fc.date`, already validated). */
function isoDateLabel(iso: string): string {
  return utcDateLabel(new Date(`${iso}T00:00:00Z`));
}

/** Date dropdown label: "Today, Thu 18 Dec" for D-0, else "Sat 20 Dec". A
 *  pilot planning a weekend thinks "Saturday", not "D+4"; the URL state key
 *  `fc.day` stays a relative integer so share links still resolve (#419, W1). */
function dayOptionLabel(day: number): string {
  const label = utcDayOptionLabel(dayOffsetDate(day));
  return day === 0 ? `${t('maps.today')}, ${label}` : label;
}

/** Relative day of a `YYYY-MM-DD`, against `now`'s UTC date. */
function forecastDayOf(iso: string, now: Date): number {
  return Math.round((utcDateMs(iso) - utcDateMs(utcIsoDate(now))) / 86_400_000);
}

/** Say, next to the time control, that a linked `fc.date` isn't what the map
 *  shows (#840); `null` clears it. Never a silent swap of dates. `shown` is the
 *  ISO date actually shown, computed from the same clock reading that resolved
 *  the link so a UTC-midnight rollover in between can't mislabel it. */
function setLinkedDateNotice(
  linked: string | null, fallback: LinkedDateFallback | null = null, shown = '',
): void {
  const el = $('forecast-date-notice');
  if (!el) return;
  if (!linked || !fallback) {
    el.hidden = true;
    el.textContent = '';
    return;
  }
  const key = fallback === 'past' ? 'maps.linkedDatePast'
    : fallback === 'beyond' ? 'maps.linkedDateBeyond' : 'maps.linkedDateUnavailable';
  el.textContent = t(key, { linked: isoDateLabel(linked), shown: shown ? isoDateLabel(shown) : dayDateLabel(fcDay) });
  el.hidden = false;
}

// The forecast grid, as reported by the server. It is deliberately not
// rectangular — the far days carry fewer models (ICON's ceiling GRIB stops at
// 120h) and the last day fewer hours (ECMWF delivers only 6-hourly steps past
// 144h) — so the pickers are drawn from this rather than from a fixed range.
// A day still inside the horizon but not yet fetched reports available:false.
let dayGrid: DayAvailability[] = [];

function dayInfo(day: number): DayAvailability | undefined {
  return dayGrid.find((d) => d.day === day);
}

function availableDaysSet(): Set<number> {
  return new Set(dayGrid.filter((d) => d.available).map((d) => d.day));
}

/** Every hour some day offers. Each day lists all of them, the ones it lacks
 *  tagged "not forecast", so the far day's missing 09Z reads as missing
 *  rather than vanishing from the list (#1118). */
function gridHours(): number[] {
  const set = new Set<number>();
  for (const d of dayGrid) if (d.available) for (const h of d.hours) set.add(h);
  return [...set].sort((a, b) => a - b);
}

function hourLabel(h: number): string {
  return `${String(h).padStart(2, '0')}Z`;
}

/** The forecast grid as the time control's axis: days from the grid (those
 *  not fetched yet tagged), and on each the grid's hours. */
// The clock reading the time control's axis was built with. A pick maps back to
// a relative day against this same reading, so a page left open across UTC
// midnight can't load a different day from the one the dropdown names.
let fcAxisNow = new Date();

function forecastAxis(): TimeAxis {
  const now = new Date();
  fcAxisNow = now;
  const hours = gridHours();
  const dates: TimeDate[] = dayGrid.map((d) => ({
    date: forecastDayIsoDate(d.day, now),
    label: dayOptionLabel(d.day),
    unavailable: d.available ? undefined : {
      tag: t('maps.dayNotForecast'),
      reason: t('maps.dayNotForecastDetail', { date: dayDateLabel(d.day) }),
    },
  }));
  return {
    dates,
    slotsFor(date: string): TimeSlot[] {
      const day = forecastDayOf(date, now);
      const offered = dayInfo(day)?.hours ?? [];
      return hours.map((h) => ({
        at: utcDateMs(date) + h * 3_600_000,
        label: hourLabel(h),
        unavailable: offered.includes(h) ? undefined : {
          tag: t('maps.hourNotForecast'),
          reason: t('maps.hourNotForecastDetail', {
            hour: hourLabel(h), date: dayDateLabel(day), hours: offered.map(hourLabel).join(', '),
          }),
        },
      }));
    },
  };
}

/** The selected (fcDay, fcHour) as an instant, on the axis's clock reading
 *  (call after `forecastAxis`). */
function forecastSlotAt(): number {
  return utcDateMs(forecastDayIsoDate(fcDay, fcAxisNow)) + fcHour * 3_600_000;
}

/** Snap fcHour into the selected day's hours (09Z isn't offered on the far
 *  day), nearest first. */
function snapForecastHour(): void {
  const hours = dayInfo(fcDay)?.hours ?? [];
  if (hours.length > 0 && !hours.includes(fcHour)) {
    fcHour = hours.reduce((best, h) =>
      Math.abs(h - fcHour) < Math.abs(best - fcHour) ? h : best, hours[0]);
  }
}

/** Grey out per-model buttons the selected day has no data for, and fall back
 *  to the consensus view if the model currently shown isn't one of them. The
 *  map should never present a model's absence as if it were its agreement. */
function applyModelAvailability(): void {
  const group = $('model-picker');
  if (!group) return;
  const models = dayInfo(fcDay)?.models ?? [];
  // No data at all for this day → leave every button as-is rather than
  // greying the whole picker out; the empty-map message covers that case.
  if (models.length === 0) return;
  for (const btn of group.querySelectorAll('button')) {
    const m = (btn as HTMLElement).dataset.model || '';
    if (m === 'worst' || m === 'majority') continue;  // consensus modes always offered
    const has = models.includes(m);
    // Same reasoning as the day picker: NOT the native `disabled` attribute.
    // Blink and WebKit suppress hover and click on disabled elements, so the
    // tooltip below would never fire and the button could not explain itself —
    // leaving the user with a greyed-out ICON and no way to learn that its
    // forecast simply doesn't reach this far. aria-disabled conveys the state
    // to assistive tech without taking the button out of the tab order.
    btn.classList.toggle('unavailable', !has);
    btn.setAttribute('aria-disabled', has ? 'false' : 'true');
    (btn as HTMLElement).title = has
      ? ''
      : t('maps.modelNotAtRange', { model: m.toUpperCase(), date: dayDateLabel(fcDay) });
  }
  if (fcModel !== 'worst' && fcModel !== 'majority' && !models.includes(fcModel)) {
    fcModel = 'worst';
    setActive('model-picker', fcModel, 'model');
  }
}

/** Re-sync the time control and the model picker to the selected day. */
function syncPickersForDay(): void {
  snapForecastHour();
  applyModelAvailability();
  fcStepper?.setAxis(forecastAxis(), forecastSlotAt());
}

/** Offline/error fallback: assume the near days exist so the page still works.
 *  Deliberately conservative — four days, all models — rather than empty, which
 *  would render a page with no day buttons at all. */
function fallbackDayGrid(): DayAvailability[] {
  return [0, 1, 2, 3].map((day) => ({
    day, date: '', available: true,
    hours: [6, 9, 12, 15, 18], models: ['ecmwf', 'gfs', 'icon'],
  }));
}

/** Refresh the grid and snap the selection back into range if the selected day
 *  or hour fell outside it — after a UTC-midnight rollover before the next
 *  model run, or from a hand-edited URL naming an hour the day doesn't offer. */
async function refreshDayAvailability(): Promise<void> {
  let gridIsFallback = false;
  try {
    const { days } = await fetchAvailableDays();
    // A 200 carrying an unexpected shape (stale cache, proxy, version skew) is
    // as useless as a failed request, and must be treated like one: reading
    // `.filter` off a non-array here would throw past this try/catch and take
    // the rest of page init — pickers, first map load — down with it.
    gridIsFallback = !(Array.isArray(days) && days.length > 0);
    dayGrid = gridIsFallback ? fallbackDayGrid() : days;
  } catch {
    gridIsFallback = true;
    dayGrid = fallbackDayGrid();
  }

  const beforeDay = fcDay;
  const beforeHour = fcHour;

  const avail = availableDaysSet();
  // A linked absolute date wins over `fc.day` (#840), resolved once.
  const now = new Date();
  const linked = fcLinkedDate ? resolveLinkedDate(fcLinkedDate, [...avail], now) : null;
  if (linked) {
    fcDay = linked.day;
    // The offline grid is a guess (D+0…D+3), so only "has passed" is a true
    // claim against it; "beyond" / "not forecast yet" would be invented.
    const fallback = gridIsFallback && linked.fallback !== 'past' ? null : linked.fallback;
    setLinkedDateNotice(fcLinkedDate, fallback, forecastDayIsoDate(linked.day, now));
  }
  fcLinkedDate = '';
  if (!avail.has(fcDay)) {
    fcDay = [...avail].sort((a, b) => b - a)[0] ?? 0;
  }
  syncPickersForDay();  // may snap fcHour into the day's grid, and fcModel

  // Snapping on this hydration path must reach the address bar too, or a
  // shared link like ?fc.day=6&fc.hour=9 (09Z isn't offered on the far day)
  // would keep showing an hour the view isn't actually displaying. A linked
  // date always rewrites, so `fc.day` and `fc.date` agree with what's shown.
  if (fcDay !== beforeDay || fcHour !== beforeHour || linked) syncUrl();
}

// --- Data loading ---

function forecastStartHour(): string {
  // Build an ISO 8601 UTC string for the currently-selected (day, hour).
  const now = new Date();
  const dt = new Date(Date.UTC(
    now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() + fcDay,
    fcHour, 0, 0,
  ));
  return dt.toISOString().replace(/\.\d{3}Z$/, 'Z');
}

function panelDefaultModel(): string {
  // Map: forecast tab might be in consensus mode, panel needs a real
  // model. Pick the same model when one is selected, otherwise ECMWF.
  return FORECAST_INDIVIDUAL_MODELS.includes(fcModel) ? fcModel : 'ecmwf';
}

/** Consensus column for the summary card: mirror the map's mode when it's a
 *  consensus mode, else fall back to the conservative 'worst'. */
function panelConsensusMode(): ConsensusMode {
  return isConsensusMode(fcModel) ? fcModel : 'worst';
}

/** Build the card's summary input from data the map already holds — no
 *  network. Returns undefined if the airport isn't in the current map set. */
function summaryFor(icao: string): AirportSummaryInput | undefined {
  const apt: ForecastAirport | undefined = forecastData?.airports.find((a) => a.icao === icao);
  if (!apt || !forecastData) return undefined;
  return {
    airport: apt,
    consensusMode: panelConsensusMode(),
    validTime: new Date(forecastData.forecast_time),
    modelInitTimes: forecastData.model_init_times,
  };
}

/** Set the map's colored metric programmatically (e.g. from a card row
 *  click) and keep the picker + URL + markers in sync. */
function setMetric(metric: ForecastMetric): void {
  if (fcMetric === metric) return;
  fcMetric = metric;
  const metricSel = $('metric-picker') as HTMLSelectElement | null;
  if (metricSel) metricSel.value = metric;
  syncUrl();
  rerender();
}

function openAirportPanel(icao: string, opts: { initialModel?: string; initialView?: ApViewMode } = {}): void {
  const host = $('ap-panel-host') as HTMLElement | null;
  if (!host) return;
  host.style.display = 'flex';
  if (opts.initialView) airportPanelView = opts.initialView;
  if (!airportPanel) {
    airportPanel = new AirportProfilePanel({
      container: host,
      initialModel: opts.initialModel ?? panelDefaultModel(),
      initialView: opts.initialView,
      onClose: () => closeAirportPanel(),
      onModelChange: () => syncUrl(),
      onMetricSelect: (metric) => setMetric(metric),
      onViewChange: (v) => { airportPanelView = v; syncUrl(); },
      onSlotSelect: (sel) => selectForecastSlot(sel.date, sel.hour),
      // Days opens on the map's model when one is picked; on a consensus map
      // it opens on Majority, not Worst (#1158).
      daysDefaultMode: () => (FORECAST_INDIVIDUAL_MODELS.includes(fcModel) ? fcModel : 'majority') as AirportDaysMode,
    });
  } else if (opts.initialModel) {
    airportPanel.setModel(opts.initialModel);
  }
  airportPanelIcao = icao;
  forecastMap?.setHighlightedIcao(icao);
  // A deep link can name a model the selected day has no data for
  // (?fc.day=6&fc.apModel=icon) — constrain before loading, not after.
  airportPanel.setAvailableModels(dayInfo(fcDay)?.models ?? []);
  airportPanel.load({
    icao, startHour: forecastStartHour(), windowH: AIRPORT_PROFILE_WINDOW_H,
    summary: summaryFor(icao),
  });
  syncUrl();
  // The map width changed — let Leaflet re-layout.
  setTimeout(() => forecastMap?.invalidateSize(), 50);
}

/** Move the forecast map to a slot picked in the airport panel's Days view:
 *  same path as the time control (URL, model availability, reload, which
 *  refreshes the open panel). */
function selectForecastSlot(date: string, hour: number): void {
  const day = forecastDayOf(date, fcAxisNow);
  if (!dayInfo(day)?.hours.includes(hour)) return;
  if (day === fcDay && hour === fcHour) return;
  if (day !== fcDay) setLinkedDateNotice(null);
  fcDay = day;
  fcHour = hour;
  fcStepper?.setValue(forecastSlotAt());
  applyModelAvailability();
  syncUrl();
  loadForecast();
}

function closeAirportPanel(): void {
  const host = $('ap-panel-host') as HTMLElement | null;
  if (host) host.style.display = 'none';
  airportPanel?.destroy();
  airportPanel = null;
  airportPanelIcao = null;
  airportPanelView = 'card';
  forecastMap?.setHighlightedIcao(null);
  syncUrl();
  setTimeout(() => forecastMap?.invalidateSize(), 50);
}

/** Reload the open panel after a day/hour change refetches the map data,
 *  so the card reflects the new valid time (and the cross-section rewindows). */
function refreshOpenPanel(): void {
  if (!airportPanel || !airportPanelIcao) return;
  // The day may have moved past a model's horizon (or back inside it).
  airportPanel.setAvailableModels(dayInfo(fcDay)?.models ?? []);
  airportPanel.load({
    icao: airportPanelIcao, startHour: forecastStartHour(), windowH: AIRPORT_PROFILE_WINDOW_H,
    summary: summaryFor(airportPanelIcao),
  });
}

// Bumped per forecast request: the arrows make quick successive loads common,
// and only the last one asked for may land on the map.
let fcLoadToken = 0;

async function loadForecast(): Promise<void> {
  const myToken = ++fcLoadToken;
  showInfo('Loading forecast...', 'map-info');
  try {
    const data = await fetchForecastMap(fcDay, fcHour);
    if (myToken !== fcLoadToken) return;
    forecastData = data;
    if (forecastMap && forecastData) {
      forecastMap.setForecastData(forecastData, fcMetric, fcModel);
      const initTimes = Object.entries(forecastData.model_init_times)
        .map(([m, t]) => `${m.toUpperCase()}: ${new Date(t).toISOString().slice(0, 13)}Z`)
        .join(', ');
      showInfo(`${forecastData.airports.length} airports | Model runs: ${initTimes}`, 'map-info');
      // Refresh the open panel now that fresh data has landed, so the card
      // shows the new valid time's numbers (not the pre-change snapshot).
      refreshOpenPanel();
    }
  } catch (err) {
    if (myToken !== fcLoadToken) return;
    showInfo(`Failed to load forecast: ${err instanceof Error ? err.message : err}`, 'map-info');
  }
}

function rerender(): void {
  if (currentTab === 'forecast' && forecastData && forecastMap) {
    forecastMap.setForecastData(forecastData, fcMetric, fcModel);
  }
}

// --- Control wiring ---

function wireButtonGroup(groupId: string, attr: string, onChange: (value: string) => void): void {
  const group = $(groupId);
  if (!group) return;
  group.addEventListener('click', (e) => {
    const btn = (e.target as HTMLElement).closest('button');
    if (!btn) return;
    const val = btn.dataset[attr];
    if (val == null) return;
    for (const b of group.querySelectorAll('button')) b.classList.remove('active');
    btn.classList.add('active');
    onChange(val);
  });
}

function wireForecastControls(): void {
  // One time control for the (day, hour) grid (#1118). A day or hour the grid
  // doesn't offer stays listed and explains itself when picked, instead of
  // selecting an empty or mislabelled map.
  const timeHost = $('fc-time-control');
  if (timeHost) {
    fcStepper = new TimeStepper(timeHost, {
      idPrefix: 'fc',
      prevTitle: t('maps.stepEarlier'),
      nextTitle: t('maps.stepLater'),
      onChange: (at) => {
        const d = new Date(at);
        const day = forecastDayOf(utcIsoDate(d), fcAxisNow);
        if (day !== fcDay) setLinkedDateNotice(null);
        fcDay = day;
        fcHour = d.getUTCHours();
        // The model buttons depend on the day: the far days carry fewer models.
        applyModelAvailability();
        syncUrl();
        loadForecast();  // refreshes the open panel once fresh data lands
      },
      onUnavailable: (reason) => showInfo(reason),
    });
  }

  // Custom handler rather than wireButtonGroup: now that unavailable models are
  // no longer natively disabled, a click on one must say why instead of
  // selecting a model the day has no data for.
  const modelGroup = $('model-picker');
  modelGroup?.addEventListener('click', (e) => {
    const btn = (e.target as HTMLElement).closest('button');
    if (!btn || btn.dataset.model == null) return;
    const v = btn.dataset.model;
    if (btn.getAttribute('aria-disabled') === 'true') {
      showInfo(t('maps.modelNotAtRange', {
        model: v.toUpperCase(), date: dayDateLabel(fcDay),
      }));
      return;
    }
    for (const b of modelGroup.querySelectorAll('button')) b.classList.remove('active');
    btn.classList.add('active');
    fcModel = v;
    // All mode switches are client-side — per-model data is already in the response
    syncUrl();
    rerender();
    // The open card's consensus column follows the map's mode
    // (panelConsensusMode derives from fcModel) — keep it in lockstep with
    // the markers instead of showing the previous mode's values.
    if (airportPanel && airportPanelIcao) {
      const s = summaryFor(airportPanelIcao);
      if (s) airportPanel.updateSummary(s);
    }
  });

  const metricSel = $('metric-picker') as HTMLSelectElement | null;
  metricSel?.addEventListener('change', () => {
    fcMetric = metricSel.value as ForecastMetric;
    syncUrl();
    rerender();
  });
}

// --- Synoptic tab ---

function currentSnapshot(): HewsonManifestSnapshot | null {
  if (!synManifest || !synInit) return null;
  const list = synManifest.models[synModel] ?? [];
  return list.find((s) => s.init_time === synInit) ?? (is3dOnly(synInit) ? syn3dOnly!.snap : null);
}

/** Whether the picker model's run `init` is kept for the 3D view only (#1142). */
function is3dOnly(init: string | null): boolean {
  return syn3dOnly != null && syn3dOnly.model === synModel && syn3dOnly.snap.init_time === init;
}

function repopulateModelPicker(): void {
  const group = $('syn-model-picker');
  if (!group || !synManifest) return;
  const models = Object.keys(synManifest.models).sort();
  group.innerHTML = '';
  for (const m of models) {
    const btn = document.createElement('button');
    btn.className = 'btn-toggle';
    btn.dataset.model = m;
    if (m === synModel) btn.classList.add('active');
    btn.textContent = m.toUpperCase();
    group.appendChild(btn);
  }
}

/** Valid instant of the shown synoptic step, or null without a run. Kept
 *  across a change of run (init or model), so the map stays on the same time
 *  rather than the same lead (#1118). */
function synopticValidMs(): number | null {
  return synInit ? new Date(synInit).getTime() + synHour * 3_600_000 : null;
}

function repopulateInitPicker(keepValidMs: number | null = null): void {
  const sel = $('syn-init-picker') as HTMLSelectElement | null;
  if (!sel || !synManifest) return;
  // Newest first
  const sorted = [...(synManifest.models[synModel] ?? [])].sort((a, b) => b.init_time_unix - a.init_time_unix);
  const routeSnap = routeRunSnapshot(sorted);
  // Worked out each time, so a 3D-only entry stays only while its route does
  // (a cleared route or another model drops it).
  syn3dOnly = null;
  if (routeSnap && !sorted.includes(routeSnap)) {
    syn3dOnly = { model: synModel, snap: routeSnap };
    sorted.push(routeSnap);
    sorted.sort((a, b) => b.init_time_unix - a.init_time_unix);
  }
  sel.innerHTML = '';
  // No date on it: the model's newest run, but each time's newest chart fronts.
  sel.add(new Option('Latest', ''));
  for (const snap of sorted) {
    const opt = document.createElement('option');
    opt.value = snap.init_time;
    // Compact label: "24 Apr 12Z" — for ERA5 the date can be any year.
    opt.textContent = utcRunLabel(new Date(snap.init_time))
      + (is3dOnly(snap.init_time) ? ' · 3D' : '');
    sel.appendChild(opt);
  }
  // "Latest" follows this model's newest run. So does a chosen run this model
  // doesn't have (since pruned, or another model's): no longer pinned.
  // With a past flight's route, "Latest" is the run its view opens on.
  if (!synInitPinned || !sorted.find((s) => s.init_time === synInit)) {
    synInit = routeSnap?.init_time ?? sorted[0]?.init_time ?? null;
    synInitPinned = false;
  }
  // A past flight's run is named rather than shown as "Latest".
  sel.value = (synInitPinned || routeSnap) && synInit ? synInit : '';
  reconfigureLevelPicker();
  reconfigureHourStepper(keepValidMs);
}

function reconfigureLevelPicker(): void {
  const group = $('syn-level-picker');
  if (!group) return;
  const snap = currentSnapshot();
  const available = new Set(snap?.levels ?? [925, 850, 700]);
  let activeStillValid = false;
  for (const btn of group.querySelectorAll<HTMLButtonElement>('button')) {
    const lvl = parseInt(btn.dataset.level || '0');
    const ok = available.has(lvl);
    btn.disabled = !ok;
    btn.classList.toggle('disabled', !ok);
    if (lvl === synLevel && ok) activeStillValid = true;
  }
  // If the current level isn't in the snapshot, pick the first available.
  if (!activeStillValid && snap) {
    const fallback = snap.levels.includes(850) ? 850 : snap.levels[0];
    if (fallback !== undefined) {
      synLevel = fallback;
      setActive('syn-level-picker', String(synLevel), 'level');
    }
  }
}

/** The run's steps as the time control's axis, grouped by UTC date. Each
 *  option carries its lead ("12Z · +36h"): the valid time is what's picked,
 *  the lead says how far into the run it is. */
function synopticAxis(snap: HewsonManifestSnapshot, min: number, max: number): TimeAxis {
  const initMs = new Date(snap.init_time).getTime();
  const byDate = new Map<string, TimeSlot[]>();
  for (let h = min; h <= max; h += snap.stride_hours) {
    const at = initMs + h * 3_600_000;
    const date = utcIsoDate(new Date(at));
    const slots = byDate.get(date) ?? [];
    slots.push({ at, label: `${utcTimeLabel(new Date(at))} · +${h}h` });
    byDate.set(date, slots);
  }
  const now = new Date();
  return {
    dates: [...byDate.keys()].map((date) => ({ date, label: utcDayOptionLabel(new Date(utcDateMs(date)), now) })),
    slotsFor: (date) => byDate.get(date) ?? [],
  };
}

/** Fit the hour to the selected run and redraw the time control.
 *  `keepValidMs`: the instant to stay on (nearest step) after a change of run;
 *  without it the lead is kept, clamped. */
function reconfigureHourStepper(keepValidMs: number | null = null): void {
  const snap = currentSnapshot();
  if (!snap) {
    synStepper?.setAxis({ dates: [], slotsFor: () => [] }, null);
    return;
  }
  const max = (snap.n_hours - 1) * snap.stride_hours;
  // 3D starts at the first step after +0 h: the model's start has no rain rate
  // yet, so no CBs or precipitation, which reads as a broken view.
  const min = synMode === '3d' && max >= snap.stride_hours ? snap.stride_hours : 0;
  const initMs = new Date(snap.init_time).getTime();
  const nowStep = synHourAuto
    ? synRouteData
      ? nearestStepHour(initMs, departureMs(synRouteData), snap.stride_hours, max)
      : nearestStepToNow(snap, max)
    : null;
  if (nowStep == null) synHourAuto = false;
  const wanted = nowStep ?? (keepValidMs != null ? (keepValidMs - initMs) / 3_600_000 : synHour);
  // Clamp to the run's range, snapped to its stride.
  let h = Math.min(Math.max(wanted, min), max);
  h = Math.round(h / snap.stride_hours) * snap.stride_hours;
  synHour = Math.min(Math.max(h, min), max);
  synStepper?.setAxis(synopticAxis(snap, min, max), initMs + synHour * 3_600_000);
}

/** The run's step nearest the browser's clock, or null when the run does not
 *  cover now (an old run, or now past its last step). The caller clamps it to
 *  the run's first offered step (3D has no +0 h). */
function nearestStepToNow(snap: HewsonManifestSnapshot, max: number): number | null {
  const elapsedH = (Date.now() - new Date(snap.init_time).getTime()) / 3_600_000;
  const step = Math.round(elapsedH / snap.stride_hours) * snap.stride_hours;
  return step >= 0 && step <= max ? step : null;
}

/** The picker's run for a route whose departure the newest Hewson run
 *  (`sorted[0]`) does not reach (#1142): the Hewson snapshot of the kept 3D
 *  run it opens on, or one made from that 3D run (3D only). Null otherwise,
 *  so upcoming flights open as before. */
function routeRunSnapshot(sorted: HewsonManifestSnapshot[]): HewsonManifestSnapshot | null {
  const rr = synRouteRun;
  if (!rr || rr.model !== synModel || !synRouteData) return null;
  const newest = sorted[0];
  const dep = departureMs(synRouteData);
  if (newest) {
    const initMs = new Date(newest.init_time).getTime();
    if (nearestStepHour(initMs, dep, newest.stride_hours, (newest.n_hours - 1) * newest.stride_hours) != null) return null;
  }
  return sorted.find((s) => s.init_time === rr.run.init) ?? snapshotFrom3DRun(rr.run, newest);
}

/** A picker entry for a 3D run the Hewson snapshots no longer have: its init
 *  and step axis; levels and bounds from another snapshot (2D is not drawn
 *  for it). */
function snapshotFrom3DRun(run: Atmos3DRun, like: HewsonManifestSnapshot | undefined): HewsonManifestSnapshot {
  const hours = run.steps.map((s) => s.hour).sort((a, b) => a - b);
  const gaps = hours.slice(1).map((h, i) => h - hours[i]).filter((g) => g > 0);
  const stride = gaps.length ? Math.min(...gaps) : 3;
  const n = Math.floor((hours[hours.length - 1] ?? 0) / stride) + 1;
  const initMs = new Date(run.init).getTime();
  return {
    lat_min: like?.lat_min ?? 35, lat_max: like?.lat_max ?? 72,
    lon_min: like?.lon_min ?? -20, lon_max: like?.lon_max ?? 40,
    n_lat: like?.n_lat ?? 0, n_lon: like?.n_lon ?? 0,
    levels: like?.levels ?? [925, 850, 700],
    init_time: run.init,
    init_time_unix: initMs / 1000,
    stride_hours: stride,
    n_hours: n,
    valid_times: Array.from({ length: n }, (_, i) => new Date(initMs + i * stride * 3_600_000).toISOString().replace('.000Z', 'Z')),
  };
}

/** Find the kept 3D run the route opens on for the picker's model (#1142). */
async function refreshRouteRun(): Promise<void> {
  synRouteRun = null;
  const R = synRouteData;
  if (!R) return;
  const model = synModel;
  try {
    const hit = departureStep(await fetchAtmos3DManifest(API_BASE, atmos3dModel(model)), departureMs(R));
    if (hit && model === synModel && R === synRouteData) synRouteRun = { model, run: hit.run };
  } catch (err) {
    console.warn('3D manifest for the route did not load', err);
  }
}

/** Load the linked flight's route (#1089), then redraw on its departure step. */
async function loadSynopticRoute(): Promise<void> {
  const cut = synRoute.indexOf('/');
  if (cut <= 0) return;
  try {
    synRouteData = await fetchRoute3D(API_BASE, synRoute.slice(0, cut), synRoute.slice(cut + 1));
  } catch (err) {
    console.warn('3D route did not load', err);
    return;
  }
  synRouteApplied = false;
  await refreshRouteRun();
  // A past flight (#1142): "Latest" becomes the kept run it opens on.
  if (synManifest && !synInitPinned) repopulateInitPicker();
  else if (synHourAuto) reconfigureHourStepper();
  if (currentTab === 'synoptic' && synMode === '3d') void show3D();
}

function clearSynopticRoute(): void {
  synRoute = '';
  synRouteData = null;
  synRouteRun = null;
  synRouteApplied = false;
  atmos3dView?.setRoute(null);
  // A past flight's 3D-only run leaves the picker with the route (#1142).
  if (synManifest && syn3dOnly) {
    const before = synInit;
    repopulateInitPicker(synopticValidMs());
    if (synInit !== before) void loadSynoptic();
  }
  syncUrl();
}

async function loadSynoptic(): Promise<void> {
  void applyChartFronts();
  if (synMode === '3d') {
    await show3D();
    return;
  }
  if (!synopticMap) return;
  const info = $('map-info-synoptic');
  if (!synInit) {
    if (info) info.textContent = 'No precomputed snapshot available for this model.';
    synopticMap.clear();
    synActiveGrid = null;
    return;
  }
  if (is3dOnly(synInit)) {
    // A past flight's kept 3D run (#1142): no Hewson grids for it any more.
    if (info) info.textContent = 'This run is kept for the 3D view only: switch to 3D, or pick another run.';
    synopticMap.clear();
    synActiveGrid = null;
    return;
  }

  // Bump the token, invalidating any in-flight fetches.
  const myToken = ++synLoadToken;
  // Tear down stale hover state — no all-metrics for the new (model, init,
  // level, hour) yet, so the tooltip should disable until the background
  // fetch completes.
  synActiveGrid = null;
  synopticMap.setHoverGrid(null);

  if (info) info.textContent = 'Loading…';

  // --- 1. Fast path: single-metric slice (~80 KB) for the canvas overlay.
  let firstSlice;
  try {
    firstSlice = await fetchHewsonSlice({
      model: synModel,
      init: synInit,
      level: synLevel,
      metric: synMetric,
      hour: synHour,
    });
  } catch (err) {
    if (myToken !== synLoadToken) return;
    if (info) info.textContent = `Failed: ${err instanceof Error ? err.message : err}`;
    return;
  }
  if (myToken !== synLoadToken) return;  // user moved on

  synopticMap.setSlice(firstSlice);
  synopticMap.setOpacity(synOpacity);
  if (info) {
    const validDt = new Date(firstSlice.valid_time);
    const validLabel = validDt.toUTCString().slice(0, 22);
    info.textContent = `${synModel.toUpperCase()} ${firstSlice.init_time.slice(0, 13)}Z · valid ${validLabel} (+${synHour} h) · ${firstSlice.level} hPa · loading hover…`;
  }

  // --- 2. Background: all-metrics (~2.3 MB) so the cursor tooltip can read
  //     all six values without round-tripping per mousemove. We don't await —
  //     the canvas is already rendered above; this just enables hover when
  //     it lands. Errors are non-fatal; map remains interactive without hover.
  fetchAllMetricsInBackground(myToken);

  // --- 3. Optional front overlay (calibration). Independent of the canvas;
  //     fetched only when a gate preset is selected.
  loadFronts(myToken);

  // --- 4. Keep the chart basemap (if active) time-matched to the new hour;
  //     the relief ground follows the model.
  if (synBasemap === 'relief') void applyReliefBasemap();
  else if (synBasemap !== 'osm') applyChartBasemap(false);
}

/** Fetch + render the gate-detected front axes for the current
 * (model, init, level, hour, gate), or clear them when the gate is 'off'.
 * Token-guarded so a stale response can't draw fronts for a since-changed
 * selection; failures clear the overlay and leave the grid interactive. */
function loadFronts(myToken: number): void {
  if (!synopticMap) return;
  if (synFrontsGate === 'off' || !synInit) {
    synopticMap.clearFronts();
    return;
  }
  fetchHewsonFronts({
    model: synModel,
    init: synInit,
    level: synLevel,
    hour: synHour,
    gate: synFrontsGate,
  }).then((resp) => {
    if (myToken !== synLoadToken) return;  // stale — selection moved on
    synopticMap?.setFronts(resp.fronts);
  }).catch((err) => {
    if (myToken !== synLoadToken) return;
    console.warn('Hewson fronts fetch failed:', err);
    synopticMap?.clearFronts();
  });
}

/** Draw the chosen source's fronts when one of its charts is within reach of the shown time,
 *  else say where the nearest one is. Never moved between charts. */
async function applyChartFronts(): Promise<void> {
  const my = ++chartFrontToken;
  const draw = (shown: { fronts: ChartFront[]; time: ChartFrontTime; label: string } | null): void => {
    synopticMap?.setChartFronts(shown);
    chartFrontsShown = shown?.fronts ?? [];
    atmos3dView?.setChartFronts(chartFrontsShown);
  };
  const info = $('syn-chartfronts-info');
  // Only the sources this viewer may see (Met Office: admins).
  if (synChartFronts !== 'off' && synChartFronts !== 'dwd') {
    const wanted = synChartFronts;
    const manifest = await ensureChartsManifest();
    if (my !== chartFrontToken) return;
    if (!manifest.sources.some((s) => s.slug === wanted)) {
      synChartFronts = 'off';
      setActive('syn-chartfronts-picker', 'off', 'source');
      syncUrl();
    }
  }
  const source = synChartFronts;
  if (info) info.hidden = source === 'off';
  if (source === 'off') { draw(null); return; }
  const fail = (err: unknown): void => {
    console.warn('Chart fronts failed:', err);
    if (my !== chartFrontToken) return;
    draw(null);
    info?.replaceChildren('Chart fronts did not load.');
  };
  let index: ChartFrontIndex;
  try {
    if (chartFrontIndex?.source !== source || Date.now() - chartFrontIndex.at > CHART_FRONTS_TTL_MS) {
      chartFrontIndex = { source, at: Date.now(), data: fetchChartFrontIndex(source) };
      chartFrontLines.clear();
    }
    index = await chartFrontIndex.data;
  } catch (err) { chartFrontIndex = null; fail(err); return; }
  if (my !== chartFrontToken) return;
  const snap = currentSnapshot();
  const targetMs = hewsonValidMs();
  if (!snap || targetMs == null) { draw(null); info?.replaceChildren(); return; }
  const initMs = new Date(snap.init_time).getTime();
  const lastMs = initMs + (snap.n_hours - 1) * snap.stride_hours * 3_600_000;
  const pick = pickChartFrontTime(
    chartTimesForInit(index.times, source, synInitPinned ? initMs : null), targetMs, [initMs, lastMs]);
  if (!pick?.shown) {
    draw(null);
    renderChartFrontInfo(source, index, pick, null);
    return;
  }
  const key = `${pick.time.run_cycle}/${pick.time.chart_id}`;
  let lines = chartFrontLines.get(key);
  if (!lines) { lines = fetchChartFronts(source, pick.time); chartFrontLines.set(key, lines); }
  try {
    const fronts = await lines;
    if (my !== chartFrontToken) return;
    draw({ fronts, time: pick.time, label: index.label });
    renderChartFrontInfo(source, index, pick, fronts.length);
  } catch (err) { chartFrontLines.delete(key); fail(err); }
}

/** The line under the map: which chart, how far from the shown time, a link to
 *  it and the source's credit; or the nearest chart, with a button to go there. */
function renderChartFrontInfo(
  source: ChartFrontSource, index: ChartFrontIndex, pick: ChartFrontPick | null, drawn: number | null,
): void {
  const el = $('syn-chartfronts-info');
  if (!el) return;
  // With a chosen Init, only that run's charts (and analyses) are offered.
  const ofRun = synInitPinned && synInit
    ? ` from the ${utcRunLabel(new Date(chartRunForInit(source, Date.parse(synInit))))} run` : '';
  if (!pick) { el.replaceChildren(`${index.label} fronts: no chart${ofRun || ' within this model run'}.`); return; }
  const at = new Date(pick.time.valid_time);
  const when = `${utcDayOptionLabel(at, new Date())} ${utcTimeLabel(at)}`;
  if (drawn == null) {
    const go = document.createElement('button');
    go.type = 'button';
    go.className = 'btn-toggle';
    go.textContent = `Go to ${when}`;
    go.addEventListener('click', () => {
      if (!synInit) return;
      synHourAuto = false; // a chosen time, no longer "now"
      reconfigureHourStepper(at.getTime());
      syncUrl();
      loadSynoptic();
    });
    el.replaceChildren(`${index.label} fronts: no chart${ofRun} within ${CHART_FRONT_MAX_GAP_H} h of this time. `, go);
    return;
  }
  const link = document.createElement('a');
  link.href = synopticChartUrl(source, pick.time.run_cycle, pick.time.chart_id);
  link.target = '_blank';
  link.rel = 'noopener';
  link.textContent = 'original chart';
  const credit = document.createElement('span');
  credit.innerHTML = index.attribution_html; // our own server's constant
  el.replaceChildren(
    `${index.label} fronts${drawn ? '' : ' (none on this chart)'}: traced by FlyFun from the ${index.label} ${chartTimeLabel(pick.time)}, `
    + `valid ${when}, ${chartGapLabel(pick.gapH)} · `, link, ' · ', credit, `, modified${index.admin_only ? ' · shown to admins only' : ''}`,
  );
}

/** Fire an /all-metrics fetch in the background and wire its response to
 * synActiveGrid + the hover layer. On success drops the "loading hover…"
 * suffix from the info bar. Stale responses (token mismatch) are silently
 * discarded; failures leave the map interactive without hover. Used by
 * both loadSynoptic() and changeActiveMetric() (which discards the
 * original load's all-metrics by bumping the token). */
function fetchAllMetricsInBackground(myToken: number): void {
  if (!synInit) return;
  fetchHewsonAllMetrics({
    model: synModel,
    init: synInit,
    level: synLevel,
    hour: synHour,
  }).then((grid) => {
    if (myToken !== synLoadToken) return;  // stale response — discard
    synActiveGrid = grid;
    synopticMap?.setHoverGrid(grid);
    const info = $('map-info-synoptic');
    if (info) {
      const validDt = new Date(grid.valid_time);
      const validLabel = validDt.toUTCString().slice(0, 22);
      info.textContent = `${synModel.toUpperCase()} ${grid.init_time.slice(0, 13)}Z · valid ${validLabel} (+${synHour} h) · ${grid.level} hPa`;
    }
  }).catch((err) => {
    if (myToken !== synLoadToken) return;
    console.warn('Hewson all-metrics background fetch failed:', err);
    // Leave the canvas + status as-is; hover just stays disabled.
  });
}

/** Render a different metric using the cached all-metrics grid (no
 * network), or fall back to a single-metric refetch if the cache isn't
 * ready yet (background load still in flight). */
async function changeActiveMetric(): Promise<void> {
  if (!synopticMap) return;

  if (synActiveGrid) {
    const values = synActiveGrid.metrics[synMetric];
    if (!values) {
      // Snapshot is missing this metric (legacy build). Clear the canvas
      // and surface an explicit message — silently returning would leave
      // the picker showing one metric and the map showing another.
      synopticMap.clear();
      const info = $('map-info-synoptic');
      if (info) info.textContent = `Metric "${synMetric}" not available in this snapshot.`;
      return;
    }
    const single = {
      model: synActiveGrid.model,
      init_time: synActiveGrid.init_time,
      valid_time: synActiveGrid.valid_time,
      level: synActiveGrid.level,
      metric: synMetric,
      hour: synActiveGrid.hour,
      stride_hours: synActiveGrid.stride_hours,
      lat: synActiveGrid.lat,
      lon: synActiveGrid.lon,
      values,
    };
    synopticMap.setSlice(single);
    synopticMap.setOpacity(synOpacity);
    return;
  }

  // All-metrics not ready — fast-fetch the single new metric. Bump the
  // token so any in-flight loadSynoptic() fetch (carrying the previous
  // metric for this hour) is discarded when it lands; otherwise it could
  // overwrite the canvas with the wrong metric for the active picker.
  if (!synInit) return;
  const myToken = ++synLoadToken;
  try {
    const slice = await fetchHewsonSlice({
      model: synModel,
      init: synInit,
      level: synLevel,
      metric: synMetric,
      hour: synHour,
    });
    if (myToken !== synLoadToken) return;
    synopticMap.setSlice(slice);
    synopticMap.setOpacity(synOpacity);
  } catch (err) {
    console.warn('Hewson metric refetch failed:', err);
    return;
  }

  // We discarded the in-flight all-metrics from the previous loadSynoptic()
  // by bumping the token; refetch so hover recovers (and the info-bar's
  // "loading hover…" suffix is cleared) without making the user wiggle a
  // control.
  fetchAllMetricsInBackground(myToken);
}

function showSynopticInfo(): void {
  showPopupContent(renderHewsonInfo(synMetric));
}

// -------------------------------------------------------------------------
// Basemap (OSM tiles vs DWD / Met Office chart)
// -------------------------------------------------------------------------

/** Hewson valid time (ms) for the current init + hour, or null if no init. */
function hewsonValidMs(): number | null {
  if (!synInit) return null;
  return new Date(synInit).getTime() + synHour * 3_600_000;
}

/** Lazily fetch the synoptic-charts manifest (sources the user may use). */
async function ensureChartsManifest(): Promise<SynopticChartsManifest> {
  if (synChartsManifest) return synChartsManifest;
  try {
    synChartsManifest = await fetchSynopticChartsManifest();
  } catch (err) {
    console.warn('synoptic charts manifest fetch failed:', err);
    synChartsManifest = { sources: [] };
  }
  return synChartsManifest;
}

/** Rebuild the Base picker: always "Map" (OSM), plus one button per available
 * chart source from the manifest (DWD always; Met Office only when allowed). */
function repopulateBasemapPicker(): void {
  const group = $('syn-basemap-picker');
  if (!group) return;
  const sources = synChartsManifest?.sources ?? [];
  const fronts = $('syn-chartfronts-picker');
  const mo = sources.find((s) => s.slug === 'metoffice');
  if (fronts && mo && !fronts.querySelector('[data-source="metoffice"]')) {
    const btn = document.createElement('button');
    btn.className = 'btn-toggle';
    btn.dataset.source = mo.slug;
    btn.textContent = mo.label;
    btn.classList.toggle('active', synChartFronts === mo.slug);
    fronts.appendChild(btn);
  }
  const buttons: { base: string; label: string }[] = [
    { base: 'osm', label: 'Map' }, { base: 'relief', label: 'Model relief' },
  ];
  for (const s of sources) buttons.push({ base: s.slug, label: s.label });
  // If the active source vanished (e.g. cache evicted), fall back to the
  // default, the relief.
  if (synBasemap !== 'osm' && synBasemap !== 'relief' && !sources.some((s) => s.slug === synBasemap)) {
    synBasemap = 'relief';
    synChartKey = null;
    synChartId = null;
    updateBasemapInfo(null);
    void applyReliefBasemap();
  }
  group.innerHTML = '';
  for (const b of buttons) {
    const btn = document.createElement('button');
    btn.className = 'btn-toggle';
    btn.dataset.base = b.base;
    if (b.base === synBasemap) btn.classList.add('active');
    btn.textContent = b.label;
    group.appendChild(btn);
  }
}

function onBasemapChange(value: string): void {
  synBasemap = value;
  syncUrl();
  if (value === 'osm' || value === 'relief') {
    synChartKey = null;
    synChartId = null;
    updateBasemapInfo(null);
    if (value === 'osm') synopticMap?.setBasemap('osm');
    else void applyReliefBasemap();
    return;
  }
  applyChartBasemap(true);
}

// --- Model relief basemap (#1080) ---

function loadReliefLines(): Promise<Basemap | null> {
  reliefLines ??= fetch(ATMOS3D_BASEMAP)
    .then((r) => { if (!r.ok) throw new Error(`${r.status}`); return r.json(); })
    .then((d) => parseBasemap(d))
    .catch((err) => {
      console.warn('relief basemap: coasts and land did not load', err);
      reliefLines = null; // retried on the next switch
      return null;
    });
  return reliefLines;
}

/** Model ground of the newest 3D run; null (flat ground) when there is none. */
function loadReliefTerrain(model: string): Promise<ReliefTerrain | null> {
  let p = reliefTerrain.get(model);
  if (!p) {
    p = fetch(`${API_BASE}/atmos3d/terrain?model=${encodeURIComponent(model)}`, { credentials: 'include' })
      .then((r) => (r.ok ? r.json() as Promise<TerrainResponse> : null))
      .then((d) => {
        // No run yet (404): not cached, so the next relief draw asks again.
        if (!d) reliefTerrain.delete(model);
        return d ? decodeTerrain(d) : null;
      })
      .catch((err) => {
        console.warn('relief basemap: terrain did not load', err);
        reliefTerrain.delete(model);
        return null;
      });
    reliefTerrain.set(model, p);
  }
  return p;
}

const reliefModelLabel = (model: string): string => (model === 'icon' ? 'ICON-EU' : 'ECMWF');

/** Show (or refresh) the relief basemap for the picker's model and the 3D
 *  view's vertical factor and terrain switch. */
async function applyReliefBasemap(): Promise<void> {
  if (!synopticMap) return;
  const my = ++reliefToken;
  const model = atmos3dModel(synModel);
  const vex = syn3d.vex;
  const terrainOn = syn3d.layers.terrain;
  const [lines, terrain] = await Promise.all([loadReliefLines(), loadReliefTerrain(model)]);
  if (my !== reliefToken || synBasemap !== 'relief' || !synopticMap) return;
  const key = `${model}|${vex}|${terrainOn}|${terrain?.init ?? ''}|${lines ? 1 : 0}`;
  let url = reliefGrounds.get(key);
  if (!url) {
    url = reliefGroundUrl(reliefGroundPixels({ basemap: lines, terrain, vex, terrainOn }));
    reliefGrounds.set(key, url);
    while (reliefGrounds.size > 3) reliefGrounds.delete(reliefGrounds.keys().next().value as string);
  }
  const label = reliefModelLabel(model);
  const attributionHtml = `Relief: ${label} model ground · <a href="https://www.naturalearthdata.com/">Natural Earth</a>`;
  if (synopticMap.reliefGroundShown) {
    if (key !== reliefGroundKey) synopticMap.updateReliefGround(url, attributionHtml);
  } else {
    // From the tile map or a chart: open on the area shown (or a linked
    // view). From the placeholder `init` opened on: keep its exact view.
    const view = reliefLinkView
      || (synopticMap.basemapMode === 'relief' ? synopticMap.exactView() : '');
    synopticMap.setBasemap('relief', {
      groundUrl: url, bounds: frameBounds(WIDE_FRAME), lines, attributionHtml,
    }, view || undefined);
    reliefLinkView = '';
  }
  reliefGroundKey = key;
  const el = $('syn-basemap-info');
  if (el) {
    el.textContent = terrain
      ? `Basemap: model relief, the 3D view's ground (${label} terrain, 0.25°) · coasts Natural Earth 50 m`
      : `Basemap: model relief without terrain (no ${label} 3D run on the server yet) · coasts Natural Earth 50 m`;
  }
  scheduleWarm3D();
}

let warmQueued = false;

/** While relief is shown, load the 3D chunk and the step the switch would draw
 *  when the browser is idle, so the first switch has no pause. */
function scheduleWarm3D(): void {
  if (warmQueued || synBasemap !== 'relief' || synMode !== '2d') return;
  warmQueued = true;
  const run = (): void => {
    warmQueued = false;
    if (synBasemap !== 'relief' || synMode !== '2d' || currentTab !== 'synoptic') return;
    const snap = currentSnapshot();
    // 3D has no +0 h: the switch moves to the first step after it.
    const hour = synHour === 0 && snap ? snap.stride_hours : synHour;
    atmos3dModule ??= import(ATMOS3D_BUNDLE) as Promise<Atmos3DModule>;
    atmos3dModule
      .then((mod) => mod.warm(API_BASE, { model: synModel, init: synInit, hour }))
      .catch((err) => console.debug('3D warm-up failed', err));
    atmos3dModule.catch(() => { atmos3dModule = null; });
  };
  const ric = (window as Window & { requestIdleCallback?: (cb: () => void, o?: { timeout: number }) => number })
    .requestIdleCallback;
  if (ric) ric(run, { timeout: 5000 }); else window.setTimeout(run, 1500);
}

/** (Re)apply the chart basemap for the current source + Hewson valid time.
 * When `forceRebuild` is false and the chart_type (projection) is unchanged,
 * only the image is swapped — cheaper than a full map rebuild. */
function applyChartBasemap(forceRebuild: boolean): void {
  if (!synopticMap || synBasemap === 'osm') return;
  const source = synChartsManifest?.sources.find((s) => s.slug === synBasemap);
  if (!source) {
    // Source no longer available — revert to OSM.
    synBasemap = 'osm';
    setActive('syn-basemap-picker', 'osm', 'base');
    synopticMap.setBasemap('osm');
    updateBasemapInfo(null);
    return;
  }
  const targetMs = hewsonValidMs();
  if (targetMs == null) return;
  const pick = pickChartForValidTime(source, targetMs);
  if (!pick) {
    updateBasemapInfo(null);
    return;
  }
  const key = projectionKeyFor(source.slug, pick.chart.chart_type);
  // A chart with a downscaled copy (the 4.8 MB DWD analysis) shows it first;
  // the map swaps in the full chart once zoomed past the copy's resolution.
  const image = chartImageFor(source, pick.chart);
  if (!forceRebuild && key === synChartKey) {
    if (pick.chart.id !== synChartId) synopticMap.updateChartImage(image);
  } else {
    synopticMap.setBasemap('chart', {
      ...image,
      projection: makeChartProjection(key),
      attributionHtml: source.attribution_html,
    });
  }
  synChartKey = key;
  synChartId = pick.chart.id;
  updateBasemapInfo({ source, chart: pick.chart, gapHours: pick.gapHours });
}

function chartImageFor(source: SynopticChartSource, chart: SynopticChartEntry): ChartImage {
  const full = synopticChartUrl(source.slug, source.run_cycle, chart.id);
  if (!chart.small_width) return { url: full };
  return {
    url: synopticChartUrl(source.slug, source.run_cycle, chart.id, chart.small_width),
    zoomUrl: full,
    previewWidth: chart.small_width,
  };
}

function updateBasemapInfo(
  info: { source: SynopticChartSource; chart: SynopticChartEntry; gapHours: number } | null,
): void {
  const el = $('syn-basemap-info');
  if (!el) return;
  if (!info) { el.textContent = ''; return; }
  const { source, chart, gapHours } = info;
  const offsetLabel = chart.id === 'ana' ? 'analysis' : `+${chart.offset_h} h`;
  const validLabel = chart.valid_time
    ? new Date(chart.valid_time).toUTCString().slice(0, 22)
    : '';
  const gap = gapHours < 0.5
    ? 'matched to Hewson valid time'
    : `${gapHours < 10 ? gapHours.toFixed(1) : gapHours.toFixed(0)} h gap from Hewson valid time`;
  // The chart's own model run when the source records one: DWD forecasts come
  // from an earlier run than the cycle that names the manifest.
  const runLabel = chart.init_time ? `${chart.init_time.slice(0, 13)}Z` : source.run_cycle;
  el.textContent =
    `Basemap: ${source.label} ${offsetLabel} · ${runLabel} run · valid ${validLabel} · ${gap}`;
}

function wireSynopticControls(): void {
  wireButtonGroup('syn-chartfronts-picker', 'source', (v) => {
    synChartFronts = v as typeof synChartFronts;
    syncUrl();
    void applyChartFronts();
  });

  wireButtonGroup('syn-mode-picker', 'mode', (v) => {
    setSynopticMode(v === '3d' ? '3d' : '2d');
    syncUrl();
  });

  wireButtonGroup('syn-model-picker', 'model', (v) => {
    const keep = synopticValidMs();
    synModel = v;
    const redraw = (): void => {
      repopulateInitPicker(keep);
      syncUrl();
      loadSynoptic();
    };
    // A past flight's route (#1142): find this model's kept run first, so
    // the picker is drawn once, on it.
    if (synRouteData) void refreshRouteRun().then(() => { if (synModel === v) redraw(); });
    else redraw();
  });

  const initSel = $('syn-init-picker') as HTMLSelectElement | null;
  initSel?.addEventListener('change', () => {
    const keep = synopticValidMs();
    synInitPinned = initSel.value !== '';
    if (synInitPinned) synInit = initSel.value;
    repopulateInitPicker(keep); // "Latest": finds the newest run
    syncUrl();
    loadSynoptic();
  });

  wireButtonGroup('syn-level-picker', 'level', (v) => {
    synLevel = parseInt(v);
    syncUrl();
    loadSynoptic();
  });

  const metricSel = $('syn-metric-picker') as HTMLSelectElement | null;
  metricSel?.addEventListener('change', () => {
    synMetric = metricSel.value as HewsonMetric;
    syncUrl();
    changeActiveMetric();
  });

  // The run's steps (#1118): one step at a time, 2D and 3D alike.
  const timeHost = $('syn-time-control');
  if (timeHost) {
    synStepper = new TimeStepper(timeHost, {
      idPrefix: 'syn',
      prevTitle: t('maps.stepEarlier'),
      nextTitle: t('maps.stepLater'),
      onChange: (at) => {
        if (!synInit) return;
        synHour = Math.round((at - new Date(synInit).getTime()) / 3_600_000);
        synHourAuto = false;
        syncUrl();
        loadSynoptic();
      },
      onUnavailable: (reason) => {
        const info = $('map-info-synoptic');
        if (info) info.textContent = reason;
      },
    });
  }

  const opSlider = $('syn-opacity-slider') as HTMLInputElement | null;
  const opVal = $('syn-opacity-value');
  opSlider?.addEventListener('input', () => {
    const pct = parseInt(opSlider.value);
    synOpacity = pct / 100;
    if (opVal) opVal.textContent = `${pct}%`;
    synopticMap?.setOpacity(synOpacity);
  });
  // URL on release only: `input` fires per pixel of drag, and Safari throttles
  // history.replaceState (it throws past ~100 calls in 30 s).
  opSlider?.addEventListener('change', () => syncUrl());

  const frontsSel = $('syn-fronts-picker') as HTMLSelectElement | null;
  frontsSel?.addEventListener('change', () => {
    synFrontsGate = frontsSel.value;
    syncUrl();
    // No grid refetch — just (re)load or clear the front overlay for the
    // current selection.
    loadFronts(synLoadToken);
  });

  $('syn-info-btn')?.addEventListener('click', (e) => {
    e.stopPropagation();
    showSynopticInfo();
  });

  wireButtonGroup('syn-basemap-picker', 'base', (v) => {
    onBasemapChange(v);
  });
}

async function initSynopticTab(): Promise<void> {
  // Lazy map init — Leaflet needs the panel visible first.
  if (!synopticMap) {
    const container = $('map-container-synoptic');
    if (container) {
      synopticMap = new SynopticMap(container);
      // Relief (the default) is built straight away, at the linked view, and
      // drawn once its ground and lines are in: never via the tile map.
      synopticMap.init(synBasemap === 'relief' ? { relief: true, view: synViewInit } : undefined);
      synopticMap.bindView(synViewInit, () => syncUrl());
      if (synBasemap === 'relief') {
        reliefLinkView = synViewInit;
        void applyReliefBasemap();
      }
    }
  } else {
    synopticMap.invalidateSize();
  }

  if (!synManifest) {
    const info = $('map-info-synoptic');
    if (info) info.textContent = 'Looking up available snapshots…';
    try {
      synManifest = await fetchHewsonManifest();
    } catch (err) {
      if (info) info.textContent = `Failed to load manifest: ${err instanceof Error ? err.message : err}`;
      // 3D reads /atmos3d, not the Hewson manifest: a 3D link still draws.
      if (synMode === '3d') void show3D();
      return;
    }
    // Pick the first model that has data — fallback if ECMWF isn't precomputed yet
    const modelsWithData = Object.keys(synManifest.models);
    if (modelsWithData.length === 0) {
      if (info) info.textContent = 'No Hewson snapshots on disk yet — run the precompute loop.';
      if (synMode === '3d') void show3D();
      return;
    }
    // A linked model, level, init or hour the manifest no longer has falls
    // back below; the URL must then say what is shown, not what was asked.
    const asked = JSON.stringify(synopticUrlValues());
    if (!modelsWithData.includes(synModel)) synModel = modelsWithData[0];
    repopulateModelPicker();
    repopulateInitPicker();
    if (JSON.stringify(synopticUrlValues()) !== asked) syncUrl();
  }
  // Discover available chart basemaps in the background; the Base picker shows
  // only "Map" until this lands, then gains a button per allowed source.
  ensureChartsManifest().then(repopulateBasemapPicker).catch((err) => {
    console.warn('basemap picker init failed:', err);
  });
  loadSynoptic();
}

/** Synoptic state + controls from the URL. Manifest-dependent values (model,
 *  init, level, hour) are checked when the manifest lands (initSynopticTab). */
function hydrateSynoptic(init: SynopticUrlValues): void {
  synModel = init['syn.model'];
  synInit = init['syn.init'] || null;
  synInitPinned = synInit != null;
  synLevel = init['syn.level'];
  synMetric = init['syn.metric'];
  synHour = Math.max(0, init['syn.hour']);
  // +0 h is the default, so never in a URL: no hour means "now".
  synHourAuto = synHour === 0;
  synOpacity = init['syn.opacity'] / 100;
  synFrontsGate = init['syn.fronts'];
  synChartFronts = init['syn.cfronts'] as typeof synChartFronts;
  setActive('syn-chartfronts-picker', synChartFronts, 'source');
  synViewInit = init['syn.view'];
  synMode = init['syn.mode'];
  synBasemap = init['syn.base'];
  synRoute = init['syn.route'];
  synRouteDipOff = !/(^|,)[-+]?dip(,|$)/.test(init['syn.l3d']);
  syn3d = {
    layers: parseLayerOverrides(init['syn.l3d']),
    wind: init['syn.wind3d'],
    cloudMin: init['syn.cloud3d'],
    vex: init['syn.vex'],
  };
  applySynopticModeChrome();

  setActive('syn-level-picker', String(synLevel), 'level');
  const metricSel = $('syn-metric-picker') as HTMLSelectElement | null;
  if (metricSel) metricSel.value = synMetric;
  const frontsSel = $('syn-fronts-picker') as HTMLSelectElement | null;
  if (frontsSel) frontsSel.value = synFrontsGate;
  const opSlider = $('syn-opacity-slider') as HTMLInputElement | null;
  if (opSlider) opSlider.value = String(init['syn.opacity']);
  const opVal = $('syn-opacity-value');
  if (opVal) opVal.textContent = `${init['syn.opacity']}%`;
}

// --- Synoptic 3D view (#1072) ---

/** Show/hide the 2D map, the 3D container and the 2D-only controls. */
function applySynopticModeChrome(): void {
  const is3d = synMode === '3d';
  setActive('syn-mode-picker', synMode, 'mode');
  $('controls-synoptic')?.classList.toggle('mode-3d', is3d);
  const map2d = $('map-container-synoptic');
  const box3d = $('syn3d-container');
  if (map2d) map2d.hidden = is3d;
  if (box3d) box3d.hidden = !is3d;
  for (const id of ['map-info-synoptic', 'syn-basemap-info']) {
    const e = $(id);
    if (e) e.hidden = is3d;
  }
}

/** Centre offset (b's centre minus a's) and b's width, for handing the view
 *  across the 2D map and the 3D box, which sit at different heights on the
 *  page (the 2D-only controls wrap onto more rows). */
function screenOffset(a: DOMRect | null, b: DOMRect | null): ScreenOffset | undefined {
  if (!a || !b || !(a.width > 0) || !(b.width > 0)) return undefined;
  return {
    dx: b.left + b.width / 2 - (a.left + a.width / 2),
    dy: b.top + b.height / 2 - (a.top + a.height / 2),
    width: b.width,
  };
}

const rectOf = (id: string): DOMRect | null => $(id)?.getBoundingClientRect() ?? null;

// The 3D → 2D return flight is running (#1080): mode clicks wait for it.
let synModeReturning = false;

function setSynopticMode(mode: SynopticMode): void {
  if (mode === synMode || synModeReturning) return;
  const relief = synBasemap === 'relief' && synopticMap?.basemapMode === 'relief';
  // Relief, 3D → 2D: the reverse of the tilt first. Layers fade out but the
  // 2D map's fronts, the ground flattens and the camera flies straight over
  // its target at the 2D map's zoom; then the 2D map takes over.
  if (mode === '2d' && relief && atmos3dView) {
    const box = rectOf('syn3d-container');
    const flight = atmos3dView.returnToAbove(
      synFrontsGate === 'off' ? null : synLevel,
      box && box.width > 0 ? (w) => snapReliefWidthKm(box.width, w) : undefined,
    );
    if (flight) {
      synModeReturning = true;
      setActive('syn-mode-picker', '2d', 'mode'); // feedback while it flies
      const land = (v: GeoView | null): void => {
        synModeReturning = false;
        if (synMode !== '3d') return;
        // The basemap or model may have changed during the flight.
        const still = synBasemap === 'relief' && synopticMap?.basemapMode === 'relief';
        switchSynopticMode('2d', still, still ? v : null);
      };
      flight.then(land, () => land(null));
      return;
    }
  }
  switchSynopticMode(mode, relief, null);
}

/** Swap the 2D map and the 3D view. `back`: the view the 3D camera ended on
 *  (the return flight's), else read from the camera now. */
function switchSynopticMode(mode: SynopticMode, relief: boolean, back: GeoView | null): void {
  // Relief basemap: the camera follows the switch both ways (#1080). Each
  // side is measured while it is shown: the leaving one before the chrome
  // switch, the arriving one after.
  const leaving = relief ? rectOf(mode === '3d' ? 'map-container-synoptic' : 'syn3d-container') : null;
  if (mode === '2d' && relief) back ??= atmos3dView?.cameraView() ?? null;
  synMode = mode;
  applySynopticModeChrome();
  // The steps offered depend on the mode (3D has no +0 h).
  const hourBefore = synHour;
  reconfigureHourStepper();
  if (synHour !== hourBefore) syncUrl();
  if (mode === '3d') {
    const toAbove = relief ? synopticMap?.reliefView(screenOffset(leaving, rectOf('syn3d-container'))) ?? null : null;
    track(EVENTS.SYNOPTIC_3D_OPENED);
    void show3D(toAbove);
  } else {
    atmos3dView?.setActive(false);
    synopticMap?.invalidateSize();
    if (back) synopticMap?.setReliefView(back, screenOffset(rectOf('map-container-synoptic'), leaving));
    void loadSynoptic();
  }
}

/** Load the 3D chunk once and mount the view in its container. */
async function ensureAtmos3DView(): Promise<Atmos3DView | null> {
  if (atmos3dView) return atmos3dView;
  const box = $('syn3d-container');
  if (!box) return null;
  // A load error lives in its own element, so a later retry mounts cleanly.
  box.querySelector('.syn3d-error')?.remove();
  try {
    atmos3dModule ??= import(ATMOS3D_BUNDLE) as Promise<Atmos3DModule>;
    const mod = await atmos3dModule;
    atmos3dView ??= mod.createAtmos3DView(box, {
      apiBase: API_BASE,
      basemapUrl: ATMOS3D_BASEMAP,
      settings: syn3d,
      onSettingsChange: (s) => { syn3d = s; syncUrl(); },
      onRouteClear: clearSynopticRoute,
    });
    return atmos3dView;
  } catch (err) {
    atmos3dModule = null;
    const msg = document.createElement('div');
    msg.className = 'syn3d-error';
    msg.textContent = `The 3D view did not load (${err instanceof Error ? err.message : err}).`;
    box.appendChild(msg);
    return null;
  }
}

/** Draw the 3D scene for the picker's model, init and hour. `fromAbove`: the
 *  2D relief map's view, to open straight above it and tilt. */
async function show3D(fromAbove: GeoView | null = null): Promise<void> {
  if (synMode !== '3d' || currentTab !== 'synoptic') return;
  const view = await ensureAtmos3DView();
  if (!view || synMode !== '3d') return;
  // The 2D map's fronts (its level, unless fronts are off) stay through the
  // hold; the other levels come in with the tilt.
  if (fromAbove) view.enterFromAbove(fromAbove, synFrontsGate === 'off' ? null : synLevel);
  else view.restoreHeights(); // a return flight may have left the scene flat
  view.setActive(true);
  view.setChartFronts(chartFrontsShown);
  if (synRouteData && !synRouteApplied) {
    synRouteApplied = true;
    view.setRoute(synRouteData, { dipOff: synRouteDipOff });
  }
  await view.show({ model: synModel, init: synInit, hour: synHour });
}

// --- Tab switching ---

function switchTab(tab: Tab): void {
  currentTab = tab;
  // Note: syncUrl() is intentionally NOT called here. The init path in
  // main() calls switchTab() to hydrate from a non-default URL, and we
  // don't want that to rewrite the URL with smart-default fcHour before
  // the user has touched anything. The tab-click handler in main()
  // calls syncUrl() explicitly after switchTab() so user-driven tab
  // switches still keep the URL in sync.

  // Tab buttons
  for (const btn of document.querySelectorAll('#tabs .tab-btn')) {
    btn.classList.toggle('active', btn.getAttribute('data-tab') === tab);
  }

  // Panels — use the tab-panel active class
  for (const panel of document.querySelectorAll('.tab-panel')) {
    panel.classList.toggle('active', panel.id === `panel-${tab}`);
  }

  // The "Now" tab refreshes itself every 5 min, but only while it is shown.
  if (tab !== 'now') nowTab?.hide();
  // The 3D scene animates only while it is on screen.
  if (tab !== 'synoptic') atmos3dView?.setActive(false);

  // Load data / init maps as needed
  if (tab === 'forecast') {
    if (!forecastData) loadForecast();
    else rerender();
    setTimeout(() => forecastMap?.invalidateSize(), 100);
  } else if (tab === 'historical') {
    if (!historicalTab) historicalTab = new HistoricalTab(historicalInit(), () => syncUrl());
    void historicalTab.show();
  } else if (tab === 'now') {
    if (!nowTab) nowTab = new NowTab(nowInit(), () => syncUrl());
    void nowTab.show();
  } else if (tab === 'synoptic') {
    setTimeout(() => { initSynopticTab(); }, 50);
  } else if (tab === 'climatology') {
    if (!climatologyTab) climatologyTab = new ClimatologyTab(climatologyInit(), () => syncUrl());
    climatologyTab.show();
  } else if (tab === 'stats') {
    if (!statsLoaded) {
      const frame = $('stats-frame') as HTMLIFrameElement | null;
      if (frame) {
        frame.src = '/verification.html?embed';
        statsLoaded = true;
      }
    }
  }
}

// --- Init ---

async function main(): Promise<void> {
  await initI18n();

  const user = await fetchCurrentUser();
  if (!user) {
    redirectToLogin();
    return;
  }
  renderUserInfo(user, 'maps');
  // Pan-European overview — no single flight, so 'auto' falls back to europe.
  setUnitsPreference(user.units_region);

  // Synoptic Forecast is on by default; a user can hide the tab in
  // Settings → Account → Optional Services. The underlying endpoint only
  // requires authentication.
  const synopticEnabled = user.synoptic_forecast_map_enabled !== false;
  if (!synopticEnabled) {
    document.querySelector('#tabs .tab-btn[data-tab="synoptic"]')?.remove();
    $('panel-synoptic')?.remove();
  }

  // Accuracy Stats embeds the verification page, whose data endpoints are
  // admin-only — hide the tab for everyone else.
  if (!user.is_admin) {
    document.querySelector('#tabs .tab-btn[data-tab="stats"]')?.remove();
    $('panel-stats')?.remove();
  }

  // Init forecast map
  const container = $('map-container');
  if (!container) return;
  forecastMap = new WeatherMap(container);
  forecastMap.init();
  // Left-click / tap is the primary (touch-friendly) way to open the panel;
  // right-click stays wired as a desktop alias.
  forecastMap.setAirportClickHandler((icao) => openAirportPanel(icao));
  forecastMap.setAirportContextHandler((icao) => openAirportPanel(icao));

  // Set up the briefing-style info modal (used by the synoptic tab's (i)).
  initInfoPopup();

  // Wire controls
  wireForecastControls();
  wireSynopticControls();

  // Tab clicks
  $('tabs')?.addEventListener('click', (e) => {
    const btn = (e.target as HTMLElement).closest('.tab-btn') as HTMLElement | null;
    if (!btn) return;
    const tab = btn.getAttribute('data-tab') as Tab;
    if (!tab) return;
    // Track user-driven climatology opens here (not in switchTab) so the
    // URL-hydration path in main() doesn't fire a phantom open on load.
    if (tab === 'climatology') track(EVENTS.CLIMATOLOGY_OPENED);
    switchTab(tab);
    syncUrl();
  });

  // Hydrate from the URL. Anything not in the URL falls back to the
  // module-level default. `fc.hour` gets a smart fallback (nearest sample
  // hour to "now") so the default landing isn't always 12Z.
  const urlParams = new URLSearchParams(window.location.search);
  const init = mapsUrlState.read();
  currentTab  = init.tab;
  // Clamp: the gate above removed the synoptic panel for users who
  // haven't opted in, so a shared `?tab=synoptic` link from an admin
  // would land them on a page where switchTab() strips `active` from
  // every other panel and none gets it back — blank content area. Drop
  // them on the forecast tab instead.
  if (currentTab === 'synoptic' && !synopticEnabled) currentTab = 'forecast';
  if (currentTab === 'stats' && !user.is_admin) currentTab = 'forecast';
  fcDay       = init['fc.day'];
  fcHour      = init['fc.hour'];
  fcLinkedDate = init['fc.date'];
  fcDatePinned = fcLinkedDate !== '';
  fcModel     = init['fc.model'];
  fcMetric    = init['fc.metric'];
  urlInit = init;
  hydrateSynoptic(init);
  if (synRoute) void loadSynopticRoute();
  const fcLeaflet = forecastMap.getLeafletMap();
  if (fcLeaflet) {
    fcView = bindMapView(fcLeaflet, { initial: init['fc.view'], onChange: () => syncUrl() });
  }

  if (!urlParams.has('fc.hour')) {
    const nowHour = new Date().getUTCHours();
    const sampleHours = [6, 9, 12, 15, 18];
    const nearestIdx = sampleHours.reduce((best, h, i) =>
      Math.abs(h - nowHour) < Math.abs(sampleHours[best] - nowHour) ? i : best, 0);
    fcHour = sampleHours[nearestIdx];
  }

  // Reflect hydrated state into the controls (HTML defaults match
  // module defaults; setActive/value-set is a no-op when they match).
  setActive('model-picker', fcModel, 'model');
  const fcMetricSel = $('metric-picker') as HTMLSelectElement | null;
  if (fcMetricSel) fcMetricSel.value = fcMetric;

  // Wire the share button (in the page header). Flashes "Link copied"
  // on success; on mobile the OS share sheet handles it instead.
  const shareBtn = $('share-link-btn') as HTMLButtonElement | null;
  if (shareBtn) {
    shareBtn.title = t('maps.shareLinkTitle');
    shareBtn.querySelector('.share-link-label')!.textContent = t('maps.shareLink');
    shareBtn.addEventListener('click', async () => {
      // Flush current state to the URL before sharing — covers the
      // first-load case where the smart-default fcHour was assigned
      // but no control has been touched yet, so the URL is still bare.
      // A shared view names its date, so it can't drift a day (#840).
      fcDatePinned = true;
      syncUrl();
      const result = await shareCurrentUrl(document.title);
      // 'shared' = OS share sheet handled it (no flash, nothing was copied).
      // 'copied' = clipboard write succeeded — flash the button.
      // false    = fell back to prompt() — user already saw the URL inline.
      if (result !== 'copied') return;
      const label = shareBtn.querySelector('.share-link-label') as HTMLElement;
      const original = label.textContent;
      label.textContent = t('maps.shareLinkCopied');
      shareBtn.disabled = true;
      setTimeout(() => { label.textContent = original; shareBtn.disabled = false; }, 2000);
    });
  }

  // Load initial data for the active tab. If we hydrated to a non-forecast
  // tab from the URL, switchTab() handles its lazy init; the forecast tab
  // is already the default-visible panel so we just kick off the fetch.
  // Resolve day availability first so a hydrated/default day that's beyond
  // the current horizon snaps into range before the initial fetch.
  await refreshDayAvailability();
  if (currentTab === 'forecast') {
    loadForecast();
  } else {
    switchTab(currentTab);
  }

  // Re-open the airport-profile panel if the URL carried one. Defer until
  // after the forecast load triggers a marker render so setHighlightedIcao
  // has a marker to highlight.
  const urlIcao = init['fc.apt'];
  if (urlIcao && currentTab === 'forecast') {
    openAirportPanel(urlIcao, {
      initialModel: init['fc.apModel'],
      initialView: init['fc.apView'] as ApViewMode,
    });
  }
}

main().catch(console.error);
