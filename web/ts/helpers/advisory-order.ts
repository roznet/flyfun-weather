/** Advisory ordering + display banding for the briefing dashboard.
 *
 * As the advisory list grows, a long run of all-green cards drowns out what
 * actually varies. We group cards into bands by actionability so the consistent
 * greens collapse into compact pills and the eye lands on the rest:
 *
 *   red → amber → green-mixed → green-clear → unavailable
 *
 * where green-mixed = overall GREEN but worth a glance, and green-clear = the
 * rest of the greens (boring; rendered as a pill in "All clear").
 *
 * Which greens are worth a glance is the server's call (#1179): the result's
 * `stands_out` — a model is not green, or the card has something to say (the
 * windy turbulence line, showers firing, en-route snow, possible frost). iOS
 * and Android read the same field. Older briefings have no field: the web then
 * keeps its own older rule, "at least one model is not green".
 *
 * These helpers are pure (no DOM) so the ordering logic is unit-tested; the
 * rendering lives in advisories-ui.
 */
import type { RouteAdvisoryResult } from '../types/advisories';

export type AdvisoryBand =
  | 'red' | 'amber' | 'green-mixed' | 'green-clear' | 'unavailable';

const BAND_ORDER: AdvisoryBand[] =
  ['red', 'amber', 'green-mixed', 'green-clear', 'unavailable'];

/** Within-band display priority (operational importance), applied after the
 *  band sort so every band reads in the same predictable order: feasibility →
 *  airport → cloud → convective/fronts → icing → turbulence/shear → performance
 *  → meta/confidence. Advisories not listed here sort last, keeping their
 *  backend (registry) order. When a new advisory ships, add it here — otherwise
 *  it lands at the bottom of its band. */
export const ADVISORY_PRIORITY: string[] = [
  'ifr_feasibility',
  'vfr_feasibility',
  'approach_feasibility',  // Can you get in, on a runway you can land on?
  'departure_feasibility', // Is IFR available from the departure field?
  'flight_category',     // Airport Weather
  'airport_wind',
  'cloud_top',
  'vmc_cruise',
  'enroute_precip',      // En-route Precipitation (visibility)
  'convective',
  'convective_character',  // VFR avoidability — sits beside Convective Activity
  'fronts',
  'aircraft_icing',
  'fiki_icing',
  'icing_escape',
  'freezing_precip',
  'turbulence',
  'mountain_wind',
  'llws',                // Low-Level Wind Shear
  'density_altitude',
  'headwind',            // Winds Aloft / trip impact
  'sun',
  'frost',               // Frost at Departure (informational, #949)
  'model_agreement',     // Forecast Confidence
  'dd_nwp_agreement',
];

const PRIORITY_INDEX: Map<string, number> =
  new Map(ADVISORY_PRIORITY.map((id, i) => [id, i]));

/** Position in ADVISORY_PRIORITY; unlisted advisories sort last (same value, so
 *  Array.sort stability preserves their registry order among themselves). */
function priorityIndex(adv: RouteAdvisoryResult): number {
  return PRIORITY_INDEX.get(adv.advisory_id) ?? ADVISORY_PRIORITY.length;
}

/** True when at least one model of a card is not green. */
export function hasDissent(adv: RouteAdvisoryResult): boolean {
  return adv.per_model.some(m => m.status !== 'green');
}

/** Classify an advisory into its display band. A green aggregate splits by
 *  the server's `stands_out` (#1179): 'green-mixed' (shown in full) vs
 *  'green-clear' (a pill in "All clear"). Without the field (older briefings),
 *  a green card stands out when ≥1 model is not green. */
export function advisoryBand(adv: RouteAdvisoryResult): AdvisoryBand {
  switch (adv.aggregate_status) {
    case 'red': return 'red';
    case 'amber': return 'amber';
    case 'unavailable': return 'unavailable';
    default:
      return (adv.stands_out ?? hasDissent(adv)) ? 'green-mixed' : 'green-clear';
  }
}

/** True for bands rendered as compact pills (no per-model detail) rather than
 *  full cards: unanimous green and unavailable. */
export function isCompactBand(band: AdvisoryBand): boolean {
  return band === 'green-clear' || band === 'unavailable';
}

/** How many cards sit in "All clear": what any "N clear" count says. Greens
 *  shown in full are left out (#1179). */
export function countAllClear(advisories: RouteAdvisoryResult[]): number {
  return advisories.filter(adv => advisoryBand(adv) === 'green-clear').length;
}

/** Comparator for Array.sort: band order first, then within-band display
 *  priority (ADVISORY_PRIORITY). Equal priority returns 0 so sort stability
 *  preserves the backend (registry) order. */
export function compareAdvisories(
  a: RouteAdvisoryResult, b: RouteAdvisoryResult,
): number {
  const ba = advisoryBand(a);
  const bb = advisoryBand(b);
  if (ba !== bb) return BAND_ORDER.indexOf(ba) - BAND_ORDER.indexOf(bb);
  return priorityIndex(a) - priorityIndex(b);
}
