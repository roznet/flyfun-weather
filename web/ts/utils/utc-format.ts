/** UTC date/time labels shared by the map tabs' time controls (#1118).
 *
 * Every time on the Maps page is UTC: one copy of the formatting keeps the
 * Forecast, Synoptic and Historical tabs reading the same way. */

export const UTC_DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'] as const;
export const UTC_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'] as const;

export function pad2(n: number): string { return String(n).padStart(2, '0'); }

/** `YYYY-MM-DD` of the instant's UTC date. */
export function utcIsoDate(d: Date): string {
  return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())}`;
}

/** Epoch ms of a `YYYY-MM-DD` UTC midnight. */
export function utcDateMs(iso: string): number {
  return new Date(`${iso}T00:00:00Z`).getTime();
}

/** `HH:MM` of the instant's UTC time. */
export function utcHhmm(d: Date): string {
  return `${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}`;
}

/** "Sat 13-Jun-26" — the full date readout used in messages. */
export function utcDateLabel(d: Date): string {
  return `${UTC_DAYS[d.getUTCDay()]} ${pad2(d.getUTCDate())}-${UTC_MONTHS[d.getUTCMonth()]}-${String(d.getUTCFullYear()).slice(2)}`;
}

/** "Thu 18 Dec" (year added when it isn't `now`'s): a date dropdown option. */
export function utcDayOptionLabel(d: Date, now: Date = new Date()): string {
  const base = `${UTC_DAYS[d.getUTCDay()]} ${d.getUTCDate()} ${UTC_MONTHS[d.getUTCMonth()]}`;
  return d.getUTCFullYear() === now.getUTCFullYear() ? base : `${base} ${d.getUTCFullYear()}`;
}

/** "12Z" on the hour, "12:30Z" otherwise. */
export function utcTimeLabel(d: Date): string {
  return d.getUTCMinutes() === 0 ? `${pad2(d.getUTCHours())}Z` : `${utcHhmm(d)}Z`;
}

/** "24 Apr 12Z" (year added when it isn't `now`'s) — a model run. */
export function utcRunLabel(d: Date, now: Date = new Date()): string {
  const yr = d.getUTCFullYear() === now.getUTCFullYear() ? '' : ` ${d.getUTCFullYear()}`;
  return `${pad2(d.getUTCDate())} ${UTC_MONTHS[d.getUTCMonth()]}${yr} ${pad2(d.getUTCHours())}Z`;
}
