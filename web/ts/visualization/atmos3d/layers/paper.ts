/** The paper (model ground on the Europe lattice, flat wide frame), graticule,
 *  coastlines and borders; isobars; H/L centres. */

import * as THREE from 'three';
import { cellInside, contourSegments, px, pz } from '../step-data';
import { label, latticeMesh, lineMat, positions, strips, type BuildCtx } from './common';

export interface LandGrid {
  lat0: number; lon0: number; dlat: number; dlon: number; nlat: number; nlon: number;
  /** Land fraction 0 (sea) … 255 (land), row-major from lat0 northward. */
  frac: Uint8Array;
}

export interface Basemap {
  coast: number[][];   // [lon, lat, lon, lat, …] per line, degrees
  borders: number[][];
  land: LandGrid | null;
}

/** Bilinear land fraction in [0, 1]; outside the grid counts as sea. */
export function landAt(g: LandGrid, lat: number, lon: number): number {
  const fi = (lat - g.lat0) / g.dlat;
  const fj = (lon - g.lon0) / g.dlon;
  if (!(fi >= 0 && fj >= 0 && fi <= g.nlat - 1 && fj <= g.nlon - 1)) return 0;
  const i = Math.min(g.nlat - 2, Math.floor(fi)); const j = Math.min(g.nlon - 2, Math.floor(fj));
  const a = fi - i; const b = fj - j;
  const v = (ii: number, jj: number): number => g.frac[ii * g.nlon + jj];
  return ((1 - a) * ((1 - b) * v(i, j) + b * v(i, j + 1)) + a * ((1 - b) * v(i + 1, j) + b * v(i + 1, j + 1))) / 255;
}

/** The basemap's land grid; null when its size does not match its own shape. */
export function decodeLand(d: Omit<LandGrid, 'frac'> & { b64: string }): LandGrid | null {
  const bin = atob(d.b64);
  if (bin.length !== d.nlat * d.nlon) return null;
  const frac = new Uint8Array(bin.length);
  for (let k = 0; k < bin.length; k++) frac[k] = bin.charCodeAt(k);
  const { b64: _b64, ...geom } = d;
  return { ...geom, frac };
}

type RGB = [number, number, number];
/** sRGB hex → the renderer's linear working space. */
const rgb = (hex: number): RGB => { const c = new THREE.Color(hex); return [c.r, c.g, c.b]; };
const mix = (a: RGB, b: RGB, t: number): RGB => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];

/** Muted, mid-dark ground so white cloud is the brightest thing in the scene
 *  and the front colours (red / blue / purple) keep their contrast. */
export const PAPER = {
  sea: rgb(0x34505f),
  land: rgb(0x5f6b52),      // lowland sage
  landMid: rgb(0x7d7356),   // ~1000 m, tan
  landHigh: rgb(0x8a8682),  // ≥ 2500 m, rock grey
  wideSea: rgb(0x2c434f),   // pressure-only frame: same hues, darker and greyer
  wideLand: rgb(0x4f5747),
  unknown: rgb(0x4a5a5c),   // no land mask (basemap failed to load)
};

/** Ground colour at a height above the sea, for a land fraction. */
export function groundColour(land: number, zM: number): RGB {
  const t = Math.min(1, Math.max(0, zM) / 2500);
  const relief = t < 0.4 ? mix(PAPER.land, PAPER.landMid, t / 0.4) : mix(PAPER.landMid, PAPER.landHigh, (t - 0.4) / 0.6);
  return mix(PAPER.sea, relief, land);
}

/** The ground: sea slate blue, land sage shading to tan and rock with model
 *  height (terrain on), from the Natural Earth land mask. */
