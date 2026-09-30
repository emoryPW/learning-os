import { randomBytes } from 'node:crypto';
import { mkdtempSync, realpathSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { defineConfig, devices } from '@playwright/test';

const PORT = Number(process.env.E2E_PORT ?? 8799);
const BASE_URL = `http://127.0.0.1:${PORT}`;

// One random login key per run. It is created here, in the main process, before any worker starts, and lives in
// process.env so every worker (which re-reads this file) and the web server inherit the same value.
process.env.E2E_LOGIN_KEY ??= randomBytes(32).toString('base64url');

// The server's data directory is made here too, for the same reason: e2e-server.sh uses it (and removes it when the
// server stops), and specs point the CLI at it (LEARNING_OS_DATA_DIR) to mint login tickets. Only the process that
// made it registers the clean-up, which also covers runs that never start the server (`--list`, a failed start).
if (!process.env.E2E_DATA_DIR) {
  const dir = mkdtempSync(join(realpathSync(tmpdir()), 'learning-os-e2e.'));
  process.env.E2E_DATA_DIR = dir;
  process.once('exit', () => rmSync(dir, { recursive: true, force: true }));
}

/**
 * E2E runs against the real backend (fresh temp data dir, see ../scripts/e2e-server.sh) serving the
 * built frontend from frontend/dist, same origin. Build first: `npm run build && npm run test:e2e`.
 * Uses the system Google Chrome (channel 'chrome'); no browser download is needed.
 * The server is started with a random login key (E2E_LOGIN_KEY); e2e/fixtures.ts logs each browser context in with it.
 * One worker and one shared server: logging out ends EVERY session of that server, so a spec that logs out must not
 * rely on a session another test made (each test logs in for itself).
 */
export default defineConfig({
  testDir: './e2e',
  outputDir: './test-results',
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [['list']],
  use: {
    baseURL: BASE_URL,
    channel: 'chrome',
    headless: true,
    colorScheme: 'light',
    locale: 'zh-CN',
    trace: 'retain-on-failure',
  },
  projects: [
    { name: 'desktop', use: { ...devices['Desktop Chrome'], channel: 'chrome' } },
    {
      name: 'mobile-375',
      use: { ...devices['Desktop Chrome'], channel: 'chrome', viewport: { width: 375, height: 740 }, hasTouch: true },
    },
  ],
  webServer: {
    command: 'bash ../scripts/e2e-server.sh',
    url: `${BASE_URL}/api/v1/health`,
    reuseExistingServer: false,
    env: { E2E_LOGIN_KEY: process.env.E2E_LOGIN_KEY, E2E_DATA_DIR: process.env.E2E_DATA_DIR },
    timeout: 120_000,
    gracefulShutdown: { signal: 'SIGTERM', timeout: 5_000 },
    stdout: 'pipe',
    stderr: 'pipe',
  },
});
