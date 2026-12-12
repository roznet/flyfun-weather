import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { LightningFx } from '../../ts/visualization/atmos3d/layers/convection';

const flash = (density: number) => ({
  mesh: new THREE.Mesh(new THREE.BufferGeometry(), new THREE.MeshBasicMaterial()),
  x: 0, z: 0, yLo: 1, yHi: 5, size: 4, density, seed: density * 13,
});

describe('lightning inside the CBs', () => {
  it('flickers each column and shows every stroke at least one frame', () => {
    const f = flash(0.3);
    const fx = new LightningFx([f], new THREE.Texture(), new THREE.Group());
    expect(fx.active).toBe(true);
    const body = f.mesh.material as THREE.MeshBasicMaterial;
    let lit = 0; let changes = 0;
    // A slow device: one frame every 250 ms, longer than any stroke.
    for (let t = 1; t < 30_000; t += 250) {
      if (fx.update(t)) changes++;
      if (body.color.b > 1) lit++;
    }
    expect(lit).toBeGreaterThan(3);
    expect(changes).toBeGreaterThan(6);
  });

  it('flashes more often for a higher ECMWF flash density', () => {
    const count = (density: number): number => {
      const f = flash(density);
      const fx = new LightningFx([f], new THREE.Texture(), new THREE.Group());
      let on = 0; let was = false;
      for (let t = 1; t < 120_000; t += 16) {
        fx.update(t);
        const now = (f.mesh.material as THREE.MeshBasicMaterial).color.b > 1;
        if (now && !was) on++;
        was = now;
      }
      return on;
    };
    expect(count(0.5)).toBeGreaterThan(count(0.01));
  });
});
