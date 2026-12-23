/** Debrief replay: the cross-section takes its observed inputs from the
 *  replayed tick (#1135). Stored ticks carry no per-station samples
 *  (`stations: []`), so the radar heights must still come through, the
 *  station layers must not fall back to (or pretend to) data, and a tick
 *  without heights must read "not recorded", never clear air. */

import { describe, it, expect } from 'vitest';

import { extractVizData, getUnavailableLayers, RADAR_CLEAR, RADAR_NOT_SEEN } from '../../ts/visualization/data-extract';
import {
  observedRadarLayer, radarBadgeText, radarReplayNote,
} from '../../ts/visualization/cross-section/layers/observed-radar';
import { observedSurfaceLayer } from '../../ts/visualization/cross-section/layers/observed-surface';
import { observedTopsLayer } from '../../ts/visualization/cross-section/layers/observed-tops';
import type { ObservedConditions, ObservedRadarProfile, RouteAnalysesManifest } from '../../ts/store/types';
import type { CoordTransform, VizRouteData } from '../../ts/visualization/types';

const TICK = '2026-12-23T08:35:00+00:00';

function manifest(): RouteAnalysesManifest {
  return {
    route_name: 'ZZ', target_date: '2026-12-23', departure_time: '2026-12-23T08:00:00Z',
    flight_duration_hours: 1, total_distance_nm: 3, cruise_altitude_ft: 6000, models: ['gfs'], analyses: [],
  } as RouteAnalysesManifest;
}

function profile(dbz: number): ObservedRadarProfile {
  return {
    valid_time: '2026-12-23T08:29:00Z', oldest_scan_time: '2026-12-23T08:22:00Z', age_minutes: 6,
    alt_step_ft: 500, alt_top_ft: 40000, distances_nm: [0, 1, 2],
    columns: [
      [[RADAR_NOT_SEEN, 2], [RADAR_CLEAR, 78]],
      [[RADAR_NOT_SEEN, 2], [dbz, 10], [RADAR_CLEAR, 50], [RADAR_NOT_SEEN, 18]],
      [[RADAR_NOT_SEEN, 2], [RADAR_CLEAR, 78]],
    ],
    echo_top_dbz: 18, core_dbz: 45,
    echo_top_ft: [null, 6000, null], echo_top_capped: [false, false, false],
    core_top_ft: [null, null, null], core_top_capped: [false, false, false],
    column_age_minutes: [6, 6, 6], seen_fraction: 1,
    radars: [{ id: 'zzrad', name: 'ZZ', lat: 50, lon: 2, height_m: 100, newest_scan_time: null,
      oldest_scan_time: null, sweeps: 4, max_elevation_deg: 6 }],
    attribution: { producer: null, license: null, url: null, text: 'Radar volumes' },
  };
}

/** A tick as `/live/at` serves it: per-source metadata, no samples. */
function storedTick(over: Partial<ObservedConditions> = {}): ObservedConditions {
  const meta = (source: string) => ({
    source, quantity: source, units: 'dBZ', valid_time: '2026-12-23T08:30:00Z', age_minutes: 5,
    window_minutes: 0, attribution: { producer: null, license: null, url: null, text: source }, stations: [],
  });
  return {
    computed_at: TICK, corridor_nm: 20, radii_nm: [5, 10, 20],
    stations: [{ id: 'P000', name: null, lat: 50, lon: 1, enroute_distance_nm: 0, distance_from_route_nm: 0 }],
    reflectivity: meta('opera_dbzh') as never,
    rain_rate: null, cloud_tops: meta('eumetsat_ctth') as never, lightning: meta('eumetsat_li') as never,
    summary: '', summary_lines: [], sources: [],
    ...over,
  } as ObservedConditions;
}

function extract(observed: ObservedConditions | null, replayAt: string | null) {
  return extractVizData(manifest(), 'gfs', 12000, null, { observedConditions: observed, observedReplayAt: replayAt });
}

