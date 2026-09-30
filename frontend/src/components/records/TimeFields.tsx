/**
 * Local wall-clock time input for a record: date, start, end (24-hour HH:MM), an explicit cross-midnight switch
 * and, when the backend reports a DST-ambiguous time, a choice between its first and second occurrence.
 * Nothing is guessed: an end before the start is an error unless the user says the record crosses midnight.
 */
import { useId, type Ref } from 'react';
import type { AmbiguousTimeDetails, RecordCreatePayload } from '../../api';
import { addDays, isValidDateStr, isValidHHMM } from '../../lib/time';
import { Input, Segmented } from '../ui';

export type Fold = 0 | 1;

export interface TimeValue {
  date: string;
  start: string;
  end: string;
  crossesMidnight: boolean;
  endDate: string;
  fold: Fold | null;
  endFold: Fold | null;
}

export interface TimeErrors {
  date?: string;
  start?: string;
  end?: string;
  endDate?: string;
}

export function emptyTime(date: string): TimeValue {
  return { date, start: '', end: '', crossesMidnight: false, endDate: '', fold: null, endFold: null };
}

/** `930` / `0930` / `9:30` / `09.30` -> `09:30`; anything else is returned trimmed and left for validation. */
export function normalizeHHMM(raw: string): string {
  const text = raw.trim().replace(/[.：]/g, ':');
  let m = /^(\d{1,2}):(\d{2})$/.exec(text);
  if (!m) m = /^(\d{1,2})(\d{2})$/.exec(text);
  if (!m) return text;
  const out = `${m[1]!.padStart(2, '0')}:${m[2]}`;
  return isValidHHMM(out) ? out : text;
}

export function validateTime(v: TimeValue): TimeErrors {
  const errors: TimeErrors = {};
  const start = normalizeHHMM(v.start);
  const end = normalizeHHMM(v.end);
  if (!isValidDateStr(v.date)) errors.date = '请选择日期（YYYY-MM-DD）。';
  if (!isValidHHMM(start)) errors.start = '开始时间应为 24 小时制 HH:MM，例如 09:00。';
  if (!isValidHHMM(end)) errors.end = '结束时间应为 24 小时制 HH:MM，例如 10:30。';
  if (errors.date || errors.start || errors.end) return errors;
  if (v.crossesMidnight) {
    if (!isValidDateStr(v.endDate)) errors.endDate = '请选择结束日期。';
    else if (v.endDate <= v.date) errors.endDate = '跨午夜时，结束日期需要晚于开始日期。';
  } else if (end <= start) {
    errors.end = '结束时间需要晚于开始时间。如果这段投入跨过了午夜，请勾选「跨午夜」。';
  }
  return errors;
}

export function hasTimeErrors(errors: TimeErrors): boolean {
  return Object.values(errors).some(Boolean);
}

type TimePayload = Pick<RecordCreatePayload, 'date' | 'start_time' | 'end_time' | 'end_date' | 'fold' | 'end_fold'>;

/** The local-time part of a create/patch/confirm body (never both local input and segments). */
export function timeToPayload(v: TimeValue): TimePayload {
  const out: TimePayload = { date: v.date, start_time: normalizeHHMM(v.start), end_time: normalizeHHMM(v.end) };
  if (v.crossesMidnight) out.end_date = v.endDate;
  if (v.fold !== null) out.fold = v.fold;
  if (v.endFold !== null) out.end_fold = v.endFold;
  return out;
}

export function sameTimeValue(a: TimeValue, b: TimeValue): boolean {
  return (
    a.date === b.date &&
    normalizeHHMM(a.start) === normalizeHHMM(b.start) &&
    normalizeHHMM(a.end) === normalizeHHMM(b.end) &&
    a.crossesMidnight === b.crossesMidnight &&
    (!a.crossesMidnight || a.endDate === b.endDate) &&
    a.fold === b.fold &&
    a.endFold === b.endFold
  );
}

/** Which input an ambiguous-time error refers to. */
export function ambiguousTarget(v: TimeValue, details: AmbiguousTimeDetails): 'start' | 'end' {
  const endDate = v.crossesMidnight ? v.endDate : v.date;
  const isStart = details.date === v.date && details.time === normalizeHHMM(v.start);
  const isEnd = details.date === endDate && details.time === normalizeHHMM(v.end);
  if (isStart && (!isEnd || v.fold === null)) return 'start';
  return isEnd ? 'end' : 'start';
}

