/** The flight's route in the 3D scene (#1089): a tube at true altitude on the
 *  scene's exaggeration and dip, a translucent curtain down to the ground so
 *  the profile reads, an "x-ray" copy drawn through cloud and terrain (without
 *  it the route vanishes inside the weather), and the aircraft at the scene's
 *  valid time. Parts more than ROUTE_FADE_H from that time are toned down
 *  (the scene is one moment, the flight is not) but stay readable end to end:
 *  on a 5 h flight they are most of the route. */

import * as THREE from 'three';
import { px, pz } from '../step-data';
import { nearSceneTime, routePositionAt, type Route3D } from '../route';
import type { BuildCtx } from './common';

export const ROUTE_COLOUR = 0xffc21a;
const FT = 0.3048;
/** Tube radius as a fraction of the route camera's distance: the same
 *  thickness on screen for a short or a long route at its own framing. */
export const TUBE_R_PER_R = 0.0045;
const XRAY_OPACITY = 0.5;
/** Tube and curtain opacity near the scene's time, and away from it. */
const NEAR = { tube: 1, curtain: 0.16 };
const FAR = { tube: 0.65, curtain: 0.1 };

interface P { v: THREE.Vector3; g: number; t: number }

function tube(pts: THREE.Vector3[], radius: number, opacity: number): THREE.Group {
  const path = new THREE.CurvePath<THREE.Vector3>();
  for (let i = 1; i < pts.length; i++) path.add(new THREE.LineCurve3(pts[i - 1], pts[i]));
  const geo = new THREE.TubeGeometry(path, Math.max(8, pts.length * 4), radius, 6, false);
  const g = new THREE.Group();
  g.add(new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
    color: ROUTE_COLOUR, transparent: opacity < 1, opacity, depthWrite: opacity >= 1,
  })));
  const x = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
    color: ROUTE_COLOUR, transparent: true, opacity: opacity * XRAY_OPACITY, depthTest: false, depthWrite: false,
  }));
  x.renderOrder = 20;
  g.add(x);
  return g;
}

function curtain(run: P[], opacity: number): THREE.Mesh {
  const pos: number[] = [];
  for (let i = 1; i < run.length; i++) {
    const a = run[i - 1]; const b = run[i];
    pos.push(a.v.x, a.g, a.v.z, b.v.x, b.g, b.v.z, b.v.x, b.v.y, b.v.z,
      a.v.x, a.g, a.v.z, b.v.x, b.v.y, b.v.z, a.v.x, a.v.y, a.v.z);
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  return new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
    color: ROUTE_COLOUR, transparent: true, opacity, side: THREE.DoubleSide, depthWrite: false,
  }));
}

/** The route group for the scene. `sceneT`: the scene's valid time in seconds
 *  after departure. `camR`: the route camera's distance, for the thickness. */
export function buildRoute(ctx: BuildCtx, R: Route3D, sceneT: number, camR: number): THREE.Group {
  const g = new THREE.Group();
  const P: P[] = R.samples.map(([la, lo, ft, t]) => ({
    v: new THREE.Vector3(px(lo), ctx.Y(la, lo, ft * FT), pz(la)), g: ctx.ground(la, lo), t,
  }));
  if (P.length < 2) return g;
  const radius = Math.max(0.03, camR * TUBE_R_PER_R);
  // Runs of near / far samples, sharing their boundary sample.
  let run: P[] = [P[0]];
  let cur = nearSceneTime(P[0].t, sceneT);
  const flush = (): void => {
    if (run.length < 2) return;
    const o = cur ? NEAR : FAR;
    g.add(tube(run.map((p) => p.v), radius, o.tube));
    g.add(curtain(run, o.curtain));
  };
  for (let i = 1; i < P.length; i++) {
    run.push(P[i]);
    const n = nearSceneTime(P[i].t, sceneT);
    if (n !== cur) { flush(); run = [P[i]]; cur = n; }
  }
  flush();
  // Stems at departure, arrival and under the aircraft, so they read against the ground.
  const stems: number[] = [];
  for (const p of [P[0], P[P.length - 1]]) stems.push(p.v.x, p.g, p.v.z, p.v.x, p.v.y + radius * 4, p.v.z);
  const at = routePositionAt(R, sceneT);
  if (at) {
    const v = new THREE.Vector3(px(at.lon), ctx.Y(at.lat, at.lon, at.altFt * FT), pz(at.lat));
    const sph = new THREE.SphereGeometry(radius * 3, 16, 12);
    const m = new THREE.Mesh(sph, new THREE.MeshBasicMaterial({ color: 0xffffff }));
    m.position.copy(v);
    const mx = new THREE.Mesh(sph, new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.45, depthTest: false }));
    mx.position.copy(v);
    mx.renderOrder = 21;
    g.add(m, mx);
    stems.push(v.x, ctx.ground(at.lat, at.lon), v.z, v.x, v.y, v.z);
  }
  const sg = new THREE.BufferGeometry();
  sg.setAttribute('position', new THREE.Float32BufferAttribute(stems, 3));
  g.add(new THREE.LineSegments(sg, new THREE.LineBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.7 })));
  return g;
}

/** Lowest ground and highest path point as drawn, for the route cameras. */
export function routeHeights(ctx: BuildCtx, R: Route3D): { yLo: number; yHi: number } {
  let yLo = Infinity; let yHi = -Infinity;
  for (const [la, lo, ft] of R.samples) {
    yLo = Math.min(yLo, ctx.ground(la, lo));
    yHi = Math.max(yHi, ctx.Y(la, lo, ft * FT));
  }
  return { yLo, yHi };
}
