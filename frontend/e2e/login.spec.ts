import { expect, request as playwrightRequest, test } from '@playwright/test';
import { addDays, weekStart } from '../src/lib/time';
import { e2eLoginKey, mintLoginLink, originOf, ticketOf } from './fixtures';

// These tests deliberately use the plain Playwright `test`: every browser context starts WITHOUT a session.

/** Makes sure the server holds real plan data, so "no plan data leaks" is a meaningful assertion. */
async function ensurePlanData(baseURL: string | undefined): Promise<void> {
  const api = await playwrightRequest.newContext({ baseURL });
  try {
    const origin = originOf(baseURL);
    const login = await api.post('/api/v1/session/login', { data: { key: e2eLoginKey() }, headers: { Origin: origin } });
    expect(login.status()).toBe(200);
    const session = (await login.json()) as { csrf_token: string };
    const today = (await (await api.get('/api/v1/today')).json()) as { date: string; initialized: boolean };
    if (!today.initialized) {
      const init = await api.post('/api/v1/plan/init', {
        data: { start_date: weekStart(addDays(today.date, -14)) },
        headers: { Origin: origin, 'X-CSRF-Token': session.csrf_token },
      });
      expect(init.status(), await init.text()).toBeLessThan(300);
    }
  } finally {
    await api.dispose();
  }
}

const LOGIN_HEADING = { level: 1, name: '需要登录' } as const;

test('a visitor without a session sees only the login screen: no shell, no plan data, one API call', async ({ page, baseURL }) => {
  await ensurePlanData(baseURL);
  const apiCalls: string[] = [];
  page.on('request', (r) => {
    const url = new URL(r.url());
    if (url.pathname.startsWith('/api/')) apiCalls.push(`${r.method()} ${url.pathname}`);
  });
  await page.goto('/week');
  await expect(page.getByRole('heading', LOGIN_HEADING)).toBeVisible();
  await expect(page.getByLabel('登录密钥')).toBeFocused();
  await expect(page.getByRole('navigation', { name: '主导航' })).toHaveCount(0);
  const html = await page.content();
  for (const planText of ['独立编码', 'MPCS', 'Databases', 'Intermediate Python', '现在做什么', '计划版本']) {
    expect(html, planText).not.toContain(planText);
  }
  expect(apiCalls).toEqual(['GET /api/v1/session']);
  // The API itself refuses the same anonymous browser.
  const today = await page.request.get('/api/v1/today');
  expect(today.status()).toBe(401);
  expect(await today.json()).toMatchObject({ error: { code: 'login_required' } });
});

test('opening the permanent-key link logs in and removes the key from the address bar', async ({ page, context }) => {
  const key = e2eLoginKey();
  await page.goto(`/#login=${key}`);
  await expect(page.getByRole('navigation', { name: '主导航' })).toBeVisible();
  await expect(page.getByRole('heading', LOGIN_HEADING)).toHaveCount(0);
  expect(new URL(page.url()).hash).toBe('');
  expect(page.url()).not.toContain(key);
  const stored = await page.evaluate(() => JSON.stringify({ ...window.localStorage, ...window.sessionStorage }));
  expect(stored).not.toContain(key);
  const cookies = await context.cookies();
  expect(cookies.find((c) => c.name.startsWith('lo_session_'))).toMatchObject({ httpOnly: true, sameSite: 'Strict' });
});

