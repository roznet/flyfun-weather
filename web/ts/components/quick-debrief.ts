/** Quick debrief from the flights list (#1062).
 *
 *  An inline panel under a flight row: Flown / Cancelled / Monitor only,
 *  the cancel reasons and the note. Each tap saves, like the briefing
 *  page's Debrief section (`debrief-section.ts`), whose chips it reuses.
 *
 *  Before departure only Cancelled and Monitor only are offered: a pilot
 *  knows those ahead, and the window-close push skips such a flight. Flown
 *  stores the decision only; the report's questions stay open on the
 *  briefing page, which the panel links to.
 *
 *  `quickDebriefHtml` is pure (unit-tested); `mountQuickDebrief` wires it.
 */

import type { ConditionTagId, DebriefDecision, DebriefResponse } from '../store/types';
import { saveDebrief } from '../adapters/debrief-adapter';
import {
  ALL_DECISIONS, NOTE_MAX_LEN, decisionButtonsHtml, decisionRequest, monitoringHtml, noteHtml, reasonChipsHtml, toggledReasons,
} from './debrief-section';
import { escapeHtml } from '../utils';
import { t } from '../i18n/i18n';

/** The decisions the list offers: all three once the flight is past,
 *  Cancelled and Monitor only before. */
export function quickDecisions(isPast: boolean): readonly DebriefDecision[] {
  return isPast ? ALL_DECISIONS : ALL_DECISIONS.filter((d) => d !== 'flown');
}

/** Whether the note as typed (trimmed, null when empty) differs from the one
 *  stored with a decision. Done saves it rather than drop it: unlike the
 *  briefing's section, the panel closes. */
export function hasUnsavedNote(typed: string | null, debrief: DebriefResponse | null): boolean {
  return !!debrief?.decision && typed !== (debrief.note ?? null);
}

export interface QuickDebriefState {
  flightId: string;
  isPast: boolean;
  debrief: DebriefResponse | null;
  questionsOpen: number;
  draftNote?: string | null;
  busy: boolean;
  error: string | null;
}

export function quickDebriefHtml(state: QuickDebriefState): string {
  const offered = quickDecisions(state.isPast);
  const stored = state.debrief?.decision ?? null;
  const decision = stored && offered.includes(stored) ? stored : null;
  let body = '';
  if (decision === 'cancelled') body = reasonChipsHtml(state.debrief) + noteHtml(state);
  else if (decision === 'monitoring') body = monitoringHtml() + noteHtml(state);
  else if (decision === 'flown') body = noteHtml(state);
  const briefingUrl = `/briefing.html?flight=${encodeURIComponent(state.flightId)}#debrief`;
  const link = state.isPast
    ? `<a class="debrief-quick-link" href="${briefingUrl}" data-testid="quick-debrief-open">${escapeHtml(
      decision === 'flown' && state.questionsOpen > 0
        ? t('quickDebrief.answerQuestions', { n: state.questionsOpen })
        : t('debriefSection.open'))}</a>`
    : '';
  const error = state.error
    ? `<p class="debrief-error" role="alert" data-testid="debrief-error">${escapeHtml(state.error)}</p>` : '';
  return `<div class="debrief-form debrief-quick${state.busy ? ' busy' : ''}" data-testid="quick-debrief">`
    + (state.isPast ? '' : `<p class="debrief-empty">${escapeHtml(t('quickDebrief.beforeDeparture'))}</p>`)
    + decisionButtonsHtml(decision, offered)
    + body + error
    + `<div class="debrief-quick-footer">${link}`
    + `<button type="button" class="btn btn-secondary debrief-quick-close" data-testid="quick-debrief-close">${escapeHtml(t('quickDebrief.close'))}</button></div>`
    + `</div>`;
}

export interface QuickDebriefHandle {
  /** Remove the panel and run ``onClose``. */
  close: () => void;
}

/** Mount the panel into ``host``. ``onClose`` runs when the pilot closes
 *  it, with whether anything was saved (the list then reloads). */
export function mountQuickDebrief(
  host: HTMLElement,
  initial: { flightId: string; isPast: boolean; debrief: DebriefResponse | null; questionsOpen: number },
  onClose: (saved: boolean) => void,
): QuickDebriefHandle {
  const state: QuickDebriefState = { ...initial, draftNote: null, busy: false, error: null };
  let saved = false;
  const render = () => { host.innerHTML = quickDebriefHtml(state); };

  const noteValue = (): string | null => {
    const v = host.querySelector<HTMLTextAreaElement>('.debrief-note')?.value.trim() ?? '';
    return v ? v.slice(0, NOTE_MAX_LEN) : null;
  };

  const save = async (decision: DebriefDecision, reasons: ConditionTagId[], note: string | null) => {
    if (state.busy) return;
    state.busy = true;
    state.error = null;
    render();
    try {
      state.debrief = await saveDebrief(state.flightId, decisionRequest(decision, reasons, note, state.debrief));
      state.draftNote = null;
      saved = true;
    } catch (e) {
      console.warn('Quick debrief save failed', e);
      state.error = t('debriefSection.saveFailed');
    } finally {
      state.busy = false;
      render();
    }
  };

  const onClick = (ev: Event) => {
    const el = (ev.target as Element | null)?.closest<HTMLElement>('button');
    if (!el || state.busy) return;
    ev.stopPropagation();
    if (el.classList.contains('debrief-quick-close')) {
      const d = state.debrief?.decision;
      const typed = noteValue();
      if (d && host.querySelector('.debrief-note') && hasUnsavedNote(typed, state.debrief)) {
        // A save that fails keeps the panel open, with its error.
        void save(d, d === 'cancelled' ? state.debrief!.reasons : [], typed).then(() => { if (!state.error) close(); });
      } else {
        close();
      }
    } else if (el.dataset.decision) {
      const d = el.dataset.decision as DebriefDecision;
      if (d === state.debrief?.decision) return;
      void save(d, [], noteValue() ?? state.debrief?.note ?? null);
    } else if (el.dataset.reason) {
      void save('cancelled', toggledReasons(state.debrief, el.dataset.reason as ConditionTagId), noteValue());
    } else if (el.classList.contains('debrief-note-save')) {
      const d = state.debrief?.decision;
      if (!d) return;
      void save(d, d === 'cancelled' ? state.debrief!.reasons : [], noteValue());
    }
  };

  const onInput = (ev: Event) => {
    const area = (ev.target as Element | null)?.closest<HTMLTextAreaElement>('.debrief-note');
    if (area) state.draftNote = area.value;
  };

  const teardown = () => {
    host.removeEventListener('click', onClick);
    host.removeEventListener('input', onInput);
    host.innerHTML = '';
  };
  const close = () => {
    teardown();
    onClose(saved);
  };

  host.addEventListener('click', onClick);
  host.addEventListener('input', onInput);
  render();
  return { close };
}
