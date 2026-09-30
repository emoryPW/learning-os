/** Verify a locally started instance; screenshots are written only to the caller's temporary directory.
 *  It logs in first (the app refuses everything else), with the key read from <data>/login_key. */
import assert from 'node:assert/strict';
import { mkdir, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { chromium } from '@playwright/test';

const [baseURL, mode, out, dataArg] = process.argv.slice(2);
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(baseURL ?? '') || !['fresh', 'demo'].includes(mode) || !out) {
  throw new Error(
    'Usage: node scripts/verify-local.mjs http://127.0.0.1:PORT fresh|demo OUTPUT_DIR [DATA_DIR]\n' +
      "DATA_DIR is the server's data directory (the one holding login_key); default: LEARNING_OS_DATA_DIR" +
      ' (plus /demo in demo mode, as the server does).',
  );
}
const envData = process.env.LEARNING_OS_DATA_DIR;
const dataDir = dataArg ?? (envData ? (mode === 'demo' ? join(envData, 'demo') : envData) : undefined);
if (!dataDir) {
  throw new Error('No data directory: pass DATA_DIR as the fourth argument or set LEARNING_OS_DATA_DIR (the file login_key is read from it).');
}
let loginKey;
try {
  loginKey = (await readFile(join(dataDir, 'login_key'), 'utf8')).trim();
} catch (error) {
  throw new Error(`Cannot read ${join(dataDir, 'login_key')}: start the server once so that it creates it (${error.code ?? error.message}).`);
}
await mkdir(out, { recursive: true });
const browser = await chromium.launch({ channel: 'chrome', headless: true });
try {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: 'zh-CN' });
  // Log in before anything is evaluated: the session cookie lands in this browser context (never printed).
  const login = await context.request.post(`${baseURL}/api/v1/session/login`, {
    data: { key: loginKey },
    headers: { Origin: baseURL },
  });
  assert.equal(login.status(), 200, `login failed: HTTP ${login.status()} ${(await login.text()).slice(0, 200)}`);
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.goto(baseURL);
  const session = await page.evaluate(() => fetch('/api/v1/session').then((res) => res.json()));
  assert.equal(session.authenticated, true, 'the browser context is logged in');
  assert.equal(session.demo, mode === 'demo');
  if (mode === 'fresh') {
    assert.equal(session.initialized, false);
    await page.getByRole('button', { name: '生成计划', exact: true }).waitFor();
    const records = await page.evaluate(() => fetch('/api/v1/records').then((res) => res.json()));
    assert.deepEqual(records.items, []);
    await page.screenshot({ path: join(out, 'fresh-setup.png') });
    console.log('Fresh installation: no plan, no fabricated actual records; setup page visible.');
  } else {
    assert.equal(session.initialized, true);
    await page.getByTestId('demo-banner').waitFor();
    const records = await page.evaluate(() => fetch('/api/v1/records').then((res) => res.json()));
    assert.ok(records.items.length > 0);
    assert.ok(records.items.every((record) => record.note === '演示数据'));
    for (const viewport of [{ width: 1280, height: 900 }, { width: 375, height: 812 }]) {
      await page.setViewportSize(viewport);
      for (const theme of ['light', 'dark']) {
        for (const [name, path, ready] of [
          ['today', '/', '[data-testid="now-card"]'],
          ['week', '/week', '.wk-grid'],
          ['effort', '/effort', '.effort-heat-grid'],
          ['ai', '/ai', '.ai-prompt'],
        ]) {
          await page.goto(baseURL + path);
          await page.locator(ready).waitFor();
          await page.evaluate((value) => document.documentElement.setAttribute('data-theme', value), theme);
          assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth), false, `${name} overflows at ${viewport.width}`);
          await page.screenshot({ path: join(out, `${name}-${viewport.width}-${theme}.png`) });
        }
      }
    }
    console.log(`Demo: ${records.items.length} recent records, explicit demo labels, 16 responsive screenshots saved.`);
  }
  assert.deepEqual(errors, [], 'No unhandled browser errors');
} finally {
  await browser.close();
}
