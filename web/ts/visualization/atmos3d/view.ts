/** Entry of the lazy 3D chunk (`dist/atmos3d.js`, #1072).
 *
 * `maps-main.ts` imports this module only when the Synoptic tab switches to
 * 3D, so 2D users never download three.js. It owns the 3D overlay DOM (layer
 * buttons, stamp, presets, legend, airport tip) inside the container it is
 * given, and follows the tab's picker through `show()`. */

import type { DayAvailability, ForecastMapResponse } from '../../adapters/maps-adapter';
import {
  airportDots, airportTip, nearestMapSlot, responseMatches, type AirportDot,
} from './airports';
import { fmtUtc, legendHtml, runDetailsHtml, stampHtml, type StampInfo } from './legend';
import {
  StepCache, atmos3dModel, chooseStep, fetchAtmos3DManifest, fetchStep, fixtureAirportsUrl, fixtureSource,
  type Atmos3DManifest, type Atmos3DRun, type Atmos3DSource,
} from './loader';
import { parseBasemap, type Basemap } from './ground';
import { Atmos3DScene, type PresetName } from './scene';
import {
  CLOUD_CHOICES, LAYERS, LAYER_LABELS, VEX_CHOICES, WIND_CHOICES, windLabel, type LayerKey, type Scene3DSettings,
} from './state';
import { StepData } from './step-data';
import { SEASONAL_STORAGE_KEY } from './seasonal-path';
import { aircraftText, routeCovered, type Route3D } from './route';
import type { ChartFront } from '../../adapters/chart-fronts-adapter';

export interface PickerState {
  model: string;
  init: string | null;
  hour: number;
}

export interface Atmos3DViewOptions {
  apiBase: string;
  basemapUrl: string;
  settings: Scene3DSettings;
  onSettingsChange: (s: Scene3DSettings) => void;
  /** The route chip's × (#1089): the page drops the route from its state. */
  onRouteClear?: () => void;
  /** Read a static fixture at this URL instead of the API (talks embed):
   *  see `fixtureSource` in loader.ts. */
  fixtureBase?: string;
}

const STYLE_ID = 'a3d-style';

// Snapshot lists (one per 3D model, each refreshed on its own clock) and the
// decoded steps live at module level, so `warm()` can fill them from the 2D
// relief map before the view is mounted (#1080).
const MANIFESTS = new Map<string, { m: Atmos3DManifest; at: number }>();
const STEPS = new StepCache(4);

const manifestKey = (src: string | Atmos3DSource, model: string): string =>
  `${typeof src === 'string' ? '' : src.fixtureBase ?? ''}|${model}`;

async function ensureManifest(src: string | Atmos3DSource, model: string, force = false): Promise<Atmos3DManifest> {
  // Refresh every 10 min: a new run lands twice a day.
  const key = manifestKey(src, model);
  const have = MANIFESTS.get(key);
  if (!force && have && Date.now() - have.at <= 600_000) return have.m;
  const m = await fetchAtmos3DManifest(src, model);
  MANIFESTS.set(key, { m, at: Date.now() });
  return m;
}

/** Fetch and decode the step the picker names, without a view: the 2D relief
 *  map calls it when idle, so the first switch to 3D has no pause. */
export async function warm(apiBase: string, picker: PickerState): Promise<void> {
  const manifest = await ensureManifest(apiBase, atmos3dModel(picker.model));
  const choice = chooseStep(manifest, picker.model, picker.init, picker.hour);
  if (choice.kind === 'none') return;
  const { run, step } = choice;
  await STEPS.get(run, step.hour, () => fetchStep(apiBase, run, step.hour));
}
/** Forecast-map answers kept per page (one per day|hour visited). */
const MAP_CACHE_SIZE = 8;

/** Airport dots and where they came from. `slotMs` is the forecast-map hour
 *  drawn when it is not the scene's valid time (null when it is). */
