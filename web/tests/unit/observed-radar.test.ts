/** Radar heights from the volume scans (#1093): decoding the server's
 *  run-length grid, the three states, the tooltip rows (mirroring
 *  `radar_profile_rows` in storage/inspector_rows.py), and the layer's
 *  registration. Nothing here computes weather: the server did. */

import { describe, it, expect } from 'vitest';

import {
  decodeRadarProfile, getUnavailableLayers, RADAR_CLEAR, RADAR_NOT_SEEN,
} from '../../ts/visualization/data-extract';
import { observedRadarLayer, radarColumnAt } from '../../ts/visualization/cross-section/layers/observed-radar';
import { LAYER_TOOLTIPS } from '../../ts/visualization/cross-section/tooltip-formatters';
import { getAllLayers, getDefaultEnabled } from '../../ts/visualization/cross-section/layer-registry';
import type { ObservedRadarProfile } from '../../ts/store/types';
import type { VizRouteData, VizPoint } from '../../ts/visualization/types';

function profile(): ObservedRadarProfile {
  return {
    valid_time: '2026-12-13T21:05:00Z',
    oldest_scan_time: '2026-12-13T20:58:00Z',
    age_minutes: 6,
    alt_step_ft: 500,
    alt_top_ft: 40000,
    distances_nm: [0, 1, 2],
    columns: [
      [[RADAR_NOT_SEEN, 80]],
      [[RADAR_NOT_SEEN, 1], [RADAR_CLEAR, 79]],
      [[-128, 2], [-127, 4], [40, 6], [46, 4], [-127, 4], [-128, 60]],
    ],
    echo_top_dbz: 18,
    core_dbz: 45,
    echo_top_ft: [null, null, 8000],
    echo_top_capped: [false, false, false],
    core_top_ft: [null, null, 8000],
    core_top_capped: [false, false, true],
    column_age_minutes: [null, 3.2, 7.4],
    seen_fraction: 0.667,
    radars: [{ id: 'zzrad', name: 'Test', lat: 50, lon: 2, height_m: 100, newest_scan_time: null,
      oldest_scan_time: null, sweeps: 4, max_elevation_deg: 6 }],
    attribution: { producer: null, license: null, url: null, text: 'Radar volumes' },
  };
}

describe('radar volume profile (#1093)', () => {
  it('decodes run-length columns bottom up, keeping not-seen apart from clear', () => {
    const viz = decodeRadarProfile(profile())!;
    expect(viz.cells).toHaveLength(3);
    expect(viz.cells[0].every((c) => c === RADAR_NOT_SEEN)).toBe(true);
    expect(viz.cells[1][0]).toBe(RADAR_NOT_SEEN);
    expect(viz.cells[1][1]).toBe(RADAR_CLEAR);
    expect(Array.from(viz.cells[2].slice(5, 17))).toEqual([-127, 40, 40, 40, 40, 40, 40, 46, 46, 46, 46, -127]);
    expect(viz.radarIds).toEqual(['zzrad']);
    expect(decodeRadarProfile(null)).toBeNull();
  });

  it('matches a column within 1 NM only', () => {
    const viz = decodeRadarProfile(profile())!;
    expect(radarColumnAt(viz, 2.4)).toBe(2);
    expect(radarColumnAt(viz, 9)).toBe(-1);
  });

  it('tooltip names the three states and the tops like the inspector rows', () => {
    const viz = decodeRadarProfile(profile())!;
    const def = LAYER_TOOLTIPS.find((d) => d.id === 'observed-radar')!;
    const data = { observed: { radarProfile: viz } } as unknown as VizRouteData;
    const zones = def.getZones({ distanceNm: 2.1 } as VizPoint, data) as Array<{ baseFt: number; topFt: number; text: string }>;
    const at = (ft: number) => zones.filter((z) => z.baseFt <= ft && ft < z.topFt).map((z) => def.formatLine(z, ft));
    expect(at(500)).toContain('not seen by radar');
    expect(at(2000)).toContain('no echo');
    expect(at(6000)).toContain('echo, peak 46 dBZ');
    expect(at(20000)).toContain('not seen by radar');
    expect(at(6000)).toContain('echo top 8,000 ft · core top 8,000 ft or higher · scan 7 min old');
  });

  it('is registered in conditions, off by default, unavailable without a profile', () => {
    expect(getAllLayers().find((l) => l.id === 'observed-radar')).toBe(observedRadarLayer);
    expect(observedRadarLayer.group).toBe('conditions');
    expect(getDefaultEnabled()['observed-radar']).toBe(false);
    const none = getUnavailableLayers({ observed: null, points: [] } as unknown as VizRouteData);
    expect(none.has('observed-radar')).toBe(true);
  });
});
