/** Convective columns: the server's towers (native firing gate, top ≥ FL180,
 *  large groups tiled), drawn as a stylised cumulonimbus: one continuous,
 *  lumpy grey body from cloud base to the anvil (dark underneath, lit on top),
 *  a flatter anvil spread downwind at 300 hPa with an overshooting dome, soft
 *  puffs on the silhouette and a faint shadow on the ground. Solid and grey so
 *  it never reads as the soft white cloud puffs around it. */

import * as THREE from 'three';
import { KM_PER_UNIT, bilinear, px, pz } from '../step-data';
import { hash, label, type BuildCtx } from './common';

const FT_PER_M = 3.28084;
const MAX_LABELS = 14;
const ANVIL_DEPTH_M = 1800;
const ANVIL_MIN_TOP_M = 7600;

const LIGHT = new THREE.Vector3(-0.45, 0.8, 0.4).normalize();
const lin = (hex: number): THREE.Color => new THREE.Color(hex);
/** sRGB greys along the cloud's height (dark base, lit top, anvil), darker
 *  for a stronger tier. The tier is the server's (`tower.risk`, the briefing's
 *  native ladder); a run built before it carries none and gets the middle grey. */
interface CBShades { base: THREE.Color; mid: THREE.Color; top: THREE.Color; anvil: THREE.Color }
const shades = (b: number, m: number, t: number, a: number): CBShades =>
  ({ base: lin(b), mid: lin(m), top: lin(t), anvil: lin(a) });
export const CB_SHADES: Record<string, CBShades> = {
  low: shades(0x6c737a, 0xa3a9ae, 0xdde0e2, 0xcfd3d6),
  moderate: shades(0x5c636a, 0x959ba1, 0xd5d9dc, 0xc6cbcf),
  high: shades(0x3b4148, 0x6f767d, 0xbcc2c6, 0xa9b0b5),
  extreme: shades(0x1f2328, 0x474e56, 0x9ea5ab, 0x878f96),
};
const CB_UNKNOWN = shades(0x4a5057, 0x82898f, 0xc8cdd0, 0xb6bcc1);

/** Smooth lumps on a unit direction (a few sine octaves, seeded per billow). */
function lumps(x: number, y: number, z: number, s: number): number {
  return 0.55 * Math.sin(4.1 * x + s) * Math.sin(3.7 * y + 1.3 * s) * Math.sin(4.3 * z + 0.7 * s)
    + 0.3 * Math.sin(9.3 * x + 2.1 * s) * Math.sin(8.7 * y + s) * Math.sin(9.9 * z + 1.7 * s)
    + 0.15 * Math.sin(17 * x + s) * Math.sin(19 * y + 2.3 * s) * Math.sin(18 * z + s);
}

interface Billow {
  cx: number; cy: number; cz: number;
  rx: number; ry: number; rz: number;
  /** Rotation about the vertical (anvil heading). */
  yaw: number;
  bump: number;
  seed: number;
  /** Colour along the billow's own height: [bottom, top]. */
  lo: THREE.Color; hi: THREE.Color;
}

const sphere = new THREE.IcosahedronGeometry(1, 2);
const sphereDirs = (sphere.index ? sphere.toNonIndexed() : sphere).getAttribute('position');

