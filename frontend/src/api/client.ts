/**
 * Same-origin fetch wrapper for /api/v1.
 *
 * - JSON in / JSON out, credentials `same-origin`. The login session lives in an HttpOnly cookie the browser
 *   attaches by itself; this file never sees it and nothing here stores a secret.
 * - Unsafe methods send `X-CSRF-Token` read from the `lo_csrf` cookie; when the cookie is missing,
 *   `GET /api/v1/session` is called once first to have the backend re-issue it (only for a logged-in browser).
 * - Non-2xx bodies use the backend error shape `{ error: { code, message, hint, details } }` and
 *   are thrown as `ApiError`.
 * - Any `401 login_required` (the session is missing, expired or revoked) notifies `onAuthLost` subscribers
 *   before the error is thrown; the app uses that to go back to the login screen.
 * - The only retry: an unsafe request rejected with `403 csrf_failed` (stale or missing cookie) refreshes the
 *   session once and is sent exactly ONE more time. That is safe because the server rejects a request with a
 *   bad CSRF proof before it executes anything. Every other failure (network, 5xx, ...) is never retried,
 *   because a retried write could be applied twice.
 */
import type { SessionState } from './models';

export const API_BASE = '/api/v1';
export const CSRF_COOKIE = 'lo_csrf';
export const CSRF_HEADER = 'X-CSRF-Token';

const UNSAFE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

export type ApiDetails = Record<string, unknown>;

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly hint: string | null;
  readonly details: ApiDetails | null;

  constructor(init: { status: number; code: string; message: string; hint?: string | null; details?: ApiDetails | null }) {
    super(init.message);
    this.name = 'ApiError';
    this.status = init.status;
    this.code = init.code;
    this.hint = init.hint ?? null;
    this.details = init.details ?? null;
  }
}

export function isApiError(value: unknown): value is ApiError {
  return value instanceof ApiError;
}

/** Message suitable for showing to the user, for any thrown value. */
export function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  return '发生了未知错误。';
}

export type QueryValue = string | number | boolean | null | undefined;
export type QueryParams = Record<string, QueryValue>;

export interface RequestOptions {
  query?: QueryParams;
  body?: unknown;
  /** Already-validated JSON text, kept verbatim (backup numbers/checksums must survive the browser). */
  jsonText?: string;
  signal?: AbortSignal;
}

function readCookie(name: string): string | null {
  if (typeof document === 'undefined') return null;
  for (const part of document.cookie.split(';')) {
    const eq = part.indexOf('=');
    if (eq < 0) continue;
    if (part.slice(0, eq).trim() === name) {
      const raw = part.slice(eq + 1).trim();
      try {
        return decodeURIComponent(raw);
      } catch {
        return raw;
      }
    }
  }
  return null;
}

export function buildUrl(path: string, query?: QueryParams): string {
  const base = path.startsWith('/api/') ? path : `${API_BASE}${path.startsWith('/') ? path : `/${path}`}`;
  if (!query) return base;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === '') continue;
    params.set(key, String(value));
  }
  const qs = params.toString();
  return qs ? `${base}?${qs}` : base;
}

const NETWORK_ERROR = new ApiError({
  status: 0,
  code: 'network_error',
  message: '无法连接到本地服务。',
  hint: '请确认 Learning OS 后端正在运行（例如执行 scripts/start.sh），然后刷新页面。',
});

function fallbackHttpError(status: number): ApiError {
  return new ApiError({
    status,
    code: 'http_error',
    message: `请求失败（HTTP ${status}）。`,
    hint: '请稍后重试；如果问题持续，请检查后端日志。',
  });
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function parseErrorBody(status: number, body: unknown): ApiError {
  if (isRecord(body) && isRecord(body.error)) {
    const e = body.error;
    return new ApiError({
      status,
      code: typeof e.code === 'string' ? e.code : 'http_error',
      message: typeof e.message === 'string' && e.message ? e.message : `请求失败（HTTP ${status}）。`,
      hint: typeof e.hint === 'string' && e.hint ? e.hint : null,
      details: isRecord(e.details) ? e.details : null,
    });
  }
  return fallbackHttpError(status);
}

async function readBody(res: Response): Promise<unknown> {
  if (res.status === 204) return undefined;
  const text = await res.text();
  if (!text) return undefined;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return undefined;
  }
}

let sessionInFlight: Promise<SessionState> | null = null;
let sessionCsrfToken: string | null = null;

