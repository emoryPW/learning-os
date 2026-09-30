/**
 * Timer hooks.
 *
 * The timer lives in SQLite; the browser only looks at it:
 * - `useTimer()` polls GET /timer every 5 s while the tab is visible, refetches on focus / visibilitychange and
 *   listens for changes made in other tabs (BroadcastChannel, falling back to the `storage` event).
 * - While a RUNNING timer exists and the tab is visible, a heartbeat is POSTed about every 45 s. The server does
 *   not let a heartbeat legitimise a long gap (a stale timer stays stale), so this cannot turn a sleeping laptop
 *   into effort.
 * - `useTimerDisplay()` derives elapsed time from the server's timestamps plus a server-clock offset. It is never
 *   a "+1 per second" counter, so sleeping, throttled tabs and refreshes cannot make it drift.
 */
import { useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useEffect, useReducer } from 'react';
import { api } from './client';
import { RECORD_DEPENDENT_KEYS, qk, useApiMutation, useApiQuery, type ApiQueryOptions } from './hooks';
import type {
  TimerActionResult,
  TimerConfirmBody,
  TimerConfirmResult,
  TimerOut,
  TimerStartBody,
  TimerState,
  TimerStatus,
} from './models';
import { getServerOffsetMs, noteServerNow } from './serverClock';

export const TIMER_POLL_MS = 5_000;
export const TIMER_HEARTBEAT_MS = 45_000;
export const TIMER_CHANNEL = 'lo-timer';
export const TIMER_STORAGE_KEY = 'lo_timer_signal';
/** Seconds after the last heartbeat that still count as trustworthy for a stale timer (mirrors the backend). */
export const TIMER_GRACE_SECONDS = 90;
const DEFAULT_STALE_MINUTES = 20;
/** Counted time after which a timer gets a "please check" notice even while it keeps sending heartbeats. */
export const LONG_TIMER_SECONDS = 8 * 3600;

// =============================================================================================
// Cross-tab sync
// =============================================================================================

export interface TimerSyncMessage {
  type: 'timer-changed';
  /** Id of the tab that made the change (a tab ignores its own messages). */
  source: string;
  at: number;
}

interface ChannelLike {
  postMessage(message: unknown): void;
  close(): void;
  onmessage: ((event: { data: unknown }) => void) | null;
}

interface StorageLike {
  setItem(key: string, value: string): void;
}

export interface TimerSyncEnv {
  /** BroadcastChannel constructor, when the browser has one. */
  BroadcastChannel?: (new (name: string) => ChannelLike) | undefined;
  /** localStorage-like object used for the fallback signal. */
  storage?: StorageLike | null;
  /** Where `storage` events arrive (normally `window`). */
  eventTarget?: Pick<Window, 'addEventListener' | 'removeEventListener'> | null;
}

const TAB_ID = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

/** The id of this browser tab, as used in sync messages. Exposed for tests. */
export function getTabId(): string {
  return TAB_ID;
}

function defaultSyncEnv(): TimerSyncEnv {
  let storage: Storage | null = null;
  try {
    storage = typeof window !== 'undefined' ? window.localStorage : null;
  } catch {
    storage = null;
  }
  return {
    BroadcastChannel:
      typeof BroadcastChannel !== 'undefined' ? (BroadcastChannel as unknown as TimerSyncEnv['BroadcastChannel']) : undefined,
    storage,
    eventTarget: typeof window !== 'undefined' ? window : null,
  };
}

function isSyncMessage(value: unknown): value is TimerSyncMessage {
  return (
    typeof value === 'object' &&
    value !== null &&
    (value as { type?: unknown }).type === 'timer-changed' &&
    typeof (value as { source?: unknown }).source === 'string'
  );
}

