/** "Model relief" basemap for the 2D Synoptic map (#1080): the 3D scene's
 *  ground (land/sea from the Natural Earth mask, model terrain, NW hillshade,
 *  coast / border / graticule lines) drawn flat, on the 3D scene's own
 *  projection, so switching 2D → 3D starts from the same picture.
 *
 *  Projection: the lat/lon grid scaled at 47°N (`px` / `pz` in
 *  `atmos3d/step-data.ts`), in km. Leaflet's zoom scale is chosen so a zoom
 *  level shows the same km per pixel as Web Mercator at 47°N, so `syn.view`
 *  means about the same area on either basemap.
 *
 *  Because the projection is linear in lat/lon, the ground is one image
 *  placed by its lat/lon bounds: exact, and drawn once per model.
 *
 *  No three.js and no Leaflet value import at module level: the math and the
 *  pixel builder are unit-tested in node. */

import type * as Leaflet from 'leaflet';
import {
  BG_HEX, PAPER, groundColour, landAt, linearToSrgb8, mix, shadeFactor, type Basemap, type RGB,
} from './atmos3d/ground';
import { COS47, KM_PER_DEG, KM_PER_UNIT, latOf, lonOf, px, pz, unitsPerMetre } from './atmos3d/step-data';

// --- Projection --------------------------------------------------------------

/** Relief projection, km: x east, y north, origin (LAT0, LON0). Same as the 3D
 *  scene's `px` / `-pz` times `KM_PER_UNIT`. */
export function reliefProject(lat: number, lon: number): { x: number; y: number } {
  return { x: px(lon) * KM_PER_UNIT, y: -pz(lat) * KM_PER_UNIT };
}

export function reliefUnproject(x: number, y: number): { lat: number; lon: number } {
  return { lat: latOf(-y / KM_PER_UNIT), lon: lonOf(x / KM_PER_UNIT) };
}

/** Screen pixels per km at zoom 0: Web Mercator's (256 px for 360°) at 47°N. */
export const RELIEF_PX_PER_KM_Z0 = 256 / (360 * KM_PER_DEG * COS47);

export const reliefPxPerKm = (zoom: number): number => RELIEF_PX_PER_KM_Z0 * 2 ** zoom;

/** The zoom (fractional) at which `widthPx` screen pixels span `widthKm`. */
export const reliefZoomForWidth = (widthPx: number, widthKm: number): number =>
  Math.log2(widthPx / widthKm / RELIEF_PX_PER_KM_Z0);

/** Zoom range: the whole wide frame on a small screen, down to one 0.25° cell
 *  (~19 km east-west at 47°N) ≈ 20 px. The relief is the Synoptic default, so
 *  it zooms as far as the 0.25° Hewson grid is worth reading; past that, the
 *  tile map. */
export const RELIEF_MIN_ZOOM = 3;
export const RELIEF_MAX_ZOOM = 7;

/** The relief map's whole zoom level that shows about `widthKm` across
 *  `widthPx`, within the zoom range. */
export function reliefZoomFor(widthPx: number, widthKm: number): number {
  const z = Math.round(reliefZoomForWidth(widthPx, widthKm));
  return Math.min(RELIEF_MAX_ZOOM, Math.max(RELIEF_MIN_ZOOM, z));
}

/** `widthKm` snapped to what `widthPx` shows at that whole zoom level: the
 *  3D → 2D return flight lands on it, so the swap has no jump in scale. */
export const snapReliefWidthKm = (widthPx: number, widthKm: number): number =>
  widthPx / reliefPxPerKm(reliefZoomFor(widthPx, widthKm));

