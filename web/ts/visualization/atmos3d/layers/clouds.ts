/** Cloud puffs (one per cell and level with cover ≥ the threshold, merged
 *  over the cap and lifted off the model ground, #1162), the raw
 *  voxel view, and the icing tint: the SFIP-paper severity (`icing_<p>`,
 *  #1087) when the step carries it, else the older proxy (phase bit 2). Puff
 *  grey from the server's `shade_<p>` (#1100, cloud water above the puff),
 *  else by height. All set by the server. */

import * as THREE from 'three';
import { KM_PER_UNIT, px, pz, type Grid, type StepData } from '../step-data';
import { hash, type BuildCtx } from './common';

export const MAX_PUFFS = 40_000;

/** Cloud cover in aviation bands (ECMWF fraction → oktas): each band its own
 *  puff size (× the base size) and opacity, so an overcast deck fuses into a
 *  near-solid sheet, broken cloud mostly merges with gaps, and scattered cloud
 *  stays as separate light puffs. Exported for the legend and tests. */
export const COVER_BANDS: ReadonlyArray<{ name: string; minPct: number; size: number; alpha: number }> = [
  { name: 'FEW', minPct: 0, size: 0.7, alpha: 0.25 },
  { name: 'SCT', minPct: 38, size: 0.85, alpha: 0.4 },
  { name: 'BKN', minPct: 63, size: 1.25, alpha: 0.6 },
  { name: 'OVC', minPct: 88, size: 1.8, alpha: 0.85 },
];

export function coverBand(pct: number): { name: string; minPct: number; size: number; alpha: number } {
  let b = COVER_BANDS[0];
  for (const x of COVER_BANDS) if (pct >= x.minPct) b = x;
  return b;
}

/** PointsMaterial with a per-point size factor (attribute `psize`). */
function sizedPointsMaterial(params: THREE.PointsMaterialParameters): THREE.PointsMaterial {
  const m = new THREE.PointsMaterial(params);
  m.onBeforeCompile = (sh) => {
    sh.vertexShader = sh.vertexShader
      .replace('void main() {', 'attribute float psize;\nvoid main() {')
      .replace('gl_PointSize = size;', 'gl_PointSize = size * psize;');
  };
  return m;
}
const ICING_BIT = 1 << 2;

/** Per-puff icing code: 0 none, 1–3 SFIP light / moderate / severe, 4 the
 *  yes/no proxy of steps without the SFIP array. */
export const ICING_PROXY = 4;

/** Icing tint per code: one blue scale, deeper and more opaque with severity;
 *  the proxy keeps its old pale blue. RGB 0–1, `alpha` the minimum opacity.
 *  Exported for the legend and tests. */
export const ICING_TINTS: ReadonlyArray<{ code: number; name: string; rgb: [number, number, number]; alpha: number; css: string }> = [
  { code: 1, name: 'Light', rgb: [0.66, 0.86, 0.99], alpha: 0.45, css: '#a8dbfc' },
  { code: 2, name: 'Moderate', rgb: [0.27, 0.6, 0.96], alpha: 0.6, css: '#4599f5' },
  { code: 3, name: 'Severe', rgb: [0.33, 0.25, 0.86], alpha: 0.78, css: '#5440db' },
  { code: ICING_PROXY, name: 'Proxy', rgb: [0.5, 0.78, 0.98], alpha: 0.45, css: '#80c7fa' },
];

export function icingTint(code: number): { rgb: [number, number, number]; alpha: number } | null {
  return ICING_TINTS.find((t) => t.code === code) ?? null;
}

/** The icing code of one cell: the SFIP severity where the level has the
 *  array, the proxy bit only on steps that have no SFIP array at all (a step
 *  with SFIP leaves its levels above the band untinted). */
export function icingCode(
  sev: Float32Array | null, phase: Float32Array | null, sfipStep: boolean, q: number,
): number {
  if (sev) {
    const v = sev[q];
    return Number.isNaN(v) ? 0 : Math.max(0, Math.min(3, v | 0));
  }
  if (sfipStep || !phase) return 0;
  const p = phase[q];
  return !Number.isNaN(p) && ((p | 0) & ICING_BIT) ? ICING_PROXY : 0;
}

/** Puff grey for shade 0 (nothing above: lit) and 1 (deep cloud above). One
 *  range for every model (#1100); a first curve, tuned on real cases. The
 *  same numbers on iOS and Android (`A3DStyle`). */
