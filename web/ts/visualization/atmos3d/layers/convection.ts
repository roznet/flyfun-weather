/** Convective columns: the server's towers (native firing gate, top ≥ FL180,
 *  large groups tiled), drawn as a puff column from base to top with the anvil
 *  spread downwind at 300 hPa. */

import * as THREE from 'three';
import { KM_PER_UNIT, bilinear, px, pz } from '../step-data';
import { hash, label, positions, type BuildCtx } from './common';

const FT_PER_M = 3.28084;
const MAX_LABELS = 14;

export function buildConvection(ctx: BuildCtx): THREE.Group {
  const { S } = ctx;
  const g = new THREE.Group();
  const pos: number[] = [];
  const col: number[] = [];
  const towers = [...(S.header.towers ?? [])].sort((a, b) => b.top_m - a.top_m);
  const u3 = S.u.get(300);
  const v3 = S.v.get(300);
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
    const N = Math.round(80 + Math.min(320, t.area_km2 / 150));
    const anvil = top > 7600;
    for (let n = 0; n < N; n++) {
      const h = base + hash(n, x) * (top - base);
      const a = hash(n * 3.1, z) * Math.PI * 2;
      let rad = r; let ox = 0; let oz = 0;
      if (anvil && h > top - 1200) {
        const f = (h - (top - 1200)) / 1200;
        rad = r * (1 + 1.2 * f);
        ox = (uu / sp) * r * 1.2 * f;
        oz = (-vv / sp) * r * 1.2 * f;
      }
      const rr = Math.sqrt(hash(n, z)) * rad;
      pos.push(x + Math.cos(a) * rr + ox, ctx.Y(t.lat, t.lon, h), z + Math.sin(a) * rr + oz);
      const grey = h < 2500 ? 0.62 : 0.93;
      col.push(grey, grey, grey * 1.03);
    }
    if (labels < MAX_LABELS) {
      labels++;
      const s = label(`top FL${Math.round((top * FT_PER_M) / 100)}`, '#e9eef1', 12);
      s.position.set(x, ctx.Y(t.lat, t.lon, top) + 3, z);
      g.add(s);
    }
  }
  if (pos.length) {
    const geo = positions(pos);
    geo.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
    g.add(new THREE.Points(geo, new THREE.PointsMaterial({
      size: 3.2, map: ctx.tex.soft, vertexColors: true, transparent: true, opacity: 0.8, depthWrite: false,
    })));
  }
  return g;
}