/** Leaflet CRS for the relief projection. */
export function makeReliefCrs(L: typeof Leaflet): Leaflet.CRS {
  const projection: Leaflet.Projection = {
    project: (ll: Leaflet.LatLng) => { const p = reliefProject(ll.lat, ll.lng); return new L.Point(p.x, p.y); },
    unproject: (pt: Leaflet.Point) => { const g = reliefUnproject(pt.x, pt.y); return new L.LatLng(g.lat, g.lon); },
    bounds: L.bounds([-1e5, -1e5], [1e5, 1e5]),
  };
  return L.Util.extend({}, L.CRS.Earth, {
    code: 'FLYFUN:atmos3d-relief',
    projection,
    transformation: new L.Transformation(1, 0, -1, 0),
    scale: (zoom: number) => reliefPxPerKm(zoom),
    zoom: (scale: number) => Math.log2(scale / RELIEF_PX_PER_KM_Z0),
    infinite: true,
  }) as Leaflet.CRS;
}

// --- Frames (match src/weatherbrief/atmos3d/frame.py) -------------------------

export interface LatticeGeom { lat0: number; lon0: number; dlat: number; dlon: number; nlat: number; nlon: number }

/** The 3D Europe lattice (model ground) and the wide pressure frame. */
export const EUROPE_FRAME: LatticeGeom = { lat0: 35, lon0: -17.5, dlat: 0.25, dlon: 0.25, nlat: 99, nlon: 229 };
export const WIDE_FRAME: LatticeGeom = { lat0: 35, lon0: -45, dlat: 0.25, dlon: 0.25, nlat: 149, nlon: 341 };

const latMax = (g: LatticeGeom): number => g.lat0 + (g.nlat - 1) * g.dlat;
const lonMax = (g: LatticeGeom): number => g.lon0 + (g.nlon - 1) * g.dlon;

/** [[south, west], [north, east]] of a lattice. */
export const frameBounds = (g: LatticeGeom): [[number, number], [number, number]] =>
  [[g.lat0, g.lon0], [latMax(g), lonMax(g)]];

// --- Terrain -----------------------------------------------------------------

/** Model ground from `/api/atmos3d/terrain`, metres (NaN = none). */
export interface ReliefTerrain {
  model: string;
  init: string;
  G: LatticeGeom;
  z: Float32Array;
}

export interface TerrainResponse {
  model: string;
  init: string;
  lattice: { lat0: number; lon0: number; dlat: number; dlon: number; n_lat: number; n_lon: number };
  step_m: number;
  nodata: number;
  b64: string;
}

/** Null when the payload's size does not match its own lattice. */
export function decodeTerrain(d: TerrainResponse): ReliefTerrain | null {
  const L = d.lattice;
  const G: LatticeGeom = { lat0: L.lat0, lon0: L.lon0, dlat: L.dlat, dlon: L.dlon, nlat: L.n_lat, nlon: L.n_lon };
  const bin = atob(d.b64);
  if (bin.length !== G.nlat * G.nlon) return null;
  const z = new Float32Array(bin.length);
  for (let k = 0; k < bin.length; k++) {
    const q = bin.charCodeAt(k);
    z[k] = q === d.nodata ? NaN : q * d.step_m;
  }
  return { model: d.model, init: d.init, G, z };
}

// --- Ground image ------------------------------------------------------------

export interface ReliefGroundOptions {
  basemap: Basemap | null;
  terrain: ReliefTerrain | null;
  /** The 3D view's vertical factor and terrain switch: the 3D hillshade is
   *  baked at that factor, so 2D shades the same way. */
  vex: number;
  terrainOn: boolean;
  /** Image pixels per degree (both axes). */
  pxPerDeg?: number;
}

export interface ReliefPixels {
  width: number;
  height: number;
  /** RGBA, row 0 = north. */
  data: Uint8ClampedArray;
  bounds: [[number, number], [number, number]];
}

/** Node colours of the Europe lattice: `groundColour` × hillshade, as the 3D
 *  paper's vertex colours (dip excluded: 2D never draws the pressure dip). */
