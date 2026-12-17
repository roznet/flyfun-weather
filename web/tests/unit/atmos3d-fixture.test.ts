import { describe, expect, it } from 'vitest';
import {
  apiSource, fixtureAirportsUrl, fixtureRouteUrl, fixtureSource, type Atmos3DRun,
} from '../../ts/visualization/atmos3d/loader';

const run = { format: 1, model: 'icon', init: '2026-12-19T00:00:00Z', levels: [], steps: [] } as Atmos3DRun;

describe('3D data sources', () => {
  it('the API source keeps the API URLs and sends cookies', () => {
    const s = apiSource('/api');
    expect(s.manifestUrl('icon')).toBe('/api/atmos3d/manifest?model=icon');
    expect(s.stepUrl(run, 9)).toBe('/api/atmos3d/step?model=icon&init=2026-12-19T00%3A00%3A00Z&hour=9');
    expect(s.credentials).toBe('include');
    expect(s.fixtureBase).toBeUndefined();
  });

  it('a fixture maps every request to a static file under its base', () => {
    const s = fixtureSource('fixtures/2026-12-19/');
    expect(s.fixtureBase).toBe('fixtures/2026-12-19');
    expect(s.manifestUrl('icon')).toBe('fixtures/2026-12-19/icon/manifest.json');
    expect(s.stepUrl(run, 9)).toBe('fixtures/2026-12-19/icon/f009.a3d');
    expect(s.stepUrl(run, 117)).toBe('fixtures/2026-12-19/icon/f117.a3d');
    expect(s.credentials).toBe('same-origin');
    expect(fixtureAirportsUrl(s.fixtureBase!, 12)).toBe('fixtures/2026-12-19/airports/012.json');
    expect(fixtureRouteUrl(s.fixtureBase!)).toBe('fixtures/2026-12-19/route-3d.json');
  });
});
