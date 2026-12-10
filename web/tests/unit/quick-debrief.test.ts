/** Quick debrief on the flights list (#1062). */

import { describe, it, expect, vi } from 'vitest';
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

import type { DebriefResponse } from '../../ts/store/types';
import { hasUnsavedNote, mountQuickDebrief, quickDebriefHtml, quickDecisions, type QuickDebriefState } from '../../ts/components/quick-debrief';
import { saveDebrief } from '../../ts/adapters/debrief-adapter';

const debrief = (over: Partial<DebriefResponse> = {}): DebriefResponse => ({
  flight_id: 'f', decision: 'flown', reasons: [], outcomes: {}, note: null, form: 'questions',
  created_at: '2026-11-20T10:30:00+00:00', updated_at: '2026-11-20T10:30:00+00:00', ...over,
});

const state = (over: Partial<QuickDebriefState> = {}): QuickDebriefState => ({
  flightId: 'f', isPast: true, debrief: null, questionsOpen: 0, busy: false, error: null, ...over,
});

describe('quick debrief', () => {
  it('offers flown only once the flight is past', () => {
    expect(quickDecisions(true)).toEqual(['flown', 'cancelled', 'monitoring']);
    expect(quickDecisions(false)).toEqual(['cancelled', 'monitoring']);
    const before = quickDebriefHtml(state({ isPast: false }));
    expect(before).not.toContain('data-decision="flown"');
    expect(before).toContain('data-decision="cancelled"');
    expect(before).toContain('data-decision="monitoring"');
    expect(before).not.toContain('data-testid="quick-debrief-open"');
    expect(quickDebriefHtml(state())).toContain('data-decision="flown"');
  });

  it('cancelled shows the reasons and the note', () => {
    const html = quickDebriefHtml(state({ debrief: debrief({ decision: 'cancelled', reasons: ['WIND'] }) }));
    expect(html).toContain('class="debrief-chip active" data-reason="WIND"');
    expect(html).toContain('data-testid="debrief-note"');
  });

  it('flown links to the questions still open in the briefing', () => {
    const html = quickDebriefHtml(state({ debrief: debrief(), questionsOpen: 2 }));
    expect(html).toContain('href="/briefing.html?flight=f#debrief"');
    expect(html).toContain('Questions in the briefing: 2 to answer');
    expect(html).not.toContain('data-testid="debrief-reason"');
  });

  it('never says go/no-go or verdict', () => {
    for (const isPast of [true, false]) {
      const html = quickDebriefHtml(state({ isPast })).toLowerCase();
      expect(html).not.toContain('no-go');
      expect(html).not.toContain('verdict');
    }
  });
});

function stubHost(noteValue: string) {
  const listeners: Record<string, (ev: Event) => void> = {};
  const host = {
    innerHTML: '',
    addEventListener: (type: string, fn: (ev: Event) => void) => { listeners[type] = fn; },
    removeEventListener: () => {},
    querySelector: (sel: string) => (sel === '.debrief-note' ? { value: noteValue } : null),
  };
  const click = (dataset: Record<string, string>, cls = '') => {
    const button = { dataset, classList: { contains: (c: string) => c === cls } };
    listeners.click({ target: { closest: () => button }, stopPropagation: () => {} } as unknown as Event);
  };
  return { host: host as unknown as HTMLElement, click };
}

const flush = () => new Promise((r) => setTimeout(r, 0));

describe('quick debrief saves', () => {
  it('a reason tap before departure stores a cancelled debrief; closing reports the save', async () => {
    vi.mocked(saveDebrief).mockResolvedValue(debrief({ decision: 'cancelled', reasons: ['ICE'] }));
    const onClose = vi.fn();
    const { host, click } = stubHost('');
    mountQuickDebrief(host, { flightId: 'f', isPast: false, debrief: null, questionsOpen: 0 }, onClose);
    click({ reason: 'ICE' });
    await flush();
    expect(vi.mocked(saveDebrief).mock.calls.at(-1)?.[1]).toEqual(
      { decision: 'cancelled', reasons: ['ICE'], note: null, form: 'questions' });
    click({}, 'debrief-quick-close');
    expect(onClose).toHaveBeenCalledWith(true);
  });

  it('a note on an old-form flown debrief keeps its outcomes', async () => {
    const legacy = debrief({ form: 'legacy', outcomes: { ICE: 'worse' } });
    vi.mocked(saveDebrief).mockResolvedValue(legacy);
    const { host, click } = stubHost('bumpy');
    mountQuickDebrief(host, { flightId: 'f', isPast: true, debrief: legacy, questionsOpen: 0 }, vi.fn());
    click({}, 'debrief-note-save');
    await flush();
    expect(vi.mocked(saveDebrief).mock.calls.at(-1)?.[1]).toEqual(
      { decision: 'flown', reasons: [], outcomes: { ICE: 'worse' }, note: 'bumpy', form: 'legacy' });
  });

  it('Done saves a note typed but not saved, then closes', async () => {
    const stored = debrief({ decision: 'monitoring', note: null });
    vi.mocked(saveDebrief).mockResolvedValue(debrief({ decision: 'monitoring', note: 'watching only' }));
    const onClose = vi.fn();
    const { host, click } = stubHost('  watching only ');
    mountQuickDebrief(host, { flightId: 'f', isPast: true, debrief: stored, questionsOpen: 0 }, onClose);
    vi.mocked(saveDebrief).mockClear();
    click({}, 'debrief-quick-close');
    await flush();
    expect(vi.mocked(saveDebrief).mock.calls.at(-1)?.[1]).toEqual(
      { decision: 'monitoring', reasons: [], note: 'watching only', form: 'questions' });
    expect(onClose).toHaveBeenCalledWith(true);
  });

  it('Done keeps the panel open when saving the note fails', async () => {
    vi.mocked(saveDebrief).mockRejectedValueOnce(new Error('offline'));
    const onClose = vi.fn();
    const { host, click } = stubHost('icy');
    mountQuickDebrief(host, { flightId: 'f', isPast: false, debrief: debrief({ decision: 'cancelled', reasons: ['ICE'] }), questionsOpen: 0 }, onClose);
    click({}, 'debrief-quick-close');
    await flush();
    expect(onClose).not.toHaveBeenCalled();
    expect(host.innerHTML).toContain('data-testid="debrief-error"');
  });

  it('an unsaved note needs a stored decision and a change', () => {
    expect(hasUnsavedNote('x', null)).toBe(false);
    expect(hasUnsavedNote('x', debrief({ note: 'x' }))).toBe(false);
    expect(hasUnsavedNote(null, debrief({ note: null }))).toBe(false);
    expect(hasUnsavedNote('y', debrief({ note: 'x' }))).toBe(true);
    expect(hasUnsavedNote(null, debrief({ note: 'x' }))).toBe(true);
  });

  it('closing without a save does not reload', () => {
    const onClose = vi.fn();
    const { host, click } = stubHost('');
    mountQuickDebrief(host, { flightId: 'f', isPast: true, debrief: null, questionsOpen: 0 }, onClose);
    click({}, 'debrief-quick-close');
    expect(onClose).toHaveBeenCalledWith(false);
  });
});
