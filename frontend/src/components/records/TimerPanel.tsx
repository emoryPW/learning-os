/**
 * The single timer: start (from a block or ad hoc), pause/resume, stop into a pending draft, confirm or discard.
 *
 * The state lives in SQLite, so refreshing, reopening the browser or restarting the backend keeps it, and there is
 * at most one active timer across all tabs. Elapsed time is derived from server timestamps (useTimerDisplay), not
 * from a counter in this page.
 */
import { useId, useState } from 'react';
import {
  isApiError,
  useDiscardTimer,
  usePauseTimer,
  useResumeTimer,
  useStartTimer,
  useStopTimer,
  useTimer,
  useTimerDisplay,
  LONG_TIMER_SECONDS,
  type Category,
  type TimerOut,
} from '../../api';
import { formatDuration } from '../../lib/format';
import { DEFAULT_TZ, timeInTz, todayInTz } from '../../lib/time';
import { Badge, Button, Dialog, ErrorNotice, type ButtonVariant } from '../ui';
import { categoryLabel } from './labels';
import type { RecordBlockOption } from './RecordDialog';
import { TimerConfirmDialog } from './TimerConfirmDialog';

export const STALE_TIMER_TEXT = '长时间未停止或电脑休眠，请检查记录';
const LONG_TIMER_HOURS = LONG_TIMER_SECONDS / 3600;

export function timerTitle(timer: Pick<TimerOut, 'block_title' | 'title' | 'category'>): string {
  return timer.block_title || timer.title || (timer.category ? categoryLabel(timer.category) : '临时工作');
}

function activeTitle(details: Record<string, unknown> | null | undefined): string | null {
  const active = details?.active;
  if (typeof active !== 'object' || active === null) return null;
  const a = active as Partial<TimerOut>;
  return a.block_title || a.title || null;
}

// =============================================================================================
// Start button
// =============================================================================================

export interface StartTimerButtonProps {
  blockId?: string | null;
  category?: Category | string | null;
  title?: string | null;
  label?: string;
  size?: 'sm' | 'md';
  variant?: ButtonVariant;
  disabled?: boolean;
  onStarted?: (timer: TimerOut | null) => void;
}

/**
 * Starts a timer for a block (or ad hoc). When another timer is already running (maybe in another tab) the server
 * refuses and this explains which one.
 */
export function StartTimerButton({
  blockId,
  category,
  title,
  label = '开始计时',
  size = 'sm',
  variant = 'secondary',
  disabled,
  onStarted,
}: StartTimerButtonProps) {
  const start = useStartTimer();
  const [error, setError] = useState<unknown>(null);

  async function onClick() {
    setError(null);
    const body: { block_id?: string; category?: string; title?: string } = {};
    if (blockId) body.block_id = blockId;
    if (category) body.category = category;
    if (title) body.title = title;
    try {
      const result = await start.mutateAsync(body);
      onStarted?.(result.timer);
    } catch (err) {
      setError(err);
    }
  }

  let message: string | null = null;
  if (isApiError(error) && error.code === 'timer_already_active') {
    const other = activeTitle(error.details);
    message = `已经有一个计时在进行${other ? `（${other}）` : ''}。同一时间只能有一个计时，请先停止或放弃它。`;
  } else if (error instanceof Error) {
    message = error.message || '没能开始计时。';
  }

  return (
    <span className="rec-start">
      <Button size={size} variant={variant} onClick={() => void onClick()} loading={start.isPending} disabled={disabled}>
        {label}
      </Button>
      {message && (
        <span className="rec-inline-error" role="alert">
          {message}
        </span>
      )}
    </span>
  );
}

// =============================================================================================
// Panel
// =============================================================================================

export interface TimerPanelProps {
  /** Plan blocks, used by the confirm form (level from block depth). */
  blocks?: readonly RecordBlockOption[];
  timezone?: string;
  /** Show a "临时计时" button when no timer is active. */
  allowAdHoc?: boolean;
  /** Heading level of the panel title. */
  headingLevel?: 2 | 3;
}

function localStamp(iso: string, tz: string, today: string): string {
  const date = todayInTz(tz, iso);
  return date === today ? timeInTz(iso, tz) : `${date} ${timeInTz(iso, tz)}`;
}

