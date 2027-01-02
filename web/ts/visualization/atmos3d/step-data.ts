/** Decoded step → the fields the scene reads, plus the pure geometry helpers
 *  (sampling, contours, projection, presets). No three.js: unit-tested in node. */

import type { A3DHeader, A3DStep, Centre, FrontLine, Lattice } from './decode';

// --- Projection (P0, kept) -------------------------------------------------
// Equirectangular about 47°N, 1 scene unit = 20 km horizontally; heights are
// metres × vertical factor. x east, z south (north is −z), y up.

export const KM_PER_UNIT = 20;
export const KM_PER_DEG = 111.2;
export const COS47 = Math.cos((47 * Math.PI) / 180);
export const LON0 = 11;
export const LAT0 = 47;

export const px = (lon: number): number => ((lon - LON0) * COS47 * KM_PER_DEG) / KM_PER_UNIT;
export const pz = (lat: number): number => (-(lat - LAT0) * KM_PER_DEG) / KM_PER_UNIT;
export const lonOf = (x: number): number => (x * KM_PER_UNIT) / (COS47 * KM_PER_DEG) + LON0;
export const latOf = (z: number): number => (-z * KM_PER_UNIT) / KM_PER_DEG + LAT0;
/** Scene units per metre of height at vertical factor `vex`. */
export const unitsPerMetre = (vex: number): number => vex / 1000 / KM_PER_UNIT;

/** Great-circle distance, km. */
export function distanceKm(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const r = Math.PI / 180;
  const a = Math.sin(((lat2 - lat1) * r) / 2) ** 2
    + Math.cos(lat1 * r) * Math.cos(lat2 * r) * Math.sin(((lon2 - lon1) * r) / 2) ** 2;
  return 2 * 6371 * Math.asin(Math.min(1, Math.sqrt(a)));
}

// --- Step fields ------------------------------------------------------------

export interface Grid {
  lat0: number;
  lon0: number;
  dlat: number;
  dlon: number;
  nlat: number;
  nlon: number;
}

const grid = (l: Lattice): Grid => ({
  lat0: l.lat0, lon0: l.lon0, dlat: l.dlat, dlon: l.dlon, nlat: l.n_lat, nlon: l.n_lon,
});

/** The cloud levels' fields, index-aligned with `levels` (bottom up). */
export interface CloudLevels {
  readonly levels: number[];
  readonly gh: Float32Array[];
  readonly cc: Float32Array[];
  readonly phase: (Float32Array | null)[];
  readonly icing: (Float32Array | null)[];
  readonly shade: (Float32Array | null)[];
}

export class StepData {
  readonly header: A3DHeader;
  readonly G: Grid;
  readonly wideG: Grid;
  readonly msl: Float32Array;
  readonly wide: Float32Array | null;
  readonly zs: Float32Array | null;
  readonly deg0: Float32Array | null;
  readonly degm10: Float32Array | null;
  readonly tp: Float32Array | null;
  readonly ptype: Float32Array | null;
  readonly levels: number[];
  readonly gh: Float32Array[];
  readonly cc: Float32Array[];
  readonly phase: (Float32Array | null)[];
  /** SFIP-paper severity 0–3 per drawn level (#1087), null where the step has
   *  none (ICON, steps built before the array, levels above the icing band). */
  readonly icing: (Float32Array | null)[];
  /** The step grades icing with SFIP (`rules.icing`); else only the proxy bit. */
  readonly sfipIcing: boolean;
  /** Cloud shade 0 (lit) – 1 (darkest) per drawn level (#1100): cloud water
   *  above the puff, set by the server. Null for steps built before it. */
  readonly shade: (Float32Array | null)[];
  /** Every level drawn as cloud puffs (#1162): `levels` plus the header's
   *  `cloud_levels`, bottom up (pressure descending). Only the clouds read it;
   *  every other layer keeps `levels`. */
  readonly cloud: CloudLevels;
  readonly u = new Map<number, Float32Array>();
  readonly v = new Map<number, Float32Array>();

