/** The 3D Synoptic scene: renderer, orbit camera, layers, picking (#1072).
 *
 * Ported from the P0 viewer (look, camera and layers judged good there). A night
 * scene in both site themes. Renders on demand: the loop only draws when the
 * camera moves, a preset flies, or wind ribbons, lightning or falling
 * precipitation animate, and stops entirely
 * while the view is hidden. */

import * as THREE from 'three';
import type { AirportDot } from './airports';
import type { Scene3DSettings } from './state';
import {
  FOV_DEG, OVERVIEW, R_MAX, R_MIN, bilinear, latOf, lonOf, longestFrontNear, lowestLow, orbitPosition, overheadOrbit, px, pz,
  revealFraction, unitsPerMetre, viewWidthKm, type Orbit, type StepData,
} from './step-data';
import { BG, disposeTree, makeTextures, type BuildCtx, type Textures } from './layers/common';
import { buildCentres, buildIsobars, buildPaper, type Basemap } from './layers/paper';
import type { ChartFront } from '../../adapters/chart-fronts-adapter';
import { buildChartFronts } from './layers/chart-fronts';
import { buildFronts } from './layers/fronts';
import { buildCells, buildClouds, tintIcing, type CloudLayer } from './layers/clouds';
import { LightningFx, buildConvection } from './layers/convection';
import { buildAirports, buildSheet } from './layers/surfaces';
import { PrecipFx, buildPrecip } from './layers/precip';
import { WindLayer } from './layers/wind';
import { SeasonalLayer } from './layers/seasonal';
import { buildRoute, routeHeights } from './layers/route';
import { departureMs, routeOrbits, type Route3D } from './route';
import { camOrbit, formatCam, parseCam, type PresetName } from './camera';

const RELIEF_UNITS_PER_HPA = 0.7;
/** Fog of the normal view; eased out while a camera handed over from the 2D
 *  map is far up (#1080), so the overhead frame is not greyed out. */
const FOG_NEAR = 380;
const FOG_FAR = 900;
/** How long the overhead frame holds before tilting, ms. */
const TILT_HOLD_MS = 450;
/** Longest the 3D → 2D return flight may take before the switch goes ahead. */
const RETURN_MAX_MS = 4000;

export type { PresetName };

export class Atmos3DScene {
  readonly canvas: HTMLCanvasElement;
  private readonly renderer: THREE.WebGLRenderer;
  private readonly scene = new THREE.Scene();
  private readonly cam = new THREE.PerspectiveCamera(FOV_DEG, 1, 1, 3000);
  private readonly tex: Textures;
  private readonly wind: WindLayer;
  /** Seasonal visitor on late-December steps (#1111). */
  private readonly seasonal: SeasonalLayer;
  private seasonalOn = true;
  private readonly ro: ResizeObserver;
  private root: THREE.Group | null = null;
  private groups: Partial<Record<string, THREE.Object3D>> = {};
  private clouds: CloudLayer | null = null;
  private cells: THREE.Group | null = null;
  private airportPts: THREE.Points | null = null;
  private S: StepData | null = null;
  private dots: AirportDot[] = [];
  private basemap: Basemap | null = null;
  /** The flight drawn in the scene (#1089), or null. */
  private route: Route3D | null = null;
  /** A chart's fronts on the ground; empty when off or no chart is near this time. */
  private chartFronts: readonly ChartFront[] = [];
  private settings: Scene3DSettings;
  readonly orb: Orbit = { ...OVERVIEW };
  private goal: Orbit | null = null;
  /** Height scale of everything drawn, 0 (flat, as the 2D map) … 1; eased to
   *  `reliefGoal` on the 2D → 3D handover. */
  private relief = 1;
  private reliefGoal = 1;
  /** The handover waits for a drawn step before it tilts. */
  private tiltPending = false;
  private tiltTimer = 0;
  /** The 3D → 2D return flight: resolver and its fallback timer. */
  private returnDone: (() => void) | null = null;
  private returnTimer = 0;
  private dirty = true;
  private running = false;
  private raf = 0;
  private last = 0;
  private frames = 0;
  private fpsT0 = 0;
  fps = 0;
  onFps: ((fps: number) => void) | null = null;
  onTap: ((dot: AirportDot | null, x: number, y: number) => void) | null = null;

