import { availableParallelism } from 'node:os';
import { defineConfig } from '@playwright/test';

// E2E_PORT=8010 runs the suite against this checkout's own server on that port.
// Without it, a server already on :8000 is reused, and from a worktree that is
// usually main's devserver: the tests then say nothing about the branch.
const port = process.env.E2E_PORT || '8000';

export default defineConfig({
  testDir: './tests',
  testMatch: '*.spec.ts',
  // Schedule tests, not files: a spec file's tests are independent (each gets
  // its own page and route mocks), and one long file on one worker otherwise
  // sets the wall time while the other workers sit idle.
  fullyParallel: true,
  // Locally the default (half the cores, 9 on an 18-core Mac) is past the knee:
  // from Playwright 1.65 (Chromium 159) 9 workers time out across the suite
  // while 6 run clean in the same wall time. On CI's 4 vCPUs the default would be 2.
  // Locally, never above the default either, so smaller machines keep half their cores.
  workers: process.env.CI ? 4 : Math.min(6, Math.max(1, Math.floor(availableParallelism() / 2))),
  timeout: 30_000,
  retries: 0,
  use: {
    baseURL: `http://localhost:${port}`,
    headless: true,
  },
  projects: [
    { name: 'chromium', use: { browserName: 'chromium' } },
  ],
  webServer: {
    // Call the venv's uvicorn directly rather than activating first: the
    // command runs under /bin/sh, which is dash on Ubuntu, where `source` is
    // not a builtin (`source: not found`, exit 127). Invoking the entrypoint
    // needs no activation and behaves the same on macOS and CI.
    command: `cd .. && venv/bin/uvicorn weatherbrief.api.app:app --port ${port}`,
    url: `http://localhost:${port}`,
    reuseExistingServer: !process.env.E2E_PORT,
  },
});