  constructor(step: A3DStep) {
    const h = step.header;
    const a = step.arrays;
    this.header = h;
    this.G = grid(h.frame.europe);
    this.wideG = grid(h.frame.wide);
    const msl = a.get('msl');
    if (!msl) throw new Error('3D step has no msl');
    this.msl = msl;
    this.wide = a.get('wide_msl') ?? null;
    this.zs = a.get('zs') ?? null;
    this.deg0 = a.get('deg0l') ?? null;
    this.degm10 = a.get('degm10l') ?? null;
    this.tp = a.get('tp') ?? null;
    this.ptype = a.get('ptype') ?? null;
    // Only levels with both height and cover are drawn as cloud.
    this.levels = h.levels.filter((L) => a.has(`gh_${L}`) && a.has(`cc_${L}`));
    this.gh = this.levels.map((L) => a.get(`gh_${L}`)!);
    this.cc = this.levels.map((L) => a.get(`cc_${L}`)!);
    this.phase = this.levels.map((L) => a.get(`phase_${L}`) ?? null);
    this.icing = this.levels.map((L) => a.get(`icing_${L}`) ?? null);
    this.sfipIcing = this.icing.some((x) => x !== null);
    this.shade = this.levels.map((L) => a.get(`shade_${L}`) ?? null);
    const extra = (h.cloud_levels ?? []).filter(
      (L) => !this.levels.includes(L) && a.has(`gh_${L}`) && a.has(`cc_${L}`),
    );
    const cl = [...this.levels, ...extra].sort((x, y) => y - x);
    this.cloud = {
      levels: cl,
      gh: cl.map((L) => a.get(`gh_${L}`)!),
      cc: cl.map((L) => a.get(`cc_${L}`)!),
      phase: cl.map((L) => a.get(`phase_${L}`) ?? null),
      icing: cl.map((L) => a.get(`icing_${L}`) ?? null),
      shade: cl.map((L) => a.get(`shade_${L}`) ?? null),
    };
    for (const L of h.wind_levels ?? []) {
      const u = a.get(`u_${L}`);
      const v = a.get(`v_${L}`);
      if (u && v) { this.u.set(L, u); this.v.set(L, v); }
    }
  }

  levelIndex(L: number): number {
    return this.levels.indexOf(L);
  }

  /** msl (hPa) at a point: Europe lattice, else the wide frame, else NaN. */
  mslAt(lat: number, lon: number): number {
    const p = bilinear(this.msl, this.G, lat, lon);
    if (!Number.isNaN(p) || !this.wide) return p;
    return bilinear(this.wide, this.wideG, lat, lon);
  }

  frontLines(level: number): FrontLine[] {
    return this.header.fronts?.levels?.[String(level)] ?? [];
  }
}

/** Bilinear sample of a row-major lattice field (row 0 = southernmost). NaN outside. */
export function bilinear(arr: ArrayLike<number>, g: Grid, lat: number, lon: number): number {
  const fi = (lat - g.lat0) / g.dlat;
  const fj = (lon - g.lon0) / g.dlon;
  if (!(fi >= 0 && fj >= 0 && fi <= g.nlat - 1 && fj <= g.nlon - 1)) return NaN;
  const i0 = Math.min(Math.floor(fi), g.nlat - 2);
  const j0 = Math.min(Math.floor(fj), g.nlon - 2);
  const ti = fi - i0;
  const tj = fj - j0;
  const W = g.nlon;
  const a = arr[i0 * W + j0];
  const b = arr[i0 * W + j0 + 1];
  const c = arr[(i0 + 1) * W + j0];
  const d = arr[(i0 + 1) * W + j0 + 1];
  return (a * (1 - tj) + b * tj) * (1 - ti) + (c * (1 - tj) + d * tj) * ti;
}

/** Marching squares: flat [lat, lon, lat, lon, …] segment list per call, all
 *  levels together. Cells with a NaN corner, or for which `skip(i, j)` is
 *  true, draw nothing. */