  constructor(private readonly host: HTMLElement, settings: Scene3DSettings) {
    this.settings = { ...settings, layers: { ...settings.layers } };
    this.canvas = document.createElement('canvas');
    this.canvas.className = 'a3d-canvas';
    this.canvas.setAttribute('aria-label', 'Rotatable 3D view of one ECMWF forecast step over Europe. '
      + 'Arrow keys move, plus and minus zoom, 0 returns to the overview.');
    this.canvas.tabIndex = 0;
    host.appendChild(this.canvas);
    this.renderer = new THREE.WebGLRenderer({ canvas: this.canvas, antialias: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.scene.background = new THREE.Color(BG);
    this.scene.fog = new THREE.Fog(BG, FOG_NEAR, FOG_FAR);
    this.tex = makeTextures();
    const coarse = window.matchMedia?.('(pointer: coarse)').matches;
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    this.wind = new WindLayer(reduced ? 900 : coarse ? 1200 : 2000);
    this.scene.add(this.wind.mesh);
    this.seasonal = new SeasonalLayer(this.tex, !!reduced);
    this.scene.add(this.seasonal.group, this.seasonal.trailObject);
    this.bindPointer();
    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(host);
    this.resize();
  }

  // --- data ----------------------------------------------------------------

  setBasemap(b: Basemap | null): void {
    this.basemap = b;
    if (this.S) this.build();
  }

  setStep(S: StepData, dots: AirportDot[]): void {
    this.S = S;
    this.dots = dots;
    this.build();
  }

  /** Drop the drawn step (no step for this valid time, or it failed to load):
   *  the scene must never show another hour's weather under the message. */
  clearStep(): void {
    if (this.root) {
      this.scene.remove(this.root);
      disposeTree(this.root, new Set([this.tex.soft, this.tex.disc]));
    }
    this.root = null;
    this.groups = {};
    this.clouds = null;
    this.cells = null;
    this.airportPts = null;
    this.S = null;
    this.dots = [];
    this.wind.mesh.visible = false;
    this.seasonal.set(null, () => 0);
    this.seasonal.setVisible(false);
    this.kick();
  }

  /** Draw (or clear, with null) a flight's route (#1089). */
  setRoute(R: Route3D | null): void {
    this.route = R && R.samples.length > 1 ? R : null;
    if (this.root && this.S) this.replaceGroup('route', () => this.makeRoute());
  }

  /** Draw a chart's fronts on the ground (empty: none). */
  setChartFronts(fronts: readonly ChartFront[]): void {
    this.chartFronts = fronts;
    if (this.root && this.S) this.replaceGroup('chartFronts', () => buildChartFronts(this.ctx(), fronts));
  }

  private makeRoute(): THREE.Object3D {
    const R = this.route; const S = this.S;
    if (!R || !S) return new THREE.Group();
    const orbits = this.routeOrbits();
    const sceneT = (new Date(S.header.valid).getTime() - departureMs(R)) / 1000;
    return buildRoute(this.ctx(), R, sceneT, orbits?.side.r ?? this.orb.r);
  }

  private routeOrbits(): ReturnType<typeof routeOrbits> | null {
    const R = this.route;
    if (!R || !this.S) return null;
    const a = R.samples[0]; const b = R.samples[R.samples.length - 1];
    const { yLo, yHi } = routeHeights(this.ctx(), R);
    const aspect = this.canvas.clientWidth / Math.max(1, this.canvas.clientHeight);
    return routeOrbits(px(a[1]), pz(a[0]), px(b[1]), pz(b[0]), yLo, yHi, aspect || 1.6);
  }

  setAirports(dots: AirportDot[]): void {
    this.dots = dots;
    if (!this.root || !this.S) return;
    this.replaceGroup('airports', () => {
      const a = buildAirports(this.ctx(), dots);
      this.airportPts = a.points;
      return a.group;
    });
  }

  /** The drawn step is one the seasonal visitor flies on (#1111). */
  get seasonalDay(): boolean {
    return this.seasonal.active;
  }

  /** Show or hide the seasonal visitor (the view's switch). */
  setSeasonalEnabled(on: boolean): void {
    this.seasonalOn = on;
    this.applyVisibility();
  }

  /** Cloud cells drawn (a merged puff counts every cell it stands for, #1162). */
  get puffCount(): number {
    return this.clouds?.cellCount ?? 0;
  }

  /** Apply new settings, rebuilding only what they touch. */
  setSettings(next: Scene3DSettings): void {
    const prev = this.settings;
    this.settings = { ...next, layers: { ...next.layers } };
    if (!this.S) return;
    const L = next.layers; const P = prev.layers;
    if (prev.vex !== next.vex || L.terrain !== P.terrain || L.dip !== P.dip) {
      this.build();
      return;
    }
    if (prev.cloudMin !== next.cloudMin) {
      this.replaceGroup('clouds', () => {
        this.clouds = buildClouds(this.ctx());
        return this.clouds.group;
      });
      this.rebuildCells();
    }
    if (L.icing !== P.icing && this.clouds) {
      tintIcing(this.clouds, L.icing);
      this.rebuildCells();
    }
    if (L.cells !== P.cells) this.rebuildCells();
    if (prev.wind !== next.wind) this.resetWind();
    this.applyVisibility();
  }

  private ctx(): BuildCtx {
    const S = this.S!;
    const vs = unitsPerMetre(this.settings.vex);
    const L = this.settings.layers;
    const sheet = (lat: number, lon: number): number => {
      if (!L.dip) return 0;
      const p = S.mslAt(lat, lon);
      return Number.isNaN(p) ? 0 : (p - 1013) * RELIEF_UNITS_PER_HPA;
    };
    const ground = (lat: number, lon: number): number => {
      const z = L.terrain && S.zs ? bilinear(S.zs, S.G, lat, lon) : 0;
      return sheet(lat, lon) + (Number.isNaN(z) ? 0 : Math.max(z, 0)) * vs;
    };
    return {
      S, layers: L, cloudMin: this.settings.cloudMin, vs, sheet, ground,
      Y: (lat, lon, m) => sheet(lat, lon) + m * vs,
      tex: this.tex,
    };
  }

  private build(): void {
    const S = this.S;
    if (!S) return;
    if (this.root) {
      this.scene.remove(this.root);
      disposeTree(this.root, new Set([this.tex.soft, this.tex.disc]));
    }
    this.root = new THREE.Group();
    this.scene.add(this.root);
    this.groups = {};
    this.cells = null;
    const ctx = this.ctx();
    const add = (k: string, o: THREE.Object3D): void => { o.name = k; this.root!.add(o); this.groups[k] = o; };
    add('base', buildPaper(ctx, this.basemap));
    add('isobars', buildIsobars(ctx));
    add('centres', buildCentres(ctx));
    add('fronts', buildFronts(ctx));
    add('chartFronts', buildChartFronts(ctx, this.chartFronts));
    this.clouds = buildClouds(ctx);
    add('clouds', this.clouds.group);
    add('convection', buildConvection(ctx));
    add('freezing', buildSheet(ctx, S.deg0, 0x4fb3e8));
    add('m10', buildSheet(ctx, S.degm10, 0x9a7cf0));
    add('precip', buildPrecip(ctx));
    const ap = buildAirports(ctx, this.dots);
    this.airportPts = ap.points;
    add('airports', ap.group);
    add('route', this.makeRoute());
    this.rebuildCells();
    this.resetWind();
    this.seasonal.set(S, ctx.Y);
    this.applyRelief();
    this.applyVisibility();
    if (this.tiltPending) this.scheduleTilt();
  }

  private replaceGroup(k: string, make: () => THREE.Object3D): void {
    const old = this.groups[k];
    if (old && this.root) {
      this.root.remove(old);
      disposeTree(old, new Set([this.tex.soft, this.tex.disc]));
    }
    const o = make();
    o.name = k;
    this.root?.add(o);
    this.groups[k] = o;
    this.applyVisibility();
  }

  private rebuildCells(): void {
    if (this.cells && this.root) {
      this.root.remove(this.cells);
      disposeTree(this.cells, new Set());
      this.cells = null;
    }
    if (this.settings.layers.cells && this.clouds && this.root) {
      this.cells = buildCells(this.ctx(), this.clouds);
      this.root.add(this.cells);
    }
  }

  private resetWind(): void {
    if (!this.S) return;
    const ctx = this.ctx();
    this.wind.radius = this.orb.r;
    this.wind.set(this.S, this.settings.wind || 850, ctx.Y);
  }

  private applyVisibility(): void {
    this.applyLayerVisibility();
    this.kick();
  }

  /** Layer visibility and handover fades, without asking for a frame (the
   *  render loop calls it while the heights ease in). */
  private applyLayerVisibility(): void {
    const L = this.settings.layers;
    const vis: Record<string, boolean> = {
      base: true, isobars: L.isobars, centres: L.centres, fronts: L.fronts,
      clouds: L.clouds && !L.cells, convection: L.convection, freezing: L.freezing, m10: L.m10,
      precip: L.precip, airports: L.airports,
    };
    // On the handover, a staged layer is drawn only once it starts fading in.
    const shown = (k: string): boolean => revealFraction(k, this.relief) > 0;
    for (const [k, o] of Object.entries(this.groups)) if (o) o.visible = (vis[k] ?? true) && shown(k);
    if (this.cells) this.cells.visible = L.cells && L.clouds && shown('cells');
    this.wind.mesh.visible = this.settings.wind > 0 && this.wind.active && shown('wind');
    // Not while the heights ease in or out (#1080): he flies at full height.
    this.seasonal.setVisible(this.seasonalOn && this.seasonal.active && this.relief >= 1);
    this.applyFades();
  }

  /** Whether some material still carries a handover fade. */
  private faded = false;
  /** The 2D map's front level on the handover (null: fronts off in 2D). */
  private frontKeep: number | null = null;

  /** Scale each staged layer's opacity by its reveal fraction (#1080). At the
   *  end of the reveal every material gets its own opacity back. */
  private applyFades(): void {
    if (this.relief >= 1 && !this.faded) return;
    const layers: [string, THREE.Object3D | null | undefined][] = [
      ...Object.entries(this.groups), ['cells', this.cells], ['wind', this.wind.mesh],
    ];
    for (const [k, o] of layers) {
      if (!o) continue;
      if (k === 'fronts') this.fadeFronts(o);
      else fadeTree(o, revealFraction(k, this.relief));
    }
    this.faded = this.relief < 1;
  }

  /** The 2D map's front level stays as it was on the 2D map; the other
   *  levels, the bands between them and (unless their level is kept) the
   *  symbols come in with the heights. */
  private fadeFronts(g: THREE.Object3D): void {
    const other = revealFraction('frontsOther', this.relief);
    for (const c of g.children) {
      const k = this.frontKeep !== null && c.userData.frontLevel === this.frontKeep ? 1 : other;
      c.visible = k > 0;
      fadeTree(c, k);
    }
  }

  // --- camera ----------------------------------------------------------------

  /** Presets for the current step: Overview always; the others when they exist. */
  presets(): Partial<Record<PresetName, Orbit>> {
    const out: Partial<Record<PresetName, Orbit>> = { Overview: { ...OVERVIEW } };
    const S = this.S;
    if (!S) return out;
    const low = lowestLow(S.header.centres ?? []);
    if (low) out['Lowest low'] = { tx: px(low.lon), ty: 4, tz: pz(low.lat), r: 90, th: 0.35, ph: 1.0 };
    const front = longestFrontNear(S.frontLines(S.header.front_levels?.[0] ?? 925), latOf(this.orb.tz), lonOf(this.orb.tx));
    if (front) out['Longest front near the view centre'] = { tx: px(front.lon), ty: 6, tz: pz(front.lat), r: 85, th: -0.55, ph: 1.12 };
    const ro = this.routeOrbits();
    if (ro) {
      out['Route: side'] = ro.side;
      out['Route: above'] = ro.above;
    }
    return out;
  }

  /** Zoom by a factor (< 1 in, > 1 out), eased like a preset. */
  zoomBy(f: number): void {
    const from = this.goal ?? this.orb;
    this.fly({ ...from, r: Math.min(R_MAX, Math.max(R_MIN, from.r * f)) });
  }

  fly(o: Orbit): void {
    // Turn the short way: th winds freely, so a goal of 350° from 10° would
    // otherwise spin almost a full turn (a deck's wb-embed:camera, or 0).
    const turns = Math.round((this.orb.th - o.th) / (2 * Math.PI));
    this.goal = { ...o, th: o.th + turns * 2 * Math.PI };
    this.kick();
  }

  /** Go to an orbit at once, no flight (a slide opening on its camera). */
  jump(o: Orbit): void {
    window.clearTimeout(this.tiltTimer);
    this.tiltTimer = 0;
    this.tiltPending = false;
    this.goal = null;
    Object.assign(this.orb, o);
    this.kick();
  }

  /** The camera as a `cam` string (camera.ts): where it is going when a
   *  flight runs, so a value read mid-flight is the framing asked for. */
  cameraString(): string {
    return formatCam(this.goal ?? this.orb, this.cam.aspect || 1, this.settings.vex);
  }

  /** Move to a `cam` string (camera.ts): fly there, or jump with `jump` and
   *  always under reduced motion. Presets are the current step's, as the
   *  buttons give them. False, with nothing moved, when the value is not a
   *  camera or names a preset this step does not have. */
  setCameraString(value: string, jump = false): boolean {
    const spec = parseCam(value);
    if (!spec) return false;
    this.resize();
    const o = 'preset' in spec ? this.presets()[spec.preset] : camOrbit(spec, this.cam.aspect || 1, this.settings.vex);
    if (!o) return false;
    if (jump || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) this.jump(o);
    else this.fly(o);
    return true;
  }

  /** Open straight above (lat, lon) showing `widthKm` across, flat (heights
   *  at 0), as the 2D relief map showed it, with only the ground and the 2D
   *  map's fronts (`frontLevel`, null when off); once a step is drawn, tilt to
   *  the usual oblique angle while heights and the other layers ease in (#1080). With reduced motion,
   *  go straight to the end state. */
  startFromAbove(lat: number, lon: number, widthKm: number, frontLevel: number | null = null): void {
    this.resize();
    this.frontKeep = frontLevel;
    const top = overheadOrbit(lat, lon, widthKm, this.cam.aspect || 1);
    window.clearTimeout(this.tiltTimer);
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
      Object.assign(this.orb, top, { th: OVERVIEW.th, ph: OVERVIEW.ph });
      this.goal = null;
      this.tiltPending = false;
      this.relief = this.reliefGoal = 1;
    } else {
      Object.assign(this.orb, top);
      this.goal = null;
      this.relief = this.reliefGoal = 0;
      this.tiltPending = true;
      if (this.root) this.scheduleTilt();
    }
    this.applyRelief();
    this.kick();
  }

  private scheduleTilt(): void {
    this.tiltPending = false;
    window.clearTimeout(this.tiltTimer);
    this.tiltTimer = window.setTimeout(() => this.tilt(), TILT_HOLD_MS);
  }

  private tilt(): void {
    this.tiltTimer = 0;
    this.tiltPending = false;
    this.reliefGoal = 1;
    this.fly({ ...this.orb, th: OVERVIEW.th, ph: OVERVIEW.ph });
  }

  /** The user took over mid-handover: heights come in, no tilt follows. */
  private cancelTilt(): void {
    if (!this.tiltPending && !this.tiltTimer && this.reliefGoal === 1) return;
    window.clearTimeout(this.tiltTimer);
    this.tiltTimer = 0;
    this.tiltPending = false;
    this.reliefGoal = 1;
    this.kick();
  }

  /** The 3D → 2D handover, the reverse of `startFromAbove` (#1080): the
   *  layers fade out (all but the 2D map's fronts, `frontLevel`), the heights
   *  ease flat and the camera flies straight over its target, north up, at the
   *  width `snapWidth` gives (the 2D map's whole zoom level), so the last 3D
   *  frame is the picture the 2D map opens on. Resolves with that view once
   *  there; at once with reduced motion; after `RETURN_MAX_MS` at the latest
   *  (a slow GPU eases per frame). Camera input is ignored meanwhile. */
  returnToAbove(frontLevel: number | null, snapWidth: (widthKm: number) => number = (w) => w):
    Promise<{ lat: number; lon: number; widthKm: number }> {
    window.clearTimeout(this.tiltTimer);
    this.tiltTimer = 0;
    this.tiltPending = false;
    const from = this.view();
    const aspect = this.cam.aspect || 1;
    const top = overheadOrbit(from.lat, from.lon, snapWidth(from.widthKm), aspect);
    const end = { lat: from.lat, lon: from.lon, widthKm: viewWidthKm(top.r, aspect) };
    if (!this.root || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
      return Promise.resolve(end);
    }
    this.frontKeep = frontLevel;
    this.reliefGoal = 0;
    // North up by the shortest turn from wherever the user rotated to.
    const th = 2 * Math.PI * Math.round(this.orb.th / (2 * Math.PI));
    this.fly({ ...top, th });
    return new Promise((resolve) => {
      const done = (): void => {
        window.clearTimeout(this.returnTimer);
        this.returnTimer = 0;
        this.returnDone = null;
        resolve(end);
      };
      this.returnDone = done;
      this.returnTimer = window.setTimeout(done, RETURN_MAX_MS);
    });
  }

  /** Whether the 3D → 2D return flight is running (camera input ignored). */
  get returning(): boolean {
    return this.returnDone !== null;
  }

  /** Heights and layers back in full: a 3D view opened after a return flight
   *  other than from above (it left the scene flat with the layers out). */
  restoreAfterReturn(): void {
    if (this.returnDone) return; // a return flight runs to its end (the switch waits on it)
    this.frontKeep = null;
    this.reliefGoal = 1;
    this.kick();
  }

  /** Centre and visible width at the view target, for the 2D map to show
   *  about the same area. */
  view(): { lat: number; lon: number; widthKm: number } {
    const o = this.goal ?? this.orb;
    return { lat: latOf(o.tz), lon: lonOf(o.tx), widthKm: viewWidthKm(o.r, this.cam.aspect || 1) };
  }

  private applyRelief(): void {
    const k = Math.max(1e-4, this.relief); // a zero scale makes a singular matrix
    if (this.root) this.root.scale.y = k;
    this.wind.mesh.scale.y = k;
    const fog = this.scene.fog as THREE.Fog;
    // Far up and flat: push the fog out with the distance; it returns as the
    // heights come in.
    const far = Math.max(1, this.orb.r * 2.6 * (1 - this.relief));
    fog.near = Math.max(FOG_NEAR, far / 2);
    fog.far = Math.max(FOG_FAR, far);
    // Staged layers follow the heights in (visibility and fades).
    if (this.root) this.applyLayerVisibility();
  }

  private place(): void {
    this.cam.position.set(...orbitPosition(this.orb));
    this.cam.lookAt(this.orb.tx, this.orb.ty, this.orb.tz);
  }

  // --- navigation ------------------------------------------------------------

  /** The ground under a canvas point (paper or wide frame), else the plane at the
   *  view target's height; null when the ray misses both (pointing at the sky). */
  private groundAt(clientX: number, clientY: number): THREE.Vector3 | null {
    const r = this.canvas.getBoundingClientRect();
    const ray = new THREE.Raycaster();
    ray.setFromCamera(new THREE.Vector2(((clientX - r.left) / r.width) * 2 - 1, -((clientY - r.top) / r.height) * 2 + 1), this.cam);
    const base = this.groups.base;
    if (base) {
      const hit = ray.intersectObjects(base.children.filter((o) => (o as THREE.Mesh).isMesh), false)[0];
      if (hit) return hit.point;
    }
    const p = new THREE.Vector3();
    return ray.ray.intersectPlane(new THREE.Plane(new THREE.Vector3(0, 1, 0), -this.orb.ty), p) ? p : null;
  }

  /** Move the view centre by a screen-space offset in pixels (drag the map). */
  private panPixels(dx: number, dy: number, o: Orbit = this.orb): void {
    const s = o.r * 0.0016;
    const c = Math.cos(o.th); const n = Math.sin(o.th);
    o.tx -= (dx * c - dy * n) * s;
    o.tz -= (-dx * n - dy * c) * s;
  }

  /** Zoom by `f` keeping the ground under (clientX, clientY) where it is on screen. */
  private zoomAt(f: number, clientX: number, clientY: number): void {
    const p = this.groundAt(clientX, clientY);
    const r = Math.min(R_MAX, Math.max(R_MIN, this.orb.r * f));
    const k = r / this.orb.r;
    if (p) {
      this.orb.tx = p.x + (this.orb.tx - p.x) * k;
      this.orb.tz = p.z + (this.orb.tz - p.z) * k;
    }
    this.orb.r = r;
  }

  /** Fly to centre the ground at a canvas point, one zoom step closer. */
  flyToPoint(clientX: number, clientY: number): void {
    const p = this.groundAt(clientX, clientY);
    if (!p) return;
    const from = this.goal ?? this.orb;
    this.fly({ ...from, tx: p.x, tz: p.z, ty: Math.min(10, Math.max(0, p.y)), r: Math.max(R_MIN, from.r * 0.6) });
  }

  /** Arrow keys move, + / − zoom, 0 returns to the overview. */
  private onKey(e: KeyboardEvent): void {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    const from = { ...(this.goal ?? this.orb) };
    const step = 60; // pixels of drag per key press
    switch (e.key) {
      case 'ArrowLeft': this.panPixels(step, 0, from); break;
      case 'ArrowRight': this.panPixels(-step, 0, from); break;
      case 'ArrowUp': this.panPixels(0, step, from); break;
      case 'ArrowDown': this.panPixels(0, -step, from); break;
      case '+': case '=': this.zoomBy(0.75); e.preventDefault(); return;
      case '-': case '_': this.zoomBy(1 / 0.75); e.preventDefault(); return;
      case '0': this.fly({ ...OVERVIEW }); e.preventDefault(); return;
      default: return;
    }
    e.preventDefault();
    this.fly(from);
  }

  private bindPointer(): void {
    const cv = this.canvas;
    const ptrs = new Map<number, [number, number]>();
    let pinch = 0;
    let pan = false;
    let downAt: [number, number] | null = null;
    let lastTap: { t: number; x: number; y: number } | null = null;
    cv.addEventListener('contextmenu', (e) => e.preventDefault());
    cv.addEventListener('keydown', (e) => { if (!this.returning) this.onKey(e); });
    cv.addEventListener('pointerdown', (e) => {
      if (this.returning) return; // the camera is flying back to the 2D view
      // Keys work after a click; no focus ring for a pointer focus (Tab still shows it).
      cv.focus({ preventScroll: true, focusVisible: false } as FocusOptions);
      ptrs.set(e.pointerId, [e.clientX, e.clientY]);
      cv.setPointerCapture(e.pointerId);
      this.goal = null;
      this.cancelTilt();
      pan = e.shiftKey || e.button === 2;
      downAt = ptrs.size === 1 ? [e.clientX, e.clientY] : null;
      cv.style.cursor = 'grabbing';
    });
    cv.addEventListener('pointermove', (e) => {
      const p = ptrs.get(e.pointerId);
      if (!p) return;
      const before = ptrs.size === 2 ? centroid(ptrs) : null;
      ptrs.set(e.pointerId, [e.clientX, e.clientY]);
      const dx = e.clientX - p[0];
      const dy = e.clientY - p[1];
      if (ptrs.size === 2) {
        // Pinch zooms; both fingers moving together drag the map.
        const [a, b] = [...ptrs.values()];
        const d = Math.hypot(a[0] - b[0], a[1] - b[1]);
        if (pinch) this.orb.r = Math.min(R_MAX, Math.max(R_MIN, (this.orb.r * pinch) / d));
        pinch = d;
        const after = centroid(ptrs);
        if (before) this.panPixels(after[0] - before[0], after[1] - before[1]);
      } else if (pan) {
        this.panPixels(dx, dy);
      } else {
        this.orb.th -= dx * 0.006;
        this.orb.ph = Math.min(1.5, Math.max(0.12, this.orb.ph - dy * 0.005));
      }
      this.kick();
    });
    const up = (e: PointerEvent): void => {
      ptrs.delete(e.pointerId);
      pinch = 0;
      cv.style.cursor = 'grab';
      if (downAt && e.type === 'pointerup' && Math.hypot(e.clientX - downAt[0], e.clientY - downAt[1]) <= 5) {
        // Two taps close in time and place: fly there. One tap: the airport tip.
        const now = performance.now();
        if (lastTap && now - lastTap.t < 350 && Math.hypot(e.clientX - lastTap.x, e.clientY - lastTap.y) < 30) {
          lastTap = null;
          this.onTap?.(null, 0, 0);
          this.flyToPoint(e.clientX, e.clientY);
        } else {
          lastTap = { t: now, x: e.clientX, y: e.clientY };
          this.tap(e.clientX, e.clientY);
        }
      }
      downAt = null;
    };
    cv.addEventListener('pointerup', up);
    cv.addEventListener('pointercancel', up);
    cv.addEventListener('wheel', (e) => {
      e.preventDefault();
      if (this.returning) return;
      // Proportional to the scroll (a trackpad sends many small deltas), at most 6 % per event.
      const px = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaMode === 2 ? e.deltaY * 400 : e.deltaY;
      const step = Math.max(-0.06, Math.min(0.06, px * 0.0006));
      // Towards the cursor: the ground under it stays put.
      this.zoomAt(1 + step, e.clientX, e.clientY);
      this.goal = null;
      this.kick();
    }, { passive: false });
  }

  private tap(clientX: number, clientY: number): void {
    if (!this.onTap) return;
    const r = this.canvas.getBoundingClientRect();
    const x = clientX - r.left; const y = clientY - r.top;
    if (!this.settings.layers.airports || !this.airportPts) { this.onTap(null, x, y); return; }
    const ray = new THREE.Raycaster();
    ray.params.Points = { threshold: 0.9 };
    ray.setFromCamera(new THREE.Vector2((x / r.width) * 2 - 1, -(y / r.height) * 2 + 1), this.cam);
    const hit = ray.intersectObject(this.airportPts)[0];
    this.onTap(hit?.index != null ? this.dots[hit.index] ?? null : null, x, y);
  }

  private resize(): void {
    const w = this.host.clientWidth; const h = this.host.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false);
    this.cam.aspect = w / h;
    this.cam.updateProjectionMatrix();
    this.kick();
  }

