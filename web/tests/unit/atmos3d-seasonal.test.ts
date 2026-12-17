import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import * as THREE from 'three';
import { decodeA3D } from '../../ts/visualization/atmos3d/decode';
import { StepData, type Grid } from '../../ts/visualization/atmos3d/step-data';
import {
  SEASONAL_EDGE_DEG, SEASONAL_LEVEL, isSeasonalDay, seasonalLevel, seasonalStart, seasonalStep,
} from '../../ts/visualization/atmos3d/seasonal-path';
import { SeasonalLayer } from '../../ts/visualization/atmos3d/layers/seasonal';

const G: Grid = { lat0: 35, lon0: -17.5, dlat: 0.25, dlon: 0.25, nlat: 99, nlon: 229 };
const field = (v: number): Float32Array => new Float32Array(G.nlat * G.nlon).fill(v);
/** A deterministic "random" source. */
const seq = (): (() => number) => { let x = 0.37; return () => (x = (x * 9301 + 49297) % 233280 / 233280); };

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

  it('rides 300 hPa when the step has it, else the highest wind level', () => {
    expect(seasonalLevel([925, 850, 300, 250])).toBe(SEASONAL_LEVEL);
    expect(seasonalLevel([925, 850, 500])).toBe(500);
    expect(seasonalLevel([])).toBeNull();
  });
});

describe('seasonal visitor flight (#1111)', () => {
  it('drifts with the wind', () => {
    const s = seasonalStart(G);
    const lon0 = s.lon;
    // Strong westerly, no wander.
    seasonalStep(s, G, field(60), field(0), 1, () => 0.5);
    expect(s.lon).toBeGreaterThan(lon0 + 0.5);
    expect(s.track).toBeGreaterThan(0);
  });

  it('never leaves the lattice in a gale, and turns back from the edges', () => {
    const s = seasonalStart(G);
    const rand = seq();
    const latMax = G.lat0 + (G.nlat - 1) * G.dlat;
    const lonMax = G.lon0 + (G.nlon - 1) * G.dlon;
    let inner = 0;
    for (let i = 0; i < 20_000; i++) {
      seasonalStep(s, G, field(90), field(-40), 0.03, rand);
      expect(s.lat).toBeGreaterThanOrEqual(G.lat0);
      expect(s.lat).toBeLessThanOrEqual(latMax);
      expect(s.lon).toBeGreaterThanOrEqual(G.lon0);
      expect(s.lon).toBeLessThanOrEqual(lonMax);
      if (s.lon < lonMax - SEASONAL_EDGE_DEG && s.lat > G.lat0 + SEASONAL_EDGE_DEG) inner++;
    }
    // He keeps coming back inside rather than pinning on the downwind edge.
    expect(inner).toBeGreaterThan(5_000);
  });

  it('keeps flying (on his own airspeed) where the step has no wind data', () => {
    const s = seasonalStart(G);
    const nan = field(Number.NaN);
    const before = { lat: s.lat, lon: s.lon };
    for (let i = 0; i < 50; i++) seasonalStep(s, G, nan, nan, 0.05, () => 0.5);
    expect(Number.isFinite(s.lat) && Number.isFinite(s.lon)).toBe(true);
    expect(Math.hypot(s.lat - before.lat, s.lon - before.lon)).toBeGreaterThan(0);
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
