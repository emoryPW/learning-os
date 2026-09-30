/**
 * Editable confirmation of a stopped timer. Only confirming creates a record; until then the draft is pending and
 * not in any statistics. Time the backend could not vouch for (a long gap, a sleeping laptop) is shown separately
 * and is left out unless the user explicitly includes it.
 */
import { useId, useState, type FormEvent } from 'react';
import {
  LONG_TIMER_SECONDS,
  useConfirmTimer,
  useDiscardTimer,
  useSettings,
  type AmbiguousTimeDetails,
  type RecordItem,
  type SegmentInput,
  type TimerConfirmBody,
  type TimerOut,
} from '../../api';
import { formatDuration } from '../../lib/format';
import { DEFAULT_TZ, timeInTz, todayInTz } from '../../lib/time';
import { Button, Dialog, ErrorNotice, Input, Segmented, Select, Textarea } from '../ui';
import { ambiguousTime, errorCode, RecordErrorNotice } from './errors';
import { CATEGORY_OPTIONS, defaultLevelForDepth } from './labels';
import { LevelPicker } from './LevelPicker';
import type { RecordBlockOption } from './RecordDialog';
import { hasTimeErrors, timeToPayload, TimeFields, validateTime, type TimeValue } from './TimeFields';

export interface TimerConfirmDialogProps {
  timer: TimerOut | null;
  open: boolean;
  onClose: () => void;
  /** Level preselected in the form; by default derived from the linked block's depth. */
  defaultLevel?: string;
  /** Plan blocks, used to find the linked block's depth. */
  blocks?: readonly RecordBlockOption[];
  timezone?: string;
  onConfirmed?: (record: RecordItem) => void;
  onDiscarded?: () => void;
}

type TimeMode = 'segments' | 'manual';

function localPoint(iso: string, tz: string): { date: string; time: string } {
  return { date: todayInTz(tz, iso), time: timeInTz(iso, tz) };
}

function closedSegments(timer: TimerOut): SegmentInput[] {
  return timer.segments.flatMap((s) => (s.end_utc ? [{ start_utc: s.start_utc, end_utc: s.end_utc }] : []));
}

function timeFromTimer(timer: TimerOut, tz: string): TimeValue {
  const segs = closedSegments(timer);
  const startIso = segs[0]?.start_utc ?? timer.started_utc;
  const endIso = segs[segs.length - 1]?.end_utc ?? timer.stopped_utc ?? timer.started_utc;
  const start = localPoint(startIso, tz);
  const end = localPoint(endIso, tz);
  const crosses = end.date !== start.date;
  return {
    date: start.date,
    start: start.time,
    end: end.time,
    crossesMidnight: crosses,
    endDate: crosses ? end.date : '',
    fold: null,
    endFold: null,
  };
}

function rangeText(startIso: string, endIso: string, tz: string): string {
  const a = localPoint(startIso, tz);
  const b = localPoint(endIso, tz);
  return `${a.date} ${a.time}–${b.date === a.date ? '' : `${b.date} `}${b.time}`;
}

export function TimerConfirmDialog(props: TimerConfirmDialogProps) {
  if (!props.open || !props.timer) return null;
  return <TimerConfirmForm key={props.timer.id} {...props} timer={props.timer} />;
}

