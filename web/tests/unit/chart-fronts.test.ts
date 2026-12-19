import { describe, expect, it } from 'vitest';
import { chartGapLabel, pickChartFrontTime, type ChartFrontTime } from '../../ts/adapters/chart-fronts-adapter';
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
