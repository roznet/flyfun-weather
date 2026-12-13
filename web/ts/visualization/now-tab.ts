/** "Now" tab (#656) — Europe-wide current conditions on the forecast map page.
 *
 * Layers, each toggleable: the latest METAR as flight-category markers
 * (`/maps/now`), OPERA radar reflectivity and the satellite IR underlay as
 * stamp-keyed tiles (#652), lightning bolts faded by age (#665), the radar cell
 * overlay pushed by the home node (`cells-overlay.ts`, the same renderer as
 * the briefing route map). Cloud tops have no layer of their own: they appear
 * in a cell's details when the home node collects CTTH (a Europe-wide CTTH
 * read on the droplet is out of bounds, see #655).
 *
 * Refreshes every 5 min while the tab and the page are visible. The label is
 * the briefing route map's observed panel (`.map-observed-badge`): collapsed,
 * one chip per drawn layer with its own age; opened, one full line per layer
 * plus the cells legend — the radar and the cell overlay are different frames
 * and never share an "as of".
 */

import * as L from 'leaflet';
import {
  fetchNowAirportCard,
  fetchNowMap,
  type ForecastAirport,
  type ForecastMapResponse,
  type HistoricalAirport,
  type NowMapResponse,
} from '../adapters/maps-adapter';
import { WeatherMap } from './weather-map';
import { CAT_COLORS } from './weather-map-format';
import { fetchObservedFrames, reconcileTiles, tileSpec, type TileSpec } from './route-map/observed-overlay';
import {
  FLASH_TRAIL_MINUTES,
  SATELLITE_SOURCE,
  boxParams,
  chipAge,
  chipText,
  currentFrame,
  fieldChip,
  flashBox,
  drawableFlashes,
  formatBadge,
  frameBadgeField,
  staleBadge,
  staleChip,
  type SummaryChip,
} from './route-map/observed-overlay-geometry';
import { CellsLayer } from './cells-overlay';
import { FlashGlyphLayer } from './flash-glyph-layer';
import { cellsLegendHtml, hhmmZ } from './cells-overlay-core';
import { $, escapeHtml } from '../utils';
import type { AirportObservation } from '../store/types';
import { nowAirportCardHtml } from './observed/airport-card-view';
import { bindMapView, type MapViewBinding } from '../utils/map-view';
import type { UrlStateful } from '../utils/url-state';
import {
  DEFAULT_NOW_LAYERS, NOW_URL_SCHEMA, decodeNowLayers, encodeNowLayers,
  type NowLayer, type NowLayers, type NowUrlValues,
} from './now-url';

export { NOW_LAYERS, type NowLayer } from './now-url';

export const NOW_REFRESH_MS = 5 * 60_000;

/** Whole UTC hours since the epoch: when a held airport card's TAF strip goes stale. */
const utcHour = (): number => Math.floor(Date.now() / 3_600_000);
const TICK_MS = 30_000;
const SHOW_REFRESH_MS = 60_000;
const RADAR_SOURCE = 'opera_dbzh';
const RADAR_OPACITY = 0.75;
const SATELLITE_OPACITY = 0.8;

const STORAGE_KEY = 'wb.now.layers';

interface FlashPoint { lat: number; lon: number; time: string }

function loadLayers(): NowLayers {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) return { ...DEFAULT_NOW_LAYERS, ...(JSON.parse(raw) as Partial<NowLayers>) };
  } catch { /* private mode, blocked storage: defaults */ }
  return { ...DEFAULT_NOW_LAYERS };
}

function saveLayers(layers: NowLayers): void {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(layers)); } catch { /* per-viewer convenience only */ }
}

