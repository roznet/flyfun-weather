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
  precip: true,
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

/** Flight level of a pressure surface. A flight level is pressure altitude
 *  (ISA, 1013.25 hPa datum), so each pressure level is always the same FL,
 *  whatever the day's temperature or QNH; only its true altitude moves.
 *  Rounded as aviation charts label them (925 hPa ≈ 2,500 ft, 850 ≈ 4,780 ft,
 *  700 ≈ 9,880 ft, 500 ≈ 18,280 ft, 300 ≈ 30,050 ft, 250 ≈ 33,990 ft). */
export const LEVEL_FL: Readonly<Record<number, number>> = Object.freeze({
  925: 25, 850: 50, 700: 100, 500: 180, 300: 300, 250: 340,
});

/** "Wind FL50 (850 hPa)", or "Wind off" for 0. */
export function windLabel(hpa: number): string {
  if (!hpa) return 'Wind off';
  const fl = LEVEL_FL[hpa];
  return fl == null ? `Wind ${hpa} hPa` : `Wind FL${fl} (${hpa} hPa)`;
}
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
