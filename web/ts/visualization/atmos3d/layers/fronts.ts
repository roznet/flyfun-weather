/** Hewson fronts at 925 / 850 / 700 hPa, placed at each level's height, joined
 *  into a translucent band where the server linked two levels, with symbols on
 *  the 925 hPa line where the matched upper line gives the cold side. Every
 *  rule is the server's (atmos3d/fronts.py); this file only draws *
 *  Each child carries `userData.frontLevel` (hPa) when it belongs to one
 *  level's line; bands between levels carry none. The 2D → 3D handover keeps
 *  the 2D map's level and stages the rest in (#1080). */

import * as THREE from 'three';
import type { FrontLine } from '../decode';
import { px, pz } from '../step-data';
import { FRONT_FALLBACK_M, FRONT_HALO, KIND_COLOUR, OTHER_FRONT, positions, type BuildCtx } from './common';

const SYMBOL_SPACING_KM = 90;
const SYMBOL_SIZE = 0.9;
/** Draw order: after the cloud puffs (0, no depth write), so fronts always
 *  show on top of cloud; terrain and the solid CBs still hide them. */
const ORDER_BAND = 5;
const ORDER_HALO = 6;
const ORDER_LINE = 7;
const BAND_OPACITY = 0.4;

const ordered = <T extends THREE.Object3D>(o: T, order: number): T => { o.renderOrder = order; return o; };

function linePoints(ctx: BuildCtx, line: FrontLine, level: number): THREE.Vector3[] {
  return line.points.map(([lon, lat, z]) =>
    new THREE.Vector3(px(lon), ctx.Y(lat, lon, z ?? FRONT_FALLBACK_M[level] ?? 1500), pz(lat)));
}

export function buildFronts(ctx: BuildCtx): THREE.Group {
  const g = new THREE.Group();
  const levels = ctx.S.header.front_levels ?? [925, 850, 700];
  const pts: Record<number, THREE.Vector3[][]> = {};
  for (const L of levels) {
    pts[L] = ctx.S.frontLines(L).map((line) => linePoints(ctx, line, L));
    ctx.S.frontLines(L).forEach((line, k) => {
      const p = pts[L][k];
      if (p.length < 2) return;
      const lowest = L === levels[0];
      const curve = new THREE.CatmullRomCurve3(p, false, 'catmullrom', 0);
      const segs = Math.min(400, p.length * 2);
      const r = lowest ? 0.32 : 0.22;
      // Outline: a wider tube showing only its inside faces, so it peeks out
      // around the coloured tube as a rim (the "inverted hull").
      const tag = <T extends THREE.Object3D>(o: T): T => { o.userData.frontLevel = L; return o; };
      g.add(tag(ordered(new THREE.Mesh(
        new THREE.TubeGeometry(curve, segs, r + (lowest ? 0.14 : 0.1), 6, false),
        new THREE.MeshBasicMaterial({ color: FRONT_HALO, side: THREE.BackSide, transparent: true, opacity: lowest ? 0.9 : 0.7 }),
      ), ORDER_HALO)));
      g.add(tag(ordered(new THREE.Mesh(
        new THREE.TubeGeometry(curve, segs, r, 5, false),
        new THREE.MeshBasicMaterial({
          color: KIND_COLOUR[line.kind] ?? OTHER_FRONT, transparent: true, opacity: lowest ? 1 : 0.85,
        }),
      ), ORDER_LINE)));
    });
  }
  // Bands between linked levels.
  for (let li = 0; li + 1 < levels.length; li++) {
    const lo = levels[li];
    const hi = levels[li + 1];
    ctx.S.frontLines(lo).forEach((line, k) => {
      const lower = pts[lo][k];
      const pos: number[] = [];
      const idx: number[] = [];
      const edge: number[] = [];
      for (const [s, m, a, b] of line.links ?? []) {
        const upper = pts[hi]?.[m];
        if (!upper || !lower[s] || !lower[s + 1] || !upper[a] || !upper[b]) continue;
        const n = pos.length / 3;
        pos.push(...lower[s].toArray(), ...lower[s + 1].toArray(), ...upper[a].toArray(), ...upper[b].toArray());
        idx.push(n, n + 1, n + 2, n + 1, n + 3, n + 2);
        // The band's upper rim, so the sloping surface reads from any angle.
        edge.push(...upper[a].toArray(), ...upper[b].toArray());
      }
      if (!idx.length) return;
      const geo = positions(pos);
      geo.setIndex(idx);
      const colour = KIND_COLOUR[line.kind] ?? OTHER_FRONT;
      g.add(ordered(new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
        color: colour, transparent: true, opacity: BAND_OPACITY, side: THREE.DoubleSide, depthWrite: false,
      })), ORDER_BAND));
      if (edge.length) {
        g.add(ordered(new THREE.LineSegments(positions(edge), new THREE.LineBasicMaterial({
          color: new THREE.Color(colour).lerp(new THREE.Color(0xffffff), 0.35), transparent: true, opacity: 0.9, depthWrite: false,
        })), ORDER_LINE));
      }
    });
  }
  // Symbols lie on the lowest level's lines.
  const symbols = buildSymbols(ctx, levels[0], pts[levels[0]] ?? []);
  symbols.userData.frontLevel = levels[0];
  g.add(symbols);
  return g;
}

