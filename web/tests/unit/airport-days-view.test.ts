/** Days view of the airport panel (#1158), rendered from the shared fixture
 *  `app/fixtures/api/airport-days.json` (written by the server's own builder). */

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

import type { AirportDaysResponse } from '../../ts/adapters/maps-adapter';
import {
  airportDaysHtml, ceilingText, dayLabel, resolveDaysMode, stripSlots, summaryText,
} from '../../ts/visualization/airport-days-view';

const FIXTURE = resolve(__dirname, '../../../app/fixtures/api/airport-days.json');
const data = (): AirportDaysResponse => JSON.parse(readFileSync(FIXTURE, 'utf8')) as AirportDaysResponse;

const html = (over: Partial<Parameters<typeof airportDaysHtml>[0]> = {}) =>
  airportDaysHtml({ data: data(), mode: 'majority', open: new Set(), selected: null, ...over });

describe('airport days view', () => {
  it('folds every day by default, one row per day with its numbers', () => {
    const d = data();
    const out = html();
    expect((out.match(/class="ad-day"/g) ?? []).length).toBe(d.days.length);
    expect(out).not.toContain('ad-open');
    const third = d.days[2].modes.majority!.summary;
    expect(out).toContain(summaryText(third));
  });

  it('keeps the last day under the right hours, with gaps at 09 and 15Z', () => {
    const d = data();
    const last = d.days[d.days.length - 1];
    expect(last.hours).toEqual([6, 12, 18]);
    const strip = stripSlots(last, d.hours, 'majority');
    expect(strip.map((c) => (c == null ? null : last.hours[c.index]))).toEqual([6, null, 12, null, 18]);
  });

  it('a model that does not reach a day says so instead of drawing an empty strip', () => {
    const d = data();
    const far = d.days.find((x) => !x.modes.icon)!;
    expect(far).toBeTruthy();
    const out = html({ mode: 'icon' });
    expect(out).toContain('No ICON data');
  });

  it('an opened day lists its hours and every model strip', () => {
    const d = data();
    const day = d.days[2];
    const out = html({ open: new Set([day.date]) });
    expect((out.match(/class="ad-hr/g) ?? []).length).toBe(day.hours.length);
    for (const m of ['GFS', 'ICON', 'ECMWF', 'Majority']) expect(out).toContain(`<span>${m}</span>`);
    expect(out).toContain(`models differ at ${day.split_hours} of ${day.hours.length} hours`);
  });

  it('outlines the map slot and fades past slots', () => {
    const d = data();
    const out = html({ selected: { date: d.days[1].date, hour: 12 } });
    expect((out.match(/is-sel/g) ?? []).length).toBe(1);
    expect(out).toMatch(/ad-cell[^"]*is-past/);
  });

  it('falls back to majority when the asked model is nowhere in the payload', () => {
    const d = data();
    expect(resolveDaysMode(d, 'gfs')).toBe('gfs');
    const noIcon = { ...d, days: d.days.map((x) => ({ ...x, modes: { ...x.modes, icon: undefined } })) };
    expect(resolveDaysMode(noIcon, 'icon')).toBe('majority');
  });

  it('formats', () => {
    expect(dayLabel('2026-12-31')).toBe('Thu 31');
    expect(ceilingText(null)).toBe('none');
    expect(ceilingText(12000)).toBe('CAVOK');
    expect(summaryText({
      lowest_ceiling_ft: 450, lowest_ceiling_hour: 15, lowest_visibility_m: 1500,
      max_wind: { dir_deg: 210, speed_kt: 22, hour: 12, gust_kt: 36 }, max_crosswind_kt: 12,
      convective: null, alt_required: true, temp_min_c: 7, temp_max_c: 11,
      lowest_freezing_level_ft: 5500, worst_category: 'LIFR',
    })).toBe('450 ft 15Z · 22G36 kt');
  });

  it('writes CAVOK without a unit', () => {
    const d = data();
    const s = { ...d.days[2].modes.majority!.summary!, lowest_ceiling_ft: 12000, lowest_ceiling_hour: 9 };
    expect(summaryText(s)).toBe('CAVOK 09Z · 22G36 kt');
    d.days[2].modes.gfs!.summary!.lowest_ceiling_ft = 12000;
    const out = html({ data: d, open: new Set(d.days.map((x) => x.date)) });
    expect(out).toContain('CAVOK');
    expect(out).not.toContain('CAVOK ft');
  });

  it('never grades a day', () => {
    expect(html({ open: new Set(data().days.map((d) => d.date)) })).not.toMatch(/\b(go|no-go|verdict|best window)\b/i);
  });

  it('places the gust tick against the drawn fill, even for a calm wind with a gust', () => {
    const d = data();
    const day = d.days[2];
    const v = day.modes.majority!.slots[0]!;
    v.wind_speed_kt = 0;
    v.wind_gust_kt = 12;
    const out = html({ data: d, open: new Set(d.days.map((x) => x.date)) });
    expect(out).not.toMatch(/NaN|Infinity/);
    // 12 kt on a 40 kt scale = 30 %, the fill is clamped to 4 %: the tick sits past it.
    expect(out).toContain('left:750.0%');
  });
});