  // --- loop -----------------------------------------------------------------

  start(): void {
    if (this.running) return;
    this.running = true;
    this.last = performance.now();
    this.fpsT0 = this.last;
    this.frames = 0;
    this.kick();
  }

  stop(): void {
    this.running = false;
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = 0;
  }

  /** Something changed: draw the next frame. */
  private kick(): void {
    this.dirty = true;
    if (this.running && !this.raf) this.raf = requestAnimationFrame((t) => this.frame(t));
  }

  /** The convection layer's lightning, when it is shown and has any. */
  private lightning(): LightningFx | null {
    const g = this.groups.convection;
    const fx = g?.userData.fx as LightningFx | undefined;
    return fx?.active && g?.visible ? fx : null;
  }

  /** The falling precipitation (#1099), when it is shown and has drops. */
  private precip(): PrecipFx | null {
    const g = this.groups.precip;
    const fx = g?.userData.fx as PrecipFx | undefined;
    return fx?.active && g?.visible ? fx : null;
  }

  private animating(): boolean {
    return !!this.goal || this.relief !== this.reliefGoal || (!!this.S && this.settings.wind > 0 && this.wind.active)
      || !!this.lightning() || !!this.precip() || (this.seasonal.moving && this.seasonal.group.visible);
  }

  private frame(now: number): void {
    this.raf = 0;
    if (!this.running) return;
    const dt = Math.min(0.05, (now - this.last) / 1000);
    this.last = now;
    if (this.goal) {
      let done = true;
      for (const k of Object.keys(this.goal) as (keyof Orbit)[]) {
        const d = this.goal[k] - this.orb[k];
        if (Math.abs(d) > 1e-3) { this.orb[k] += d * 0.08; done = false; }
      }
      if (done) {
        // Land exactly on the goal (the ease stops within 1e-3), so a camera
        // read back after a flight is the one asked for (#1114).
        Object.assign(this.orb, this.goal);
        this.goal = null;
      }
      this.dirty = true;
    }
    if (this.relief !== this.reliefGoal) {
      const d = this.reliefGoal - this.relief;
      this.relief = Math.abs(d) < 1e-3 ? this.reliefGoal : this.relief + d * 0.08;
      this.applyRelief();
      this.dirty = true;
    }
    if (this.S && this.settings.wind > 0 && this.wind.active) {
      this.wind.radius = this.orb.r;
      this.wind.step(dt);
      this.dirty = true;
    }
    if (this.seasonal.group.visible) {
      this.seasonal.radius = this.orb.r;
      if (this.seasonal.update(dt)) this.dirty = true;
    }
    if (this.lightning()?.update(now)) this.dirty = true;
    if (this.precip()?.update(now)) this.dirty = true;
    // The return flight is over once the camera is there and the ground flat;
    // resolved after this frame is drawn, so the last frame is that picture.
    const arrived = this.returnDone && !this.goal && this.relief === this.reliefGoal;
    if (this.dirty) {
      this.place();
      this.renderer.render(this.scene, this.cam);
      this.dirty = false;
      this.frames++;
    }
    if (arrived) this.returnDone?.();
    if (now - this.fpsT0 > 1000) {
      // Only meaningful while animating; on-demand frames would read low.
      if (this.animating()) {
        this.fps = Math.round((this.frames * 1000) / (now - this.fpsT0));
        this.onFps?.(this.fps);
      }
      this.frames = 0;
      this.fpsT0 = now;
    }
    if (this.animating()) this.raf = requestAnimationFrame((t) => this.frame(t));
  }