type AuthLostListener = () => void;
const authLostListeners = new Set<AuthLostListener>();

/** Subscribes to "the login session is gone" (any `401 login_required`). Returns the unsubscribe function. */
export function onAuthLost(listener: AuthLostListener): () => void {
  authLostListeners.add(listener);
  return () => {
    authLostListeners.delete(listener);
  };
}

/** The error for a non-2xx response. A lost login session is announced first, so the UI is already on its way to
 *  the login screen when the caller's own error handling runs. */
function failure(status: number, body: unknown): ApiError {
  const error = parseErrorBody(status, body);
  if (status === 401 && error.code === 'login_required') {
    sessionCsrfToken = null;
    for (const listener of [...authLostListeners]) listener();
  }
  return error;
}

/** The session calls that need no CSRF proof (GET /session, POST /session/login) and cache the issued token. */
async function sessionCall(method: 'GET' | 'POST', path: string, body?: unknown): Promise<SessionState> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const init: RequestInit = { method, credentials: 'same-origin', headers };
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  let res: Response;
  try {
    res = await fetch(buildUrl(path), init);
  } catch {
    throw NETWORK_ERROR;
  }
  const parsed = await readBody(res);
  if (!res.ok) throw failure(res.status, parsed);
  if (!isRecord(parsed)) throw fallbackHttpError(res.status);
  sessionCsrfToken = typeof parsed.csrf_token === 'string' ? parsed.csrf_token : null;
  return parsed as unknown as SessionState;
}

/**
 * GET /session: who is asking. A visitor without a valid login gets `authenticated: false` and no cookie; a
 * logged-in browser gets the CSRF token (and the `lo_csrf` cookie is re-issued). Concurrent calls share one request.
 */
export function getSession(): Promise<SessionState> {
  if (!sessionInFlight) {
    sessionInFlight = sessionCall('GET', '/session').finally(() => {
      sessionInFlight = null;
    });
  }
  return sessionInFlight;
}

/**
 * POST /session/login with a credential: the contents of <data>/login_key, or the single-use ticket from the link
 * `make open` prints (valid for about 90 seconds). Either goes in the `key` field. On success the backend sets the
 * HttpOnly session cookie and `lo_csrf`. Failures: 401 `invalid_login_key` (wrong), `login_ticket_expired` and
 * `login_ticket_used` (a ticket that is spent; the message and hint say to run `make open` again), 429
 * `login_throttled` (`details.retry_after_seconds`; only wrong credentials are refused, a correct one never is).
 * The credential only ever travels in this request body.
 */
export function login(key: string): Promise<SessionState> {
  return sessionCall('POST', '/session/login', { key });
}

/**
 * POST /session/logout: ends EVERY login session, not just this browser's (the server moves its session epoch), so
 * other browsers and any copied cookie stop working too. The login key is untouched.
 */
export async function logout(): Promise<SessionState> {
  try {
    return await request<SessionState>('POST', '/session/logout');
  } finally {
    sessionCsrfToken = null;
  }
}

/** Refreshes the session and returns the CSRF token: the readable cookie first, else the one in the body. */
async function fetchCsrfToken(): Promise<string | null> {
  await getSession();
  return readCookie(CSRF_COOKIE) ?? sessionCsrfToken;
}

/** Returns the CSRF token, asking the backend for a session once when the cookie is missing. */
async function ensureCsrfToken(): Promise<string | null> {
  const fromCookie = readCookie(CSRF_COOKIE);
  if (fromCookie) return fromCookie;
  return fetchCsrfToken();
}

/** Drops what we know about the session and asks for a new one (used after `csrf_failed`). */
async function refreshCsrfToken(): Promise<string | null> {
  sessionCsrfToken = null;
  return fetchCsrfToken();
}

/** Test hook: forget cached session state. */
export function resetClientState(): void {
  sessionInFlight = null;
  sessionCsrfToken = null;
}

async function send(upper: string, path: string, opts: RequestOptions, token: string | null): Promise<Response> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const init: RequestInit = { method: upper, credentials: 'same-origin', headers };
  if (opts.signal) init.signal = opts.signal;
  if (token) headers[CSRF_HEADER] = token;
  if (opts.jsonText !== undefined || opts.body !== undefined) {
    headers['Content-Type'] = 'application/json';
    init.body = opts.jsonText ?? JSON.stringify(opts.body);
  }
  try {
    return await fetch(buildUrl(path, opts.query), init);
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') throw err;
    throw NETWORK_ERROR;
  }
}

