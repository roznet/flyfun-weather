import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import * as THREE from 'three';
import { decodeA3D } from '../../ts/visualization/atmos3d/decode';
import { StepData, type Grid } from '../../ts/visualization/atmos3d/step-data';
import {
  SEASONAL_CLEARANCE_M, SEASONAL_FALLBACK_M, angleTo, isSeasonalDay, seasonalCruiseM, seasonalEdgeness,
  seasonalStart, seasonalStep,
} from '../../ts/visualization/atmos3d/seasonal-path';
import { SeasonalLayer } from '../../ts/visualization/atmos3d/layers/seasonal';

const G: Grid = { lat0: 35, lon0: -17.5, dlat: 0.25, dlon: 0.25, nlat: 99, nlon: 229 };
/** A deterministic "random" source. */
const seq = (): (() => number) => {
  let a = 0x2f6b9e1d; // mulberry32, seeded
  return () => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
};

describe('seasonal visitor day gate (#1111)', () => {
  it('flies on steps valid on 24 and 25 December, UTC only', () => {
    expect(isSeasonalDay('2026-12-24T00:00:00Z')).toBe(true);
    expect(isSeasonalDay('2026-12-25T21:00:00Z')).toBe(true);
    expect(isSeasonalDay('2026-12-23T21:00:00Z')).toBe(false);
    expect(isSeasonalDay('2026-12-26T00:00:00Z')).toBe(false);
    expect(isSeasonalDay('2026-11-24T12:00:00Z')).toBe(false);
    expect(isSeasonalDay(null)).toBe(false);
    expect(isSeasonalDay('not a date')).toBe(false);
  });
});

describe('seasonal visitor flight (#1111)', () => {
  it('flies at a steady pace along his heading', () => {
    const s = seasonalStart(G);
    const lon0 = s.lon;
    // Heading east, no wander.
    seasonalStep(s, G, 1, () => 0.5);
    expect(s.lon).toBeGreaterThan(lon0 + 0.5);
    expect(s.track).toBeGreaterThan(0);
  });

  it('never leaves the lattice, roams inside it and never flickers at an edge', () => {
    // Before #1111's follow-up he rode the 300 hPa wind; a December jet pinned
    // him on the downwind edge, the sled flipping round every frame.
    const s = seasonalStart(G);
    const rand = seq();
    const latMax = G.lat0 + (G.nlat - 1) * G.dlat;
    const lonMax = G.lon0 + (G.nlon - 1) * G.dlon;
    let inner = 0;
    let pinned = 0;
    let flips = 0;
    let minLon = s.lon, maxLon = s.lon;
    for (let i = 0; i < 20_000; i++) {
      const before = s.track;
      seasonalStep(s, G, 1 / 60, rand);
      expect(s.lat).toBeGreaterThanOrEqual(G.lat0);
      expect(s.lat).toBeLessThanOrEqual(latMax);
      expect(s.lon).toBeGreaterThanOrEqual(G.lon0);
      expect(s.lon).toBeLessThanOrEqual(lonMax);
      const e = seasonalEdgeness(G, s.lat, s.lon);
      if (e < 0.5) inner++;
      if (e > 0.9) pinned++;
      if (Math.abs(angleTo(before, s.track)) > 0.2) flips++;
      minLon = Math.min(minLon, s.lon); maxLon = Math.max(maxLon, s.lon);
    }
    expect(inner).toBeGreaterThan(15_000);
    expect(pinned).toBeLessThan(1_000);
    expect(flips).toBe(0);
    // He covers the map rather than circling one spot.
    expect(maxLon - minLon).toBeGreaterThan(20);
  });

  it('cruises above the highest cloud level and every tower top', () => {
    const gh = new Float32Array([11800, Number.NaN, 12350, 11900]);
    expect(seasonalCruiseM(gh, [9000, 10500])).toBe(12350 + SEASONAL_CLEARANCE_M);
    expect(seasonalCruiseM(gh, [13600, Number.NaN])).toBe(13600 + SEASONAL_CLEARANCE_M);
    expect(seasonalCruiseM(null, [])).toBe(SEASONAL_FALLBACK_M + SEASONAL_CLEARANCE_M);
  });
});

describe('seasonal visitor layer (#1111)', () => {
  const step = (valid: string): StepData => {
    const b = readFileSync(new URL('../fixtures/atmos3d/step.a3d', import.meta.url));
    const d = decodeA3D(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer);
    return new StepData({ ...d, header: { ...d.header, valid } });
  };
  const tex = { soft: new THREE.Texture(), disc: new THREE.Texture() };

  it('is active only on its days and moves only without reduced motion', () => {
    const live = new SeasonalLayer(tex, false);
    live.set(step('2026-12-20T12:00:00Z'), (_a, _b, m) => m / 1000);
    expect(live.active).toBe(false);
    expect(live.update(0.1)).toBe(false);

    live.set(step('2026-12-24T12:00:00Z'), (_a, _b, m) => m / 1000);
    expect(live.active).toBe(true);
    expect(live.moving).toBe(true);
    const p0 = live.group.position.clone();
    for (let i = 0; i < 20; i++) live.update(0.05);
    expect(live.group.position.distanceTo(p0)).toBeGreaterThan(0);

    const still = new SeasonalLayer(tex, true);
    still.set(step('2026-12-25T06:00:00Z'), (_a, _b, m) => m / 1000);
    expect(still.active).toBe(true);
    expect(still.moving).toBe(false);
    const q0 = still.group.position.clone();
    expect(still.update(0.05)).toBe(false);
    expect(still.group.position.distanceTo(q0)).toBe(0);
    live.dispose();
    still.dispose();
  });
});
