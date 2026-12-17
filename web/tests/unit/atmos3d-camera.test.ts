import { describe, expect, it } from 'vitest';
import { PRESET_NAMES, TILT_MAX_DEG, camOrbit, formatCam, parseCam, type ExactCam } from '../../ts/visualization/atmos3d/camera';
import { OVERVIEW, R_MAX, R_MIN, TOP_PH, viewWidthKm, type Orbit } from '../../ts/visualization/atmos3d/step-data';

const VEX = 30;

function close(a: Orbit, b: Orbit): void {
  expect(a.tx).toBeCloseTo(b.tx, 2);
  expect(a.tz).toBeCloseTo(b.tz, 2);
  expect(a.ty).toBeCloseTo(b.ty, 2);
  expect(a.r).toBeCloseTo(b.r, 1);
  expect(a.th).toBeCloseTo(b.th, 2);
  expect(a.ph).toBeCloseTo(b.ph, 2);
}

describe('3D camera strings (#1114)', () => {
  it('reads every preset name, any case and spacing', () => {
    for (const p of PRESET_NAMES) expect(parseCam(p)).toEqual({ preset: p });
    expect(parseCam('  route: ABOVE ')).toEqual({ preset: 'Route: above' });
    expect(parseCam('overview')).toEqual({ preset: 'Overview' });
  });

  it('reads the exact form, with the height optional', () => {
    expect(parseCam('50.1,8.5,900,-20,55')).toEqual({ lat: 50.1, lon: 8.5, widthKm: 900, heading: -20, tilt: 55, altKm: 0 });
    expect(parseCam('50.1, 8.5, 900, -20, 55, 3.2')).toEqual({ lat: 50.1, lon: 8.5, widthKm: 900, heading: -20, tilt: 55, altKm: 3.2 });
  });

  it('rejects what is not a camera', () => {
    for (const bad of [null, undefined, '', 'Route', 'side', '50,8,900,0', '50,8,900,0,40,1,2', '50,8,,0,40',
      '50,8,abc,0,40', '95,8,900,0,40', '50,190,900,0,40', '50,8,0,0,40', '50,8,-5,0,40', '50,8,900,0,-1',
      '50,8,900,0,91', 'NaN,8,900,0,40', '50,8,Infinity,0,40']) {
      expect(parseCam(bad), String(bad)).toBeNull();
    }
  });

  it('round-trips an orbit at the same aspect', () => {
    const orbits: Orbit[] = [
      { ...OVERVIEW },
      { tx: 12.3, ty: 4, tz: -8.1, r: 90, th: 0.35, ph: 1.0 },
      { tx: -20, ty: 6, tz: 10, r: 85, th: -0.55, ph: 1.12 },
      { tx: 3, ty: 0, tz: -2, r: 400, th: 0, ph: TOP_PH * 100 },
    ];
    for (const aspect of [1.6, 0.6, 16 / 9]) {
      for (const o of orbits) {
        const s = formatCam(o, aspect, VEX);
        const spec = parseCam(s) as ExactCam;
        expect(spec, s).not.toBeNull();
        close(camOrbit(spec, aspect, VEX), o);
        // Formatting again gives the same string: stable under copy / paste.
        expect(formatCam(camOrbit(spec, aspect, VEX), aspect, VEX)).toBe(s);
      }
    }
  });

  it('keeps the visible width, not the distance, across window sizes', () => {
    const spec = parseCam('47,11,800,0,50') as ExactCam;
    for (const aspect of [0.7, 1, 1.8]) {
      expect(viewWidthKm(camOrbit(spec, aspect, VEX).r, aspect)).toBeCloseTo(800, 6);
    }
    expect(camOrbit(spec, 1.8, VEX).r).toBeLessThan(camOrbit(spec, 0.7, VEX).r);
  });

  it('puts the target where the string says', () => {
    const o = camOrbit(parseCam('47,11,800,90,0,2') as ExactCam, 1.5, VEX);
    expect(o.tx).toBeCloseTo(0, 9); // the projection is centred on 47°N 11°E
    expect(o.tz).toBeCloseTo(0, 9);
    expect(o.th).toBeCloseTo(Math.PI / 2, 9);
    expect(o.ph).toBe(TOP_PH); // 0 = overhead, north up
    expect(o.ty).toBeCloseTo(2000 * (VEX / 1000 / 20), 9);
    // The height is real km: the same string at another exaggeration scales ty.
    expect(camOrbit(parseCam('47,11,800,90,0,2') as ExactCam, 1.5, 2 * VEX).ty).toBeCloseTo(2 * o.ty, 9);
  });

  it('writes an overhead camera back as tilt 0', () => {
    const o = camOrbit(parseCam('47,11,800,90,0') as ExactCam, 1.5, VEX);
    expect(formatCam(o, 1.5, VEX).split(',')[4]).toBe('0');
  });

  it('clamps the distance and the tilt to what the scene allows', () => {
    expect(camOrbit(parseCam('47,11,1,0,40') as ExactCam, 1.5, VEX).r).toBe(R_MIN);
    expect(camOrbit(parseCam('47,11,1e6,0,40') as ExactCam, 1.5, VEX).r).toBe(R_MAX);
    expect(camOrbit(parseCam('47,11,800,0,90') as ExactCam, 1.5, VEX).ph).toBeCloseTo((TILT_MAX_DEG * Math.PI) / 180, 9);
  });

  it('writes the heading in (-180, 180] however far the user turned', () => {
    const o = { ...OVERVIEW, th: OVERVIEW.th + 4 * Math.PI };
    const h = (parseCam(formatCam(o, 1.5, VEX)) as ExactCam).heading;
    expect(h).toBeCloseTo((OVERVIEW.th * 180) / Math.PI, 1);
    expect((parseCam(formatCam({ ...o, th: Math.PI }, 1.5, VEX)) as ExactCam).heading).toBe(180);
    expect((parseCam(formatCam({ ...o, th: -Math.PI }, 1.5, VEX)) as ExactCam).heading).toBe(180);
  });

  it('leaves the height out when it is 0', () => {
    expect(formatCam({ ...OVERVIEW }, 1.5, VEX).split(',')).toHaveLength(5);
    expect(formatCam({ ...OVERVIEW, ty: 4 }, 1.5, VEX).split(',')).toHaveLength(6);
  });
});
