/**
 * Standalone 3D Synoptic view over a static fixture, for talks and demos.
 *
 *   atmos3d-embed.html?fixture=<url>[&hour=<h>][&layers=<overrides>][&route=0][&hud=0][&basemap=<url>]
 *
 * `fixture` is a directory written by `python -m weatherbrief.atmos3d
 * export-fixture` (default `fixture`, relative to the page). Every path is
 * relative, so the page, `dist/atmos3d-embed.js` and `geo/atmos3d-basemap.json`
 * can be copied as they are into a talk and served from its own origin: no
 * request leaves it, no sign-in.
 *
 * `hud=0` hides the layer bar (a clean slide; layers come from `layers`).
 * Hour buttons step through the fixture's hours. A parent frame may post
 * `{type: 'wb-embed:hour', hour}`; the page answers
 * `{type: 'wb-embed:ready', hours, hour, route}` once the first step is drawn
 * and `{type: 'wb-embed:error', message}` on a failure.
 */

import { fixtureRouteUrl } from './visualization/atmos3d/loader';
import type { Route3D } from './visualization/atmos3d/route';
import { defaultSettings, parseLayerOverrides } from './visualization/atmos3d/state';
import { createAtmos3DView } from './visualization/atmos3d/view';

interface FixtureMeta {
  format: number;
  title: string | null;
  model: string;
  init: string;
  hours: number[];
  valid: Record<string, string>;
  route: boolean;
}

const params = new URLSearchParams(location.search);
const base = (params.get('fixture') || 'fixture').replace(/\/+$/, '');

function post(msg: Record<string, unknown>): void {
  if (window.parent !== window) window.parent.postMessage(msg, '*');
}

const fmtValid = (iso: string): string => {
  const d = new Date(iso);
  const day = d.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' });
  return `${day} ${String(d.getUTCHours()).padStart(2, '0')}Z`;
};

async function main(): Promise<void> {
  const status = document.getElementById('a3d-embed-status')!;
  const box = document.getElementById('a3d-embed')!;
  const bar = document.getElementById('a3d-embed-hours')!;
  const r = await fetch(`${base}/fixture.json`);
  if (!r.ok) throw new Error(`fixture ${r.status}`);
  const meta = (await r.json()) as FixtureMeta;
  if (!meta.hours?.length) throw new Error('fixture has no hours');

  if (params.get('hud') === '0') document.body.classList.add('no-hud');
  const settings = defaultSettings();
  const layers = params.get('layers');
  if (layers) settings.layers = parseLayerOverrides(layers);
  const view = createAtmos3DView(box, {
    apiBase: '',
    fixtureBase: base,
    basemapUrl: params.get('basemap') || 'geo/atmos3d-basemap.json',
    settings,
    onSettingsChange: () => { /* nothing to persist */ },
  });
  view.setActive(true); // the render loop: maps-main starts it the same way

  let route: Route3D | null = null;
  if (meta.route && params.get('route') !== '0') {
    const rr = await fetch(fixtureRouteUrl(base));
    if (rr.ok) route = (await rr.json()) as Route3D;
  }

  const want = Number(params.get('hour'));
  let hour = meta.hours.includes(want) ? want : meta.hours[0];
  const buttons = new Map<number, HTMLButtonElement>();
  const select = async (h: number): Promise<void> => {
    hour = h;
    for (const [k, b] of buttons) b.setAttribute('aria-pressed', String(k === h));
    await view.show({ model: meta.model, init: meta.init, hour: h });
  };
  for (const h of meta.hours) {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = fmtValid(meta.valid[String(h)] ?? meta.init);
    b.title = `+${h} h`;
    b.onclick = () => { void select(h); };
    bar.appendChild(b);
    buttons.set(h, b);
  }
  if (meta.title) document.title = meta.title;

  await select(hour);
  if (route) view.setRoute(route, { dipOff: true });
  status.remove();
  post({ type: 'wb-embed:ready', hours: meta.hours, hour, route: !!route });

  window.addEventListener('message', (e) => {
    if (e.source !== window.parent || window.parent === window) return;
    const msg = e.data as { type?: string; hour?: number } | null;
    if (msg?.type === 'wb-embed:hour' && typeof msg.hour === 'number' && meta.hours.includes(msg.hour)) {
      void select(msg.hour);
    }
  });
}

main().catch((err: unknown) => {
  const message = err instanceof Error ? err.message : String(err);
  const status = document.getElementById('a3d-embed-status');
  if (status) status.textContent = `The 3D fixture did not load (${message}).`;
  post({ type: 'wb-embed:error', message });
});
