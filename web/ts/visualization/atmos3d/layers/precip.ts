/** Falling precipitation (#1099).
 *
 * Each drop is one line segment that falls from the lowest cloud level
 * (≥ 30 %) to the ground and starts again at the top. Its height is a pure
 * function of time, worked out in the vertex shader:
 *
 *   head = ground + span × (1 − fract(seed + time × speed / span))
 *
 * so the CPU builds the drops once per step and each frame only the `uTime`
 * uniform changes. The tail vertex sits `tail` above the head, capped at the
 * cloud base. Snow types sway sideways (a sine of time and seed, still no
 * state). Density follows the rate band, speed and look follow `ptype`.
 * With reduced motion the time stays at 0: the same drops, still.
 *
 * Mirrored line for line by `A3DSceneBuilder.buildPrecip` (Swift, Kotlin). */

import * as THREE from 'three';
import { px, pz } from '../step-data';
import { hash, type BuildCtx } from './common';
import { PRECIP_MIN_MM_H, PTYPE } from './surfaces';

/** Drops per lattice cell by rate band (mm/h over the last step): light
 *  below 2.5, moderate 2.5–7.6, heavy above 7.6 (4× light). */
export const PRECIP_BANDS: readonly { readonly minMmH: number; readonly drops: number }[] = [
  { minMmH: PRECIP_MIN_MM_H, drops: 3 },
  { minMmH: 2.5, drops: 6 },
  { minMmH: 7.6, drops: 12 },
];

/** Whole-scene cap; above it every n-th drop is kept, evenly (like the puffs). */
export const MAX_DROPS = 30_000;

/** Per type: fall speed and streak length in metres of the drawn height (so
 *  a drop takes the same time through a column at any exaggeration), and
 *  whether it sways. Snow at 1/5 of rain. */
export interface Fall { readonly speedM: number; readonly tailM: number; readonly sway: boolean }
export const PRECIP_FALL: Readonly<Record<number, Fall>> = {
  1: { speedM: 1500, tailM: 400, sway: false }, // rain
  3: { speedM: 1500, tailM: 400, sway: false }, // freezing rain
  5: { speedM: 300, tailM: 120, sway: true }, // snow
  6: { speedM: 300, tailM: 150, sway: true }, // wet snow
  7: { speedM: 800, tailM: 250, sway: true }, // rain/snow mix
  8: { speedM: 1800, tailM: 150, sway: false }, // ice pellets
  12: { speedM: 600, tailM: 150, sway: false }, // freezing drizzle
};
/** Sideways sway of the snow types, scene units (1 unit = 20 km). */
export const PRECIP_SWAY_UNITS = 0.15;
/** Shortest column a drop falls through, metres (cloud base at or under the
 *  model ground in the mountains). */
export const PRECIP_MIN_SPAN_M = 300;
export const PRECIP_OPACITY = 0.75;
/** The shader's time wraps here, seconds (float precision; one jump an hour). */
export const PRECIP_TIME_WRAP_S = 3600;

export function dropsPerCell(rate: number): number {
  let n = 0;
  for (const b of PRECIP_BANDS) if (rate >= b.minMmH) n = b.drops;
  return n;
}

/** One set of drops: two vertices each, `position` = (x, ground, z), `fall`
 *  = (span, seed, speed, tail) in scene units, `color` rgb. */
export interface DropSet {
  pos: number[];
  fall: number[];
  col: number[];
}

export interface Drops {
  steady: DropSet;
  sway: DropSet;
  count: number;
}

