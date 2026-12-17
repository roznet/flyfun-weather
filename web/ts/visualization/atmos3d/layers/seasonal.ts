/** Seasonal visitor (#1111): a low-poly sled, its driver and a team of five
 *  built from three.js primitives (no model file, no licence), flown by
 *  `seasonal-path.ts` on steps valid on 24–25 December.
 *
 *  Unlike the rest of the scene (unlit vertex colours) the model is lit by its
 *  own ambient + directional light, so its round shapes read; the lights only
 *  touch the Lambert materials used here. A short sparkle trail follows him.
 *  With reduced motion he is parked, still, with no trail. */

import * as THREE from 'three';
import { px, pz, type StepData } from '../step-data';
import {
  SEASONAL_FALLBACK_M, isSeasonalDay, seasonalLevel, seasonalStart, seasonalStep, type SeasonalState,
} from '../seasonal-path';
import { disposeTree, type Textures } from './common';

/** Model length is about 6.5 model units; at the overview (camera distance
 *  250) one model unit is this many scene units (1 unit = 20 km). */
const SIZE_AT_OVERVIEW = 0.9;
const TRAIL = 48;
/** Seconds between trail points. */
const TRAIL_DT = 0.06;

const lambert = (colour: number, emissive = 0x000000): THREE.MeshLambertMaterial =>
  new THREE.MeshLambertMaterial({ color: colour, emissive });

const RED = 0xc8102e;
const GOLD = 0xe8b84a;
const WHITE = 0xf4f4f0;
const SKIN = 0xf1c7a5;
const COAT = 0x7a4a2a;
const ANTLER = 0xd9c39a;

function mesh(geo: THREE.BufferGeometry, mat: THREE.Material, x = 0, y = 0, z = 0): THREE.Mesh {
  const m = new THREE.Mesh(geo, mat);
  m.position.set(x, y, z);
  return m;
}

interface Runner {
  root: THREE.Group;
  legs: THREE.Object3D[];
  phase: number;
}

/** One team animal facing −z, hooves at y = 0. */
function runner(red: boolean, phase: number): Runner {
  const root = new THREE.Group();
  const body = lambert(COAT);
  const torso = mesh(new THREE.CapsuleGeometry(0.16, 0.5, 4, 8), body, 0, 0.55, 0);
  torso.rotation.x = Math.PI / 2;
  root.add(torso);
  const neck = mesh(new THREE.CylinderGeometry(0.06, 0.08, 0.32, 6), body, 0, 0.78, -0.38);
  neck.rotation.x = -0.6;
  root.add(neck);
  root.add(mesh(new THREE.SphereGeometry(0.11, 10, 8), body, 0, 0.93, -0.5));
  const snout = mesh(new THREE.CylinderGeometry(0.05, 0.07, 0.16, 6), body, 0, 0.9, -0.6);
  snout.rotation.x = Math.PI / 2;
  root.add(snout);
  const nose = red
    ? new THREE.MeshBasicMaterial({ color: 0xff2a2a })
    : lambert(0x2a1a10);
  root.add(mesh(new THREE.SphereGeometry(red ? 0.05 : 0.035, 8, 6), nose, 0, 0.9, -0.69));
  const antler = lambert(ANTLER);
  for (const side of [-1, 1]) {
    const a = mesh(new THREE.CylinderGeometry(0.012, 0.02, 0.26, 4), antler, side * 0.06, 1.12, -0.48);
    a.rotation.z = side * -0.5;
    root.add(a);
    const tine = mesh(new THREE.CylinderGeometry(0.01, 0.015, 0.12, 4), antler, side * 0.1, 1.15, -0.56);
    tine.rotation.x = -0.7;
    root.add(tine);
  }
  const legs: THREE.Object3D[] = [];
  for (const [x, z] of [[-0.09, -0.22], [0.09, -0.22], [-0.09, 0.22], [0.09, 0.22]]) {
    // Pivot at the hip so a swing rotates the leg about it.
    const hip = new THREE.Group();
    hip.position.set(x, 0.5, z);
    hip.add(mesh(new THREE.CylinderGeometry(0.03, 0.025, 0.5, 5), body, 0, -0.25, 0));
    root.add(hip);
    legs.push(hip);
  }
  // A short tail.
  root.add(mesh(new THREE.SphereGeometry(0.05, 6, 5), lambert(WHITE), 0, 0.62, 0.34));
  return { root, legs, phase };
}

