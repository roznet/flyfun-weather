/** The Debrief section (#1024): drawn from the server's report as served,
 *  against the shared fixture `app/fixtures/api/debrief-report.json`
 *  (built by the #1023 `build_report` on the LELL-LEMI replay). */

import { describe, it, expect, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import en from '../../ts/i18n/locales/en.json';

vi.mock('../../ts/i18n/i18n', () => ({
  t: (key: string, params?: Record<string, string | number>) => {
    let msg = (en as Record<string, string>)[key] ?? key;
    for (const [k, v] of Object.entries(params ?? {})) msg = msg.split(`{${k}}`).join(String(v));
    return msg;
  },
}));
vi.mock('../../ts/adapters/debrief-adapter', () => ({
  fetchDebrief: vi.fn(), fetchDebriefReport: vi.fn(), saveDebrief: vi.fn(), saveDebriefAnswers: vi.fn(),
}));

import type { DebriefReport, DebriefResponse } from '../../ts/store/types';
import {
  debriefSectionHtml, mountDebriefSection, sectionDecision, type DebriefSectionState,
} from '../../ts/components/debrief-section';
import { fetchDebrief, fetchDebriefReport, saveDebrief, saveDebriefAnswers } from '../../ts/adapters/debrief-adapter';

const FIXTURE = resolve(__dirname, '../../../app/fixtures/api/debrief-report.json');
const report = (): DebriefReport => JSON.parse(readFileSync(FIXTURE, 'utf8')) as DebriefReport;

const debrief = (over: Partial<DebriefResponse> = {}): DebriefResponse => ({
  flight_id: 'f', decision: 'flown', reasons: [], outcomes: {}, note: null, form: 'questions',
  created_at: '2026-11-20T10:30:00+00:00', updated_at: '2026-11-20T10:30:00+00:00', ...over,
});

const state = (over: Partial<DebriefSectionState> = {}): DebriefSectionState => ({
  report: report(), debrief: null, pendingAvoided: {}, busy: false, error: null, ...over,
});

const count = (html: string, needle: string) => html.split(needle).length - 1;

describe('debrief section', () => {
  it('opens on the headline and the flown / cancelled tap, nothing else asked yet', () => {
    const html = debriefSectionHtml(state());
    expect(html).toContain('data-testid="debrief-headline">No radar along the route.<');
    expect(html).toContain('data-testid="debrief-flown"');
    expect(html).toContain('data-testid="debrief-cancelled"');
    expect(html).not.toContain('data-testid="debrief-question"');
    expect(html).not.toContain('data-testid="debrief-reason"');
    // The details fold carries the server's lines, closed.
    expect(html).toContain('<details class="debrief-details"');
    expect(html).not.toContain('<details class="debrief-details" open');
    expect(count(html, '<li data-kind=')).toBe(report().summary!.lines.length);
  });

  it('flown shows the server questions with their own options; the toggle only where avoidable', () => {
    const r = report();
    const html = debriefSectionHtml(state({ debrief: debrief() }));
    expect(count(html, 'data-testid="debrief-question"')).toBe(r.questions.length);
    for (const q of r.questions) {
      for (const o of q.options) expect(html).toContain(`data-question="${q.id}" data-answer="${o.id}"`);
    }
    const avoidable = r.questions.filter((q) => q.avoidable).length;
    expect(count(html, 'data-testid="debrief-avoided"')).toBe(avoidable);
    expect(avoidable).toBeLessThan(r.questions.length); // the cloud question has none
    expect(html).toContain('data-testid="debrief-note"');
  });

  it('marks a stored answer and its avoided toggle', () => {
    const r = report();
    const q = r.questions[0];
    q.answer = { kind: q.kind, answer: 'light', avoided: true, note: null,
      answered_at: '2026-11-20T11:00:00+00:00', rules_version: '1' };
    const html = debriefSectionHtml(state({ report: r }));
    // An answer means flown even before the decision row is read.
    expect(sectionDecision({ report: r, debrief: null })).toBe('flown');
    expect(html).toContain(`class="debrief-chip active" data-question="${q.id}" data-answer="light"`);
    expect(html).toMatch(new RegExp(`data-avoided="${q.id}" checked`));
  });

  it('cancelled shows the cancel reasons, no questions', () => {
    const html = debriefSectionHtml(state({ debrief: debrief({ decision: 'cancelled', reasons: ['ICE'] }) }));
    expect(html).not.toContain('data-testid="debrief-question"');
    expect(count(html, 'data-testid="debrief-reason"')).toBe(8);
    expect(html).toContain('class="debrief-chip active" data-reason="ICE"');
  });

  it('offers monitor only; a monitoring flight shows the note, no questions or reasons (#1062)', () => {
    expect(debriefSectionHtml(state())).toContain('data-testid="debrief-monitoring"');
    const d = debrief({ decision: 'monitoring' });
    expect(sectionDecision({ report: report(), debrief: d })).toBe('monitoring');
    const html = debriefSectionHtml(state({ debrief: d }));
    expect(html).toContain('class="debrief-decision-btn active" data-decision="monitoring"');
    expect(html).toContain('data-testid="debrief-monitoring-note"');
    expect(html).toContain('data-testid="debrief-note"');
    expect(html).not.toContain('data-testid="debrief-question"');
    expect(html).not.toContain('data-testid="debrief-reason"');
  });

  it('monitoring stays the decision once questions have answers, and hides them', () => {
    const r = report();
    const q = r.questions[0];
    q.answer = { kind: q.kind, answer: q.options[0].id, avoided: false, note: null,
      answered_at: '2026-11-20T10:30:00+00:00', rules_version: '1' };
    const d = debrief({ decision: 'monitoring' });
    expect(sectionDecision({ report: r, debrief: d })).toBe('monitoring');
    const html = debriefSectionHtml(state({ report: r, debrief: d }));
    expect(html).toContain('class="debrief-decision-btn active" data-decision="monitoring"');
    expect(html).not.toContain('data-testid="debrief-question"');
  });

  it('no report draws nothing', () => {
    expect(debriefSectionHtml(state({ report: null }))).toBe('');
  });

  it('never says go/no-go or verdict', () => {
    const html = debriefSectionHtml(state({ debrief: debrief() })).toLowerCase();
    expect(html).not.toContain('no-go');
    expect(html).not.toContain('verdict');
  });
});

/** A host with just what `mountDebriefSection` touches: the listeners, the
 *  note textarea's value, and `innerHTML`. `click` fires a button tap. */
function stubHost(noteValue: string) {
  const listeners: Record<string, (ev: Event) => void> = {};
  const host = {
    innerHTML: '',
    addEventListener: (type: string, fn: (ev: Event) => void) => { listeners[type] = fn; },
    removeEventListener: () => {},
    querySelector: (sel: string) => (sel === '.debrief-note' ? { value: noteValue } : null),
  };
  const click = (dataset: Record<string, string>) => {
    const button = { dataset, classList: { contains: () => false } };
    listeners.click({ target: { closest: () => button } } as unknown as Event);
  };
  return { host: host as unknown as HTMLElement, click };
}

const flush = () => new Promise((r) => setTimeout(r, 0));

describe('debrief section saves', () => {
  it('flipping the decision keeps a note typed but not yet saved', async () => {
    vi.mocked(saveDebrief).mockResolvedValue(debrief({ decision: 'cancelled', note: 'typed' }));
    vi.mocked(fetchDebriefReport).mockResolvedValue(report());
    const { host, click } = stubHost('typed');
    mountDebriefSection(host, 'f', { report: report(), debrief: debrief({ note: 'stored' }) });
    click({ decision: 'cancelled' });
    await flush();
    expect(vi.mocked(saveDebrief).mock.calls.at(-1)?.[1]).toMatchObject({ decision: 'cancelled', note: 'typed' });
  });

  it('monitor only saves a monitoring decision with no reasons', async () => {
    vi.mocked(saveDebrief).mockResolvedValue(debrief({ decision: 'monitoring' }));
    vi.mocked(fetchDebriefReport).mockResolvedValue(report());
    const { host, click } = stubHost('');
    mountDebriefSection(host, 'f', { report: report(), debrief: null });
    click({ decision: 'monitoring' });
    await flush();
    expect(vi.mocked(saveDebrief).mock.calls.at(-1)?.[1]).toEqual(
      { decision: 'monitoring', reasons: [], note: null, form: 'questions' });
  });

  it('a failed report refetch after a stored decision is not shown as a failed save', async () => {
    vi.mocked(saveDebrief).mockResolvedValue(debrief({ decision: 'cancelled' }));
    vi.mocked(fetchDebriefReport).mockRejectedValue(new Error('offline'));
    const onChanged = vi.fn();
    const { host, click } = stubHost('');
    mountDebriefSection(host, 'f', { report: report(), debrief: debrief() }, onChanged);
    click({ decision: 'cancelled' });
    await flush();
    expect(onChanged).toHaveBeenCalledWith(expect.objectContaining({ decision: 'cancelled' }));
    expect(host.innerHTML).not.toContain('data-testid="debrief-error"');
    expect(host.innerHTML).toContain('data-testid="debrief-reason"');
  });

  it('clearing the last answer follows the server dropping the derived debrief', async () => {
    // "I flew it" stored a derived debrief; the server drops it when the
    // last answer is cleared, so the section goes back to the decision tap.
    const r = report();
    vi.mocked(saveDebriefAnswers).mockResolvedValue(r);
    vi.mocked(fetchDebrief).mockResolvedValue(null);
    const onChanged = vi.fn();
    const answered = report();
    answered.questions[0].answer = { answer: 'light', avoided: false, note: null } as never;
    const { host, click } = stubHost('');
    mountDebriefSection(host, 'f', { report: answered, debrief: debrief() }, onChanged);
    click({ question: answered.questions[0].id, answer: 'light' });
    await flush();
    expect(vi.mocked(saveDebriefAnswers).mock.calls.at(-1)?.[1]).toEqual([
      { question_id: answered.questions[0].id, answer: null, avoided: false },
    ]);
    expect(onChanged).toHaveBeenLastCalledWith(null);
    expect(host.innerHTML).not.toContain('data-testid="debrief-question"');
  });
});
