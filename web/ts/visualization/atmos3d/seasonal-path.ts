/** Seasonal visitor (#1111): the pure parts, no three.js (unit-tested).
 *
 * On steps whose valid time falls on 24 or 25 December (UTC), the 3D scene
 * flies a small seasonal visitor. It rides the step's own wind at `SEASONAL_LEVEL` plus a
 * slow random wander, and turns back towards the middle of the lattice when
 * it nears an edge or leaves the data. Seasonal fun only: nothing here is
 * weather, and the legend says so. */

import { bilinear, type Grid } from './step-data';

/** Pressure level ridden (FL300, near the jet). Falls back to the highest
 *  wind level the step carries. */
export const SEASONAL_LEVEL = 300;
/** Height used when the step has no geopotential at the ridden level, m. */
export const SEASONAL_FALLBACK_M = 9000;
/** Display speed: degrees per (m/s · s). Slower than the wind ribbons so he
 *  can be followed: 50 m/s crosses Europe in about a minute. */
export const SEASONAL_SPEED = 0.012;
/** Own airspeed added along his heading, m/s, so he never stalls in a calm. */
export const SEASONAL_AIRSPEED = 25;
/** How fast the heading wanders, rad/s (random walk). */
export const SEASONAL_WANDER = 0.9;
/** Distance from the lattice edge, degrees, inside which he turns back. */
export const SEASONAL_EDGE_DEG = 4;
/** Turn rate towards the middle when near an edge, rad/s. */
export const SEASONAL_TURN = 1.6;
/** localStorage key: '0' when the user hid him. */
export const SEASONAL_STORAGE_KEY = 'a3d.seasonal';

/** Whether a valid time (ISO) is on 24 or 25 December, UTC. */
export function isSeasonalDay(validIso: string | null | undefined): boolean {
  if (!validIso) return false;
  const d = new Date(validIso);
  if (Number.isNaN(d.getTime())) return false;
  return d.getUTCMonth() === 11 && (d.getUTCDate() === 24 || d.getUTCDate() === 25);
}

/** The level the visitor rides: `SEASONAL_LEVEL` if the step has its wind, else the
 *  highest (lowest pressure) wind level it has, else null (no wind: he only
 *  wanders). */
export function seasonalLevel(windLevels: Iterable<number>): number | null {
  let best: number | null = null;
  for (const L of windLevels) {
    if (L === SEASONAL_LEVEL) return L;
    if (best === null || L < best) best = L;
  }
  return best;
}

export interface SeasonalState {
  lat: number;
  lon: number;
  /** Heading of his own airspeed, radians, 0 = north, clockwise. */
  heading: number;
  /** Ground track direction, radians (0 = north, clockwise), for drawing. */
  track: number;
  /** Turn rate of the track, rad/s (for the bank). */
  turn: number;
}

/** Where he starts: middle of the lattice, heading east. */
export function seasonalStart(G: Grid): SeasonalState {
  return {
    lat: G.lat0 + ((G.nlat - 1) * G.dlat) / 2,
    lon: G.lon0 + ((G.nlon - 1) * G.dlon) / 2,
    heading: Math.PI / 2,
    track: Math.PI / 2,
    turn: 0,
  };
}

/** Smallest signed angle from a to b, radians. */
export function angleTo(a: number, b: number): number {
  let d = (b - a) % (2 * Math.PI);
  if (d > Math.PI) d -= 2 * Math.PI;
  if (d < -Math.PI) d += 2 * Math.PI;
  return d;
}

/** Advance one frame. `u`/`v` are the ridden level's wind (null: none);
 *  `rand` returns [0, 1) (injected for tests). Mutates and returns `s`. */
export function seasonalStep(
  s: SeasonalState, G: Grid, u: ArrayLike<number> | null, v: ArrayLike<number> | null, dt: number,
  rand: () => number = Math.random,
): SeasonalState {
  const latMax = G.lat0 + (G.nlat - 1) * G.dlat;
  const lonMax = G.lon0 + (G.nlon - 1) * G.dlon;
  const midLat = (G.lat0 + latMax) / 2;
  const midLon = (G.lon0 + lonMax) / 2;
  let wu = u ? bilinear(u, G, s.lat, s.lon) : 0;
  let wv = v ? bilinear(v, G, s.lat, s.lon) : 0;
  const noData = Number.isNaN(wu) || Number.isNaN(wv);
  if (noData) { wu = 0; wv = 0; }
  const nearEdge = noData
    || s.lat < G.lat0 + SEASONAL_EDGE_DEG || s.lat > latMax - SEASONAL_EDGE_DEG
    || s.lon < G.lon0 + SEASONAL_EDGE_DEG || s.lon > lonMax - SEASONAL_EDGE_DEG;
  if (nearEdge) {
    // Turn his own heading towards the middle (cos(lat) for east-west).
    const home = Math.atan2((midLon - s.lon) * Math.cos((s.lat * Math.PI) / 180), midLat - s.lat);
    const d = angleTo(s.heading, home);
    s.heading += Math.sign(d) * Math.min(Math.abs(d), SEASONAL_TURN * dt);
  } else {
    s.heading += (rand() - 0.5) * 2 * SEASONAL_WANDER * dt;
  }
  // Near an edge the wind may push him out faster than he turns: only his
  // airspeed carries him there, at double speed, until he is back inside.
  const wk = nearEdge ? 0 : 1;
  const air = nearEdge ? SEASONAL_AIRSPEED * 2 : SEASONAL_AIRSPEED;
  const ve = wu * wk + air * Math.sin(s.heading);
  const vn = wv * wk + air * Math.cos(s.heading);
  s.lat += vn * SEASONAL_SPEED * dt;
  s.lon += (ve * SEASONAL_SPEED * dt) / Math.max(0.2, Math.cos((s.lat * Math.PI) / 180));
  // Never far outside the lattice, whatever happens.
  s.lat = Math.min(latMax, Math.max(G.lat0, s.lat));
  s.lon = Math.min(lonMax, Math.max(G.lon0, s.lon));
  if (Math.hypot(ve, vn) > 0.1) {
    const track = Math.atan2(ve, vn);
    const d = angleTo(s.track, track);
    // Eased so the sled does not snap round when the wind changes.
    const turn = d * Math.min(1, dt * 3);
    s.track += turn;
    s.turn = dt > 0 ? turn / dt : 0;
  }
  return s;
}
