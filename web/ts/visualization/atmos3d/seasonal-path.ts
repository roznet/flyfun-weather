/** Seasonal visitor (#1111): the pure parts, no three.js (unit-tested).
 *
 * On steps whose valid time falls on 24 or 25 December (UTC), the 3D scene
 * flies a seasonal visitor above all the weather on a random wandering path,
 * eased back towards the middle of the lattice as it nears an edge. It does
 * not follow the wind: a December jet outruns any display speed slow enough
 * to follow and pinned him on the downwind edge. Seasonal fun only: nothing
 * here is weather, and the legend says so. */

import type { Grid } from './step-data';

/** Height used when the step has no cloud level, m. */
export const SEASONAL_FALLBACK_M = 9000;
/** Clearance above the step's highest weather (cloud levels, tower tops), m. */
export const SEASONAL_CLEARANCE_M = 2000;
/** Ground speed, degrees of latitude per second: Europe in about 90 s. */
export const SEASONAL_DEG_PER_S = 0.6;
/** How much the heading wanders: a random walk with kicks scaled by √dt, so
 *  the meander is the same at any frame rate (heading spread ≈ 0.5·√t rad). */
export const SEASONAL_WANDER = 0.9;
/** Margin from the lattice edge, degrees, over which he is eased back: the
 *  pull home grows from nothing at the margin to full at the edge, so there is
 *  no line he flickers across. */
export const SEASONAL_EDGE_DEG = 8;
/** Turn rate towards the middle at the edge itself, rad/s. */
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

/** The one height he flies at on a step, m: `SEASONAL_CLEARANCE_M` above the
 *  highest weather drawn anywhere (the top level's geopotential, every tower
 *  top), so no cloud or anvil ever hides him wherever he goes. */
export function seasonalCruiseM(topGh: ArrayLike<number> | null, towerTops: Iterable<number>): number {
  let top = SEASONAL_FALLBACK_M;
  if (topGh) for (let i = 0; i < topGh.length; i++) if (topGh[i] > top) top = topGh[i];
  for (const t of towerTops) if (Number.isFinite(t) && t > top) top = t;
  return top + SEASONAL_CLEARANCE_M;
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

/** How far into the edge margin a point is: 0 at `SEASONAL_EDGE_DEG` or more
 *  from every side, 1 on the edge. Longitude margins in degrees of longitude. */
export function seasonalEdgeness(G: Grid, lat: number, lon: number): number {
  const latMax = G.lat0 + (G.nlat - 1) * G.dlat;
  const lonMax = G.lon0 + (G.nlon - 1) * G.dlon;
  const near = Math.min(lat - G.lat0, latMax - lat, lon - G.lon0, lonMax - lon);
  return Math.min(1, Math.max(0, 1 - near / SEASONAL_EDGE_DEG));
}

/** Smallest signed angle from a to b, radians. */
export function angleTo(a: number, b: number): number {
  let d = (b - a) % (2 * Math.PI);
  if (d > Math.PI) d -= 2 * Math.PI;
  if (d < -Math.PI) d += 2 * Math.PI;
  return d;
}

/** Advance one frame. `rand` returns [0, 1) (injected for tests). Mutates
 *  and returns `s`. */
export function seasonalStep(
  s: SeasonalState, G: Grid, dt: number, rand: () => number = Math.random,
): SeasonalState {
  const latMax = G.lat0 + (G.nlat - 1) * G.dlat;
  const lonMax = G.lon0 + (G.nlon - 1) * G.dlon;
  const midLat = (G.lat0 + latMax) / 2;
  const midLon = (G.lon0 + lonMax) / 2;
  // 0 well inside, rising to 1 at the edge.
  const edge = seasonalEdgeness(G, s.lat, s.lon);
  if (edge > 0) {
    // Turn towards the middle (cos(lat) for east-west), harder the closer he
    // is; the wander fades out as the pull takes over.
    const home = Math.atan2((midLon - s.lon) * Math.cos((s.lat * Math.PI) / 180), midLat - s.lat);
    const d = angleTo(s.heading, home);
    s.heading += Math.sign(d) * Math.min(Math.abs(d), SEASONAL_TURN * edge * dt);
  }
  s.heading += (rand() - 0.5) * 2 * SEASONAL_WANDER * (1 - edge) * Math.sqrt(Math.max(0, dt));
  const step = SEASONAL_DEG_PER_S * dt;
  s.lat += Math.cos(s.heading) * step;
  s.lon += (Math.sin(s.heading) * step) / Math.max(0.2, Math.cos((s.lat * Math.PI) / 180));
  // Never outside the lattice, whatever happens.
  s.lat = Math.min(latMax, Math.max(G.lat0, s.lat));
  s.lon = Math.min(lonMax, Math.max(G.lon0, s.lon));
  // The sled follows the heading, eased so it does not snap round.
  const turn = angleTo(s.track, s.heading) * Math.min(1, dt * 3);
  s.track += turn;
  s.turn = dt > 0 ? turn / dt : 0;
  return s;
}
