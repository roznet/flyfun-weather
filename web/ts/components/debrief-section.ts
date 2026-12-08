/** The Debrief section (#1024) at the top of the briefing page's Observed
 *  group, after the live window.
 *
 *  Reading order: the server's headline, the flown / cancelled / monitor
 *  only tap, then either the report's questions (one-tap chips, the "I
 *  changed level or route" toggle, a short note), the cancel reasons, or
 *  (monitor only, #1062) just the note, and the report's detail lines
 *  folded. The recap and tick replay follow it on the page.
 *
 *  Server-drawn (#1023): every word of the headline, lines, questions and
 *  option labels is the server's. The client only lays it out and sends the
 *  taps back; it never decides which questions to ask or what they mean.
 *
 *  `debriefSectionHtml` is pure (unit-tested); `mountDebriefSection` wires
 *  the taps to the API and re-renders from what the server returns.
 */

import type { ConditionTagId, DebriefDecision, DebriefReport, DebriefResponse } from '../store/types';
import { ALL_TAGS, TAG_LABELS } from './debrief-taxonomy';
import {
  fetchDebrief,
  fetchDebriefReport,
  saveDebrief,
  saveDebriefAnswers,
  type DebriefAnswerRequest,
  type DebriefRequest,
} from '../adapters/debrief-adapter';
import { escapeHtml } from '../utils';
import { t } from '../i18n/i18n';

export const NOTE_MAX_LEN = 300;

export type SectionDecision = DebriefDecision | null;

export interface DebriefSectionState {
  report: DebriefReport | null;
  debrief: DebriefResponse | null;
  /** "I changed level or route" ticked before a chip was picked: local
   *  until the answer is sent with it. */
  pendingAvoided: Record<string, boolean>;
  /** The note as typed, kept across re-renders until saved. */
  draftNote?: string | null;
  busy: boolean;
  error: string | null;
}

/** The decision the section shows: the stored debrief's, else flown when
 *  any question has an answer (answering stores the flight as flown). */
export function sectionDecision(state: Pick<DebriefSectionState, 'report' | 'debrief'>): SectionDecision {
  const d = state.debrief?.decision;
  if (d === 'flown' || d === 'cancelled' || d === 'monitoring') return d;
  if (state.report?.questions?.some((q) => q.answer)) return 'flown';
  return null;
}

function avoidedFor(state: DebriefSectionState, qid: string): boolean {
  const q = state.report?.questions.find((x) => x.id === qid);
  if (q?.answer) return q.answer.avoided;
  return !!state.pendingAvoided[qid];
}

function questionsHtml(state: DebriefSectionState): string {
  const questions = state.report?.questions ?? [];
  if (!questions.length) {
    return `<p class="debrief-empty" data-testid="debrief-no-questions">${escapeHtml(t('debriefSection.noQuestions'))}</p>`;
  }
  return questions.map((q) => {
    const chosen = q.answer?.answer ?? null;
    const chips = q.options.map((o) => {
      const active = o.id === chosen;
      return `<button type="button" class="debrief-chip${active ? ' active' : ''}"`
        + ` data-question="${escapeHtml(q.id)}" data-answer="${escapeHtml(o.id)}"`
        + ` aria-pressed="${active}" data-testid="debrief-answer">${escapeHtml(o.label)}</button>`;
    }).join('');
    const avoid = q.avoidable
      ? `<label class="debrief-avoided"><input type="checkbox" data-avoided="${escapeHtml(q.id)}"`
        + `${avoidedFor(state, q.id) ? ' checked' : ''} data-testid="debrief-avoided">`
        + ` ${escapeHtml(t('debriefSection.avoided'))}</label>`
      : '';
    return `<div class="debrief-question" data-kind="${escapeHtml(q.kind)}" data-testid="debrief-question">`
      + `<p class="debrief-question-text">${escapeHtml(q.text)}</p>`
      + `<div class="debrief-chips">${chips}</div>${avoid}</div>`;
  }).join('');
}

/** The decision chips, in this order, for the decisions offered. Shared
 *  with the flight list's quick debrief (`quick-debrief.ts`). */
export const DECISION_LABEL_KEYS: Record<DebriefDecision, string> = {
  flown: 'debriefSection.flown',
  cancelled: 'debriefSection.cancelled',
  monitoring: 'debriefSection.monitoring',
};

export function decisionButtonsHtml(current: SectionDecision, offered: readonly DebriefDecision[]): string {
  const btn = (d: DebriefDecision) =>
    `<button type="button" class="debrief-decision-btn${current === d ? ' active' : ''}" data-decision="${d}"`
    + ` aria-pressed="${current === d}" data-testid="debrief-${d}">${escapeHtml(t(DECISION_LABEL_KEYS[d]))}</button>`;
  return `<div class="debrief-decision">${offered.map(btn).join('')}</div>`;
}

