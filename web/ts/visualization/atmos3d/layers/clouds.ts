/** Cloud puffs (one per cell and level with cover ≥ the threshold), the raw
 *  voxel view, and the icing-proxy tint (phase bit 2, set by the server). */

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

export interface CloudLayer {
  group: THREE.Group;
  points: THREE.Points;
  /** Per puff: lat, lon, lower bound m, upper bound m, cover %, icing 0/1. */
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
    const gh = S.gh[l]; const cc = S.cc[l]; const ph = S.phase[l];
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
        const grey = 0.76 + 0.24 * Math.min(1, jh / 9000);
        const band = coverBand(c);
        col.set([grey, grey, grey * 1.01, band.alpha], k * 4);
        psize[k] = band.size;
        const ice = ph && !Number.isNaN(ph[q]) && ((ph[q] | 0) & ICING_BIT) ? 1 : 0;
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

/** Icing-proxy cells turn pale blue (and at least half opaque) when on. */
export function tintIcing(layer: CloudLayer, on: boolean): void {
  const c = layer.points.geometry.getAttribute('color') as THREE.BufferAttribute;
  const { base, icy } = layer;
  for (let i = 0; i < layer.count; i++) {
    if (on && icy[i]) c.setXYZW(i, 0.5, 0.78, 0.98, Math.max(base[i * 4 + 3], 0.45));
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
    if (ctx.layers.icing && icy) c.setRGB(0.55 * g, 0.8 * g, 0.97 * g); else c.setRGB(g, g, g);
    im.setColorAt(q, c);
  }
  const grp = new THREE.Group();
  grp.add(im);
  return grp;
}