export const SHADE_GREY_LIT = 0.97;
export const SHADE_GREY_DARK = 0.35;

/** The grey of one puff: from the level's shade where the step has it, else
 *  the height rule of steps built before #1100 (darker low, lit high). */
export function puffGrey(shade: Float32Array | null, q: number, h: number): number {
  return greyOf(shade ? shade[q] : NaN, h);
}

/** `puffGrey` of one shade value (NaN: the height rule). */
export function greyOf(v: number, h: number): number {
  if (!Number.isNaN(v)) return SHADE_GREY_LIT - (SHADE_GREY_LIT - SHADE_GREY_DARK) * Math.min(1, Math.max(0, v));
  return 0.76 + 0.24 * Math.min(1, h / 9000);
}

/** Thinning and ground rules (#1162), the same numbers on iOS and Android
 *  (`A3DStyle`). Over `MAX_PUFFS`, cloud cells are merged into one larger
 *  puff per block of b × b lattice cells of one level (b up to `MAX_MERGE`),
 *  never dropped: puffs at or above `LOW_KEEP_M` (FL100) first, the ones
 *  below only if that is not enough. */
export const LOW_KEEP_M = 3048;
export const MAX_MERGE = 4;
/** A cell whose level lies below the model ground is lifted to this height
 *  above it, one puff per column however many levels are buried; every other
 *  puff keeps at least this height above the ground after its jitter. */
export const GROUND_CLEARANCE_M = 150;

export interface CloudLayer {
  group: THREE.Group;
  points: THREE.Points;
  /** Per puff: lat, lon, lower bound m, upper bound m, cover %, icing code,
   *  side of its box in lattice cells (√ of the cells merged into it). */
  cells: Float32Array;
  count: number;
  /** Cloud cells (cell × level, cover ≥ the threshold) the puffs stand for. */
  cellCount: number;
  base: Float32Array;
  icy: Uint8Array;
}

/** Puff candidates: one per drawn cell, or per lifted column (#1162). */
export interface Cands {
  n: number;
  /** Level index, the level count for a lifted column. */
  l: Int32Array; i: Int32Array; j: Int32Array;
  /** Tier 0 below `LOW_KEEP_M`, 1 at or above. */
  tier: Uint8Array;
  /** Cloud cells the candidate stands for (a lifted column: every buried one). */
  w: Int32Array;
  /** Cell centre, jittered puff position (lat, lon, m), bounds, cover, grey, icing. */
  la: Float64Array; lo: Float64Array; jl: Float64Array; jo: Float64Array; jh: Float64Array;
  lowB: Float64Array; upB: Float64Array; c: Float64Array; grey: Float64Array; ice: Uint8Array;
}

