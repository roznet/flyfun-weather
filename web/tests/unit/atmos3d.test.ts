import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { A3DFormatError, decodeA3D } from '../../ts/visualization/atmos3d/decode';
import { StepCache, chooseStep, type Atmos3DManifest, type Atmos3DRun } from '../../ts/visualization/atmos3d/loader';
import {
  airportDots, airportTip, nearestMapSlot, responseMatches,
} from '../../ts/visualization/atmos3d/airports';
import {
  DEFAULT_LAYERS, defaultSettings, formatLayerOverrides, parseLayerOverrides, WIND_CHOICES, windLabel,
} from '../../ts/visualization/atmos3d/state';
import {
  StepData, bilinear, cellDrawnByInner, cellInside, contourSegments, latOf, lonOf, longestFrontNear, lowestLow, px, pz,
  type Grid,
} from '../../ts/visualization/atmos3d/step-data';
import { legendHtml, runDetailsHtml, stampHtml } from '../../ts/visualization/atmos3d/legend';
import {
  ICING_PROXY, SHADE_GREY_DARK, SHADE_GREY_LIT, icingCode, icingTint, puffGrey,
} from '../../ts/visualization/atmos3d/layers/clouds';
import type { DayAvailability, ForecastMapResponse } from '../../ts/adapters/maps-adapter';

const fixture = (name: string): Buffer => readFileSync(new URL(`../fixtures/atmos3d/${name}`, import.meta.url));
const stepBuffer = (): ArrayBuffer => {
  const b = fixture('step.a3d');
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer;
};
const expected = JSON.parse(fixture('step.expected.json').toString()) as {
  header: Record<string, unknown>;
  arrays: Record<string, (number | null)[]>;
};

describe('.a3d decoder reads what the server encoder writes (#1072)', () => {
  it('matches decode_step on every array and the header', () => {
    const step = decodeA3D(stepBuffer());
    expect(Object.keys(expected.arrays).sort()).toEqual([...step.arrays.keys()].sort());
    for (const [name, want] of Object.entries(expected.arrays)) {
      const got = step.arrays.get(name)!;
      expect(got.length, name).toBe(want.length);
      want.forEach((w, i) => {
        if (w === null) expect(Number.isNaN(got[i]), `${name}[${i}]`).toBe(true);
        else expect(got[i], `${name}[${i}]`).toBeCloseTo(w, 3);
      });
    }
    const { arrays: _drop, ...header } = step.header;
    expect(header).toEqual(expected.header);
  });

  it('refuses torn and forged files', () => {
    const good = new Uint8Array(stepBuffer());
    expect(() => decodeA3D(good.slice(0, 6).buffer)).toThrow(A3DFormatError);
    const badMagic = good.slice();
    badMagic[0] = 0x58;
    expect(() => decodeA3D(badMagic.buffer)).toThrow(/magic/);
    expect(() => decodeA3D(good.slice(0, good.length - 8).buffer)).toThrow(/outside the file/);
    const hugeHeader = good.slice();
    new DataView(hugeHeader.buffer).setUint32(4, 1 << 30, true);
    expect(() => decodeA3D(hugeHeader.buffer)).toThrow(/past end/);
  });

  it('refuses a header whose array shape is not a list of whole sizes', () => {
    const good = new Uint8Array(stepBuffer());
    const hlen = new DataView(good.buffer).getUint32(4, true);
    const forge = (shape: unknown): ArrayBuffer => {
      const h = JSON.parse(new TextDecoder().decode(good.slice(8, 8 + hlen)));
      h.arrays[0].shape = shape;
      const text = new TextEncoder().encode(JSON.stringify(h).padEnd(hlen, ' '));
      expect(text.length).toBe(hlen);
      const out = good.slice();
      out.set(text, 8);
      return out.buffer;
    };
    expect(() => decodeA3D(forge('3x4'))).toThrow(/bad shape/);
    expect(() => decodeA3D(forge([3, 4.5]))).toThrow(/bad shape/);
  });
});