test('a single-use ticket link (as make open prints it) logs in once and its fragment is removed', async ({
  page,
  context,
  baseURL,
}) => {
  const link = mintLoginLink(baseURL);
  const ticket = ticketOf(link);
  expect(ticket).toMatch(/^t1\.\d{10}\.[\w-]{22}\.[\w-]{43}$/);
  await page.goto(link);
  await expect(page.getByRole('navigation', { name: '主导航' })).toBeVisible();
  await expect(page.getByRole('heading', LOGIN_HEADING)).toHaveCount(0);
  expect(new URL(page.url()).hash).toBe('');
  expect(page.url()).not.toContain(ticket);
  const stored = await page.evaluate(() => JSON.stringify({ ...window.localStorage, ...window.sessionStorage }));
  expect(stored).not.toContain(ticket);
  expect(await page.content()).not.toContain(ticket);
  const cookies = await context.cookies();
  expect(cookies.find((c) => c.name.startsWith('lo_session_'))).toMatchObject({ httpOnly: true, sameSite: 'Strict' });
  expect(cookies.map((c) => c.value).join(';')).not.toContain(ticket);
  await page.reload();
  await expect(page.getByRole('navigation', { name: '主导航' })).toBeVisible();
});

test('opening the same ticket link a second time says it was already used and asks for a fresh one', async ({
  browser,
  baseURL,
}) => {
  const link = mintLoginLink(baseURL);
  const ticket = ticketOf(link);
  const first = await browser.newContext({ baseURL });
  const second = await browser.newContext({ baseURL });
  try {
    const firstPage = await first.newPage();
    await firstPage.goto(link);
    await expect(firstPage.getByRole('navigation', { name: '主导航' })).toBeVisible();

    const page = await second.newPage();
    await page.goto(link);
    const alert = page.getByRole('alert');
    await expect(alert).toContainText('登录链接不能再用了');
    await expect(alert).toContainText('已经用过了');
    await expect(alert).toContainText('make open');
    await expect(alert).toContainText('login_ticket_used');
    await expect(page.getByRole('heading', LOGIN_HEADING)).toBeVisible();
    await expect(page.getByRole('navigation', { name: '主导航' })).toHaveCount(0);
    expect(new URL(page.url()).hash).toBe('');
    expect(page.url()).not.toContain(ticket);
    expect((await second.cookies()).some((c) => c.name.startsWith('lo_session_'))).toBe(false);
    expect((await page.request.get('/api/v1/today')).status()).toBe(401);
    // A fresh link still works for the same browser.
    await page.goto(mintLoginLink(baseURL));
    await expect(page.getByRole('navigation', { name: '主导航' })).toBeVisible();
  } finally {
    await first.close();
    await second.close();
  }
});

test('a wrong key shows the server message and keeps the login screen', async ({ page }) => {
  await page.goto('/');
  await page.getByLabel('登录密钥').fill('x'.repeat(40));
  await page.getByRole('button', { name: '登录', exact: true }).click();
  const alert = page.getByRole('alert');
  await expect(alert).toContainText('登录密钥或登录链接不正确');
  await expect(alert).toContainText('make open');
  await expect(page.getByRole('heading', LOGIN_HEADING)).toBeVisible();
  await expect(page.getByRole('navigation', { name: '主导航' })).toHaveCount(0);
  await expect(page.getByLabel('登录密钥')).toHaveValue('');
});

test('a manual login keeps the session across a reload', async ({ page }) => {
  await page.goto('/');
  await page.getByLabel('登录密钥').fill(e2eLoginKey());
  await page.getByRole('button', { name: '登录', exact: true }).click();
  await expect(page.getByRole('navigation', { name: '主导航' })).toBeVisible();
  await page.reload();
  await expect(page.getByRole('navigation', { name: '主导航' })).toBeVisible();
  await expect(page.getByRole('heading', LOGIN_HEADING)).toHaveCount(0);
});

