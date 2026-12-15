/** Freezing-level and −10 °C sheets, precipitation types, airport dots
 *  (the falling precipitation itself is `precip.ts`, #1099). */

import * as THREE from 'three';
import type { AirportDot } from '../airports';
import { px, pz } from '../step-data';
import { flightCategoryColor } from '../../scales';
import { latticeMesh, lineMat, positions, type BuildCtx } from './common';

/** A translucent sheet at a height field (m MSL) on the Europe lattice. */
export function buildSheet(ctx: BuildCtx, F: Float32Array | null, colour: number): THREE.Group {
  const g = new THREE.Group();
  if (!F) return g;
  const W = ctx.S.G.nlon;
  const geo = latticeMesh(ctx.S.G, (i, j, la, lo) => {
    const v = F[i * W + j];
    return Number.isNaN(v) ? NaN : ctx.Y(la, lo, v);
  }, null, 2);
  g.add(new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
    color: colour, transparent: true, opacity: 0.2, side: THREE.DoubleSide, depthWrite: false,
  })));
  g.add(new THREE.LineSegments(new THREE.WireframeGeometry(geo), lineMat(colour, 0.08)));
  return g;
}

/** WMO 4.201 precipitation type → [name, colour]. */
export const PTYPE: Record<number, [string, string]> = {
  1: ['rain', '#4f8fe6'],
  3: ['freezing rain', '#ff3b8a'],
  5: ['snow', '#ffffff'],
  6: ['wet snow', '#b6d6f2'],
  7: ['rain/snow mix', '#9cc3e6'],
  8: ['ice pellets', '#c58cff'],
  12: ['freezing drizzle', '#ff3b8a'],
};
export const PRECIP_MIN_MM_H = 0.5;

/** Airport dots in the web map's flight-category colours; returns the Points
 *  object for picking (index = row in `dots`). */
export function buildAirports(ctx: BuildCtx, dots: AirportDot[]): { group: THREE.Group; points: THREE.Points | null } {
  const g = new THREE.Group();
  if (!dots.length) return { group: g, points: null };
  const pos: number[] = []; const col: number[] = [];
  const c = new THREE.Color();
  for (const a of dots) {
    pos.push(px(a.lon), ctx.ground(a.lat, a.lon) + 0.45, pz(a.lat));
    c.set(flightCategoryColor(a.category));
    col.push(c.r, c.g, c.b);
  }
  const geo = positions(pos);
  geo.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
  const points = new THREE.Points(geo, new THREE.PointsMaterial({
    size: 2.3, map: ctx.tex.disc, vertexColors: true, transparent: true, alphaTest: 0.35, sizeAttenuation: true,
  }));
  points.renderOrder = 5;
  // A pale disc under each dot: a light ring that keeps VFR green readable on land.
  const halo = new THREE.Points(geo, new THREE.PointsMaterial({
    size: 2.9, map: ctx.tex.soft, color: 0xf4f6f7, transparent: true, opacity: 0.85, depthWrite: false, sizeAttenuation: true,
  }));
  halo.renderOrder = 4;
  g.add(halo);
  g.add(points);
  return { group: g, points };
}