/** Every puff candidate of a step, in level then cell order, lifted columns last. */
export function cloudCandidates(S: StepData, cloudMin: number): Cands {
  const G = S.G;
  const W = G.nlon;
  const C = S.cloud;
  const L = C.levels.length;
  const zs = S.zs;
  let cap = 0;
  for (let l = 0; l < L; l++) for (const c of C.cc[l]) if (c >= cloudMin) cap++;
  const d: Cands = {
    n: 0, l: new Int32Array(cap), i: new Int32Array(cap), j: new Int32Array(cap), tier: new Uint8Array(cap),
    w: new Int32Array(cap), la: new Float64Array(cap), lo: new Float64Array(cap), jl: new Float64Array(cap),
    jo: new Float64Array(cap), jh: new Float64Array(cap), lowB: new Float64Array(cap), upB: new Float64Array(cap),
    c: new Float64Array(cap), grey: new Float64Array(cap), ice: new Uint8Array(cap),
  };
  // Buried cells per column: count, largest cover and icing, shade of the highest.
  const nCol = G.nlat * W;
  const buried = new Int32Array(nCol);
  const bCover = new Float64Array(nCol);
  const bIce = new Uint8Array(nCol);
  const bShade = new Float64Array(nCol).fill(NaN);
  const push = (l: number, i: number, j: number, w: number, jh: number, lowB: number, upB: number,
    c: number, grey: number, ice: number): void => {
    const k = d.n++;
    const la = G.lat0 + i * G.dlat; const lo = G.lon0 + j * G.dlon;
    d.l[k] = l; d.i[k] = i; d.j[k] = j; d.w[k] = w; d.la[k] = la; d.lo[k] = lo;
    d.jl[k] = la + (hash(i + l * 7, j) - 0.5) * G.dlat;
    d.jo[k] = lo + (hash(j, i + l * 3) - 0.5) * G.dlon;
    d.jh[k] = jh; d.lowB[k] = lowB; d.upB[k] = upB; d.c[k] = c; d.grey[k] = grey; d.ice[k] = ice;
    d.tier[k] = jh < LOW_KEEP_M ? 0 : 1;
  };
  for (let l = 0; l < L; l++) {
    const gh = C.gh[l]; const cc = C.cc[l]; const ph = C.phase[l]; const sev = C.icing[l]; const sh = C.shade[l];
    const below = l > 0 ? C.gh[l - 1] : null;
    const above = l < L - 1 ? C.gh[l + 1] : null;
    for (let i = 0; i < G.nlat; i++) {
      for (let j = 0; j < W; j++) {
        const q = i * W + j;
        const c = cc[q];
        if (!(c >= cloudMin)) continue;
        const h = gh[q];
        if (Number.isNaN(h)) continue;
        const ice = icingCode(sev, ph, S.sfipIcing, q);
        // No `zs` (older steps) or nodata: no lift and no clearance, as before #1162.
        const z = zs ? zs[q] : NaN;
        if (h < z) {
          buried[q]++;
          bCover[q] = Math.max(bCover[q], c);
          bIce[q] = Math.max(bIce[q], ice);
          if (sh && !Number.isNaN(sh[q])) bShade[q] = sh[q];
          continue;
        }
        let lowB = below ? (h + below[q]) / 2 : h - ((above ? above[q] : h + 600) - h) / 2;
        let upB = above ? (h + above[q]) / 2 : h + (h - (below ? below[q] : h - 600)) / 2;
        let jh = h + (hash(q, l) - 0.5) * (upB - lowB) * 0.6;
        if (!Number.isNaN(z)) {
          lowB = Math.max(lowB, z); jh = Math.max(jh, z + GROUND_CLEARANCE_M);
          upB = Math.max(upB, z + 2 * GROUND_CLEARANCE_M); // the box holds the raised puff
        }
        push(l, i, j, 1, jh, lowB, upB, c, greyOf(sh ? sh[q] : NaN, jh), ice);
      }
    }
  }
  for (let q = 0; q < nCol; q++) {
    if (!buried[q]) continue;
    const z = zs![q];
    const jh = z + GROUND_CLEARANCE_M;
    push(L, Math.floor(q / W), q % W, buried[q], jh, z, z + 2 * GROUND_CLEARANCE_M, bCover[q], greyOf(bShade[q], jh), bIce[q]);
  }
  return d;
}

/** Merge block key of candidate k at block size b. */
function blockKey(d: Cands, k: number, b: number, L: number, G: Grid): number {
  return ((d.tier[k] * (L + 1) + d.l[k]) * G.nlat + Math.floor(d.i[k] / b)) * G.nlon + Math.floor(d.j[k] / b);
}

/** Block sizes (below FL100, at or above) that fit `max` puffs: the high tier
 *  grows first, the low one only once the high one is at `MAX_MERGE`, then
 *  both together until they fit (or one block spans the lattice). Last, the
 *  high tier goes back to its smallest block that still fits. */
export function mergeBlocks(d: Cands, L: number, G: Grid, max = MAX_PUFFS): { low: number; high: number } {
  const memo = new Map<number, number>();
  const groups = (tier: number, b: number): number => {
    const m = tier * 100 + b;
    let v = memo.get(m);
    if (v === undefined) {
      const seen = new Set<number>();
      for (let k = 0; k < d.n; k++) if (d.tier[k] === tier) seen.add(blockKey(d, k, b, L, G));
      v = seen.size;
      memo.set(m, v);
    }
    return v;
  };
  let low = 1; let high = 1;
  while (groups(0, low) + groups(1, high) > max && high < MAX_MERGE) high++;
  while (groups(0, low) + groups(1, high) > max && low < MAX_MERGE) low++;
  // Still over (dense cloud on every level): both grow together, so the cap is
  // a hard bound, until one block spans the lattice.
  const span = Math.max(G.nlat, G.nlon);
  while (groups(0, low) + groups(1, high) > max && low < span) { low++; high++; }
  // Growing the low tier frees far more puffs than were missing: give the room
  // back to the high tier. Without a merged low tier `high` is the smallest already.
  for (let b = 1; b < high; b++) if (groups(0, low) + groups(1, b) <= max) { high = b; break; }
  return { low, high };
}

