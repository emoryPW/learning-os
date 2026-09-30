/**
 * Server-state helpers on top of TanStack Query.
 *
 * Pattern for pages:
 *   const today = useApiQuery<TodayView>(qk.today(), '/today');
 *   const save = useApiMutation<Body, Result>({ method: 'PUT', path: (v) => `/days/${v.date}/log`,
 *                                               invalidate: [qk.today()] });
 * Queries are keyed with `qk` so a mutation can invalidate exactly what it changed.
 */
import {
  QueryClient,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryKey,
  type UseMutationOptions,
  type UseMutationResult,
  type UseQueryOptions,
  type UseQueryResult,
} from '@tanstack/react-query';
import { api, getSession, isApiError, type QueryParams } from './client';
import type { SessionState } from './models';
import { DEFAULT_TZ } from '../lib/time';

export type { SessionInfo, SessionState } from './models';

export const qk = {
  session: () => ['session'] as const,
  settings: () => ['settings'] as const,
  planStatus: () => ['plan', 'status'] as const,
  planTemplate: (date?: string) => (date ? (['plan', 'template', date] as const) : (['plan', 'template'] as const)),
  planDay: (date: string) => ['plan', 'day', date] as const,
  planWeek: (weekStart: string) => ['plan', 'week', weekStart] as const,
  planVersions: (limit?: number, includeChanges?: boolean) =>
    ['plan', 'versions', { limit: limit ?? null, includeChanges: includeChanges ?? false }] as const,
  planVersion: (version: number) => ['plan', 'version', version] as const,
  today: () => ['today'] as const,
  dayLog: (date: string) => ['day-log', date] as const,
  records: (params?: QueryParams) => ['records', params ?? {}] as const,
  recordAudit: (id: string) => ['records', 'audit', id] as const,
  timer: () => ['timer'] as const,
  effortSummary: (params: QueryParams) => ['effort', 'summary', params] as const,
  effortDay: (date: string, includeClass?: boolean | null) => ['effort', 'day', date, includeClass ?? null] as const,
  aiPrompt: () => ['ai', 'prompt'] as const,
  aiSchema: (kind: 'proposal' | 'context') => ['ai', 'schema', kind] as const,
  aiProposals: (status?: string | null) => ['ai', 'proposals', status ?? null] as const,
  aiProposal: (id: string) => ['ai', 'proposal', id] as const,
  audit: (params?: QueryParams) => ['audit', params ?? {}] as const,
  backups: () => ['backup', 'list'] as const,
} satisfies Record<string, (...args: never[]) => QueryKey>;

/**
 * Query-key prefixes that depend on the plan; invalidate after any plan mutation (edit, undo, proposal apply,
 * block status). `effort` is included because planned minutes and done/partial counts come from the plan.
 */
export const PLAN_DEPENDENT_KEYS: readonly QueryKey[] = [
  ['session'],
  ['plan'],
  ['today'],
  ['effort'],
  ['ai'],
  ['audit'],
];

/**
 * Query-key prefixes that depend on actual records; invalidate after record/timer changes. `plan` is included
 * because plan blocks carry `record_count`.
 */
export const RECORD_DEPENDENT_KEYS: readonly QueryKey[] = [
  ['today'],
  ['records'],
  ['timer'],
  ['effort'],
  ['plan'],
  ['ai'],
  ['audit'],
];

/** Day review text: shown on Today, in the effort day detail and (optionally) exported to the AI context. */
export const DAY_LOG_DEPENDENT_KEYS: readonly QueryKey[] = [['today'], ['day-log'], ['effort'], ['ai'], ['audit']];

/** Settings and restores can change anything (time zone, weights, day window, the whole database). */
export const EVERYTHING_KEYS: readonly QueryKey[] = [[]];

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 10_000,
        refetchOnWindowFocus: true,
        retry: (failureCount, error) => {
          if (isApiError(error) && error.status >= 400 && error.status < 500) return false;
          return failureCount < 1;
        },
      },
      mutations: { retry: false },
    },
  });
}

export interface ApiQueryOptions<T> extends Omit<UseQueryOptions<T, Error, T, QueryKey>, 'queryKey' | 'queryFn'> {
  query?: QueryParams;
  /** Called with every successfully fetched payload (before it reaches the cache), e.g. to note `server_now`. */
  tap?: (data: T) => void;
}

export function useApiQuery<T>(
  key: QueryKey,
  path: string,
  options: ApiQueryOptions<T> = {},
): UseQueryResult<T, Error> {
  const { query, tap, ...rest } = options;
  return useQuery<T, Error, T, QueryKey>({
    queryKey: key,
    queryFn: async ({ signal }) => {
      const data = await api.get<T>(path, query ? { query, signal } : { signal });
      tap?.(data);
      return data;
    },
    ...rest,
  });
}

type HttpWriteMethod = 'POST' | 'PUT' | 'PATCH' | 'DELETE';

export interface ApiMutationConfig<TVars, TResult>
  extends Omit<UseMutationOptions<TResult, Error, TVars>, 'mutationFn'> {
  method: HttpWriteMethod;
  path: string | ((vars: TVars) => string);
  /** Body to send; defaults to the variables themselves. Return undefined to send no body. */
  body?: (vars: TVars) => unknown;
  /** Query key prefixes to invalidate after success (or a function deciding from the result, e.g. skip dry runs). */
  invalidate?: readonly QueryKey[] | ((data: TResult, vars: TVars) => readonly QueryKey[]);
}

export function useApiMutation<TVars = void, TResult = unknown>(
  config: ApiMutationConfig<TVars, TResult>,
): UseMutationResult<TResult, Error, TVars> {
  const queryClient = useQueryClient();
  const { method, path, body, invalidate, onSuccess, ...rest } = config;
  return useMutation<TResult, Error, TVars>({
    ...rest,
    mutationFn: (vars) => {
      const url = typeof path === 'function' ? path(vars) : path;
      const payload = body ? body(vars) : vars === undefined ? undefined : vars;
      return api[method === 'POST' ? 'post' : method === 'PUT' ? 'put' : method === 'PATCH' ? 'patch' : 'delete']<TResult>(
        url,
        payload,
      );
    },
    onSuccess: async (data, vars, onMutateResult, context) => {
      const keys = typeof invalidate === 'function' ? invalidate(data, vars) : invalidate;
      if (keys && keys.length > 0) {
        await Promise.all(keys.map((key) => queryClient.invalidateQueries({ queryKey: key })));
      }
      await onSuccess?.(data, vars, onMutateResult, context);
    },
  });
}

/** GET /session. Behind the login gate `authenticated` is always true; the gate itself reads it to pick the screen. */
export function useSession(): UseQueryResult<SessionState, Error> {
  return useQuery<SessionState, Error>({ queryKey: qk.session(), queryFn: () => getSession(), staleTime: 30_000 });
}

/** IANA time zone from settings (via the session), falling back to the product default. */
export function useTimezone(): string {
  return useSession().data?.timezone ?? DEFAULT_TZ;
}