export function TimerPanel({ blocks, timezone, allowAdHoc = true, headingLevel = 2 }: TimerPanelProps) {
  const tz = timezone ?? DEFAULT_TZ;
  const timer = useTimer();
  const active = timer.active;
  const display = useTimerDisplay(active, { staleMinutes: timer.staleMinutes });
  const pause = usePauseTimer();
  const resume = useResumeTimer();
  const stop = useStopTimer();
  const discard = useDiscardTimer();
  const [confirming, setConfirming] = useState<TimerOut | null>(null);
  const [askDiscard, setAskDiscard] = useState(false);
  const [actionError, setActionError] = useState<unknown>(null);
  const Heading = `h${headingLevel}` as const;
  const headingId = useId();
  const today = todayInTz(tz);

  async function run(action: () => Promise<unknown>) {
    setActionError(null);
    try {
      await action();
    } catch (err) {
      setActionError(err);
    }
  }

  async function onStop() {
    setActionError(null);
    try {
      const result = await stop.mutateAsync();
      if (result.timer) setConfirming(result.timer);
    } catch (err) {
      setActionError(err);
    }
  }

  async function onDiscard() {
    if (!active) return;
    await run(() => discard.mutateAsync({ id: active.id }));
    setAskDiscard(false);
  }

  const busy = pause.isPending || resume.isPending || stop.isPending || discard.isPending;

  return (
    <section className="rec-timer" aria-labelledby={headingId} data-testid="timer-panel">
      <div className="rec-timer-head">
        <Heading id={headingId} className="rec-timer-title">
          计时
        </Heading>
        {active && (
          <Badge tone={display.paused ? 'neutral' : display.stale || display.longRunning ? 'warning' : 'accent'}>
            {display.paused ? '已暂停' : display.stale || display.longRunning ? '需要核对' : '计时中'}
          </Badge>
        )}
      </div>

      {timer.isError && !timer.state && <ErrorNotice error={timer.error} title="读取计时失败" onRetry={timer.refetch} />}

      {active ? (
        <div className="rec-timer-active">
          <p className="rec-timer-name">{timerTitle(active)}</p>
          <p className="rec-timer-clock" role="timer" aria-label="已计入时长（不含暂停）">
            {display.clock}
          </p>
          <p className="field-hint">
            开始于 {localStamp(active.started_utc, tz, today)} · 显示的是已计入时长，暂停的时间不计入投入。
          </p>
          {display.paused && <p className="rec-timer-note">已暂停。暂停期间的时间不会计入，继续后接着计。</p>}
          {display.stale && (
            <div className="notice rec-uncertain" role="note" data-testid="stale-notice">
              <p className="notice-title">{STALE_TIMER_TEXT}</p>
              <p>
                有一段时间没有收到这个页面的心跳（可能是电脑休眠或浏览器挂起）。之后约 {formatDuration(display.uncertainSeconds)}
                无法确认，默认不计入。请停止并核对，确认时可以自己决定是否计入。
              </p>
            </div>
          )}
          {display.longRunning && !display.stale && (
            <div className="notice rec-uncertain" role="note" data-testid="long-notice">
              <p className="notice-title">{STALE_TIMER_TEXT}</p>
              <p>
                已计入 {formatDuration(display.elapsedSeconds)}，超过 {LONG_TIMER_HOURS} 小时。时间照常计算；如果中间并没有一直在投入，请停止并核对，在确认时修改起止时间即可。
              </p>
            </div>
          )}
          <div className="rec-actions">
            {display.paused ? (
              <Button onClick={() => void run(() => resume.mutateAsync())} loading={resume.isPending} disabled={busy || display.stale}>
                继续
              </Button>
            ) : (
              <Button onClick={() => void run(() => pause.mutateAsync())} loading={pause.isPending} disabled={busy || display.stale}>
                暂停
              </Button>
            )}
            <Button variant="primary" onClick={() => void onStop()} loading={stop.isPending} disabled={busy}>
              停止并核对
            </Button>
            <Button variant="ghost" onClick={() => setAskDiscard(true)} disabled={busy}>
              放弃
            </Button>
          </div>
        </div>
      ) : (
        !timer.isLoading && (
          <div className="rec-timer-idle">
            <p className="field-hint">没有进行中的计时。可以从计划块上开始计时，或者直接补记。</p>
            {allowAdHoc && <StartTimerButton label="开始临时计时" title="临时工作" />}
          </div>
        )
      )}

      {actionError != null && <ErrorNotice error={actionError} title="计时操作没有完成" />}

      {timer.pending.length > 0 && (
        <div className="rec-pending" data-testid="pending-timers">
          <p className="rec-pending-title">待确认的计时（确认前不计入统计）</p>
          <ul>
            {timer.pending.map((p) => {
              const counted = p.segments.reduce((sum, seg) => sum + seg.seconds, 0);
              const flag = p.uncertain && p.uncertain.seconds > 0 ? ' · 有待核对的时间' : counted >= LONG_TIMER_SECONDS ? ' · 时间较长，请核对' : '';
              return (
                <li key={p.id} className="rec-pending-item">
                  <span>
                    {timerTitle(p)} · {formatDuration(counted)} · 开始于 {localStamp(p.started_utc, tz, today)}
                    {flag}
                  </span>
                  <Button size="sm" onClick={() => setConfirming(p)}>
                    核对并确认
                  </Button>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      <TimerConfirmDialog
        open={confirming !== null}
        timer={confirming}
        onClose={() => setConfirming(null)}
        blocks={blocks}
        timezone={tz}
      />

      <Dialog
        open={askDiscard}
        onClose={() => setAskDiscard(false)}
        title="放弃当前计时？"
        description="这段计时不会被记录，也不会出现在任何统计里。这个操作不能撤销。"
        size="sm"
        footer={
          <>
            <Button variant="ghost" onClick={() => setAskDiscard(false)} disabled={discard.isPending}>
              保留
            </Button>
            <Button variant="danger" onClick={() => void onDiscard()} loading={discard.isPending}>
              确定放弃
            </Button>
          </>
        }
      />
    </section>
  );
}
