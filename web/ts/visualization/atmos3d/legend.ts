/** Stamp and legend text for the 3D Synoptic view: one line per mark saying
 *  the rule that drew it. Pure strings (no three.js), unit-tested. */

import type { A3DHeader } from './decode';
import { ICING_PROXY, ICING_TINTS, MAX_PUFFS } from './layers/clouds';
import { windLabel, type Scene3DSettings } from './state';
import { isSeasonalDay } from './seasonal-path';

const esc = (s: string): string =>
  s.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]!));

/** "Sat 12 Dec 12Z" in UTC. */
export function fmtUtc(iso: string): string {
  const d = new Date(iso);
  const day = d.toLocaleString('en-GB', { weekday: 'short', timeZone: 'UTC' });
  const mon = d.toLocaleString('en-GB', { month: 'short', timeZone: 'UTC' });
  return `${day} ${d.getUTCDate()} ${mon} ${String(d.getUTCHours()).padStart(2, '0')}Z`;
}

export interface StampInfo {
  header: A3DHeader;
  settings: Scene3DSettings;
  /** The drawn run is not the one the picker names. */
  otherRunNote: string | null;
  airportCount: number;
  /** Why there are no airport dots, or null. */
  airportNote: string | null;
  /** The forecast map's ECMWF run, when it is not the scene's. */
  airportRun: string | null;
  /** The forecast-map hour the dots are from, when it is not the valid time. */
  airportSlot?: string | null;
  puffs: number;
  fps: number | null;
}

/** The box over the scene: only notes that change what the scene means and
 *  that the controls do not already say (another model's run drawn, airports
 *  from another hour, fronts or wide frame missing); '' hides it. Model, run
 *  and valid time are in the pickers and the slider, and in Run details. */
export function stampHtml(i: StampInfo): string {
  const h = i.header;
  const notes: string[] = [];
  if (i.otherRunNote) notes.push(esc(i.otherRunNote));
  if (i.airportSlot) notes.push(`Airports from the nearest forecast hour, ${esc(fmtUtc(i.airportSlot))}.`);
  if (h.fronts?.status !== 'ok') notes.push('Fronts unavailable for this run.');
  if (String(h.provenance?.wide_msl ?? '') === 'ecpds-europe+nordic') {
    notes.push('Wide pressure frame unavailable: isobars stop at the Europe and Nordic grids.');
  }
  return notes.length ? `<span class="a3d-note">${notes.join(' ')}</span>` : '';
}

/** The "Run details" fold-out: counts, airports, frame rate. */
export function runDetailsHtml(i: StampInfo): string {
  const h = i.header;
  const fr = h.fronts;
  const nFronts = Object.values(fr?.levels ?? {}).reduce((a, l) => a + l.length, 0);
  const ap = i.airportNote === 'loading' ? 'Airports loading…'
    : i.airportNote
    ? `Airports: none, ${esc(i.airportNote)}.`
    : `${i.airportCount} airports${i.airportSlot ? ` at ${esc(fmtUtc(i.airportSlot))}, the nearest forecast-map hour` : ''}`
      + (i.airportRun ? ` (forecast map ECMWF run ${esc(fmtUtc(i.airportRun))})` : '');
  const rows = [
    `${h.model === 'icon' ? 'ICON-EU' : 'ECMWF'} run ${esc(fmtUtc(h.init))} · valid ${esc(fmtUtc(h.valid))} (+${h.step} h)`,
    `Vertical ×${i.settings.vex}`,
    `${i.puffs.toLocaleString('en-GB')} cloud cells ≥ ${i.settings.cloudMin} %`,
    `${h.towers.length} convective columns`,
    fr?.status === 'ok' ? `${nFronts} front lines (${esc(fr.gate)} gate)` : 'Fronts unavailable for this run',
    windLabel(i.settings.wind),
    ap,
  ];
  if (h.step === 0) rows.push('No precipitation rate at +0 h.');
  if (i.fps) rows.push(`${i.fps} fps`);
  return `<ul>${rows.map((r) => `<li>${r}</li>`).join('')}</ul>`;
}

const sw = (c: string): string => `<span class="a3d-sw" style="background:${c}"></span>`;