/** Tell the other tabs that the timer changed. Never throws. */
export function broadcastTimerChange(env: TimerSyncEnv = defaultSyncEnv()): void {
  const message: TimerSyncMessage = { type: 'timer-changed', source: TAB_ID, at: Date.now() };
  try {
    if (env.BroadcastChannel) {
      const channel = new env.BroadcastChannel(TIMER_CHANNEL);
      channel.postMessage(message);
      channel.close();
      return;
    }
    // Fallback: a `storage` event fires in the OTHER tabs whenever this value changes. The value carries a
    // random part so consecutive signals always differ. It is a wake-up signal, not stored data.
    env.storage?.setItem(TIMER_STORAGE_KEY, JSON.stringify({ ...message, n: Math.random() }));
  } catch {
    /* sync is best-effort; polling catches up within a few seconds */
  }
}

/** Calls `onChange` when ANOTHER tab reports a timer change. Returns an unsubscribe function. */
export function subscribeTimerChanges(onChange: () => void, env: TimerSyncEnv = defaultSyncEnv()): () => void {
  try {
    if (env.BroadcastChannel) {
      const channel = new env.BroadcastChannel(TIMER_CHANNEL);
      channel.onmessage = (event) => {
        if (isSyncMessage(event.data) && event.data.source !== TAB_ID) onChange();
      };
      return () => {
        channel.onmessage = null;
        channel.close();
      };
    }
    const target = env.eventTarget;
    if (!target) return () => undefined;
    const handler = (event: Event) => {
      const e = event as StorageEvent;
      if (e.key !== TIMER_STORAGE_KEY || !e.newValue) return;
      try {
        const parsed: unknown = JSON.parse(e.newValue);
        if (isSyncMessage(parsed) && parsed.source !== TAB_ID) onChange();
      } catch {
        /* ignore malformed signals */
      }
    };
    target.addEventListener('storage', handler);
    return () => target.removeEventListener('storage', handler);
  } catch {
    return () => undefined;
  }
}

// =============================================================================================
// Cache helpers
// =============================================================================================

type TimerSnapshot = Pick<TimerState, 'active' | 'pending' | 'server_now' | 'stale_minutes'>;

/** Puts the state returned by a timer action into the cache right away (no waiting for the next poll). */
export function applyTimerSnapshot(queryClient: QueryClient, result: TimerSnapshot): void {
  noteServerNow(result.server_now);
  queryClient.setQueryData<TimerState>(qk.timer(), {
    active: result.active,
    pending: result.pending,
    server_now: result.server_now,
    stale_minutes: result.stale_minutes,
  });
}

const TIMER_CHANGE_KEYS: readonly (readonly string[])[] = [['timer'], ['today']];

function refreshTimerViews(queryClient: QueryClient, keys: readonly (readonly unknown[])[] = TIMER_CHANGE_KEYS): void {
  for (const key of keys) void queryClient.invalidateQueries({ queryKey: key });
}

function isVisible(): boolean {
  return typeof document === 'undefined' || document.visibilityState !== 'hidden';
}

// =============================================================================================
// Background loop (heartbeat + wake-up refetch + cross-tab listener), one per tab
// =============================================================================================

export interface TimerBackgroundDeps {
  queryClient: QueryClient;
  heartbeatMs?: number;
  syncEnv?: TimerSyncEnv;
  visible?: () => boolean;
  sendHeartbeat?: () => Promise<TimerActionResult>;
}

/**
 * Starts the heartbeat, the wake-up refetches and the cross-tab listener. Returns a stop function.
 * Use `useTimer()` (ref-counted) instead of calling this directly in components.
 */