export class NowTab implements UrlStateful<typeof NOW_URL_SCHEMA> {
  readonly urlSchema = NOW_URL_SCHEMA;
  private map: WeatherMap | null = null;
  private viewBinding: MapViewBinding | null = null;
  private readonly initialView: string;
  private readonly onStateChange: () => void;
  private leaflet: L.Map | null = null;
  private tiles: L.LayerGroup | null = null;
  private flashLayer: FlashGlyphLayer | null = null;
  private cells: CellsLayer | null = null;
  private data: NowMapResponse | null = null;
  private flashes: FlashPoint[] = [];
  private flashNote = '';
  private layers: NowLayers;
  private visible = false;
  private lastRefresh = 0;
  private timer: ReturnType<typeof setInterval> | null = null;
  private moveTimer: ReturnType<typeof setTimeout> | null = null;
  private openIcao: string | null = null;
  /** The tapped airport's card (`/maps/now/airports/{icao}`), per ICAO with
   *  the METAR time it was built on: a newer METAR on refresh refetches it.
   *  `null` = the server has none (404) or it failed: the raw panel stays. */
  private cards = new Map<string, { metarTime: string; hour: number; card: AirportObservation | null }>();
  private cardLoading = new Set<string>();
  private badges: Partial<Record<NowLayer, string>> = {};
  private chips: Partial<Record<NowLayer, SummaryChip | null>> = {};
  private inFlight: Promise<void> | null = null;
  // Lightning refreshes on every pan, so overlapping requests are normal: only
  // the newest one may draw.
  private flashSeq = 0;

  /** `initial` is the URL-hydrated `now.*` slice. A linked layer set wins over
   *  the viewer's saved one but is not saved until they toggle something. */
  constructor(initial: NowUrlValues, onStateChange: () => void) {
    this.layers = decodeNowLayers(initial['now.layers']) ?? loadLayers();
    this.openIcao = initial['now.apt'] || null;
    this.initialView = initial['now.view'];
    this.onStateChange = onStateChange;
  }

  urlValues(): NowUrlValues {
    return {
      'now.layers': encodeNowLayers(this.layers),
      'now.view': this.viewBinding?.current() ?? this.initialView,
      'now.apt': this.openIcao ?? '',
    };
  }

  async show(): Promise<void> {
    this.visible = true;
    if (!this.map) this.init();
    setTimeout(() => this.map?.invalidateSize(), 100);
    // Coming back to the tab: refresh unless it just did, so every badge age
    // is current (listings are cached server- and client-side for a minute).
    if (Date.now() - this.lastRefresh >= SHOW_REFRESH_MS) await this.refresh();
  }

  hide(): void {
    this.visible = false;
  }

  private init(): void {
    const container = $('map-container-now');
    if (!container) return;
    this.map = new WeatherMap(container);
    this.map.init();
    this.map.setAirportClickHandler((icao) => this.openPanel(icao));
    this.leaflet = this.map.getLeafletMap();
    if (!this.leaflet) return;
    // Before the first refresh: lightning is fetched for the box in view.
    this.viewBinding = bindMapView(this.leaflet, { initial: this.initialView, onChange: () => this.onStateChange() });
    this.tiles = L.layerGroup().addTo(this.leaflet);
    this.flashLayer = new FlashGlyphLayer().addTo(this.leaflet);
    this.cells = new CellsLayer(this.leaflet, this.layers.cells);
    this.cells.setShowRain(this.layers.rain);

    const label = $('now-badge');
    if (label) {
      // Clicks on the label must not reach the map underneath.
      L.DomEvent.disableClickPropagation(label);
      L.DomEvent.disableScrollPropagation(label);
    }
    this.wireControls();

    // Lightning follows the viewport (the endpoint takes a box); the rest is
    // Europe-wide already.
    this.leaflet.on('moveend', () => {
      if (this.moveTimer) clearTimeout(this.moveTimer);
      this.moveTimer = setTimeout(() => { void this.refreshFlashes().then(() => this.renderBadge()); }, 400);
    });
    this.timer = setInterval(() => this.tick(), TICK_MS);
    document.addEventListener('visibilitychange', () => this.tick());
  }

