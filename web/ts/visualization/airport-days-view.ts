/** Days view of the forecast-map airport panel (#1158).
 *
 *  One airport over every day of the forecast grid, from
 *  `GET /maps/airport-days`. The server computes every mode (worst, majority,
 *  each model) per slot and per day; this file only lays it out.
 *
 *  Layout (agreed design "E, vertical meteogram"):
 *    - A folded day is one row: date, then the numbers (lowest ceiling with
 *      its hour, strongest wind with gust), then the category strip on the
 *      right under one shared hour header, so hours line up across days like
 *      a calendar. A day with fewer samples (D+6: 06/12/18Z) leaves gaps.
 *    - Every day starts folded; tapping the date opens its hours (category,
 *      ceiling, visibility, wind, crosswind as bars on the map's own scales)
 *      and the per-model category strips.
 *    - Clicking a strip cell or an hour row moves the map to that slot.
 *
 *  No grade, no "best window": the rows say what the models show.
 */

import type {
  AirportDaysDay, AirportDaysMode, AirportDaysResponse, AirportDaysSlotValues, AirportDaysSummary,
} from '../adapters/maps-adapter';
import { formatVisibility, formatWind, formatWindComponent } from '../units';
import { CAT_COLORS, metricValueColor } from './weather-map-format';

export const DAYS_MODES: readonly AirportDaysMode[] = ['worst', 'majority', 'gfs', 'icon', 'ecmwf'];
const MODE_LABEL: Record<AirportDaysMode, string> = {
  worst: 'Worst', majority: 'Majority', gfs: 'GFS', icon: 'ICON', ecmwf: 'ECMWF',
};
const MODEL_ROWS: readonly AirportDaysMode[] = ['gfs', 'icon', 'ecmwf'];

/** Bar scales for the hour rows: where a bar reaches full width. */
const BAR_FULL = { ceiling_ft: 5000, visibility_m: 10000, wind_kt: 40, crosswind_kt: 25 } as const;

export interface DaysSelection { date: string; hour: number; }

export interface AirportDaysViewOptions {
  data: AirportDaysResponse;
  mode: AirportDaysMode;
  /** Dates (YYYY-MM-DD) of the opened days. */
  open: ReadonlySet<string>;
  /** The map's current slot, outlined. */
  selected: DaysSelection | null;
  onModeChange(mode: AirportDaysMode): void;
  onToggleDay(date: string): void;
  onSlotSelect(sel: DaysSelection): void;
}

function esc(s: string): string {
  return s.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]!));
}

const hh = (h: number) => String(h).padStart(2, '0');

/** "Thu 31" from an ISO date (UTC). */
export function dayLabel(date: string): string {
  const d = new Date(`${date}T00:00:00Z`);
  return `${['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][d.getUTCDay()]} ${d.getUTCDate()}`;
}

/** Ceiling as the card writes it: a number, "none" when no ceiling. */
export function ceilingText(ft: number | null | undefined): string {
  if (ft == null) return 'none';
  return ft >= 10000 ? 'CAVOK' : String(Math.round(ft));
}

/** Ceiling with its unit: "450 ft", or "CAVOK" alone (it is not a height). */
export function ceilingWithUnit(ft: number): string {
  return ft >= 10000 ? ceilingText(ft) : `${ceilingText(ft)} ft`;
}

/** The folded row's numbers: "450 ft 15Z · 22G36 kt". */
export function summaryText(s: AirportDaysSummary | null | undefined): string {
  if (!s) return '';
  const ceil = s.lowest_ceiling_ft == null
    ? 'no ceiling'
    : `${ceilingWithUnit(s.lowest_ceiling_ft)} ${hh(s.lowest_ceiling_hour ?? 0)}Z`;
  const w = s.max_wind;
  const wind = w ? `${formatWindComponent(w.speed_kt, w.gust_kt)} kt` : '';
  return wind ? `${ceil} · ${wind}` : ceil;
}

/** The first mode the view can show: the asked one if the payload has it on
 *  some day, else Majority. */
export function resolveDaysMode(data: AirportDaysResponse, wanted: AirportDaysMode): AirportDaysMode {
  return data.days.some((d) => d.modes[wanted]) ? wanted : 'majority';
}

/** The strip of one day under the shared hour header: one entry per grid
 *  hour, `null` where the day has no sample (D+6 at 09/15Z). */
export function stripSlots(day: AirportDaysDay, gridHours: readonly number[], mode: AirportDaysMode):
  ({ index: number; cat: string | null } | null)[] {
  const values = day.modes[mode]?.slots ?? [];
  return gridHours.map((h) => {
    const i = day.hours.indexOf(h);
    if (i < 0) return null;
    return { index: i, cat: values[i]?.flight_category ?? null };
  });
}

