/** The fronts of a DWD or Met Office chart as a line on the ground, under our
 *  Hewson fronts at height: the chart is of the surface, so the line has no height of its own, and
 *  the gap between the two shows how far the front leans. Symbols as on the
 *  chart, lying flat. */

import * as THREE from 'three';
import type { ChartFront } from '../../../adapters/chart-fronts-adapter';
import { clipLine, frontSymbols } from '../../front-symbols';
import { frameBounds, WIDE_FRAME } from '../../relief-basemap';
import { px, pz } from '../step-data';
import { FRONT_HALO, KIND_COLOUR, positions, type BuildCtx } from './common';

const OCCLUDED = 0xb45ae0;
/** Above the ground, scene units: clear of the paper and coast lines. */
const LIFT = 0.45;
const LINE_HALF_W = 0.34;
const HALO_HALF_W = 0.58;
const SYMBOL_SIZE = 1.7;
const SYMBOL_SPACING = 11;
/** With the other fronts: after cloud, under our own lines. */
const ORDER = 4;

/** Drawn over the ground it lies on, even where the sea's coarser mesh bulges
 *  above the line; mountains in front still hide it. */
const ABOVE_GROUND = { polygonOffset: true, polygonOffsetFactor: -8, polygonOffsetUnits: -40 };

export function buildChartFronts(ctx: BuildCtx, fronts: readonly ChartFront[]): THREE.Group {
  const g = new THREE.Group();
  for (const f of fronts) {
    const colour = KIND_COLOUR[f.kind] ?? OCCLUDED;
    for (const run of clipLine(f.coordinates, frameBounds(WIDE_FRAME))) {
      const flat = run.map(([lon, lat]) => [px(lon), pz(lat)] as [number, number]);
      const y = run.map(([lon, lat]) => ctx.ground(lat, lon) + LIFT);
      g.add(ribbon(flat, y, HALO_HALF_W, FRONT_HALO, 0.85, ORDER, 0));
      g.add(ribbon(flat, y, LINE_HALF_W, colour, 1, ORDER + 0.2, 0.03));
      const tri: number[] = [];
      for (const sym of frontSymbols(flat, f.kind, f.side, SYMBOL_SIZE, SYMBOL_SPACING)) {
        const h = heightNear(flat, y, sym.polygon[0]) + 0.02;
        const [p0, ...rest] = sym.polygon;
        for (let i = 0; i + 1 < rest.length; i++) {
          for (const p of [p0, rest[i], rest[i + 1]]) tri.push(p[0], h, p[1]);
        }
      }
      if (tri.length) {
        const m = new THREE.Mesh(positions(tri), new THREE.MeshBasicMaterial({
          color: colour, side: THREE.DoubleSide, transparent: true, ...ABOVE_GROUND,
        }));
        m.renderOrder = ORDER + 0.1;
        g.add(m);
      }
    }
  }
  return g;
}

function heightNear(flat: [number, number][], y: number[], p: [number, number]): number {
  let best = 0;
  let bd = Infinity;
  flat.forEach((q, i) => {
    const d = (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2;
    if (d < bd) { bd = d; best = i; }
  });
  return y[best];
}

/** A flat band following the ground. */
function ribbon(
  flat: [number, number][], y: number[], halfWidth: number, colour: number, opacity: number, order: number, lift: number,
): THREE.Mesh {
  const pos: number[] = [];
  const idx: number[] = [];
  flat.forEach((p, i) => {
    const a = flat[Math.max(0, i - 1)];
    const b = flat[Math.min(flat.length - 1, i + 1)];
    const l = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1;
    const nx = (-(b[1] - a[1]) / l) * halfWidth;
    const nz = ((b[0] - a[0]) / l) * halfWidth;
    pos.push(p[0] + nx, y[i] + lift, p[1] + nz, p[0] - nx, y[i] + lift, p[1] - nz);
    if (i) idx.push(2 * i - 2, 2 * i - 1, 2 * i, 2 * i - 1, 2 * i + 1, 2 * i);
  });
  const geo = positions(pos);
  geo.setIndex(idx);
  const m = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
    color: colour, transparent: true, opacity, side: THREE.DoubleSide, ...ABOVE_GROUND,
  }));
  m.renderOrder = order;
  return m;
}
