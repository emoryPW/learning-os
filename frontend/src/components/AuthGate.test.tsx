import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createQueryClient, qk, useApiQuery, useLogout } from '../api';
import { resetClientState } from '../api/client';
import { apiError, json, LOGGED_IN, LOGGED_OUT, stubApi } from '../test/session';
import { AuthGate } from './AuthGate';

interface Plan {
  title: string;
}

/** A page stand-in: shows a plan title fetched from the API and can log out. */
function Probe() {
  const plan = useApiQuery<Plan>(['plan', 'probe'], '/plan/probe');
  const logout = useLogout();
  return (
    <div>
      <p data-testid="plan-title">{plan.data?.title ?? '…'}</p>
      <button type="button" onClick={() => logout.mutate()}>
        退出登录
      </button>
    </div>
  );
}

function renderGate(client: QueryClient = createQueryClient()) {
  render(
    <QueryClientProvider client={client}>
      <AuthGate>
        <Probe />
      </AuthGate>
    </QueryClientProvider>,
  );
  return client;
}

beforeEach(() => {
  resetClientState();
});

afterEach(() => {
  window.history.replaceState(null, '', '/');
  vi.unstubAllGlobals();
});

describe('AuthGate', () => {
  it('shows a spinner and sends only GET /session while the login state is unknown', async () => {
    let release: (r: Response) => void = () => undefined;
    const { calls } = stubApi({ 'GET /api/v1/session': () => new Promise<Response>((resolve) => (release = resolve)) });
    renderGate();
    expect(screen.getByRole('status')).toHaveTextContent('正在检查登录状态');
    expect(screen.queryByTestId('plan-title')).toBeNull();
    expect(calls()).toEqual(['GET /api/v1/session']);
    release(json(200, LOGGED_OUT));
    expect(await screen.findByRole('heading', { name: '需要登录' })).toBeInTheDocument();
    expect(calls()).toEqual(['GET /api/v1/session']);
  });

  it('shows the login screen to a visitor and never requests any data or leaks any', async () => {
    const { calls } = stubApi({
      'GET /api/v1/session': () => json(200, LOGGED_OUT),
      'GET /api/v1/plan/probe': () => json(200, { title: '不该出现的计划' }),
    });
    renderGate();
    expect(await screen.findByRole('heading', { name: '需要登录' })).toBeInTheDocument();
    expect(screen.queryByTestId('plan-title')).toBeNull();
    expect(document.body.textContent).not.toContain('不该出现的计划');
    expect(calls()).toEqual(['GET /api/v1/session']);
  });

  it('marks a demo instance on the login screen', async () => {
    stubApi({ 'GET /api/v1/session': () => json(200, { ...LOGGED_OUT, demo: true }) });
    renderGate();
    expect(await screen.findByText('演示模式')).toBeInTheDocument();
  });

  it('renders the app and requests data once the session is authenticated', async () => {
    const { calls } = stubApi({
      'GET /api/v1/session': () => json(200, LOGGED_IN),
      'GET /api/v1/plan/probe': () => json(200, { title: '周一计划' }),
    });
    renderGate();
    await waitFor(() => expect(screen.getByTestId('plan-title')).toHaveTextContent('周一计划'));
    expect(calls()).toContain('GET /api/v1/plan/probe');
    expect(screen.queryByRole('heading', { name: '需要登录' })).toBeNull();
  });

  it('goes from the login form to the app after a successful login', async () => {
    const { calls } = stubApi({
      'GET /api/v1/session': () => json(200, LOGGED_OUT),
      'POST /api/v1/session/login': () => json(200, LOGGED_IN),
      'GET /api/v1/plan/probe': () => json(200, { title: '登录后的计划' }),
    });
    renderGate();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText('登录密钥'), 'some-key-value-1234567890');
    expect(calls()).not.toContain('GET /api/v1/plan/probe');
    await user.click(screen.getByRole('button', { name: /登录/ }));
    await waitFor(() => expect(screen.getByTestId('plan-title')).toHaveTextContent('登录后的计划'));
  });

  it('returns to the login screen and empties the cache when any request reports login_required', async () => {
    const client = createQueryClient();
    const { calls } = stubApi({
      'GET /api/v1/session': () => json(200, LOGGED_IN),
      'GET /api/v1/plan/probe': () =>
        apiError(401, 'login_required', '需要先登录。', '请运行 make open。'),
    });
    renderGate(client);
    expect(await screen.findByRole('heading', { name: '需要登录' })).toBeInTheDocument();
    expect(screen.queryByTestId('plan-title')).toBeNull();
    expect(client.getQueryData(['plan', 'probe'])).toBeUndefined();
    expect(client.getQueryData(qk.session())).toMatchObject({ authenticated: false, csrf_token: null, timezone: null });
    // the login screen asks for nothing more: no session refetch loop, no data request
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(calls().filter((c) => c === 'GET /api/v1/plan/probe')).toHaveLength(1);
  });

  it('keeps the demo flag when the session is lost', async () => {
    stubApi({
      'GET /api/v1/session': () => json(200, { ...LOGGED_IN, demo: true }),
      'GET /api/v1/plan/probe': () => apiError(401, 'login_required', '需要先登录。'),
    });
    renderGate();
    expect(await screen.findByRole('heading', { name: '需要登录' })).toBeInTheDocument();
    expect(screen.getByText('演示模式')).toBeInTheDocument();
  });

  it('logs out from inside the app: cookies cleared server side, login screen shown, data forgotten', async () => {
    document.cookie = 'lo_csrf=csrf.tok; path=/';
    const client = createQueryClient();
    const { spy } = stubApi({
      'GET /api/v1/session': () => json(200, LOGGED_IN),
      'GET /api/v1/plan/probe': () => json(200, { title: '周一计划' }),
      'POST /api/v1/session/logout': () => json(200, LOGGED_OUT),
    });
    renderGate(client);
    await waitFor(() => expect(screen.getByTestId('plan-title')).toHaveTextContent('周一计划'));
    await userEvent.setup().click(screen.getByRole('button', { name: '退出登录' }));
    expect(await screen.findByRole('heading', { name: '需要登录' })).toBeInTheDocument();
    const logoutCall = spy.mock.calls.find(([url]) => url === '/api/v1/session/logout');
    expect((logoutCall?.[1]?.headers as Record<string, string>)['X-CSRF-Token']).toBe('csrf.tok');
    expect(client.getQueryData(['plan', 'probe'])).toBeUndefined();
  });

  it('explains an unreachable backend and offers a retry instead of a blank page', async () => {
    stubApi({ 'GET /api/v1/session': () => apiError(500, 'internal_error', '服务暂时不可用。', '请稍后重试。') });
    const client = createQueryClient();
    client.setDefaultOptions({ queries: { retry: false } });
    renderGate(client);
    const alert = await screen.findByRole('alert', { name: '无法读取应用状态' });
    expect(alert).toHaveTextContent('服务暂时不可用。');
    expect(screen.getByRole('button', { name: '重试' })).toBeInTheDocument();
    expect(screen.queryByTestId('plan-title')).toBeNull();
  });

  it('drops a stale #login= fragment from the address when already logged in, without using it', async () => {
    window.history.replaceState(null, '', '/#login=old-key-value-1234567890');
    const { calls } = stubApi({
      'GET /api/v1/session': () => json(200, LOGGED_IN),
      'GET /api/v1/plan/probe': () => json(200, { title: '周一计划' }),
    });
    renderGate();
    await waitFor(() => expect(screen.getByTestId('plan-title')).toBeInTheDocument());
    await waitFor(() => expect(window.location.hash).toBe(''));
    expect(calls()).not.toContain('POST /api/v1/session/login');
  });
});
