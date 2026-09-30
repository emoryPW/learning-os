/**
 * Copy-to-clipboard with an honest fallback: when the Clipboard API is missing or refused (insecure context,
 * permissions), the text is shown in a read-only, pre-selected textarea so the user can press ⌘C themselves.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { Button, useToast } from '../../components/ui';

/** Resolves to true only when the text really reached the clipboard. */
export async function copyText(text: string): Promise<boolean> {
  try {
    const clipboard = typeof navigator !== 'undefined' ? navigator.clipboard : undefined;
    if (!clipboard || typeof clipboard.writeText !== 'function') return false;
    await clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

export interface CopyState {
  /** Text to show in the manual-copy fallback, or null when not needed. */
  fallback: string | null;
  copy: (text: string, what: string) => Promise<void>;
  dismiss: () => void;
}

export function useCopy(): CopyState {
  const toast = useToast();
  const [fallback, setFallback] = useState<string | null>(null);
  const copy = useCallback(
    async (text: string, what: string) => {
      if (await copyText(text)) {
        setFallback(null);
        toast.show(`已复制${what}`, { tone: 'success' });
      } else {
        setFallback(text);
      }
    },
    [toast],
  );
  const dismiss = useCallback(() => setFallback(null), []);
  return { fallback, copy, dismiss };
}

export function CopyFallback({ text, label, onDismiss }: { text: string; label: string; onDismiss: () => void }) {
  const ref = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    ref.current?.focus();
    ref.current?.select();
  }, [text]);
  return (
    <div className="ai-copy-fallback" role="group" aria-label={`手动复制${label}`}>
      <p className="ai-muted">
        浏览器没有允许自动复制。下面的文字已经全部选中，请按 ⌘C（Windows 为 Ctrl+C）手动复制。
      </p>
      <textarea
        ref={ref}
        className="control control-textarea ai-mono"
        aria-label={`${label}（只读，已全选）`}
        readOnly
        rows={8}
        value={text}
        onFocus={(e) => e.currentTarget.select()}
      />
      <div>
        <Button size="sm" variant="ghost" onClick={onDismiss}>
          收起
        </Button>
      </div>
    </div>
  );
}
