import { useId } from 'react';
import { isApiError } from '../../api/client';
import { Button } from './Button';

export interface ErrorNoticeProps {
  error: unknown;
  title?: string;
  onRetry?: () => void;
}

/** Explains what went wrong (message) and how to fix it (hint). Text only, never HTML. */
export function ErrorNotice({ error, title = '出错了', onRetry }: ErrorNoticeProps) {
  const titleId = useId();
  const message = error instanceof Error && error.message ? error.message : '发生了未知错误。';
  const hint = isApiError(error) ? error.hint : null;
  const code = isApiError(error) ? error.code : null;
  return (
    <div className="notice notice-danger" role="alert" aria-labelledby={titleId}>
      <p id={titleId} className="notice-title">{title}</p>
      <p>{message}</p>
      {hint && <p className="notice-hint">{hint}</p>}
      {(code || onRetry) && (
        <div className="notice-footer">
          {code && <code className="notice-code">{code}</code>}
          {onRetry && (
            <Button size="sm" onClick={onRetry}>
              重试
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
