import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { api, ApiError, buildUrl, getSession, login, logout, onAuthLost, parseErrorBody, request, resetClientState } from './client';

type FetchArgs = [input: string, init: RequestInit];

function jsonResponse(status: number, body: unknown): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function calls(spy: ReturnType<typeof vi.fn>): FetchArgs[] {
  return spy.mock.calls as unknown as FetchArgs[];
}

function headerOf(init: RequestInit, name: string): string | undefined {
  const h = init.headers as Record<string, string> | undefined;
  return h?.[name];
}

let fetchSpy: ReturnType<typeof vi.fn>;

beforeEach(() => {
  resetClientState();
  fetchSpy = vi.fn();
  vi.stubGlobal('fetch', fetchSpy);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('buildUrl', () => {
  it('prefixes /api/v1, drops empty query values and encodes the rest', () => {
    expect(buildUrl('/plan/status')).toBe('/api/v1/plan/status');
    expect(buildUrl('plan/status')).toBe('/api/v1/plan/status');
    expect(buildUrl('/records', { start: '2027-01-04', end: undefined, category: '', n: 0, ok: false, x: null })).toBe(
      '/api/v1/records?start=2027-01-04&n=0&ok=false',
    );
    expect(buildUrl('/effort/summary', { category: 'a b&c' })).toBe('/api/v1/effort/summary?category=a+b%26c');
  });

  it('leaves absolute /api/ paths alone', () => {
    expect(buildUrl('/api/v1/health')).toBe('/api/v1/health');
  });
});

describe('safe requests', () => {
  it('GET is same-origin JSON and sends no CSRF header or body', async () => {
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, { ok: true }));
    const out = await api.get<{ ok: boolean }>('/health', { query: { a: 1 } });
    expect(out).toEqual({ ok: true });
    const [url, init] = calls(fetchSpy)[0] as FetchArgs;
    expect(url).toBe('/api/v1/health?a=1');
    expect(init.method).toBe('GET');
    expect(init.credentials).toBe('same-origin');
    expect(headerOf(init, 'X-CSRF-Token')).toBeUndefined();
    expect(headerOf(init, 'Accept')).toBe('application/json');
    expect(init.body).toBeUndefined();
    expect(fetchSpy).toHaveBeenCalledTimes(1);
  });

  it('returns undefined for 204 and empty bodies', async () => {
    fetchSpy.mockResolvedValueOnce(new Response(null, { status: 204 }));
    await expect(api.get('/x')).resolves.toBeUndefined();
  });
});

describe('unsafe requests and CSRF', () => {
  it.each(['post', 'put', 'patch', 'delete'] as const)('%s sends the lo_csrf cookie as X-CSRF-Token', async (method) => {
    document.cookie = 'lo_csrf=tok123.sig; path=/';
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, { done: true }));
    await api[method]('/things', { a: 1 });
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const [url, init] = calls(fetchSpy)[0] as FetchArgs;
    expect(url).toBe('/api/v1/things');
    expect(init.method).toBe(method.toUpperCase());
    expect(headerOf(init, 'X-CSRF-Token')).toBe('tok123.sig');
    expect(headerOf(init, 'Content-Type')).toBe('application/json');
    expect(init.body).toBe('{"a":1}');
    expect(init.credentials).toBe('same-origin');
  });

  it('preserves raw backup JSON numeric literals and still attaches CSRF', async () => {
    document.cookie = 'lo_csrf=backup.sig; path=/';
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, { ok: true }));
    const jsonText = '{"duration_seconds":3600.0,"weight":1.0,"id":9007199254740993}';
    await request('POST', '/backup/inspect', { jsonText });
    const [url, init] = calls(fetchSpy)[0] as FetchArgs;
    expect(url).toBe('/api/v1/backup/inspect');
    expect(init.body).toBe(jsonText);
    expect(headerOf(init, 'X-CSRF-Token')).toBe('backup.sig');
    expect(headerOf(init, 'Content-Type')).toBe('application/json');
    expect(init.credentials).toBe('same-origin');
  });

  it('rejects ambiguous body options before sending any request', async () => {
    await expect(request('POST', '/backup/restore', { body: {}, jsonText: '{}' })).rejects.toThrow(TypeError);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('calls GET /session once first when the cookie is missing, then sends the issued token', async () => {
    fetchSpy.mockImplementationOnce(async () => {
      document.cookie = 'lo_csrf=fresh.tok; path=/';
      return jsonResponse(200, { authenticated: true, csrf_token: 'fresh.tok', timezone: 'America/Chicago' });
    });
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, { saved: true }));
    await api.post('/plan/undo');
    expect(fetchSpy).toHaveBeenCalledTimes(2);
    const [first, second] = calls(fetchSpy) as [FetchArgs, FetchArgs];
    expect(first[0]).toBe('/api/v1/session');
    expect(first[1].method).toBe('GET');
    expect(second[0]).toBe('/api/v1/plan/undo');
    expect(headerOf(second[1], 'X-CSRF-Token')).toBe('fresh.tok');
    expect(second[1].body).toBeUndefined();
  });

  it('shares one session call between concurrent writes', async () => {
    let sessionCalls = 0;
    fetchSpy.mockImplementation(async (url: string) => {
      if (url === '/api/v1/session') {
        sessionCalls += 1;
        document.cookie = 'lo_csrf=once; path=/';
        return jsonResponse(200, { authenticated: true, csrf_token: 'once' });
      }
      return jsonResponse(200, {});
    });
    await Promise.all([api.post('/a', {}), api.put('/b', {}), api.delete('/c')]);
    expect(sessionCalls).toBe(1);
    expect(fetchSpy).toHaveBeenCalledTimes(4);
  });

  it('falls back to the csrf_token from the session body when the cookie is unreadable', async () => {
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, { authenticated: true, csrf_token: 'body.tok' }));
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, {}));
    await api.post('/x', {});
    const [, second] = calls(fetchSpy) as [FetchArgs, FetchArgs];
    expect(headerOf(second[1], 'X-CSRF-Token')).toBe('body.tok');
  });

  it('never sends the write when the session call fails', async () => {
    fetchSpy.mockResolvedValueOnce(
      jsonResponse(403, { error: { code: 'forbidden_host', message: '不允许的主机', hint: '请使用 127.0.0.1 访问', details: {} } }),
    );
    await expect(api.post('/plan/operations', { operations: [] })).rejects.toMatchObject({
      code: 'forbidden_host',
      status: 403,
    });
    expect(fetchSpy).toHaveBeenCalledTimes(1);
  });
});

