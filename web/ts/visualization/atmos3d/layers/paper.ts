/** The paper (model ground on the Europe lattice, flat wide frame), graticule,
 *  coastlines and borders; isobars; H/L centres. */

import * as THREE from 'three';
import { cellInside, contourSegments, px, pz } from '../step-data';
import { label, latticeMesh, lineMat, positions, strips, type BuildCtx } from './common';

export interface Basemap {
  coast: number[][];   // [lon, lat, lon, lat, …] per line, degrees
  borders: number[][];
}

/** Ground colour ramps from paper white to a warm grey with model height. */
export function buildPaper(ctx: BuildCtx, basemap: Basemap | null): THREE.Group {
  const { S } = ctx;
  const G = S.G;
  const W = G.nlon;
  const g = new THREE.Group();
  const paper = latticeMesh(
    G,
    (_i, _j, la, lo) => ctx.ground(la, lo) - 0.02,
    (i, j) => {
      const z = ctx.layers.terrain && S.zs ? Math.max(0, S.zs[i * W + j] || 0) : 0;
      const t = Math.min(1, z / 2500);
      return [0.91 - 0.2 * t, 0.905 - 0.23 * t, 0.885 - 0.3 * t];
    },
  );
  g.add(new THREE.Mesh(paper, new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.DoubleSide })));
  if (S.wide) {
    const wg = latticeMesh(S.wideG, (i, j, la, lo) => {
      const v = S.wide![i * S.wideG.nlon + j];
      return Number.isNaN(v) ? NaN : ctx.sheet(la, lo) - 0.03;
    }, null);
    g.add(new THREE.Mesh(wg, new THREE.MeshBasicMaterial({ color: 0xcfd3d4, side: THREE.DoubleSide })));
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
  g.add(new THREE.LineSegments(positions(gr), lineMat(0x9aa6ad, 0.3)));
  if (basemap) {
    g.add(new THREE.Mesh(strips(basemap.coast, 0.25, 0.1, ctx.ground),
      new THREE.MeshBasicMaterial({ color: 0x2b5670, side: THREE.DoubleSide })));
    g.add(new THREE.Mesh(strips(basemap.borders, 0.4, 0.13, ctx.ground),
      new THREE.MeshBasicMaterial({ color: 0x2a2d33, side: THREE.DoubleSide })));
  }
  return g;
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
  g.add(new THREE.LineSegments(positions(pos), lineMat(0x1b2329, 0.85)));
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