interface AirportState {
  dots: AirportDot[];
  note: string | null;
  run: string | null;
  slotMs: number | null;
}
const CSS = `
.a3d-root{position:absolute;inset:0;background:#10191e;color:#e9eef1;font:13px/1.45 system-ui,-apple-system,sans-serif;overflow:hidden;border-radius:8px}
.a3d-canvas{display:block;width:100%;height:100%;touch-action:none;cursor:grab}
.a3d-canvas:focus{outline:none}.a3d-canvas:focus-visible{outline:2px solid #ffb400;outline-offset:-2px}
.a3d-hud{position:absolute;left:10px;right:10px;top:8px;pointer-events:none}
.a3d-list{display:flex;flex-wrap:wrap;gap:5px}
.a3d-hud .a3d-toggle{display:none}
.a3d-hud button,.a3d-views button,.a3d-hud select{pointer-events:auto;font:500 12px system-ui,sans-serif;border:1px solid #4b6070;background:rgba(16,25,30,.82);color:#e9eef1;padding:5px 10px;min-height:32px;border-radius:16px;cursor:pointer}
.a3d-hud button[aria-pressed=true]{background:#e9eef1;color:#10191e;border-color:#e9eef1}
.a3d-hud button:focus-visible,.a3d-views button:focus-visible,.a3d-hud select:focus-visible{outline:2px solid #ffb400;outline-offset:2px}
.a3d-views{position:absolute;left:10px;bottom:10px;display:flex;flex-wrap:wrap;gap:5px}
.a3d-views .a3d-zoom{width:32px;padding:0;font-size:18px;line-height:1}
.a3d-stamp{position:absolute;left:10px;top:86px;background:rgba(16,25,30,.78);border:1px solid #2a3a44;padding:4px 10px;border-radius:8px;pointer-events:none;max-width:min(520px,calc(100% - 20px));font-size:12px}
.a3d-stamp:empty{display:none}.a3d-note{color:#ffc46b}
.a3d-route{position:absolute;left:10px;bottom:52px;display:none;align-items:center;gap:8px;background:rgba(16,25,30,.85);border:1px solid #8a6a12;padding:4px 6px 4px 10px;border-radius:8px;font-size:12px;max-width:calc(100% - 20px)}
.a3d-route.on{display:flex}.a3d-route b{color:#ffc21a}.a3d-route button{background:none;border:0;color:#cfd8dd;cursor:pointer;font-size:15px;line-height:1;padding:0 4px}
.a3d-dock{position:absolute;right:10px;bottom:10px;display:flex;flex-direction:column;align-items:flex-end;gap:6px;width:min(390px,calc(100% - 20px));max-height:calc(100% - 140px);pointer-events:none}
.a3d-dock details{pointer-events:auto;max-width:100%;min-height:0;overflow:auto;background:rgba(16,25,30,.9);border:1px solid #2a3a44;border-radius:8px;padding:5px 11px;font-size:12px}
.a3d-dock details[open]{width:100%;box-sizing:border-box}
.a3d-dock summary{cursor:pointer;font-weight:600;font-size:12px}
.a3d-dock li{margin:4px 0}.a3d-dock ul{padding-left:16px;margin:6px 0}.a3d-dock code{color:#cfe3ef}
.a3d-runinfo{flex:none}.a3d-runinfo ul{list-style:none;padding-left:0;color:#c3ced5}
.a3d-sw{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:4px;vertical-align:-1px}
.a3d-msg{position:absolute;left:0;right:0;top:42%;text-align:center;padding:0 24px;color:#cfd8dd}
.a3d-tip{position:absolute;display:none;background:rgba(16,25,30,.94);border:1px solid #4b6070;border-radius:6px;padding:6px 10px;pointer-events:none;max-width:270px}
@media (max-width:700px){.a3d-route{bottom:auto;top:86px;font-size:11px}.a3d-stamp{top:auto;bottom:52px;font-size:11px}
.a3d-dock{display:none;left:10px;right:10px;width:auto;bottom:84px;max-height:55%}.a3d-root.layers-open .a3d-dock{display:flex}
.a3d-hud .a3d-toggle{display:inline-block}.a3d-list{display:none;margin-top:5px}.a3d-hud.open .a3d-list{display:flex}}
`;

