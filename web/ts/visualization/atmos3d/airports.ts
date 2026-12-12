/** Airport dots for the 3D scene: the forecast map's ECMWF flight category (#1072).
 *
 * The forecast map is sampled at a few hours per day (06/09/12/15/18Z, fewer
 * on the far days; `/api/maps/forecast/days`), and the endpoint snaps any
 * other hour to the nearest one it has. The scene must not borrow a
 * neighbouring hour, so it asks only when the scene's valid hour is one the
 * day offers, and checks the answer's `forecast_time` too. */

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

/** Forecast-map (day, hour) for a valid time: day counts UTC dates from today. */
export function forecastMapSlot(validMs: number, nowMs: number): { day: number; hour: number } {
  const v = new Date(validMs);
  const n = new Date(nowMs);
  const dv = Date.UTC(v.getUTCFullYear(), v.getUTCMonth(), v.getUTCDate());
  const dn = Date.UTC(n.getUTCFullYear(), n.getUTCMonth(), n.getUTCDate());
  return { day: Math.round((dv - dn) / 86_400_000), hour: v.getUTCHours() };
}

/** Why the map has no sample for this valid time, or null when it has one. */
export function slotUnavailableReason(
  validMs: number, nowMs: number, days: DayAvailability[] | null,
): string | null {
  const v = new Date(validMs);
  if (v.getUTCMinutes() !== 0) return 'the forecast map has no sample at this time';
  const { day, hour } = forecastMapSlot(validMs, nowMs);
  if (day < 0) return 'the forecast map starts today';
  const d = days?.find((x) => x.day === day);
  if (!d || !d.available) return 'the forecast map has no data for this day';
  if (!d.hours.includes(hour)) {
    return `the forecast map samples ${d.hours.map((h) => String(h).padStart(2, '0') + 'Z').join(', ')} only`;
  }
  if (!d.models.includes(AIRPORT_MODEL)) return 'no ECMWF on the forecast map for this day';
  return null;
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

/** The answer is for exactly this valid time (the endpoint snaps hours). */
export function responseMatches(resp: ForecastMapResponse, validMs: number): boolean {
  return new Date(resp.forecast_time).getTime() === validMs;
}

/** "EGLL · MVFR · ceiling 1,100 ft · vis 6 km (ECMWF)" */
export function airportTip(a: AirportDot): string {
  const ceil = a.ceilingFt == null ? 'none' : `${Math.round(a.ceilingFt).toLocaleString('en-GB')} ft`;
  const vis = a.visibilityM == null ? 'n/a'
    : a.visibilityM < 5000 ? `${(a.visibilityM / 1000).toFixed(1)} km` : `${Math.round(a.visibilityM / 1000)} km`;
  return `${a.icao} · ${a.category} · ceiling ${ceil} · vis ${vis} (ECMWF)`;
}
