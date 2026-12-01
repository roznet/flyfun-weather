/** Past finder chips → archive query (#1032). The server filters and counts;
 *  this pins the mapping and the chip list every client must mirror. */

import { describe, it, expect } from 'vitest';
import {
  aircraftRowVisible, archiveParams, chipVisible, EMPTY_PAST_FILTER, HAZARD_CHIPS, OUTCOME_CHIPS,
  pastFilterActive, toggleAircraft, toggleValue,
} from '../../ts/helpers/past-archive';

describe('archiveParams', () => {
  it('sends only the limit for an empty filter', () => {
    expect(archiveParams(EMPTY_PAST_FILTER, { limit: 20, offset: 0 }).toString()).toBe('limit=20');
  });

  it('maps search, chips, source, outcome and hide', () => {
    const p = archiveParams(
      { q: ' LFAT ', tags: ['ICE', 'TS'], source: 'reported', outcomes: ['flown'], hideInactive: true, aircraft: '7' },
      { limit: 20, offset: 40 },
    );
    expect(Object.fromEntries(p)).toEqual({
      q: 'LFAT', tags: 'ICE,TS', source: 'reported', outcome: 'flown',
      hide: 'cancelled,monitoring', aircraft: '7', limit: '20', offset: '40',
    });
  });
});

describe('chip helpers', () => {
  it('toggles a value in place', () => {
    expect(toggleValue(['ICE'], 'TS')).toEqual(['ICE', 'TS']);
    expect(toggleValue(['ICE', 'TS'], 'ICE')).toEqual(['TS']);
  });

  it('knows when the past list is narrowed', () => {
    expect(pastFilterActive(EMPTY_PAST_FILTER)).toBe(false);
    expect(pastFilterActive({ ...EMPTY_PAST_FILTER, hideInactive: true })).toBe(true);
    expect(pastFilterActive({ ...EMPTY_PAST_FILTER, q: '  ' })).toBe(false);
    expect(pastFilterActive({ ...EMPTY_PAST_FILTER, aircraft: 'none' })).toBe(true);
  });

  it('hides a chip counted 0 unless it is on (#1055)', () => {
    expect(chipVisible(false, 0)).toBe(false);
    expect(chipVisible(true, 0)).toBe(true);
    expect(chipVisible(false, 3)).toBe(true);
    expect(chipVisible(false, undefined)).toBe(true);
  });

  it('selects one aircraft at a time and shows the row for 2+ aircraft', () => {
    expect(toggleAircraft(null, '7')).toBe('7');
    expect(toggleAircraft('7', '9')).toBe('9');
    expect(toggleAircraft('9', '9')).toBeNull();
    expect(aircraftRowVisible(null, 1)).toBe(false);
    expect(aircraftRowVisible(null, 2)).toBe(true);
    expect(aircraftRowVisible('7', 1)).toBe(true);
  });

  it('keeps the chip order shared with iOS and Android', () => {
    // Same order on all three clients (#1032): change one, change them all.
    expect(HAZARD_CHIPS.map(c => c.tag)).toEqual(['ICE', 'TS', 'IMC', 'WIND', 'TURB', 'FRZ', 'VIS']);
    expect(OUTCOME_CHIPS.map(c => c.key)).toEqual(['flown', 'cancelled', 'monitoring', 'debriefed', 'differs']);
  });
});
