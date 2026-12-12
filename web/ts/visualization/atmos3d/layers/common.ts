/** Shared three.js helpers for the 3D Synoptic layers (ported from the P0 viewer). */

import * as THREE from 'three';
import type { LayerState } from '../state';
import { px, pz, type Grid, type StepData } from '../step-data';

/** Everything a layer builder needs for one step. */
export interface BuildCtx {
  S: StepData;
  layers: LayerState;
  cloudMin: number;
  /** Scene units per metre of height. */
  vs: number;
  /** The "paper" height at a point: pressure dip only (no terrain). */
  sheet(lat: number, lon: number): number;
  /** Paper + model ground (when terrain is on). */
  ground(lat: number, lon: number): number;
  /** A height in metres MSL, on the dipped paper. */
  Y(lat: number, lon: number, m: number): number;
  tex: Textures;
}

export interface Textures {
  soft: THREE.Texture;
  disc: THREE.Texture;
}

export const BG = 0x10191e;
export const KIND_COLOUR: Record<string, number> = { cold: 0x4d8bff, warm: 0xe0262e };
/** Pale outline behind every front line, so it reads on sea, land and cloud. */
export const FRONT_HALO = 0xf4f6f7;
export const OTHER_FRONT = 0x9b4dca;
export const FRONT_FALLBACK_M: Record<number, number> = { 925: 760, 850: 1460, 700: 3000 };

/** Deterministic jitter in [0, 1). */
export const hash = (a: number, b: number): number => {
  const s = Math.sin(a * 127.1 + b * 311.7) * 43758.5453;
  return s - Math.floor(s);
};

export function makeTextures(): Textures {
  const soft = (() => {
    const c = document.createElement('canvas');
    c.width = c.height = 64;
    const g = c.getContext('2d')!;
    const r = g.createRadialGradient(32, 32, 2, 32, 32, 32);
    r.addColorStop(0, 'rgba(255,255,255,1)');
    r.addColorStop(0.45, 'rgba(255,255,255,.55)');
    r.addColorStop(1, 'rgba(255,255,255,0)');
    g.fillStyle = r;
    g.fillRect(0, 0, 64, 64);
    return new THREE.CanvasTexture(c);
  })();
  // A disc with a dark ring reads on both paper and cloud.
  const disc = (() => {
    const c = document.createElement('canvas');
    c.width = c.height = 64;
    const g = c.getContext('2d')!;
    g.beginPath();
    g.arc(32, 32, 27, 0, Math.PI * 2);
    g.fillStyle = '#ffffff';
    g.fill();
    g.lineWidth = 6;
    g.strokeStyle = '#14191d';
    g.stroke();
    return new THREE.CanvasTexture(c);
  })();
  return { soft, disc };
}

/** A text sprite that always faces the camera and draws on top. */
export function label(txt: string, colour: string, size = 20, width = 256): THREE.Sprite {
  const c = document.createElement('canvas');
  c.width = width;
  c.height = 64;
  const g = c.getContext('2d')!;
  g.font = `600 ${size * 1.6}px Inter, system-ui, sans-serif`;
  g.fillStyle = 'rgba(16,25,30,.55)';
  const tw = Math.min(width, g.measureText(txt).width + 16);
  g.fillRect((width - tw) / 2, 8, tw, 48);
  g.fillStyle = colour;
  g.textAlign = 'center';
  g.textBaseline = 'middle';
  g.fillText(txt, width / 2, 32);
  const s = new THREE.Sprite(new THREE.SpriteMaterial({
    map: new THREE.CanvasTexture(c), depthWrite: false, depthTest: false, transparent: true,
  }));
  s.scale.set((width / 64) * size * 0.34, size * 0.34, 1);
  s.renderOrder = 10;
  return s;
}

export function positions(a: number[] | Float32Array): THREE.BufferGeometry {
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(a, 3));
  return g;
}

export const lineMat = (colour: number, opacity = 1): THREE.LineBasicMaterial =>
  new THREE.LineBasicMaterial({ color: colour, transparent: opacity < 1, opacity });

/** Flat strips of real width for polylines ([lon, lat] runs): WebGL lines are
 *  always 1 px, so borders and coasts need geometry to show. */
export function strips(
  lines: number[][], width: number, lift: number, ground: (lat: number, lon: number) => number,
): THREE.BufferGeometry {
  const pos: number[] = [];
  for (const ln of lines) {
    for (let k = 0; k + 3 < ln.length; k += 2) {
      const alo = ln[k]; const ala = ln[k + 1]; const blo = ln[k + 2]; const bla = ln[k + 3];
      const ax = px(alo); const az = pz(ala); const bx = px(blo); const bz = pz(bla);
      const ay = ground(ala, alo) + lift; const by = ground(bla, blo) + lift;
      const l = Math.hypot(bx - ax, bz - az) || 1;
      const nx = (-(bz - az) / l) * width / 2;
      const nz = ((bx - ax) / l) * width / 2;
      pos.push(
        ax + nx, ay, az + nz, ax - nx, ay, az - nz, bx + nx, by, bz + nz,
        ax - nx, ay, az - nz, bx - nx, by, bz - nz, bx + nx, by, bz + nz,
      );
    }
  }
  return positions(pos);
}

/** A mesh over a lattice; quads with a NaN corner are dropped. */
export function latticeMesh(
  g: Grid,
  heightFn: (i: number, j: number, lat: number, lon: number) => number,
  colourFn: ((i: number, j: number) => [number, number, number]) | null,
  stride = 1,
): THREE.BufferGeometry {
  const ni = Math.floor((g.nlat - 1) / stride) + 1;
  const nj = Math.floor((g.nlon - 1) / stride) + 1;
  const pos = new Float32Array(ni * nj * 3);
  const col = colourFn ? new Float32Array(ni * nj * 3) : null;
  const ok = new Uint8Array(ni * nj);
  const idx: number[] = [];
  for (let a = 0; a < ni; a++) {
    for (let b = 0; b < nj; b++) {
      const i = a * stride; const j = b * stride;
      const lat = g.lat0 + i * g.dlat; const lon = g.lon0 + j * g.dlon;
      const h = heightFn(i, j, lat, lon);
      const k = a * nj + b;
      ok[k] = Number.isNaN(h) ? 0 : 1;
      pos[k * 3] = px(lon); pos[k * 3 + 1] = Number.isNaN(h) ? 0 : h; pos[k * 3 + 2] = pz(lat);
      if (col && colourFn) col.set(colourFn(i, j), k * 3);
    }
  }
  for (let a = 0; a < ni - 1; a++) {
    for (let b = 0; b < nj - 1; b++) {
      const k = a * nj + b;
      if (ok[k] && ok[k + 1] && ok[k + nj] && ok[k + nj + 1]) idx.push(k, k + nj, k + 1, k + 1, k + nj, k + nj + 1);
    }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  if (col) geo.setAttribute('color', new THREE.BufferAttribute(col, 3));
  geo.setIndex(idx);
  return geo;
}

/** Dispose every geometry, material and (non-shared) texture under `root`. */
export function disposeTree(root: THREE.Object3D, keep: Set<THREE.Texture>): void {
  root.traverse((o) => {
    const m = o as THREE.Mesh;
    m.geometry?.dispose();
    const mats = Array.isArray(m.material) ? m.material : m.material ? [m.material] : [];
    for (const mat of mats) {
      const map = (mat as THREE.MeshBasicMaterial).map;
      if (map && !keep.has(map)) map.dispose();
      mat.dispose();
    }
  });
}