function TimerConfirmForm({
  timer,
  onClose,
  defaultLevel,
  blocks,
  timezone,
  onConfirmed,
  onDiscarded,
}: TimerConfirmDialogProps & { timer: TimerOut }) {
  const tz = timezone ?? DEFAULT_TZ;
  const formId = useId();
  const includeId = useId();
  const block = timer.block_id ? blocks?.find((b) => b.id === timer.block_id) : undefined;
  const [mode, setMode] = useState<TimeMode>('segments');
  const [time, setTime] = useState<TimeValue>(() => timeFromTimer(timer, tz));
  const [includeUncertain, setIncludeUncertain] = useState(false);
  const [level, setLevel] = useState(defaultLevel ?? defaultLevelForDepth(block?.depth));
  const [category, setCategory] = useState<string>(timer.category ?? block?.category ?? '');
  const [title, setTitle] = useState(timer.title ?? '');
  const [note, setNote] = useState('');
  const [link, setLink] = useState('');
  const [tried, setTried] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [ambiguous, setAmbiguous] = useState<AmbiguousTimeDetails | null>(null);
  const [askDiscard, setAskDiscard] = useState(false);

  const settings = useSettings();
  const confirm = useConfirmTimer();
  const discard = useDiscardTimer();
  const busy = confirm.isPending || discard.isPending;

  const uncertain = timer.uncertain && timer.uncertain.seconds > 0 ? timer.uncertain : null;
  const countedSeconds = timer.segments.reduce((sum, s) => sum + s.seconds, 0);
  const isLong = !uncertain && countedSeconds >= LONG_TIMER_SECONDS;
  const timeErrors = tried && mode === 'manual' ? validateTime(time) : {};
  const categoryError = tried && !category ? '请选择一个主类别。' : undefined;
  const linkError = errorCode(error) === 'invalid_output_link' && error instanceof Error ? error.message : undefined;

  function buildBody(): TimerConfirmBody {
    const body: TimerConfirmBody = { level, category };
    if (title.trim()) body.title = title.trim();
    if (note.trim()) body.note = note.trim();
    if (link.trim()) body.output_link = link.trim();
    if (mode === 'manual') Object.assign(body, timeToPayload(time));
    else if (includeUncertain && uncertain) {
      body.segments = [...closedSegments(timer), { start_utc: uncertain.start_utc, end_utc: uncertain.end_utc }];
    }
    return body;
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setTried(true);
    setError(null);
    if ((mode === 'manual' && hasTimeErrors(validateTime(time))) || !category) return;
    try {
      const result = await confirm.mutateAsync({ id: timer.id, ...buildBody() });
      onConfirmed?.(result.record as RecordItem);
      onClose();
    } catch (err) {
      setError(err);
      setAmbiguous(ambiguousTime(err));
    }
  }

  async function onDiscard() {
    setError(null);
    try {
      await discard.mutateAsync({ id: timer.id });
      setAskDiscard(false);
      onDiscarded?.();
      onClose();
    } catch (err) {
      setAskDiscard(false);
      setError(err);
    }
  }

  const firstStart = localPoint(timer.segments[0]?.start_utc ?? timer.started_utc, tz);

  return (
    <>
      <Dialog
        open
        onClose={onClose}
        title="核对并确认这段计时"
        description="确认后才会成为一条正式投入记录。暂停的时间不计入。"
        size="md"
        footer={
          <>
            <Button variant="ghost" onClick={() => setAskDiscard(true)} disabled={busy}>
              放弃这段计时
            </Button>
            <Button variant="ghost" onClick={onClose} disabled={busy}>
              稍后再说
            </Button>
            <Button variant="primary" type="submit" form={formId} loading={confirm.isPending}>
              确认记录
            </Button>
          </>
        }
      >
        <form id={formId} className="rec-form" onSubmit={onSubmit} noValidate>
          <p className="rec-summary" data-testid="timer-summary">
            {timer.block_title ?? timer.title ?? '临时工作'} · 计时 {formatDuration(countedSeconds)}（不含暂停） · 开始于{' '}
            {firstStart.date} {firstStart.time}
            {timer.segments.length > 1 ? ` · ${timer.segments.length} 段` : ''}
          </p>

          {uncertain && (
            <div className="notice rec-uncertain" role="note" data-testid="uncertain-notice">
              <p className="notice-title">长时间未停止或电脑休眠，请检查记录</p>
              <p>
                {rangeText(uncertain.start_utc, uncertain.end_utc, tz)}（约 {formatDuration(uncertain.seconds)}
                ）无法确认你是否在投入，默认不计入。
              </p>
              {mode === 'segments' && (
                <div className="rec-check">
                  <input
                    id={includeId}
                    type="checkbox"
                    checked={includeUncertain}
                    onChange={(e) => setIncludeUncertain(e.target.checked)}
                    disabled={busy}
                  />
                  <label htmlFor={includeId}>这段时间我确实在投入，把它计入</label>
                </div>
              )}
            </div>
          )}

          {isLong && (
            <div className="notice rec-uncertain" role="note" data-testid="long-notice">
              <p className="notice-title">长时间未停止或电脑休眠，请检查记录</p>
              <p>
                这段计时已计入 {formatDuration(countedSeconds)}，超过 {LONG_TIMER_SECONDS / 3600} 小时。如果中间并没有一直在投入，请切换到「手动修改起止时间」改成实际的起止时间；确认后按你填写的时间记录。
              </p>
            </div>
          )}

          <Segmented<TimeMode>
            label="时间来源"
            showLabel
            options={[
              { value: 'segments', label: '按计时片段（推荐）' },
              { value: 'manual', label: '手动修改起止时间' },
            ]}
            value={mode}
            onChange={(m) => {
              setMode(m);
              setAmbiguous(null);
            }}
          />
          {mode === 'manual' && (
            <>
              <p className="field-hint">手动起止时间会记为一整段连续时间，其中的暂停也会被计入，请按实际情况修改。</p>
              <TimeFields
                value={time}
                onChange={(next) => {
                  setAmbiguous(null);
                  setTime(next);
                }}
                errors={timeErrors}
                ambiguous={ambiguous}
                disabled={busy}
              />
            </>
          )}

          <LevelPicker value={level} onChange={setLevel} levels={settings.data?.effort_levels} />
          <Select
            label="类别"
            required
            value={category}
            onChange={(e) => setCategory(e.target.value)}
            error={categoryError}
            disabled={busy}
          >
            <option value="" disabled>
              请选择类别
            </option>
            {CATEGORY_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </Select>
          <Input label="标题（可选）" value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} disabled={busy} />
          <Textarea label="备注（可选，默认不导出）" rows={2} value={note} onChange={(e) => setNote(e.target.value)} disabled={busy} />
          <Input
            label="产出链接（可选）"
            type="url"
            inputMode="url"
            placeholder="https://"
            value={link}
            onChange={(e) => setLink(e.target.value)}
            error={linkError}
            disabled={busy}
          />
          {!linkError && <RecordErrorNotice error={error} title="没有确认" />}
        </form>
      </Dialog>

      <Dialog
        open={askDiscard}
        onClose={() => setAskDiscard(false)}
        title="放弃这段计时？"
        description="放弃后这段计时不会被记录，也不会出现在任何统计里。这个操作不能撤销。"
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
      >
        {discard.isError && <ErrorNotice error={discard.error} title="没有放弃" />}
      </Dialog>
    </>
  );
}