/** The cancel reasons as one-tap chips, in taxonomy order. */
export function reasonChipsHtml(debrief: DebriefResponse | null): string {
  const chosen = new Set<ConditionTagId>(debrief?.decision === 'cancelled' ? debrief.reasons : []);
  const chips = ALL_TAGS.map((tag) => {
    const active = chosen.has(tag);
    return `<button type="button" class="debrief-chip${active ? ' active' : ''}" data-reason="${tag}"`
      + ` aria-pressed="${active}" data-testid="debrief-reason">${escapeHtml(TAG_LABELS[tag])}</button>`;
  }).join('');
  return `<p class="debrief-question-text">${escapeHtml(t('debriefSection.reasonsPrompt'))}</p>`
    + `<div class="debrief-chips">${chips}</div>`;
}

/** The body of a decision save. A note on an old-form flown debrief keeps
 *  its graded outcomes: the questions form would re-derive them from
 *  (absent) answers. Shared with the list's quick debrief. */
export function decisionRequest(
  decision: DebriefDecision, reasons: ConditionTagId[], note: string | null, stored: DebriefResponse | null,
): DebriefRequest {
  const keepLegacy = decision === 'flown' && stored?.decision === 'flown' && stored.form === 'legacy';
  return keepLegacy
    ? { decision, reasons, outcomes: stored.outcomes, note, form: 'legacy' }
    : { decision, reasons, note, form: 'questions' };
}

/** Every decision, as the section offers them. */
export const ALL_DECISIONS: readonly DebriefDecision[] = ['flown', 'cancelled', 'monitoring'];

/** The reasons after toggling ``tag`` on what ``debrief`` stores, in taxonomy order. */
export function toggledReasons(debrief: DebriefResponse | null, tag: ConditionTagId): ConditionTagId[] {
  const current = new Set(debrief?.decision === 'cancelled' ? debrief.reasons : []);
  if (current.has(tag)) current.delete(tag); else current.add(tag);
  return ALL_TAGS.filter((x) => current.has(x));
}

/** The line a monitor-only flight shows in place of questions or reasons. */
export function monitoringHtml(): string {
  return `<p class="debrief-empty" data-testid="debrief-monitoring-note">${escapeHtml(t('debriefSection.monitoringNote'))}</p>`;
}

export function noteHtml(state: Pick<DebriefSectionState, 'draftNote' | 'debrief'>): string {
  const note = state.draftNote ?? state.debrief?.note ?? '';
  return `<label class="debrief-note-label"><span>${escapeHtml(t('debriefSection.note'))}</span>`
    + `<textarea class="debrief-note" maxlength="${NOTE_MAX_LEN}" rows="2" data-testid="debrief-note">${escapeHtml(note)}</textarea></label>`
    + `<button type="button" class="btn btn-secondary debrief-note-save" data-testid="debrief-note-save">${escapeHtml(t('debriefSection.saveNote'))}</button>`;
}

function detailsHtml(report: DebriefReport): string {
  const lines = report.summary?.lines ?? [];
  if (!lines.length) return '';
  const items = lines.map((l) => `<li data-kind="${escapeHtml(l.kind)}">${escapeHtml(l.text)}</li>`).join('');
  return `<details class="debrief-details" data-testid="debrief-details">`
    + `<summary>${escapeHtml(t('debriefSection.details'))}</summary><ul>${items}</ul></details>`;
}

/** The whole section as HTML. Empty string when there is no report. */
export function debriefSectionHtml(state: DebriefSectionState): string {
  const report = state.report;
  if (!report) return '';
  const decision = sectionDecision(state);
  const headline = report.summary?.headline || report.message || '';
  let body = '';
  if (decision === 'flown') body = questionsHtml(state) + noteHtml(state);
  else if (decision === 'cancelled') body = reasonChipsHtml(state.debrief) + noteHtml(state);
  else if (decision === 'monitoring') body = monitoringHtml() + noteHtml(state);
  const error = state.error
    ? `<p class="debrief-error" role="alert" data-testid="debrief-error">${escapeHtml(state.error)}</p>` : '';
  return `<div class="debrief-section${state.busy ? ' busy' : ''}" data-testid="debrief-section">`
    + (headline ? `<p class="debrief-headline" data-testid="debrief-headline">${escapeHtml(headline)}</p>` : '')
    + decisionButtonsHtml(decision, ALL_DECISIONS)
    + body + error + detailsHtml(report) + `</div>`;
}

export interface DebriefSectionHandle {
  teardown: () => void;
}