/** Append one billow: a bumped ellipsoid, shaded by a fixed light (unlit material). */
function addBillow(b: Billow, pos: number[], col: number[]): void {
  const n = sphereDirs.count;
  const cy = Math.cos(b.yaw); const sy = Math.sin(b.yaw);
  const pts: THREE.Vector3[] = [];
  for (let k = 0; k < n; k++) {
    const x = sphereDirs.getX(k); const y = sphereDirs.getY(k); const z = sphereDirs.getZ(k);
    const f = 1 + b.bump * lumps(x, y, z, b.seed);
    // Flatter underside: cumulus bases are flat.
    const yy = y < 0 ? y * 0.45 : y;
    const lx = x * b.rx * f; const lz = z * b.rz * f;
    pts.push(new THREE.Vector3(b.cx + lx * cy + lz * sy, b.cy + yy * b.ry * f, b.cz - lx * sy + lz * cy));
  }
  const c = new THREE.Color();
  const e1 = new THREE.Vector3(); const e2 = new THREE.Vector3(); const nrm = new THREE.Vector3();
  for (let k = 0; k < n; k += 3) {
    const a = pts[k]; const bb = pts[k + 1]; const d = pts[k + 2];
    nrm.crossVectors(e1.subVectors(bb, a), e2.subVectors(d, a)).normalize();
    const lit = 0.5 + 0.5 * Math.max(0, nrm.dot(LIGHT));
    for (const [p, dirY] of [[a, sphereDirs.getY(k)], [bb, sphereDirs.getY(k + 1)], [d, sphereDirs.getY(k + 2)]] as const) {
      c.copy(b.lo).lerp(b.hi, Math.min(1, Math.max(0, (dirY + 1) / 2)));
      pos.push(p.x, p.y, p.z);
      col.push(c.r * lit, c.g * lit, c.b * lit);
    }
  }
}

