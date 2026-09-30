import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { resetClientState } from './client';
import { createQueryClient, qk, useApiMutation, useApiQuery, useTimezone } from './hooks';

let fetchSpy: ReturnType<typeof vi.fn>;

function wrapperFor(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

beforeEach(() => {
  resetClientState();
  document.cookie = 'lo_csrf=csrf.tok; path=/';
  fetchSpy = vi.fn();
  vi.stubGlobal('fetch', fetchSpy);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('qk', () => {
  it('builds stable, distinct keys', () => {
    expect(qk.planDay('2027-01-04')).toEqual(['plan', 'day', '2027-01-04']);
    expect(qk.planDay('2027-01-04')).not.toEqual(qk.planDay('2027-01-05'));
    expect(qk.effortSummary({ start: 'a', end: 'b' })).toEqual(['effort', 'summary', { start: 'a', end: 'b' }]);
    expect(qk.records()).toEqual(['records', {}]);
  });
});

describe('useApiQuery', () => {
  it('fetches the path with query params', async () => {
    fetchSpy.mockResolvedValue(json(200, { days: [] }));
    const client = createQueryClient();
    const { result } = renderHook(
      () => useApiQuery<{ days: unknown[] }>(qk.effortSummary({ start: '2027-01-04' }), '/effort/summary', { query: { start: '2027-01-04', category: undefined } }),
      { wrapper: wrapperFor(client) },
    );
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual({ days: [] });
    expect(fetchSpy.mock.calls[0]?.[0]).toBe('/api/v1/effort/summary?start=2027-01-04');
  });

  it('does not retry client errors (4xx)', async () => {
    fetchSpy.mockImplementation(async () =>
      json(422, { error: { code: 'validation_error', message: '日期格式不正确。', hint: '请使用 YYYY-MM-DD。', details: { errors: [] } } }),
    );
    const client = createQueryClient();
    const { result } = renderHook(() => useApiQuery(qk.today(), '/today'), { wrapper: wrapperFor(client) });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(result.current.error).toMatchObject({ code: 'validation_error', status: 422 });
  });

  it('retries a server error at most once', async () => {
    fetchSpy.mockImplementation(async () => json(500, { error: { code: 'internal_error', message: '出错', hint: null, details: null } }));
    const client = createQueryClient();
    client.setDefaultOptions({
      queries: { ...client.getDefaultOptions().queries, retryDelay: 1 },
    });
    const { result } = renderHook(() => useApiQuery(qk.today(), '/today'), { wrapper: wrapperFor(client) });
    await waitFor(() => expect(result.current.isError).toBe(true), { timeout: 3000 });
    expect(fetchSpy).toHaveBeenCalledTimes(2);
  });
});

describe('useApiMutation', () => {
  it('sends a CSRF-protected write once and invalidates the listed keys', async () => {
    let todayCalls = 0;
    fetchSpy.mockImplementation(async (url: string, init: RequestInit) => {
      if (url === '/api/v1/today') {
        todayCalls += 1;
        return json(200, { n: todayCalls });
      }
      if (url === '/api/v1/days/2027-01-04/log' && init.method === 'PUT') return json(200, { saved: true });
      return json(404, { error: { code: 'not_found', message: '没有找到', hint: null, details: null } });
    });
    const client = createQueryClient();
    const wrapper = wrapperFor(client);
    const query = renderHook(() => useApiQuery<{ n: number }>(qk.today(), '/today'), { wrapper });
    await waitFor(() => expect(query.result.current.data).toEqual({ n: 1 }));

    const mutation = renderHook(
      () =>
        useApiMutation<{ date: string; done_text: string }, { saved: boolean }>({
          method: 'PUT',
          path: (v) => `/days/${v.date}/log`,
          body: (v) => ({ done_text: v.done_text }),
          invalidate: [qk.today()],
        }),
      { wrapper },
    );
    await act(async () => {
      await mutation.result.current.mutateAsync({ date: '2027-01-04', done_text: '完成了算法题' });
    });

    const put = fetchSpy.mock.calls.find((c) => (c[1] as RequestInit).method === 'PUT') as [string, RequestInit];
    expect(put[0]).toBe('/api/v1/days/2027-01-04/log');
    expect((put[1].headers as Record<string, string>)['X-CSRF-Token']).toBe('csrf.tok');
    expect(put[1].body).toBe('{"done_text":"完成了算法题"}');
    expect(fetchSpy.mock.calls.filter((c) => (c[1] as RequestInit).method === 'PUT')).toHaveLength(1);
    await waitFor(() => expect(query.result.current.data).toEqual({ n: 2 }));
  });

  it('defaults the body to the variables and never retries a failed write', async () => {
    fetchSpy.mockImplementation(async () =>
      json(409, { error: { code: 'stale_plan_version', message: '版本已过期', hint: '请重新预览。', details: null } }),
    );
    const client = createQueryClient();
    const mutation = renderHook(
      () => useApiMutation<{ base_version: number }>({ method: 'POST', path: '/plan/operations' }),
      { wrapper: wrapperFor(client) },
    );
    await act(async () => {
      await mutation.result.current.mutateAsync({ base_version: 3 }).catch(() => undefined);
    });
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect((fetchSpy.mock.calls[0]?.[1] as RequestInit).body).toBe('{"base_version":3}');
    await waitFor(() => expect(mutation.result.current.error).toMatchObject({ code: 'stale_plan_version', hint: '请重新预览。' }));
  });

  it('does not invalidate anything when the write fails', async () => {
    fetchSpy.mockImplementation(async (url: string) =>
      url === '/api/v1/today'
        ? json(200, { ok: true })
        : json(400, { error: { code: 'bad', message: '错', hint: null, details: null } }),
    );
    const client = createQueryClient();
    const wrapper = wrapperFor(client);
    renderHook(() => useApiQuery(qk.today(), '/today'), { wrapper });
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(1));
    const mutation = renderHook(
      () => useApiMutation<void>({ method: 'POST', path: '/plan/undo', invalidate: [qk.today()] }),
      { wrapper },
    );
    await act(async () => {
      await mutation.result.current.mutateAsync().catch(() => undefined);
    });
    await new Promise((resolve) => setTimeout(resolve, 60));
    const todayFetches = fetchSpy.mock.calls.filter((c) => c[0] === '/api/v1/today');
    expect(todayFetches).toHaveLength(1);
  });
});

describe('useTimezone', () => {
  it('uses the timezone from the session', async () => {
    fetchSpy.mockResolvedValue(json(200, { csrf_token: 't', timezone: 'Asia/Tokyo', demo: false, plan_version: 1, initialized: true }));
    const { result } = renderHook(() => useTimezone(), { wrapper: wrapperFor(createQueryClient()) });
    expect(result.current).toBe('America/Chicago');
    await waitFor(() => expect(result.current).toBe('Asia/Tokyo'));
  });

  it('falls back to America/Chicago while unknown or when the session fails', async () => {
    fetchSpy.mockResolvedValue(json(500, { error: { code: 'x', message: 'x', hint: null, details: null } }));
    const client = createQueryClient();
    client.setDefaultOptions({ queries: { retry: false } });
    const { result } = renderHook(() => useTimezone(), { wrapper: wrapperFor(client) });
    await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
    expect(result.current).toBe('America/Chicago');
  });
});