  dispose(): void {
    window.clearTimeout(this.tiltTimer);
    // A return flight still running: let the switch it holds go ahead.
    this.returnDone?.();
    window.clearTimeout(this.returnTimer);
    this.stop();
    this.ro.disconnect();
    if (this.root) disposeTree(this.root, new Set());
    this.wind.dispose();
    this.seasonal.dispose();
    this.tex.soft.dispose();
    this.tex.disc.dispose();
    this.renderer.dispose();
    this.canvas.remove();
  }
}

function centroid(ptrs: Map<number, [number, number]>): [number, number] {
  let x = 0; let y = 0;
  for (const [a, b] of ptrs.values()) { x += a; y += b; }
  return [x / ptrs.size, y / ptrs.size];
}

/** Multiply every material's own opacity under `root` by `k` (0 … 1), keeping
 *  the original in `userData` so `k = 1` restores it exactly. Additive glows
 *  (lightning) animate their own opacity each frame and are left alone. */
function fadeTree(root: THREE.Object3D, k: number): void {
  root.traverse((o) => {
    const mat = (o as THREE.Object3D & { material?: THREE.Material | THREE.Material[] }).material;
    if (!mat) return;
    for (const m of Array.isArray(mat) ? mat : [mat]) {
      if (m.blending === THREE.AdditiveBlending) continue;
      const u = m.userData as { fadeOpacity?: number; fadeTransparent?: boolean };
      if (u.fadeOpacity === undefined) {
        if (k >= 1) continue; // never faded: nothing to restore
        u.fadeOpacity = m.opacity;
        u.fadeTransparent = m.transparent;
      }
      const transparent = k < 1 ? true : u.fadeTransparent!;
      if (m.transparent !== transparent) { m.transparent = transparent; m.needsUpdate = true; }
      m.opacity = u.fadeOpacity * k;
      if (k >= 1) { delete u.fadeOpacity; delete u.fadeTransparent; }
    }
  });
}
