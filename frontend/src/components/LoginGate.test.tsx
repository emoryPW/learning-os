import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { StrictMode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { resetClientState } from '../api/client';
import { qk } from '../api/hooks';
import { apiError, json, LOGGED_IN, stubApi } from '../test/session';
import { LoginGate } from './LoginGate';

const KEY = 'k9Xr2-LmQ8_vT4nBzY7cPq1WsD6eHfGa';
// The shape `make open` puts in the link: t1.<expires>.<nonce>.<signature>, dots included.
const TICKET = 't1.1793321941.aJAZqn6WW-yodhmkfelGvw.GoTr8Yq0P_kU5m2cVbXn1ZsLdE7wQhAfJ9tBiOyCxNg';

function renderGate(props: { demo?: boolean; strict?: boolean } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const gate = (
    <QueryClientProvider client={client}>
      <LoginGate demo={props.demo ?? false} />
    </QueryClientProvider>
  );
  render(props.strict ? <StrictMode>{gate}</StrictMode> : gate);
  return client;
}

function parsedBody(init: RequestInit | undefined): unknown {
  return JSON.parse(String(init?.body));
}

function loginCalls(spy: ReturnType<typeof stubApi>['spy']) {
  return spy.mock.calls.filter(([url]) => url === '/api/v1/session/login');
}

const consoleSpies: ReturnType<typeof vi.spyOn>[] = [];

beforeEach(() => {
  resetClientState();
  for (const level of ['log', 'info', 'warn', 'error', 'debug'] as const) {
    consoleSpies.push(vi.spyOn(console, level).mockImplementation(() => undefined));
  }
});

afterEach(() => {
  consoleSpies.length = 0;
  window.history.replaceState(null, '', '/');
  window.sessionStorage.clear();
  vi.unstubAllGlobals();
});

function expectKeyNowhere(secret: string = KEY) {
  expect(window.location.href).not.toContain(secret);
  expect(JSON.stringify({ ...window.localStorage })).not.toContain(secret);
  expect(JSON.stringify({ ...window.sessionStorage })).not.toContain(secret);
  expect(document.body.textContent ?? '').not.toContain(secret);
  for (const spy of consoleSpies) expect(JSON.stringify(spy.mock.calls)).not.toContain(secret);
}

describe('LoginGate form', () => {
  it('explains why and how, focuses the key field and sends nothing before the user submits', () => {
    const { spy } = stubApi({});
    renderGate();
    expect(screen.getByRole('heading', { level: 1, name: '需要登录' })).toBeInTheDocument();
    expect(screen.getByText(/本机其他程序也能访问这个端口/)).toBeInTheDocument();
    expect(screen.getByText('make open')).toBeInTheDocument();
    expect(screen.getByText('login_key')).toBeInTheDocument();
    expect(screen.getByText(/只能用一次、约 90 秒内有效/)).toBeInTheDocument();
    expect(screen.getByText(/再运行一次 make open 得到新链接/)).toBeInTheDocument();
    expect(screen.getByText(/「退出登录」会让所有浏览器一起退出/)).toBeInTheDocument();
    const input = screen.getByLabelText('登录密钥');
    expect(input).toHaveAttribute('type', 'password');
    expect(input).toHaveAttribute('autocomplete', 'off');
    expect(input).toHaveFocus();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(spy).not.toHaveBeenCalled();
  });

  it('posts the trimmed key once, then holds the authenticated session in the cache', async () => {
    const { spy } = stubApi({ 'POST /api/v1/session/login': () => json(200, LOGGED_IN) });
    const client = renderGate();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText('登录密钥'), `  ${KEY}  `);
    await user.click(screen.getByRole('button', { name: /登录/ }));
    await waitFor(() => expect(client.getQueryData(qk.session())).toEqual(LOGGED_IN));
    expect(loginCalls(spy)).toHaveLength(1);
    const [url, init] = loginCalls(spy)[0] ?? [];
    expect(url).toBe('/api/v1/session/login');
    expect(init?.method).toBe('POST');
    expect(init?.credentials).toBe('same-origin');
    expect(parsedBody(init)).toEqual({ key: KEY });
    expect((init?.headers as Record<string, string>)['X-CSRF-Token']).toBeUndefined();
    expectKeyNowhere();
  });

  it('submits with Enter and keeps the button disabled while the request is running', async () => {
    let release: (r: Response) => void = () => undefined;
    const { spy } = stubApi({ 'POST /api/v1/session/login': () => new Promise<Response>((resolve) => (release = resolve)) });
    renderGate();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText('登录密钥'), `${KEY}{Enter}`);
    const button = await screen.findByRole('button', { name: /登录/ });
    await waitFor(() => expect(button).toBeDisabled());
    await user.click(button);
    expect(loginCalls(spy)).toHaveLength(1);
    release(json(200, LOGGED_IN));
    await waitFor(() => expect(button).toBeEnabled());
  });

  it('asks for a key instead of sending an empty one', async () => {
    const { spy } = stubApi({});
    renderGate();
    await userEvent.setup().click(screen.getByRole('button', { name: /登录/ }));
    expect(screen.getByText(/请先输入登录密钥/)).toBeInTheDocument();
    expect(spy).not.toHaveBeenCalled();
  });

  it('shows the server message and hint for a wrong key, clears the field and returns focus to it', async () => {
    stubApi({
      'POST /api/v1/session/login': () =>
        apiError(401, 'invalid_login_key', '登录密钥不正确。', '运行 make open 会直接打开已登录的页面。'),
    });
    renderGate();
    const user = userEvent.setup();
    const input = screen.getByLabelText('登录密钥');
    await user.type(input, KEY);
    await user.click(screen.getByRole('button', { name: /登录/ }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('登录密钥不正确。');
    expect(alert).toHaveTextContent('运行 make open 会直接打开已登录的页面。');
    expect(input).toHaveValue('');
    await waitFor(() => expect(input).toHaveFocus());
    expectKeyNowhere();
  });

  it('shows the wait time for a throttled login without locking the form: only wrong keys are refused', async () => {
    stubApi({
      'POST /api/v1/session/login': () =>
        apiError(429, 'login_throttled', '登录密钥连续输错 5 次，暂时不再受理错误的尝试，请 1 秒后再试。', '正确的密钥不受限制。', {
          retry_after_seconds: 1,
        }),
    });
    renderGate();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText('登录密钥'), KEY);
    await user.click(screen.getByRole('button', { name: /登录/ }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('暂时不再受理错误的尝试，请 1 秒后再试');
    expect(screen.getByText(/约 1 秒内不再受理错误的密钥/)).toBeInTheDocument();
    expect(screen.getByText(/正确的登录密钥或新的登录链接不受影响/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /登录/ })).toBeEnabled();
    await waitFor(() => expect(screen.queryByText(/不再受理错误的密钥/)).toBeNull(), { timeout: 3000 });
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  });

  it('lets the correct key log in while the countdown of a lock is still running', async () => {
    let answers = 0;
    const { spy } = stubApi({
      'POST /api/v1/session/login': () =>
        ++answers === 1
          ? apiError(429, 'login_throttled', '暂时不再受理错误的尝试。', null, { retry_after_seconds: 30 })
          : json(200, LOGGED_IN),
    });
    const client = renderGate();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText('登录密钥'), 'wrong-wrong-wrong-wrong');
    await user.click(screen.getByRole('button', { name: /登录/ }));
    expect(await screen.findByText(/约 30 秒内不再受理错误的密钥/)).toBeInTheDocument();
    await user.type(screen.getByLabelText('登录密钥'), KEY);
    await user.click(screen.getByRole('button', { name: /登录/ }));
    await waitFor(() => expect(client.getQueryData(qk.session())).toEqual(LOGGED_IN));
    expect(loginCalls(spy)).toHaveLength(2);
    expect(parsedBody(loginCalls(spy)[1]?.[1])).toEqual({ key: KEY });
  });

  it.each([
    ['login_ticket_expired', '这个登录链接已过期（一次性链接只有 90 秒有效）。'],
    ['login_ticket_used', '这个登录链接已经用过了（一次性链接只能登录一次）。'],
  ])('shows the server message and hint for %s, and offers the form again', async (code, message) => {
    const hint = '请在终端再运行一次 make open 获得新的登录链接。';
    stubApi({ 'POST /api/v1/session/login': () => apiError(401, code, message, hint) });
    renderGate();
    const user = userEvent.setup();
    const input = screen.getByLabelText('登录密钥');
    await user.type(input, TICKET);
    await user.click(screen.getByRole('button', { name: /登录/ }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('登录链接不能再用了');
    expect(alert).toHaveTextContent(message);
    expect(alert).toHaveTextContent(hint);
    expect(alert).toHaveTextContent(code);
    expect(input).toHaveValue('');
    expect(screen.getByRole('button', { name: /登录/ })).toBeEnabled();
    expectKeyNowhere(TICKET);
  });

  it('keeps a spent-ticket message when a lock countdown that was running ends', async () => {
    let answers = 0;
    stubApi({
      'POST /api/v1/session/login': () =>
        ++answers === 1
          ? apiError(429, 'login_throttled', '暂时不再受理错误的尝试。', null, { retry_after_seconds: 1 })
          : apiError(401, 'login_ticket_used', '这个登录链接已经用过了。', '请再运行一次 make open。'),
    });
    renderGate();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText('登录密钥'), KEY);
    await user.click(screen.getByRole('button', { name: /登录/ }));
    await screen.findByText(/约 1 秒内不再受理错误的密钥/);
    await user.type(screen.getByLabelText('登录密钥'), TICKET);
    await user.click(screen.getByRole('button', { name: /登录/ }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('这个登录链接已经用过了。'));
    await waitFor(() => expect(screen.queryByText(/不再受理错误的密钥/)).toBeNull(), { timeout: 3000 });
    expect(screen.getByRole('alert')).toHaveTextContent('这个登录链接已经用过了。');
  });

  it('accepts a ticket pasted with surrounding whitespace, as it does the permanent key', async () => {
    const { spy } = stubApi({ 'POST /api/v1/session/login': () => json(200, LOGGED_IN) });
    const client = renderGate();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText('登录密钥'), `  ${TICKET}  `);
    await user.click(screen.getByRole('button', { name: /登录/ }));
    await waitFor(() => expect(client.getQueryData(qk.session())).toEqual(LOGGED_IN));
    expect(parsedBody(loginCalls(spy)[0]?.[1])).toEqual({ key: TICKET });
    expectKeyNowhere(TICKET);
  });

  it('says what to do when the server cannot be reached', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')));
    renderGate();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText('登录密钥'), KEY);
    await user.click(screen.getByRole('button', { name: /登录/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent('无法连接到本地服务');
  });

  it('marks the demo instance', () => {
    stubApi({});
    renderGate({ demo: true });
    expect(screen.getByText('演示模式')).toBeInTheDocument();
  });

  it('does not say 演示模式 for the real instance', () => {
    stubApi({});
    renderGate({ demo: false });
    expect(screen.queryByText('演示模式')).toBeNull();
  });
});

describe('LoginGate #login= link', () => {
  it('logs in with the key from the address, then removes the fragment without a reload', async () => {
    window.history.replaceState(null, '', `/week?x=1#login=${KEY}`);
    const { spy } = stubApi({ 'POST /api/v1/session/login': () => json(200, LOGGED_IN) });
    const client = renderGate();
    await waitFor(() => expect(client.getQueryData(qk.session())).toEqual(LOGGED_IN));
    expect(loginCalls(spy)).toHaveLength(1);
    expect(parsedBody(loginCalls(spy)[0]?.[1])).toEqual({ key: KEY });
    expect(window.location.hash).toBe('');
    expect(window.location.pathname + window.location.search).toBe('/week?x=1');
    expectKeyNowhere();
  });

  it('removes the fragment even when the key is wrong, and offers the form with the server message', async () => {
    window.history.replaceState(null, '', `/#login=${KEY}`);
    stubApi({ 'POST /api/v1/session/login': () => apiError(401, 'invalid_login_key', '登录密钥不正确。', '请重试。') });
    renderGate();
    expect(await screen.findByRole('alert')).toHaveTextContent('登录密钥不正确。');
    expect(window.location.hash).toBe('');
    expect(screen.getByLabelText('登录密钥')).toHaveValue('');
    expectKeyNowhere();
  });

  it('logs in with a single-use ticket from the address (it contains dots), then removes the fragment', async () => {
    window.history.replaceState(null, '', `/#login=${TICKET}`);
    const { spy } = stubApi({ 'POST /api/v1/session/login': () => json(200, LOGGED_IN) });
    const client = renderGate();
    await waitFor(() => expect(client.getQueryData(qk.session())).toEqual(LOGGED_IN));
    expect(loginCalls(spy)).toHaveLength(1);
    expect(parsedBody(loginCalls(spy)[0]?.[1])).toEqual({ key: TICKET });
    expect(window.location.hash).toBe('');
    expectKeyNowhere(TICKET);
  });

  it('says a link that was already used (or expired) is spent, removes it from the address and offers the form', async () => {
    window.history.replaceState(null, '', `/#login=${TICKET}`);
    const message = '这个登录链接已经用过了（一次性链接只能登录一次）。';
    const hint = '请在终端再运行一次 make open 获得新的登录链接。';
    stubApi({ 'POST /api/v1/session/login': () => apiError(401, 'login_ticket_used', message, hint) });
    renderGate();
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(message);
    expect(alert).toHaveTextContent(hint);
    expect(window.location.hash).toBe('');
    expect(screen.getByLabelText('登录密钥')).toHaveValue('');
    expect(screen.getByRole('button', { name: /登录/ })).toBeEnabled();
    expectKeyNowhere(TICKET);
  });

  it('uses a link pasted into this tab later: a fragment-only change does not reload the page', async () => {
    const { spy } = stubApi({ 'POST /api/v1/session/login': () => json(200, LOGGED_IN) });
    const client = renderGate();
    expect(spy).not.toHaveBeenCalled();
    window.location.hash = `login=${TICKET}`;
    await waitFor(() => expect(client.getQueryData(qk.session())).toEqual(LOGGED_IN));
    expect(loginCalls(spy)).toHaveLength(1);
    expect(parsedBody(loginCalls(spy)[0]?.[1])).toEqual({ key: TICKET });
    expect(window.location.hash).toBe('');
    expectKeyNowhere(TICKET);
  });

  it('ignores a later fragment change that is not a login link', async () => {
    const { spy } = stubApi({});
    renderGate();
    window.location.hash = 'section';
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(spy).not.toHaveBeenCalled();
    expect(window.location.hash).toBe('#section');
  });

  it('trims whitespace around a value in the address', async () => {
    window.history.replaceState(null, '', `/#login=%20${TICKET}%20`);
    const { spy } = stubApi({ 'POST /api/v1/session/login': () => json(200, LOGGED_IN) });
    const client = renderGate();
    await waitFor(() => expect(client.getQueryData(qk.session())).toEqual(LOGGED_IN));
    expect(parsedBody(loginCalls(spy)[0]?.[1])).toEqual({ key: TICKET });
  });

  it('says it is using the link while the request runs', async () => {
    window.history.replaceState(null, '', `/#login=${TICKET}`);
    let release: (r: Response) => void = () => undefined;
    stubApi({ 'POST /api/v1/session/login': () => new Promise<Response>((resolve) => (release = resolve)) });
    renderGate();
    expect(await screen.findByText('正在使用地址里的登录链接登录……')).toBeInTheDocument();
    release(json(200, LOGGED_IN));
    await waitFor(() => expect(screen.queryByText(/正在使用地址里的登录链接/)).toBeNull());
  });

  it('consumes the link exactly once under StrictMode double effects', async () => {
    window.history.replaceState(null, '', `/#login=${KEY}`);
    const { spy } = stubApi({ 'POST /api/v1/session/login': () => json(200, LOGGED_IN) });
    const client = renderGate({ strict: true });
    await waitFor(() => expect(client.getQueryData(qk.session())).toEqual(LOGGED_IN));
    expect(loginCalls(spy)).toHaveLength(1);
  });

  it('leaves other fragments alone and does not log in', () => {
    window.history.replaceState(null, '', '/#section');
    const { spy } = stubApi({});
    renderGate();
    expect(window.location.hash).toBe('#section');
    expect(spy).not.toHaveBeenCalled();
  });

  it('ignores an empty #login= fragment', () => {
    window.history.replaceState(null, '', '/#login=');
    const { spy } = stubApi({});
    renderGate();
    expect(spy).not.toHaveBeenCalled();
    expect(window.location.hash).toBe('');
  });
});