/** Canvas stub that records the text drawn. */
function recordingCtx() {
  const texts: string[] = [];
  const ctx = new Proxy({} as Record<string, unknown>, {
    get(target, key) {
      if (key === 'fillText') return (t: string) => { texts.push(t); };
      if (key === 'measureText') return (t: string) => ({ width: t.length * 6 });
      if (key in target) return target[key as string];
      return () => undefined;
    },
    set(target, key, value) { target[key as string] = value; return true; },
  });
  return { ctx: ctx as unknown as CanvasRenderingContext2D, texts };
}

const transform = {
  distanceToX: (d: number) => d * 10, altitudeToY: (a: number) => 400 - a / 100,
  plotArea: { left: 0, top: 0, width: 300, height: 400 },
} as unknown as CoordTransform;

describe('replayed tick on the cross-section (#1135)', () => {
  it('draws the radar heights of a tick with stations: []', () => {
    const data = extract(storedTick({ radar_profile: profile(30) }), TICK);
    expect(data.observed).not.toBeNull();
    expect(data.observed!.points).toEqual([]);
    expect(data.observed!.radarProfile!.cells[1][2]).toBe(30);
    expect(data.observed!.replay).toEqual({ tickAt: TICK, radarProfileReason: null });
    expect(getUnavailableLayers(data).has('observed-radar')).toBe(false);
  });

  it('changes the heights between two ticks', () => {
    const a = extract(storedTick({ radar_profile: profile(30) }), TICK).observed!.radarProfile!;
    const b = extract(storedTick({ radar_profile: profile(48) }), '2026-12-23T08:45:00+00:00').observed!.radarProfile!;
    expect(a.cells[1][2]).toBe(30);
    expect(b.cells[1][2]).toBe(48);
  });

  it('station layers draw nothing and say they are unavailable, not the latest data', () => {
    const data = extract(storedTick({ radar_profile: profile(30) }), TICK);
    const unavailable = getUnavailableLayers(data);
    expect(unavailable.has('observed-surface')).toBe(true);
    expect(unavailable.has('observed-tops')).toBe(true);
    for (const layer of [observedSurfaceLayer, observedTopsLayer]) {
      const { ctx, texts } = recordingCtx();
      layer.render(ctx, transform, data as VizRouteData);
      // No "Radar reflectivity 08:30Z · 5 min old" over an empty strip.
      expect(texts).toEqual([]);
    }
  });

  it('names the tick on the badge and keeps the age measured then', () => {
    const data = extract(storedTick({ radar_profile: profile(30) }), TICK);
    const text = radarBadgeText(data.observed!.radarProfile!, data.observed!.replay!);
    expect(text).toBe('Radar volumes 08:29Z · 6 min old at the 08:35Z tick');
    const { ctx, texts } = recordingCtx();
    observedRadarLayer.render(ctx, transform, data as VizRouteData);
    expect(texts).toContain(text);
    // Off the replay the badge is unchanged.
    expect(radarBadgeText(data.observed!.radarProfile!, null)).toBe('Radar volumes 08:29Z · 6 min old');
  });

  it('a tick without heights reads "not recorded", with the server reason when there is one', () => {
    const old = extract(storedTick(), TICK);
    expect(old.observed!.radarProfile).toBeNull();
    const { ctx, texts } = recordingCtx();
    observedRadarLayer.render(ctx, transform, old as VizRouteData);
    expect(texts).toEqual(['Radar heights not recorded at 08:35Z']);

    const over = extract(storedTick({ radar_profile_reason: 'not kept in the replay: the flight\'s recording passed its size limit' }), TICK);
    expect(radarReplayNote(over.observed!.replay!)).toBe(
      'Radar heights at 08:35Z: not kept in the replay: the flight\'s recording passed its size limit');

    // A tick that recorded no observed block at all still says so.
    const none = extract(null, TICK);
    expect(none.observed!.replay!.tickAt).toBe(TICK);
    expect(getUnavailableLayers(none).has('observed-radar')).toBe(false);
  });

  it('leaves the latest-data path as it was', () => {
    // No replay, no samples: still nothing (unchanged), and no badge.
    const data = extract(storedTick({ radar_profile: profile(30) }), null);
    expect(data.observed).toBeNull();
    expect(getUnavailableLayers(data).has('observed-radar')).toBe(true);
  });
});