/** The puffs of a step, before projection: one per merge group (#1162). */
export interface CloudPuffs {
  count: number;
  /** Per puff: lat, lon, height m (jittered, the mean of its members; a merged
   *  one spread within its block). */
  at: Float64Array;
  cover: Float64Array;
  grey: Float64Array;
  /** √ of the cells merged into the puff: its size factor and box side. */
  span: Float64Array;
  icy: Uint8Array;
  /** Per puff: lat, lon, lower bound m, upper bound m (cell centres, unjittered). */
  box: Float64Array;
  cellCount: number;
  blocks: { low: number; high: number };
}

/** Candidates grouped into puffs under the `max` cap (pure, unit-tested). */
export function cloudPuffs(S: StepData, cloudMin: number, max = MAX_PUFFS): CloudPuffs {
  const G = S.G;
  const L = S.cloud.levels.length;
  const d = cloudCandidates(S, cloudMin);
  const b = mergeBlocks(d, L, G, max);
  // Group the candidates by block, in first-seen order.
  const index = new Map<number, number>();
  const of = new Int32Array(d.n);
  for (let k = 0; k < d.n; k++) {
    const key = blockKey(d, k, d.tier[k] ? b.high : b.low, L, G);
    let g = index.get(key);
    if (g === undefined) { g = index.size; index.set(key, g); }
    of[k] = g;
  }
  const n = index.size;
  // Per group sums: jl, jo, jh, la, lo, lowB, upB, cover, grey; members, cells, icing.
  const sum = new Float64Array(n * 9);
  const members = new Int32Array(n);
  const first = new Int32Array(n).fill(-1);
  const icy = new Uint8Array(n);
  let cellCount = 0;
  for (let k = 0; k < d.n; k++) {
    const g = of[k]; const o = g * 9;
    sum[o] += d.jl[k]; sum[o + 1] += d.jo[k]; sum[o + 2] += d.jh[k]; sum[o + 3] += d.la[k]; sum[o + 4] += d.lo[k];
    sum[o + 5] += d.lowB[k]; sum[o + 6] += d.upB[k]; sum[o + 7] += d.c[k]; sum[o + 8] += d.grey[k];
    if (first[g] < 0) first[g] = k;
    members[g]++; icy[g] = Math.max(icy[g], d.ice[k]);
    cellCount += d.w[k];
  }
  const out: CloudPuffs = {
    count: n, at: new Float64Array(n * 3), cover: new Float64Array(n), grey: new Float64Array(n),
    span: new Float64Array(n), icy, box: new Float64Array(n * 4), cellCount, blocks: b,
  };
  for (let g = 0; g < n; g++) {
    const o = g * 9; const m = members[g];
    out.at[g * 3] = sum[o] / m; out.at[g * 3 + 1] = sum[o + 1] / m; out.at[g * 3 + 2] = sum[o + 2] / m;
    if (m > 1) {
      // The mean of the members' jitter is near the block centre, so merged
      // puffs would stand in a grid: move each by up to ±(b - 1) / 2 cells.
      const k = first[g]; const s = d.tier[k] ? b.high : b.low; const l = d.l[k];
      const bi = Math.floor(d.i[k] / s); const bj = Math.floor(d.j[k] / s);
      out.at[g * 3] += (hash(bi + l * 7 + 500, bj) - 0.5) * (s - 1) * G.dlat;
      out.at[g * 3 + 1] += (hash(bj + 500, bi + l * 3) - 0.5) * (s - 1) * G.dlon;
    }
    out.cover[g] = sum[o + 7] / m; out.grey[g] = sum[o + 8] / m; out.span[g] = Math.sqrt(m);
    for (let x = 0; x < 4; x++) out.box[g * 4 + x] = sum[o + 3 + x] / m;
  }
  return out;
}