/** One line per mark, stating its rule. `rules` comes from the step header. */
export function legendHtml(h: A3DHeader | null, s: Scene3DSettings): string {
  const minTop = Number(h?.rules?.column_min_top_ft ?? 18000);
  const gate = h?.fronts?.gate ?? 'default';
  const icon = h?.model === 'icon';
  const M = icon ? 'ICON-EU' : 'ECMWF';
  // From the step (runs built before #1086 stop at 59.5°N).
  const eu = h?.frame?.europe;
  const latTop = eu ? eu.lat0 + (eu.n_lat - 1) * eu.dlat : 59.5;
  // The 2.5°E corner is ECMWF's (no Nordic grid west of it); ICON-EU covers
  // it but stops at 70.5°N.
  const extent = latTop <= 60
    ? `35–${latTop}°N, 17.5°W–39.5°E`
    : icon
      ? `35–${latTop}°N, 17.5°W–39.5°E; ICON-EU stops at 70.5°N`
      : `35–${latTop}°N, 17.5°W–39.5°E; north of 60°N only from 2.5°E`;
  // Icing follows the step's rules: ICON has SFIP since #1100 (model-level
  // cloud water, no vertical-motion term); older ICON steps have none.
  const sfipInputs = icon
    ? 'temperature, humidity and cloud liquid water (less where the cloud is mostly ice) from ICON-EU model levels, without vertical motion (as the route scores ICON)'
    : 'temperature, humidity, cloud liquid water (less where the cloud is mostly ice) and vertical motion';
  const icing = h?.rules?.icing === 'sfip-paper'
    ? `<li>${ICING_TINTS.filter((t) => t.code !== ICING_PROXY).map((t) => sw(t.css)).join('')}<b>Icing (light / moderate / severe):</b> SFIP (Belo-Pereira 2015), ${M}, scored in cloud cells (cover ≥ 30 %, tinted where a puff is drawn) from 1000 to 400 hPa: ${sfipInputs}. A likelihood index, not the route's icing card, which grades with Ogimet-NWP by default and stays the authority.</li>`
    : icon && h?.rules?.icing_proxy === false
      ? `<li>${sw('#8cc7f8')}<b>Icing:</b> not available for ICON-EU at this step: it was built without ICON's cloud water, so cloud phase comes from temperature alone (liquid above 0 °C, ice below −20 °C, mixed between), which would mark nearly all mid-level cloud, and no cell is tinted. Switch to ECMWF; the graded icing card on the route stays the authority.</li>`
      : `<li>${sw('#80c7fa')}<b>Icing proxy:</b> cloud cell between 0 and −20 °C holding liquid water (liquid or mixed phase). This run was built before the graded SFIP layer; a proxy only: the graded icing card on the route stays the authority.</li>`;
  const nCloud = (h?.levels?.length ?? 10) + (h?.cloud_levels?.length ?? 0);
  const shade = h?.rules?.shade
    ? ` Grey: darker the more cloud water and ice lies above the puff, between it and the sun, so deep fronts and showers show grey cores and bases while their tops and thin layers stay white${icon ? ' (ICON-EU counts cloud up to about 300 hPa only)' : ''}.`
    : ' Grey by height (darker low, lit high).';
  return `<ul>
<li>${sw('#34505f')}${sw('#5f6b52')}${sw('#7d7356')}<b>Ground:</b> ECMWF 0.25° Europe grid (${extent}) sampled from ${M}, raised by the model's own ground (z at surface pressure); sea slate blue, land sage turning tan then grey with the model's height. The darker frame around it carries pressure only (35–72°N, 45°W–40°E). Land, coastlines and borders: Natural Earth 50 m.</li>
<li>${sw('#2d8a4e')}${sw('#2563eb')}${sw('#c0392b')}${sw('#8e24aa')}<b>Airports:</b> our monitored airports, ECMWF flight category (VFR / MVFR / IFR / LIFR) from the forecast map at this valid time, or at the map's nearest sample hour (within 6 h) when it has none at this time, as the note over the scene then says. Tap a dot for ceiling and visibility.</li>
<li><b>Isobars</b> (light lines): ${M} <code>msl</code> every 4 hPa. <b>H / L:</b> extremum of smoothed <code>msl</code> closed by a 250 km ring (≥ 1 hPa) or a 450 km ring (≥ 2 hPa); on the frame edge it says "centre outside".</li>
<li>${sw('#4d8bff')}${sw('#e0262e')}${sw('#9b4dca')}<b>Fronts:</b> Hewson ${esc(gate)} gate on ${M} at 925 (thick, with symbols), 850 and 700 hPa (thin), each at its level's height, the same lines as the 2D Synoptic overlay. Band (translucent, lighter top edge): joined where the next level's line of the same type lies within 300 km, so the front's slope shows; gaps left open. Symbols only where the matched upper line gives the cold side. Fronts are drawn over cloud; terrain and CBs still hide them.</li>
<li><b>Cloud puff:</b> ${M} cloud fraction <code>cc</code> ≥ ${s.cloudMin} % in a 0.25° cell at one of ${nCloud} pressure levels (1000–200 hPa), at the level's height; a cell whose level lies under the model's ground is drawn just above the ground, one puff per column. Size and opacity by aviation cover: FEW (&lt; 38 %) faint, SCT (38–62 %) small separate puffs, BKN (63–87 %) large puffs merging with gaps, OVC (≥ 88 %) fusing into a near-solid deck. Over ${MAX_PUFFS.toLocaleString('en-GB')} puffs, neighbouring cells of a level merge into fewer, larger puffs (cloud above FL100 first); none are dropped.${shade} "Show cells" draws the raw boxes instead.</li>
<li>${sw('#959ba1')}${sw('#6f767d')}${sw('#474e56')}<b>Convection column (CB):</b> a stylised cumulonimbus, solid grey (dark base, lit top) from cloud base to top with the anvil spread downwind at 300 hPa and its shadow on the ground. Lighter for a weak column (most-unstable CAPE under 300 J/kg and no lightning: cold-air winter showers), darker for moderate (300–999 J/kg, or any ECMWF lightning), darkest for strong (≥ 1000 J/kg), on the briefing's CAPE ladder${icon ? ' (ICON-EU columns carry no CAPE or lightning: one neutral grey)' : ''}. <b>Flickering inside</b>: ECMWF's lightning forecast (flash density) is above zero in the column's area; more frequent flashes for a higher density. The label gives the top. Drawn for cells where convective rain exceeds the briefing's firing rate (0.1 mm/h), grouped; drawn only when the highest top (<code>hcct</code>) reaches FL${Math.round(minTop / 100)}; base <code>cbh</code>, anvil downwind at 300 hPa. Means "deep convection signalled", not a storm cell.</li>
<li><b>Wind:</b> particles moved by ${M} <code>u</code>/<code>v</code> at the chosen pressure level, drawn at its height. The flight level shown is that level's pressure altitude (1013.25 hPa datum), the same every day; its true altitude varies with the weather. Speed scaled for display.</li>
<li>${sw('#4fb3e8')}<b>0 °C level</b> <code>deg0l</code>, ${sw('#9a7cf0')}<b>−10 °C level</b> <code>degm10l</code>, both in metres above the sea, on the model's ground.</li>
${icing}
<li><b>Precip:</b> streaks where the rate over the last step reaches 0.5 mm/h, from the lowest cloud level to the ground; colour by <code>ptype</code>: <span style="color:#4f8fe6">rain</span>, snow (white), <span style="color:#b6d6f2">wet snow / mix</span>, <span style="color:#ff3b8a">freezing</span>, <span style="color:#c58cff">ice pellets</span>.</li>
<li><b>Pressure dip</b> (exaggerated): the ground sinks below 1013 hPa and rises above it, so lows sit in hollows (at ×60, 1 hPa ≈ 230 m of drawn height). Never a height; everything else is drawn on the dipped ground. The ground is shaded by slope (light from the north-west), so hollows and mountains read as relief.</li>
${isSeasonalDay(h?.valid) ? `<li>🎅 <b>Seasonal visitor</b> (24 and 25 December only), not weather: he flies a random path above all the weather drawn and turns back at the edge of the data. The 🎅 button in the layer list hides him.</li>
` : ''}</ul>`;
}