describe('errors', () => {
  it('parses the backend error shape into ApiError', async () => {
    fetchSpy.mockResolvedValueOnce(
      jsonResponse(409, {
        error: {
          code: 'stale_plan_version',
          message: '计划版本已过期。',
          hint: '请重新导出上下文。',
          details: { current: 13, base: 12 },
        },
      }),
    );
    const err = await api.get('/x').catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({
      name: 'ApiError',
      status: 409,
      code: 'stale_plan_version',
      message: '计划版本已过期。',
      hint: '请重新导出上下文。',
      details: { current: 13, base: 12 },
    });
  });

  it('handles error bodies with null hint and details', () => {
    const err = parseErrorBody(400, { error: { code: 'bad', message: '错误', hint: null, details: null } });
    expect(err.hint).toBeNull();
    expect(err.details).toBeNull();
  });

  it('turns non-JSON error responses (e.g. a proxy 502 page) into a readable ApiError', async () => {
    fetchSpy.mockResolvedValueOnce(new Response('<html>Bad Gateway</html>', { status: 502 }));
    await expect(api.get('/x')).rejects.toMatchObject({ status: 502, code: 'http_error' });
  });

  it('reports an unreachable backend as network_error with a fix hint', async () => {
    fetchSpy.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    const err = (await api.get('/x').catch((e: unknown) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err.code).toBe('network_error');
    expect(err.status).toBe(0);
    expect(err.hint).toContain('后端');
  });

  it('never retries: a failed write is sent exactly once', async () => {
    document.cookie = 'lo_csrf=t; path=/';
    fetchSpy.mockResolvedValue(jsonResponse(500, { error: { code: 'internal', message: '服务器错误', hint: null, details: null } }));
    await expect(api.post('/records', { a: 1 })).rejects.toMatchObject({ status: 500 });
    expect(fetchSpy).toHaveBeenCalledTimes(1);

    fetchSpy.mockClear();
    fetchSpy.mockRejectedValue(new TypeError('Failed to fetch'));
    await expect(api.post('/records', { a: 1 })).rejects.toMatchObject({ code: 'network_error' });
    expect(fetchSpy).toHaveBeenCalledTimes(1);
  });

  it('lets aborts through unchanged', async () => {
    const abort = new DOMException('aborted', 'AbortError');
    fetchSpy.mockRejectedValueOnce(abort);
    await expect(api.get('/x')).rejects.toBe(abort);
  });
});

const LOGIN_REQUIRED = {
  error: { code: 'login_required', message: '需要先登录。', hint: '请运行 make open。', details: null },
};

describe('lost login session', () => {
  let lost: Mock<() => void>;
  let unsubscribe: () => void;

  beforeEach(() => {
    lost = vi.fn<() => void>();
    unsubscribe = onAuthLost(lost);
  });

  afterEach(() => {
    unsubscribe();
  });

  it('a 401 login_required on a read notifies subscribers once and still throws the typed error', async () => {
    fetchSpy.mockResolvedValueOnce(jsonResponse(401, LOGIN_REQUIRED));
    const err = (await api.get('/today').catch((e: unknown) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 401, code: 'login_required', message: '需要先登录。', hint: '请运行 make open。' });
    expect(lost).toHaveBeenCalledTimes(1);
  });

  it('a 401 login_required on a write notifies and the write is not retried', async () => {
    document.cookie = 'lo_csrf=tok.sig; path=/';
    fetchSpy.mockResolvedValue(jsonResponse(401, LOGIN_REQUIRED));
    await expect(api.post('/records', { a: 1 })).rejects.toMatchObject({ code: 'login_required' });
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(lost).toHaveBeenCalledTimes(1);
  });

  it('a 401 login_required on a file download notifies too', async () => {
    fetchSpy.mockResolvedValueOnce(jsonResponse(401, LOGIN_REQUIRED));
    await expect(api.blob('/backup/export')).rejects.toMatchObject({ code: 'login_required' });
    expect(lost).toHaveBeenCalledTimes(1);
  });

  it('other failures do not look like a lost login: wrong key, spent ticket, bad token, csrf, server errors', async () => {
    document.cookie = 'lo_csrf=tok.sig; path=/';
    const error = (status: number, code: string) => jsonResponse(status, { error: { code, message: 'x', hint: null, details: null } });
    fetchSpy.mockResolvedValueOnce(error(401, 'invalid_login_key'));
    await expect(login('wrong')).rejects.toMatchObject({ code: 'invalid_login_key' });
    fetchSpy.mockResolvedValueOnce(error(401, 'login_ticket_expired'));
    await expect(login('t1.1.a.b')).rejects.toMatchObject({ status: 401, code: 'login_ticket_expired' });
    fetchSpy.mockResolvedValueOnce(error(401, 'login_ticket_used'));
    await expect(login('t1.1.a.b')).rejects.toMatchObject({ status: 401, code: 'login_ticket_used' });
    fetchSpy.mockResolvedValueOnce(error(401, 'invalid_token'));
    await expect(api.get('/x')).rejects.toMatchObject({ code: 'invalid_token' });
    fetchSpy.mockResolvedValueOnce(error(403, 'origin_rejected'));
    await expect(api.post('/x', {})).rejects.toMatchObject({ code: 'origin_rejected' });
    fetchSpy.mockResolvedValueOnce(error(500, 'internal_error'));
    await expect(api.get('/x')).rejects.toMatchObject({ status: 500 });
    fetchSpy.mockResolvedValueOnce(error(403, 'login_required'));
    await expect(api.get('/x')).rejects.toMatchObject({ status: 403 });
    expect(lost).not.toHaveBeenCalled();
  });

  it('an unsubscribed listener is no longer called', async () => {
    unsubscribe();
    fetchSpy.mockResolvedValueOnce(jsonResponse(401, LOGIN_REQUIRED));
    await api.get('/today').catch(() => undefined);
    expect(lost).not.toHaveBeenCalled();
  });

  it('a logged-out visitor sends writes without a CSRF header and gets login_required', async () => {
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, { authenticated: false, demo: false, csrf_token: null }));
    fetchSpy.mockResolvedValueOnce(jsonResponse(401, LOGIN_REQUIRED));
    await expect(api.post('/plan/undo')).rejects.toMatchObject({ code: 'login_required' });
    const [, second] = calls(fetchSpy) as [FetchArgs, FetchArgs];
    expect(headerOf(second[1], 'X-CSRF-Token')).toBeUndefined();
    expect(lost).toHaveBeenCalledTimes(1);
  });
});