function injectStyle(): void {
  if (document.getElementById(STYLE_ID)) return;
  const s = document.createElement('style');
  s.id = STYLE_ID;
  s.textContent = CSS;
  document.head.appendChild(s);
}

function el<K extends keyof HTMLElementTagNameMap>(tag: K, cls: string, parent: HTMLElement): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  e.className = cls;
  parent.appendChild(e);
  return e;
}

const NAV_HELP = `<ul>
<li><b>Rotate:</b> drag (one finger on touch).</li>
<li><b>Move:</b> shift-drag or right-drag; two fingers on touch; arrow keys.</li>
<li><b>Fly to a spot:</b> double-click or double-tap it.</li>
<li><b>Zoom:</b> scroll (towards the pointer), pinch, the + / − buttons or keys.</li>
<li><b>Back to the overview:</b> the Overview button or the 0 key.</li>
<li><b>Airport:</b> tap a dot for ceiling and visibility.</li>
</ul>`;

/** A fold-out in the dock that remembers whether it was left open. */
function foldout(dock: HTMLElement, cls: string, title: string, key: string): HTMLDivElement {
  const d = el('details', cls, dock);
  d.innerHTML = `<summary>${title}</summary>`;
  try { d.open = localStorage.getItem(key) === '1'; } catch { /* storage blocked */ }
  d.addEventListener('toggle', () => {
    try { localStorage.setItem(key, d.open ? '1' : '0'); } catch { /* storage blocked */ }
  });
  return el('div', '', d);
}

async function loadBasemap(url: string): Promise<Basemap | null> {
  try {
    const r = await fetch(url);
    if (!r.ok) { console.warn(`3D basemap: ${r.status}; drawing without coasts and land`); return null; }
    return parseBasemap(await r.json());
  } catch (e) {
    console.warn('3D basemap did not load; drawing without coasts and land', e);
    return null;
  }
}

export class Atmos3DView {
  private readonly root: HTMLDivElement;
  private readonly stamp: HTMLDivElement;
  private readonly views: HTMLDivElement;
  private readonly runInfoBody: HTMLDivElement;
  private readonly legendBody: HTMLDivElement;
  private readonly msg: HTMLDivElement;
  private readonly tip: HTMLDivElement;
  private readonly hud: HTMLDivElement;
  private scene: Atmos3DScene | null = null;
  private readonly cache = STEPS;
  private days: DayAvailability[] | null = null;
  private daysAt = 0;
  private readonly mapCache = new Map<string, Promise<ForecastMapResponse>>();
  private settings: Scene3DSettings;
  private token = 0;
  private current: { S: StepData; run: Atmos3DRun; otherRunNote: string | null } | null = null;
  private airport: AirportState = { dots: [], note: null, run: null, slotMs: null };
  private basemap: Promise<Basemap | null>;
  /** The flight drawn in the scene (#1089); the camera flies to it once. */
  private route: Route3D | null = null;
  private routeFlyPending = false;
  /** The route view turned the pressure dip off: dropping the route turns it back on. */
  private routeTurnedDipOff = false;
  private readonly routeChip: HTMLDivElement;
  /** The seasonal visitor is shown on its days (#1111); the user's switch, kept in localStorage. */
  private seasonalOn = readSeasonalOn();

