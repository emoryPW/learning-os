/**
 * AI collaboration: context export, the copyable prompt, proposals (list/detail/create/apply/reject/rebase).
 *
 * Nothing here can change the plan without the user: `useApplyProposal` needs `confirm: true` and the warning
 * codes the user ticked in the browser (the server never reads acknowledgements from the proposal JSON).
 */
import { PLAN_DEPENDENT_KEYS, qk, useApiMutation, useApiQuery, type ApiQueryOptions } from './hooks';
import type {
  AiPrompt,
  ContextExportBody,
  ContextExportResult,
  ProposalApplyResult,
  ProposalCreateResult,
  ProposalDetail,
  ProposalDocument,
  ProposalList,
  ProposalRebaseResult,
  ProposalRejectResult,
  ProposalStatus,
} from './models';

export const DEFAULT_CONTEXT_EXPORT: ContextExportBody = {
  days_back: 14,
  days_forward: 14,
  include_notes: false,
  include_links: false,
  include_reviews: false,
};

/** Builds context.json + context.md. Private text (notes, links, reviews) is only included when ticked. */
export function useExportContext() {
  return useApiMutation<Partial<ContextExportBody>, ContextExportResult>({
    method: 'POST',
    path: '/ai/context/export',
    body: (v) => ({ ...DEFAULT_CONTEXT_EXPORT, ...v }),
  });
}

/** The "复制调整计划提示词" text, served by the backend so the UI and docs never drift. */
export function useAiPrompt(options: ApiQueryOptions<AiPrompt> = {}) {
  return useApiQuery<AiPrompt>(qk.aiPrompt(), '/ai/prompt', { staleTime: 5 * 60_000, ...options });
}

/** JSON Schema of a proposal (`proposal`) or of the exported context (`context`). */
export function useAiSchema(kind: 'proposal' | 'context', options: ApiQueryOptions<Record<string, unknown>> = {}) {
  return useApiQuery<Record<string, unknown>>(qk.aiSchema(kind), `/ai/schema/${kind}`, {
    staleTime: 5 * 60_000,
    ...options,
  });
}

export function useProposals(status?: ProposalStatus | null, options: ApiQueryOptions<ProposalList> = {}) {
  return useApiQuery<ProposalList>(qk.aiProposals(status), '/ai/proposals', {
    query: { status: status ?? undefined },
    ...options,
  });
}

/** Proposal detail with a fresh preview computed against the CURRENT plan. */
export function useProposal(id: string | null | undefined, options: ApiQueryOptions<ProposalDetail> = {}) {
  return useApiQuery<ProposalDetail>(qk.aiProposal(id ?? ''), `/ai/proposals/${encodeURIComponent(id ?? '')}`, {
    enabled: Boolean(id),
    ...options,
  });
}

/**
 * Submit a proposal document (pasted/uploaded JSON). The server validates it, stores it as pending and returns a
 * preview; the plan is not modified. Re-submitting the same proposal_id + payload is idempotent.
 */
export function useCreateProposal() {
  return useApiMutation<ProposalDocument, ProposalCreateResult>({
    method: 'POST',
    path: '/ai/proposals',
    invalidate: [['ai']],
  });
}

export interface ApplyProposalInput {
  id: string;
  /** Warning codes the user ticked in the confirmation dialog (from the preview's `needs_ack`). */
  acknowledgedWarnings: readonly string[];
  /** Literal `true`: the user has seen the preview and confirms. */
  confirm: true;
}

/** Applies a pending proposal in one transaction. A second apply of the same proposal creates nothing new. */
export function useApplyProposal() {
  return useApiMutation<ApplyProposalInput, ProposalApplyResult>({
    method: 'POST',
    path: (v) => `/ai/proposals/${encodeURIComponent(v.id)}/apply`,
    body: (v) => ({ confirm: v.confirm, acknowledged_warnings: [...v.acknowledgedWarnings] }),
    invalidate: PLAN_DEPENDENT_KEYS,
  });
}

export function useRejectProposal() {
  return useApiMutation<{ id: string }, ProposalRejectResult>({
    method: 'POST',
    path: (v) => `/ai/proposals/${encodeURIComponent(v.id)}/reject`,
    body: () => undefined,
    invalidate: [['ai']],
  });
}

/** Clones a stale proposal's operations onto the current plan version as a new pending proposal. */
export function useRebaseProposal() {
  return useApiMutation<{ id: string }, ProposalRebaseResult>({
    method: 'POST',
    path: (v) => `/ai/proposals/${encodeURIComponent(v.id)}/rebase`,
    body: () => undefined,
    invalidate: [['ai']],
  });
}
