import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { test, expect, type Page } from '@playwright/test';

// 3D Synoptic view (#1072): the 2D | 3D switch, the lazy chunk, the stamp, and
// the 3D settings in a shared link. Every API is stubbed; the step is the
// server-encoded fixture the decoder's unit test reads. Nothing here needs
// WebGL to pass: without it the view says so and still stamps the step.

const MOCK_USER = {
  id: 'test-user-001', email: 'test@example.com', name: 'Test Pilot', display_name: 'Test Pilot',
  is_admin: false, approved: true, setup_completed: true, synoptic_forecast_map_enabled: true,
};
const INIT = '2026-12-12T00:00:00Z';
const STEP = readFileSync(join(__dirname, 'fixtures', 'atmos3d', 'step.a3d'));
const SNAPSHOT = {
  init_time: INIT, init_time_unix: 1797033600, levels: [925, 850, 700], stride_hours: 3,
  valid_times: [], n_hours: 9, lat_min: 40, lat_max: 55, lon_min: -5, lon_max: 15, n_lat: 2, n_lon: 2,
};
const GRID = { lat: [45, 50], lon: [0, 5] };
const values = [[1, 2], [3, 4]];

async function mockApis(page: Page): Promise<{ steps: string[]; chunk: string[] }> {
  const seen = { steps: [] as string[], chunk: [] as string[] };
  page.on('request', (r) => { if (r.url().includes('/dist/atmos3d.js')) seen.chunk.push(r.url()); });
  await page.route(/tile\.openstreetmap\.org|stadiamaps\.com/, (r) => r.abort());
  await page.route('**/auth/me', (r) => r.fulfill({ json: MOCK_USER }));
  await page.route('**/api/user/preferences', (r) => r.fulfill({ json: { pirep_enabled: false } }));
  await page.route('**/api/messages/status', (r) => r.fulfill({ json: { unseen_count: 0 } }));
  await page.route('**/api/maps/forecast/days*', (r) => r.fulfill({ json: { max_day: 0, days: [] } }));
  await page.route('**/api/maps/forecast?*', (r) => r.fulfill({ json: {
    forecast_time: '2026-12-12T12:00:00+00:00', model_init_times: {}, airports: [],
  } }));
  await page.route('**/api/hewson-map/manifest', (r) => r.fulfill({ json: { models: { ecmwf: [SNAPSHOT] } } }));
  await page.route('**/api/hewson-map/all-metrics?*', (r) => r.fulfill({ json: {
    model: 'ecmwf', init_time: INIT, valid_time: INIT, level: 850, hour: 0, stride_hours: 3, ...GRID,
    missing_metrics: [], metrics: { tfp: values },
  } }));
  await page.route('**/api/hewson-map/fronts?*', (r) => r.fulfill({ json: { fronts: [] } }));
  await page.route('**/api/hewson-map?*', (r) => r.fulfill({ json: {
    model: 'ecmwf', init_time: INIT, valid_time: INIT, level: 850, metric: 'tfp', hour: 0, stride_hours: 3, ...GRID, values,
  } }));
  await page.route('**/api/synoptic-charts/manifest', (r) => r.fulfill({ json: { sources: [] } }));
  await page.route('**/api/atmos3d/manifest*', (r) => r.fulfill({ json: { model: 'ecmwf', runs: [{
    format: 1, model: 'ecmwf', init: INIT, levels: [925, 850, 700],
    steps: [{ hour: 12, valid: '2026-12-12T12:00:00Z', file: 'f012.a3d' }],
  }] } }));
  // Model ground for the relief basemap (#1080): a 2x2 lattice is enough.
  await page.route('**/api/atmos3d/terrain*', (r) => r.fulfill({ json: {
    model: 'ecmwf', init: INIT, step_m: 25, nodata: 255, b64: 'AAgQZA==',
    lattice: { lat0: 45, lon0: 5, dlat: 0.25, dlon: 0.25, n_lat: 2, n_lon: 2 },
  } }));
  await page.route('**/api/atmos3d/step?*', (r) => {
    seen.steps.push(new URL(r.request().url()).searchParams.get('hour') ?? '');
    return r.fulfill({ body: STEP, contentType: 'application/octet-stream' });
  });
  return seen;
}

const param = (url: string, key: string): string | null => new URL(url).searchParams.get(key);