function cellHtml(day: AirportDaysDay, i: number, cat: string | null, selected: DaysSelection | null, label: boolean): string {
  const meta = day.slots[i];
  const cls = ['ad-cell'];
  if (!cat) cls.push('is-nd');
  if (meta?.phase && meta.phase !== 'day') cls.push('is-night');
  if (meta?.past) cls.push('is-past');
  if (selected && selected.date === day.date && selected.hour === day.hours[i]) cls.push('is-sel');
  const bg = cat ? CAT_COLORS[cat] ?? '#888' : '';
  const title = `${dayLabel(day.date)} ${hh(day.hours[i])}Z ${cat ?? 'no data'}`;
  return `<button type="button" class="${cls.join(' ')}" data-date="${esc(day.date)}" data-hour="${day.hours[i]}"`
    + ` style="${bg ? `background-color:${bg}` : ''}" title="${esc(title)}" aria-label="${esc(title)}">`
    + `${label && cat ? esc(cat) : ''}</button>`;
}

/** A cell drawn as plain content (inside a row that is itself the target). */
function asSpan(html: string): string {
  return html.replace(/^<button type="button"/, '<span').replace(/<\/button>$/, '</span>');
}

function bar(pct: number, color: string, text: string, tickPct?: number | null): string {
  const w = Math.max(4, Math.min(100, pct));
  // The tick is a child of the fill, so its left is relative to the clamped
  // fill width `w`; it may sit past the fill's end (gust > wind). Never divides
  // by the raw pct (0 for a calm wind with a gust).
  const tick = tickPct != null
    ? `<b style="left:${((Math.max(0, Math.min(100, tickPct)) / w) * 100).toFixed(1)}%"></b>`
    : '';
  return `<span class="ad-bar"><i style="width:${(w * 0.55).toFixed(1)}%;background:${color}">${tick}</i>${esc(text)}</span>`;
}

function hourRowsHtml(day: AirportDaysDay, mode: AirportDaysMode, selected: DaysSelection | null): string {
  const values = day.modes[mode]?.slots ?? [];
  let h = '<div class="ad-hh"><span>Time</span><span>Cat</span><span>Ceiling</span><span>Visibility</span>'
    + '<span>Wind</span><span>Xwind</span></div>';
  day.hours.forEach((hour, i) => {
    const v: AirportDaysSlotValues | null = values[i] ?? null;
    if (!v) return;
    const meta = day.slots[i];
    const cls = ['ad-hr'];
    if (meta?.past) cls.push('is-past');
    if (selected && selected.date === day.date && selected.hour === hour) cls.push('is-sel');
    const ws = v.wind_speed_kt;
    const wind = formatWind(ws, v.wind_dir_deg, v.wind_gust_kt) || '—';
    h += `<div class="${cls.join(' ')}" role="button" tabindex="0" data-date="${esc(day.date)}" data-hour="${hour}"`
      + ` title="Show ${esc(dayLabel(day.date))} ${hh(hour)}Z on the map">`
      + `<span class="ad-t${meta?.phase && meta.phase !== 'day' ? ' is-night' : ''}">${hh(hour)}Z</span>`
      + asSpan(cellHtml(day, i, v.flight_category, null, true))
      + bar(v.ceiling_ft == null ? 100 : (v.ceiling_ft / BAR_FULL.ceiling_ft) * 100,
        metricValueColor('ceiling_ft', v.ceiling_ft), ceilingText(v.ceiling_ft))
      + bar(((v.visibility_m ?? BAR_FULL.visibility_m) / BAR_FULL.visibility_m) * 100,
        metricValueColor('visibility_m', v.visibility_m), v.visibility_m != null ? formatVisibility(v.visibility_m) : '—')
      + bar(((ws ?? 0) / BAR_FULL.wind_kt) * 100, metricValueColor('wind_speed_kt', ws), wind,
        v.wind_gust_kt != null ? (v.wind_gust_kt / BAR_FULL.wind_kt) * 100 : null)
      + bar(((v.crosswind_kt ?? 0) / BAR_FULL.crosswind_kt) * 100,
        metricValueColor('crosswind_kt', v.crosswind_kt), v.crosswind_kt != null ? `${v.crosswind_kt} kt` : '—')
      + '</div>';
  });
  return h;
}

