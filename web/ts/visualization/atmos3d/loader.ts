/** Manifest, step choice and step cache for the 3D Synoptic view (#1072).
 *
 * The scene follows the Synoptic tab's own picker (model, init, hour): its
 * valid time is init + hour. The 3D snapshot exists for ECMWF and ICON-EU
 * (`atmos3dModel`; any other picker model draws ECMWF); runs are kept 48 h,
 * and older ones as the server's disk budget allows (#1113), so the choice
 * is, in order:
 *   1. the same run as the picker, at the picker's hour;
 *   2. otherwise the newest 3D run that has a step at the picker's valid time
 *      (the stamp then names the run actually drawn);
 *   3. otherwise nothing, with a reason. Never a neighbouring hour. */

import { decodeA3D, type A3DStep } from './decode';

export interface Atmos3DStepEntry {
  hour: number;
  valid: string;
  file: string;
  bytes?: number;
}

export interface Atmos3DRun {
  format: number;
  model: string;
  init: string;
  built_at?: string;
  levels: number[];
  fronts?: { status: string; hewson: string | null; gate: string };
  steps: Atmos3DStepEntry[];
}

export interface Atmos3DManifest {
  model: string;
  runs: Atmos3DRun[];
}

/** The 3D model drawn for the Synoptic picker's model: ICON for `icon`, else ECMWF. */
export function atmos3dModel(pickerModel: string): string {
  return pickerModel === 'icon' ? 'icon' : 'ecmwf';
}

/** Where the 3D data comes from: the API (default, a string `apiBase`) or a
 *  static fixture directory written by `python -m weatherbrief.atmos3d
 *  export-fixture` (talks, #talks-3d): `<base>/<model>/manifest.json`,
 *  `<base>/<model>/fHHH.a3d`, `<base>/route-3d.json`, `<base>/airports/HHH.json`. */
export interface Atmos3DSource {
  manifestUrl(model: string): string;
  stepUrl(run: Atmos3DRun, hour: number): string;
  credentials: RequestCredentials;
  /** Set for a fixture: its base URL (no trailing slash). */
  fixtureBase?: string;
}

export function apiSource(apiBase: string): Atmos3DSource {
  return {
    manifestUrl: (model) => `${apiBase}/atmos3d/manifest?model=${encodeURIComponent(model)}`,
    stepUrl: (run, hour) => `${apiBase}/atmos3d/step?${new URLSearchParams({ model: run.model, init: run.init, hour: String(hour) })}`,
    credentials: 'include',
  };
}

const pad3 = (h: number): string => String(h).padStart(3, '0');
const trimBase = (base: string): string => base.replace(/\/+$/, '');

export function fixtureSource(base: string): Atmos3DSource {
  const b = trimBase(base);
  return {
    manifestUrl: (model) => `${b}/${encodeURIComponent(model)}/manifest.json`,
    stepUrl: (run, hour) => `${b}/${encodeURIComponent(run.model)}/f${pad3(hour)}.a3d`,
    credentials: 'same-origin',
    fixtureBase: b,
  };
}

/** A fixture's airport dots at one step: the forecast map's answer, saved. */
export const fixtureAirportsUrl = (base: string, hour: number): string => `${trimBase(base)}/airports/${pad3(hour)}.json`;
export const fixtureRouteUrl = (base: string): string => `${trimBase(base)}/route-3d.json`;

const asSource = (src: string | Atmos3DSource): Atmos3DSource => (typeof src === 'string' ? apiSource(src) : src);

export async function fetchAtmos3DManifest(src: string | Atmos3DSource, model = 'ecmwf'): Promise<Atmos3DManifest> {
  const s = asSource(src);
  const resp = await fetch(s.manifestUrl(model), { credentials: s.credentials });
  if (!resp.ok) throw new Error(`3D manifest: ${resp.status}`);
  return resp.json();
}

export type StepChoice =
  | { kind: 'step'; run: Atmos3DRun; step: Atmos3DStepEntry; sameRun: boolean }
  | { kind: 'none'; reason: string };

const ms = (iso: string): number => new Date(iso).getTime();

