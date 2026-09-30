/** Settings, API token rotation and the audit log. */
import { EVERYTHING_KEYS, qk, useApiMutation, useApiQuery, type ApiQueryOptions } from './hooks';
import type { AuditList, Settings, SettingsPatch, TokenRotateResult } from './models';

export function useSettings(options: ApiQueryOptions<Settings> = {}) {
  return useApiQuery<Settings>(qk.settings(), '/settings', options);
}

/**
 * Partial update (omitted keys keep their value). Weights only affect records saved afterwards: every record
 * keeps the weight snapshot it was saved with. A time zone or window change can affect every view, so all
 * cached data is refreshed.
 */
export function useUpdateSettings() {
  return useApiMutation<SettingsPatch, Settings>({
    method: 'PUT',
    path: '/settings',
    invalidate: EVERYTHING_KEYS,
  });
}

/**
 * Rotates the programmatic API token. The new token is returned exactly once, in the mutation result; it is never
 * cached in a query, logged or stored in the browser.
 */
export function useRotateApiToken() {
  return useApiMutation<void, TokenRotateResult>({
    method: 'POST',
    path: '/settings/api-token/rotate',
  });
}

export interface AuditParams {
  limit?: number;
  entity?: string;
  entity_id?: string;
}

/** Recent audit rows (newest first): who changed what, with before/after. */
export function useAuditLog(params: AuditParams = {}, options: ApiQueryOptions<AuditList> = {}) {
  const query = { limit: params.limit ?? 50, entity: params.entity, entity_id: params.entity_id };
  return useApiQuery<AuditList>(qk.audit(query), '/audit', { query, ...options });
}