export function startTimerBackground(deps: TimerBackgroundDeps): () => void {
  const { queryClient } = deps;
  const visible = deps.visible ?? isVisible;
  const heartbeatMs = deps.heartbeatMs ?? TIMER_HEARTBEAT_MS;
  const sendHeartbeat = deps.sendHeartbeat ?? (() => api.post<TimerActionResult>('/timer/heartbeat'));

  const onWake = () => {
    if (visible()) refreshTimerViews(queryClient);
  };
  const hasDocument = typeof document !== 'undefined';
  const hasWindow = typeof window !== 'undefined';
  if (hasDocument) document.addEventListener('visibilitychange', onWake);
  if (hasWindow) {
    window.addEventListener('focus', onWake);
    window.addEventListener('pageshow', onWake);
    window.addEventListener('online', onWake);
  }

  const unsubscribeSync = subscribeTimerChanges(() => {
    // Another tab started, paused, stopped or confirmed a timer: show it now, not at the next poll.
    refreshTimerViews(queryClient, [['timer'], ['today'], ['records'], ['effort'], ['plan']]);
  }, deps.syncEnv);

  let inFlight = false;
  const heartbeat = window.setInterval(() => {
    if (inFlight || !visible()) return;
    const state = queryClient.getQueryData<TimerState>(qk.timer());
    if (state?.active?.status !== 'running') return;
    inFlight = true;
    sendHeartbeat()
      .then((result) => applyTimerSnapshot(queryClient, result))
      .catch(() => {
        /* the next poll shows the real state; a missed heartbeat only matters after the stale threshold */
      })
      .finally(() => {
        inFlight = false;
      });
  }, heartbeatMs);

  return () => {
    window.clearInterval(heartbeat);
    unsubscribeSync();
    if (hasDocument) document.removeEventListener('visibilitychange', onWake);
    if (hasWindow) {
      window.removeEventListener('focus', onWake);
      window.removeEventListener('pageshow', onWake);
      window.removeEventListener('online', onWake);
    }
  };
}

let backgroundUsers = 0;
let stopBackground: (() => void) | null = null;

function acquireTimerBackground(queryClient: QueryClient): () => void {
  backgroundUsers += 1;
  if (backgroundUsers === 1) stopBackground = startTimerBackground({ queryClient });
  let released = false;
  return () => {
    if (released) return;
    released = true;
    backgroundUsers -= 1;
    if (backgroundUsers === 0) {
      stopBackground?.();
      stopBackground = null;
    }
  };
}

// =============================================================================================
// Reads
// =============================================================================================

export interface UseTimerResult {
  state: TimerState | undefined;
  /** The running or paused timer, if any (at most one exists, across all tabs). */
  active: TimerOut | null;
  /** Stopped timers waiting for the user to confirm or discard them. They are not in any statistics. */
  pending: TimerOut[];
  staleMinutes: number;
  isLoading: boolean;
  isError: boolean;
  error: Error | null;
  refetch: () => void;
}

/** Live timer state. Safe to call from several components: polling is deduplicated, the heartbeat runs once. */
export function useTimer(options: ApiQueryOptions<TimerState> = {}): UseTimerResult {
  const queryClient = useQueryClient();
  useEffect(() => acquireTimerBackground(queryClient), [queryClient]);
  const query = useApiQuery<TimerState>(qk.timer(), '/timer', {
    staleTime: 0,
    refetchInterval: () => (isVisible() ? TIMER_POLL_MS : false),
    refetchOnWindowFocus: 'always',
    tap: (data) => noteServerNow(data.server_now),
    ...options,
  });
  return {
    state: query.data,
    active: query.data?.active ?? null,
    pending: query.data?.pending ?? [],
    staleMinutes: query.data?.stale_minutes ?? DEFAULT_STALE_MINUTES,
    isLoading: query.isLoading,
    isError: query.isError,
    error: query.error,
    refetch: () => void query.refetch(),
  };
}

// =============================================================================================
// Display (derived from server timestamps, never a naive counter)
// =============================================================================================

export interface TimerDisplay {
  status: TimerStatus | null;
  /** Counted seconds (pauses excluded). Fractional; round only for display. */
  elapsedSeconds: number;
  /** `MM:SS`, or `H:MM:SS` from one hour on. */
  clock: string;
  running: boolean;
  paused: boolean;
  /** No sign of life for longer than the stale threshold (sleep, suspended browser ...). */
  stale: boolean;
  /** Time the app cannot vouch for; never counted unless the user explicitly includes it. */
  uncertainSeconds: number;
  /** Counted time reached `LONG_TIMER_SECONDS`; a review prompt only, it changes neither counting nor confirming. */
  longRunning: boolean;
  /** The user should look at this timer before it turns into a record. */
  needsCheck: boolean;
}