describe('StepData and geometry helpers', () => {
  const S = new StepData(decodeA3D(stepBuffer()));

  it('exposes levels, winds and the wide frame', () => {
    expect(S.levels).toEqual([925, 850, 700]);
    expect([...S.u.keys()]).toEqual([925, 850, 700]);
    expect(S.G).toEqual({ lat0: 45, lon0: 0, dlat: 1, dlon: 1, nlat: 3, nlon: 4 });
    expect(S.frontLines(925)).toHaveLength(1);
    expect(S.frontLines(500)).toEqual([]);
  });

  it('reads the server cloud shade and greys puffs by it (#1100)', () => {
    expect(S.shade.map((x) => x !== null)).toEqual([true, true, false]);
    expect(S.shade[0]![0]).toBe(0);
    expect(S.shade[0]![11]).toBeCloseTo(1, 5);
    expect(Number.isNaN(S.shade[1]![11])).toBe(true);
    expect(puffGrey(S.shade[0], 0, 500)).toBeCloseTo(SHADE_GREY_LIT, 5);
    expect(puffGrey(S.shade[0], 11, 500)).toBeCloseTo(SHADE_GREY_DARK, 5);
    // No shade at the level, or nodata in the cell: the height rule.
    expect(puffGrey(S.shade[2], 0, 9000)).toBeCloseTo(1, 5);
    expect(puffGrey(S.shade[1], 11, 0)).toBeCloseTo(0.76, 5);
  });

  it('reads the SFIP icing severity where the step carries it (#1087)', () => {
    expect(S.sfipIcing).toBe(true);
    expect(S.icing.map((x) => x !== null)).toEqual([true, true, false]);
    const sev = S.icing[0]!;
    expect(icingCode(sev, S.phase[0], true, 0)).toBe(0);   // nodata: none
    expect(icingCode(sev, S.phase[0], true, 3)).toBe(3);   // (0 + 3) % 4
    // An SFIP step leaves its levels without the array untinted, whatever the proxy bit.
    expect(icingCode(null, Float32Array.of(1 | 4), true, 0)).toBe(0);
    // Older steps: the proxy bit alone.
    expect(icingCode(null, Float32Array.of(1 | 4), false, 0)).toBe(ICING_PROXY);
    expect(icingCode(null, Float32Array.of(1), false, 0)).toBe(0);
    expect(icingCode(null, Float32Array.of(NaN), false, 0)).toBe(0);
    // One scale: deeper and more opaque with severity.
    const [l, m, sv] = [1, 2, 3].map((c) => icingTint(c)!);
    expect(l.alpha < m.alpha && m.alpha < sv.alpha).toBe(true);
    expect(icingTint(0)).toBeNull();
  });

  it('falls back to the wide frame outside the Europe lattice', () => {
    expect(S.mslAt(46, 1)).toBeCloseTo(1000 + 2.5 - 1.3, 1);
    // (44.5 N, -0.5 E) is only on the wide grid: i = 0.5, j = 0.5.
    expect(S.mslAt(44.5, -0.5)).toBeCloseTo(995 + 1 + 0.35, 1);
  });

  it('samples bilinearly and returns NaN outside', () => {
    const g: Grid = { lat0: 0, lon0: 0, dlat: 1, dlon: 1, nlat: 2, nlon: 2 };
    const f = [0, 10, 20, 30];
    expect(bilinear(f, g, 0.5, 0.5)).toBeCloseTo(15);
    expect(bilinear(f, g, 1, 1)).toBe(30);
    expect(Number.isNaN(bilinear(f, g, -0.1, 0))).toBe(true);
  });

  it('contours a ramp into one straight isobar and skips masked cells', () => {
    const g: Grid = { lat0: 0, lon0: 0, dlat: 1, dlon: 1, nlat: 3, nlon: 3 };
    const ramp = [1000, 1002, 1004, 1000, 1002, 1004, 1000, 1002, 1004];
    const seg = contourSegments(ramp, g, [1003]);
    expect(seg.length).toBe(2 * 4);
    for (let k = 1; k < seg.length; k += 2) expect(seg[k]).toBeCloseTo(1.5);
    expect(contourSegments(ramp, g, [1003], () => true)).toEqual([]);
    const withNaN = ramp.slice();
    withNaN[4] = NaN;
    expect(contourSegments(withNaN, g, [1003])).toEqual([]);
  });

  it('cellInside tells Europe cells inside the wide frame', () => {
    expect(cellInside(S.wideG, S.G, 1, 1)).toBe(true);
    expect(cellInside(S.wideG, S.G, 0, 0)).toBe(false);
  });

  it('cellDrawnByInner hands Europe cells without data back to the wide frame (#1086)', () => {
    // Fixture msl[0, 0] is NaN: the Europe cell (0, 0) has no data, so the
    // wide cell over it (1, 1) draws; the next one (1, 2) is Europe's.
    expect(Number.isNaN(S.msl[0])).toBe(true);
    expect(cellDrawnByInner(S.wideG, S.G, S.msl, 1, 1)).toBe(false);
    expect(cellDrawnByInner(S.wideG, S.G, S.msl, 1, 2)).toBe(true);
    expect(cellDrawnByInner(S.wideG, S.G, S.msl, 0, 0)).toBe(false);
  });

  it('projection round-trips', () => {
    expect(lonOf(px(-12.5))).toBeCloseTo(-12.5);
    expect(latOf(pz(63))).toBeCloseTo(63);
    expect(pz(50)).toBeLessThan(0); // north is −z
  });

  it('presets find the deepest low (edge included) and the longest nearby front', () => {
    const low = lowestLow(S.header.centres)!;
    expect(low.msl_hpa).toBe(989);
    expect(low.outside).toBe(true);
    const near = longestFrontNear(S.frontLines(925), 46, 1.5)!;
    expect(near.line.kind).toBe('cold');
    expect(near.lat).toBe(46);
    expect(longestFrontNear([], 46, 1.5)).toBeNull();
  });
});

