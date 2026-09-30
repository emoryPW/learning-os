/** Effort statistics (raw time and weighted effort are always separate numbers). Read-only. */
import { keepPreviousData } from '@tanstack/react-query';
import { qk, useApiQuery, type ApiQueryOptions } from './hooks';
import type { EffortDayDetail, EffortSummary, EffortSummaryParams } from './models';

/** Per-day totals for `[start, end]` (max 400 days). `include_class` defaults to the setting when omitted. */
export function useEffortSummary(params: EffortSummaryParams, options: ApiQueryOptions<EffortSummary> = {}) {
  const query = {
    start: params.start,
    end: params.end,
    include_class: params.include_class,
    category: params.category ?? undefined,
  };
  return useApiQuery<EffortSummary>(qk.effortSummary(query), '/effort/summary', {
    query,
    placeholderData: keepPreviousData,
    ...options,
  });
}

/** Everything behind one heatmap cell: plan blocks, records, per-category totals, review. */
export function useEffortDay(
  date: string | null | undefined,
  params: { include_class?: boolean } = {},
  options: ApiQueryOptions<EffortDayDetail> = {},
) {
  return useApiQuery<EffortDayDetail>(
    qk.effortDay(date ?? '', params.include_class),
    `/effort/day/${encodeURIComponent(date ?? '')}`,
    { query: { include_class: params.include_class }, enabled: Boolean(date), ...options },
  );
}
