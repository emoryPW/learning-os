import { useQueryClient } from '@tanstack/react-query';
import { useEffect, type ReactNode } from 'react';
import { dropUserData, markLoggedOut, onAuthLost, useSession } from '../api';
import { dropLoginFragment } from '../lib/loginFragment';
import { LoginGate } from './LoginGate';
import { ErrorNotice } from './ui/ErrorNotice';
import { Spinner } from './ui/Spinner';

/**
 * Nothing behind this component runs, and so no page request is sent, until GET /session says the browser is logged
 * in. Losing the login later (a 401 `login_required` from any request, a logout, another tab's logout seen on the
 * next refetch) empties the query cache and returns to the login screen.
 */
export function AuthGate({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const session = useSession();
  const known = session.data !== undefined;
  const authenticated = session.data?.authenticated === true;

  useEffect(() => onAuthLost(() => markLoggedOut(queryClient)), [queryClient]);

  useEffect(() => {
    if (known && !authenticated) dropUserData(queryClient);
  }, [known, authenticated, queryClient]);

  useEffect(() => {
    // Already logged in and opened through a stale `make open` link: the key in the address is of no use any more.
    if (authenticated) dropLoginFragment();
  }, [authenticated]);

  if (session.isPending) {
    return (
      <div className="auth-gate-pending">
        <Spinner label="正在检查登录状态" />
      </div>
    );
  }
  if (!session.data) {
    return (
      <div className="container">
        <ErrorNotice error={session.error} title="无法读取应用状态" onRetry={() => void session.refetch()} />
      </div>
    );
  }
  if (!authenticated) return <LoginGate demo={session.data.demo} />;
  return <>{children}</>;
}
