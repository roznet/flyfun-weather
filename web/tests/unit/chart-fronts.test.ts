import { describe, expect, it } from 'vitest';
import {
  chartFrontsCreditLine, chartGapLabel, chartTimeLabel, chartTimesForInit, parseChartFrontsFile, pickChartFrontTime,
  type ChartFrontTime,
} from '../../ts/adapters/chart-fronts-adapter';
import { clipLine, frontSymbols } from '../../ts/visualization/front-symbols';

const t = (valid_time: string, chart_id = 'ana'): ChartFrontTime =>
  ({ valid_time, chart_id, run_cycle: 'c', init_time: valid_time, lead_h: 0 });
const TIMES = [t('2026-12-18T12:00:00Z'), t('2026-12-18T18:00:00Z'), t('2026-12-19T12:00:00Z', '036')];
const ms = (s: string): number => Date.parse(`2026-12-${s}:00:00Z`);

describe('pickChartFrontTime', () => {
  it('draws a chart up to 3 h away, with its signed gap', () => {
    expect(pickChartFrontTime(TIMES, ms('19T09'))).toMatchObject({ time: TIMES[2], gapH: 3, shown: true });
    expect(pickChartFrontTime(TIMES, ms('18T20'))).toMatchObject({ time: TIMES[1], gapH: -2, shown: true });
  });
  it('does not draw a farther one but still names the nearest', () => {
    expect(pickChartFrontTime(TIMES, ms('19T06'))).toMatchObject({ time: TIMES[2], gapH: 6, shown: false });
  });
  it('takes the earlier chart on a tie', () => {
    expect(pickChartFrontTime(TIMES, ms('18T15'))?.time).toBe(TIMES[0]);
  });
  it('never offers a time the run cannot reach', () => {
    const range = [ms('18T18'), ms('19T06')] as const;
    expect(pickChartFrontTime(TIMES, ms('19T06'), range)).toMatchObject({ time: TIMES[1], shown: false });
    expect(pickChartFrontTime(TIMES, ms('25T00'), [ms('25T00'), ms('26T00')])).toBeNull();
  });
  it('says the gap in words', () => {
    expect(chartGapLabel(0)).toBe("at this map's time");
    expect(chartGapLabel(-2)).toBe("2 h before this map's time");
  });
});

describe('chartTimesForInit', () => {
  const run = (init: string, lead: number, chart_id: string): ChartFrontTime => ({
    valid_time: new Date(ms(init) + lead * 3_600_000).toISOString(), chart_id, run_cycle: 'c',
    init_time: new Date(ms(init)).toISOString(), lead_h: lead,
  });
  const [ana, sat, sunOld, sun] = [run('19T00', 0, 'ana'), run('18T00', 36, '036'), run('18T00', 60, '060'), run('19T00', 36, '036')];
  const all = [ana, sat, sunOld, sun];
  const pick = (init: string | null, at: string) => {
    const p = pickChartFrontTime(chartTimesForInit(all, 'dwd', init ? ms(init) : null), ms(at));
    return p?.shown ? p.time : null;
  };
  it('Latest takes the newest run with a chart for each time, in any order', () => {
    expect(pick(null, '19T12')).toBe(sat);
    expect(pick(null, '20T12')).toBe(sun);
    expect(pickChartFrontTime([sun, sunOld], ms('20T12'))?.time).toBe(sun);
  });
  it('a chosen run shows only its own forecasts, and the analyses', () => {
    expect(pick('19T00', '19T12')).toBeNull();
    expect(pick('19T00', '20T12')).toBe(sun);
    expect(pick('18T00', '20T12')).toBe(sunOld);
    expect(pick('18T00', '19T00')).toBe(ana);
  });
  it("a 12Z Init takes DWD's 00Z charts of the day, but the Met Office's own", () => {
    expect(pick('18T12', '20T12')).toBe(sunOld);
    expect(chartTimesForInit(all, 'metoffice', ms('18T12'))).toEqual([ana]);
  });
  it('names the run of a forecast', () => {
    expect(chartTimeLabel(sat, new Date('2026-12-19T00:00:00Z'))).toBe('forecast +36 h from the 18 Dec 00Z run');
    expect(chartTimeLabel(sat, new Date('2027-01-01T00:00:00Z'))).toBe('forecast +36 h from the 18 Dec 2026 00Z run');
    expect(chartTimeLabel(ana)).toBe('analysis');
  });
});

