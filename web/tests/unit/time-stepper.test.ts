import { describe, expect, it } from 'vitest';
import { slotOnDate, stepSlot, type TimeAxis, type TimeSlot } from '../../ts/components/time-stepper';
import { utcDayOptionLabel, utcRunLabel, utcTimeLabel } from '../../ts/utils/utc-format';

const H = 3_600_000;
const at = (iso: string): number => new Date(iso).getTime();
const NA = { tag: 'not forecast', reason: 'n/a' };

/** A forecast-like grid: 06/12/18Z, the 18th missing 12Z, the 19th not fetched. */
function axis(): TimeAxis {
  const hours: Record<string, number[]> = {
    '2026-12-17': [6, 12, 18],
    '2026-12-18': [6, 18],
    '2026-12-19': [],
    '2026-12-20': [6, 12],
  };
  return {
    dates: Object.keys(hours).map((date) => ({
      date, label: date, unavailable: hours[date].length === 0 ? NA : undefined,
    })),
    slotsFor(date: string): TimeSlot[] {
      return [6, 12, 18].map((h) => ({
        at: at(`${date}T00:00:00Z`) + h * H,
        label: `${h}Z`,
        unavailable: hours[date].includes(h) ? undefined : NA,
      }));
    },
  };
}

describe('stepSlot', () => {
  it('steps within a day', () => {
    expect(stepSlot(axis(), at('2026-12-17T06:00:00Z'), 1)).toBe(at('2026-12-17T12:00:00Z'));
    expect(stepSlot(axis(), at('2026-12-17T12:00:00Z'), -1)).toBe(at('2026-12-17T06:00:00Z'));
  });

  it('crosses midnight both ways', () => {
    expect(stepSlot(axis(), at('2026-12-17T18:00:00Z'), 1)).toBe(at('2026-12-18T06:00:00Z'));
    expect(stepSlot(axis(), at('2026-12-18T06:00:00Z'), -1)).toBe(at('2026-12-17T18:00:00Z'));
  });

  it('skips unavailable slots and unavailable days', () => {
    expect(stepSlot(axis(), at('2026-12-18T06:00:00Z'), 1)).toBe(at('2026-12-18T18:00:00Z'));
    expect(stepSlot(axis(), at('2026-12-18T18:00:00Z'), 1)).toBe(at('2026-12-20T06:00:00Z'));
    expect(stepSlot(axis(), at('2026-12-20T06:00:00Z'), -1)).toBe(at('2026-12-18T18:00:00Z'));
  });

  it('stops at both ends', () => {
    expect(stepSlot(axis(), at('2026-12-17T06:00:00Z'), -1)).toBeNull();
    expect(stepSlot(axis(), at('2026-12-20T12:00:00Z'), 1)).toBeNull();
  });

  it('steps from an instant that is not a slot', () => {
    expect(stepSlot(axis(), at('2026-12-17T09:00:00Z'), 1)).toBe(at('2026-12-17T12:00:00Z'));
    expect(stepSlot(axis(), at('2026-12-17T09:00:00Z'), -1)).toBe(at('2026-12-17T06:00:00Z'));
  });
});

describe('slotOnDate', () => {
  it('keeps the hour when the new date offers it', () => {
    expect(slotOnDate(axis(), '2026-12-20', at('2026-12-17T12:00:00Z'))).toBe(at('2026-12-20T12:00:00Z'));
  });

  it('takes the nearest offered hour, ties to the earlier', () => {
    expect(slotOnDate(axis(), '2026-12-18', at('2026-12-17T12:00:00Z'))).toBe(at('2026-12-18T06:00:00Z'));
    expect(slotOnDate(axis(), '2026-12-20', at('2026-12-17T18:00:00Z'))).toBe(at('2026-12-20T12:00:00Z'));
  });

  it('is null for an unavailable or unknown date', () => {
    expect(slotOnDate(axis(), '2026-12-19', at('2026-12-17T12:00:00Z'))).toBeNull();
    expect(slotOnDate(axis(), '2027-01-01', at('2026-12-17T12:00:00Z'))).toBeNull();
  });
});

describe('utc-format', () => {
  const now = new Date('2026-12-17T10:00:00Z');
  it('labels days, times and runs in UTC', () => {
    expect(utcDayOptionLabel(new Date('2026-12-19T00:00:00Z'), now)).toBe('Sat 19 Dec');
    expect(utcDayOptionLabel(new Date('2027-01-02T00:00:00Z'), now)).toBe('Sat 2 Jan 2027');
    expect(utcTimeLabel(new Date('2026-12-17T06:00:00Z'))).toBe('06Z');
    expect(utcTimeLabel(new Date('2026-12-17T06:30:00Z'))).toBe('06:30Z');
    expect(utcRunLabel(new Date('2026-04-24T12:00:00Z'), now)).toBe('24 Apr 12Z');
    expect(utcRunLabel(new Date('2025-04-24T12:00:00Z'), now)).toBe('24 Apr 2025 12Z');
  });
});