function utcClock(iso: string): string {
  return iso.length >= 16 ? iso.slice(11, 16) : iso;
}

export interface TimeFieldsProps {
  value: TimeValue;
  onChange: (next: TimeValue) => void;
  /** Shown only after the user tried to save. */
  errors?: TimeErrors;
  /** Set when the backend answered `ambiguous_local_time`. */
  ambiguous?: AmbiguousTimeDetails | null;
  disabled?: boolean;
  /** Ref to the start input, e.g. for a dialog's initial focus. */
  startRef?: Ref<HTMLInputElement>;
}

export function TimeFields({ value, onChange, errors = {}, ambiguous, disabled, startRef }: TimeFieldsProps) {
  const checkId = useId();
  // Any change to a point in time invalidates an earlier fold choice for that point.
  const set = (patch: Partial<TimeValue>) => {
    const next = { ...value, ...patch };
    if ('date' in patch || 'start' in patch) next.fold = patch.fold ?? null;
    if ('end' in patch || 'endDate' in patch || 'crossesMidnight' in patch || 'date' in patch) {
      next.endFold = patch.endFold ?? null;
    }
    onChange(next);
  };
  const target = ambiguous ? ambiguousTarget(value, ambiguous) : null;
  const foldValue = target === 'end' ? value.endFold : value.fold;

  return (
    <div className="rec-time">
      <div className="rec-time-row">
        <Input
          label="日期"
          type="date"
          value={value.date}
          onChange={(e) => set({ date: e.target.value })}
          error={errors.date}
          disabled={disabled}
          required
          fieldClassName="rec-time-date"
        />
        <Input
          ref={startRef}
          label="开始"
          inputMode="numeric"
          autoComplete="off"
          placeholder="09:00"
          maxLength={5}
          value={value.start}
          onChange={(e) => set({ start: e.target.value })}
          onBlur={() => value.start && onChange({ ...value, start: normalizeHHMM(value.start) })}
          error={errors.start}
          disabled={disabled}
          required
          fieldClassName="rec-time-clock"
        />
        <Input
          label="结束"
          inputMode="numeric"
          autoComplete="off"
          placeholder="10:30"
          maxLength={5}
          value={value.end}
          onChange={(e) => set({ end: e.target.value })}
          onBlur={() => value.end && onChange({ ...value, end: normalizeHHMM(value.end) })}
          error={errors.end}
          disabled={disabled}
          required
          fieldClassName="rec-time-clock"
        />
      </div>
      <div className="rec-check">
        <input
          id={checkId}
          type="checkbox"
          checked={value.crossesMidnight}
          disabled={disabled}
          onChange={(e) =>
            set({
              crossesMidnight: e.target.checked,
              endDate: e.target.checked
                ? value.endDate || (isValidDateStr(value.date) ? addDays(value.date, 1) : '')
                : value.endDate,
            })
          }
        />
        <label htmlFor={checkId}>跨午夜（结束在第二天或之后）</label>
      </div>
      {value.crossesMidnight && (
        <Input
          label="结束日期"
          type="date"
          value={value.endDate}
          onChange={(e) => set({ endDate: e.target.value })}
          error={errors.endDate}
          hint="跨午夜的投入会按本地日期分摊到各天。"
          disabled={disabled}
          required
          fieldClassName="rec-time-date"
        />
      )}
      {ambiguous && target && (
        <div className="rec-fold" data-testid="fold-chooser">
          <p>
            {ambiguous.date} {ambiguous.time}
            {ambiguous.timezone ? `（${ambiguous.timezone}）` : ''}
            在夏令时结束的当天出现两次，应用不会替你猜。请选择{target === 'start' ? '开始' : '结束'}时间是哪一次：
          </p>
          <Segmented<'' | '0' | '1'>
            label={`${target === 'start' ? '开始' : '结束'}时间是第几次出现`}
            options={[
              { value: '0', label: `第一次（夏令时，UTC ${utcClock(ambiguous.first_utc)}）` },
              { value: '1', label: `第二次（标准时间，UTC ${utcClock(ambiguous.second_utc)}）` },
            ]}
            value={foldValue === null ? '' : foldValue === 0 ? '0' : '1'}
            onChange={(v) => {
              const fold: Fold = v === '1' ? 1 : 0;
              onChange(target === 'end' ? { ...value, endFold: fold } : { ...value, fold });
            }}
          />
          <p className="field-hint">选好后请再保存一次。</p>
        </div>
      )}
    </div>
  );
}