export function buildPaper(ctx: BuildCtx, basemap: Basemap | null): THREE.Group {
  const { S } = ctx;
  const G = S.G;
  const W = G.nlon;
  const land = basemap?.land ?? null;
  const g = new THREE.Group();
  const paper = latticeMesh(
    G,
    (_i, _j, la, lo) => ctx.ground(la, lo) - 0.02,
    (i, j) => {
      const z = ctx.layers.terrain && S.zs ? Math.max(0, S.zs[i * W + j] || 0) : 0;
      if (!land) return PAPER.unknown;
      return groundColour(landAt(land, G.lat0 + i * G.dlat, G.lon0 + j * G.dlon), z);
    },
  );
  hillshade(paper);
  g.add(new THREE.Mesh(paper, new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.DoubleSide })));
  if (S.wide) {
    const WG = S.wideG;
    const wg = latticeMesh(WG, (i, j, la, lo) => {
      const v = S.wide![i * WG.nlon + j];
      return Number.isNaN(v) ? NaN : ctx.sheet(la, lo) - 0.03;
    }, (i, j) => (land
      ? mix(PAPER.wideSea, PAPER.wideLand, landAt(land, WG.lat0 + i * WG.dlat, WG.lon0 + j * WG.dlon))
      : PAPER.unknown));
    hillshade(wg);
    g.add(new THREE.Mesh(wg, new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.DoubleSide })));
  }
  // Graticule every 5° on the wide frame.
  const wf = S.wideG;
  const laMax = wf.lat0 + (wf.nlat - 1) * wf.dlat;
  const loMax = wf.lon0 + (wf.nlon - 1) * wf.dlon;
  const gr: number[] = [];
  for (let lo = Math.ceil(wf.lon0 / 5) * 5; lo <= loMax; lo += 5) {
    for (let la = wf.lat0; la < laMax; la += 0.5) {
      gr.push(px(lo), ctx.sheet(la, lo) + 0.03, pz(la), px(lo), ctx.sheet(la + 0.5, lo) + 0.03, pz(la + 0.5));
    }
  }
  for (let la = Math.ceil(wf.lat0 / 5) * 5; la <= laMax; la += 5) {
    for (let lo = wf.lon0; lo < loMax; lo += 0.5) {
      gr.push(px(lo), ctx.sheet(la, lo) + 0.03, pz(la), px(lo + 0.5), ctx.sheet(la, lo + 0.5) + 0.03, pz(la));
    }
  }
  g.add(new THREE.LineSegments(positions(gr), lineMat(0xb9c4ca, 0.18)));
  if (basemap) {
    // Light, thin lines: the fill already shows the coast.
    g.add(new THREE.Mesh(strips(basemap.coast, 0.16, 0.1, ctx.ground),
      new THREE.MeshBasicMaterial({ color: 0xd3dde2, transparent: true, opacity: 0.7, side: THREE.DoubleSide })));
    g.add(new THREE.Mesh(strips(basemap.borders, 0.22, 0.13, ctx.ground),
      new THREE.MeshBasicMaterial({ color: 0xc4ccd1, transparent: true, opacity: 0.45, side: THREE.DoubleSide })));
  }
  return g;
}

/** Light from the north-west, high (the cartographic convention); scene z points south. */
const SUN = new THREE.Vector3(-1, 1.4, -1).normalize();
const SUN_FLAT = SUN.y; // n·L of level ground
const SHADE_GAIN = 2.2;

/** Shade a lattice by slope so the pressure dip's hollows and the terrain read
 *  as relief with an unlit material: level ground keeps its colour, slopes
 *  facing the light brighten, the others darken. */
export function hillshade(geo: THREE.BufferGeometry): void {
  geo.computeVertexNormals();
  const n = geo.getAttribute('normal');
  const c = geo.getAttribute('color') as THREE.BufferAttribute | undefined;
  if (!c) return;
  for (let k = 0; k < n.count; k++) {
    let ny = n.getY(k); let nx = n.getX(k); let nz = n.getZ(k);
    if (ny < 0) { nx = -nx; ny = -ny; nz = -nz; } // winding may face down
    const d = nx * SUN.x + ny * SUN.y + nz * SUN.z;
    const f = Math.min(1.6, Math.max(0.45, 1 + SHADE_GAIN * (d - SUN_FLAT)));
    c.setXYZ(k, c.getX(k) * f, c.getY(k) * f, c.getZ(k) * f);
  }
  c.needsUpdate = true;
}

export const ISOBAR_STEP_HPA = 4;

/** Isobars every 4 hPa: Europe msl inside its lattice, the wide frame outside. */
export function buildIsobars(ctx: BuildCtx): THREE.Group {
  const { S } = ctx;
  const lv: number[] = [];
  for (let p = 920; p <= 1068; p += ISOBAR_STEP_HPA) lv.push(p);
  const segs = contourSegments(S.msl, S.G, lv);
  if (S.wide) segs.push(...contourSegments(S.wide, S.wideG, lv, (i, j) => cellInside(S.wideG, S.G, i, j)));
  const pos = new Float32Array((segs.length / 2) * 3);
  for (let q = 0, k = 0; q < segs.length; q += 2, k += 3) {
    const la = segs[q]; const lo = segs[q + 1];
    pos[k] = px(lo); pos[k + 1] = ctx.ground(la, lo) + 0.18; pos[k + 2] = pz(la);
  }
  const g = new THREE.Group();
  g.add(new THREE.LineSegments(positions(pos), lineMat(0xe3eaee, 0.6)));
  return g;
}

/** H / L labels. A low on the frame edge says its centre lies outside. */
export function buildCentres(ctx: BuildCtx): THREE.Group {
  const g = new THREE.Group();
  for (const c of ctx.S.header.centres ?? []) {
    const hpa = Math.round(c.msl_hpa);
    const colour = c.kind === 'L' ? '#ff5a4f' : '#6f93ff';
    const s = c.outside
      ? label(`${c.kind} ${hpa} · centre outside frame`, colour, 13, 512)
      : label(`${c.kind} ${hpa}`, colour, 20);
    s.position.set(px(c.lon), ctx.ground(c.lat, c.lon) + 5, pz(c.lat));
    g.add(s);
  }
  return g;
}
