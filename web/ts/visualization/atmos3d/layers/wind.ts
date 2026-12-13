/** Wind ribbons: particles advected by the step's u/v at one level, drawn at
 *  that level's height as fading strips (WebGL lines are 1 px). Ribbon width
 *  follows camera distance; trails are pre-warmed on every reseed. */

import * as THREE from 'three';
import { bilinear, px, pz, type StepData } from '../step-data';

const HISTORY = 14;
const SEG = HISTORY - 1;
const WIDTH = 0.65;
/** Display speed factor: degrees per (m/s · s). Not physical. */
const SPEED = 0.06;
const PREWARM_STEPS = 60;
const PREWARM_DT = 0.025;
/** Random draws to find a seed point with wind before giving up on one. */
const SEED_TRIES = 8;

/** One mint / teal family for every level (one level shows at a time): no
 *  front (red / blue / purple), tower (yellow / orange) or cloud (white) hue. */
const COLOURS: Record<number, [number, number, number]> = {
  925: [0.55, 0.94, 0.8],
  850: [0.4, 0.88, 0.74],
  700: [0.3, 0.8, 0.68],
  500: [0.3, 0.74, 0.7],
  300: [0.36, 0.76, 0.78],
  250: [0.42, 0.8, 0.84],
};
export const windColour = (L: number): string => {
  const c = COLOURS[L] ?? [0.5, 0.5, 0.5];
  return `rgb(${c.map((v) => Math.round(v * 255)).join(',')})`;
};

export class WindLayer {
  readonly mesh: THREE.Mesh;
  private readonly n: number;
  private readonly hist: Float32Array;
  private readonly pl: Float32Array;
  private readonly age: Float32Array;
  private readonly hc: Uint8Array;
  private readonly pos: Float32Array;
  private readonly col: Float32Array;
  private readonly geo: THREE.BufferGeometry;
  private S: StepData | null = null;
  private level = 850;
  private hacc = 0;
  private y: (lat: number, lon: number, m: number) => number = () => 0;
  /** Camera distance, for the ribbon width. */
  radius = 250;

  constructor(particles: number) {
    this.n = particles;
    this.hist = new Float32Array(particles * HISTORY * 3);
    this.pl = new Float32Array(particles * 2);
    this.age = new Float32Array(particles);
    this.hc = new Uint8Array(particles);
    this.pos = new Float32Array(particles * SEG * 18);
    this.col = new Float32Array(particles * SEG * 24);
    this.geo = new THREE.BufferGeometry();
    this.geo.setAttribute('position', new THREE.BufferAttribute(this.pos, 3));
    this.geo.setAttribute('color', new THREE.BufferAttribute(this.col, 4));
    this.mesh = new THREE.Mesh(this.geo, new THREE.MeshBasicMaterial({
      vertexColors: true, transparent: true, depthWrite: false, side: THREE.DoubleSide,
    }));
    this.mesh.frustumCulled = false;
    this.mesh.renderOrder = 4;
  }

  /** Point the particles at a step / level and reseed them. */
  set(S: StepData, level: number, Y: (lat: number, lon: number, m: number) => number): void {
    this.S = S;
    this.level = level;
    this.y = Y;
    this.reseed();
  }

  get active(): boolean {
    return !!this.S && this.S.u.has(this.level) && this.S.levelIndex(this.level) >= 0;
  }

  private seed(i: number): void {
    const S = this.S!;
    const G = S.G;
    const laSpan = (G.nlat - 1) * G.dlat;
    const loSpan = (G.nlon - 1) * G.dlon;
    const U = S.u.get(this.level);
    // Try to seed where there is wind, not in the lattice's empty corner
    // (#1086), so few particles are spent there. Best effort: after
    // SEED_TRIES misses the last draw stands and the next step reseeds it.
    for (let t = 0; t < SEED_TRIES; t++) {
      this.pl[i * 2] = G.lat0 + 0.2 + Math.random() * (laSpan - 0.4);
      this.pl[i * 2 + 1] = G.lon0 + 0.2 + Math.random() * (loSpan - 0.4);
      if (!U || !Number.isNaN(bilinear(U, G, this.pl[i * 2], this.pl[i * 2 + 1]))) break;
    }
    this.age[i] = 3 + Math.random() * 5;
    this.hc[i] = 0;
  }