/** Triangles (cold, pointing away from the cold side) and semicircles (warm,
 *  toward it) lying flat at the line's height, every ~90 km. */
function buildSymbols(ctx: BuildCtx, level: number, lines: THREE.Vector3[][]): THREE.Group {
  const g = new THREE.Group();
  const byKind: Record<string, number[]> = { cold: [], warm: [] };
  ctx.S.frontLines(level).forEach((line, k) => {
    const p = lines[k];
    if (!p || !(line.kind in byKind)) return;
    let since = SYMBOL_SPACING_KM / 2;
    const out = byKind[line.kind];
    const sides = new Map(line.symbols.map(([s, side]) => [s, side]));
    for (let s = 0; s + 1 < p.length; s++) {
      const a = p[s];
      const b = p[s + 1];
      const segKm = Math.hypot(b.x - a.x, b.z - a.z) * 20;
      since += segKm;
      const side = sides.get(s);
      if (!side || since < SYMBOL_SPACING_KM) continue;
      since = 0;
      // Left of travel (east, north) is (−north, east); scene z points south.
      const dx = b.x - a.x;
      const dz = b.z - a.z;
      const l = Math.hypot(dx, dz) || 1;
      const tx = dx / l; const tz = dz / l;
      // In scene axes the left normal of (tx, tz) is (tz, −tx).
      const nx = tz * side; const nz = -tx * side;
      const cx = (a.x + b.x) / 2; const cz = (a.z + b.z) / 2; const y = (a.y + b.y) / 2 + 0.05;
      const h = SYMBOL_SIZE;
      if (line.kind === 'cold') {
        out.push(cx - tx * h * 0.6, y, cz - tz * h * 0.6, cx + tx * h * 0.6, y, cz + tz * h * 0.6, cx + nx * h, y, cz + nz * h);
      } else {
        const N = 6;
        for (let q = 0; q < N; q++) {
          const a0 = (Math.PI * q) / N; const a1 = (Math.PI * (q + 1)) / N;
          const r = h * 0.6;
          const p0x = cx + (Math.cos(a0) * tx + Math.sin(a0) * nx) * r;
          const p0z = cz + (Math.cos(a0) * tz + Math.sin(a0) * nz) * r;
          const p1x = cx + (Math.cos(a1) * tx + Math.sin(a1) * nx) * r;
          const p1z = cz + (Math.cos(a1) * tz + Math.sin(a1) * nz) * r;
          out.push(cx, y, cz, p0x, y, p0z, p1x, y, p1z);
        }
      }
    }
  });
  for (const kind of Object.keys(byKind)) {
    if (!byKind[kind].length) continue;
    g.add(ordered(new THREE.Mesh(positions(byKind[kind]), new THREE.MeshBasicMaterial({
      color: KIND_COLOUR[kind], side: THREE.DoubleSide, transparent: true,
    })), ORDER_LINE));
  }
  return g;
}