export function precipDrops(ctx: BuildCtx, maxDrops = MAX_DROPS): Drops {
  const { S, vs } = ctx;
  const out: Drops = { steady: { pos: [], fall: [], col: [] }, sway: { pos: [], fall: [], col: [] }, count: 0 };
  if (!S.tp) return out;
  const G = S.G; const W = G.nlon;
  // Count first so the cap thins evenly rather than dropping the north.
  let n = 0;
  for (const r of S.tp) n += dropsPerCell(r);
  const keepEvery = Math.max(1, Math.ceil(n / maxDrops));
  let seen = 0;
  const c3 = new THREE.Color();
  for (let i = 0; i < G.nlat; i++) {
    for (let j = 0; j < W; j++) {
      const k = i * W + j;
      const nd = dropsPerCell(S.tp[k]);
      if (!nd) continue;
      const la = G.lat0 + i * G.dlat; const lo = G.lon0 + j * G.dlon;
      let top = NaN;
      for (let l = 0; l < S.levels.length; l++) if (S.cc[l][k] >= 30) { top = S.gh[l][k]; break; }
      if (Number.isNaN(top)) top = 1500;
      const raw = S.ptype ? S.ptype[k] : 1;
      const code = Number.isNaN(raw) ? 1 : Math.round(raw);
      const pt = PTYPE[code] ? code : 1;
      const f = PRECIP_FALL[pt];
      c3.set(PTYPE[pt][1]);
      const set = f.sway ? out.sway : out.steady;
      for (let q = 0; q < nd; q++) {
        if (seen++ % keepEvery) continue;
        const jl = la + (hash(k, q) - 0.5) * G.dlat;
        const jo = lo + (hash(q, k) - 0.5) * G.dlon;
        const x = px(jo); const z = pz(jl);
        const g0 = ctx.ground(jl, jo);
        const span = Math.max(ctx.Y(jl, jo, top) - g0, PRECIP_MIN_SPAN_M * vs);
        const seed = hash(q + 0.5, k + 0.5);
        const speed = f.speedM * vs;
        const tail = Math.min(f.tailM * vs, span / 2);
        set.pos.push(x, g0, z, x, g0, z);
        set.fall.push(span, seed, speed, 0, span, seed, speed, tail);
        set.col.push(c3.r, c3.g, c3.b, c3.r, c3.g, c3.b);
        out.count++;
      }
    }
  }
  return out;
}

/** Drives the drops: one uniform a frame. */
export class PrecipFx {
  readonly time = { value: 0 };
  readonly active: boolean;
  constructor(count: number) {
    const reduced = typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    this.active = count > 0 && !reduced;
  }

  /** `now` in ms; true when the frame must be drawn. */
  update(now: number): boolean {
    if (!this.active) return false;
    this.time.value = (now / 1000) % PRECIP_TIME_WRAP_S;
    return true;
  }
}

/** The fall, as a change to three.js's line material (keeps vertex colours,
 *  fog and the handover fades). */
function fallMaterial(time: { value: number }, sway: number): THREE.LineBasicMaterial {
  const m = new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, opacity: PRECIP_OPACITY });
  m.onBeforeCompile = (sh) => {
    sh.uniforms.uTime = time;
    sh.uniforms.uSway = { value: sway };
    sh.vertexShader = sh.vertexShader
      .replace('void main() {', 'attribute vec4 fall;\nuniform float uTime;\nuniform float uSway;\nvoid main() {')
      .replace('#include <begin_vertex>', [
        'vec3 transformed = vec3( position );',
        'float ph = fract( fall.y + uTime * fall.z / max( fall.x, 1e-4 ) );',
        'float head = position.y + fall.x * ( 1.0 - ph );',
        'transformed.y = min( position.y + fall.x, head + fall.w );',
        'transformed.x += uSway * sin( uTime * 1.3 + fall.y * 6.2832 );',
        'transformed.z += uSway * sin( uTime * 0.9 + fall.y * 4.7 );',
      ].join('\n'));
  };
  m.customProgramCacheKey = () => 'a3d-precip-fall';
  return m;
}

/** The precipitation layer: up to two line sets (steady, swaying); the
 *  group's `userData.fx` is the `PrecipFx` the render loop drives. */
export function buildPrecip(ctx: BuildCtx): THREE.Group {
  const g = new THREE.Group();
  const d = precipDrops(ctx);
  const fx = new PrecipFx(d.count);
  g.userData.fx = fx;
  for (const [set, sway] of [[d.steady, 0], [d.sway, PRECIP_SWAY_UNITS]] as const) {
    if (!set.pos.length) continue;
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(set.pos, 3));
    geo.setAttribute('fall', new THREE.Float32BufferAttribute(set.fall, 4));
    geo.setAttribute('color', new THREE.Float32BufferAttribute(set.col, 3));
    const lines = new THREE.LineSegments(geo, fallMaterial(fx.time, sway));
    // The bounding sphere sits on the ground; the drops are drawn above it.
    lines.frustumCulled = false;
    g.add(lines);
  }
  return g;
}
