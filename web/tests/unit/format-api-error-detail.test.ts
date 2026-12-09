import { describe, expect, it } from 'vitest';
import { formatApiErrorDetail } from '../../ts/utils';

describe('formatApiErrorDetail', () => {
  it('joins 422 validation messages without the pydantic prefix', () => {
    const detail = [
      { msg: "Value error, Token name must not contain '<', '>' or control characters" },
      { msg: 'Field required' },
    ];
    expect(formatApiErrorDetail(detail)).toBe(
      "Token name must not contain '<', '>' or control characters; Field required",
    );
  });

  it('passes a plain string detail through', () => {
    expect(formatApiErrorDetail('Too many tokens')).toBe('Too many tokens');
  });

  it('returns empty for anything else', () => {
    expect(formatApiErrorDetail(undefined)).toBe('');
    expect(formatApiErrorDetail([{}])).toBe('');
  });
});
