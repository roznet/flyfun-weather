/** The Maps page's one time control (#1118): `[◀][▶] [date ▾] [time ▾]`.
 *
 * Forecast, Synoptic and Historical each describe their time grid as a
 * {@link TimeAxis} (dates, and the slots on each date, all UTC); this module
 * renders it and steps through it. The arrows sit together because stepping
 * back and forth one slot is the common move; they skip unavailable slots and
 * cross into the adjacent date. Unavailable dates and slots stay listed and
 * tagged ("not forecast"), and picking one explains itself through
 * `onUnavailable` instead of selecting it.
 *
 * The selection is the slot's valid instant (epoch ms). Dropdown values are
 * `YYYY-MM-DD` and `HH:MM`, so tests and readers see plain UTC.
 */

import { t } from '../i18n/i18n';
import { utcDateMs, utcHhmm, utcIsoDate } from '../utils/utc-format';

/** Why a date or slot can't be shown: a short tag for the option, a sentence
 *  for when it's picked anyway. */
export interface Unavailable {
  tag: string;
  reason: string;
}

export interface TimeDate {
  /** `YYYY-MM-DD` (UTC). */
  date: string;
  label: string;
  unavailable?: Unavailable;
}

export interface TimeSlot {
  /** Valid instant, epoch ms (UTC). Its UTC date is the date it belongs to. */
  at: number;
  label: string;
  unavailable?: Unavailable;
}

export interface TimeAxis {
  /** Chronological. */
  dates: readonly TimeDate[];
  /** Chronological slots on `date` (`YYYY-MM-DD`). */
  slotsFor(date: string): readonly TimeSlot[];
}

// --- Pure logic (unit-tested) ------------------------------------------------

function availableSlots(axis: TimeAxis, date: TimeDate): TimeSlot[] {
  if (date.unavailable) return [];
  return axis.slotsFor(date.date).filter((s) => !s.unavailable);
}

/** The next (`dir` 1) or previous (-1) available slot from `at`, crossing
 *  dates; null at the end of the axis. `at` need not be a slot itself. */
export function stepSlot(axis: TimeAxis, at: number, dir: 1 | -1): number | null {
  const day = utcIsoDate(new Date(at));
  const dates = axis.dates;
  let i = dir > 0 ? dates.findIndex((d) => d.date >= day) : findLastIndex(dates, (d) => d.date <= day);
  if (i < 0) return null;
  for (; i >= 0 && i < dates.length; i += dir) {
    const slots = availableSlots(axis, dates[i]);
    const hit = dir > 0
      ? slots.find((s) => s.at > at)
      : findLast(slots, (s) => s.at < at);
    if (hit) return hit.at;
  }
  return null;
}

/** The available slot on `date` nearest `at`'s time of day (ties to the
 *  earlier), so changing the date keeps the hour where it can. Null when the
 *  date has no available slot. */
export function slotOnDate(axis: TimeAxis, date: string, at: number): number | null {
  const entry = axis.dates.find((d) => d.date === date);
  if (!entry) return null;
  const slots = availableSlots(axis, entry);
  if (slots.length === 0) return null;
  const timeOfDay = at - utcDateMs(utcIsoDate(new Date(at)));
  const target = utcDateMs(date) + timeOfDay;
  let best = slots[0];
  for (const s of slots) {
    if (Math.abs(s.at - target) < Math.abs(best.at - target)) best = s;
  }
  return best.at;
}

function findLastIndex<T>(xs: readonly T[], pred: (x: T) => boolean): number {
  for (let i = xs.length - 1; i >= 0; i--) if (pred(xs[i])) return i;
  return -1;
}

function findLast<T>(xs: readonly T[], pred: (x: T) => boolean): T | undefined {
  const i = findLastIndex(xs, pred);
  return i < 0 ? undefined : xs[i];
}

// --- DOM ---------------------------------------------------------------------

export interface TimeStepperOptions {
  /** Element ids: `<prefix>-prev`, `-next`, `-date`, `-time`. */
  idPrefix: string;
  /** Arrow tooltips, e.g. "Previous hour". */
  prevTitle: string;
  nextTitle: string;
  /** List dates newest first (a long past range). Default: chronological. */
  newestFirst?: boolean;
  /** A new slot was picked (dropdown or arrow). */
  onChange(at: number): void;
  /** An unavailable date or slot was picked; the selection didn't change. */
  onUnavailable(reason: string): void;
}

function optionText(label: string, u: Unavailable | undefined): string {
  return u ? `${label} — ${u.tag}` : label;
}

