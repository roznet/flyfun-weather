/** Cloud puffs (one per cell and level with cover ≥ the threshold), the raw
 *  voxel view, and the icing tint: the SFIP-paper severity (`icing_<p>`,
 *  #1087) when the step carries it, else the older proxy (phase bit 2). Puff
 *  grey from the server's `shade_<p>` (#1100, cloud water above the puff),
 *  else by height. All set by the server. */

import * as THREE from 'three';
import { KM_PER_UNIT, px, pz } from '../step-data';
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
  const v = shade ? shade[q] : NaN;
  if (!Number.isNaN(v)) return SHADE_GREY_LIT - (SHADE_GREY_LIT - SHADE_GREY_DARK) * Math.min(1, Math.max(0, v));
  return 0.76 + 0.24 * Math.min(1, h / 9000);
}

export interface CloudLayer {
  group: THREE.Group;
  points: THREE.Points;
  /** Per puff: lat, lon, lower bound m, upper bound m, cover %, icing code. */
  cells: Float32Array;
  count: number;
  base: Float32Array;
  icy: Uint8Array;
}

export function buildClouds(ctx: BuildCtx): CloudLayer {
  const { S, cloudMin } = ctx;
  const G = S.G;
  const W = G.nlon;
  const L = S.levels.length;
  // Count first so the cap can thin evenly rather than drop the top levels.
  let n = 0;
  for (let l = 0; l < L; l++) for (const c of S.cc[l]) if (c >= cloudMin) n++;
  const keepEvery = Math.max(1, Math.ceil(n / MAX_PUFFS));
  const cap = Math.ceil(n / keepEvery);
  const pos = new Float32Array(cap * 3);
  const col = new Float32Array(cap * 4);
  const psize = new Float32Array(cap);
  const cells = new Float32Array(cap * 6);
  const icy = new Uint8Array(cap);
  let k = 0;
  let seen = 0;
  for (let l = 0; l < L; l++) {
    const gh = S.gh[l]; const cc = S.cc[l]; const ph = S.phase[l]; const sev = S.icing[l]; const sh = S.shade[l];
    const below = l > 0 ? S.gh[l - 1] : null;
    const above = l < L - 1 ? S.gh[l + 1] : null;
    for (let i = 0; i < G.nlat; i++) {
      for (let j = 0; j < W; j++) {
        const q = i * W + j;
        const c = cc[q];
        if (!(c >= cloudMin)) continue;
        if (seen++ % keepEvery) continue;
        if (k >= cap) break;
        const h = gh[q];
        if (Number.isNaN(h)) continue;
        const lowB = below ? (h + below[q]) / 2 : h - ((above ? above[q] : h + 600) - h) / 2;
        const upB = above ? (h + above[q]) / 2 : h + (h - (below ? below[q] : h - 600)) / 2;
        const la = G.lat0 + i * G.dlat; const lo = G.lon0 + j * G.dlon;
        const jl = la + (hash(i + l * 7, j) - 0.5) * G.dlat;
        const jo = lo + (hash(j, i + l * 3) - 0.5) * G.dlon;
        const jh = h + (hash(q, l) - 0.5) * (upB - lowB) * 0.6;
        pos[k * 3] = px(jo); pos[k * 3 + 1] = ctx.Y(jl, jo, jh); pos[k * 3 + 2] = pz(jl);
        const grey = puffGrey(sh, q, jh);
        const band = coverBand(c);
        col.set([grey, grey, grey * 1.01, band.alpha], k * 4);
        psize[k] = band.size;
        const ice = icingCode(sev, ph, S.sfipIcing, q);
        icy[k] = ice;
        cells.set([la, lo, lowB, upB, c, ice], k * 6);
        k++;
      }
    }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(pos.subarray(0, k * 3), 3));
  geo.setAttribute('color', new THREE.BufferAttribute(col.subarray(0, k * 4), 4));
  geo.setAttribute('psize', new THREE.BufferAttribute(psize.subarray(0, k), 1));
  const points = new THREE.Points(geo, sizedPointsMaterial({
    size: 4.2, map: ctx.tex.soft, vertexColors: true, transparent: true, depthWrite: false, sizeAttenuation: true,
  }));
  const group = new THREE.Group();
  group.add(points);
  const layer: CloudLayer = {
    group, points, cells: cells.subarray(0, k * 6), count: k, base: col.slice(0, k * 4), icy: icy.subarray(0, k),
  };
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

/** Raw voxels: one translucent box per puff's cell and layer. */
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
    const la = ci[q * 6]; const lo = ci[q * 6 + 1]; const lb = ci[q * 6 + 2]; const ub = ci[q * 6 + 3];
    const cc = ci[q * 6 + 4]; const icy = ci[q * 6 + 5];
    const y0 = ctx.Y(la, lo, lb); const y1 = ctx.Y(la, lo, ub);
    // The projection is equirectangular: a cell is the same scene width at every latitude.
    m.makeScale(sx * 0.96, Math.max(0.05, y1 - y0), sz * 0.96);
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
