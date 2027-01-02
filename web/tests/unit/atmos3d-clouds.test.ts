/** Cloud puffs (#1162): extra cloud levels, lifting off the model ground and
 *  merging instead of dropping over the cap. Pure rules, no three.js scene. */
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { decodeA3D, type A3DHeader, type A3DStep } from '../../ts/visualization/atmos3d/decode';
import { StepData } from '../../ts/visualization/atmos3d/step-data';
import {
  GROUND_CLEARANCE_M, LOW_KEEP_M, MAX_MERGE, cloudCandidates, cloudPuffs, mergeBlocks,
} from '../../ts/visualization/atmos3d/layers/clouds';

const fixtureStep = (): StepData => {
  const b = readFileSync(new URL('../fixtures/atmos3d/step.a3d', import.meta.url));
  return new StepData(decodeA3D(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer));
};

/** An n × n lattice, one value per level for gh and cc, flat ground at `zs`. */
function synthetic(n: number, levels: { p: number; gh: number; cc: number }[], zs = 0, extra: number[] = []): StepData {
  const lat = { lat0: 45, lon0: 0, dlat: 0.25, dlon: 0.25, n_lat: n, n_lon: n };
  const fill = (v: number): Float32Array => new Float32Array(n * n).fill(v);
  const arrays = new Map<string, Float32Array>([['msl', fill(1013)], ['zs', fill(zs)]]);
  for (const L of levels) { arrays.set(`gh_${L.p}`, fill(L.gh)); arrays.set(`cc_${L.p}`, fill(L.cc)); }
  const header = {
    model: 'ecmwf', frame: { europe: lat, wide: lat },
    levels: levels.map((L) => L.p).filter((p) => !extra.includes(p)), cloud_levels: extra,
    wind_levels: [], front_levels: [],
  } as unknown as A3DHeader;
  return new StepData({ header, arrays } as A3DStep);
}

describe('3D cloud levels (#1162)', () => {
  it('draws the header cloud_levels with levels, bottom up, and leaves levels alone', () => {
    const S = fixtureStep();
    expect(S.levels).toEqual([925, 850, 700]);
    expect(S.cloud.levels).toEqual([925, 850, 800, 700]);
    expect(S.cloud.cc[2]).toBe(S.cloud.cc[S.cloud.levels.indexOf(800)]);
    expect(S.cloud.shade[2]![0]).toBeCloseTo(0.2, 3);
  });

  it('a step without cloud_levels draws its levels only', () => {
    const S = synthetic(2, [{ p: 925, gh: 800, cc: 60 }]);
    expect(S.cloud.levels).toEqual([925]);
  });
});

describe('3D puffs off the model ground (#1162)', () => {
  it('lifts buried cells to just above the ground, one puff per column', () => {
    // 1000 and 950 hPa both under 400 m ground, 925 above it.
    const S = synthetic(3, [
      { p: 1000, gh: 110, cc: 90 }, { p: 950, gh: 300, cc: 60 }, { p: 925, gh: 800, cc: 70 },
    ], 400);
    const d = cloudCandidates(S, 50);
    expect(d.n).toBe(18); // 9 at 925 + 9 lifted columns
    for (let k = 0; k < d.n; k++) expect(d.jh[k]).toBeGreaterThanOrEqual(400 + GROUND_CLEARANCE_M);
    const lifted = [...d.l].map((l, k) => (l === 3 ? k : -1)).filter((k) => k >= 0);
    expect(lifted).toHaveLength(9);
    for (const k of lifted) {
      expect(d.jh[k]).toBe(400 + GROUND_CLEARANCE_M);
      expect(d.c[k]).toBe(90);       // the largest buried cover
      expect(d.w[k]).toBe(2);        // stands for both buried cells
      expect(d.lowB[k]).toBe(400);
    }
    const P = cloudPuffs(S, 50);
    expect(P.cellCount).toBe(27);    // every cloud cell counted, none dropped
  });

  it('keeps jittered puffs above the ground and their box off it', () => {
    const S = synthetic(4, [{ p: 925, gh: 450, cc: 80 }, { p: 850, gh: 1500, cc: 0 }], 400);
    const d = cloudCandidates(S, 50);
    expect(d.n).toBe(16);
    for (let k = 0; k < d.n; k++) {
      expect(d.jh[k]).toBeGreaterThanOrEqual(400 + GROUND_CLEARANCE_M);
      expect(d.lowB[k]).toBeGreaterThanOrEqual(400);
    }
  });

  it('the box of a puff raised off the ground still holds it', () => {
    const S = synthetic(4, [{ p: 950, gh: 410, cc: 80 }, { p: 925, gh: 430, cc: 0 }], 400);
    const d = cloudCandidates(S, 50);
    for (let k = 0; k < d.n; k++) {
      expect(d.upB[k]).toBeGreaterThanOrEqual(d.jh[k]);
      expect(d.lowB[k]).toBeLessThan(d.jh[k]);
    }
  });

  it('a lifted column keeps the shade of a level below one that has none', () => {
    const S = synthetic(2, [{ p: 1000, gh: 100, cc: 90 }, { p: 950, gh: 300, cc: 90 }], 400, [950]);
    S.cloud.shade[0] = new Float32Array(4).fill(1);   // 950 hPa carries no shade array
    expect(S.cloud.shade[1]).toBeNull();
    for (const g of cloudCandidates(S, 50).grey.slice(0, 4)) expect(g).toBeCloseTo(0.35, 6);
  });

  it('the fixture lifts its one buried 925 hPa cloud cell', () => {
    const S = fixtureStep();
    const d = cloudCandidates(S, 30);
    const lifted = [...d.l].filter((l) => l === S.cloud.levels.length);
    expect(lifted).toHaveLength(1);
    let cells = 0;
    for (const cc of S.cloud.cc) for (const c of cc) if (c >= 30) cells++;
    expect([...d.w].reduce((a, b) => a + b, 0)).toBe(cells);
  });
});

