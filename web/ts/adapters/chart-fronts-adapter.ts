/** The fronts DWD and the Met Office drew, as lines traced by the server from
 *  their surface charts (`fetch/chart_fronts.py`), for the Synoptic map's "Chart
 *  fronts" layer. Met Office is served to admins only until it gives permission.
 *
 *  One chart is one moment: DWD has an analysis every 6 h and one forecast a day,
 *  the Met Office an analysis every 12 h and forecasts 12 h or more apart.
 *  A chart is shown only near its own time and never moved between charts. */

import { utcRunLabel } from '../utils/utc-format';

export type ChartFrontKind = 'cold' | 'warm' | 'occluded';

export interface ChartFront {
  kind: ChartFrontKind;
  /** Side of the line its symbols are on (the way it moves): +1 left of the
   *  line's direction, −1 right, 0 not readable on the chart. */
  side: number;
  /** [lon, lat] vertices. */
  coordinates: [number, number][];
}

/** Chart sources with traced fronts. */
export type ChartFrontSource = 'dwd' | 'metoffice';

/** A moment fronts were drawn for, and the chart they come from. */
export interface ChartFrontTime {
  valid_time: string;
  run_cycle: string;
  chart_id: string;
  init_time: string; // the chart's model run (an analysis: its own time)
  lead_h: number;
}

export interface ChartFrontIndex {
  label: string; // 'DWD' | 'Met Office'
  attribution_html: string;
  /** Only admins are served this source. */
  admin_only: boolean;
  times: ChartFrontTime[];
}

/** Farthest a chart may be from the map's time and still be drawn. */
export const CHART_FRONT_MAX_GAP_H = 3;

async function getJson<T>(url: string): Promise<T> {
  const resp = await fetch(url, { credentials: 'include' });
  if (!resp.ok) throw new Error(`Chart fronts HTTP ${resp.status}`);
  return resp.json();
}

export const fetchChartFrontIndex = (source: ChartFrontSource): Promise<ChartFrontIndex> =>
  getJson(`/api/synoptic-charts/${source}/fronts`);

interface FrontsGeoJson {
  features: { properties: { kind: ChartFrontKind; side: number }; geometry: { coordinates: [number, number][] } }[];
}

export async function fetchChartFronts(source: ChartFrontSource, t: ChartFrontTime): Promise<ChartFront[]> {
  const body = await getJson<FrontsGeoJson>(
    `/api/synoptic-charts/${source}/${encodeURIComponent(t.run_cycle)}/${encodeURIComponent(t.chart_id)}/fronts`);
  return body.features.map((f) => ({ ...f.properties, coordinates: f.geometry.coordinates }));
}

export interface ChartFrontPick {
  time: ChartFrontTime;
  /** Hours from the map's time to the chart's: + = the chart is later. */
  gapH: number;
  /** Close enough to draw. */
  shown: boolean;
}

/** The run whose forecast charts go with a chosen Init (ms). DWD draws them from
 *  its 00Z run only, so a 12Z Init takes that day's. */
export const chartRunForInit = (source: ChartFrontSource, initMs: number): number =>
  source === 'dwd' ? Math.floor(initMs / 86_400_000) * 86_400_000 : initMs;

/** The charts to choose from: for Init "Latest" (`initMs` null) all of them, for a
 *  chosen run only its own forecasts. Analyses always stay: they show what
 *  happened, not another run's forecast. */
export function chartTimesForInit(
  times: readonly ChartFrontTime[], source: ChartFrontSource, initMs: number | null,
): readonly ChartFrontTime[] {
  if (initMs == null) return times;
  const run = chartRunForInit(source, initMs);
  return times.filter((t) => t.chart_id === 'ana' || Date.parse(t.init_time) === run);
}

/** The chart nearest the map's time (the earlier time on a tie, then the newest
 *  run, an analysis being the newest there can be), or null.
 *  `range`: the times the map can show (ms); a chart farther than the gap limit
 *  outside it can never be reached, so it is not offered. */
export function pickChartFrontTime(
  times: readonly ChartFrontTime[], targetMs: number, range?: readonly [number, number],
): ChartFrontPick | null {
  const limit = CHART_FRONT_MAX_GAP_H * 3_600_000;
  let best: { time: ChartFrontTime; gap: number } | null = null;
  for (const time of times) {
    const at = Date.parse(time.valid_time);
    if (range && (at < range[0] - limit || at > range[1] + limit)) continue;
    const gap = at - targetMs;
    const closer = best ? Math.abs(best.gap) - Math.abs(gap) : 1;
    if (!best || closer > 0 || (gap === best.gap && Date.parse(time.init_time) > Date.parse(best.time.init_time))) best = { time, gap };
  }
  return best && {
    time: best.time, gapH: best.gap / 3_600_000, shown: Math.abs(best.gap) <= limit,
  };
}

/** "analysis" or "forecast +36 h from the 18 Dec 00Z run". */
export const chartTimeLabel = (t: ChartFrontTime): string =>
  t.chart_id === 'ana' ? 'analysis' : `forecast +${t.lead_h} h from the ${utcRunLabel(new Date(t.init_time))} run`;

/** "at this map's time", "1 h before this map's time", "3 h after …". */
export function chartGapLabel(gapH: number): string {
  const h = Math.round(Math.abs(gapH));
  return h < 1 ? "at this map's time" : `${h} h ${gapH < 0 ? 'before' : 'after'} this map's time`;
}