export function europeNodeColours(o: ReliefGroundOptions): { G: LatticeGeom; rgb: Float32Array } {
  const T = o.terrainOn ? o.terrain : null;
  const G = T?.G ?? EUROPE_FRAME;
  const land = o.basemap?.land ?? null;
  const n = G.nlat * G.nlon;
  const rgb = new Float32Array(n * 3);
  const vs = unitsPerMetre(o.vex);
  const zAt = (i: number, j: number): number => {
    if (!T) return 0;
    const ii = Math.min(G.nlat - 1, Math.max(0, i)); const jj = Math.min(G.nlon - 1, Math.max(0, j));
    const v = T.z[ii * G.nlon + jj];
    return Number.isNaN(v) ? 0 : Math.max(0, v);
  };
  // Lattice spacing in scene units (x east, z south).
  const dx = (G.dlon * COS47 * KM_PER_DEG) / KM_PER_UNIT;
  const dz = (G.dlat * KM_PER_DEG) / KM_PER_UNIT;
  for (let i = 0; i < G.nlat; i++) {
    for (let j = 0; j < G.nlon; j++) {
      const k = i * G.nlon + j;
      let c: RGB;
      if (!land) c = PAPER.unknown;
      else c = groundColour(landAt(land, G.lat0 + i * G.dlat, G.lon0 + j * G.dlon), zAt(i, j));
      let f = 1;
      if (T) {
        // Central differences; row i grows northward, scene z grows southward.
        const hx = ((zAt(i, j + 1) - zAt(i, j - 1)) * vs) / (2 * dx);
        const hzSouth = -((zAt(i + 1, j) - zAt(i - 1, j)) * vs) / (2 * dz);
        f = shadeFactor(-hx, 1, -hzSouth);
      }
      rgb[k * 3] = c[0] * f; rgb[k * 3 + 1] = c[1] * f; rgb[k * 3 + 2] = c[2] * f;
    }
  }
  return { G, rgb };
}

function wideNodeColours(basemap: Basemap | null): { G: LatticeGeom; rgb: Float32Array } {
  const G = WIDE_FRAME;
  const land = basemap?.land ?? null;
  const rgb = new Float32Array(G.nlat * G.nlon * 3);
  for (let i = 0; i < G.nlat; i++) {
    for (let j = 0; j < G.nlon; j++) {
      const c = land
        ? mix(PAPER.wideSea, PAPER.wideLand, landAt(land, G.lat0 + i * G.dlat, G.lon0 + j * G.dlon))
        : PAPER.unknown;
      const k = (i * G.nlon + j) * 3;
      rgb[k] = c[0]; rgb[k + 1] = c[1]; rgb[k + 2] = c[2];
    }
  }
  return { G, rgb };
}

/** Bilinear node colour (linear RGB) into `out`; false outside the lattice. */
function sampleNodes(N: { G: LatticeGeom; rgb: Float32Array }, lat: number, lon: number, out: RGB): boolean {
  const { G, rgb } = N;
  const fi = (lat - G.lat0) / G.dlat;
  const fj = (lon - G.lon0) / G.dlon;
  if (!(fi >= 0 && fj >= 0 && fi <= G.nlat - 1 && fj <= G.nlon - 1)) return false;
  const i = Math.min(G.nlat - 2, Math.floor(fi)); const j = Math.min(G.nlon - 2, Math.floor(fj));
  const a = fi - i; const b = fj - j;
  const k00 = (i * G.nlon + j) * 3; const k01 = k00 + 3;
  const k10 = ((i + 1) * G.nlon + j) * 3; const k11 = k10 + 3;
  for (let c = 0; c < 3; c++) {
    out[c] = (1 - a) * ((1 - b) * rgb[k00 + c] + b * rgb[k01 + c]) + a * ((1 - b) * rgb[k10 + c] + b * rgb[k11 + c]);
  }
  return true;
}

