/**
 * Preview → acknowledge → apply, shared by every plan change on this page (single block, template, stable phase).
 *
 * The preview is always a server dry run: the page never pre-judges conflicts or warnings itself. Applying re-sends
 * exactly what was previewed, acknowledges only the warning codes the user ticked, and pins `base_version` to the
 * previewed version so a plan that changed in between is rejected (stale) instead of silently overwritten.
 */
import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { isApiError, resultFromError, type ApplyIssue, type ApplyResult } from '../../api';

export const ACK_ERROR = 'warnings_require_ack';

export function blockingErrors(result: ApplyResult | null | undefined): ApplyIssue[] {
  return (result?.errors ?? []).filter((e) => e.code !== ACK_ERROR);
}

export function isStaleError(error: unknown, failure: ApplyResult | null): boolean {
  if (isApiError(error) && error.code === 'stale_plan_version') return true;
  return (failure?.errors ?? []).some((e) => e.code === 'stale_plan_version');
}

export interface ReviewFlow {
  preview: ApplyResult | null;
  /** The ApplyResult of a rejected real apply (422/409 with details.result). */
  failure: ApplyResult | null;
  /** Any other error (network, validation of the request body, ...). */
  error: unknown;
  busy: boolean;
  acked: readonly string[];
  setAck: (code: string, checked: boolean) => void;
  needsAck: readonly string[];
  allAcked: boolean;
  canApply: boolean;
  stale: boolean;
  runPreview: (fn: () => Promise<ApplyResult>) => Promise<ApplyResult | null>;
  runApply: (fn: (ack: string[], baseVersion: number) => Promise<ApplyResult>) => Promise<ApplyResult | null>;
  reset: () => void;
}

export function useReviewFlow(): ReviewFlow {
  const queryClient = useQueryClient();
  const [preview, setPreview] = useState<ApplyResult | null>(null);
  const [failure, setFailure] = useState<ApplyResult | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [acked, setAcked] = useState<string[]>([]);

  const needsAck = preview?.needs_ack ?? [];
  const allAcked = needsAck.every((code) => acked.includes(code));
  const stale = isStaleError(error, failure);
  const canApply =
    preview !== null && blockingErrors(preview).length === 0 && allAcked && (preview.operations ?? []).length > 0;

  function reset() {
    setPreview(null);
    setFailure(null);
    setError(null);
    setAcked([]);
  }

  async function runPreview(fn: () => Promise<ApplyResult>): Promise<ApplyResult | null> {
    setBusy(true);
    setFailure(null);
    setError(null);
    setAcked([]);
    try {
      const result = await fn();
      setPreview(result);
      return result;
    } catch (err) {
      setPreview(null);
      setError(err);
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function runApply(fn: (ack: string[], baseVersion: number) => Promise<ApplyResult>) {
    if (!preview || !canApply) return null;
    setBusy(true);
    setFailure(null);
    setError(null);
    try {
      return await fn(
        acked.filter((code) => needsAck.includes(code)),
        preview.base_version,
      );
    } catch (err) {
      const result = resultFromError(err);
      setFailure(result);
      setError(err);
      if (isStaleError(err, result)) {
        // Someone else changed the plan: refresh what the page shows so a new preview starts from the latest data.
        void queryClient.invalidateQueries({ queryKey: ['plan'] });
      }
      return null;
    } finally {
      setBusy(false);
    }
  }

  function setAck(code: string, checked: boolean) {
    setAcked((prev) => (checked ? [...new Set([...prev, code])] : prev.filter((c) => c !== code)));
  }

  return {
    preview,
    failure,
    error,
    busy,
    acked,
    setAck,
    needsAck,
    allAcked,
    canApply,
    stale,
    runPreview,
    runApply,
    reset,
  };
}
