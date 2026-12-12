/** Tokens adapter — user-facing API token management for MCP access. */

import { formatApiErrorDetail } from '../utils';

export interface TokenListItem {
  id: number;
  name: string;
  created_at: string;
  last_used_at: string | null;
  /** null: never expires (tokens created before expiry was introduced). */
  expires_at: string | null;
  /** Issued to a connected app (e.g. Claude) rather than created here. */
  connected_app: boolean;
}

export interface TokenCreateResponse {
  id: number;
  name: string;
  token: string;
  created_at: string;
  expires_at: string | null;
}

export async function fetchTokens(): Promise<TokenListItem[]> {
  const resp = await fetch('/api/tokens');
  if (!resp.ok) return [];
  return resp.json();
}

export async function createToken(name: string): Promise<TokenCreateResponse> {
  const resp = await fetch('/api/tokens', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: 'Failed to create token' }));
    throw new Error(formatApiErrorDetail(body.detail) || 'Failed to create token');
  }
  return resp.json();
}

export async function revokeToken(tokenId: number): Promise<void> {
  const resp = await fetch(`/api/tokens/${tokenId}`, { method: 'DELETE' });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: 'Failed to revoke token' }));
    throw new Error(formatApiErrorDetail(body.detail) || 'Failed to revoke token');
  }
}

/** "12 Dec 2027", "Expired", "Never" for a token without an expiry, or "Unknown" for an unreadable date. */
export function tokenExpiryLabel(expiresAt: string | null, locale: string, now: Date = new Date()): string {
  if (!expiresAt) return 'Never';
  const expires = new Date(expiresAt);
  if (Number.isNaN(expires.getTime())) return 'Unknown';
  if (expires.getTime() <= now.getTime()) return 'Expired';
  return expires.toLocaleDateString(locale, { day: 'numeric', month: 'short', year: 'numeric' });
}