describe('frontSymbols', () => {
  const east: [number, number][] = [[0, 0], [50, 0], [300, 0]];
  const tip = (p: [number, number][]): number => p.reduce((a, q) => (Math.abs(q[1]) > Math.abs(a) ? q[1] : a), 0);
  it('puts them on the left of the direction for +1 (up, with y down)', () => {
    expect(frontSymbols(east, 'cold', 1, 7, 60).every((s) => tip(s.polygon) < 0)).toBe(true);
    expect(frontSymbols(east, 'warm', -1, 7, 60).every((s) => tip(s.polygon) > 0)).toBe(true);
  });
  it('reversing the line and the side gives the same side on the map', () => {
    const back = [...east].reverse();
    expect(frontSymbols(back, 'cold', -1, 7, 60).every((s) => tip(s.polygon) < 0)).toBe(true);
  });
  it('uses the shape of the kind, alternating when occluded', () => {
    const shapes = (k: string): string[] => frontSymbols(east, k, 1, 7, 60).map((s) => s.shape);
    expect(new Set(shapes('cold'))).toEqual(new Set(['triangle']));
    expect(new Set(shapes('warm'))).toEqual(new Set(['semicircle']));
    expect(shapes('occluded').slice(0, 3)).toEqual(['triangle', 'semicircle', 'triangle']);
  });
  it('draws none without a side, and one on a short front', () => {
    expect(frontSymbols(east, 'cold', 0, 7, 60)).toEqual([]);
    expect(frontSymbols([[0, 0], [30, 0]], 'cold', 1, 7, 60)).toHaveLength(1);
  });
});

it('clipLine keeps only the runs inside the box', () => {
  const line: [number, number][] = [[-60, 50], [-40, 50], [-30, 50], [0, 80], [5, 50], [6, 50]];
  expect(clipLine(line, [[35, -45], [72, 40]])).toEqual([[[-40, 50], [-30, 50]], [[5, 50], [6, 50]]]);
});

describe('parseChartFrontsFile (#1128)', () => {
  const line = (kind: string, side: number, coordinates: unknown) =>
    ({ type: 'Feature', properties: { kind, side }, geometry: { type: 'LineString', coordinates } });
  const served = {
    type: 'FeatureCollection', source: 'Traced from a Deutscher Wetterdienst (DWD) surface chart',
    run_cycle: '2026-12-21T06Z', chart_id: '060', valid_time: '2026-12-23T12:00:00Z', init_time: '2026-12-21T00:00:00Z',
    label: 'DWD', attribution: '© Deutscher Wetterdienst (DWD), CC BY 4.0',
    features: [
      line('cold', -1, [[0, 50], [5, 52]]),
      line('warm', 2, [[1, 1]]), // one point: not a line
      line('trough', 1, [[0, 0], [1, 1]]), // not a front kind
      line('occluded', 0, [[0, 0], ['x', 1]]),
    ],
  };

  it('keeps only well-formed lines and reads the chart time', () => {
    const f = parseChartFrontsFile(served);
    expect(f.fronts).toEqual([{ kind: 'cold', side: -1, coordinates: [[0, 50], [5, 52]] }]);
    expect(f.label).toBe('DWD');
    expect(f.time).toMatchObject({ chart_id: '060', lead_h: 60, valid_time: '2026-12-23T12:00:00Z' });
  });

  it('writes the credit line, analysis or forecast', () => {
    const now = new Date('2026-12-21T12:00:00Z');
    expect(chartFrontsCreditLine(parseChartFrontsFile(served), now)).toBe(
      'DWD fronts, forecast +60 h from the 21 Dec 00Z run, valid Wed 23 Dec 12Z · © Deutscher Wetterdienst (DWD), CC BY 4.0, modified');
    const ana = { ...served, chart_id: 'ana', valid_time: '2026-12-21T06:00:00Z', init_time: '2026-12-21T06:00:00Z' };
    expect(chartFrontsCreditLine(parseChartFrontsFile(ana), now)).toBe(
      'DWD fronts, analysis, valid Mon 21 Dec 06Z · © Deutscher Wetterdienst (DWD), CC BY 4.0, modified');
  });

  it('falls back to the saved file’s source credit when it has no label', () => {
    const { label: _l, attribution: _a, ...saved } = served;
    const mo = { ...saved, source: 'Traced from a Met Office surface pressure chart, © Crown copyright', valid_time: null };
    const f = parseChartFrontsFile(mo);
    expect(f.label).toBe('Met Office');
    expect(f.time).toBeNull();
    expect(chartFrontsCreditLine(f)).toBe('Met Office fronts · Traced from a Met Office surface pressure chart, © Crown copyright, modified');
    expect(parseChartFrontsFile(saved).label).toBe('DWD');
  });

  it('refuses what has no features list, accepts a bare one', () => {
    for (const bad of [null, 'x', {}, { type: 'FeatureCollection' }, { features: 'x' }]) {
      expect(() => parseChartFrontsFile(bad)).toThrow();
    }
    expect(parseChartFrontsFile({ features: [] })).toMatchObject({ fronts: [], label: 'Chart', time: null });
  });
});