  /** Visibility-aware refresh: only while this tab and the page are shown. */
  private tick(): void {
    if (!this.visible || document.visibilityState !== 'visible') return;
    if (Date.now() - this.lastRefresh >= NOW_REFRESH_MS) void this.refresh();
  }

  private wireControls(): void {
    for (const input of document.querySelectorAll<HTMLInputElement>('#controls-now input[data-layer]')) {
      const key = input.dataset.layer as NowLayer;
      input.checked = this.layers[key];
      input.addEventListener('change', () => {
        this.layers[key] = input.checked;
        saveLayers(this.layers);
        this.onStateChange();
        void this.applyLayer(key);
      });
    }
    $('now-refresh')?.addEventListener('click', () => { void this.refresh(); });
    this.syncRainToggle();
  }

  private syncRainToggle(): void {
    const rain = document.querySelector<HTMLInputElement>('#controls-now input[data-layer="rain"]');
    if (rain) rain.disabled = !this.layers.cells;
  }

  private async applyLayer(key: NowLayer): Promise<void> {
    if (key === 'airports') this.renderAirports();
    else if (key === 'radar' || key === 'satellite') {
      await this.refreshTiles();
      // Cells pair with the radar frame; a toggle changes (or clears) it.
      await this.refreshCells();
    }
    else if (key === 'lightning') await this.refreshFlashes();
    else if (key === 'cells' || key === 'rain') {
      this.cells?.setEnabled(this.layers.cells);
      this.cells?.setShowRain(this.layers.rain);
      this.syncRainToggle();
      await this.refreshCells();
    }
    this.renderBadge();
  }

  /** Everything, in the order a pilot looks: airports, radar, cells, lightning. */
  async refresh(): Promise<void> {
    if (!this.leaflet) return;
    // One refresh at a time: the button, the tick and show() can all ask, and
    // two overlapping runs could let a slower, older response win.
    if (this.inFlight) return this.inFlight;
    this.lastRefresh = Date.now();
    this.inFlight = (async () => {
      await Promise.all([this.refreshAirports(), this.refreshTiles()]);
      // Cells pair with the radar frame just drawn, so after the tiles.
      await Promise.all([this.refreshCells(), this.refreshFlashes()]);
      this.renderBadge();
    })().finally(() => { this.inFlight = null; });
    return this.inFlight;
  }

  // --- Airports -----------------------------------------------------------------

  private async refreshAirports(): Promise<void> {
    try {
      this.data = await fetchNowMap();
    } catch (err) {
      this.data = null;
      this.badges.airports = `METAR: failed to load (${err instanceof Error ? err.message : err})`;
      this.chips.airports = { name: 'METAR', status: 'failed', warning: true };
      this.renderAirports();
      return;
    }
    this.renderAirports();
    if (this.openIcao) this.openPanel(this.openIcao);
  }

  /** METAR presented as the per-airport "model", as the historical tab does. */
  private view(): ForecastMapResponse {
    const airports: ForecastAirport[] = [];
    if (this.layers.airports) {
      for (const apt of this.data?.airports ?? []) {
        const metar = apt.observed.metar;
        if (!metar) continue;
        airports.push({ ...apt, models: { metar } } as unknown as ForecastAirport);
      }
    }
    return { forecast_time: this.data?.at ?? '', model_init_times: {}, airports };
  }

  private renderAirports(): void {
    if (!this.map) return;
    const view = this.view();
    this.map.setForecastData(view, 'flight_category', 'metar');
    this.map.setHighlightedIcao(this.openIcao);
    if (!this.layers.airports) {
      this.badges.airports = '';
      this.chips.airports = null;
    } else if (this.data) {
      const m = this.data.sources.metar;
      const maxAge = m.max_age_min ?? 90;
      this.badges.airports = `METAR: latest report per airport (≤${maxAge} min old) · ${view.airports.length} airports · read ${hhmmZ(this.data.at)}`;
      // No chip when loaded: each marker carries its own report time, and the
      // summary line is about how old the imagery is.
      this.chips.airports = null;
    }
  }

