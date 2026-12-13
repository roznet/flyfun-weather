import { describe, expect, it } from 'vitest';
import * as THREE from 'three';
import {
  EUROPE_FRAME, RELIEF_PX_PER_KM_Z0, WIDE_FRAME, decodeTerrain, europeNodeColours, graticuleLatLngs, lineLatLngs,
  reliefGroundPixels, reliefProject, reliefPxPerKm, reliefUnproject, reliefZoomForWidth, type ReliefTerrain,
} from '../../ts/visualization/relief-basemap';
import {
  PAPER, groundColour, linearRgb, linearToSrgb8, shadeFactor, type Basemap, type LandGrid,
} from '../../ts/visualization/atmos3d/ground';
import {
  FOV_DEG, KM_PER_UNIT, OVERVIEW, R_MAX, R_MIN, TOP_PH, orbitPosition, overheadOrbit, px, pz, viewWidthKm,
} from '../../ts/visualization/atmos3d/step-data';

// "Model relief" 2D basemap (#1080): same projection, colours and shading as
// the 3D ground, so the 2D -> 3D switch starts from the same picture.

describe('relief projection is the 3D scene projection', () => {
  const pts: [number, number][] = [[47, 11], [60, -10], [35, 39.5], [72, -45], [55.5, 20.25], [40, 0]];

  it('matches px / pz both ways', () => {
    for (const [lat, lon] of pts) {
      const p = reliefProject(lat, lon);
      expect(p.x).toBeCloseTo(px(lon) * KM_PER_UNIT, 9);
      expect(p.y).toBeCloseTo(-pz(lat) * KM_PER_UNIT, 9);
      const g = reliefUnproject(p.x, p.y);
      expect(g.lat).toBeCloseTo(lat, 9);
      expect(g.lon).toBeCloseTo(lon, 9);
    }
  });

  it('is linear in lat / lon, so one image placed by its bounds is exact', () => {
    const a = reliefProject(50, 0); const b = reliefProject(60, 0); const c = reliefProject(70, 0);
    expect(b.y - a.y).toBeCloseTo(c.y - b.y, 9);
    const d = reliefProject(60, -20); const e = reliefProject(60, 20);
    expect(reliefProject(60, 0).x - d.x).toBeCloseTo(e.x - reliefProject(60, 0).x, 9);
  });

  it('zoom levels give Web Mercator\'s km per pixel at 47°N', () => {
    // Mercator at zoom z: 256 * 2^z px per 360° of longitude, on a 6371 km sphere.
    const mercPxPerKm = (z: number): number => (256 * 2 ** z) / (2 * Math.PI * 6371 * Math.cos((47 * Math.PI) / 180));
    for (const z of [3, 5, 6]) expect(reliefPxPerKm(z) / mercPxPerKm(z)).toBeCloseTo(1, 3);
    expect(reliefZoomForWidth(1000, 1000 / (RELIEF_PX_PER_KM_Z0 * 2 ** 5))).toBeCloseTo(5, 9);
  });
});

describe('2D -> 3D camera handover', () => {
  it('the overhead camera shows the 2D width at the 2D centre', () => {
    const o = overheadOrbit(52, 4, 2400, 1.6);
    expect(o.tx).toBeCloseTo(px(4), 9);
    expect(o.tz).toBeCloseTo(pz(52), 9);
    expect(o.ph).toBe(TOP_PH);
    expect(o.th).toBe(0);
    expect(viewWidthKm(o.r, 1.6)).toBeCloseTo(2400, 6);
  });

  it('coastlines land on the same screen pixels in the 2D map and the first 3D frame', () => {
    // A 1200 x 620 canvas, both views centred on 52°N 4°E at zoom 5; and on
    // 60°N 10°E at zoom 6, where plain Mercator would be ~35 % off north-south.
    const W = 1200; const H = 620;
    for (const [clat, clon, zoom] of [[52, 4, 5], [60, 10, 6], [48, 10, 4]]) {
      const ppk = reliefPxPerKm(zoom);
      const o = overheadOrbit(clat, clon, W / ppk, W / H);
      const cam = new THREE.PerspectiveCamera(FOV_DEG, W / H, 1, 3000);
      cam.position.set(...orbitPosition(o));
      cam.lookAt(o.tx, o.ty, o.tz);
      cam.updateMatrixWorld();
      const c = reliefProject(clat, clon);
      for (const [lat, lon] of [[51.0, 1.4], [57.7, 10.6], [43.3, 5.4], [64.1, -21.9], [59.3, 18.1], [clat, clon]]) {
        const p = reliefProject(lat, lon);
        const x2d = W / 2 + (p.x - c.x) * ppk;
        const y2d = H / 2 - (p.y - c.y) * ppk;
        const v = new THREE.Vector3(px(lon), 0, pz(lat)).project(cam);
        const x3d = ((v.x + 1) / 2) * W;
        const y3d = ((1 - v.y) / 2) * H;
        const inView = x2d > -W && x2d < 2 * W && y2d > -H && y2d < 2 * H;
        if (!inView) continue;
        expect(Math.abs(x3d - x2d)).toBeLessThan(2);
        expect(Math.abs(y3d - y2d)).toBeLessThan(2);
      }
    }
  });

  it('clamps to the scene zoom range', () => {
    expect(overheadOrbit(47, 11, 10, 1.5).r).toBe(R_MIN);
    expect(overheadOrbit(47, 11, 1e6, 1.5).r).toBe(R_MAX);
  });

  it('the overview tilt is the usual oblique angle', () => {
    expect(OVERVIEW.ph).toBeGreaterThan(0.5);
  });
});

