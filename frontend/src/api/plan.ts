/**
 * Plan hooks: status, init, course range, template, days/weeks, operations (with dry run), block status,
 * annotations, undo, versions and the "stable phase" switch.
 *
 * Every plan mutation invalidates `PLAN_DEPENDENT_KEYS` (plan, today, effort, ai, session, audit) so no page shows
 * stale plan data. Dry runs and previews change nothing and therefore invalidate nothing.
 */
import { keepPreviousData, type UseQueryResult } from '@tanstack/react-query';
import { isApiError } from './client';
import { PLAN_DEPENDENT_KEYS, qk, useApiMutation, useApiQuery, type ApiQueryOptions } from './hooks';
import type {
  ApplyOperationsBody,
  ApplyResult,
  CourseRangeBody,
  ExtendPlanResult,
  InitPlanBody,
  InitPlanResult,
  PlanBlock,
  PlanDay,
  PlanStatus,
  PlanTemplate,
  PlanVersion,
  PlanVersionList,
  PlanWeek,
  SettableBlockStatus,
} from './models';

// ------------------------------------------------------------------ reads

export function usePlanStatus(options: ApiQueryOptions<PlanStatus> = {}): UseQueryResult<PlanStatus, Error> {
  return useApiQuery<PlanStatus>(qk.planStatus(), '/plan/status', options);
}

/** Template sets, their slots and budgets; `date` picks which set is marked as the resolved one. */
export function usePlanTemplate(date?: string, options: ApiQueryOptions<PlanTemplate> = {}) {
  return useApiQuery<PlanTemplate>(qk.planTemplate(date), '/plan/template', {
    ...(date ? { query: { date } } : {}),
    ...options,
  });
}

export function usePlanDay(date: string, options: ApiQueryOptions<PlanDay> = {}) {
  return useApiQuery<PlanDay>(qk.planDay(date), `/plan/days/${encodeURIComponent(date)}`, options);
}

/** `weekStart` is a Monday. The previous week stays visible while the next one loads (no flicker when browsing). */
export function usePlanWeek(weekStart: string, options: ApiQueryOptions<PlanWeek> = {}) {
  return useApiQuery<PlanWeek>(qk.planWeek(weekStart), `/plan/weeks/${encodeURIComponent(weekStart)}`, {
    placeholderData: keepPreviousData,
    ...options,
  });
}

export function usePlanVersions(
  params: { limit?: number; includeChanges?: boolean } = {},
  options: ApiQueryOptions<PlanVersionList> = {},
) {
  return useApiQuery<PlanVersionList>(qk.planVersions(params.limit, params.includeChanges), '/plan/versions', {
    query: { limit: params.limit, include_changes: params.includeChanges },
    ...options,
  });
}

export function usePlanVersion(version: number | null | undefined, options: ApiQueryOptions<PlanVersion> = {}) {
  return useApiQuery<PlanVersion>(qk.planVersion(version ?? 0), `/plan/versions/${version ?? 0}`, {
    enabled: version !== null && version !== undefined,
    ...options,
  });
}

// ------------------------------------------------------------------ setup

export type InitPlanInput = Omit<InitPlanBody, 'weeks'> & { weeks?: number };

export function useInitPlan() {
  return useApiMutation<InitPlanInput, InitPlanResult>({
    method: 'POST',
    path: '/plan/init',
    invalidate: PLAN_DEPENDENT_KEYS,
  });
}

export function useSetCourseRange() {
  return useApiMutation<CourseRangeBody, ApplyResult>({
    method: 'PUT',
    path: '/plan/course-range',
    invalidate: PLAN_DEPENDENT_KEYS,
  });
}

export function useExtendPlan() {
  return useApiMutation<{ through_date: string }, ExtendPlanResult>({
    method: 'POST',
    path: '/plan/extend',
    invalidate: PLAN_DEPENDENT_KEYS,
  });
}

// ------------------------------------------------------------------ edits

/**
 * POST /plan/operations. With `dry_run: true` the server answers 200 with the full result even when it contains
 * errors or warnings, and nothing is saved (so nothing is invalidated). A real apply that fails throws an
 * ApiError whose `details.result` holds the same ApplyResult (see `resultFromError`).
 */
export function useApplyOperations() {
  return useApiMutation<ApplyOperationsBody, ApplyResult>({
    method: 'POST',
    path: '/plan/operations',
    invalidate: (result, vars) => (vars.dry_run || result.dry_run ? [] : PLAN_DEPENDENT_KEYS),
  });
}

/** Marks a block planned/done/partial/skipped. This never creates or changes any actual-effort record. */
export function useSetBlockStatus() {
  return useApiMutation<{ blockId: string; status: SettableBlockStatus; note?: string | null }, PlanBlock>({
    method: 'POST',
    path: (v) => `/plan/blocks/${encodeURIComponent(v.blockId)}/status`,
    body: (v) => (v.note === undefined ? { status: v.status } : { status: v.status, note: v.note }),
    invalidate: PLAN_DEPENDENT_KEYS,
  });
}

/** Private note / output link of a block. An empty string clears the field. */
export function useSetAnnotations() {
  return useApiMutation<{ blockId: string; note?: string | null; output_link?: string | null }, PlanBlock>({
    method: 'PATCH',
    path: (v) => `/plan/blocks/${encodeURIComponent(v.blockId)}/annotations`,
    body: (v) => {
      const body: { note?: string | null; output_link?: string | null } = {};
      if (v.note !== undefined) body.note = v.note;
      if (v.output_link !== undefined) body.output_link = v.output_link;
      return body;
    },
    invalidate: PLAN_DEPENDENT_KEYS,
  });
}

/** Undo the latest plan change. Creates a NEW plan version; records and reviews are untouched. */
export function useUndoPlan() {
  return useApiMutation<void, ApplyResult>({
    method: 'POST',
    path: '/plan/undo',
    invalidate: PLAN_DEPENDENT_KEYS,
  });
}

// ------------------------------------------------------------------ stable phase

export interface StablePhaseInput {
  effective_from: string;
  acknowledge_warnings?: string[];
}

/** Read-only preview of "进入稳定阶段" (nothing is saved). */
export function useStablePhasePreview() {
  return useApiMutation<StablePhaseInput, ApplyResult>({
    method: 'POST',
    path: '/plan/stable-phase/preview',
  });
}

export function useStablePhaseApply() {
  return useApiMutation<StablePhaseInput, ApplyResult>({
    method: 'POST',
    path: '/plan/stable-phase/apply',
    invalidate: PLAN_DEPENDENT_KEYS,
  });
}

// ------------------------------------------------------------------ helpers

function isApplyResult(value: unknown): value is ApplyResult {
  return typeof value === 'object' && value !== null && 'ok' in value && 'errors' in value;
}

/** The full ApplyResult that accompanies a rejected plan change (`details.result`), if the error carries one. */
export function resultFromError(error: unknown): ApplyResult | null {
  if (!isApiError(error)) return null;
  const result = error.details?.result;
  return isApplyResult(result) ? result : null;
}