/** Which 3D run and step to draw for the picker's (model, init, hour). */
export function chooseStep(
  manifest: Atmos3DManifest | null,
  pickerModel: string,
  pickerInit: string | null,
  pickerHour: number,
): StepChoice {
  const runs = [...(manifest?.runs ?? [])].sort((a, b) => ms(b.init) - ms(a.init));
  if (!runs.length) return { kind: 'none', reason: 'No 3D snapshot on the server yet.' };
  if (pickerInit == null) {
    const run = runs[0];
    const step = run.steps.find((s) => s.hour === pickerHour);
    return step ? { kind: 'step', run, step, sameRun: false }
      : { kind: 'none', reason: `The 3D run has no step at +${pickerHour} h.` };
  }
  const initMs = ms(pickerInit);
  if (pickerModel === manifest?.model) {
    const same = runs.find((r) => ms(r.init) === initMs);
    const step = same?.steps.find((s) => s.hour === pickerHour);
    if (same && step) return { kind: 'step', run: same, step, sameRun: true };
  }
  const valid = initMs + pickerHour * 3_600_000;
  for (const run of runs) {
    const step = run.steps.find((s) => ms(s.valid) === valid);
    if (step) return { kind: 'step', run, step, sameRun: false };
  }
  return {
    kind: 'none',
    reason: 'No 3D snapshot covers this valid time (ECMWF and ICON-EU, kept runs, every 3 h to +117 h).',
  };
}

/** A step this close to a flight's departure covers it (server `COVER_WINDOW_S`). */
export const COVER_WINDOW_MS = 1.5 * 3_600_000;

/** The run and step a flight's route view opens on (#1142): the newest run
 *  with a step after +0 h within `COVER_WINDOW_MS` of departure, on its step
 *  nearest departure (a tie goes to the earlier step). For a past flight that
 *  is the last kept run before it left. Null when no kept run covers it. One
 *  rule with the server (`atmos3d.departure_step`, which greys the button out)
 *  and the phones; the shared fixture's `departure` cases hold them to it. */
export function departureStep(
  manifest: Atmos3DManifest | null,
  departureMs: number,
): { run: Atmos3DRun; step: Atmos3DStepEntry } | null {
  const runs = [...(manifest?.runs ?? [])].sort((a, b) => ms(b.init) - ms(a.init));
  for (const run of runs) {
    let best: Atmos3DStepEntry | null = null;
    let bestGap = Infinity;
    let bestValid = Infinity;
    for (const step of run.steps) {
      if (step.hour <= 0) continue;
      const v = ms(step.valid);
      const gap = Math.abs(v - departureMs);
      if (gap > COVER_WINDOW_MS) continue;
      if (gap < bestGap || (gap === bestGap && v < bestValid)) {
        best = step; bestGap = gap; bestValid = v;
      }
    }
    if (best) return { run, step: best };
  }
  return null;
}

/** Small LRU of decoded steps (each ~1.3 MB of floats once decoded). */
export class StepCache {
  private readonly map = new Map<string, Promise<A3DStep>>();
  constructor(private readonly capacity = 4) {}

  static key(run: Atmos3DRun, hour: number): string {
    return `${run.model}|${run.init}|${hour}`;
  }

  has(run: Atmos3DRun, hour: number): boolean {
    return this.map.has(StepCache.key(run, hour));
  }

  get(run: Atmos3DRun, hour: number, fetcher: () => Promise<A3DStep>): Promise<A3DStep> {
    const k = StepCache.key(run, hour);
    let p = this.map.get(k);
    if (p) {
      this.map.delete(k);
      this.map.set(k, p);
      return p;
    }
    p = fetcher();
    // A failed fetch must not stay cached.
    p.catch(() => { if (this.map.get(k) === p) this.map.delete(k); });
    this.map.set(k, p);
    while (this.map.size > this.capacity) {
      const oldest = this.map.keys().next().value as string;
      this.map.delete(oldest);
    }
    return p;
  }
}

export async function fetchStep(src: string | Atmos3DSource, run: Atmos3DRun, hour: number): Promise<A3DStep> {
  const s = asSource(src);
  const resp = await fetch(s.stepUrl(run, hour), { credentials: s.credentials });
  if (!resp.ok) throw new Error(`3D step +${hour} h: ${resp.status}`);
  return decodeA3D(await resp.arrayBuffer());
}
