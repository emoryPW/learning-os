import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import { createQueryClient } from './api/hooks';
import { resetClientState } from './api/client';

interface SessionBody {
  authenticated: boolean;
  csrf_token: string | null;
  timezone: string | null;
  demo: boolean;
  app_version: string;
  plan_version: number | null;
  initialized: boolean | null;
}

const SESSION: SessionBody = {
  authenticated: true,
  app_version: '0.1.0',
  csrf_token: 't',
  timezone: 'America/Chicago',
  demo: false,
  plan_version: 12,
  initialized: true,
};

function stubSession(body: SessionBody | (() => Response)) {
  const fetchSpy = vi.fn(async (url: string) => {
    if (url === '/api/v1/session') {
      return typeof body === 'function' ? body() : new Response(JSON.stringify(body), { status: 200 });
    }
    return new Response('{}', { status: 404 });
  });
  vi.stubGlobal('fetch', fetchSpy);
  return fetchSpy;
}

function renderApp(path = '/') {
  const client = createQueryClient();
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <App />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  resetClientState();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('App shell', () => {
  it('shows the four navigation items in order', async () => {
    stubSession(SESSION);
    renderApp();
    const nav = await screen.findByRole('navigation', { name: '主导航' });
    const links = within(nav).getAllByRole('link');
    expect(links.map((l) => l.textContent)).toEqual(['今日', '周计划', 'Effort 统计', 'AI 协作与设置']);
    expect(links.map((l) => l.getAttribute('href'))).toEqual(['/', '/week', '/effort', '/ai']);
    expect(within(nav).getByRole('link', { name: '今日' })).toHaveAttribute('aria-current', 'page');
  });

  it.each([
    ['/', '今日'],
    ['/week', '周计划'],
    ['/effort', 'Effort 统计'],
    ['/ai', 'AI 协作与设置'],
  ])('route %s renders the %s heading', async (path, heading) => {
    stubSession(SESSION);
    renderApp(path);
    expect(await screen.findByRole('heading', { level: 1, name: heading })).toBeInTheDocument();
    expect(document.title).toBe(`${heading} · Learning OS`);
  });

  it('navigates between pages', async () => {
    stubSession(SESSION);
    const user = userEvent.setup();
    renderApp();
    await user.click(await screen.findByRole('link', { name: '周计划' }));
    expect(await screen.findByRole('heading', { level: 1, name: '周计划' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '周计划' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: '今日' })).not.toHaveAttribute('aria-current');
  });

  it('shows a way home for unknown routes', async () => {
    stubSession(SESSION);
    renderApp('/nope');
    expect(await screen.findByText('没有找到这个页面')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '回到今日' })).toHaveAttribute('href', '/');
  });

  it('shows the plan version once the session is loaded', async () => {
    stubSession(SESSION);
    renderApp();
    expect(await screen.findByTestId('plan-version')).toHaveTextContent('计划版本 v12');
    expect(screen.queryByTestId('demo-banner')).toBeNull();
  });

  it('shows a permanent demo banner in demo mode', async () => {
    stubSession({ ...SESSION, demo: true });
    renderApp();
    const banner = await screen.findByTestId('demo-banner');
    expect(banner).toHaveTextContent('演示模式');
    expect(banner).toHaveTextContent('隔离');
  });

  it('hides the version badge before the plan is initialized', async () => {
    const spy = stubSession({ ...SESSION, initialized: false, plan_version: 0 });
    renderApp();
    await vi.waitFor(() => expect(spy).toHaveBeenCalled());
    await screen.findByRole('heading', { level: 1, name: '今日' });
    expect(screen.queryByTestId('plan-version')).toBeNull();
  });

  it('explains what to do when the backend is unreachable', async () => {
    stubSession(
      () =>
        new Response(
          JSON.stringify({ error: { code: 'internal_error', message: '服务暂时不可用。', hint: '请稍后重试。', details: null } }),
          { status: 500 },
        ),
    );
    renderApp();
    // Page queries can fail independently; assert the shell's session error, not whichever alert arrives first.
    const alert = await screen.findByRole('alert', { name: '无法读取应用状态' }, { timeout: 4000 });
    expect(alert).toHaveTextContent('无法读取应用状态');
    expect(alert).toHaveTextContent('服务暂时不可用。');
    expect(alert).toHaveTextContent('请稍后重试。');
  });
});

describe('login gate', () => {
  it('shows the login screen to a visitor: no app shell, and GET /session is the only request', async () => {
    const spy = stubSession({ ...SESSION, authenticated: false, csrf_token: null, timezone: null, plan_version: null, initialized: null });
    renderApp('/week');
    expect(await screen.findByRole('heading', { level: 1, name: '需要登录' })).toBeInTheDocument();
    expect(screen.queryByRole('navigation', { name: '主导航' })).toBeNull();
    expect(screen.queryByTestId('plan-version')).toBeNull();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(spy.mock.calls.map(([url]) => url)).toEqual(['/api/v1/session']);
  });

  it('shows 演示模式 on the login screen of the demo instance', async () => {
    stubSession({ ...SESSION, authenticated: false, demo: true, csrf_token: null, timezone: null, plan_version: null, initialized: null });
    renderApp();
    expect(await screen.findByRole('heading', { level: 1, name: '需要登录' })).toBeInTheDocument();
    expect(screen.getByText('演示模式')).toBeInTheDocument();
  });

  it('falls back to the login screen when a page request reports login_required', async () => {
    const spy = vi.fn(async (url: string) => {
      if (url === '/api/v1/session') return new Response(JSON.stringify(SESSION), { status: 200 });
      return new Response(
        JSON.stringify({ error: { code: 'login_required', message: '需要先登录。', hint: '请运行 make open。', details: null } }),
        { status: 401 },
      );
    });
    vi.stubGlobal('fetch', spy);
    renderApp();
    expect(await screen.findByRole('heading', { level: 1, name: '需要登录' })).toBeInTheDocument();
    expect(screen.queryByRole('navigation', { name: '主导航' })).toBeNull();
  });
});

describe('theme toggle', () => {
  it('switches theme on click, stores only a preference, and cycles back to system', async () => {
    stubSession(SESSION);
    const user = userEvent.setup();
    renderApp();
    const toggle = await screen.findByRole('button', { name: /切换主题/ });
    expect(toggle).toHaveAccessibleName('切换主题，当前：跟随系统');
    expect(document.documentElement.hasAttribute('data-theme')).toBe(false);

    await user.click(toggle);
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
    expect(window.localStorage.getItem('lo_theme')).toBe('dark');
    expect(toggle).toHaveAccessibleName('切换主题，当前：深色');

    await user.click(toggle);
    expect(document.documentElement.getAttribute('data-theme')).toBe('light');
    expect(window.localStorage.getItem('lo_theme')).toBe('light');

    await user.click(toggle);
    expect(document.documentElement.hasAttribute('data-theme')).toBe(false);
    expect(window.localStorage.getItem('lo_theme')).toBeNull();
  });

  it('restores a saved preference on load', async () => {
    stubSession(SESSION);
    window.localStorage.setItem('lo_theme', 'dark');
    renderApp();
    expect(await screen.findByRole('button', { name: /切换主题/ })).toHaveAccessibleName('切换主题，当前：深色');
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
  });
});
