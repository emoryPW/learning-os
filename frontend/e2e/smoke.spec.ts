import type { Page } from '@playwright/test';
import { expect, test } from './fixtures';

const NAV = [
  { name: '今日', path: '/' },
  { name: '周计划', path: '/week' },
  { name: 'Effort 统计', path: '/effort' },
  { name: 'AI 协作与设置', path: '/ai' },
] as const;

function trackPageErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('console', (m) => {
    if (m.type() === 'error') errors.push(m.text());
  });
  return errors;
}

test('app loads and shows the four navigation items', async ({ page }) => {
  const errors = trackPageErrors(page);
  await page.goto('/');
  await expect(page).toHaveTitle(/Learning OS/);
  const nav = page.getByRole('navigation', { name: '主导航' });
  for (const item of NAV) await expect(nav.getByRole('link', { name: item.name })).toBeVisible();
  await expect(page.getByRole('heading', { level: 1, name: '今日' })).toBeVisible();
  expect(errors).toEqual([]);
});

test('navigation switches pages and marks the current one', async ({ page }) => {
  await page.goto('/');
  const nav = page.getByRole('navigation', { name: '主导航' });
  for (const item of NAV) {
    await nav.getByRole('link', { name: item.name }).click();
    await expect(page.getByRole('heading', { level: 1, name: item.name })).toBeVisible();
    await expect(page).toHaveURL(new RegExp(`${item.path === '/' ? '/$' : item.path}$`));
    await expect(nav.getByRole('link', { name: item.name })).toHaveAttribute('aria-current', 'page');
  }
});

test('deep links survive a reload (SPA fallback on the same origin)', async ({ page }) => {
  await page.goto('/week');
  await expect(page.getByRole('heading', { level: 1, name: '周计划' })).toBeVisible();
  await page.reload();
  await expect(page.getByRole('heading', { level: 1, name: '周计划' })).toBeVisible();
});

test('the session is a real login: HttpOnly session cookie, readable CSRF cookie, and no secret reachable from script', async ({ page }) => {
  await page.goto('/');
  const res = await page.request.get('/api/v1/session');
  expect(res.ok()).toBe(true);
  expect(await res.json()).toMatchObject({ authenticated: true, initialized: expect.any(Boolean) });
  const cookies = await page.context().cookies();
  const session = cookies.find((c) => c.name.startsWith('lo_session_'));
  expect(session, 'lo_session_<port> cookie').toBeDefined();
  expect(session).toMatchObject({ httpOnly: true, sameSite: 'Strict', path: '/' });
  expect(cookies.find((c) => c.name === 'lo_csrf')).toMatchObject({ httpOnly: false, sameSite: 'Strict' });
  // Page script can read the CSRF cookie but never the session cookie.
  const visible = await page.evaluate(() => document.cookie);
  expect(visible).toContain('lo_csrf=');
  expect(visible).not.toContain('lo_session_');
});

test('theme toggle changes the theme, persists across reload, and cycles back to system', async ({ page }) => {
  await page.goto('/');
  const html = page.locator('html');
  const toggle = page.getByRole('button', { name: /切换主题/ });
  await expect(html).not.toHaveAttribute('data-theme', /.+/);

  const bgBefore = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  await toggle.click();
  await expect(html).toHaveAttribute('data-theme', 'dark');
  const bgDark = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  expect(bgDark).not.toBe(bgBefore);

  await page.reload();
  await expect(html).toHaveAttribute('data-theme', 'dark');

  await toggle.click();
  await expect(html).toHaveAttribute('data-theme', 'light');
  await toggle.click();
  await expect(html).not.toHaveAttribute('data-theme', /.+/);
  expect(await page.evaluate(() => window.localStorage.getItem('lo_theme'))).toBeNull();
});

test('layout has no horizontal scroll at phone width', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 740 });
  await page.goto('/');
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
  const nav = page.getByRole('navigation', { name: '主导航' });
  const box = await nav.boundingBox();
  expect(box).not.toBeNull();
  expect((box?.y ?? 0) + (box?.height ?? 0)).toBeGreaterThan(700);
});
