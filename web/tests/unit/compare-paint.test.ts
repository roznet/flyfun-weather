/**
 * Compare view agreement painting (#1043): the client only maps server tiers
 * to styles and builds band geometry; nothing here counts models.
 */
import { describe, it, expect } from 'vitest';

import type { AgreementBandPoint, AgreementInterval } from '../../ts/types/compare';
import {
  buildIntervalBands, intervalAt, textureKindFor, tierStyle,
  TURBULENCE_TIER_ALPHA, parseRgba,
} from '../../ts/visualization/cross-section/compare-paint';
import { formatIntervalReadout } from '../../ts/visualization/cross-section/compare-interaction';

function iv(base: number, top: number, extra: Partial<AgreementInterval> = {}): AgreementInterval {
  return {
    base_ft: base, top_ft: top, with_data: 3, agree: 3, tier: 'all',
    severity: 'moderate', worst: 'moderate',
    by_model: { ecmwf: 'moderate', gfs: 'moderate', icon: 'moderate' },
    ...extra,
  };
}

function pt(i: number, intervals: AgreementInterval[]): AgreementBandPoint {
  return { point_index: i, distance_nm: i * 10, with_data: 3, no_data: [], intervals };
}

describe('tierStyle', () => {
  it('maps tiers to solid / stripes / sparse texture for icing', () => {
    expect(tierStyle('icing-bands', iv(0, 1)).fill.kind).toBe('solid');
    const most = tierStyle('icing-bands', iv(0, 1, { tier: 'most' }));
    expect(most.fill).toMatchObject({ kind: 'pattern', pattern: 'stripes' });
    expect(most.edge).toBeNull();
    const some = tierStyle('icing-bands', iv(0, 1, { tier: 'some' }));
    expect(some.fill).toMatchObject({ kind: 'pattern', pattern: 'hatch' });
    expect(some.edge?.dash).toBeDefined();
  });

  it('uses dots for the one-model tier on clouds', () => {
    const s = tierStyle('square-nwp-cloud-bands', iv(0, 1, { tier: 'some', severity: 70 }));
    expect(s.fill).toMatchObject({ kind: 'pattern', pattern: 'dots' });
  });

  it('uses opacity tiers for turbulence', () => {
    expect(textureKindFor('cat-bands')).toBe('opacity');
    for (const tier of ['all', 'most', 'some'] as const) {
      const s = tierStyle('cat-bands', iv(0, 1, { tier, severity: 'moderate' }));
      expect(s.fill.kind).toBe('solid');
      if (s.fill.kind === 'solid') {
        expect(parseRgba(s.fill.color)?.[3]).toBeCloseTo(TURBULENCE_TIER_ALPHA[tier], 2);
      }
    }
  });

  it('colours by the server severity, not by any model', () => {
    const light = tierStyle('icing-bands', iv(0, 1, { severity: 'light' }));
    const severe = tierStyle('icing-bands', iv(0, 1, { severity: 'severe' }));
    expect(light.fill).not.toEqual(severe.fill);
  });
});

describe('interval geometry', () => {
  it('draws one flat cell per interval, out to the midpoints', () => {
    const bands = buildIntervalBands([
      pt(0, [iv(1000, 3000)]),
      pt(1, [iv(2000, 4000), iv(9000, 10000)]),
      pt(2, [iv(2500, 3500)]),
    ]);
    expect(bands).toHaveLength(4);
    expect(bands[0].band).toEqual([
      { distance: 0, base: 1000, top: 3000 },
      { distance: 5, base: 1000, top: 3000 },
    ]);
    const mid = bands.filter((b) => b.pointIndex === 1).map((b) => b.band);
    expect(mid).toEqual([
      [{ distance: 5, base: 2000, top: 4000 }, { distance: 15, base: 2000, top: 4000 }],
      [{ distance: 5, base: 9000, top: 10000 }, { distance: 15, base: 9000, top: 10000 }],
    ]);
    expect(bands[3].band[1].distance).toBe(20);
  });

  it('finds the interval under the cursor', () => {
    const p = pt(0, [iv(1000, 3000), iv(5000, 6000)]);
    expect(intervalAt(p, 5500)?.base_ft).toBe(5000);
    expect(intervalAt(p, 4000)).toBeNull();
  });
});

describe('readout', () => {
  it('reads per-model values, count, majority and worst from the interval', () => {
    const text = formatIntervalReadout(iv(4000, 6000, {
      severity: 'moderate', worst: 'severe',
      by_model: { ecmwf: 'severe', gfs: 'light', icon: 'moderate' },
    }), 'icing-bands');
    expect(text).toContain('3 of 3, all agree, most reach moderate, worst severe');
    expect(text).toContain('severe');
  });

  it('shows cloud cover as a percentage', () => {
    const text = formatIntervalReadout(iv(1000, 2000, {
      tier: 'most', agree: 2, severity: 70, worst: 90,
      by_model: { ecmwf: 90, gfs: 70, icon: 0 },
    }), 'square-nwp-cloud-bands');
    expect(text).toContain('most reach 70%, worst 90%');
  });
});
