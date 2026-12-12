/** Convective columns: the server's towers (native firing gate, top ≥ FL180,
 *  large groups tiled), drawn as a solid, shaded column from base to top with
 *  an anvil spread downwind at 300 hPa and a ring on the ground. Solid and
 *  yellow-to-orange so a column never reads as more cloud (clouds are soft
 *  white puffs) nor as a front (red / blue / purple). */

import * as THREE from 'three';
import { KM_PER_UNIT, bilinear, px, pz } from '../step-data';
import { TOWER_BANDS } from '../legend';
import { label, type BuildCtx } from './common';

const FT_PER_M = 3.28084;
const MAX_LABELS = 14;
const ANVIL_DEPTH_M = 1200;
const ANVIL_MIN_TOP_M = 7600;

export function towerColour(topM: number): number {
  const fl = (topM * FT_PER_M) / 100;
  let c = TOWER_BANDS[0].colour;
  for (const b of TOWER_BANDS) if (fl >= b.minFl) c = b.colour;
  return c;
}

const LIGHT = new THREE.Vector3(-0.45, 0.8, 0.4).normalize();

/** Append a geometry's triangles to flat position / colour arrays, shaded by
 *  a fixed light so the solid reads as 3D with an unlit material. */
function append(geo: THREE.BufferGeometry, colour: THREE.Color, pos: number[], col: number[]): void {
  const g = geo.index ? geo.toNonIndexed() : geo;
  g.computeVertexNormals();
  const p = g.getAttribute('position');
  const n = g.getAttribute('normal');
  const v = new THREE.Vector3();
  for (let k = 0; k < p.count; k++) {
    v.set(n.getX(k), n.getY(k), n.getZ(k));
    const shade = 0.62 + 0.38 * Math.max(0, v.dot(LIGHT));
    pos.push(p.getX(k), p.getY(k), p.getZ(k));
    col.push(colour.r * shade, colour.g * shade, colour.b * shade);
  }
  if (g !== geo) g.dispose();
  geo.dispose();
}

export function buildConvection(ctx: BuildCtx): THREE.Group {
  const { S } = ctx;
  const g = new THREE.Group();
  const pos: number[] = [];
  const col: number[] = [];
  const ring: number[] = [];
  const ringCol: number[] = [];
  const towers = [...(S.header.towers ?? [])].sort((a, b) => b.top_m - a.top_m);
  const u3 = S.u.get(300);
  const v3 = S.v.get(300);
  const c = new THREE.Color();
  let labels = 0;
  for (const t of towers) {
    const r = Math.min(7, Math.max(1.1, (Math.sqrt(t.area_km2 / Math.PI) / KM_PER_UNIT) * 0.6));
    const base = t.base_m ?? 0;
    const top = t.top_m;
    const x = px(t.lon); const z = pz(t.lat);
    const ua = u3 ? bilinear(u3, S.G, t.lat, t.lon) : 0;
    const va = v3 ? bilinear(v3, S.G, t.lat, t.lon) : 0;
    const uu = Number.isNaN(ua) ? 0 : ua; const vv = Number.isNaN(va) ? 0 : va;
    const sp = Math.hypot(uu, vv) || 1;
    // Scene x is east, scene z is south: downwind is (u, −v); rotateY(θ) sends +x there.
    const heading = Math.atan2(vv / sp, uu / sp);
    const dx = (uu / sp) * r * 0.9; const dz = (-vv / sp) * r * 0.9;
    const anvil = top > ANVIL_MIN_TOP_M;
    c.setHex(towerColour(top));
    const yBase = ctx.Y(t.lat, t.lon, base);
    const yTop = ctx.Y(t.lat, t.lon, top);
    const yNeck = anvil ? ctx.Y(t.lat, t.lon, top - ANVIL_DEPTH_M) : yTop;
    // Column: slightly tapered, base to the anvil's underside (or the top).
    const rCol = Math.max(0.5, r * 0.55);
    const h = Math.max(0.1, yNeck - yBase);
    const column = new THREE.CylinderGeometry(rCol * 0.8, rCol, h, 14, 1, false);
    column.translate(x, yBase + h / 2, z);
    append(column, c, pos, col);
    if (anvil) {
      // Anvil: a flattened, wider half-dome stretched and pushed downwind.
      const rA = r * 1.5;
      const ah = Math.max(0.1, yTop - yNeck);
      const dome = new THREE.SphereGeometry(1, 16, 8, 0, Math.PI * 2, 0, Math.PI / 2);
      dome.scale(rA, ah, rA * 0.8);
      dome.rotateY(heading);
      dome.translate(x + dx, yNeck, z + dz);
      append(dome, c, pos, col);
      const under = new THREE.CircleGeometry(1, 16);
      under.rotateX(Math.PI / 2);
      under.scale(rA, 1, rA * 0.8);
      under.rotateY(heading);
      under.translate(x + dx, yNeck, z + dz);
      append(under, c, pos, col);
    }
    // Footprint ring on the ground, same colour.
    const gy = ctx.ground(t.lat, t.lon) + 0.12;
    const seg = 28;
    const r0 = r; const r1 = r + 0.35;
    const at = (rr: number, a: number): number[] => [x + Math.cos(a) * rr, gy, z + Math.sin(a) * rr];
    for (let k = 0; k < seg; k++) {
      const a0 = (k / seg) * Math.PI * 2; const a1 = ((k + 1) / seg) * Math.PI * 2;
      ring.push(...at(r0, a0), ...at(r1, a0), ...at(r1, a1), ...at(r0, a0), ...at(r1, a1), ...at(r0, a1));
      for (let q = 0; q < 6; q++) ringCol.push(c.r, c.g, c.b);
    }
    if (labels < MAX_LABELS) {
      labels++;
      const s = label(`top FL${Math.round((top * FT_PER_M) / 100)}`, '#ffe9b8', 12);
      s.position.set(x, yTop + 3, z);
      g.add(s);
    }
  }
  if (pos.length) {
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    geo.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
    // Mostly opaque: solid against the soft cloud, the deck around it still shows a little.
    g.add(new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
      vertexColors: true, transparent: true, opacity: 0.88, side: THREE.DoubleSide,
    })));
  }
  if (ring.length) {
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(ring, 3));
    geo.setAttribute('color', new THREE.Float32BufferAttribute(ringCol, 3));
    g.add(new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
      vertexColors: true, transparent: true, opacity: 0.85, side: THREE.DoubleSide, depthWrite: false,
    })));
  }
  return g;
}
