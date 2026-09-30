import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { expect, test as base } from '@playwright/test';

const BACKEND_DIR = fileURLToPath(new URL('../../backend', import.meta.url));

/** The login key playwright.config.ts generated for this run and e2e-server.sh wrote to the server's data dir. */
export function e2eLoginKey(): string {
  const key = process.env.E2E_LOGIN_KEY;
  if (!key) throw new Error('E2E_LOGIN_KEY 未设置：请通过 playwright.config.ts 运行端到端测试（npm run test:e2e）。');
  return key;
}

/** The server's data directory (made by playwright.config.ts, used and removed by e2e-server.sh). */
export function e2eDataDir(): string {
  const dir = process.env.E2E_DATA_DIR;
  if (!dir) throw new Error('E2E_DATA_DIR 未设置：请通过 playwright.config.ts 运行端到端测试（npm run test:e2e）。');
  return dir;
}

/** The origin the app is served from, as the browser sends it in `Origin`. */
export function originOf(baseURL: string | undefined): string {
  return new URL(baseURL ?? 'http://127.0.0.1:8799').origin;
}

/**
 * A fresh single-use login link for the e2e server, made the way `make open` makes it: the CLI reads the data dir's
 * server secret, first proves (`--verify`) that the server on that port holds it, and prints
 * `http://127.0.0.1:<port>/#login=<ticket>`. Valid for about 90 seconds and for one login.
 */
export function mintLoginLink(baseURL: string | undefined): string {
  const port = new URL(baseURL ?? 'http://127.0.0.1:8799').port;
  const link = execFileSync(
    `${BACKEND_DIR}/.venv/bin/python`,
    ['-m', 'app.cli', 'login-url', '--verify', '--port', port],
    {
      cwd: BACKEND_DIR,
      env: { PATH: process.env.PATH ?? '/usr/bin:/bin', LEARNING_OS_DATA_DIR: e2eDataDir() },
      encoding: 'utf8',
      timeout: 30_000,
    },
  ).trim();
  expect(link, 'login-url prints exactly one line').toMatch(/^http:\/\/127\.0\.0\.1:\d+\/#login=t1\.[^\s]+$/);
  return link;
}

/** The ticket part of a link from mintLoginLink. */
export function ticketOf(link: string): string {
  return new URL(link).hash.slice('#login='.length);
}

/** `test` whose browser context is already logged in (HttpOnly session cookie set by the real login endpoint). */
export const test = base.extend<{ loggedIn: void }>({
  loggedIn: [
    async ({ context, baseURL }, use) => {
      const res = await context.request.post('/api/v1/session/login', {
        data: { key: e2eLoginKey() },
        headers: { Origin: originOf(baseURL) },
      });
      expect(res.status(), await res.text()).toBe(200);
      await use();
    },
    { auto: true },
  ],
});

export { expect };