test('a cookie-less client that sets its own Origin and CSRF values is refused on protected routes', async ({ baseURL }) => {
  const forged = await playwrightRequest.newContext({
    baseURL,
    extraHTTPHeaders: {
      Origin: originOf(baseURL),
      'Sec-Fetch-Site': 'same-origin',
      'X-CSRF-Token': 'forged.token',
      Cookie: 'lo_csrf=forged.token',
    },
  });
  try {
    const attempts = [
      await forged.get('/api/v1/backup/export'),
      await forged.post('/api/v1/plan/operations', { data: { operations: [] } }),
      await forged.post('/api/v1/ai/proposals/00000000-0000-4000-8000-000000000000/apply', { data: { confirm: true } }),
      await forged.get('/api/v1/today'),
    ];
    for (const res of attempts) {
      expect(res.status(), res.url()).toBe(401);
      expect(await res.json()).toMatchObject({ error: { code: 'login_required' } });
    }
    const session = await forged.get('/api/v1/session');
    expect(await session.json()).toMatchObject({ authenticated: false, csrf_token: null });
    expect(session.headers()['set-cookie']).toBeUndefined();
  } finally {
    await forged.dispose();
  }
});

test('退出登录 says it signs out every browser, ends this session and shows the login screen', async ({
  page,
  context,
  baseURL,
}) => {
  const login = await context.request.post('/api/v1/session/login', {
    data: { key: e2eLoginKey() },
    headers: { Origin: originOf(baseURL) },
  });
  expect(login.status()).toBe(200);
  await page.goto('/ai?tab=settings');
  const button = page.getByRole('button', { name: '退出登录', exact: true });
  await expect(page.getByText('会让所有浏览器一起退出')).toBeVisible();
  await expect(button).toHaveAccessibleDescription(/所有浏览器/);
  await button.click();
  await expect(page.getByRole('heading', LOGIN_HEADING)).toBeVisible();
  await expect(page.getByRole('navigation', { name: '主导航' })).toHaveCount(0);
  const cookies = await context.cookies();
  expect(cookies.some((c) => c.name.startsWith('lo_session_'))).toBe(false);
  expect((await page.request.get('/api/v1/today')).status()).toBe(401);
  await expect(page.getByText('「退出登录」会让所有浏览器一起退出')).toBeVisible();
});

test('退出登录 also revokes a session cookie copied before it, and every other browser', async ({
  page,
  context,
  browser,
  baseURL,
}) => {
  await page.goto(mintLoginLink(baseURL));
  await expect(page.getByRole('navigation', { name: '主导航' })).toBeVisible();
  const session = (await context.cookies()).find((c) => c.name.startsWith('lo_session_'));
  expect(session).toBeDefined();

  // Another browser, logged in with the key, and a plain HTTP client holding a copy of this browser's cookie.
  const other = await browser.newContext({ baseURL });
  const replay = await playwrightRequest.newContext({
    baseURL,
    extraHTTPHeaders: { Cookie: `${session?.name}=${session?.value}` },
  });
  try {
    const otherLogin = await other.request.post('/api/v1/session/login', {
      data: { key: e2eLoginKey() },
      headers: { Origin: originOf(baseURL) },
    });
    expect(otherLogin.status(), await otherLogin.text()).toBe(200);
    expect((await other.request.get('/api/v1/today')).status()).toBe(200);
    expect((await replay.get('/api/v1/today')).status()).toBe(200);

    await page.goto('/ai?tab=settings');
    await page.getByRole('button', { name: '退出登录', exact: true }).click();
    await expect(page.getByRole('heading', LOGIN_HEADING)).toBeVisible();

    const replayed = await replay.get('/api/v1/today');
    expect(replayed.status()).toBe(401);
    expect(await replayed.json()).toMatchObject({ error: { code: 'login_required' } });
    const elsewhere = await other.request.get('/api/v1/today');
    expect(elsewhere.status()).toBe(401);
    expect(await elsewhere.json()).toMatchObject({ error: { code: 'login_required' } });
    // Logging in again works, and only the new session counts.
    const again = await other.request.post('/api/v1/session/login', {
      data: { key: e2eLoginKey() },
      headers: { Origin: originOf(baseURL) },
    });
    expect(again.status()).toBe(200);
    expect((await other.request.get('/api/v1/today')).status()).toBe(200);
    expect((await replay.get('/api/v1/today')).status()).toBe(401);
  } finally {
    await replay.dispose();
    await other.close();
  }
});
