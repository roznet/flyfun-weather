/** A flight's route in the 3D Synoptic view (#1089): payload, time and camera
 *  rules. Pure (no three.js) so the same rules can be tested and mirrored on
 *  iOS (`A3DRoute.swift`) and Android (`A3DRoute.kt`). The server places the
 *  briefing's climb / cruise / descent path on its route
 *  (`GET /api/flights/{id}/packs/{ts}/route-3d`); nothing is computed here
 *  but interpolation between its samples. */

import { FOV_DEG, KM_PER_UNIT, type Orbit } from './step-data';

/** `[lat, lon, altitude_ft, time_s, distance_nm]`, distance order. */
export type RouteSample = [number, number, number, number, number];

export interface Route3D {
  origin: string | null;
  destination: string | null;
  departure_time: string;
  cruise_altitude_ft: number | null;
  preset?: string;
  toc_nm?: number;
  tod_nm?: number;
  total_nm?: number;
  peak_ft?: number;
  duration_s?: number;
  samples: RouteSample[];
  note: string | null;
  /** The NEWEST 3D run has the departure step: the rule of app versions from
   *  before #1142, kept for them. Read `routeCovered` instead. */
  atmos3d_covered?: boolean;
  /** A kept 3D run, the newest or an older one, has the step the view opens
   *  on (`departureStep`, #1142); when not, the entry button is greyed out
   *  with `atmos3d_note`. */
  atmos3d_kept_covered?: boolean;
  atmos3d_note?: string | null;
}

/** Whether the route view can open on this flight's departure. A server
 *  from before #1142 sends only `atmos3d_covered`; neither counts as covered. */
export const routeCovered = (R: Route3D): boolean => (R.atmos3d_kept_covered ?? R.atmos3d_covered) !== false;

/** Route parts further than this from the scene's valid time are faded. */
export const ROUTE_FADE_H = 1.5;
/** The route cameras frame the route (or this span, centred on a shorter one)
 *  at ROUTE_FRAME_FRACTION of the view, so the weather around shows. */
export const ROUTE_MIN_FRAME_NM = 250;
export const ROUTE_FRAME_FRACTION = 1 / 3;
/** "Route: side" looks down on the route from this far above the horizon. */
export const ROUTE_SIDE_ELEVATION_DEG = 20;
/** "Route: above": a steeper look-down. */
export const ROUTE_ABOVE_ELEVATION_DEG = 50;

export async function fetchRoute3D(apiBase: string, flightId: string, packTs: string): Promise<Route3D> {
  const url = `${apiBase}/flights/${encodeURIComponent(flightId)}/packs/${encodeURIComponent(packTs)}/route-3d`;
  const r = await fetch(url, { credentials: 'same-origin' });
  if (!r.ok) throw new Error(`route ${r.status}`);
  return (await r.json()) as Route3D;
}

export const departureMs = (R: Route3D): number => new Date(R.departure_time).getTime();
export const routeDurationS = (R: Route3D): number => (R.samples.length ? R.samples[R.samples.length - 1][3] : 0);

/** Position on the path `t` seconds after departure; null outside the flight. */
export function routePositionAt(R: Route3D, t: number): { lat: number; lon: number; altFt: number } | null {
  const s = R.samples;
  if (s.length < 2 || !(t >= s[0][3]) || t > s[s.length - 1][3]) return null;
  for (let i = 1; i < s.length; i++) {
    if (s[i][3] < t) continue;
    const a = s[i - 1]; const b = s[i];
    const f = b[3] === a[3] ? 0 : (t - a[3]) / (b[3] - a[3]);
    return { lat: a[0] + (b[0] - a[0]) * f, lon: a[1] + (b[1] - a[1]) * f, altFt: a[2] + (b[2] - a[2]) * f };
  }
  return null;
}

/** Whether a sample is within the fade window of the scene's time. */
export const nearSceneTime = (tS: number, sceneT: number | null): boolean =>
  sceneT == null || Math.abs(tS - sceneT) <= ROUTE_FADE_H * 3600;

/** The run's step (hours after init, multiple of `stride`) nearest `targetMs`;
 *  a tie goes to the earlier step. Null when outside `[0, maxH]`. */
export function nearestStepHour(initMs: number, targetMs: number, stride: number, maxH: number): number | null {
  const k = Math.ceil((targetMs - initMs) / 3_600_000 / stride - 0.5);
  const h = k * stride;
  return h >= 0 && h <= maxH ? h : null;
}

/** "Aircraft at +0:40", "not yet departed (0:20 to go)", "landed 0:10 ago". */
export function aircraftText(R: Route3D, sceneValidMs: number): string {
  const hm = (s: number): string => {
    const m = Math.round(Math.abs(s) / 60);
    return `${Math.floor(m / 60)}:${String(m % 60).padStart(2, '0')}`;
  };
  const t = (sceneValidMs - departureMs(R)) / 1000;
  const dur = routeDurationS(R);
  if (t < 0) return `aircraft not yet departed (${hm(-t)} to go)`;
  if (t > dur) return `aircraft landed ${hm(t - dur)} ago`;
  return `aircraft at +${hm(t)}`;
}

/** The two route cameras. Inputs in scene units: route ends (x, z), the lowest
 *  ground and highest path point as drawn (pressure dip included), and the
 *  view's aspect. "Route: side" looks square onto the route with departure on
 *  the left. */
export function routeOrbits(
  ax: number, az: number, bx: number, bz: number, yLo: number, yHi: number, aspect: number,
): { side: Orbit; above: Orbit } {
  const dx = bx - ax; const dz = bz - az;
  const len = Math.hypot(dx, dz);
  const minLen = (ROUTE_MIN_FRAME_NM * 1.852) / KM_PER_UNIT;
  const a = Math.max(aspect, 0.1);
  const need = Math.max(len, minLen, (yHi - yLo) * a) / ROUTE_FRAME_FRACTION;
  const r = need / (2 * Math.tan((FOV_DEG * Math.PI) / 360) * a);
  // The camera sits at (sin th, cos th) ∝ (−dz, dx) from the target: on the
  // right of the direction of flight, looking across it, so departure is on
  // the left (an eastbound route seen from the south, +z being south).
  const th = Math.atan2(-dz, dx);
  const base = { tx: (ax + bx) / 2, ty: (yLo + yHi) / 2, tz: (az + bz) / 2, th };
  const ph = (e: number): number => ((90 - e) * Math.PI) / 180;
  return {
    side: { ...base, r, ph: ph(ROUTE_SIDE_ELEVATION_DEG) },
    above: { ...base, r: r * 1.1, ph: ph(ROUTE_ABOVE_ELEVATION_DEG) },
  };
}