/** Linear → 8-bit sRGB by table: 4096 steps is finer than 8-bit output. */
const SRGB_LUT_N = 4096;
let srgbLut: Uint8Array | null = null;
function srgbByte(v: number): number {
  if (!srgbLut) {
    srgbLut = new Uint8Array(SRGB_LUT_N + 1);
    for (let k = 0; k <= SRGB_LUT_N; k++) srgbLut[k] = linearToSrgb8([k / SRGB_LUT_N, 0, 0])[0];
  }
  return srgbLut[Math.round(Math.min(1, Math.max(0, v)) * SRGB_LUT_N)];
}

/** The ground over the wide frame: the Europe lattice's colours inside it
 *  (it lies over the wide frame in 3D), the wide frame's darker ones outside;
 *  colours interpolated between nodes as the 3D mesh does. */
export function reliefGroundPixels(o: ReliefGroundOptions): ReliefPixels {
  const step = 1 / (o.pxPerDeg ?? 20);
  const W = WIDE_FRAME;
  const [[s, w], [n, e]] = frameBounds(W);
  const width = Math.round((e - w) / step);
  const height = Math.round((n - s) / step);
  const data = new Uint8ClampedArray(width * height * 4);
  const eu = europeNodeColours(o);
  const wide = wideNodeColours(o.basemap);
  const c: RGB = [0, 0, 0];
  for (let r = 0; r < height; r++) {
    const lat = n - (r + 0.5) * step;
    for (let q = 0; q < width; q++) {
      const lon = w + (q + 0.5) * step;
      if (!sampleNodes(eu, lat, lon, c)) sampleNodes(wide, lat, lon, c);
      const k = (r * width + q) * 4;
      data[k] = srgbByte(c[0]); data[k + 1] = srgbByte(c[1]); data[k + 2] = srgbByte(c[2]); data[k + 3] = 255;
    }
  }
  return { width, height, data, bounds: [[s, w], [n, e]] };
}

/** The ground as an image URL (browser only). */
export function reliefGroundUrl(p: ReliefPixels): string {
  const canvas = document.createElement('canvas');
  canvas.width = p.width;
  canvas.height = p.height;
  const ctx = canvas.getContext('2d');
  if (!ctx) return '';
  ctx.putImageData(new ImageData(p.data as Uint8ClampedArray<ArrayBuffer>, p.width, p.height), 0, 0);
  return canvas.toDataURL('image/png');
}

// --- Lines ---------------------------------------------------------------------

/** [lon, lat, …] lines → Leaflet [lat, lon][] lines. */
export function lineLatLngs(lines: number[][]): [number, number][][] {
  return lines.map((l) => {
    const out: [number, number][] = [];
    for (let k = 0; k + 1 < l.length; k += 2) out.push([l[k + 1], l[k]]);
    return out;
  });
}

/** Graticule every 5° over the wide frame, as the 3D paper draws it. */
export function graticuleLatLngs(): [number, number][][] {
  const [[s, w], [n, e]] = frameBounds(WIDE_FRAME);
  const out: [number, number][][] = [];
  for (let lo = Math.ceil(w / 5) * 5; lo <= e; lo += 5) out.push([[s, lo], [n, lo]]);
  for (let la = Math.ceil(s / 5) * 5; la <= n; la += 5) out.push([[la, w], [la, e]]);
  return out;
}

export const RELIEF_BG = `#${BG_HEX.toString(16).padStart(6, '0')}`;

/** Front colours on the relief ground: the 3D scene's (`KIND_COLOUR`,
 *  `OTHER_FRONT`, `FRONT_HALO`), brighter than the chart ones so they read on
 *  the dark ground. */
export const RELIEF_FRONT_COLOURS: Record<string, string> = {
  cold: '#4d8bff',
  warm: '#e0262e',
  'quasi-stationary': '#9b4dca',
  occluded: '#b45ae0',
};
export const RELIEF_FRONT_HALO = '#f4f6f7';