/** Mount the section into ``host`` for ``flightId``. ``onChanged`` runs
 *  after any save (the page reloads the recap and the flight). */
export function mountDebriefSection(
  host: HTMLElement,
  flightId: string,
  initial: { report: DebriefReport; debrief: DebriefResponse | null },
  onChanged?: (debrief: DebriefResponse | null) => void,
): DebriefSectionHandle {
  const state: DebriefSectionState = {
    report: initial.report, debrief: initial.debrief, pendingAvoided: {}, draftNote: null, busy: false, error: null,
  };
  const render = () => { host.innerHTML = debriefSectionHtml(state); };

  const run = async (work: () => Promise<void>) => {
    if (state.busy) return;
    state.busy = true;
    state.error = null;
    render();
    try {
      await work();
    } catch (e) {
      console.warn('Debrief save failed', e);
      state.error = t('debriefSection.saveFailed');
    } finally {
      state.busy = false;
      render();
    }
  };

  const noteValue = (): string | null => {
    const v = host.querySelector<HTMLTextAreaElement>('.debrief-note')?.value.trim() ?? '';
    return v ? v.slice(0, NOTE_MAX_LEN) : null;
  };

  const saveDecision = (decision: DebriefDecision, reasons: ConditionTagId[], note: string | null) =>
    run(async () => {
      state.debrief = await saveDebrief(flightId, decisionRequest(decision, reasons, note, state.debrief));
      state.draftNote = null;
      onChanged?.(state.debrief);
      // The report reads the decision (a cancelled flight asks nothing). The
      // decision is stored by now: a failed refetch keeps the old report
      // rather than reporting the save as failed.
      try {
        state.report = await fetchDebriefReport(flightId);
      } catch (e) {
        console.warn('Debrief report refetch failed', e);
      }
    });

  const answer = (item: DebriefAnswerRequest) => run(async () => {
    state.report = await saveDebriefAnswers(flightId, [item]);
    delete state.pendingAvoided[item.question_id];
    // The server folds the answers into the stored debrief: the first answer
    // stores the flight as flown, clearing the last one drops a derived
    // debrief with no note. Follow what it stored rather than guess.
    try {
      state.debrief = await fetchDebrief(flightId);
    } catch (e) {
      console.warn('Debrief refetch failed', e);
      if (state.debrief) state.debrief = { ...state.debrief, decision: 'flown', reasons: [], form: 'questions' };
    }
    onChanged?.(state.debrief);
  });

  const onClick = (ev: Event) => {
    const el = (ev.target as Element | null)?.closest<HTMLElement>('button');
    if (!el || state.busy) return;
    if (el.dataset.decision) {
      const d = el.dataset.decision as DebriefDecision;
      if (d === sectionDecision(state)) return;
      // A note typed but not yet saved goes with the new decision.
      void saveDecision(d, [], noteValue() ?? state.debrief?.note ?? null);
    } else if (el.dataset.question && el.dataset.answer) {
      const qid = el.dataset.question;
      const q = state.report?.questions.find((x) => x.id === qid);
      const same = q?.answer?.answer === el.dataset.answer;
      void answer({ question_id: qid, answer: same ? null : el.dataset.answer, avoided: avoidedFor(state, qid) });
    } else if (el.dataset.reason) {
      void saveDecision('cancelled', toggledReasons(state.debrief, el.dataset.reason as ConditionTagId), noteValue());
    } else if (el.classList.contains('debrief-note-save')) {
      const decision = sectionDecision(state);
      if (!decision) return;
      const reasons = decision === 'cancelled' ? (state.debrief?.reasons ?? []) : [];
      void saveDecision(decision, reasons, noteValue());
    }
  };

  const onInput = (ev: Event) => {
    const area = (ev.target as Element | null)?.closest<HTMLTextAreaElement>('.debrief-note');
    if (area) state.draftNote = area.value;
  };

  const onChange = (ev: Event) => {
    const box = (ev.target as Element | null)?.closest<HTMLInputElement>('input[data-avoided]');
    if (!box || state.busy) return;
    const qid = box.dataset.avoided!;
    const q = state.report?.questions.find((x) => x.id === qid);
    if (q?.answer) {
      void answer({ question_id: qid, answer: q.answer.answer, avoided: box.checked });
    } else {
      state.pendingAvoided[qid] = box.checked;
    }
  };

  host.addEventListener('click', onClick);
  host.addEventListener('change', onChange);
  host.addEventListener('input', onInput);
  render();
  return {
    teardown: () => {
      host.removeEventListener('click', onClick);
      host.removeEventListener('change', onChange);
      host.removeEventListener('input', onInput);
      host.innerHTML = '';
    },
  };
}