describe('step choice follows the Synoptic picker', () => {
  const run = (init: string, hours: number[]): Atmos3DRun => ({
    format: 1, model: 'ecmwf', init, levels: [],
    steps: hours.map((h) => ({ hour: h, valid: new Date(Date.parse(init) + h * 3_600_000).toISOString().replace('.000', ''), file: '' })),
  });
  const m: Atmos3DManifest = {
    model: 'ecmwf',
    runs: [run('2026-12-11T12:00:00Z', [0, 3, 6, 9, 12, 15]), run('2026-12-12T00:00:00Z', [0, 3, 6])],
  };

  it('uses the same ECMWF run at the picker hour', () => {
    const c = chooseStep(m, 'ecmwf', '2026-12-11T12:00:00Z', 9);
    expect(c.kind === 'step' && c.sameRun && c.run.init).toBe('2026-12-11T12:00:00Z');
  });

  it('for another model, takes the newest 3D run with that valid time', () => {
    const c = chooseStep(m, 'icon', '2026-12-11T18:00:00Z', 6); // valid 12-12 00Z
    expect(c.kind).toBe('step');
    if (c.kind === 'step') {
      expect(c.sameRun).toBe(false);
      expect(c.run.init).toBe('2026-12-12T00:00:00Z');
      expect(c.step.hour).toBe(0);
    }
  });

  it('never borrows a neighbouring hour', () => {
    const c = chooseStep(m, 'icon', '2026-12-11T18:00:00Z', 7);
    expect(c.kind).toBe('none');
    expect(chooseStep({ model: 'ecmwf', runs: [] }, 'ecmwf', null, 0).kind).toBe('none');
  });

  it('with no picker init, uses the newest run', () => {
    const c = chooseStep(m, 'ecmwf', null, 3);
    expect(c.kind === 'step' && c.run.init).toBe('2026-12-12T00:00:00Z');
  });

  it('the step cache keeps the most recent and forgets failures', async () => {
    const cache = new StepCache(2);
    const r = m.runs[0];
    let calls = 0;
    const ok = () => { calls++; return Promise.resolve(decodeA3D(stepBuffer())); };
    await cache.get(r, 0, ok);
    await cache.get(r, 3, ok);
    await cache.get(r, 0, ok); // hit, now most recent
    await cache.get(r, 6, ok); // evicts 3
    expect(calls).toBe(3);
    expect(cache.has(r, 3)).toBe(false);
    expect(cache.has(r, 0)).toBe(true);
    await expect(cache.get(r, 9, () => Promise.reject(new Error('x')))).rejects.toThrow();
    await Promise.resolve();
    expect(cache.has(r, 9)).toBe(false);
  });
});

