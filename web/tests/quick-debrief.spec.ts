/** Quick debrief on the flights list (#1062): the row's button opens an
 *  inline panel; before departure it offers cancelled / monitor only, after
 *  it flown too; each tap saves and closing after a save reloads the list. */

import { test, expect, type Page } from '@playwright/test';
import { stubEmptyArchive } from './archive-stub';

const FUTURE = new Date(Date.now() + 5 * 86400_000).toISOString().slice(0, 10);
const RECENT = new Date(Date.now() - 1 * 86400_000).toISOString().slice(0, 10);

const flight = (id: string, date: string, section: string) => ({
  id, user_id: 'u1', profile_id: null, aircraft_id: null, aircraft: null,
  route_name: `zzaa_zzbb_${id}`, waypoints: ['ZZAA', 'ZZBB'],
  departure_time: `${date}T09:00:00+00:00`, alt_departure_time: null,
  target_date: date, target_time_utc: 9,
  cruise_altitude_ft: 8000, flight_ceiling_ft: 18000, flight_duration_hours: 1.5,
  private: false, auto_refresh: false, auto_refresh_hour: null,
  section, role: 'owner', latest_briefing: null, debrief: null, questions_open: 0,
  created_at: '2026-04-20T10:00:00+00:00',
});

/** Load the list and wait for its last data-driven re-render (the debrief
 *  stats), so a panel opened afterwards is not replaced under the test. */
async function openList(page: Page) {
  const stats = page.waitForResponse(/\/api\/debriefs\/stats/);
  await page.goto('/');
  await stats;
}

async function stubPage(page: Page, flights: ReturnType<typeof flight>[]) {
  await page.route('**/auth/me', route => route.fulfill({
    json: { id: 'u1', email: 't@e.com', name: 'T', approved: true, is_admin: false, setup_completed: true },
  }));
  await page.route('**/api/user/profiles', route => route.fulfill({ json: [] }));
  await page.route('**/api/aircraft', route => route.fulfill({ json: [] }));
  await page.route('**/api/user/preferences', route => route.fulfill({ json: {} }));
  await page.route('**/api/refresh/active', route => route.fulfill({ json: [] }));
  // `?window_days=…`: the glob must allow a query, or the call reaches the dev
  // server and its late answer re-renders the list, dropping an open panel.
  await page.route('**/api/debriefs/stats*', route => route.fulfill({ json: null }));
  await page.route('**/api/trips', route => route.fulfill({ json: [] }));
  await stubEmptyArchive(page);
  let listCalls = 0;
  await page.route(/\/api\/flights(\?.*)?$/, route => {
    if (route.request().method() !== 'GET') return route.fallback();
    listCalls += 1;
    route.fulfill({ json: flights, headers: { 'X-Past-Total': '0' } });
  });
  const saved: Record<string, unknown>[] = [];
  await page.route('**/api/flights/*/debrief', route => {
    const body = route.request().postDataJSON() as Record<string, unknown>;
    saved.push(body);
    route.fulfill({ json: {
      flight_id: 'x', reasons: [], outcomes: {}, note: null, form: 'questions',
      created_at: '2026-12-08T10:00:00+00:00', updated_at: '2026-12-08T10:00:00+00:00', ...body,
    } });
  });
  return { saved, listCalls: () => listCalls };
}

test('before departure: cancelled with a reason, no flown option, reloads on Done', async ({ page }) => {
  const stub = await stubPage(page, [flight('f1', FUTURE, 'future')]);
  await openList(page);
  const card = page.locator('.flight-card[data-id="f1"]');
  await card.getByTestId('flight-debrief-btn').click();
  const panel = card.getByTestId('quick-debrief');
  await expect(panel).toBeVisible();
  await expect(panel.getByTestId('debrief-flown')).toHaveCount(0);
  await panel.getByTestId('debrief-cancelled').click();
  await expect(panel.getByTestId('debrief-reason').first()).toBeVisible();
  await panel.locator('[data-reason="ICE"]').click();
  await expect(panel.locator('[data-reason="ICE"]')).toHaveClass(/active/);
  expect(stub.saved.at(-1)).toMatchObject({ decision: 'cancelled', reasons: ['ICE'], form: 'questions' });
  const before = stub.listCalls();
  await panel.getByTestId('quick-debrief-close').click();
  await expect.poll(() => stub.listCalls()).toBeGreaterThan(before);
});

test('recent flight: monitor only saves with the note field shown', async ({ page }) => {
  const stub = await stubPage(page, [flight('f2', RECENT, 'recent')]);
  await openList(page);
  const card = page.locator('.flight-card[data-id="f2"]');
  await card.getByTestId('flight-debrief-btn').click();
  const panel = card.getByTestId('quick-debrief');
  await expect(panel.getByTestId('debrief-flown')).toBeVisible();
  await panel.getByTestId('debrief-monitoring').click();
  await expect(panel.getByTestId('debrief-monitoring-note')).toBeVisible();
  await expect(panel.getByTestId('debrief-note')).toBeVisible();
  expect(stub.saved.at(-1)).toMatchObject({ decision: 'monitoring', reasons: [] });
  await expect(panel.getByTestId('quick-debrief-open')).toHaveAttribute('href', '/briefing.html?flight=f2#debrief');
});