  // --- Radar + satellite tiles ----------------------------------------------------

  private radarStamp: string | null = null;

  private async refreshTiles(): Promise<void> {
    if (!this.tiles) return;
    const wanted: TileSpec[] = [];
    const now = new Date();
    const [radar, sat] = await Promise.all([
      this.layers.radar ? fetchObservedFrames(RADAR_SOURCE) : Promise.resolve(null),
      this.layers.satellite ? fetchObservedFrames(SATELLITE_SOURCE) : Promise.resolve(null),
    ]);
    this.radarStamp = null;
    if (this.layers.satellite) {
      const frame = currentFrame(sat);
      if (sat && frame) {
        wanted.push(tileSpec(sat, frame, SATELLITE_OPACITY, 5));
        const field = frameBadgeField(sat, frame, now);
        this.badges.satellite = formatBadge(field);
        this.chips.satellite = fieldChip(SATELLITE_SOURCE, field);
      } else {
        this.badges.satellite = sat ? staleBadge(sat, now) : 'Satellite IR: not available';
        this.chips.satellite = sat ? staleChip(SATELLITE_SOURCE, sat) : { name: 'Sat', status: 'n/a', warning: true };
      }
    } else {
      this.badges.satellite = '';
      this.chips.satellite = null;
    }
    if (this.layers.radar) {
      const frame = currentFrame(radar);
      if (radar && frame) {
        wanted.push(tileSpec(radar, frame, RADAR_OPACITY, 6));
        this.radarStamp = frame.stamp;
        const field = frameBadgeField(radar, frame, now);
        this.badges.radar = formatBadge(field);
        this.chips.radar = fieldChip(RADAR_SOURCE, field);
      } else {
        // Stale or absent: draw nothing rather than an old sky.
        this.badges.radar = radar ? staleBadge(radar, now) : 'Radar: not available';
        this.chips.radar = radar ? staleChip(RADAR_SOURCE, radar) : { name: 'Radar', status: 'n/a', warning: true };
      }
    } else {
      this.badges.radar = '';
      this.chips.radar = null;
    }
    reconcileTiles(this.tiles, wanted);
  }

  // --- Cells --------------------------------------------------------------------------

  private async refreshCells(): Promise<void> {
    if (!this.cells) return;
    if (!this.layers.cells) {
      this.badges.cells = '';
      this.chips.cells = null;
      return;
    }
    // The whole of Europe (no box): the server hands over the stored gzip.
    this.badges.cells = await this.cells.refresh(this.radarStamp, null);
    this.chips.cells = this.cells.chip();
  }

  // --- Lightning ------------------------------------------------------------------------

  private async refreshFlashes(): Promise<void> {
    if (!this.flashLayer || !this.leaflet) return;
    const seq = ++this.flashSeq;
    if (!this.layers.lightning) {
      this.flashLayer.setFlashes([]);
      this.badges.lightning = '';
      this.chips.lightning = null;
      return;
    }
    const b = this.leaflet.getBounds();
    const box = flashBox({ south: b.getSouth(), west: b.getWest(), north: b.getNorth(), east: b.getEast() });
    let flashes: FlashPoint[] = [];
    let note: string;
    let chip: SummaryChip = { name: 'Lightning', status: 'failed', warning: true };
    try {
      const response = await fetch(`/api/observed/flashes?${boxParams(box)}&minutes=${FLASH_TRAIL_MINUTES}`);
      if (!response.ok) {
        note = response.status === 404 ? 'Lightning: not available on this server' : 'Lightning: failed to load';
        if (response.status === 404) chip = { name: 'Lightning', status: 'n/a', warning: true };
      } else {
        const payload = await response.json();
        flashes = (payload.flashes ?? []) as FlashPoint[];
        const newest = payload.newest_valid_time as string | null;
        note = newest
          ? `Lightning ${hhmmZ(newest)} · last ${FLASH_TRAIL_MINUTES} min, faded by age · ${flashes.length} flashes in view`
          : 'Lightning: no current frame';
        const newestMs = newest ? new Date(newest).getTime() : NaN;
        chip = Number.isNaN(newestMs)
          ? { name: 'Lightning', status: 'none', warning: true }
          : { name: 'Lightning', status: chipAge(Math.max(0, (Date.now() - newestMs) / 60000)), warning: false };
      }
    } catch {
      note = 'Lightning: failed to load';
    }
    if (seq !== this.flashSeq) return;  // a newer pan or refresh owns the layer
    this.flashes = flashes;
    this.flashNote = note;
    this.drawFlashes();
    this.badges.lightning = this.flashNote;
    this.chips.lightning = chip;
  }