/** Sled with its driver and cargo, facing −z, runners at y = 0. */
function sled(): THREE.Group {
  const g = new THREE.Group();
  const red = lambert(RED);
  const gold = lambert(GOLD);
  g.add(mesh(new THREE.BoxGeometry(0.9, 0.42, 1.4), red, 0, 0.42, 0));
  g.add(mesh(new THREE.BoxGeometry(0.9, 0.55, 0.16), red, 0, 0.85, 0.62));
  g.add(mesh(new THREE.BoxGeometry(0.94, 0.05, 1.44), gold, 0, 0.64, 0));
  for (const side of [-0.42, 0.42]) {
    g.add(mesh(new THREE.BoxGeometry(0.05, 0.05, 1.9), gold, side, 0.02, -0.05));
    const curl = mesh(new THREE.TorusGeometry(0.2, 0.025, 6, 12, Math.PI), gold, side, 0.22, -1.0);
    curl.rotation.y = Math.PI / 2;
    curl.rotation.z = Math.PI / 2;
    g.add(curl);
    for (const z of [-0.45, 0.45]) g.add(mesh(new THREE.BoxGeometry(0.04, 0.22, 0.04), gold, side, 0.13, z));
  }
  // Driver.
  g.add(mesh(new THREE.CylinderGeometry(0.22, 0.3, 0.62, 12), red, 0, 0.92, 0.15));
  g.add(mesh(new THREE.CylinderGeometry(0.255, 0.27, 0.07, 12), lambert(0x1a1a1a), 0, 0.82, 0.15));
  g.add(mesh(new THREE.SphereGeometry(0.17, 12, 10), lambert(SKIN), 0, 1.38, 0.15));
  const beard = mesh(new THREE.ConeGeometry(0.15, 0.3, 10), lambert(WHITE), 0, 1.22, 0.04);
  beard.rotation.x = Math.PI;
  g.add(beard);
  const brim = mesh(new THREE.TorusGeometry(0.15, 0.04, 6, 14), lambert(WHITE), 0, 1.53, 0.17);
  brim.rotation.x = Math.PI / 2;
  g.add(brim);
  const hat = mesh(new THREE.ConeGeometry(0.15, 0.38, 12), red, 0, 1.7, 0.2);
  hat.rotation.x = 0.35;
  g.add(hat);
  g.add(mesh(new THREE.SphereGeometry(0.06, 8, 6), lambert(WHITE), 0, 1.86, 0.28));
  for (const side of [-1, 1]) {
    // Arms forward to the reins.
    const arm = mesh(new THREE.CylinderGeometry(0.06, 0.07, 0.42, 6), red, side * 0.27, 1.0, -0.05);
    arm.rotation.x = 1.1;
    g.add(arm);
    g.add(mesh(new THREE.SphereGeometry(0.06, 6, 5), lambert(0x1a1a1a), side * 0.27, 0.92, -0.24));
  }
  // The sack of presents.
  g.add(mesh(new THREE.SphereGeometry(0.32, 12, 10), lambert(0x8a5a2b), 0.12, 0.95, 0.5));
  g.add(mesh(new THREE.BoxGeometry(0.22, 0.22, 0.22), lambert(0x2e8b57), -0.28, 0.75, 0.48));
  return g;
}

/** Team positions (x, z) ahead of the sled, lead one last. */
const TEAM: readonly (readonly [number, number])[] = [
  [-0.3, -1.7], [0.3, -1.7], [-0.3, -2.8], [0.3, -2.8], [0, -3.9],
];

