/** Tests for the settings page's API token expiry label. */

import { describe, it, expect } from 'vitest';
import { tokenExpiryLabel } from '../../ts/adapters/tokens-adapter';

const NOW = new Date('2026-12-12T10:00:00Z');

describe('tokenExpiryLabel', () => {
  it('shows Unknown for an unreadable date, not Never', () => {
    expect(tokenExpiryLabel('not-a-date', 'en-GB', NOW)).toBe('Unknown');
  });

  it('shows Never for a token without an expiry', () => {
    expect(tokenExpiryLabel(null, 'en-GB', NOW)).toBe('Never');
  });

  it('shows Expired once the date has passed', () => {
    expect(tokenExpiryLabel('2026-12-01T00:00:00+00:00', 'en-GB', NOW)).toBe('Expired');
  });

  it('shows the date of a live token', () => {
    expect(tokenExpiryLabel('2027-12-12T10:00:00+00:00', 'en-GB', NOW)).toBe('12 Dec 2027');
  });
});