  constructor(container: HTMLElement, private readonly opts: Atmos3DViewOptions) {
    injectStyle();
    this.settings = { ...opts.settings, layers: { ...opts.settings.layers } };
    this.root = el('div', 'a3d-root', container);
    const canvasHost = el('div', 'a3d-canvas-host', this.root);
    canvasHost.style.cssText = 'position:absolute;inset:0';
    this.hud = el('div', 'a3d-hud', this.root);
    this.stamp = el('div', 'a3d-stamp', this.root);
    this.stamp.textContent = 'Loading 3D…';
    this.views = el('div', 'a3d-views', this.root);
    this.routeChip = el('div', 'a3d-route', this.root);
    const dock = el('div', 'a3d-dock', this.root);
    foldout(dock, 'a3d-help', 'How to move around', 'a3d.fold.help').innerHTML = NAV_HELP;
    this.runInfoBody = foldout(dock, 'a3d-runinfo', 'Run details', 'a3d.fold.run');
    this.legendBody = foldout(dock, 'a3d-legend', 'What each mark is', 'a3d.fold.legend');
    this.msg = el('div', 'a3d-msg', this.root);
    this.tip = el('div', 'a3d-tip', this.root);
    this.renderHud();
    this.legendBody.innerHTML = legendHtml(null, this.settings);
    try {
      this.scene = new Atmos3DScene(canvasHost, this.settings);
      this.scene.onFps = () => this.updateStamp(false);
      this.scene.onTap = (dot, x, y) => this.showTip(dot, x, y);
      this.scene.setSeasonalEnabled(this.seasonalOn);
    } catch (e) {
      console.warn('3D view: WebGL unavailable', e);
      this.setMessage('This browser could not start the 3D view (WebGL is unavailable or disabled).');
    }
    this.basemap = loadBasemap(opts.basemapUrl);
    void this.basemap.then((b) => this.scene?.setBasemap(b));
  }

  // --- controls -------------------------------------------------------------

  private renderHud(): void {
    const s = this.settings;
    const opt = (v: number, text: string, sel: boolean): string =>
      `<option value="${v}"${sel ? ' selected' : ''}>${text}</option>`;
    // On a phone the controls fold behind one "Layers" button.
    this.hud.innerHTML = '<button type="button" class="a3d-toggle" aria-expanded="false">Layers</button><div class="a3d-list">'
      + LAYERS.map((k) =>
      `<button type="button" data-layer="${k}" aria-pressed="${s.layers[k]}">${LAYER_LABELS[k]}</button>`).join('')
      // Seasonal visitor switch (#1111): only on the steps he flies on.
      + `<button type="button" data-seasonal hidden aria-pressed="${this.seasonalOn}" aria-label="Seasonal visitor" title="Seasonal visitor">🎅</button>`
      + `<select data-ctl="wind" aria-label="Wind level">${WIND_CHOICES.map((L) =>
        opt(L, windLabel(L), L === s.wind)).join('')}</select>`
      + `<select data-ctl="cloud" aria-label="Cloud threshold">${CLOUD_CHOICES.map((v) =>
        opt(v, `Cloud ≥ ${v} %`, v === s.cloudMin)).join('')}</select>`
      + `<select data-ctl="vex" aria-label="Vertical exaggeration">${VEX_CHOICES.map((v) =>
        opt(v, `Vertical ×${v}`, v === s.vex)).join('')}</select></div>`;
    this.syncSeasonalButton();
    this.hud.onclick = (e) => {
      const b = (e.target as HTMLElement).closest('button');
      if (b?.classList.contains('a3d-toggle')) {
        const open = this.hud.classList.toggle('open');
        this.root.classList.toggle('layers-open', open);
        b.setAttribute('aria-expanded', String(open));
        return;
      }
      if (b && b.dataset.seasonal !== undefined) {
        this.seasonalOn = !this.seasonalOn;
        try { localStorage.setItem(SEASONAL_STORAGE_KEY, this.seasonalOn ? '1' : '0'); } catch { /* storage blocked */ }
        b.setAttribute('aria-pressed', String(this.seasonalOn));
        this.scene?.setSeasonalEnabled(this.seasonalOn);
        return;
      }
      if (!b?.dataset.layer) return;
      const k = b.dataset.layer as LayerKey;
      this.update({ ...this.settings, layers: { ...this.settings.layers, [k]: !this.settings.layers[k] } });
      b.setAttribute('aria-pressed', String(this.settings.layers[k]));
    };
    this.hud.onchange = (e) => {
      const t = e.target as HTMLSelectElement;
      const v = Number(t.value);
      if (t.dataset.ctl === 'wind') this.update({ ...this.settings, wind: v });
      else if (t.dataset.ctl === 'cloud') this.update({ ...this.settings, cloudMin: v });
      else if (t.dataset.ctl === 'vex') this.update({ ...this.settings, vex: v });
    };
  }