export function formatClock(seconds: number): string {
  const total = Math.max(0, Math.floor(Number.isFinite(seconds) ? seconds : 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const mm = String(m).padStart(2, '0');
  const ss = String(s).padStart(2, '0');
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

function parseMs(value: string | null | undefined): number | null {
  if (!value) return null;
  const ms = Date.parse(value);
  return Number.isNaN(ms) ? null : ms;
}

const EMPTY_DISPLAY: TimerDisplay = {
  status: null,
  elapsedSeconds: 0,
  clock: '00:00',
  running: false,
  paused: false,
  stale: false,
  uncertainSeconds: 0,
  longRunning: false,
  needsCheck: false,
};

/**
 * Pure derivation of what to show for `timer` when the server's clock reads `serverNowMs`.
 * - closed segments count as the server measured them;
 * - a running timer adds `serverNow - open_since` (so refresh/sleep/throttling cannot drift);
 * - a stale running timer is frozen at last-seen + grace and the rest is reported as uncertain;
 * - paused, pending and finished timers never grow.
 */
export function computeTimerDisplay(
  timer: TimerOut | null | undefined,
  serverNowMs: number,
  staleMinutes: number = DEFAULT_STALE_MINUTES,
): TimerDisplay {
  if (!timer) return EMPTY_DISPLAY;
  const running = timer.status === 'running';
  const paused = timer.status === 'paused';

  const closedSeconds = timer.segments.reduce((sum, seg) => (seg.end_utc === null ? sum : sum + seg.seconds), 0);
  const openSinceMs = parseMs(timer.open_since_utc);

  let elapsed = timer.elapsed_seconds;
  let stale = timer.stale;
  let uncertain = timer.uncertain?.seconds ?? 0;

  if (running && openSinceMs !== null) {
    const lastSeenMs = parseMs(timer.last_seen_utc);
    const clientStale = lastSeenMs !== null && serverNowMs - lastSeenMs > staleMinutes * 60_000;
    if (timer.stale || clientStale) {
      // Trustworthy time ends shortly after the last sign of life.
      const cutoffMs = Math.min(
        timer.stale && timer.uncertain ? (parseMs(timer.uncertain.start_utc) ?? serverNowMs) : (lastSeenMs ?? serverNowMs) + TIMER_GRACE_SECONDS * 1000,
        serverNowMs,
      );
      elapsed = closedSeconds + Math.max(0, cutoffMs - openSinceMs) / 1000;
      uncertain = Math.max(0, serverNowMs - cutoffMs) / 1000;
      stale = true;
    } else {
      elapsed = closedSeconds + Math.max(0, serverNowMs - openSinceMs) / 1000;
      uncertain = 0;
    }
  }

  const longRunning = elapsed >= LONG_TIMER_SECONDS;
  return {
    status: timer.status,
    elapsedSeconds: elapsed,
    clock: formatClock(elapsed),
    running,
    paused,
    stale,
    uncertainSeconds: uncertain,
    longRunning,
    needsCheck: stale || uncertain > 0 || longRunning,
  };
}

export interface TimerDisplayOptions {
  /** Server minus client clock, in ms. Defaults to the offset learnt from the latest server response. */
  offsetMs?: number;
  /** Stale threshold in minutes (from the `stale_minutes` of the timer state). */
  staleMinutes?: number;
  /** Re-render interval while running. The value is recomputed from the clock each time, so it cannot drift. */
  tickMs?: number;
  /** Client clock, injectable for tests. */
  now?: () => number;
}

/** Live display values for a timer. Re-renders every second while the timer is running and on wake-up. */
export function useTimerDisplay(timer: TimerOut | null | undefined, options: TimerDisplayOptions = {}): TimerDisplay {
  const [, rerender] = useReducer((n: number) => n + 1, 0);
  const running = timer?.status === 'running';
  const tickMs = options.tickMs ?? 1_000;

  useEffect(() => {
    if (!running) return undefined;
    const id = window.setInterval(rerender, tickMs);
    const wake = () => rerender();
    document.addEventListener('visibilitychange', wake);
    window.addEventListener('focus', wake);
    window.addEventListener('pageshow', wake);
    return () => {
      window.clearInterval(id);
      document.removeEventListener('visibilitychange', wake);
      window.removeEventListener('focus', wake);
      window.removeEventListener('pageshow', wake);
    };
  }, [running, tickMs]);

  const clientNow = options.now ? options.now() : Date.now();
  const offset = options.offsetMs ?? getServerOffsetMs();
  return computeTimerDisplay(timer, clientNow + offset, options.staleMinutes);
}

// =============================================================================================
// Actions
// =============================================================================================

/** Shared success/error handling for every timer action: cache, other tabs, dependent queries. */
function useTimerActionEffects(extraKeys: readonly (readonly unknown[])[] = []) {
  const queryClient = useQueryClient();
  return {
    onSuccess: (result: TimerSnapshot) => {
      applyTimerSnapshot(queryClient, result);
      broadcastTimerChange();
      refreshTimerViews(queryClient, [...TIMER_CHANGE_KEYS, ...extraKeys]);
    },
    // A rejected action usually means another tab changed the timer (409): resync instead of guessing.
    onError: () => refreshTimerViews(queryClient),
  };
}

/** Starts a timer. A second start while one is active fails with 409 `timer_already_active` (the active timer is in `details`). */
export function useStartTimer() {
  const effects = useTimerActionEffects();
  return useApiMutation<TimerStartBody | void, TimerActionResult>({
    method: 'POST',
    path: '/timer/start',
    body: (v) => (v as TimerStartBody | undefined) ?? undefined,
    onError: effects.onError,
    onSuccess: (result) => effects.onSuccess(result),
  });
}

export function usePauseTimer() {
  const effects = useTimerActionEffects();
  return useApiMutation<void, TimerActionResult>({
    method: 'POST',
    path: '/timer/pause',
    onError: effects.onError,
    onSuccess: (result) => effects.onSuccess(result),
  });
}

export function useResumeTimer() {
  const effects = useTimerActionEffects();
  return useApiMutation<void, TimerActionResult>({
    method: 'POST',
    path: '/timer/resume',
    onError: effects.onError,
    onSuccess: (result) => effects.onSuccess(result),
  });
}

/** Stops the timer into a pending draft. Nothing reaches the statistics until the draft is confirmed. */
export function useStopTimer() {
  const effects = useTimerActionEffects();
  return useApiMutation<void, TimerActionResult>({
    method: 'POST',
    path: '/timer/stop',
    onError: effects.onError,
    onSuccess: (result) => effects.onSuccess(result),
  });
}

/** Explicit heartbeat (normally sent by the background loop of `useTimer`). */
export function useTimerHeartbeat() {
  const queryClient = useQueryClient();
  return useMutation<TimerActionResult, Error, void>({
    mutationFn: () => api.post<TimerActionResult>('/timer/heartbeat'),
    onSuccess: (result) => applyTimerSnapshot(queryClient, result),
  });
}

/**
 * Confirms a pending draft with the (edited) form values, creating one record. Uses the same validation as a
 * manual record, so overlaps, future ends and DST ambiguity are rejected here too.
 */
export function useConfirmTimer() {
  const queryClient = useQueryClient();
  return useApiMutation<{ id: string } & TimerConfirmBody, TimerConfirmResult>({
    method: 'POST',
    path: (v) => `/timer/${encodeURIComponent(v.id)}/confirm`,
    body: ({ id: _id, ...rest }) => rest,
    invalidate: RECORD_DEPENDENT_KEYS,
    onSuccess: (result) => {
      applyTimerSnapshot(queryClient, result);
      broadcastTimerChange();
    },
  });
}

/** Gives up a running, paused or pending timer. Nothing is recorded. */
export function useDiscardTimer() {
  const effects = useTimerActionEffects();
  return useApiMutation<{ id: string }, TimerActionResult>({
    method: 'POST',
    path: (v) => `/timer/${encodeURIComponent(v.id)}/discard`,
    body: () => undefined,
    onError: effects.onError,
    onSuccess: (result) => effects.onSuccess(result),
  });
}