export async function request<T>(method: string, path: string, opts: RequestOptions = {}): Promise<T> {
  if (opts.body !== undefined && opts.jsonText !== undefined) {
    throw new TypeError('Provide body or jsonText, not both.');
  }
  const upper = method.toUpperCase();
  const unsafe = UNSAFE_METHODS.has(upper);

  let token = unsafe ? await ensureCsrfToken() : null;
  let res = await send(upper, path, opts, token);
  let body = await readBody(res);

  if (!res.ok && unsafe) {
    const first = parseErrorBody(res.status, body);
    if (res.status === 403 && first.code === 'csrf_failed') {
      // Stale or missing cookie. The server refused before executing anything, so one retry cannot double-apply.
      token = await refreshCsrfToken();
      res = await send(upper, path, opts, token);
      body = await readBody(res);
    }
  }

  if (!res.ok) throw failure(res.status, body);
  return body as T;
}

export interface BlobResult {
  blob: Blob;
  /** File name from `Content-Disposition`, when the server sent one. */
  filename: string | null;
  headers: Headers;
}

function filenameFromDisposition(value: string | null): string | null {
  if (!value) return null;
  const star = /filename\*=UTF-8''([^;]+)/i.exec(value);
  if (star?.[1]) {
    try {
      return decodeURIComponent(star[1]);
    } catch {
      /* fall through to the plain form */
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(value);
  return plain?.[1] ?? null;
}

/** GET a file (e.g. the backup export) as a Blob. Errors use the same ApiError shape as `request`. */
export async function requestBlob(path: string, opts: Pick<RequestOptions, 'query' | 'signal'> = {}): Promise<BlobResult> {
  const res = await send('GET', path, opts, null);
  if (!res.ok) throw failure(res.status, await readBody(res));
  const blob = await res.blob();
  return { blob, filename: filenameFromDisposition(res.headers.get('Content-Disposition')), headers: res.headers };
}

export const api = {
  get: <T>(path: string, opts?: Omit<RequestOptions, 'body'>) => request<T>('GET', path, opts),
  post: <T>(path: string, body?: unknown, opts?: Omit<RequestOptions, 'body'>) =>
    request<T>('POST', path, { ...opts, body }),
  put: <T>(path: string, body?: unknown, opts?: Omit<RequestOptions, 'body'>) =>
    request<T>('PUT', path, { ...opts, body }),
  patch: <T>(path: string, body?: unknown, opts?: Omit<RequestOptions, 'body'>) =>
    request<T>('PATCH', path, { ...opts, body }),
  delete: <T>(path: string, body?: unknown, opts?: Omit<RequestOptions, 'body'>) =>
    request<T>('DELETE', path, { ...opts, body }),
  blob: requestBlob,
};

export type JsonParseResult = { ok: true; value: unknown } | { ok: false; error: ApiError };

/**
 * Parses user-supplied JSON text (pasted or read from a file) without ever executing it. Rejects empty input,
 * input over `maxBytes` and anything that is not valid JSON, with a message that says how to fix it.
 */
export function parseJsonText(text: string, opts: { maxBytes?: number; label?: string } = {}): JsonParseResult {
  const label = opts.label ?? 'JSON';
  const fail = (code: string, message: string, hint: string): JsonParseResult => ({
    ok: false,
    error: new ApiError({ status: 0, code, message, hint }),
  });
  if (!text.trim()) return fail('json_empty', `${label} 内容是空的。`, `请粘贴或选择一份完整的 ${label} 文件。`);
  if (opts.maxBytes !== undefined) {
    const bytes = new TextEncoder().encode(text).length;
    if (bytes > opts.maxBytes) {
      return fail(
        'json_too_large',
        `${label} 太大（${(bytes / 1024 / 1024).toFixed(1)} MB，上限 ${(opts.maxBytes / 1024 / 1024).toFixed(1)} MB）。`,
        '请确认选择的是正确的文件。',
      );
    }
  }
  try {
    return { ok: true, value: JSON.parse(text) as unknown };
  } catch (err) {
    const detail = err instanceof Error ? err.message : '';
    return fail('json_invalid', `${label} 不是有效的 JSON。${detail ? `（${detail}）` : ''}`, '请检查是否复制完整、是否有多余的文字或 Markdown 代码围栏。');
  }
}
