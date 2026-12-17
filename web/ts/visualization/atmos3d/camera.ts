/** The camera as a short string, for the talks embed (#1114): a slide names
 *  the view it opens on (`&cam=`), a parent frame moves it (`wb-embed:camera`),
 *  and the page copies the current one back so a framing found by hand can be
 *  pasted into a slide. No three.js: unit-tested in node.
 *
 *  Two forms:
 *  - a preset name (`Overview`, `Route: side`, …: `PRESET_NAMES`), matched
 *    without regard to case;
 *  - `lat,lon,widthKm,heading,tilt[,altKm]`: the point looked at (degrees),
 *    the visible width there (km across the canvas), the orbit angles in
 *    degrees (`heading` = `Orbit.th`, the camera's bearing around the point,
 *    0 = seen from the south looking north; `tilt` = `Orbit.ph`, from straight
 *    down, 0 = overhead), and the height of the point looked at (km of real
 *    height at the page's vertical exaggeration; 0 when left out).
 *
 *  The exact form is geographic, so it holds across fixtures (the projection
 *  is fixed, see `px` / `pz`) and window sizes (the width is kept, not the
 *  distance). It is rounded to 3 decimals of a degree (~100 m), 0.1 km of
 *  width, 0.1° of angle and 10 m of height. */

import {
  FOV_DEG, KM_PER_UNIT, R_MAX, R_MIN, TOP_PH, latOf, lonOf, px, pz, unitsPerMetre, viewWidthKm, type Orbit,
} from './step-data';

export const PRESET_NAMES = [
  'Overview', 'Lowest low', 'Longest front near the view centre', 'Route: side', 'Route: above',
] as const;
export type PresetName = (typeof PRESET_NAMES)[number];

/** Steepest tilt a camera string may ask for: the pointer's own limit (1.5 rad). */
export const TILT_MAX_DEG = (1.5 * 180) / Math.PI;

export interface ExactCam {
  lat: number;
  lon: number;
  widthKm: number;
  heading: number;
  tilt: number;
  altKm: number;
}

export type CamSpec = { preset: PresetName } | ExactCam;

const DEG = Math.PI / 180;

const round = (v: number, d: number): number => {
  const k = 10 ** d;
  const r = Math.round(v * k) / k;
  return Object.is(r, -0) ? 0 : r;
};

/** Parse a `cam` value; null when it is neither a preset nor a valid camera. */
export function parseCam(value: string | null | undefined): CamSpec | null {
  const s = (value ?? '').trim();
  if (!s) return null;
  const preset = PRESET_NAMES.find((p) => p.toLowerCase() === s.toLowerCase());
  if (preset) return { preset };
  const parts = s.split(',');
  if (parts.length < 5 || parts.length > 6) return null;
  if (parts.some((p) => p.trim() === '')) return null;
  const n = parts.map(Number);
  if (n.some((v) => !Number.isFinite(v))) return null;
  const [lat, lon, widthKm, heading, tilt, altKm = 0] = n;
  if (Math.abs(lat) > 90 || Math.abs(lon) > 180 || widthKm <= 0 || tilt < 0 || tilt > 90) return null;
  return { lat, lon, widthKm, heading, tilt, altKm };
}

/** The orbit an exact camera names, at this canvas aspect and vertical
 *  exaggeration. The distance is clamped to the scene's zoom range and the
 *  tilt to the pointer's; a tilt of 0 is the near-vertical `TOP_PH`, which
 *  keeps north up. */
export function camOrbit(c: ExactCam, aspect: number, vex: number): Orbit {
  const a = aspect || 1;
  const r = c.widthKm / KM_PER_UNIT / (2 * Math.tan((FOV_DEG * Math.PI) / 360) * a);
  return {
    tx: px(c.lon),
    ty: (c.altKm * 1000) * unitsPerMetre(vex),
    tz: pz(c.lat),
    r: Math.min(R_MAX, Math.max(R_MIN, r)),
    th: c.heading * DEG,
    ph: Math.max(TOP_PH, Math.min(TILT_MAX_DEG, c.tilt) * DEG),
  };
}

/** The exact camera string of an orbit (`parseCam` reads it back). */
export function formatCam(o: Orbit, aspect: number, vex: number): string {
  // Heading in (-180, 180]: the orbit's th winds freely as the user turns.
  let h = (o.th / DEG) % 360;
  if (h > 180) h -= 360;
  if (h <= -180) h += 360;
  const alt = o.ty / unitsPerMetre(vex) / 1000;
  const parts = [
    round(latOf(o.tz), 3), round(lonOf(o.tx), 3), round(viewWidthKm(o.r, aspect || 1), 1),
    round(h, 1), o.ph <= TOP_PH ? 0 : round(o.ph / DEG, 1), // overhead reads back as 0
  ];
  const altR = round(alt, 2);
  if (altR !== 0) parts.push(altR);
  return parts.join(',');
}