export function buildClouds(ctx: BuildCtx): CloudLayer {
  const P = cloudPuffs(ctx.S, ctx.cloudMin);
  const n = P.count;
  const pos = new Float32Array(n * 3);
  const col = new Float32Array(n * 4);
  const psize = new Float32Array(n);
  const cells = new Float32Array(n * 7);
  for (let g = 0; g < n; g++) {
    const jl = P.at[g * 3]; const jo = P.at[g * 3 + 1]; const jh = P.at[g * 3 + 2];
    pos[g * 3] = px(jo); pos[g * 3 + 1] = ctx.Y(jl, jo, jh); pos[g * 3 + 2] = pz(jl);
    const band = coverBand(P.cover[g]);
    const grey = P.grey[g];
    col.set([grey, grey, grey * 1.01, band.alpha], g * 4);
    // A merged puff covers its cells' area: size × √(cells merged).
    psize[g] = band.size * P.span[g];
    cells.set([P.box[g * 4], P.box[g * 4 + 1], P.box[g * 4 + 2], P.box[g * 4 + 3], P.cover[g], P.icy[g], P.span[g]], g * 7);
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  geo.setAttribute('color', new THREE.BufferAttribute(col, 4));
  geo.setAttribute('psize', new THREE.BufferAttribute(psize, 1));
  const points = new THREE.Points(geo, sizedPointsMaterial({
    size: 4.2, map: ctx.tex.soft, vertexColors: true, transparent: true, depthWrite: false, sizeAttenuation: true,
  }));
  const group = new THREE.Group();
  group.add(points);
  const layer: CloudLayer = { group, points, cells, count: n, cellCount: P.cellCount, base: col.slice(), icy: P.icy };
  tintIcing(layer, ctx.layers.icing);
  return layer;
}

/** Icing cells take their severity's tint (and its minimum opacity) when on. */
export function tintIcing(layer: CloudLayer, on: boolean): void {
  const c = layer.points.geometry.getAttribute('color') as THREE.BufferAttribute;
  const { base, icy } = layer;
  for (let i = 0; i < layer.count; i++) {
    const t = on && icy[i] ? icingTint(icy[i]) : null;
    if (t) c.setXYZW(i, t.rgb[0], t.rgb[1], t.rgb[2], Math.max(base[i * 4 + 3], t.alpha));
    else c.setXYZW(i, base[i * 4], base[i * 4 + 1], base[i * 4 + 2], base[i * 4 + 3]);
  }
  c.needsUpdate = true;
}

/** Raw voxels: one translucent box per puff's cell (or merged block) and layer. */
export function buildCells(ctx: BuildCtx, layer: CloudLayer): THREE.Group {
  const G = ctx.S.G;
  const n = layer.count;
  const box = new THREE.BoxGeometry(1, 1, 1);
  const im = new THREE.InstancedMesh(box, new THREE.MeshBasicMaterial({ transparent: true, opacity: 0.22, depthWrite: false }), n);
  const m = new THREE.Matrix4();
  const c = new THREE.Color();
  const ci = layer.cells;
  const sx = (G.dlon * Math.cos((47 * Math.PI) / 180) * 111.2) / KM_PER_UNIT;
  const sz = (G.dlat * 111.2) / KM_PER_UNIT;
  for (let q = 0; q < n; q++) {
    const la = ci[q * 7]; const lo = ci[q * 7 + 1]; const lb = ci[q * 7 + 2]; const ub = ci[q * 7 + 3];
    const cc = ci[q * 7 + 4]; const icy = ci[q * 7 + 5]; const span = ci[q * 7 + 6];
    const y0 = ctx.Y(la, lo, lb); const y1 = ctx.Y(la, lo, ub);
    // The projection is equirectangular: a cell is the same scene width at every latitude.
    // A merged puff's box covers as many cells as it merged (#1162).
    m.makeScale(sx * 0.96 * span, Math.max(0.05, y1 - y0), sz * 0.96 * span);
    m.setPosition(px(lo), (y0 + y1) / 2, pz(la));
    im.setMatrixAt(q, m);
    const g = 0.45 + (0.55 * (cc - 30)) / 70;
    const t = ctx.layers.icing && icy ? icingTint(icy) : null;
    if (t) c.setRGB(t.rgb[0] * (0.6 + 0.4 * g), t.rgb[1] * (0.6 + 0.4 * g), t.rgb[2] * (0.6 + 0.4 * g));
    else c.setRGB(g, g, g);
    im.setColorAt(q, c);
  }
  const grp = new THREE.Group();
  grp.add(im);
  return grp;
}