  private update(next: Scene3DSettings): void {
    this.settings = next;
    this.scene?.setSettings(next);
    this.legendBody.innerHTML = legendHtml(this.current?.S.header ?? null, next);
    this.updateStamp();
    this.opts.onSettingsChange(next);
  }

  /** The seasonal switch shows only on a step the visitor flies on. */
  private syncSeasonalButton(): void {
    const b = this.hud.querySelector<HTMLButtonElement>('button[data-seasonal]');
    if (b) b.hidden = !this.scene?.seasonalDay;
  }

  private renderPresets(): void {
    const p = this.scene?.presets() ?? {};
    this.views.innerHTML = '<button type="button" class="a3d-zoom" data-zoom="in" aria-label="Zoom in" title="Zoom in">+</button>'
      + '<button type="button" class="a3d-zoom" data-zoom="out" aria-label="Zoom out" title="Zoom out">−</button>'
      + (Object.keys(p) as PresetName[])
        .map((k) => `<button type="button" data-preset="${k}">${k}</button>`).join('');
    this.views.onclick = (e) => {
      const b = (e.target as HTMLElement).closest('button');
      if (b?.dataset.zoom && this.scene) { this.scene.zoomBy(b.dataset.zoom === 'in' ? 0.75 : 1 / 0.75); return; }
      if (!b?.dataset.preset || !this.scene) return;
      // Recomputed on click: "near the view centre" means the centre now.
      const fresh = this.scene.presets()[b.dataset.preset as PresetName];
      if (fresh) this.scene.fly(fresh);
    };
  }

  private showTip(dot: AirportDot | null, x: number, y: number): void {
    if (!dot) { this.tip.style.display = 'none'; return; }
    this.tip.textContent = airportTip(dot, this.airport.slotMs == null ? null : new Date(this.airport.slotMs).getUTCHours());
    const w = this.root.clientWidth;
    this.tip.style.left = `${Math.min(x + 12, w - 280)}px`;
    this.tip.style.top = `${y + 12}px`;
    this.tip.style.display = 'block';
  }

  private setMessage(text: string): void {
    this.msg.textContent = text;
    this.msg.style.display = text ? 'block' : 'none';
  }

  /** Stamp line and run details; an fps tick (`all` false) only refreshes the
   *  details, so the stamp line is not rebuilt every second. */
  private updateStamp(all = true): void {
    const c = this.current;
    if (!c) return;
    const info: StampInfo = {
      header: c.S.header,
      settings: this.settings,
      otherRunNote: c.otherRunNote,
      airportCount: this.airport.dots.length,
      airportNote: this.settings.layers.airports ? this.airport.note : null,
      airportRun: this.airport.run && this.airport.run !== c.S.header.init ? this.airport.run : null,
      airportSlot: this.settings.layers.airports && this.airport.slotMs != null
        ? new Date(this.airport.slotMs).toISOString() : null,
      puffs: this.scene?.puffCount ?? 0,
      fps: this.scene?.fps || null,
    };
    if (all) this.stamp.innerHTML = stampHtml(info);
    this.runInfoBody.innerHTML = runDetailsHtml(info);
  }

  // --- data -----------------------------------------------------------------

  private ensureManifest(model: string, force = false): Promise<Atmos3DManifest> {
    return ensureManifest(this.src, model, force);
  }

  /** The API, or the fixture the page was given. */
  private get src(): string | Atmos3DSource {
    return this.opts.fixtureBase ? fixtureSource(this.opts.fixtureBase) : this.opts.apiBase;
  }

  private manifestAge(model: string): number {
    const have = MANIFESTS.get(manifestKey(this.src, model));
    return have ? Date.now() - have.at : Infinity;
  }