  private drawFlashes(): void {
    this.flashLayer?.setFlashes(drawableFlashes(this.flashes, Date.now()));
  }

  // --- Badge + panel ------------------------------------------------------------------------

  /** One line of per-layer ages, ⓘ to open the full lines and the cells
   *  legend — the same panel as the briefing route map. The `<details>`
   *  persists across refreshes, so an open panel stays open. */
  private renderBadge(): void {
    const el = $('now-badge');
    if (!el) return;
    const order: NowLayer[] = ['radar', 'cells', 'satellite', 'lightning', 'airports'];
    const lines = order.map((k) => this.badges[k]).filter((s): s is string => !!s);
    const chips = order.map((k) => this.chips[k]).filter((c): c is SummaryChip => !!c);
    if (!lines.length && !chips.length) {
      el.style.display = 'none';
      return;
    }
    el.style.display = '';
    const summary = chips
      .map((c) => `<span class="${c.warning ? 'mob-chip mob-warn' : 'mob-chip'}">${escapeHtml(chipText(c))}</span>`)
      .join('<span class="mob-sep">·</span>');
    const text = lines.join('\n');
    el.title = text;
    el.innerHTML =
      `<summary aria-label="${escapeHtml(text.replace(/\n/g, '. '))}">${summary || 'Now'}<span class="mob-info" aria-hidden="true">ⓘ</span></summary>`
      + `<div class="mob-body">`
      + `<div class="mob-lines">${escapeHtml(text)}</div>`
      + (this.layers.cells ? `<div class="mob-section">${cellsLegendHtml()}</div>` : '')
      + `<div class="mob-note">Observed imagery shows the sky as it was, not as it is: at 120 kt, ten minutes is twenty nautical miles.</div>`
      + `</div>`;
  }

  private openPanel(icao: string): void {
    const host = $('now-panel-host') as HTMLElement | null;
    const apt = this.data?.airports.find((a) => a.icao === icao);
    if (!host || !apt) return;
    // Re-opened on every refresh (and from a link): only a new airport is a
    // state change worth writing.
    const changed = this.openIcao !== icao;
    this.openIcao = icao;
    host.style.display = '';
    const metarTime = apt.observed.metar?.observation_time ?? '';
    const cached = this.cards.get(icao);
    // Held for its METAR and the UTC hour it was built in: the TAF strip
    // starts at the server's "now", so a new hour refetches it.
    const fresh = cached && cached.metarTime === metarTime && cached.hour === utcHour() ? cached : null;
    host.innerHTML = this.panelHtml(apt, fresh ? fresh.card : undefined);
    host.querySelector('.hist-panel-close')?.addEventListener('click', () => this.closePanel());
    this.map?.setHighlightedIcao(icao);
    if (changed) this.onStateChange();
    setTimeout(() => this.map?.invalidateSize(), 50);
    if (!fresh && metarTime) void this.loadCard(icao, metarTime);
  }

