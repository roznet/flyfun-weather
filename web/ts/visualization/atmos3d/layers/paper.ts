/** The paper (model ground on the Europe lattice, flat wide frame), graticule,
 *  coastlines and borders; isobars; H/L centres. */

import * as THREE from 'three';
import { cellDrawnByInner, contourSegments, px, pz } from '../step-data';
import { label, latticeMesh, lineMat, positions, strips, type BuildCtx } from './common';
import {
  BORDER_HEX, BORDER_OPACITY, COAST_HEX, COAST_OPACITY, GRATICULE_HEX, GRATICULE_OPACITY,
  PAPER, groundColour, landAt, mix, shadeFactor, type Basemap,
} from '../ground';

export { PAPER, decodeLand, groundColour, landAt, type Basemap, type LandGrid } from '../ground';

/** The ground: sea slate blue, land sage shading to tan and rock with model
 *  height (terrain on), from the Natural Earth land mask. */
export function buildPaper(ctx: BuildCtx, basemap: Basemap | null): THREE.Group {
  const { S } = ctx;
  const G = S.G;
  const W = G.nlon;
  const land = basemap?.land ?? null;
  const g = new THREE.Group();
  // No ground where the Europe lattice has no model data (its empty north-west
  // corner since #1086, ICON above 70.5°N): the darker pressure-only wide frame
  // shows there instead, as everywhere outside the model's grid.
  const paper = latticeMesh(
    G,
    (i, j, la, lo) => (Number.isNaN(S.msl[i * W + j]) ? NaN : ctx.ground(la, lo) - 0.02),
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
    // Always behind the Europe ground: flattened on the 2D → 3D handover the
    // two sit at the same height and would z-fight into streaks (#1080).
    g.add(new THREE.Mesh(wg, new THREE.MeshBasicMaterial({
      vertexColors: true, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: 4, polygonOffsetUnits: 4,
    })));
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
  g.add(new THREE.LineSegments(positions(gr), lineMat(GRATICULE_HEX, GRATICULE_OPACITY)));
  if (basemap) {
    // Light, thin lines: the fill already shows the coast.
    g.add(new THREE.Mesh(strips(basemap.coast, 0.16, 0.1, ctx.ground),
      new THREE.MeshBasicMaterial({ color: COAST_HEX, transparent: true, opacity: COAST_OPACITY, side: THREE.DoubleSide })));
    g.add(new THREE.Mesh(strips(basemap.borders, 0.22, 0.13, ctx.ground),
      new THREE.MeshBasicMaterial({ color: BORDER_HEX, transparent: true, opacity: BORDER_OPACITY, side: THREE.DoubleSide })));
  }
  return g;
}

/** Shade a lattice by slope so the pressure dip's hollows and the terrain read
 *  as relief with an unlit material: level ground keeps its colour, slopes
 *  facing the light brighten, the others darken (`shadeFactor`, shared with
 *  the 2D relief basemap). */
export function hillshade(geo: THREE.BufferGeometry): void {
  geo.computeVertexNormals();
  const n = geo.getAttribute('normal');
  const c = geo.getAttribute('color') as THREE.BufferAttribute | undefined;
  if (!c) return;
  for (let k = 0; k < n.count; k++) {
    const f = shadeFactor(n.getX(k), n.getY(k), n.getZ(k));
    c.setXYZ(k, c.getX(k) * f, c.getY(k) * f, c.getZ(k) * f);
  }
  c.needsUpdate = true;
}

export const ISOBAR_STEP_HPA = 4;

/** Isobars every 4 hPa: Europe msl where it has data, the wide frame elsewhere
 *  (outside the lattice and in its empty corner). */
export function buildIsobars(ctx: BuildCtx): THREE.Group {
  const { S } = ctx;
  const lv: number[] = [];
  for (let p = 920; p <= 1068; p += ISOBAR_STEP_HPA) lv.push(p);
  const segs = contourSegments(S.msl, S.G, lv);
  if (S.wide) segs.push(...contourSegments(S.wide, S.wideG, lv, (i, j) => cellDrawnByInner(S.wideG, S.G, S.msl, i, j)));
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
