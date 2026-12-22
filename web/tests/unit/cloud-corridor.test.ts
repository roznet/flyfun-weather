/** Corridor cloud view (#1131): the server's corridor layers swap in for the
 *  route's NWP layers only in the Max / Graded views; Route only is unchanged. */

import { describe, it, expect } from 'vitest';

import { corridorVizLayers, extractVizData, hasCorridorCloud } from '../../ts/visualization/data-extract';
import { cloudViewHtml } from '../../ts/visualization/controls/panel';
import { corridorShade } from '../../ts/visualization/cross-section/layers/cloud-bands-factory';
import { fmtCorridor } from '../../ts/visualization/cross-section/tooltip-formatters';
import type { CorridorCloudLayer, RouteAnalysesManifest } from '../../ts/store/types';
import { makeCloudLayer } from './fixtures/viz-point';

const corridorLayer: CorridorCloudLayer = {
  base_ft: 2500, top_ft: 7000, coverage: 'bkn', mean_cloud_cover_pct: 70,
  mean_temperature_c: -2, source: 'nwp_3d_corridor',
  cloudy_share_pct: 40, bkn_share_pct: 20, shade: 0.55,
} as CorridorCloudLayer;

function manifest(withCorridor: boolean): RouteAnalysesManifest {
  const sounding = {
    cloud_layers: [], icing_zones: [], inversion_layers: [],
    nwp_cloud_layers: [{ base_ft: 3000, top_ft: 5000, coverage: 'sct', mean_cloud_cover_pct: 30 }],
    vertical_motion: { cat_risk_layers: [] }, indices: {},
  };
  return {
    route_name: 'ZZ test', waypoints: ['ZZAA', 'ZZBB'], departure_time: '2026-12-22T12:00:00Z',
    flight_duration_hours: 1, cruise_altitude_ft: 6000, total_distance_nm: 10, models: ['ecmwf'],
    cloud_corridor: withCorridor
      ? { width_km: 30, sample_spacing_km: 2.143, samples_per_point: 15, models: { ecmwf: 'ecmwf' }, version: 1 }
      : undefined,
    analyses: [0, 1].map((i) => ({
      point_index: i, lat: 50, lon: 2 + i * 0.2, distance_from_origin_nm: 10 * i,
      interpolated_time: '2026-12-22T12:00:00Z', waypoint_icao: null,
      sounding: { ecmwf: sounding }, wind_components: {}, model_divergence: [],
      corridor_cloud_layers: withCorridor ? { ecmwf: [corridorLayer] } : undefined,
    })),
  } as unknown as RouteAnalysesManifest;
}

describe('corridor cloud view', () => {
  it('knows when a briefing has corridor data', () => {
    expect(hasCorridorCloud(manifest(true), 'ecmwf')).toBe(true);
    expect(hasCorridorCloud(manifest(true), 'gfs')).toBe(false);
    expect(hasCorridorCloud(manifest(false), 'ecmwf')).toBe(false);
    expect(hasCorridorCloud(null, 'ecmwf')).toBe(false);
  });

  it('maps layers, with the shade only in graded', () => {
    const [max] = corridorVizLayers([corridorLayer], 'max');
    const [graded] = corridorVizLayers([corridorLayer], 'graded');
    expect(max.corridorShade).toBeUndefined();
    expect(graded.corridorShade).toBe(0.55);
    expect(max.corridorSharePct).toBe(40);
    expect(max.baseFt).toBe(2500);
  });

  it('route view keeps the route layers, max swaps in the corridor', () => {
    const m = manifest(true);
    const route = extractVizData(m, 'ecmwf', undefined, null, { cloudView: 'route' });
    const plain = extractVizData(manifest(false), 'ecmwf', undefined, null);
    const max = extractVizData(m, 'ecmwf', undefined, null, { cloudView: 'max' });
    expect(route.points[0].nwpCloudLayers).toEqual(plain.points[0].nwpCloudLayers);
    expect(max.points[0].nwpCloudLayers?.[0].baseFt).toBe(2500);
  });

  it('offers the picker only when available', () => {
    expect(cloudViewHtml('route', false)).toBe('');
    const html = cloudViewHtml('graded', true);
    expect(html).toContain('data-cloud-view');
    expect(html).toContain('value="graded" selected');
  });

  it('tooltip says how much of the corridor is cloudy', () => {
    expect(fmtCorridor(makeCloudLayer())).toBe('');
    const s = fmtCorridor(makeCloudLayer({ corridorSharePct: 40, corridorBknSharePct: 20 }));
    // Locales are not loaded in unit tests: the keys show through.
    expect(s).toBe(' · viz.cloudView.tooltipShare, viz.cloudView.tooltipBkn');
    expect(fmtCorridor(makeCloudLayer({ corridorSharePct: 40, corridorBknSharePct: 0 })))
      .toBe(' · viz.cloudView.tooltipShare');
  });

  it('band shade averages the two ends', () => {
    expect(corridorShade(makeCloudLayer(), null)).toBe(1);
    expect(corridorShade(makeCloudLayer({ corridorShade: 0.5 }), makeCloudLayer({ corridorShade: 1 }))).toBe(0.75);
  });
});
