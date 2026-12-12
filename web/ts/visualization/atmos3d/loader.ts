/** Manifest, step choice and step cache for the 3D Synoptic view (#1072).
 *
 * The scene follows the Synoptic tab's own picker (model, init, hour): its
 * valid time is init + hour. The 3D snapshot exists for ECMWF and ICON-EU
 * (`atmos3dModel`; any other picker model draws ECMWF) and is kept 48 h, so
 * the choice is, in order:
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

export async function fetchAtmos3DManifest(apiBase: string, model = 'ecmwf'): Promise<Atmos3DManifest> {
  const resp = await fetch(`${apiBase}/atmos3d/manifest?model=${encodeURIComponent(model)}`, { credentials: 'include' });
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
    reason: 'No 3D snapshot covers this valid time (ECMWF and ICON-EU, runs of the last 48 h, every 3 h to +117 h).',
  };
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

export async function fetchStep(apiBase: string, run: Atmos3DRun, hour: number): Promise<A3DStep> {
  const qs = new URLSearchParams({ model: run.model, init: run.init, hour: String(hour) });
  const resp = await fetch(`${apiBase}/atmos3d/step?${qs}`, { credentials: 'include' });
  if (!resp.ok) throw new Error(`3D step +${hour} h: ${resp.status}`);
  return decodeA3D(await resp.arrayBuffer());
}
