/**
 * Actual-effort records: list, create, edit, delete (with explicit confirmation) and audit trail.
 *
 * Record changes invalidate `RECORD_DEPENDENT_KEYS` (today, records, timer, effort, plan, ai, audit). Completing a
 * plan block never creates a record and recording time never completes a block; those are separate mutations.
 */
import { RECORD_DEPENDENT_KEYS, qk, useApiMutation, useApiQuery, type ApiQueryOptions } from './hooks';
import type { RecordAuditTrail, RecordCreatePayload, RecordItem, RecordList, RecordPatchPayload } from './models';

export interface RecordsParams {
  /** Local date YYYY-MM-DD. With neither start/end nor block_id the backend returns the last 30 days. */
  start?: string;
  end?: string;
  block_id?: string;
}

export function useRecords(params: RecordsParams = {}, options: ApiQueryOptions<RecordList> = {}) {
  return useApiQuery<RecordList>(qk.records({ ...params }), '/records', { query: { ...params }, ...options });
}

export function useCreateRecord() {
  return useApiMutation<RecordCreatePayload, RecordItem>({
    method: 'POST',
    path: '/records',
    invalidate: RECORD_DEPENDENT_KEYS,
  });
}

/** PATCH semantics: only the provided fields change. Edits are audited server-side. */
export function useUpdateRecord() {
  return useApiMutation<{ id: string; patch: RecordPatchPayload }, RecordItem>({
    method: 'PATCH',
    path: (v) => `/records/${encodeURIComponent(v.id)}`,
    body: (v) => v.patch,
    invalidate: RECORD_DEPENDENT_KEYS,
  });
}

/** Soft delete. `confirm` is typed as the literal `true`: callers must have asked the user first. */
export function useDeleteRecord() {
  return useApiMutation<{ id: string; confirm: true }, RecordItem>({
    method: 'DELETE',
    path: (v) => `/records/${encodeURIComponent(v.id)}`,
    body: (v) => ({ confirm: v.confirm }),
    invalidate: RECORD_DEPENDENT_KEYS,
  });
}

export function useRecordAudit(id: string | null | undefined, options: ApiQueryOptions<RecordAuditTrail> = {}) {
  return useApiQuery<RecordAuditTrail>(qk.recordAudit(id ?? ''), `/records/${encodeURIComponent(id ?? '')}/audit`, {
    enabled: Boolean(id),
    ...options,
  });
}
