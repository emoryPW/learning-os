/**
 * Date/time helpers. Calendar dates are plain `YYYY-MM-DD` strings; instants are converted
 * to a local date with `Intl` using an explicit IANA time zone (never a fixed UTC offset).
 * Pure calendar arithmetic (addDays, weekStart, ...) is time-zone independent by design,
 * so DST transitions can never skip or repeat a date.
 */

export const DEFAULT_TZ = 'America/Chicago';

const WEEKDAY_LABELS_ZH = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'] as const;

const DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const HHMM_RE = /^([01]\d|2[0-3]):([0-5]\d)$/;

const formatters = new Map<string, Intl.DateTimeFormat>();

function partsFormatter(tz: string): Intl.DateTimeFormat {
  let f = formatters.get(tz);
  if (!f) {
    f = new Intl.DateTimeFormat('en-US', {
      timeZone: tz,
      hourCycle: 'h23',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    });
    formatters.set(tz, f);
  }
  return f;
}

interface LocalParts {
  year: string;
  month: string;
  day: string;
  hour: string;
  minute: string;
}

function localParts(instant: Date, tz: string): LocalParts {
  const out: Partial<LocalParts> = {};
  for (const p of partsFormatter(tz).formatToParts(instant)) {
    if (p.type === 'year' || p.type === 'month' || p.type === 'day' || p.type === 'hour' || p.type === 'minute') {
      out[p.type] = p.value;
    }
  }
  return {
    year: out.year ?? '0000',
    month: out.month ?? '00',
    day: out.day ?? '00',
    hour: out.hour ?? '00',
    minute: out.minute ?? '00',
  };
}

function toInstant(value: Date | string | number): Date {
  const d = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(d.getTime())) throw new RangeError(`无效的时间：${String(value)}`);
  return d;
}

export function isValidDateStr(value: string): boolean {
  const m = DATE_RE.exec(value);
  if (!m) return false;
  const [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])];
  const t = new Date(Date.UTC(y, mo - 1, d));
  return t.getUTCFullYear() === y && t.getUTCMonth() === mo - 1 && t.getUTCDate() === d;
}

function parseDateStr(value: string): number {
  const m = DATE_RE.exec(value);
  if (!m || !isValidDateStr(value)) throw new RangeError(`无效的日期：${value}（应为 YYYY-MM-DD）`);
  return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
}

function fromUtcMs(ms: number): string {
  const d = new Date(ms);
  const y = String(d.getUTCFullYear()).padStart(4, '0');
  const mo = String(d.getUTCMonth() + 1).padStart(2, '0');
  const da = String(d.getUTCDate()).padStart(2, '0');
  return `${y}-${mo}-${da}`;
}

const DAY_MS = 86_400_000;

/** Local calendar date of an instant in `tz` (default: now). */
export function todayInTz(tz: string = DEFAULT_TZ, now: Date | string | number = new Date()): string {
  const p = localParts(toInstant(now), tz);
  return `${p.year}-${p.month}-${p.day}`;
}

/** Local wall-clock `HH:MM` of an instant in `tz`. */
export function timeInTz(instant: Date | string | number, tz: string = DEFAULT_TZ): string {
  const p = localParts(toInstant(instant), tz);
  return `${p.hour}:${p.minute}`;
}

/** Minutes since local midnight of an instant in `tz`. */
export function minutesOfDayInTz(instant: Date | string | number, tz: string = DEFAULT_TZ): number {
  const p = localParts(toInstant(instant), tz);
  return Number(p.hour) * 60 + Number(p.minute);
}

export function addDays(date: string, days: number): string {
  if (!Number.isInteger(days)) throw new RangeError('天数必须是整数');
  return fromUtcMs(parseDateStr(date) + days * DAY_MS);
}

/** Whole calendar days from `a` to `b` (positive when b is later). */
export function daysBetween(a: string, b: string): number {
  return Math.round((parseDateStr(b) - parseDateStr(a)) / DAY_MS);
}

/** 0 = Monday ... 6 = Sunday. */
export function weekdayIndex(date: string): number {
  const sundayFirst = new Date(parseDateStr(date)).getUTCDay();
  return (sundayFirst + 6) % 7;
}

export function weekdayLabelZh(indexOrDate: number | string): string {
  const idx = typeof indexOrDate === 'number' ? indexOrDate : weekdayIndex(indexOrDate);
  const label = WEEKDAY_LABELS_ZH[idx];
  if (label === undefined) throw new RangeError(`无效的星期序号：${idx}`);
  return label;
}

/** Monday of the week containing `date`. */
export function weekStart(date: string): string {
  return addDays(date, -weekdayIndex(date));
}

/** The seven dates (Monday first) of the week containing `date`. */
export function isoWeekDates(date: string): string[] {
  const start = weekStart(date);
  return Array.from({ length: 7 }, (_, i) => addDays(start, i));
}

export interface FormatDateOptions {
  year?: boolean;
  weekday?: boolean;
}

/** `2026年11月1日`, with optional `周日` suffix; `year: false` gives `11月1日`. */
export function formatDateZh(date: string, opts: FormatDateOptions = {}): string {
  const { year = true, weekday = false } = opts;
  const ms = parseDateStr(date);
  const d = new Date(ms);
  const core = `${year ? `${d.getUTCFullYear()}年` : ''}${d.getUTCMonth() + 1}月${d.getUTCDate()}日`;
  return weekday ? `${core} ${weekdayLabelZh(date)}` : core;
}

export function isValidHHMM(value: string): boolean {
  return HHMM_RE.test(value);
}

export function hhmmToMinutes(value: string): number {
  const m = HHMM_RE.exec(value);
  if (!m) throw new RangeError(`无效的时刻：${value}（应为 HH:MM，24 小时制）`);
  return Number(m[1]) * 60 + Number(m[2]);
}

export function minutesToHHMM(minutes: number): string {
  if (!Number.isInteger(minutes) || minutes < 0 || minutes > 1439) {
    throw new RangeError(`分钟数超出一天范围：${minutes}`);
  }
  return `${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`;
}