describe('ground colours are the 3D paper\'s', () => {
  it('linearRgb is what THREE.Color holds', () => {
    for (const hex of [0x34505f, 0x5f6b52, 0x8a8682, 0x10191e]) {
      const c = new THREE.Color(hex);
      const [r, g, b] = linearRgb(hex);
      expect(r).toBeCloseTo(c.r, 6); expect(g).toBeCloseTo(c.g, 6); expect(b).toBeCloseTo(c.b, 6);
      expect(linearToSrgb8([r, g, b])).toEqual([(hex >> 16) & 255, (hex >> 8) & 255, hex & 255]);
    }
  });

  it('level ground keeps its colour; slopes facing the north-west light brighten', () => {
    expect(shadeFactor(0, 1, 0)).toBeCloseTo(1, 9);
    expect(shadeFactor(0, -1, 0)).toBeCloseTo(1, 9);
    expect(shadeFactor(-0.3, 1, -0.3)).toBeGreaterThan(1); // faces west and north
    expect(shadeFactor(0.3, 1, 0.3)).toBeLessThan(1);
  });
});

/** Land on the wide frame's 0.25° lattice: land east of 0°E, sea west of it. */
function halfLand(): LandGrid {
  const G = WIDE_FRAME;
  const frac = new Uint8Array(G.nlat * G.nlon);
  for (let i = 0; i < G.nlat; i++) for (let j = 0; j < G.nlon; j++) frac[i * G.nlon + j] = G.lon0 + j * G.dlon >= 0 ? 255 : 0;
  return { ...G, frac };
}

function flatTerrain(zAt: (lat: number, lon: number) => number): ReliefTerrain {
  const G = EUROPE_FRAME;
  const z = new Float32Array(G.nlat * G.nlon);
  for (let i = 0; i < G.nlat; i++) for (let j = 0; j < G.nlon; j++) z[i * G.nlon + j] = zAt(G.lat0 + i * G.dlat, G.lon0 + j * G.dlon);
  return { model: 'ecmwf', init: '2026-12-12T00:00:00Z', G, z };
}

const pixelAt = (p: ReturnType<typeof reliefGroundPixels>, lat: number, lon: number): number[] => {
  const [[s, w], [n, e]] = p.bounds;
  const q = Math.floor(((lon - w) / (e - w)) * p.width);
  const r = Math.floor(((n - lat) / (n - s)) * p.height);
  const k = (r * p.width + q) * 4;
  return Array.from(p.data.slice(k, k + 3));
};

