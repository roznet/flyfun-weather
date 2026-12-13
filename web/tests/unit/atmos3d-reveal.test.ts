import { describe, expect, it } from 'vitest';
import { REVEAL, revealFraction } from '../../ts/visualization/atmos3d/step-data';

describe('handover layer reveal (#1080)', () => {
  it('opens with the ground and fronts only', () => {
    expect(revealFraction('base', 0)).toBe(1);
    expect(revealFraction('fronts', 0)).toBe(1);
    for (const k of Object.keys(REVEAL)) expect(revealFraction(k, 0)).toBe(0);
  });

  it('shows everything once the heights are in', () => {
    for (const k of Object.keys(REVEAL)) expect(revealFraction(k, 1)).toBe(1);
  });

  it('stages the layers: isobars before clouds before airports and wind', () => {
    expect(revealFraction('isobars', 0.3)).toBeGreaterThan(revealFraction('clouds', 0.3));
    expect(revealFraction('clouds', 0.5)).toBeGreaterThan(revealFraction('airports', 0.5));
    expect(revealFraction('wind', 0.5)).toBe(revealFraction('airports', 0.5));
  });

  it('rises monotonically within its span', () => {
    let prev = -1;
    for (let r = 0; r <= 1.0001; r += 0.05) {
      const v = revealFraction('clouds', r);
      expect(v).toBeGreaterThanOrEqual(prev);
      prev = v;
    }
  });
});

describe('front reveal on the handover (#1080)', () => {
  it('keeps nothing extra at the start: other levels and bands come in early in the tilt', () => {
    expect(revealFraction('frontsOther', 0)).toBe(0);
    expect(revealFraction('frontsOther', 0.45)).toBe(1);
    expect(revealFraction('frontsOther', 0.3)).toBeGreaterThan(revealFraction('clouds', 0.3));
  });
});