describe('airport dots from the forecast map', () => {
  const now = Date.parse('2026-12-12T08:00:00Z');
  const days: DayAvailability[] = [
    { day: 0, date: '2026-12-12', available: true, hours: [6, 9, 12, 15, 18], models: ['ecmwf', 'gfs'] },
    { day: 1, date: '2026-12-13', available: true, hours: [6, 9, 12, 15, 18], models: ['gfs'] },
  ];

  const slot = (iso: string, d = days) => nearestMapSlot(Date.parse(iso), now, d);

  it('uses the valid hour itself when the map has it', () => {
    expect(slot('2026-12-12T12:00:00Z')).toEqual({ day: 0, hour: 12, slotMs: Date.parse('2026-12-12T12:00:00Z'), reason: null });
  });

  it('takes the nearest ECMWF hour otherwise, the earlier one on a tie', () => {
    expect(slot('2026-12-12T21:00:00Z')).toMatchObject({ day: 0, hour: 18 });
    expect(slot('2026-12-12T03:00:00Z')).toMatchObject({ day: 0, hour: 6 });
    expect(slot('2026-12-12T13:30:00Z')).toMatchObject({ day: 0, hour: 12 });
    // Day 1 has no ECMWF: its hours are never used.
    expect(slot('2026-12-13T00:00:00Z')).toMatchObject({ day: 0, hour: 18 });
    const two: DayAvailability[] = [
      days[0], { day: 1, date: '2026-12-13', available: true, hours: [6, 12], models: ['ecmwf'] },
    ];
    expect(slot('2026-12-13T00:00:00Z', two)).toMatchObject({ day: 0, hour: 18 });
    expect(slot('2026-12-13T09:00:00Z', two)).toMatchObject({ day: 1, hour: 6 });
  });

  it('says why when no hour is within the cap', () => {
    expect(slot('2026-12-13T03:00:00Z').reason).toMatch(/within 6 h/);
    expect(slot('2026-12-20T12:00:00Z').reason).toMatch(/within 6 h/);
    expect(slot('2026-12-12T12:00:00Z', [days[1]]).reason).toMatch(/no ECMWF data/);
    expect(slot('2026-12-12T12:00:00Z', null).reason).toMatch(/no ECMWF data/);
  });

  const model = (over: Record<string, unknown>) => ({
    ceiling_ft: null, visibility_m: null, wind_speed_kt: null, wind_dir_deg: null, wind_gust_kt: null,
    crosswind_kt: null, headwind_kt: null, best_runway_id: null, gust_crosswind_kt: null,
    gust_headwind_kt: null, cloud_cover_pct: null, cape_jkg: null, convective_risk: 'none',
    temperature_c: null, flight_category: 'VFR', ...over,
  });
  const resp = {
    forecast_time: '2026-12-12T12:00:00+00:00',
    model_init_times: { ecmwf: '2026-12-12T00:00:00Z' },
    airports: [
      { icao: 'ZZAA', lat: 49, lon: 2, models: { ecmwf: model({ ceiling_ft: 1100, visibility_m: 4200, flight_category: 'MVFR' }) } },
      { icao: 'ZZBB', lat: 50, lon: 3, models: { ecmwf: model({}) } }, // all null: left out
      { icao: 'ZZCC', lat: 51, lon: 4, models: { gfs: model({ ceiling_ft: 500 }) } }, // no ECMWF
    ],
  } as unknown as ForecastMapResponse;

  it('keeps ECMWF rows with data only', () => {
    const dots = airportDots(resp);
    expect(dots.map((d) => d.icao)).toEqual(['ZZAA']);
    expect(airportTip(dots[0])).toBe('ZZAA · MVFR · ceiling 1,100 ft · vis 4.2 km (ECMWF)');
    expect(airportTip(dots[0], 18)).toBe('ZZAA · MVFR · ceiling 1,100 ft · vis 4.2 km (ECMWF 18Z)');
    expect(responseMatches(resp, Date.parse('2026-12-12T12:00:00Z'))).toBe(true);
    expect(responseMatches(resp, Date.parse('2026-12-12T15:00:00Z'))).toBe(false);
  });
});

describe('wind level labels', () => {
  it('names each pressure level by its flight level', () => {
    expect(windLabel(850)).toBe('Wind FL50 (850 hPa)');
    expect(windLabel(925)).toBe('Wind FL25 (925 hPa)');
    expect(windLabel(500)).toBe('Wind FL180 (500 hPa)');
    expect(windLabel(250)).toBe('Wind FL340 (250 hPa)');
    expect(windLabel(0)).toBe('Wind off');
    expect(windLabel(600)).toBe('Wind 600 hPa');
    for (const L of WIND_CHOICES) if (L) expect(windLabel(L)).toMatch(/^Wind FL\d+ \(\d+ hPa\)$/);
  });
});