  reseed(): void {
    this.col.fill(0);
    if (!this.active) { this.geo.attributes.color.needsUpdate = true; return; }
    for (let i = 0; i < this.n; i++) this.seed(i);
    for (let k = 0; k < PREWARM_STEPS; k++) this.step(PREWARM_DT);
  }

  step(dt: number): void {
    if (!this.active) return;
    const S = this.S!;
    const U = S.u.get(this.level)!;
    const V = S.v.get(this.level)!;
    const GH = S.gh[S.levelIndex(this.level)];
    const G = S.G;
    const c = COLOURS[this.level] ?? [0.5, 0.5, 0.5];
    this.hacc += dt;
    const push = this.hacc >= 0.1;
    if (push) this.hacc = 0;
    const ww = WIDTH * Math.min(1, Math.max(0.25, this.radius / 250));
    const { hist, pl, age, hc, pos, col } = this;
    for (let i = 0; i < this.n; i++) {
      let la = pl[i * 2]; let lo = pl[i * 2 + 1];
      const u = bilinear(U, G, la, lo); const v = bilinear(V, G, la, lo);
      age[i] -= dt;
      const H = i * HISTORY * 3; const P = i * SEG * 18; const C = i * SEG * 24;
      if (Number.isNaN(u) || Number.isNaN(v) || age[i] < 0) {
        this.seed(i);
        col.fill(0, C, C + SEG * 24);
        continue;
      }
      la += v * SPEED * dt;
      lo += (u * SPEED * dt) / Math.cos((la * Math.PI) / 180);
      pl[i * 2] = la; pl[i * 2 + 1] = lo;
      const h = bilinear(GH, G, la, lo);
      const y = this.y(la, lo, Number.isNaN(h) ? 1500 : h) + 0.3;
      if (push || hc[i] === 0) {
        hist.copyWithin(H + 3, H, H + (HISTORY - 1) * 3);
        hc[i] = Math.min(HISTORY, hc[i] + 1);
      }
      hist[H] = px(lo); hist[H + 1] = y; hist[H + 2] = pz(la);
      const life = Math.min(1, age[i] * 2);
      for (let sg = 0; sg < SEG; sg++) {
        const o = P + sg * 18; const oc = C + sg * 24;
        if (sg + 1 >= hc[i]) { col.fill(0, oc, oc + 24); continue; }
        const ax = hist[H + sg * 3]; const ay = hist[H + sg * 3 + 1]; const az = hist[H + sg * 3 + 2];
        const bx = hist[H + sg * 3 + 3]; const by = hist[H + sg * 3 + 4]; const bz = hist[H + sg * 3 + 5];
        const dx = bx - ax; const dz = bz - az;
        const l = Math.hypot(dx, dz) || 1;
        const wa = ww * (1 - sg / SEG) * 0.5; const wb = ww * (1 - (sg + 1) / SEG) * 0.5;
        const nx = -dz / l; const nz = dx / l;
        pos[o] = ax + nx * wa; pos[o + 1] = ay; pos[o + 2] = az + nz * wa;
        pos[o + 3] = ax - nx * wa; pos[o + 4] = ay; pos[o + 5] = az - nz * wa;
        pos[o + 6] = bx + nx * wb; pos[o + 7] = by; pos[o + 8] = bz + nz * wb;
        pos[o + 9] = ax - nx * wa; pos[o + 10] = ay; pos[o + 11] = az - nz * wa;
        pos[o + 12] = bx - nx * wb; pos[o + 13] = by; pos[o + 14] = bz - nz * wb;
        pos[o + 15] = bx + nx * wb; pos[o + 16] = by; pos[o + 17] = bz + nz * wb;
        const aa = life * (1 - sg / SEG); const ab = life * (1 - (sg + 1) / SEG);
        const alphas = [aa, aa, ab, aa, ab, ab];
        for (let q = 0; q < 6; q++) {
          col[oc + q * 4] = c[0]; col[oc + q * 4 + 1] = c[1]; col[oc + q * 4 + 2] = c[2]; col[oc + q * 4 + 3] = alphas[q];
        }
      }
    }
    this.geo.attributes.position.needsUpdate = true;
    this.geo.attributes.color.needsUpdate = true;
  }

  dispose(): void {
    this.geo.dispose();
    (this.mesh.material as THREE.Material).dispose();
  }
}
