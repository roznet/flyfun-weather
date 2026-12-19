/** Synoptic Forecast tab's URL keys (`syn.*`, #796), composed by `maps-main.ts`.
 *
 * Model, init, level and hour are data-driven (the Hewson manifest): a linked
 * value the manifest no longer has falls back the way the pickers already do
 * (first model with data, newest init, 850 hPa or the first level, hour
 * clamped to the run), keeping the other params. Empty `syn.init` = newest.
 *
 * `syn.base` links the map and the "Model relief" basemap (#1080, the
 * default, so a plain link opens on it) only:
 * chart sources (DWD / Met Office) depend on the viewer's access, so a chart
 * is written as the map. `syn.view` records the view on the map or relief
 * (both geographic, with zoom levels that match at 47°N), not on a chart.
 *
 * 3D view (#1072): `syn.mode` picks 2D or 3D (`syn.view` was already the 2D
 * map position); `syn.l3d` holds layer overrides of the 3D defaults
 * ("precip,-fronts"), then wind level (0 = off), cloud threshold and vertical
 * factor. The 3D camera is not linked. */

import type { ColorScale, HewsonMetric } from './hewson-colormaps';
import { mapViewField } from '../utils/map-view';
import type { UrlValues } from '../utils/url-state';
import {
  CLOUD_CHOICES, DEFAULT_CLOUD_MIN, DEFAULT_VEX, DEFAULT_WIND, VEX_CHOICES, WIND_CHOICES,
} from './atmos3d/state';

export type SynopticMode = '2d' | '3d';
export type SynopticBase = 'osm' | 'relief';

export const SYNOPTIC_METRICS: readonly HewsonMetric[] = [
  'theta_e', 'gradient', 'neg_laplacian', 'tfp', 'advection', 'tendency',
];
export const SYNOPTIC_FRONT_GATES: readonly string[] = [
  'off', 'default', 'default-gap75', 'strict', 'sensitive', 'gradient-only',
];

export const SYNOPTIC_URL_SCHEMA = {
  'syn.model':   { default: 'ecmwf' },
  'syn.init':    { default: '' },
  'syn.level':   { default: 850, values: [925, 850, 700] as readonly number[] },
  'syn.metric':  { default: 'tfp' as HewsonMetric, values: SYNOPTIC_METRICS },
  'syn.hour':    { default: 0 },
  // Percent, so the int codec applies (the map takes 0..1).
  'syn.opacity': { default: 20, values: Array.from({ length: 101 }, (_, i) => i) as readonly number[] },
  'syn.scale':   { default: 'default' as ColorScale, values: ['default', 'storm'] as readonly ColorScale[] },
  'syn.fronts':  { default: 'default', values: SYNOPTIC_FRONT_GATES },
  // Fronts traced from a source's charts (2D and 3D). A source the viewer may
  // not see (Met Office, admins only) falls back to off.
  'syn.cfronts': { default: 'off', values: ['off', 'dwd', 'metoffice'] as readonly string[] },
  'syn.view':    mapViewField(),
  'syn.mode':    { default: '2d' as SynopticMode, values: ['2d', '3d'] as readonly SynopticMode[] },
  'syn.base':    { default: 'relief' as SynopticBase, values: ['osm', 'relief'] as readonly SynopticBase[] },
  'syn.l3d':     { default: '' },
  'syn.wind3d':  { default: DEFAULT_WIND, values: WIND_CHOICES },
  'syn.cloud3d': { default: DEFAULT_CLOUD_MIN, values: CLOUD_CHOICES },
  'syn.vex':     { default: DEFAULT_VEX, values: VEX_CHOICES },
  // A flight's route in the 3D view (#1089): `<flight_id>/<pack timestamp>`.
  'syn.route':   { default: '' },
};

export type SynopticUrlValues = UrlValues<typeof SYNOPTIC_URL_SCHEMA>;

/** The Synoptic tab's 3D view with a flight's route (#1089): it opens on the
 *  step nearest the departure, looking at the route from the side. */
export function route3dMapUrl(flightId: string, packTimestamp: string): string {
  const p = new URLSearchParams();
  p.set('tab', 'synoptic');
  p.set('syn.mode', '3d');
  p.set('syn.route', `${flightId}/${packTimestamp}`);
  return `maps.html?${p.toString()}`;
}