describe('3D settings in the URL', () => {
  it('stores only overrides of the defaults', () => {
    expect(formatLayerOverrides({ ...DEFAULT_LAYERS })).toBe('');
    const s = { ...DEFAULT_LAYERS, icing: true, fronts: false };
    expect(formatLayerOverrides(s)).toBe('-fronts,icing');
    expect(parseLayerOverrides('-fronts,icing')).toEqual(s);
    expect(parseLayerOverrides('bogus,,-')).toEqual({ ...DEFAULT_LAYERS });
  });
});

describe('stamp and legend', () => {
  const S = new StepData(decodeA3D(stepBuffer()));
  const base = {
    header: S.header, settings: defaultSettings(), otherRunNote: null, airportCount: 0,
    airportNote: null, airportRun: null, puffs: 1234, fps: null,
  };

  it('shows no box when nothing changes the meaning; run, time and counts in the details', () => {
    expect(stampHtml({ ...base, airportCount: 600 })).toBe('');
    const d = runDetailsHtml({ ...base, airportCount: 600, fps: 58 });
    expect(d).toContain('ECMWF run Sat 12 Dec 00Z · valid Sat 12 Dec 12Z (+12 h)');
    expect(d).toContain('Vertical ×60');
    expect(d).toContain('1,234 cloud cells ≥ 50 %');
    expect(d).toContain('2 front lines (default gate)');
    expect(d).toContain('600 airports');
    expect(d).toContain('58 fps');
  });

  it('keeps the other-run note on the line, the airport reason in the details', () => {
    const i = { ...base, airportNote: 'the forecast map starts today', otherRunNote: 'drawing ECMWF <x>' };
    expect(stampHtml(i)).toContain('drawing ECMWF &lt;x&gt;');
    expect(runDetailsHtml(i)).toContain('Airports: none, the forecast map starts today.');
  });

  it('notes a borrowed forecast-map hour over the scene and in the details', () => {
    const i = { ...base, airportCount: 600, airportSlot: '2026-12-12T09:00:00Z' };
    expect(stampHtml(i)).toContain('Airports from the nearest forecast hour, Sat 12 Dec 09Z.');
    expect(runDetailsHtml(i)).toContain('600 airports at Sat 12 Dec 09Z, the nearest forecast-map hour');
  });

  it('says on the line when fronts are missing', () => {
    const header = { ...S.header, fronts: { ...S.header.fronts!, status: 'missing' } } as typeof S.header;
    expect(stampHtml({ ...base, header })).toContain('Fronts unavailable');
  });

  it('legend states the rules it was given', () => {
    const l = legendHtml(S.header, { ...defaultSettings(), cloudMin: 70 });
    expect(l).toContain('≥ 70 %');
    expect(l).toContain('FL180');
    expect(l).toContain('Fronts (experimental)');
    expect(l).toContain('cumulonimbus');
    expect(l).toContain('SFIP (Belo-Pereira 2015)');
    expect(l).not.toContain('Icing proxy');
    expect(l).toContain('Grey: darker the more cloud water');
  });

  it('legend gives ICON its SFIP icing once the step has cloud water (#1100)', () => {
    const icon = legendHtml({ ...S.header, model: 'icon' }, defaultSettings());
    expect(icon).toContain('SFIP (Belo-Pereira 2015), ICON-EU');
    expect(icon).toContain('without vertical motion');
    expect(icon).toContain('up to about 300 hPa');
    expect(icon).not.toContain('not available');
    const { shade: _s, ...rules } = S.header.rules;
    expect(legendHtml({ ...S.header, rules }, defaultSettings())).toContain('Grey by height');
  });

  it('legend falls back to the proxy for older steps and says ICON has none', () => {
    const { icing: _drop, ...rules } = S.header.rules;
    const old = legendHtml({ ...S.header, rules }, defaultSettings());
    expect(old).toContain('Icing proxy');
    expect(old).not.toContain('Belo-Pereira');
    const icon = legendHtml({ ...S.header, model: 'icon', rules: { ...rules, icing_proxy: false } }, defaultSettings());
    expect(icon).toContain('not available for ICON-EU');
  });
});