export class TimeStepper {
  private axis: TimeAxis | null = null;
  private at: number | null = null;
  private readonly prev: HTMLButtonElement;
  private readonly next: HTMLButtonElement;
  private readonly dateSel: HTMLSelectElement;
  private readonly timeSel: HTMLSelectElement;

  constructor(host: HTMLElement, private readonly opts: TimeStepperOptions) {
    const p = opts.idPrefix;
    host.classList.add('time-stepper');
    host.innerHTML =
      `<span class="btn-group">` +
      `<button type="button" class="btn-toggle" id="${p}-prev" aria-label="${opts.prevTitle}" title="${opts.prevTitle}">&#9664;</button>` +
      `<button type="button" class="btn-toggle" id="${p}-next" aria-label="${opts.nextTitle}" title="${opts.nextTitle}">&#9654;</button>` +
      `</span>` +
      `<select id="${p}-date" aria-label="${t('maps.timeDateLabel')}"></select>` +
      `<select id="${p}-time" aria-label="${t('maps.timeTimeLabel')}"></select>`;
    this.prev = host.querySelector(`#${p}-prev`)!;
    this.next = host.querySelector(`#${p}-next`)!;
    this.dateSel = host.querySelector(`#${p}-date`)!;
    this.timeSel = host.querySelector(`#${p}-time`)!;

    this.prev.addEventListener('click', () => this.step(-1));
    this.next.addEventListener('click', () => this.step(1));
    this.dateSel.addEventListener('change', () => this.pickDate(this.dateSel.value));
    this.timeSel.addEventListener('change', () => this.pickTime(this.timeSel.value));
  }

  /** Replace the grid and the selection (already snapped by the caller). */
  setAxis(axis: TimeAxis, at: number | null): void {
    this.axis = axis;
    this.at = at;
    this.render();
  }

  /** Move the selection without changing the grid. */
  setValue(at: number | null): void {
    this.at = at;
    this.render();
  }

  get value(): number | null { return this.at; }

  private commit(at: number): void {
    this.at = at;
    this.render();
    this.opts.onChange(at);
  }

  private step(dir: 1 | -1): void {
    if (!this.axis || this.at === null) return;
    const to = stepSlot(this.axis, this.at, dir);
    if (to !== null) this.commit(to);
  }

  private pickDate(date: string): void {
    if (!this.axis || this.at === null) return;
    const entry = this.axis.dates.find((d) => d.date === date);
    const to = entry && !entry.unavailable ? slotOnDate(this.axis, date, this.at) : null;
    if (to === null) {
      this.render();  // put the dropdown back on the shown date
      this.opts.onUnavailable(entry?.unavailable?.reason ?? t('maps.nothingOnDate'));
      return;
    }
    if (to !== this.at) this.commit(to);
  }

  private pickTime(hhmm: string): void {
    if (!this.axis || this.at === null) return;
    const date = utcIsoDate(new Date(this.at));
    const slot = this.axis.slotsFor(date).find((s) => utcHhmm(new Date(s.at)) === hhmm);
    if (!slot || slot.unavailable) {
      this.render();
      this.opts.onUnavailable(slot?.unavailable?.reason ?? t('maps.nothingAtTime'));
      return;
    }
    if (slot.at !== this.at) this.commit(slot.at);
  }

  private render(): void {
    const axis = this.axis;
    const at = this.at;
    this.dateSel.innerHTML = '';
    this.timeSel.innerHTML = '';
    if (!axis || at === null) {
      this.prev.disabled = true;
      this.next.disabled = true;
      return;
    }
    const day = utcIsoDate(new Date(at));
    const dates = this.opts.newestFirst ? [...axis.dates].reverse() : axis.dates;
    for (const d of dates) {
      const opt = document.createElement('option');
      opt.value = d.date;
      opt.textContent = optionText(d.label, d.unavailable);
      if (d.unavailable) opt.className = 'unavailable';
      this.dateSel.appendChild(opt);
    }
    this.dateSel.value = day;
    for (const s of axis.slotsFor(day)) {
      const opt = document.createElement('option');
      opt.value = utcHhmm(new Date(s.at));
      opt.textContent = optionText(s.label, s.unavailable);
      if (s.unavailable) opt.className = 'unavailable';
      this.timeSel.appendChild(opt);
    }
    this.timeSel.value = utcHhmm(new Date(at));
    this.prev.disabled = stepSlot(axis, at, -1) === null;
    this.next.disabled = stepSlot(axis, at, 1) === null;
  }
}
