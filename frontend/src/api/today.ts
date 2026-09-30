/**
 * Today view and the daily three-sentence review.
 *
 * `useToday` refetches every 30 s and whenever the window regains focus, so "now / next task" stays right even if
 * the tab was hidden for a while. Each response also feeds the server-clock offset used by the timer display.
 */
import type { UseQueryResult } from '@tanstack/react-query';
import { DAY_LOG_DEPENDENT_KEYS, qk, useApiMutation, useApiQuery, type ApiQueryOptions } from './hooks';
import type { DayLog, DayLogInput, TodayView } from './models';
import { noteServerNow } from './serverClock';

export const TODAY_REFETCH_MS = 30_000;

export function useToday(options: ApiQueryOptions<TodayView> = {}): UseQueryResult<TodayView, Error> {
  return useApiQuery<TodayView>(qk.today(), '/today', {
    staleTime: 5_000,
    refetchInterval: TODAY_REFETCH_MS,
    refetchOnWindowFocus: 'always',
    tap: (data) => noteServerNow(data.server_now),
    ...options,
  });
}

export function useDayLog(date: string, options: ApiQueryOptions<DayLog> = {}) {
  return useApiQuery<DayLog>(qk.dayLog(date), `/days/${encodeURIComponent(date)}/log`, options);
}

/**
 * Partial update of a day's review: omitted fields keep their value, an explicit null or empty text clears one.
 * Saving a review is not a plan change and never touches records.
 */
export function useSaveDayLog() {
  return useApiMutation<{ date: string } & DayLogInput, DayLog>({
    method: 'PUT',
    path: (v) => `/days/${encodeURIComponent(v.date)}/log`,
    body: ({ date: _date, ...rest }) => rest,
    invalidate: DAY_LOG_DEPENDENT_KEYS,
  });
}