export function buildConvection(ctx: BuildCtx): THREE.Group {
  const { S } = ctx;
  const g = new THREE.Group();
  const pos: number[] = [];
  const col: number[] = [];
  const fuzz: number[] = [];
  const fuzzCol: number[] = [];
  const shadow: number[] = [];
  const towers = [...(S.header.towers ?? [])].sort((a, b) => b.top_m - a.top_m);
  const u3 = S.u.get(300);
  const v3 = S.v.get(300);
  const tmp = new THREE.Color();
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
    // Scene x is east, scene z is south: downwind is (u, −v).
    const wx = uu / sp; const wz = -vv / sp;
    const heading = Math.atan2(vv / sp, uu / sp);
    const anvil = top > ANVIL_MIN_TOP_M;
    const yBase = ctx.Y(t.lat, t.lon, base);
    const yTop = ctx.Y(t.lat, t.lon, top);
    const yNeck = anvil ? ctx.Y(t.lat, t.lon, top - ANVIL_DEPTH_M) : yTop;
    const span = Math.max(0.2, yTop - yBase);
    const P = (t.risk && CB_SHADES[t.risk]) || CB_UNKNOWN;
    const CB_MID = P.mid; const CB_TOP = P.top; const CB_ANVIL = P.anvil;
    const shade = (y: number): THREE.Color => {
      const f = Math.min(1, Math.max(0, (y - yBase) / span));
      return f < 0.5 ? tmp.copy(P.base).lerp(P.mid, f / 0.5).clone() : tmp.copy(P.mid).lerp(P.top, (f - 0.5) / 0.5).clone();
    };
    // Body: overlapping billows from base to the anvil, widening upward, with
    // cauliflower side lumps on the upper half.
    const rCol = Math.max(1.3, r * 0.9);
    const h = Math.max(0.2, yNeck - yBase);
    const nb = Math.max(4, Math.min(14, Math.round(h / (rCol * 0.8))));
    const step = h / nb;
    for (let k = 0; k < nb; k++) {
      const f = (k + 0.5) / nb;
      const cy = yBase + step * (k + 0.5);
      const rb = rCol * (0.65 + 0.6 * f) * (0.9 + 0.2 * hash(k, x));
      const jx = (hash(k * 2.3, z) - 0.5) * rCol * 0.35;
      const jz = (hash(k * 3.1, x) - 0.5) * rCol * 0.35;
      addBillow({
        cx: x + jx, cy, cz: z + jz, rx: rb, ry: step * 1.05 + rb * 0.3, rz: rb,
        yaw: hash(k, z) * Math.PI, bump: 0.16, seed: k * 1.7 + x,
        lo: shade(cy - step), hi: shade(cy + step),
      }, pos, col);
      if (f > 0.45) {
        for (let q = 0; q < 2; q++) {
          const a = hash(k * 5.3 + q, z) * Math.PI * 2;
          const rs = rb * (0.5 + 0.25 * hash(q, k));
          addBillow({
            cx: x + jx + Math.cos(a) * rb * 0.75, cy: cy + step * 0.2, cz: z + jz + Math.sin(a) * rb * 0.75,
            rx: rs, ry: Math.max(rs, step * 0.5), rz: rs, yaw: a, bump: 0.25, seed: k * 3.1 + q,
            lo: shade(cy - step * 0.3), hi: shade(cy + step * 0.7),
          }, pos, col);
        }
      }
    }
    const capR = rCol * 1.15;
    if (anvil) {
      // Anvil: flat, wide, smoother, stretched and pushed downwind; overshooting dome above the core.
      const rA = Math.max(3, r * 2.6);
      const ah = Math.max(0.6, yTop - yNeck);
      addBillow({
        cx: x + wx * rA * 0.45, cy: yNeck + ah * 0.3, cz: z + wz * rA * 0.45,
        rx: rA * 1.3, ry: ah * 0.8, rz: rA * 0.85, yaw: heading, bump: 0.1, seed: x + z,
        lo: shade(yNeck - ah), hi: CB_ANVIL,
      }, pos, col);
      addBillow({
        cx: x, cy: yNeck + ah * 0.7, cz: z, rx: capR * 0.7, ry: ah * 0.6, rz: capR * 0.7,
        yaw: 0, bump: 0.2, seed: x * 2, lo: CB_MID, hi: CB_TOP,
      }, pos, col);
    } else {
      addBillow({
        cx: x, cy: yNeck, cz: z, rx: capR, ry: Math.max(capR * 0.8, step * 0.7), rz: capR,
        yaw: 0, bump: 0.25, seed: x * 3, lo: shade(yNeck - step), hi: CB_TOP,
      }, pos, col);
    }
    // Soft puffs on the silhouette, so the edge reads as cloud rather than a solid.
    const N = 24 + Math.round(Math.min(48, t.area_km2 / 400));
    for (let n = 0; n < N; n++) {
      const hh = hash(n, x * 1.3);
      const y = yBase + hh * (yTop - yBase);
      const a = hash(n * 3.1, z) * Math.PI * 2;
      const atAnvil = anvil && y > yNeck;
      const rA = Math.max(3, r * 2.6);
      const rad = atAnvil ? rA * 1.1 : rCol * (0.8 + 0.35 * hh);
      const ox = atAnvil ? wx * rA * 0.45 : 0; const oz = atAnvil ? wz * rA * 0.45 : 0;
      fuzz.push(x + Math.cos(a) * rad + ox, y, z + Math.sin(a) * rad + oz);
      const c = shade(y);
      fuzzCol.push(c.r, c.g, c.b);
    }
    // Shadow on the ground under the cloud.
    const gy = ctx.ground(t.lat, t.lon) + 0.08;
    const sr = Math.max(rCol * 1.3, r * 1.1);
    const seg = 24;
    for (let k = 0; k < seg; k++) {
      const a0 = (k / seg) * Math.PI * 2; const a1 = ((k + 1) / seg) * Math.PI * 2;
      shadow.push(x, gy, z, x + Math.cos(a0) * sr, gy, z + Math.sin(a0) * sr, x + Math.cos(a1) * sr, gy, z + Math.sin(a1) * sr);
    }
    if (labels < MAX_LABELS) {
      labels++;
      const s = label(`CB FL${Math.round((top * FT_PER_M) / 100)}${t.risk ? ` · ${t.risk}` : ''}`, '#e9eef1', 12);
      s.position.set(x, yTop + 3, z);
      g.add(s);
    }
  }
  if (pos.length) {
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    geo.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
    g.add(new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ vertexColors: true })));
  }
  if (fuzz.length) {
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(fuzz, 3));
    geo.setAttribute('color', new THREE.Float32BufferAttribute(fuzzCol, 3));
    g.add(new THREE.Points(geo, new THREE.PointsMaterial({
      size: 3.6, map: ctx.tex.soft, vertexColors: true, transparent: true, opacity: 0.75, depthWrite: false,
    })));
  }
  if (shadow.length) {
    g.add(new THREE.Mesh(new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(shadow, 3)),
      new THREE.MeshBasicMaterial({ color: 0x000000, transparent: true, opacity: 0.28, depthWrite: false, side: THREE.DoubleSide })));
  }
  return g;
}