export function contourSegments(
  F: ArrayLike<number>, g: Grid, levels: number[],
  skip: ((i: number, j: number) => boolean) | null = null,
): number[] {
  const out: number[] = [];
  const W = g.nlon;
  const v = [0, 0, 0, 0];
  const ci = [0, 0, 1, 1];
  const cj = [0, 1, 1, 0];
  for (let i = 0; i < g.nlat - 1; i++) {
    for (let j = 0; j < W - 1; j++) {
      if (skip && skip(i, j)) continue;
      v[0] = F[i * W + j]; v[1] = F[i * W + j + 1]; v[2] = F[(i + 1) * W + j + 1]; v[3] = F[(i + 1) * W + j];
      if (Number.isNaN(v[0]) || Number.isNaN(v[1]) || Number.isNaN(v[2]) || Number.isNaN(v[3])) continue;
      const lo = Math.min(v[0], v[1], v[2], v[3]);
      const hi = Math.max(v[0], v[1], v[2], v[3]);
      for (const lv of levels) {
        if (lv < lo || lv > hi) continue;
        const pts: number[] = [];
        for (let e = 0; e < 4; e++) {
          const a = v[e];
          const b = v[(e + 1) % 4];
          if ((a < lv) !== (b < lv)) {
            const t = (lv - a) / (b - a);
            const ia = ci[e]; const ja = cj[e];
            const ib = ci[(e + 1) % 4]; const jb = cj[(e + 1) % 4];
            pts.push(g.lat0 + (i + ia + (ib - ia) * t) * g.dlat, g.lon0 + (j + ja + (jb - ja) * t) * g.dlon);
          }
        }
        for (let q = 0; q + 3 < pts.length; q += 4) out.push(pts[q], pts[q + 1], pts[q + 2], pts[q + 3]);
      }
    }
  }
  return out;
}

/** True when lattice cell (i, j)..(i+1, j+1) of `outer` lies inside `inner`. */
export function cellInside(outer: Grid, inner: Grid, i: number, j: number): boolean {
  const la0 = outer.lat0 + i * outer.dlat;
  const lo0 = outer.lon0 + j * outer.dlon;
  const la1 = la0 + outer.dlat;
  const lo1 = lo0 + outer.dlon;
  const eps = 1e-6;
  return la0 >= inner.lat0 - eps && la1 <= inner.lat0 + (inner.nlat - 1) * inner.dlat + eps
    && lo0 >= inner.lon0 - eps && lo1 <= inner.lon0 + (inner.nlon - 1) * inner.dlon + eps;
}

/** True when wide-frame cell (i, j) is drawn by the Europe lattice instead:
 *  inside it and all four Europe corners have data (`F`, the Europe `msl`).
 *  The Europe lattice has an empty corner since #1086 (60–71.5°N west of
 *  2.5°E, in no ECMWF grid), where the wide frame must draw. Same 0.25°
 *  spacing on both lattices; otherwise falls back to `cellInside`. */
export function cellDrawnByInner(
  outer: Grid, inner: Grid, F: ArrayLike<number>, i: number, j: number,
): boolean {
  if (!cellInside(outer, inner, i, j)) return false;
  if (Math.abs(outer.dlat - inner.dlat) > 1e-9 || Math.abs(outer.dlon - inner.dlon) > 1e-9) return true;
  const ii = Math.round((outer.lat0 + i * outer.dlat - inner.lat0) / inner.dlat);
  const jj = Math.round((outer.lon0 + j * outer.dlon - inner.lon0) / inner.dlon);
  const W = inner.nlon;
  return !(Number.isNaN(F[ii * W + jj]) || Number.isNaN(F[ii * W + jj + 1])
    || Number.isNaN(F[(ii + 1) * W + jj]) || Number.isNaN(F[(ii + 1) * W + jj + 1]));
}

// --- Camera presets ---------------------------------------------------------

export interface Orbit {
  tx: number;
  ty: number;
  tz: number;
  r: number;
  th: number;
  ph: number;
}

export const OVERVIEW: Readonly<Orbit> = Object.freeze({ tx: 2, ty: 0, tz: -14, r: 250, th: -0.3, ph: 0.9 });