function modelStripsHtml(day: AirportDaysDay, gridHours: readonly number[], mode: AirportDaysMode): string {
  const consensus: AirportDaysMode = mode === 'worst' ? 'worst' : 'majority';
  const rows = [...MODEL_ROWS, consensus].map((m) => {
    const strip = stripSlots(day, gridHours, m).map((c) =>
      c == null ? '<span class="ad-gap"></span>' : asSpan(cellHtml(day, c.index, c.cat, null, false)),
    ).join('');
    const s = day.modes[m]?.summary;
    const note = day.modes[m] ? (s?.lowest_ceiling_ft != null ? ceilingWithUnit(s.lowest_ceiling_ft) : 'no ceiling') : 'no data';
    return `<div class="ad-ms${m === consensus ? ' is-cons' : ''}"><span>${MODE_LABEL[m]}</span>`
      + `<div class="ad-strip">${strip}</div><span class="ad-msn">${esc(note)}</span></div>`;
  }).join('');
  const s = day.modes[mode]?.summary;
  const extras: string[] = [];
  if (day.split_hours > 0) extras.push(`models differ at ${day.split_hours} of ${day.hours.length} hours`);
  if (s?.temp_min_c != null && s.temp_max_c != null) extras.push(`temp ${s.temp_min_c}° to ${s.temp_max_c}°`);
  if (s?.lowest_freezing_level_ft != null) extras.push(`lowest freezing level ${s.lowest_freezing_level_ft} ft`);
  if (s?.convective) extras.push(`convective ${s.convective.risk} ${hh(s.convective.hour)}Z`);
  if (s?.alt_required) extras.push('alternate required at some hours');
  return `<div class="ad-models">${rows}</div>`
    + (extras.length ? `<div class="ad-note">${esc(extras.join(' · '))}</div>` : '');
}

/** The whole view's HTML (pure, for tests). */
export function airportDaysHtml(o: Omit<AirportDaysViewOptions, 'onModeChange' | 'onToggleDay' | 'onSlotSelect'>): string {
  const { data, mode, open, selected } = o;
  const grid = data.hours;
  let h = '<div class="ad-view">';
  h += '<div class="ad-modes btn-group" role="group" aria-label="Models">'
    + DAYS_MODES.map((m) => `<button type="button" class="btn-toggle${m === mode ? ' active' : ''}" data-mode="${m}"`
      + ` aria-pressed="${m === mode}">${MODE_LABEL[m]}</button>`).join('')
    + '</div>';
  h += '<div class="ad-head"><span></span><span class="ad-sum">Lowest ceiling · max wind</span>'
    + `<div class="ad-strip ad-hours">${grid.map((x) => `<span>${hh(x)}</span>`).join('')}</div></div>`;
  for (const day of data.days) {
    const isOpen = open.has(day.date);
    const block = day.modes[mode];
    h += `<div class="ad-day${isOpen ? ' is-open' : ''}">`;
    h += `<div class="ad-dr"><button type="button" class="ad-dn" data-toggle="${esc(day.date)}" aria-expanded="${isOpen}">`
      + `${isOpen ? '▾' : '▸'} ${esc(dayLabel(day.date))}</button>`;
    if (!block) {
      h += `<span class="ad-sum is-muted">No ${MODE_LABEL[mode]} data</span><span></span></div></div>`;
      continue;
    }
    const strip = stripSlots(day, grid, mode).map((c) =>
      c == null ? '<span class="ad-gap"></span>' : cellHtml(day, c.index, c.cat, selected, true)).join('');
    h += `<span class="ad-sum">${esc(summaryText(block.summary))}</span><div class="ad-strip">${strip}</div></div>`;
    if (isOpen) h += `<div class="ad-open">${hourRowsHtml(day, mode, selected)}${modelStripsHtml(day, grid, mode)}</div>`;
    h += '</div>';
  }
  if (data.missing_slots?.length) {
    h += `<div class="ad-foot">No data yet for ${esc(data.missing_slots.join(', '))}.</div>`;
  }
  h += '<div class="ad-foot">Hatched: night or twilight. Faded: already passed. Bars use the map\'s colours;'
    + ' ceiling to 5000 ft, visibility to 10 km, wind to 40 kt (tick = gust).</div>';
  return h + '</div>';
}

export function renderAirportDays(host: HTMLElement, o: AirportDaysViewOptions): void {
  host.innerHTML = airportDaysHtml(o);
  host.querySelector('.ad-modes')?.addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest<HTMLElement>('[data-mode]');
    if (b) o.onModeChange(b.dataset.mode as AirportDaysMode);
  });
  host.querySelectorAll<HTMLElement>('[data-toggle]').forEach((b) =>
    b.addEventListener('click', () => o.onToggleDay(b.dataset.toggle!)));
  const pick = (el: HTMLElement) => o.onSlotSelect({ date: el.dataset.date!, hour: Number(el.dataset.hour) });
  host.querySelectorAll<HTMLElement>('.ad-dr .ad-cell, .ad-hr').forEach((el) => {
    el.addEventListener('click', () => pick(el));
    if (el.classList.contains('ad-hr')) {
      el.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(el); }
      });
    }
  });
}
