import { readFileSync } from 'node:fs';
import type * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { decodeA3D } from '../../ts/visualization/atmos3d/decode';
import { StepData, unitsPerMetre } from '../../ts/visualization/atmos3d/step-data';
import { defaultSettings } from '../../ts/visualization/atmos3d/state';
import type { BuildCtx, Textures } from '../../ts/visualization/atmos3d/layers/common';
import {
  MAX_DROPS, PRECIP_FALL, PrecipFx, buildPrecip, dropsPerCell, precipDrops,
} from '../../ts/visualization/atmos3d/layers/precip';

const step = (): StepData => {
  const b = readFileSync(new URL('../fixtures/atmos3d/step.a3d', import.meta.url));
  return new StepData(decodeA3D(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer));
};

/** Flat paper (dip and terrain off), as the Swift and Kotlin parity tests build it. */
const flatCtx = (S: StepData, vex = 60): BuildCtx => {
  const vs = unitsPerMetre(vex);
  const s = defaultSettings();
  return {
    S, layers: { ...s.layers, dip: false, terrain: false }, cloudMin: s.cloudMin, vs,
    sheet: () => 0, ground: () => 0, Y: (_la, _lo, m) => m * vs, tex: {} as Textures,
  };
};

describe('falling precipitation (#1099)', () => {
  it('puts 3 / 6 / 12 drops in a light / moderate / heavy cell', () => {
    expect(dropsPerCell(0.4)).toBe(0);
    expect(dropsPerCell(0.5)).toBe(3);
    expect(dropsPerCell(2.49)).toBe(3);
    expect(dropsPerCell(2.5)).toBe(6);
    expect(dropsPerCell(7.6)).toBe(12);
    expect(dropsPerCell(Number.NaN)).toBe(0);
    expect(dropsPerCell(12) / dropsPerCell(1)).toBe(4);
  });

  it('builds the fixture drops the phones build (parity numbers)', () => {
    const d = precipDrops(flatCtx(step()));
    // Same numbers asserted by Atmos3DTests.swift and Atmos3DTest.kt.
    const sumSpan = [...d.steady.fall, ...d.sway.fall].filter((_, i) => i % 4 === 0).reduce((a, b) => a + b, 0);
    expect(sumSpan).toBeCloseTo(PARITY.sumSpanBothVertices, 3);
    expect(d.count).toBe(PARITY.count);
    expect(d.steady.pos.length / 6 + d.sway.pos.length / 6).toBe(d.count);
    expect(d.steady.pos.length / 6).toBe(PARITY.steady);
    const f = d.steady.fall.length ? d.steady.fall : d.sway.fall;
    expect(f.slice(0, 8).map((v) => Math.round(v * 1e4) / 1e4)).toEqual(PARITY.firstFall);
  });

  it('every drop falls within its column and its tail stays under the cloud base', () => {
    const d = precipDrops(flatCtx(step()));
    for (const set of [d.steady, d.sway]) {
      for (let v = 0; v < set.fall.length; v += 8) {
        const [span, seed, speed, tail0, span1, seed1, speed1, tail] = set.fall.slice(v, v + 8);
        expect(span).toBeGreaterThan(0);
        expect(seed).toBeGreaterThanOrEqual(0);
        expect(seed).toBeLessThan(1);
        expect(speed).toBeGreaterThan(0);
        expect(tail0).toBe(0);
        expect([span1, seed1, speed1]).toEqual([span, seed, speed]);
        expect(tail).toBeGreaterThan(0);
        expect(tail).toBeLessThanOrEqual(span / 2 + 1e-9);
      }
    }
  });

  it('snow falls at a fifth of the rain speed and sways', () => {
    expect(PRECIP_FALL[5].speedM * 5).toBe(PRECIP_FALL[1].speedM);
    expect(PRECIP_FALL[5].sway).toBe(true);
    expect(PRECIP_FALL[1].sway).toBe(false);
  });

  it('thins evenly under the cap', () => {
    const S = step();
    const heavy = new Float32Array(S.tp!.length).fill(20);
    const big = Object.assign(Object.create(Object.getPrototypeOf(S)), S, { tp: heavy }) as StepData;
    expect(precipDrops(flatCtx(big)).count).toBe(S.tp!.length * 12); // under MAX_DROPS
    const d = precipDrops(flatCtx(big), 50);
    expect(d.count).toBe(Math.ceil((S.tp!.length * 12) / Math.ceil((S.tp!.length * 12) / 50)));
    expect(d.count).toBeLessThanOrEqual(50);
    expect(MAX_DROPS).toBe(30_000);
  });

  it('only a uniform changes per frame', () => {
    const g = buildPrecip(flatCtx(step()));
    const fx = g.userData.fx as PrecipFx;
    expect(fx.active).toBe(g.children.length > 0);
    const before = g.children.map((c) => ((c as THREE.LineSegments).geometry.getAttribute('fall').version));
    expect(fx.update(12_345)).toBe(fx.active);
    expect(fx.time.value).toBeCloseTo(12.345, 6);
    expect(fx.update(3_600_000 + 500)).toBe(fx.active);
    expect(fx.time.value).toBeCloseTo(0.5, 6);
    const after = g.children.map((c) => ((c as THREE.LineSegments).geometry.getAttribute('fall').version));
    expect(after).toEqual(before);
  });
});

/** Flat paper, vex 60, on the shared fixture. */
const PARITY = { count: 24, steady: 6, firstFall: [2.325, 0.5764, 4.5, 0, 2.325, 0.5764, 4.5, 1.1625], sumSpanBothVertices: 178.2,
};