/** Vertical field of view of the scene camera, degrees. */
export const FOV_DEG = 42;
/** Polar angle of the "straight overhead" camera: a hair off vertical so
 *  `lookAt` keeps north up (#1080). */
export const TOP_PH = 1e-3;
export const R_MIN = 20;
export const R_MAX = 600;

/** Camera position of an orbit (it looks at the target). */
export function orbitPosition(o: Orbit): [number, number, number] {
  const { tx, ty, tz, r, th, ph } = o;
  return [tx + r * Math.sin(ph) * Math.sin(th), ty + r * Math.cos(ph), tz + r * Math.sin(ph) * Math.cos(th)];
}

/** Visible width (km) at the orbit target, for a camera at distance `r`. */
export function viewWidthKm(r: number, aspect: number, fovDeg = FOV_DEG): number {
  return 2 * r * Math.tan((fovDeg * Math.PI) / 360) * aspect * KM_PER_UNIT;
}

/** The camera straight above (lat, lon) that shows `widthKm` across the
 *  canvas: what the 2D relief map showed, so the first 3D frame matches it. */
export function overheadOrbit(lat: number, lon: number, widthKm: number, aspect: number): Orbit {
  const r = widthKm / KM_PER_UNIT / (2 * Math.tan((FOV_DEG * Math.PI) / 360) * aspect);
  return { tx: px(lon), ty: 0, tz: pz(lat), r: Math.min(R_MAX, Math.max(R_MIN, r)), th: 0, ph: TOP_PH };
}

/** On the 2D → 3D handover the scene opens with what the 2D map shows (the
 *  ground and the fronts) and the other layers fade in, staged, as the heights
 *  rise: each fades over its [from, to] span of the relief (0 flat … 1). */
export const REVEAL: Readonly<Record<string, readonly [number, number]>> = Object.freeze({
  // Front lines at the other levels and the bands between levels (the 2D
  // map's level is there from the start).
  frontsOther: [0.1, 0.45],
  isobars: [0.05, 0.35],
  centres: [0.05, 0.35],
  clouds: [0.2, 0.6],
  cells: [0.2, 0.6],
  convection: [0.25, 0.65],
  precip: [0.25, 0.65],
  freezing: [0.4, 0.8],
  m10: [0.4, 0.8],
  airports: [0.45, 0.85],
  wind: [0.45, 0.85],
});

/** Opacity factor (0 … 1) of a layer at a relief fraction; 1 for layers that
 *  are never staged (the ground, the fronts). */
export function revealFraction(layer: string, relief: number): number {
  const span = REVEAL[layer];
  if (!span || relief >= 1) return 1;
  const t = (relief - span[0]) / (span[1] - span[0]);
  return t <= 0 ? 0 : t >= 1 ? 1 : t * t * (3 - 2 * t);
}

/** The deepest low, closed or on the frame edge ("centre outside"). */
export function lowestLow(centres: Centre[]): Centre | null {
  let best: Centre | null = null;
  for (const c of centres) if (c.kind === 'L' && (!best || c.msl_hpa < best.msl_hpa)) best = c;
  return best;
}

/** The longest 925 hPa front within `radiusKm` of (lat, lon), else the longest
 *  overall; null when the step has none. Returns the line and its middle point. */
export function longestFrontNear(
  lines: FrontLine[], lat: number, lon: number, radiusKm = 1200,
): { line: FrontLine; lat: number; lon: number } | null {
  let near: { line: FrontLine; lat: number; lon: number } | null = null;
  let any: { line: FrontLine; lat: number; lon: number } | null = null;
  for (const line of lines) {
    if (line.points.length < 2) continue;
    const [mlon, mlat] = line.points[line.points.length >> 1];
    const cand = { line, lat: mlat, lon: mlon };
    if (!any || line.length_km > any.line.length_km) any = cand;
    const close = line.points.some(([lo, la]) => distanceKm(lat, lon, la, lo) <= radiusKm);
    if (close && (!near || line.length_km > near.line.length_km)) near = cand;
  }
  return near ?? any;
}