export class SeasonalLayer {
  /** Placed in world space; the model inside turns and banks. */
  readonly group = new THREE.Group();
  private readonly model = new THREE.Group();
  private readonly team: Runner[] = [];
  private readonly trailGeo = new THREE.BufferGeometry();
  private readonly trailPos = new Float32Array(TRAIL * 3);
  private readonly trailCol = new Float32Array(TRAIL * 4);
  private readonly trail: THREE.Points;
  private trailN = 0;
  private trailAcc = 0;
  private s: SeasonalState | null = null;
  private S: StepData | null = null;
  private level: number | null = null;
  private Y: (lat: number, lon: number, m: number) => number = () => 0;
  private t = 0;
  /** Today's step is on 24 / 25 Dec. */
  private day = false;
  /** Camera distance, for the size. */
  radius = 250;

  constructor(private readonly tex: Textures, private readonly still: boolean) {
    this.group.name = 'seasonal';
    this.group.visible = false;
    this.model.add(sled());
    TEAM.forEach(([x, z], i) => {
      const d = runner(i === TEAM.length - 1, i * 0.9);
      d.root.position.set(x, 0.15, z);
      this.model.add(d.root);
      this.team.push(d);
    });
    // Reins: sled front to each runner's chest.
    const reins: number[] = [];
    for (const [x, z] of TEAM) reins.push(0, 0.6, -0.7, x, 0.7, z + 0.2);
    const reinGeo = new THREE.BufferGeometry();
    reinGeo.setAttribute('position', new THREE.Float32BufferAttribute(reins, 3));
    this.model.add(new THREE.LineSegments(reinGeo, new THREE.LineBasicMaterial({ color: GOLD })));
    // A warm glow so he reads from the overview against the night scene.
    const glow = new THREE.Sprite(new THREE.SpriteMaterial({
      map: tex.soft, color: 0xffd27a, transparent: true, opacity: 0.45,
      blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    glow.scale.set(4.5, 4.5, 1);
    glow.position.set(0, 0.8, -1.4);
    this.model.add(glow);
    this.model.add(new THREE.AmbientLight(0xffffff, 1.4));
    const sun = new THREE.DirectionalLight(0xfff2dd, 2.2);
    sun.position.set(-2, 4, 1);
    this.model.add(sun);
    this.model.add(sun.target);
    this.group.add(this.model);
    this.group.renderOrder = 8;

    this.trailGeo.setAttribute('position', new THREE.BufferAttribute(this.trailPos, 3));
    this.trailGeo.setAttribute('color', new THREE.BufferAttribute(this.trailCol, 4));
    this.trail = new THREE.Points(this.trailGeo, new THREE.PointsMaterial({
      map: tex.soft, size: 0.9, vertexColors: true, transparent: true,
      depthWrite: false, blending: THREE.AdditiveBlending,
    }));
    this.trail.frustumCulled = false;
    this.trail.name = 'seasonal-trail';
    this.trail.visible = false;
  }

  /** The trail lives in world space, beside `group`. */
  get trailObject(): THREE.Object3D {
    return this.trail;
  }

  /** On 24 / 25 Dec and with a step to fly over. */
  get active(): boolean {
    return this.day && !!this.S;
  }

  /** Whether he moves (and so keeps the render loop going). */
  get moving(): boolean {
    return this.active && !this.still;
  }

  /** Point him at a step. He keeps his place across steps of the same day
   *  (an hour scrub should not teleport him), unless it is off the lattice. */
  set(S: StepData | null, Y: (lat: number, lon: number, m: number) => number): void {
    this.S = S;
    this.Y = Y;
    this.day = !!S && isSeasonalDay(S.header.valid);
    if (!S || !this.day) return;
    this.level = seasonalLevel(S.u.keys());
    const G = S.G;
    const s = this.s;
    const inside = s && s.lat >= G.lat0 && s.lat <= G.lat0 + (G.nlat - 1) * G.dlat
      && s.lon >= G.lon0 && s.lon <= G.lon0 + (G.nlon - 1) * G.dlon;
    if (!inside) {
      this.s = seasonalStart(G);
      this.trailN = 0;
    }
    this.place();
  }

  private height(lat: number, lon: number): number {
    const S = this.S!;
    const L = this.level;
    const i = L == null ? -1 : S.levelIndex(L);
    let m = SEASONAL_FALLBACK_M;
    if (i >= 0) {
      const G = S.G;
      const gh = S.gh[i];
      // Nearest cell, enough for a sled.
      const r = Math.round((lat - G.lat0) / G.dlat);
      const c = Math.round((lon - G.lon0) / G.dlon);
      const h = r >= 0 && r < G.nlat && c >= 0 && c < G.nlon ? gh[r * G.nlon + c] : NaN;
      if (Number.isFinite(h)) m = h;
    }
    return this.Y(lat, lon, m);
  }

  /** Move and pose for this frame. Returns whether anything changed. */
  update(dt: number): boolean {
    if (!this.active || !this.s) return false;
    if (this.still) { this.place(); return false; }
    this.t += dt;
    const S = this.S!;
    const L = this.level;
    seasonalStep(this.s, S.G, L == null ? null : S.u.get(L) ?? null, L == null ? null : S.v.get(L) ?? null, dt);
    this.place();
    // Trail: a point every TRAIL_DT at the sled, fading with age.
    this.trailAcc += dt;
    if (this.trailAcc >= TRAIL_DT) {
      this.trailAcc = 0;
      this.trailPos.copyWithin(3, 0, (TRAIL - 1) * 3);
      const k = this.size();
      // Behind the sled, not inside it.
      const back = 0.9 * k;
      this.trailPos[0] = this.group.position.x - Math.sin(this.s.track) * back;
      this.trailPos[1] = this.group.position.y + 0.4 * k;
      this.trailPos[2] = this.group.position.z + Math.cos(this.s.track) * back;
      this.trailN = Math.min(TRAIL, this.trailN + 1);
    }
    for (let i = 0; i < TRAIL; i++) {
      const a = i < this.trailN ? (1 - i / TRAIL) * 0.8 : 0;
      // Gold to white, twinkling.
      const tw = 0.75 + 0.25 * Math.sin(this.t * 14 + i * 1.7);
      this.trailCol.set([1, 0.85 + 0.15 * (i / TRAIL), 0.55 + 0.45 * (i / TRAIL), a * tw], i * 4);
    }
    (this.trail.material as THREE.PointsMaterial).size = 0.9 * this.size() / SIZE_AT_OVERVIEW;
    this.trailGeo.attributes.position.needsUpdate = true;
    this.trailGeo.attributes.color.needsUpdate = true;
    // Gallop: legs swing, the team bobs.
    for (const d of this.team) {
      const w = this.t * 9 + d.phase;
      d.root.position.y = 0.15 + Math.abs(Math.sin(w)) * 0.12;
      d.legs.forEach((leg, j) => { leg.rotation.x = Math.sin(w + (j < 2 ? 0 : Math.PI)) * 0.6; });
    }
    return true;
  }

  private size(): number {
    return SIZE_AT_OVERVIEW * Math.min(1.4, Math.max(0.1, this.radius / 250));
  }

  private place(): void {
    const s = this.s;
    if (!s || !this.S) return;
    const k = this.size();
    this.group.position.set(px(s.lon), this.height(s.lat, s.lon) + 0.6 * k, pz(s.lat));
    this.group.scale.setScalar(k);
    // Model faces −z (north at track 0); bank into the turn.
    this.model.rotation.set(0, -s.track, 0, 'YXZ');
    this.model.rotation.z = Math.max(-0.5, Math.min(0.5, -s.turn * 0.35));
  }

  /** Shown or not (the scene decides: day, user switch, handover). */
  setVisible(v: boolean): void {
    // Coming back into view: drop the old trail, or its first frame streaks
    // across wherever he drifted while hidden.
    if (v && !this.group.visible) this.trailN = 0;
    this.group.visible = v;
    this.trail.visible = v && !this.still;
  }

  dispose(): void {
    disposeTree(this.group, new Set([this.tex.soft]));
    this.trailGeo.dispose();
    (this.trail.material as THREE.Material).dispose();
  }
}