describe('relief ground image', () => {
  const basemap: Basemap = { coast: [], borders: [], land: halfLand() };

  it('covers the wide frame', () => {
    const p = reliefGroundPixels({ basemap, terrain: null, vex: 60, terrainOn: true, pxPerDeg: 4 });
    expect(p.bounds).toEqual([[35, -45], [72, 40]]);
    expect(p.width).toBe(85 * 4);
    expect(p.height).toBe(37 * 4);
  });

  it('draws the Europe lattice in the paper colours and the wide frame darker', () => {
    const p = reliefGroundPixels({ basemap, terrain: flatTerrain(() => 0), vex: 60, terrainOn: true, pxPerDeg: 4 });
    expect(pixelAt(p, 45, -10)).toEqual(linearToSrgb8(PAPER.sea));
    expect(pixelAt(p, 45, 20)).toEqual(linearToSrgb8(PAPER.land));
    expect(pixelAt(p, 65, -30)).toEqual(linearToSrgb8(PAPER.wideSea));
    expect(pixelAt(p, 65, 20)).toEqual(linearToSrgb8(PAPER.wideLand));
  });

  it('colours land by model height and shades slopes, as the 3D paper', () => {
    // A ridge along 46°N, 2000 m high: its north side faces the light.
    const T = flatTerrain((lat, lon) => (lon > 0 ? Math.max(0, 2000 - Math.abs(lat - 46) * 1500) : 0));
    const N = europeNodeColours({ basemap, terrain: T, vex: 60, terrainOn: true });
    const node = (lat: number, lon: number): number[] => {
      const k = ((lat - N.G.lat0) / N.G.dlat) * N.G.nlon + (lon - N.G.lon0) / N.G.dlon;
      return Array.from(N.rgb.slice(k * 3, k * 3 + 3));
    };
    const top = node(46, 10);
    groundColour(1, 2000).forEach((v, c) => expect(top[c]).toBeCloseTo(v, 6)); // level top: unshaded
    const north = node(46.5, 10); const south = node(45.5, 10);
    const sum = (a: number[]): number => a[0] + a[1] + a[2];
    expect(sum(north)).toBeGreaterThan(sum(south));
    // Terrain off in 3D: flat colours, no shading.
    const off = europeNodeColours({ basemap, terrain: T, vex: 60, terrainOn: false });
    const k = ((46.5 - off.G.lat0) / off.G.dlat) * off.G.nlon + (10 - off.G.lon0) / off.G.dlon;
    groundColour(1, 0).forEach((v, c) => expect(off.rgb[k * 3 + c]).toBeCloseTo(v, 6));
  });

  it('decodes the terrain endpoint', () => {
    const q = new Uint8Array([0, 4, 255, 100]);
    const t = decodeTerrain({
      model: 'icon', init: 'x', step_m: 25, nodata: 255,
      lattice: { lat0: 40, lon0: 0, dlat: 0.25, dlon: 0.25, n_lat: 2, n_lon: 2 },
      b64: btoa(String.fromCharCode(...q)),
    })!;
    expect(Array.from(t.z)).toEqual([0, 100, NaN, 2500]);
    expect(decodeTerrain({
      model: 'icon', init: 'x', step_m: 25, nodata: 255,
      lattice: { lat0: 40, lon0: 0, dlat: 0.25, dlon: 0.25, n_lat: 3, n_lon: 2 },
      b64: btoa(String.fromCharCode(...q)),
    })).toBeNull();
  });

  it('lines come out as Leaflet [lat, lon]', () => {
    expect(lineLatLngs([[1, 50, 2, 51]])).toEqual([[[50, 1], [51, 2]]]);
    const g = graticuleLatLngs();
    expect(g).toContainEqual([[35, 0], [72, 0]]);
    expect(g).toContainEqual([[60, -45], [60, 40]]);
  });
});

describe('3D → 2D return flight width snap (#1080)', () => {
  it('lands on a whole zoom level of the 2D map, the nearest one', async () => {
    const { snapReliefWidthKm, reliefZoomFor, reliefZoomForWidth, RELIEF_MIN_ZOOM, RELIEF_MAX_ZOOM } =
      await import('../../ts/visualization/relief-basemap');
    for (const widthKm of [900, 1500, 2600, 4559, 8000]) {
      const snapped = snapReliefWidthKm(1368, widthKm);
      const z = reliefZoomForWidth(1368, snapped);
      expect(Math.abs(z - Math.round(z))).toBeLessThan(1e-9);
      expect(Math.round(z)).toBe(reliefZoomFor(1368, widthKm));
      // At most half a zoom level away: within √2 in width.
      expect(Math.max(snapped / widthKm, widthKm / snapped)).toBeLessThanOrEqual(Math.SQRT2 + 1e-9);
    }
    // Clamped to the relief's range.
    expect(reliefZoomFor(1368, 1e6)).toBe(RELIEF_MIN_ZOOM);
    expect(reliefZoomFor(1368, 1)).toBe(RELIEF_MAX_ZOOM);
  });
});
