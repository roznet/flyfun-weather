/** The 3D route rules (#1089), on the fixture iOS and Android also read. */

import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import {
  ROUTE_FRAME_FRACTION, ROUTE_MIN_FRAME_NM, ROUTE_SIDE_ELEVATION_DEG, aircraftText, nearSceneTime,
  nearestStepHour, routeCovered, routeOrbits, routePositionAt, type Route3D,
} from '../../ts/visualization/atmos3d/route';
import { departureStep, type Atmos3DManifest } from '../../ts/visualization/atmos3d/loader';
import { FOV_DEG, KM_PER_UNIT, orbitPosition, px, pz } from '../../ts/visualization/atmos3d/step-data';
import { route3dMapUrl } from '../../ts/visualization/synoptic-url';

interface Fixture {
  route: Route3D;
  positions: { t: number; at: { lat: number; lon: number; alt_ft: number } | null }[];
  steps: { init: string; target: string; stride: number; max: number; hour: number | null }[];
  aircraft: { valid: string; text: string }[];
  departure: { manifest: Atmos3DManifest; cases: { departure: string; init: string | null; hour: number | null }[] };
}
const F = JSON.parse(readFileSync(new URL('../fixtures/atmos3d/route.json', import.meta.url), 'utf8')) as Fixture;

describe('3D route (#1089)', () => {
  it('places the aircraft where the server path is at that time', () => {
    for (const { t, at } of F.positions) {
      const p = routePositionAt(F.route, t);
      if (at == null) { expect(p).toBeNull(); continue; }
      expect(p).not.toBeNull();
      expect(p!.lat).toBeCloseTo(at.lat, 6);
      expect(p!.lon).toBeCloseTo(at.lon, 6);
      expect(p!.altFt).toBeCloseTo(at.alt_ft, 3);
    }
  });

  it('opens on the step nearest departure, ties going to the earlier step', () => {
    for (const s of F.steps) {
      expect(nearestStepHour(Date.parse(s.init), Date.parse(s.target), s.stride, s.max)).toBe(s.hour);
    }
  });

  it('opens on the run and step the server counts as covered, past flights included (#1142)', () => {
    expect(F.departure.cases.length).toBeGreaterThan(5);
    for (const c of F.departure.cases) {
      const got = departureStep(F.departure.manifest, Date.parse(c.departure));
      expect(got ? [got.run.init, got.step.hour] : [null, null], c.departure).toEqual([c.init, c.hour]);
    }
    // Run order in the list does not matter: newest first by init.
    const shuffled = { ...F.departure.manifest, runs: [...F.departure.manifest.runs].reverse() };
    expect(departureStep(shuffled, Date.parse('2026-12-14T09:00:00Z'))?.run.init).toBe('2026-12-14T00:00:00Z');
  });

  it('reads the kept-runs coverage, falling back to the old field', () => {
    const base = { ...F.route };
    expect(routeCovered({ ...base, atmos3d_covered: false, atmos3d_kept_covered: true })).toBe(true);
    expect(routeCovered({ ...base, atmos3d_covered: true, atmos3d_kept_covered: false })).toBe(false);
    expect(routeCovered({ ...base, atmos3d_covered: false })).toBe(false);
    expect(routeCovered({ ...base, atmos3d_covered: undefined, atmos3d_kept_covered: undefined })).toBe(true);
  });

  it('says where the aircraft is at the scene time', () => {
    for (const a of F.aircraft) expect(aircraftText(F.route, Date.parse(a.valid))).toBe(a.text);
  });

  it('fades samples more than 1.5 h from the scene', () => {
    expect(nearSceneTime(0, 5400)).toBe(true);
    expect(nearSceneTime(0, 5401)).toBe(false);
    expect(nearSceneTime(100, null)).toBe(true);
  });

  it('frames a short route as a 250 nm span at a third of the view, 20° above it', () => {
    const s = F.route.samples;
    const a = s[0]; const b = s[s.length - 1];
    const aspect = 1.6;
    const { side, above } = routeOrbits(px(a[1]), pz(a[0]), px(b[1]), pz(b[0]), 0, 2, aspect);
    const width = 2 * side.r * Math.tan((FOV_DEG * Math.PI) / 360) * aspect;
    expect(width * ROUTE_FRAME_FRACTION * KM_PER_UNIT).toBeCloseTo(ROUTE_MIN_FRAME_NM * 1.852, 3);
    expect(90 - (side.ph * 180) / Math.PI).toBeCloseTo(ROUTE_SIDE_ELEVATION_DEG, 6);
    expect(above.ph).toBeLessThan(side.ph);
    // Eastbound: the camera sits south of the route (+z), so departure is on the left.
    const [, , cz] = orbitPosition(side);
    expect(cz).toBeGreaterThan(side.tz);
  });

  it('frames a long route by its own length', () => {
    const ax = 0; const bx = 60; // 1,200 km east
    const { side } = routeOrbits(ax, 0, bx, 0, 0, 5, 1.6);
    const width = 2 * side.r * Math.tan((FOV_DEG * Math.PI) / 360) * 1.6;
    expect(width * ROUTE_FRAME_FRACTION).toBeCloseTo(60, 6);
  });

  it('links the flight to the 3D view', () => {
    const u = new URL(route3dMapUrl('zz-flight', '2026-12-15T08:00:00+00:00'), 'https://x/');
    expect(u.searchParams.get('tab')).toBe('synoptic');
    expect(u.searchParams.get('syn.mode')).toBe('3d');
    expect(u.searchParams.get('syn.route')).toBe('zz-flight/2026-12-15T08:00:00+00:00');
  });
});
