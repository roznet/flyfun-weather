/** Corridor icing view (#1137): the same picker swaps the server's corridor
 *  bands in for Ogimet-NWP and SFIP; Route only, compare and the other icing
 *  methods keep the route, and the panel says so. */

import { describe, it, expect } from 'vitest';

import { corridorIcingZones, extractVizData, hasCorridorIcing } from '../../ts/visualization/data-extract';
import { icingViewHtml } from '../../ts/visualization/controls/panel';
import { corridorZoneShade } from '../../ts/visualization/cross-section/layers/corridor-shade';
import { fmtCorridorIcing } from '../../ts/visualization/cross-section/tooltip-formatters';
import type { CorridorIcingBand, RouteAnalysesManifest } from '../../ts/store/types';

const band: CorridorIcingBand = {
  base_ft: 3000, top_ft: 6000, risk: 'moderate', icing_type: 'mixed', mean_temperature_c: -6,
  light_share_pct: 40, moderate_share_pct: 6.7, shade: 0.627,
};

function manifest(withIcing: boolean): RouteAnalysesManifest {
  const sounding = {
    cloud_layers: [], icing_zones: [], inversion_layers: [],
    icing_ogimet_nwp_zones: [{ base_ft: 3500, top_ft: 5000, risk: 'light', icing_type: 'rime' }],
    sfip_zones: [{ base_ft: 3500, top_ft: 5000, risk: 'light', icing_type: 'rime', mean_sfip_100: 30, variant: 'full' }],
    nwp_cloud_layers: [], vertical_motion: { cat_risk_layers: [] }, indices: {},
  };
  return {
    route_name: 'ZZ test', waypoints: ['ZZAA', 'ZZBB'], departure_time: '2026-12-24T12:00:00Z',
    flight_duration_hours: 1, cruise_altitude_ft: 6000, total_distance_nm: 10, models: ['ecmwf'],
    cloud_corridor: { width_km: 30, sample_spacing_km: 2.143, samples_per_point: 15,
      models: { ecmwf: 'ecmwf' }, version: 3, icing_models: withIcing ? ['ecmwf'] : [] },
    analyses: [0, 1].map((i) => ({
      point_index: i, lat: 50, lon: 2 + i * 0.2, distance_from_origin_nm: 10 * i,
      interpolated_time: '2026-12-24T12:00:00Z', waypoint_icao: null,
      sounding: { ecmwf: sounding }, wind_components: {}, model_divergence: [],
      corridor_cloud_layers: { ecmwf: [] },
      corridor_icing: withIcing ? { ecmwf: { ogimet_nwp: [band], sfip: [band] } } : undefined,
    })),
  } as unknown as RouteAnalysesManifest;
}

describe('corridor icing view', () => {
  it('knows when a briefing has corridor icing', () => {
    expect(hasCorridorIcing(manifest(true), 'ecmwf')).toBe(true);
    expect(hasCorridorIcing(manifest(false), 'ecmwf')).toBe(false);
    expect(hasCorridorIcing(manifest(true), 'gfs')).toBe(false);
  });

  it('route view keeps the route zones, graded swaps in the bands with their shade', () => {
    const route = extractVizData(manifest(true), 'ecmwf', undefined, null, { cloudView: 'route' });
    expect(route.points[0].icingOgimetNwpZones[0].risk).toBe('light');
    expect(route.points[0].sfipZones[0].variant).toBe('full');
    const graded = extractVizData(manifest(true), 'ecmwf', undefined, null, { cloudView: 'graded' });
    const og = graded.points[0].icingOgimetNwpZones[0];
    expect(og.risk).toBe('moderate');
    expect(og.corridorShade).toBe(0.627);
    expect(graded.points[0].sfipZones[0].variant).toBe('corridor');
    const max = extractVizData(manifest(true), 'ecmwf', undefined, null, { cloudView: 'max' });
    expect(max.points[0].icingOgimetNwpZones[0].corridorShade).toBeUndefined();
  });

  it('a briefing without corridor icing keeps the route in every view', () => {
    const graded = extractVizData(manifest(false), 'ecmwf', undefined, null, { cloudView: 'graded' });
    expect(graded.points[0].icingOgimetNwpZones[0].risk).toBe('light');
  });

  it('a moderate band seen in one sample of fifteen stays clearly visible', () => {
    const [z] = corridorIcingZones([band], 'graded');
    expect(corridorZoneShade(z, null)).toBeGreaterThanOrEqual(0.6);
    expect(corridorZoneShade({}, null)).toBe(1);
  });

  it('tooltip gives the shares', () => {
    expect(fmtCorridorIcing({})).toBe('');
    expect(fmtCorridorIcing({ corridorLightSharePct: 40, corridorModerateSharePct: 6.7 }))
      .toBe(' · viz.cloudView.tooltipIcing');
  });

  it('icing family: picker, and notes wherever the route is still drawn', () => {
    const ids = ['icing-bands', 'icing-ogimet-nwp-bands', 'ieng-icing-bands', 'sfip-bands', 'sld-bands'];
    const layers = { 'icing-bands': false, 'icing-ogimet-nwp-bands': true, 'ieng-icing-bands': false, 'sfip-bands': true, 'sld-bands': true };
    expect(icingViewHtml(layers, ids, 'graded', false, false, false)).toBe('');
    const ok = icingViewHtml(layers, ids, 'graded', true, true, false);
    expect(ok).toContain('data-cloud-view');
    expect(ok).not.toContain('viz-corridor-note');
    expect(icingViewHtml(layers, ids, 'graded', true, false, false)).toContain('viz.cloudView.icingNone');
    expect(icingViewHtml({ ...layers, 'icing-bands': true }, ids, 'max', true, true, false))
      .toContain('viz.cloudView.icingMethods');
    expect(icingViewHtml(layers, ids, 'route', true, false, false)).not.toContain('viz-corridor-note');
    const cmp = icingViewHtml(layers, ids, 'graded', true, true, true);
    expect(cmp).toContain('viz.cloudView.compareRoute');
    expect(cmp).not.toContain('data-cloud-view');
  });
});
