/** Login, logout and how a lost login session reaches the query cache. */
import { useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { login, logout } from './client';
import { qk } from './hooks';
import type { SessionState } from './models';

/** What GET /session says about a visitor without a session: nothing but `demo` and `app_version`. */
export function loggedOutSession(previous?: SessionState): SessionState {
  return {
    authenticated: false,
    demo: previous?.demo ?? false,
    app_version: previous?.app_version ?? '',
    csrf_token: null,
    timezone: null,
    plan_version: null,
    initialized: null,
  };
}

/** Forgets everything except the session itself: no plan, record or token text may outlive a login session. */
export function dropUserData(queryClient: QueryClient): void {
  const notSession = { predicate: (query: { queryKey: readonly unknown[] }) => query.queryKey[0] !== 'session' };
  void queryClient.cancelQueries(notSession);
  queryClient.removeQueries(notSession);
  queryClient.getMutationCache().clear();
}

/** Marks the cached session as logged out (used when any request reports `login_required`). */
export function markLoggedOut(queryClient: QueryClient): void {
  queryClient.setQueryData<SessionState>(qk.session(), (previous) => loggedOutSession(previous));
}

/** POST /session/login with the login key or a ticket. On success the cached session becomes the authenticated one. */
export function useLogin() {
  const queryClient = useQueryClient();
  return useMutation<SessionState, Error, string>({
    mutationFn: (key) => login(key),
    onSuccess: (session) => {
      queryClient.setQueryData(qk.session(), session);
    },
  });
}

/** POST /session/logout; the gate then shows the login screen. The server ends every browser's session, not only this one. */
export function useLogout() {
  const queryClient = useQueryClient();
  return useMutation<SessionState, Error, void>({
    mutationFn: () => logout(),
    onSuccess: (session) => {
      queryClient.setQueryData(qk.session(), session);
    },
  });
}
