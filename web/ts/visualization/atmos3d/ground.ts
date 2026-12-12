/** The 3D scene's ground look as plain functions (no three.js), shared by the
 *  3D paper (`layers/paper.ts`) and the 2D "Model relief" basemap
 *  (`visualization/relief-basemap.ts`, #1080), so the two draw the same land,
 *  sea and shading.
 *
 *  Colours are in the renderer's linear working space, as three.js holds them
 *  (`new THREE.Color(hex)` converts sRGB to linear); the 2D canvas converts
 *  back with `linearToSrgb8`, which is what the WebGL output step does. */

export interface LandGrid {
  lat0: number; lon0: number; dlat: number; dlon: number; nlat: number; nlon: number;
  /** Land fraction 0 (sea) … 255 (land), row-major from lat0 northward. */
  frac: Uint8Array;
}

export interface Basemap {
  coast: number[][];   // [lon, lat, lon, lat, …] per line, degrees
  borders: number[][];
  land: LandGrid | null;
}

/** Bilinear land fraction in [0, 1]; outside the grid counts as sea. */
export function landAt(g: LandGrid, lat: number, lon: number): number {
  const fi = (lat - g.lat0) / g.dlat;
  const fj = (lon - g.lon0) / g.dlon;
  if (!(fi >= 0 && fj >= 0 && fi <= g.nlat - 1 && fj <= g.nlon - 1)) return 0;
  const i = Math.min(g.nlat - 2, Math.floor(fi)); const j = Math.min(g.nlon - 2, Math.floor(fj));
  const a = fi - i; const b = fj - j;
  const v = (ii: number, jj: number): number => g.frac[ii * g.nlon + jj];
  return ((1 - a) * ((1 - b) * v(i, j) + b * v(i, j + 1)) + a * ((1 - b) * v(i + 1, j) + b * v(i + 1, j + 1))) / 255;
}

/** The basemap's land grid; null when its size does not match its own shape. */
export function decodeLand(d: Omit<LandGrid, 'frac'> & { b64: string }): LandGrid | null {
  const bin = atob(d.b64);
  if (bin.length !== d.nlat * d.nlon) return null;
  const frac = new Uint8Array(bin.length);
  for (let k = 0; k < bin.length; k++) frac[k] = bin.charCodeAt(k);
  const { b64: _b64, ...geom } = d;
  return { ...geom, frac };
}

/** `web/geo/atmos3d-basemap.json` as both views read it (coordinates scaled
 *  back to degrees). */
export function parseBasemap(d: {
  scale: number; coast: number[][]; borders: number[][];
  land?: Omit<LandGrid, 'frac'> & { b64: string };
}): Basemap {
  const f = (lines: number[][]): number[][] => lines.map((l) => l.map((v) => v / d.scale));
  return { coast: f(d.coast), borders: f(d.borders), land: d.land ? decodeLand(d.land) : null };
}

export type RGB = [number, number, number];

const toLinear = (c: number): number => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const toSrgb = (c: number): number => (c <= 0.0031308 ? c * 12.92 : 1.055 * c ** (1 / 2.4) - 0.055);

/** sRGB hex → linear RGB (what `new THREE.Color(hex)` holds). */
export function linearRgb(hex: number): RGB {
  return [toLinear(((hex >> 16) & 255) / 255), toLinear(((hex >> 8) & 255) / 255), toLinear((hex & 255) / 255)];
}

/** Linear RGB (any value, clamped) → 8-bit sRGB, as the WebGL output does. */
export function linearToSrgb8(c: RGB): [number, number, number] {
  const q = (v: number): number => Math.round(255 * toSrgb(Math.min(1, Math.max(0, v))));
  return [q(c[0]), q(c[1]), q(c[2])];
}

export const mix = (a: RGB, b: RGB, t: number): RGB =>
  [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];

/** Muted, mid-dark ground so white cloud is the brightest thing in the scene
 *  and the front colours (red / blue / purple) keep their contrast. */
export const PAPER = {
  sea: linearRgb(0x34505f),
  land: linearRgb(0x5f6b52),      // lowland sage
  landMid: linearRgb(0x7d7356),   // ~1000 m, tan
  landHigh: linearRgb(0x8a8682),  // ≥ 2500 m, rock grey
  wideSea: linearRgb(0x2c434f),   // pressure-only frame: same hues, darker and greyer
  wideLand: linearRgb(0x4f5747),
  unknown: linearRgb(0x4a5a5c),   // no land mask (basemap failed to load)
};

/** Scene background (sRGB), also the 2D relief map's background. */
export const BG_HEX = 0x10191e;
/** Coast and border lines (sRGB) and their opacities, in both views. */
export const COAST_HEX = 0xd3dde2;
export const COAST_OPACITY = 0.7;
export const BORDER_HEX = 0xc4ccd1;
export const BORDER_OPACITY = 0.45;
export const GRATICULE_HEX = 0xb9c4ca;
export const GRATICULE_OPACITY = 0.18;

/** Ground colour at a height above the sea, for a land fraction. */
export function groundColour(land: number, zM: number): RGB {
  const t = Math.min(1, Math.max(0, zM) / 2500);
  const relief = t < 0.4 ? mix(PAPER.land, PAPER.landMid, t / 0.4) : mix(PAPER.landMid, PAPER.landHigh, (t - 0.4) / 0.6);
  return mix(PAPER.sea, relief, land);
}

/** Light from the north-west, high (the cartographic convention); in scene
 *  axes x east, y up, z south. */
const SUN = ((): [number, number, number] => {
  const v: [number, number, number] = [-1, 1.4, -1];
  const n = Math.hypot(...v);
  return [v[0] / n, v[1] / n, v[2] / n];
})();
const SHADE_GAIN = 2.2;

/** Colour factor for a surface normal (x east, y up, z south, any length,
 *  either orientation): level ground 1, slopes facing the light brighten, the
 *  others darken. */
export function shadeFactor(nx: number, ny: number, nz: number): number {
  if (ny < 0) { nx = -nx; ny = -ny; nz = -nz; } // winding may face down
  const len = Math.hypot(nx, ny, nz) || 1;
  const d = (nx * SUN[0] + ny * SUN[1] + nz * SUN[2]) / len;
  return Math.min(1.6, Math.max(0.45, 1 + SHADE_GAIN * (d - SUN[1])));
}