  private async ensureDays(): Promise<DayAvailability[] | null> {
    if (!this.days || Date.now() - this.daysAt > 600_000) {
      try {
        const r = await fetch(`${this.opts.apiBase}/maps/forecast/days`, { credentials: 'include' });
        this.days = r.ok ? (await r.json()).days : null;
      } catch {
        this.days = null;
      }
      // A failure is retried after a minute, not on every hour scrub.
      this.daysAt = this.days ? Date.now() : Date.now() - 540_000;
    }
    return this.days;
  }

  /** A fixture's saved forecast-map answer for this step, if it has one. */
  private async loadFixtureAirports(base: string, hour: number): Promise<AirportState> {
    const r = await fetch(fixtureAirportsUrl(base, hour), { credentials: 'same-origin' });
    if (!r.ok) return { dots: [], note: 'no airport dots saved for this hour', run: null, slotMs: null };
    const resp = await r.json();
    return { dots: airportDots(resp), note: null, run: resp.model_init_times?.ecmwf ?? null, slotMs: null };
  }

  private async loadAirports(validMs: number, stepHour: number): Promise<AirportState> {
    if (this.opts.fixtureBase) return this.loadFixtureAirports(this.opts.fixtureBase, stepHour);
    const days = await this.ensureDays();
    const slot = nearestMapSlot(validMs, Date.now(), days);
    if (slot.reason !== null) return { dots: [], note: slot.reason, run: null, slotMs: null };
    const { day, hour, slotMs } = slot;
    const k = `${day}|${hour}`;
    let p = this.mapCache.get(k);
    if (!p) {
      p = fetch(`${this.opts.apiBase}/maps/forecast?day=${day}&hour=${hour}`, { credentials: 'include' })
        .then((r) => { if (!r.ok) throw new Error(`Forecast map: ${r.status}`); return r.json(); });
      p.catch(() => this.mapCache.delete(k));
      this.mapCache.set(k, p);
      while (this.mapCache.size > MAP_CACHE_SIZE) this.mapCache.delete(this.mapCache.keys().next().value as string);
    }
    const resp = await p;
    if (!responseMatches(resp, slotMs)) return { dots: [], note: 'the forecast map has no sample at this hour', run: null, slotMs: null };
    return {
      dots: airportDots(resp), note: null, run: resp.model_init_times?.ecmwf ?? null,
      slotMs: slotMs === validMs ? null : slotMs,
    };
  }

  /** Nothing to draw for this picker state: clear the scene and say why. */
  private blank(message: string): void {
    this.current = null;
    this.scene?.clearStep();
    this.syncSeasonalButton();
    this.stamp.textContent = '';
    this.runInfoBody.textContent = '';
    this.views.innerHTML = '';
    this.setMessage(message);
  }