  private async loadCard(icao: string, metarTime: string): Promise<void> {
    const key = `${icao}@${metarTime}`;
    if (this.cardLoading.has(key)) return;
    this.cardLoading.add(key);
    let card: AirportObservation | null;
    try {
      card = await fetchNowAirportCard(icao);
    } catch (err) {
      // A transient failure is not "no card": cache nothing, so the next
      // open (tap or refresh) retries. The raw METAR panel stays meanwhile.
      console.warn('Now airport card failed', icao, err);
      this.cardLoading.delete(key);
      if (this.openIcao === icao) this.renderPanelNoRetry(icao);
      return;
    }
    this.cardLoading.delete(key);
    // A slow response for an older METAR must not replace a newer card.
    const held = this.cards.get(icao);
    if (held && held.metarTime > metarTime) return;
    this.cards.set(icao, { metarTime, hour: utcHour(), card });
    if (this.openIcao === icao) this.openPanel(icao);
  }

  /** The raw panel without the loading note, after a failed card fetch
   *  (no refetch loop: the next tap or refresh retries). */
  private renderPanelNoRetry(icao: string): void {
    const host = $('now-panel-host') as HTMLElement | null;
    const apt = this.data?.airports.find((a) => a.icao === icao);
    if (!host || !apt) return;
    host.innerHTML = this.panelHtml(apt, null);
    host.querySelector('.hist-panel-close')?.addEventListener('click', () => this.closePanel());
  }

  private closePanel(): void {
    const host = $('now-panel-host') as HTMLElement | null;
    if (host) { host.style.display = 'none'; host.innerHTML = ''; }
    this.openIcao = null;
    this.map?.setHighlightedIcao(null);
    this.onStateChange();
    setTimeout(() => this.map?.invalidateSize(), 50);
  }

  /** `card`: the airport card once loaded; `undefined` while loading, `null`
   *  when there is none (the raw METAR alone, as before). */
  private panelHtml(apt: HistoricalAirport, card?: AirportObservation | null): string {
    const metar = apt.observed.metar;
    const cat = metar?.flight_category;
    const color = cat ? CAT_COLORS[cat] ?? '#888' : '#888';
    const when = metar
      ? `${hhmmZ(metar.observation_time)} · ${Math.round(metar.age_min)} min old${metar.report_type === 'SPECI' ? ' · SPECI' : ''}`
      : 'no METAR in the last 90 min';
    return `
      <div class="hist-panel">
        <div class="ap-panel-header">
          ${card ? '<strong>Current conditions</strong>' : `<strong>${escapeHtml(apt.icao)}</strong>
          <span class="hist-cat" style="background:${color}">${escapeHtml(cat ?? '—')}</span>`}
          <button class="hist-panel-close" aria-label="Close">✕</button>
        </div>
        <div class="hist-panel-body">
          ${card ? this.cardHtml(card) : `
          <div class="hist-muted">Observed ${escapeHtml(when)}${card === undefined ? ' · loading…' : ''}</div>
          ${metar?.raw ? `<div class="hist-raw-label">METAR</div><pre class="hist-raw">${escapeHtml(metar.raw)}</pre>` : ''}`}
        </div>
      </div>`;
  }

  /** The card, then the raw reports folded below it. */
  private cardHtml(card: AirportObservation): string {
    const raw = [
      card.metar_raw ? `<div class="hist-raw-label">METAR</div><pre class="hist-raw">${escapeHtml(card.metar_raw)}</pre>` : '',
      card.taf_raw ? `<div class="hist-raw-label">TAF</div><pre class="hist-raw">${escapeHtml(card.taf_raw)}</pre>` : '',
    ].join('');
    return nowAirportCardHtml(card)
      + (raw ? `<details class="now-raw" data-testid="now-raw"><summary>Raw METAR / TAF</summary>${raw}</details>` : '');
  }
}
