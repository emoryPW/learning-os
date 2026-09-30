/** Test helpers for the login gate: session payloads exactly as GET /session sends them, and a small fetch fake. */
import { vi } from 'vitest';
import type { SessionState } from '../api';

export const LOGGED_IN: SessionState = {
  authenticated: true,
  demo: false,
  app_version: '0.1.0',
  csrf_token: 'csrf-test',
  timezone: 'America/Chicago',
  plan_version: 12,
  initialized: true,
};

export const LOGGED_OUT: SessionState = {
  authenticated: false,
  demo: false,
  app_version: '0.1.0',
  csrf_token: null,
  timezone: null,
  plan_version: null,
  initialized: null,
};

export function json(status: number, body: unknown): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

export function apiError(status: number, code: string, message: string, hint: string | null = null, details: unknown = null): Response {
  return json(status, { error: { code, message, hint, details } });
}

export type Handler = (url: string, init: RequestInit) => Response | Promise<Response>;

/** Stubs `fetch` with per-path handlers (keys are `METHOD /api/v1/...`); unknown paths answer 404 and are recorded. */
export function stubApi(handlers: Record<string, Handler>) {
  const spy = vi.fn(async (input: string, init: RequestInit = {}) => {
    const method = (init.method ?? 'GET').toUpperCase();
    const path = input.split('?')[0] ?? input;
    const handler = handlers[`${method} ${path}`];
    if (handler) return handler(input, init);
    return apiError(404, 'not_found', '没有这个接口。');
  });
  vi.stubGlobal('fetch', spy);
  const calls = () => spy.mock.calls.map(([url, init]) => `${(init?.method ?? 'GET').toUpperCase()} ${String(url).split('?')[0]}`);
  return { spy, calls };
}