describe('session calls', () => {
  it('getSession is a plain same-origin GET without CSRF or body, shared between concurrent callers', async () => {
    fetchSpy.mockResolvedValue(jsonResponse(200, { authenticated: true, csrf_token: 'c1' }));
    const [a, b] = await Promise.all([getSession(), getSession()]);
    expect(a).toBe(b);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const [url, init] = calls(fetchSpy)[0] as FetchArgs;
    expect(url).toBe('/api/v1/session');
    expect(init.method).toBe('GET');
    expect(init.credentials).toBe('same-origin');
    expect(headerOf(init, 'X-CSRF-Token')).toBeUndefined();
    expect(init.body).toBeUndefined();
  });

  it('login posts only the key, needs no CSRF proof and no session call first, and returns the session', async () => {
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, { authenticated: true, csrf_token: 'fresh' }));
    const session = await login('the-key');
    expect(session).toMatchObject({ authenticated: true, csrf_token: 'fresh' });
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const [url, init] = calls(fetchSpy)[0] as FetchArgs;
    expect(url).toBe('/api/v1/session/login');
    expect(init.method).toBe('POST');
    expect(init.credentials).toBe('same-origin');
    expect(init.body).toBe('{"key":"the-key"}');
    expect(headerOf(init, 'X-CSRF-Token')).toBeUndefined();
    expect(headerOf(init, 'Content-Type')).toBe('application/json');
  });

  it('a ticket travels exactly like a key, in the body, dots included, and never in the URL', async () => {
    const ticket = 't1.1793321941.aJAZqn6WW-yodhmkfelGvw.GoTr8Yq0P_kU5m2cVbXn1ZsLdE7wQhAfJ9tBiOyCxNg';
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, { authenticated: true, csrf_token: 'fresh' }));
    await login(ticket);
    const [url, init] = calls(fetchSpy)[0] as FetchArgs;
    expect(url).toBe('/api/v1/session/login');
    expect(init.body).toBe(JSON.stringify({ key: ticket }));
  });

  it('a spent ticket keeps the server message and hint for the login screen', async () => {
    fetchSpy.mockResolvedValueOnce(
      jsonResponse(401, {
        error: { code: 'login_ticket_used', message: '这个登录链接已经用过了。', hint: '请再运行一次 make open。', details: null },
      }),
    );
    const err = (await login('t1.1.a.b').catch((e: unknown) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 401, code: 'login_ticket_used', message: '这个登录链接已经用过了。', hint: '请再运行一次 make open。' });
  });

  it('a 429 keeps the wait time in details', async () => {
    fetchSpy.mockResolvedValueOnce(
      new Response(
        JSON.stringify({ error: { code: 'login_throttled', message: '请稍后', hint: null, details: { retry_after_seconds: 42 } } }),
        { status: 429, headers: { 'Content-Type': 'application/json', 'Retry-After': '42' } },
      ),
    );
    await expect(login('k')).rejects.toMatchObject({ status: 429, code: 'login_throttled', details: { retry_after_seconds: 42 } });
  });

  it('after login the issued token is used for writes when the cookie cannot be read', async () => {
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, { authenticated: true, csrf_token: 'body.tok' }));
    await login('k');
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, { authenticated: true, csrf_token: 'body.tok' }));
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, {}));
    await api.post('/x', {});
    const last = calls(fetchSpy)[calls(fetchSpy).length - 1] as FetchArgs;
    expect(headerOf(last[1], 'X-CSRF-Token')).toBe('body.tok');
  });

  it('logout is a CSRF-protected POST (the server then ends every browser session, not only this one)', async () => {
    document.cookie = 'lo_csrf=out.tok; path=/';
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, { authenticated: false, csrf_token: null }));
    const session = await logout();
    expect(session.authenticated).toBe(false);
    const [url, init] = calls(fetchSpy)[0] as FetchArgs;
    expect(url).toBe('/api/v1/session/logout');
    expect(init.method).toBe('POST');
    expect(headerOf(init, 'X-CSRF-Token')).toBe('out.tok');
  });

  it('an unreachable server is a network_error, not a hang', async () => {
    fetchSpy.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    await expect(login('k')).rejects.toMatchObject({ code: 'network_error' });
    fetchSpy.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    await expect(getSession()).rejects.toMatchObject({ code: 'network_error' });
  });
});