  /** Draw the step the picker names (see `chooseStep`). */
  async show(picker: PickerState, retried = false): Promise<void> {
    const my = ++this.token;
    this.showTip(null, 0, 0);
    this.setMessage('');
    const model = atmos3dModel(picker.model);
    let manifest: Atmos3DManifest;
    try {
      manifest = await this.ensureManifest(model, retried);
    } catch (e) {
      if (my !== this.token) return;
      this.blank(`Could not load the 3D snapshot list (${e instanceof Error ? e.message : e}).`);
      return;
    }
    if (my !== this.token) return;
    let choice = chooseStep(manifest, picker.model, picker.init, picker.hour);
    if (choice.kind === 'none' && !retried && this.manifestAge(model) > 30_000) {
      // A run may have landed since the list was fetched: look once more.
      try { manifest = await this.ensureManifest(model, true); } catch { /* keep the old list */ }
      if (my !== this.token) return;
      choice = chooseStep(manifest, picker.model, picker.init, picker.hour);
    }
    if (choice.kind === 'none') {
      this.blank(choice.reason);
      return;
    }
    const { run, step } = choice;
    if (!this.cache.has(run, step.hour)) this.stamp.textContent = `Loading +${step.hour} h…`;
    let S: StepData;
    try {
      S = new StepData(await this.cache.get(run, step.hour, () => fetchStep(this.src, run, step.hour)));
    } catch (e) {
      if (my !== this.token) return;
      const why = e instanceof Error ? e.message : String(e);
      // A 404 means the run was pruned since the list was fetched: refresh it once.
      if (!retried && / 404$/.test(why)) { void this.show(picker, true); return; }
      this.blank(`Could not load this 3D step (${why}).`);
      return;
    }
    if (my !== this.token) return;
    const validMs = new Date(S.header.valid).getTime();
    // The newest run when none is picked is what the Init picker implies: no note.
    const otherRunNote = choice.sameRun || picker.init == null ? null
      : picker.model === model
        ? `No 3D step for this run at this hour: drawing ${modelLabel(model)} run ${fmtUtc(run.init)} at this valid time.`
        : `3D exists for ECMWF and ICON-EU only: drawing ${modelLabel(model)} run ${fmtUtc(run.init)} at this valid time.`;
    this.current = { S, run, otherRunNote };
    this.airport = { dots: [], note: 'loading', run: null, slotMs: null };
    this.setMessage('');
    this.scene?.setStep(S, []);
    this.syncSeasonalButton();
    this.legendBody.innerHTML = legendHtml(S.header, this.settings);
    this.renderPresets();
    this.renderRouteChip();
    this.flyToRouteOnce();
    this.updateStamp();
    this.prefetch(run, step.hour);
    try {
      const a = await this.loadAirports(validMs, step.hour);
      if (my !== this.token) return;
      this.airport = a;
    } catch (e) {
      if (my !== this.token) return;
      this.airport = { dots: [], note: `the forecast map did not load (${e instanceof Error ? e.message : e})`, run: null, slotMs: null };
    }
    this.scene?.setAirports(this.airport.dots);
    this.updateStamp();
  }

  /** Warm the cache with the neighbouring steps, so scrubbing is quick. */
  private prefetch(run: Atmos3DRun, hour: number): void {
    const i = run.steps.findIndex((s) => s.hour === hour);
    for (const j of [i + 1, i - 1]) {
      const s = run.steps[j];
      if (s && !this.cache.has(run, s.hour)) {
        this.cache.get(run, s.hour, () => fetchStep(this.src, run, s.hour))
          .catch((e) => console.debug('3D prefetch failed', s.hour, e));
      }
    }
  }

  /** Draw a flight's route (#1089), or none. With `dipOff`, the pressure dip
   *  is turned off (the route view's default; the layer button still works).
   *  The camera flies to "Route: side" once the scene has a step. */
  setRoute(R: Route3D | null, opts: { dipOff?: boolean } = {}): void {
    this.route = R;
    this.routeFlyPending = !!R && R.samples.length > 1;
    if (R && opts.dipOff && this.settings.layers.dip) {
      this.routeTurnedDipOff = true;
      this.update({ ...this.settings, layers: { ...this.settings.layers, dip: false } });
      this.renderHud();
    } else if (!R && this.routeTurnedDipOff) {
      // Dropping the route gives back the dip it turned off (#1098 review), so the
      // URL and a reload match the view before the route; a dip the pilot turned
      // off again by hand stays as they left it only while the route is shown.
      this.routeTurnedDipOff = false;
      if (!this.settings.layers.dip) {
        this.update({ ...this.settings, layers: { ...this.settings.layers, dip: true } });
        this.renderHud();
      }
    }
    this.scene?.setRoute(R);
    this.renderPresets();
    this.renderRouteChip();
    this.flyToRouteOnce();
  }

  /** A chart's fronts on the ground, under ours (empty: none). */
  setChartFronts(fronts: readonly ChartFront[]): void {
    this.scene?.setChartFronts(fronts);
  }

  private flyToRouteOnce(): void {
    if (!this.routeFlyPending || !this.scene || !this.current) return;
    const side = this.scene.presets()['Route: side'];
    if (!side) return;
    this.routeFlyPending = false;
    this.scene.fly(side);
  }

