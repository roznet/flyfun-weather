/** 3D Synoptic view settings that live in the URL (`syn.*`, #1072).
 *
 * Pure and three.js-free: `synoptic-url.ts` and `maps-main.ts` import it to
 * compose the page's URL schema without pulling the lazy 3D chunk.
 *
 * Layers are stored as overrides of the defaults ("precip,-fronts"), so an
 * untouched scene keeps a bare URL and a new layer added later starts at its
 * own default in old links. */

export const LAYERS = [
  'terrain', 'isobars', 'centres', 'fronts', 'clouds', 'cells', 'convection',
  'freezing', 'm10', 'icing', 'precip', 'airports', 'dip',
] as const;
export type LayerKey = typeof LAYERS[number];
export type LayerState = Record<LayerKey, boolean>;

/** Defaults agreed in the plan (designs/plans/synoptic-3d.md § P2). Fronts are
 *  on, as in the 2D Synoptic tab, with an "experimental" tag (#1070 open
 *  question: flip here if the front review wants them off). */
export const DEFAULT_LAYERS: Readonly<LayerState> = Object.freeze({
  terrain: true,
  isobars: true,
  centres: true,
  fronts: true,
  clouds: true,
  cells: false,
  convection: true,
  freezing: false,
  m10: false,
  icing: false,
  precip: false,
  airports: true,
  dip: true,
});

export const LAYER_LABELS: Readonly<Record<LayerKey, string>> = {
  terrain: 'Terrain',
  isobars: 'Isobars',
  centres: 'H / L',
  fronts: 'Fronts (exp.)',
  clouds: 'Cloud',
  cells: 'Show cells',
  convection: 'Convection',
  freezing: '0 °C level',
  m10: '−10 °C level',
  icing: 'Icing proxy',
  precip: 'Precip',
  airports: 'Airports',
  dip: 'Pressure dip',
};

/** Wind ribbon level, 0 = off. The levels the step file carries. */
export const WIND_CHOICES: readonly number[] = [0, 925, 850, 700, 500, 300, 250];
export const DEFAULT_WIND = 850;
/** Cloud puff threshold, % (the server sends cover from 30 % up). */
export const CLOUD_CHOICES: readonly number[] = [30, 50, 70, 90];
export const DEFAULT_CLOUD_MIN = 50;
/** Vertical exaggeration. */
export const VEX_CHOICES: readonly number[] = [30, 60, 120];
export const DEFAULT_VEX = 60;

export interface Scene3DSettings {
  layers: LayerState;
  wind: number;
  cloudMin: number;
  vex: number;
}

export function defaultSettings(): Scene3DSettings {
  return { layers: { ...DEFAULT_LAYERS }, wind: DEFAULT_WIND, cloudMin: DEFAULT_CLOUD_MIN, vex: DEFAULT_VEX };
}

/** "precip,-fronts" → full layer state. Unknown names are ignored. */
export function parseLayerOverrides(raw: string): LayerState {
  const out: LayerState = { ...DEFAULT_LAYERS };
  for (const tok of raw.split(',')) {
    const t = tok.trim();
    if (!t) continue;
    const on = !t.startsWith('-');
    const key = t.replace(/^[-+]/, '') as LayerKey;
    if ((LAYERS as readonly string[]).includes(key)) out[key] = on;
  }
  return out;
}

/** Full layer state → overrides of the defaults, in LAYERS order ('' when none). */
export function formatLayerOverrides(state: LayerState): string {
  return LAYERS.filter((k) => state[k] !== DEFAULT_LAYERS[k])
    .map((k) => (state[k] ? k : `-${k}`))
    .join(',');
}
