/** DWD's own fronts as lines, traced by the server from its surface charts
 *  (`fetch/chart_fronts.py`), for the Synoptic map's "DWD fronts" layer.
 *
 *  DWD draws one moment per chart: an analysis every 6 h and one forecast a day.
 *  A chart is shown only near its own time and never moved between charts. */

export type DwdFrontKind = 'cold' | 'warm' | 'occluded';

export interface DwdFront {
  kind: DwdFrontKind;
  /** Side of the line its symbols are on (the way it moves): +1 left of the
   *  line's direction, −1 right, 0 not readable on the chart. */
  side: number;
  /** [lon, lat] vertices. */
  coordinates: [number, number][];
}

/** A moment DWD drew fronts for, and the chart they come from. */
export interface DwdFrontTime {
  valid_time: string;
  run_cycle: string;
  chart_id: string;
  init_time: string | null; // forecast charts: the ICON run
  lead_h: number;
}

export interface DwdFrontIndex {
  attribution_html: string;
  times: DwdFrontTime[];
}

/** Farthest a chart may be from the map's time and still be drawn. */
export const DWD_FRONT_MAX_GAP_H = 3;

async function getJson<T>(url: string): Promise<T> {
  const resp = await fetch(url, { credentials: 'include' });
  if (!resp.ok) throw new Error(`DWD fronts HTTP ${resp.status}`);
  return resp.json();
}

export const fetchDwdFrontIndex = (): Promise<DwdFrontIndex> => getJson('/api/synoptic-charts/dwd/fronts');

interface FrontsGeoJson {
  features: { properties: { kind: DwdFrontKind; side: number }; geometry: { coordinates: [number, number][] } }[];
}

export async function fetchDwdFronts(t: DwdFrontTime): Promise<DwdFront[]> {
  const body = await getJson<FrontsGeoJson>(
    `/api/synoptic-charts/dwd/${encodeURIComponent(t.run_cycle)}/${encodeURIComponent(t.chart_id)}/fronts`);
  return body.features.map((f) => ({ ...f.properties, coordinates: f.geometry.coordinates }));
}

export interface DwdFrontPick {
  time: DwdFrontTime;
  /** Hours from the map's time to the chart's: + = the chart is later. */
  gapH: number;
  /** Close enough to draw. */
  shown: boolean;
}

/** The chart nearest the map's time (the earlier one on a tie), or null.
 *  `range`: the times the map can show (ms); a chart farther than the gap limit
 *  outside it can never be reached, so it is not offered. */
export function pickDwdFrontTime(
  times: readonly DwdFrontTime[], targetMs: number, range?: readonly [number, number],
): DwdFrontPick | null {
  const limit = DWD_FRONT_MAX_GAP_H * 3_600_000;
  let best: { time: DwdFrontTime; gap: number } | null = null;
  for (const time of times) {
    const at = Date.parse(time.valid_time);
    if (range && (at < range[0] - limit || at > range[1] + limit)) continue;
    const gap = at - targetMs;
    if (!best || Math.abs(gap) < Math.abs(best.gap)) best = { time, gap };
  }
  return best && {
    time: best.time, gapH: best.gap / 3_600_000, shown: Math.abs(best.gap) <= limit,
  };
}

/** "analysis" or "forecast +36 h". */
export const dwdChartLabel = (t: DwdFrontTime): string =>
  t.chart_id === 'ana' ? 'analysis' : `forecast +${t.lead_h} h`;

/** "at this map's time", "1 h before this map's time", "3 h after …". */
export function dwdGapLabel(gapH: number): string {
  const h = Math.round(Math.abs(gapH));
  return h < 1 ? "at this map's time" : `${h} h ${gapH < 0 ? 'before' : 'after'} this map's time`;
}
