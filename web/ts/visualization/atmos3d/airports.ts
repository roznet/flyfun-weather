/** Airport dots for the 3D scene: the forecast map's ECMWF flight category (#1072).
 *
 * The forecast map is sampled at a few hours per day (06/09/12/15/18Z, fewer
 * on the far days; `/api/maps/forecast/days`), while the 3D steps are
 * 3-hourly round the clock. The scene draws the dots from the nearest hour the
 * map offers (within MAX_SLOT_GAP_H) and labels that hour, so a borrowed hour
 * is always visible; it checks the answer's `forecast_time` against that hour. */

import type { DayAvailability, ForecastMapResponse, ModelForecast } from '../../adapters/maps-adapter';

export interface AirportDot {
  icao: string;
  lat: number;
  lon: number;
  category: string;
  ceilingFt: number | null;
  visibilityM: number | null;
}

export const AIRPORT_MODEL = 'ecmwf';

/** Most hours between a valid time and the map hour drawn for it. */
export const MAX_SLOT_GAP_H = 6;

export type MapSlot =
  | { day: number; hour: number; slotMs: number; reason: null }
  | { reason: string };

/** The forecast-map (day, hour) nearest to a valid time among the hours the
 *  map offers with ECMWF, or why there is none within MAX_SLOT_GAP_H. On a tie
 *  the earlier hour wins. */
export function nearestMapSlot(
  validMs: number, nowMs: number, days: DayAvailability[] | null,
): MapSlot {
  const n = new Date(nowMs);
  const today = Date.UTC(n.getUTCFullYear(), n.getUTCMonth(), n.getUTCDate());
  let best: { day: number; hour: number; slotMs: number; gap: number } | null = null;
  for (const d of days ?? []) {
    if (!d.available || d.day < 0 || !d.models.includes(AIRPORT_MODEL)) continue;
    for (const hour of d.hours) {
      const slotMs = today + d.day * 86_400_000 + hour * 3_600_000;
      const gap = Math.abs(slotMs - validMs);
      if (!best || gap < best.gap || (gap === best.gap && slotMs < best.slotMs)) {
        best = { day: d.day, hour, slotMs, gap };
      }
    }
  }
  if (!best) return { reason: 'the forecast map has no ECMWF data' };
  if (best.gap > MAX_SLOT_GAP_H * 3_600_000) {
    return { reason: `the forecast map has no ECMWF hour within ${MAX_SLOT_GAP_H} h` };
  }
  return { day: best.day, hour: best.hour, slotMs: best.slotMs, reason: null };
}

function hasData(m: ModelForecast): boolean {
  return m.ceiling_ft != null || m.visibility_m != null || m.cloud_cover_pct != null
    || m.temperature_c != null || m.wind_speed_kt != null;
}

/** ECMWF dots from a forecast-map answer. Rows whose ECMWF values are all
 *  null are left out (the server drops them since fdd93536; kept as a guard). */
export function airportDots(resp: ForecastMapResponse): AirportDot[] {
  const out: AirportDot[] = [];
  for (const a of resp.airports) {
    const m = a.models?.[AIRPORT_MODEL];
    if (!m || !m.flight_category || !hasData(m)) continue;
    out.push({
      icao: a.icao, lat: a.lat, lon: a.lon, category: m.flight_category,
      ceilingFt: m.ceiling_ft, visibilityM: m.visibility_m,
    });
  }
  return out;
}

/** The answer is for exactly this map hour (the endpoint snaps hours). */
export function responseMatches(resp: ForecastMapResponse, slotMs: number): boolean {
  return new Date(resp.forecast_time).getTime() === slotMs;
}

/** "EGLL · MVFR · ceiling 1,100 ft · vis 6 km (ECMWF)", with the map hour
 *  appended when it is not the scene's valid time: "(ECMWF 18Z)". */
export function airportTip(a: AirportDot, borrowedHour: number | null = null): string {
  const ceil = a.ceilingFt == null ? 'none' : `${Math.round(a.ceilingFt).toLocaleString('en-GB')} ft`;
  const vis = a.visibilityM == null ? 'n/a'
    : a.visibilityM < 5000 ? `${(a.visibilityM / 1000).toFixed(1)} km` : `${Math.round(a.visibilityM / 1000)} km`;
  return `${a.icao} · ${a.category} · ceiling ${ceil} · vis ${vis} (ECMWF${borrowedHour == null ? '' : ' ' + String(borrowedHour).padStart(2, '0') + 'Z'})`;
}