describe('CSRF retry', () => {
  const csrfFailed = () =>
    jsonResponse(403, { error: { code: 'csrf_failed', message: '缺少或无效的 CSRF 校验。', hint: '请刷新页面。', details: null } });

  it('refreshes the session once after csrf_failed and sends the write exactly one more time', async () => {
    document.cookie = 'lo_csrf=stale; path=/';
    fetchSpy.mockResolvedValueOnce(csrfFailed());
    fetchSpy.mockImplementationOnce(async () => {
      document.cookie = 'lo_csrf=fresh; path=/';
      return jsonResponse(200, { authenticated: true, csrf_token: 'fresh' });
    });
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, { saved: true }));
    await expect(api.post('/records', { a: 1 })).resolves.toEqual({ saved: true });
    const seen = calls(fetchSpy).map(([url, init]) => `${init.method} ${url} ${headerOf(init, 'X-CSRF-Token') ?? '-'}`);
    expect(seen).toEqual(['POST /api/v1/records stale', 'GET /api/v1/session -', 'POST /api/v1/records fresh']);
  });

  it('a second csrf_failed is reported, never retried again', async () => {
    document.cookie = 'lo_csrf=stale; path=/';
    fetchSpy.mockResolvedValueOnce(csrfFailed());
    fetchSpy.mockResolvedValueOnce(jsonResponse(200, { authenticated: true, csrf_token: 'still-bad' }));
    fetchSpy.mockResolvedValueOnce(csrfFailed());
    await expect(api.post('/records', { a: 1 })).rejects.toMatchObject({ code: 'csrf_failed' });
    expect(fetchSpy).toHaveBeenCalledTimes(3);
  });
});