test.describe('Synoptic 3D view', () => {
  // On the relief (the default) the 3D chunk is warmed when idle, so the
  // switch has no pause (#1080); on the tile map it is never loaded.
  test('2D users on the tile map never load the 3D chunk', async ({ page }) => {
    const seen = await mockApis(page);
    await page.goto('/maps.html?tab=synoptic&syn.base=osm');
    await expect(page.locator('#syn-model-picker button[data-model="ecmwf"]')).toBeVisible();
    await expect(page.locator('#syn-metric-picker')).toBeVisible();
    await page.waitForTimeout(2000); // past the idle warm-up's fallback delay
    expect(seen.chunk).toEqual([]);
  });

  test('switching to 3D follows the picker, hides 2D-only controls and links its settings', async ({ page, browser }) => {
    const seen = await mockApis(page);
    await page.goto('/maps.html?tab=synoptic&syn.hour=12');
    await expect(page.locator('#syn-model-picker button[data-model="ecmwf"]')).toBeVisible();
    await page.locator('#syn-mode-picker button[data-mode="3d"]').click();
    await expect(page.locator('.a3d-runinfo')).toContainText('valid Sat 12 Dec 12Z');
    await expect(page.locator('.a3d-runinfo')).toContainText('run Sat 12 Dec 00Z');
    // Run and time are the pickers': no box over the scene.
    await expect(page.locator('.a3d-stamp')).toBeHidden();
    expect(seen.chunk.length).toBe(1);
    expect(seen.steps).toContain('12');
    await expect(page.locator('#syn-metric-picker')).toBeHidden();
    await expect(page.locator('#syn-level-picker')).toBeHidden();
    await expect(page.locator('#syn-time')).toBeVisible();
    await expect(page.locator('#syn-time option:checked')).toHaveText('12Z · +12h');
    await expect(page.locator('#map-container-synoptic')).toBeHidden();
    await expect.poll(() => param(page.url(), 'syn.mode')).toBe('3d');

    await page.locator('.a3d-hud button[data-layer="icing"]').click();
    await page.locator('.a3d-hud select[data-ctl="wind"]').selectOption('300');
    await expect.poll(() => param(page.url(), 'syn.l3d')).toBe('icing');
    expect(param(page.url(), 'syn.wind3d')).toBe('300');

    // A fresh context opens the same 3D view.
    const ctx = await browser.newContext();
    const other = await ctx.newPage();
    await mockApis(other);
    await other.goto(page.url());
    await expect(other.locator('.a3d-runinfo')).toContainText('valid Sat 12 Dec 12Z');
    await expect(other.locator('.a3d-hud button[data-layer="icing"]')).toHaveAttribute('aria-pressed', 'true');
    await expect(other.locator('.a3d-hud select[data-ctl="wind"]')).toHaveValue('300');

    // Back to 2D: the map and its controls return, the 3D settings stay linked.
    await page.locator('#syn-mode-picker button[data-mode="2d"]').click();
    await expect(page.locator('#map-container-synoptic')).toBeVisible();
    await expect(page.locator('#syn-metric-picker')).toBeVisible();
    await expect.poll(() => param(page.url(), 'syn.mode')).toBeNull();
    expect(param(page.url(), 'syn.l3d')).toBe('icing');
  });

  test('opens on the step nearest the browser clock when the run covers it', async ({ page }) => {
    // 13:20Z on the run's day: +13 h rounds to the +12 h step.
    await page.clock.setFixedTime(new Date('2026-12-12T13:20:00Z'));
    await mockApis(page);
    await page.goto('/maps.html?tab=synoptic');
    const time = page.locator('#syn-time');
    await expect(time).toHaveValue('12:00');
    // Following the clock stays out of the URL, like an unpinned init.
    expect(param(page.url(), 'syn.hour')).toBeNull();
    // A linked hour still wins over the clock.
    await page.goto('/maps.html?tab=synoptic&syn.hour=6');
    await expect(time).toHaveValue('06:00');
    // One step at a time, pinned once moved.
    await page.locator('#syn-next').click();
    await expect(time).toHaveValue('09:00');
    await expect.poll(() => param(page.url(), 'syn.hour')).toBe('9');
  });

  test('3D skips +0 h (no rain rate yet): the time starts at the first step after it', async ({ page }) => {
    await mockApis(page);
    await page.goto('/maps.html?tab=synoptic');
    const zero = page.locator('#syn-time option[value="00:00"]');
    await expect(zero).toHaveCount(1);
    await expect(page.locator('#syn-prev')).toBeDisabled();
    await page.locator('#syn-mode-picker button[data-mode="3d"]').click();
    await expect(zero).toHaveCount(0);
    await expect(page.locator('#syn-time')).toHaveValue('03:00');
    await expect(page.locator('#syn-prev')).toBeDisabled();
    await expect.poll(() => param(page.url(), 'syn.hour')).toBe('3');
    await page.locator('#syn-mode-picker button[data-mode="2d"]').click();
    await expect(zero).toHaveCount(1);
  });

  test('a valid time with no 3D step says so instead of borrowing a neighbour', async ({ page }) => {
    await mockApis(page);
    await page.goto('/maps.html?tab=synoptic&syn.mode=3d&syn.hour=15');
    await expect(page.locator('.a3d-msg')).toContainText('No 3D snapshot covers this valid time');
  });

  test('a past flight opens on the last kept 3D run before it left (#1142)', async ({ page }) => {
    await page.clock.setFixedTime(new Date('2026-12-12T13:20:00Z'));
    await mockApis(page);
    const OLD = '2026-12-05T00:00:00Z';
    const ROUTE = JSON.parse(readFileSync(join(__dirname, 'fixtures', 'atmos3d', 'route.json'), 'utf8')).route;
    await page.route('**/api/flights/*/packs/*/route-3d', (r) => r.fulfill({ json: {
      ...ROUTE, departure_time: '2026-12-05T10:00:00Z',
      atmos3d_covered: false, atmos3d_kept_covered: true, atmos3d_note: 'Update the app to open 3D weather for past flights.',
    } }));
    await page.route('**/api/atmos3d/manifest*', (r) => r.fulfill({ json: { model: 'ecmwf', runs: [
      { format: 1, model: 'ecmwf', init: INIT, levels: [925, 850, 700],
        steps: [{ hour: 12, valid: '2026-12-12T12:00:00Z', file: 'f012.a3d' }] },
      { format: 1, model: 'ecmwf', init: OLD, levels: [925, 850, 700], steps: [
        { hour: 0, valid: OLD, file: 'f000.a3d' },
        { hour: 9, valid: '2026-12-05T09:00:00Z', file: 'f009.a3d' },
        { hour: 12, valid: '2026-12-05T12:00:00Z', file: 'f012.a3d' }] },
    ] } }));
    const steps: string[] = [];
    page.on('request', (r) => {
      if (!r.url().includes('/api/atmos3d/step')) return;
      const q = new URL(r.url()).searchParams;
      steps.push(`${q.get('init')} +${q.get('hour')}`);
    });
    await page.goto('/maps.html?tab=synoptic&syn.mode=3d&syn.route=ZZFLIGHT/20261205T080000Z');
    // 10:00Z departure: +9 h (1 h away) of the old run, which the Hewson list no longer has.
    // (The stubbed step file is always the same one, so its own stamp says nothing.)
    await expect.poll(() => steps[0]).toBe(`${OLD} +9`);
    await expect(page.locator('#syn-init-picker option:checked')).toContainText('3D');
    await expect(page.locator('#syn-time')).toHaveValue('09:00');
    // The route chip reads the kept-runs field, not the old one's note.
    await expect(page.locator('.a3d-route')).not.toContainText('Update the app');
    // 2D has no Hewson grids for that run: it says so.
    await page.locator('#syn-mode-picker button[data-mode="2d"]').click();
    await expect(page.locator('#map-info-synoptic')).toContainText('kept for the 3D view only');
    // Dropping the route drops its 3D-only run from the picker.
    await page.locator('#syn-mode-picker button[data-mode="3d"]').click();
    await page.locator('.a3d-route button').click();
    await expect(page.locator('#syn-init-picker option', { hasText: '3D' })).toHaveCount(0);
    await expect(page.locator('#syn-init-picker')).toHaveValue('');
  });

  test('an upcoming flight still opens on the newest run, under "Latest"', async ({ page }) => {
    await page.clock.setFixedTime(new Date('2026-12-12T09:00:00Z'));
    await mockApis(page);
    const ROUTE = JSON.parse(readFileSync(join(__dirname, 'fixtures', 'atmos3d', 'route.json'), 'utf8')).route;
    await page.route('**/api/flights/*/packs/*/route-3d', (r) => r.fulfill({ json: {
      ...ROUTE, departure_time: '2026-12-12T11:00:00Z', atmos3d_covered: true, atmos3d_kept_covered: true, atmos3d_note: null,
    } }));
    await page.goto('/maps.html?tab=synoptic&syn.mode=3d&syn.route=ZZFLIGHT/20261212T080000Z');
    await expect(page.locator('#syn-time')).toHaveValue('12:00');
    await expect(page.locator('#syn-init-picker')).toHaveValue('');
    await expect(page.locator('#syn-init-picker option', { hasText: '3D' })).toHaveCount(0);
  });

  test('model relief basemap: linked, warms 3D when idle, and hands its view to 3D and back (#1080)', async ({ page }) => {
    const seen = await mockApis(page);
    // Relief is the default: a plain link opens on it, and the URL leaves it out.
    await page.goto('/maps.html?tab=synoptic&syn.hour=12');
    await expect(page.locator('#syn-basemap-picker button[data-base="relief"]')).toHaveClass(/active/);
    await expect(page.locator('#syn-basemap-info')).toContainText('model relief');
    await expect(page.locator('#map-container-synoptic .leaflet-reliefGround-pane img')).toHaveCount(1);
    expect(param(page.url(), 'syn.base')).toBeNull();
    // Idle warm-up: the chunk and the step the switch will draw, before any switch.
    await expect.poll(() => seen.chunk.length).toBe(1);
    await expect.poll(() => seen.steps).toContain('12');

    await page.locator('#syn-mode-picker button[data-mode="3d"]').click();
    const root = page.locator('.a3d-root');
    await expect(root).toHaveAttribute('data-handover', /^-?\d+\.\d+,-?\d+\.\d+,\d+$/);
    const [lat, lon, widthKm] = ((await root.getAttribute('data-handover')) ?? '').split(',').map(Number);
    // The map opens on central Europe (48°N 10°E).
    expect(Math.abs(lat - 48)).toBeLessThan(3);
    expect(Math.abs(lon - 10)).toBeLessThan(3);
    expect(widthKm).toBeGreaterThan(300);
    expect(seen.chunk.length).toBe(1);

    await page.locator('#syn-mode-picker button[data-mode="2d"]').click();
    await expect(page.locator('#map-container-synoptic .leaflet-reliefGround-pane img')).toHaveCount(1);
    expect(param(page.url(), 'syn.base')).toBeNull();
  });

  test('the Synoptic tab opens on the relief, never via the tile map', async ({ page }) => {
    await mockApis(page);
    // Any tile image ever added to the Synoptic map, even one torn down since
    // (the Forecast tab's own map is built on load whatever the tab).
    await page.addInitScript(() => {
      const w = window as Window & { synTiles?: number };
      w.synTiles = 0;
      new MutationObserver((ms) => {
        for (const m of ms) {
          for (const n of m.addedNodes) {
            if (n instanceof HTMLElement && n.closest('#map-container-synoptic')
              && (n.matches('img.leaflet-tile') || n.querySelector('img.leaflet-tile'))) w.synTiles! += 1;
          }
        }
      }).observe(document, { childList: true, subtree: true });
    });
    await page.goto('/maps.html?tab=synoptic');
    await expect(page.locator('#map-container-synoptic .leaflet-reliefGround-pane img')).toHaveCount(1);
    await expect(page.locator('#syn-basemap-picker button[data-base="relief"]')).toHaveClass(/active/);
    expect(await page.evaluate(() => (window as Window & { synTiles?: number }).synTiles)).toBe(0);
    // The tile map is still one click away, and linked.
    await page.locator('#syn-basemap-picker button[data-base="osm"]').click();
    await expect.poll(() => param(page.url(), 'syn.base')).toBe('osm');
    await expect(page.locator('#map-container-synoptic .leaflet-reliefGround-pane')).toHaveCount(0);
  });

  test('a link opens the relief at the linked view', async ({ page }) => {
    await mockApis(page);
    await page.goto('/maps.html?tab=synoptic&syn.view=55.00,0.00,5');
    await expect(page.locator('#syn-basemap-picker button[data-base="relief"]')).toHaveClass(/active/);
    await expect(page.locator('#map-container-synoptic .leaflet-reliefGround-pane img')).toHaveCount(1);
    await expect.poll(() => param(page.url(), 'syn.view')).toBe('55.00,0.00,5');
    await page.locator('#syn-basemap-picker button[data-base="osm"]').click();
    await expect.poll(() => param(page.url(), 'syn.base')).toBe('osm');
    await expect(page.locator('#map-container-synoptic .leaflet-reliefGround-pane')).toHaveCount(0);
  });
});