  /** "EGTF → LFAT · scene 15:00Z · aircraft at +0:40 ×". */
  private renderRouteChip(): void {
    const R = this.route; const chip = this.routeChip;
    chip.classList.toggle('on', !!R);
    chip.replaceChildren();
    if (!R) return;
    const name = document.createElement('b');
    name.textContent = `${R.origin ?? '?'} → ${R.destination ?? '?'}`;
    const info = document.createElement('span');
    const valid = this.current?.S.header.valid;
    info.textContent = R.samples.length < 2 ? (R.note ?? 'no flight path in this briefing')
      : !routeCovered(R) ? (R.atmos3d_note ?? '3D weather for this flight is no longer available')
      : valid ? `scene ${new Date(valid).toISOString().slice(11, 16)}Z · ${aircraftText(R, new Date(valid).getTime())}` : '';
    chip.append(name, info);
    if (this.opts.onRouteClear) {
      const x = document.createElement('button');
      x.type = 'button';
      x.textContent = '×';
      x.title = 'Remove the route';
      x.setAttribute('aria-label', 'Remove the route');
      x.onclick = () => this.opts.onRouteClear?.();
      chip.append(x);
    }
  }

  /** Open straight above the 2D relief map's view, then tilt (#1080).
   *  `frontLevel`: the level whose fronts the 2D map drew (null: none), kept
   *  through the hold while the other levels come in with the tilt. */
  enterFromAbove(v: { lat: number; lon: number; widthKm: number }, frontLevel: number | null = null): void {
    // Recorded on the root too, so a page test can check the handover without WebGL.
    this.root.dataset.handover = `${v.lat.toFixed(2)},${v.lon.toFixed(2)},${Math.round(v.widthKm)}`;
    this.scene?.startFromAbove(v.lat, v.lon, v.widthKm, frontLevel);
  }

  /** Fly back to straight above the 2D relief map's picture before the switch
   *  to 2D (#1080): see `Atmos3DScene.returnToAbove`. Null without WebGL (the
   *  caller switches at once). */
  returnToAbove(
    frontLevel: number | null, snapWidth?: (widthKm: number) => number,
  ): Promise<{ lat: number; lon: number; widthKm: number }> | null {
    return this.scene?.returnToAbove(frontLevel, snapWidth) ?? null;
  }

  /** Heights and layers back in full after a return flight, for a 3D view
   *  opened any other way than from above (e.g. from the tile map). */
  restoreHeights(): void {
    this.scene?.restoreAfterReturn();
  }

  /** Centre and visible width of the camera, for the 2D map; null without
   *  WebGL. */
  cameraView(): { lat: number; lon: number; widthKm: number } | null {
    return this.scene?.view() ?? null;
  }

  /** The camera as a `cam` string (see camera.ts; the talks embed, #1114);
   *  null without WebGL. */
  camera(): string | null {
    return this.scene?.cameraString() ?? null;
  }

  /** Move the camera to a `cam` string: fly, or jump with `jump` (and always
   *  under reduced motion). Cancels the pending fly to the route. False when
   *  the value is invalid, names a preset this step lacks, or there is no
   *  WebGL. */
  setCamera(cam: string, opts: { jump?: boolean } = {}): boolean {
    if (!this.scene?.setCameraString(cam, !!opts.jump)) return false;
    this.routeFlyPending = false;
    return true;
  }

  /** Run the render loop only while the view is on screen. */
  setActive(on: boolean): void {
    if (on) this.scene?.start(); else this.scene?.stop();
  }

  dispose(): void {
    this.token++;
    this.scene?.dispose();
    this.root.remove();
  }
}

export function createAtmos3DView(container: HTMLElement, opts: Atmos3DViewOptions): Atmos3DView {
  return new Atmos3DView(container, opts);
}

function modelLabel(model: string): string {
  return model === 'icon' ? 'ICON-EU' : 'ECMWF';
}

/** The seasonal visitor's switch (#1111): on unless the user hid him. */
function readSeasonalOn(): boolean {
  try { return localStorage.getItem(SEASONAL_STORAGE_KEY) !== '0'; } catch { return true; }
}