describe('3D puff cap merges instead of dropping (#1162)', () => {
  // 8 × 8 full cover at one low (1000 m) and one high (5000 m) level: 128 cells.
  const S = synthetic(8, [{ p: 925, gh: 1000, cc: 100 }, { p: 500, gh: 5000, cc: 100 }]);
  const L = S.cloud.levels.length;

  it('under the cap nothing merges', () => {
    const P = cloudPuffs(S, 50);
    expect(P.blocks).toEqual({ low: 1, high: 1 });
    expect(P.count).toBe(128);
  });

  it('merges cloud at or above FL100 first', () => {
    const d = cloudCandidates(S, 50);
    expect(LOW_KEEP_M).toBe(3048);
    expect(mergeBlocks(d, L, S.G, 80)).toEqual({ low: 1, high: 2 });   // 64 + 16
    const P = cloudPuffs(S, 50, 80);
    expect(P.count).toBe(80);
    expect(P.cellCount).toBe(128);
    const high = [...P.span].filter((x) => x === 2);
    expect(high).toHaveLength(16);
  });

  it('merges low cloud only once high cloud is at the largest block', () => {
    const d = cloudCandidates(S, 50);
    expect(mergeBlocks(d, L, S.G, 68)).toEqual({ low: 1, high: MAX_MERGE });  // 64 + 4
    expect(mergeBlocks(d, L, S.G, 20)).toEqual({ low: 2, high: MAX_MERGE });  // 16 + 4
  });

  it('gives the room freed by merging low cloud back to high cloud', () => {
    const d = cloudCandidates(S, 50);
    expect(mergeBlocks(d, L, S.G, 40)).toEqual({ low: 2, high: 2 });  // 16 + 16, not 16 + 4
    const P = cloudPuffs(S, 50, 40);
    expect(P.count).toBe(32);
    expect(P.cellCount).toBe(128);
  });

  it('past the largest block both tiers grow together, so the cap holds', () => {
    const d = cloudCandidates(S, 50);
    expect(mergeBlocks(d, L, S.G, 2)).toEqual({ low: 8, high: 8 });   // 1 + 1
    const P = cloudPuffs(S, 50, 2);
    expect(P.count).toBe(2);
    expect(P.cellCount).toBe(128);
  });

  it('spreads merged puffs inside their block instead of on a grid', () => {
    const P = cloudPuffs(S, 50, 40);                 // 2 x 2 blocks, 0.5 deg
    const off: number[] = [];
    for (let g = 0; g < P.count; g++) {
      for (const x of [0, 1]) {
        const o = P.at[g * 3 + x] - P.box[g * 4 + x]; // from the block centre
        expect(Math.abs(o)).toBeLessThanOrEqual(0.25);
        off.push(Math.abs(o));
      }
    }
    expect(off.filter((o) => o > 0.06).length).toBeGreaterThan(off.length / 3);
  });

  it('30 % never draws fewer cloud cells than 50 %', () => {
    const F = fixtureStep();
    for (const max of [3, 6, 1000]) {
      expect(cloudPuffs(F, 30, max).cellCount).toBeGreaterThanOrEqual(cloudPuffs(F, 50, max).cellCount);
    }
  });

  it('a merged puff sits at its members mean and keeps the worst icing', () => {
    const P = cloudPuffs(S, 50, 80);
    const k = [...P.span].indexOf(2);
    expect(P.at[k * 3 + 2]).toBeGreaterThan(4000);
    expect(P.cover[k]).toBe(100);
  });
});

// The phones' builders (`A3DSceneBuilder.swift` / `.kt`) read this file and
// must produce the same puffs: regenerate with UPDATE_A3D_PUFFS=1 after an
// intended change, and change all three clients together.
describe('3D puff parity fixture (#1162)', () => {
  const url = new URL('../fixtures/atmos3d/puffs.expected.json', import.meta.url);
  const round = (x: number): number => Math.round(x * 1e4) / 1e4;
  const cases = [{ cloudMin: 30, max: 40_000 }, { cloudMin: 30, max: 12 }, { cloudMin: 30, max: 4 }, { cloudMin: 50, max: 40_000 }];
  const now = cases.map(({ cloudMin, max }) => {
    const P = cloudPuffs(fixtureStep(), cloudMin, max);
    const puffs = [];
    for (let g = 0; g < P.count; g++) {
      puffs.push([P.at[g * 3], P.at[g * 3 + 1], P.at[g * 3 + 2], P.cover[g], P.grey[g], P.span[g],
        P.box[g * 4 + 2], P.box[g * 4 + 3]].map(round));
    }
    return { cloudMin, max, blocks: P.blocks, cellCount: P.cellCount, puffs };
  });

  it('matches the committed parity fixture', async () => {
    if (process.env.UPDATE_A3D_PUFFS) {
      const { writeFileSync } = await import('node:fs');
      writeFileSync(url, JSON.stringify(now, null, 1) + '\n');
    }
    expect(now).toEqual(JSON.parse(readFileSync(url).toString()));
  });
});
