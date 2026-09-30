/**
 * Fixed-threshold heat levels for the effort heatmap. Levels are never rescaled by the current
 * maximum, so a cell keeps its meaning from day to day. Thresholds apply to weighted effort
 * minutes and to raw minutes alike.
 */
import { addDays, daysBetween, isoWeekDates, weekStart } from './time';

export type HeatLevel = 0 | 1 | 2 | 3 | 4;

export const HEAT_LEVELS: readonly HeatLevel[] = [0, 1, 2, 3, 4];

/** Exclusive upper bounds of levels 1, 2, 3 in minutes; level 4 starts at the last value. */
export const HEAT_THRESHOLDS = [60, 120, 240] as const;

export const LEVEL_LABELS: readonly string[] = [
  '0 分钟',
  '少于 60 分钟',
  '60–119 分钟',
  '120–239 分钟',
  '240 分钟及以上',
];

/** Level for a day's minutes: 0 | (0,60) | [60,120) | [120,240) | >=240. Non-positive and NaN map to 0. */
export function heatLevel(minutes: number): HeatLevel {
  if (!(minutes > 0)) return 0;
  if (minutes < HEAT_THRESHOLDS[0]) return 1;
  if (minutes < HEAT_THRESHOLDS[1]) return 2;
  if (minutes < HEAT_THRESHOLDS[2]) return 3;
  return 4;
}

export function levelLabel(level: HeatLevel): string {
  return LEVEL_LABELS[level] ?? '';
}

export type DayType = 'focus' | 'class' | 'recovery';

/** `empty`: no records; `rest`: explicit rest day without records; `future`: after today; `data`: has records. */
export type HeatCellState = 'empty' | 'rest' | 'future' | 'data';

export interface HeatDayInput {
  date: string;
  /** Minutes in the metric currently shown (weighted effort or raw). */
  minutes: number;
  /** Whether any confirmed record exists that day; defaults to `minutes > 0`. */
  hasRecords?: boolean;
  dayType?: DayType | null;
}

export interface HeatCell {
  date: string;
  state: HeatCellState;
  /** 0 unless state is `data`. */
  level: HeatLevel;
  minutes: number;
  dayType: DayType | null;
  isToday: boolean;
}

export interface HeatColumn {
  weekStart: string;
  /** Monday..Sunday; `null` is padding for days that are neither shown data nor future. */
  cells: (HeatCell | null)[];
  /** 1..12 when this column is the first to contain a day of a new month (for axis labels), else null. */
  monthLabel: number | null;
}

export interface HeatGrid {
  start: string;
  end: string;
  today: string;
  columns: HeatColumn[];
}

/** Date range (Monday of the first column .. `endDate`) that a grid of `weeks` columns needs data for. */
export function heatGridRange(endDate: string, weeks: number): { start: string; end: string } {
  if (!Number.isInteger(weeks) || weeks < 1) throw new RangeError('周数必须是正整数');
  return { start: addDays(weekStart(endDate), -(weeks - 1) * 7), end: endDate };
}

export interface BuildHeatGridOptions {
  /** Local "today"; days after it are `future`. Defaults to `endDate`. */
  today?: string;
}

/**
 * Builds Monday-first week columns ending with the week that contains `endDate`.
 * Days without input are `empty` (never fabricated data); days after `today` are `future`;
 * days after `endDate` that are not future are padding (`null`).
 */
export function buildHeatGrid(
  days: readonly HeatDayInput[],
  endDate: string,
  weeks: number,
  opts: BuildHeatGridOptions = {},
): HeatGrid {
  const today = opts.today ?? endDate;
  const { start } = heatGridRange(endDate, weeks);
  const byDate = new Map<string, HeatDayInput>();
  for (const d of days) byDate.set(d.date, d);

  let prevMonth: number | null = null;
  const columns: HeatColumn[] = [];
  for (let w = 0; w < weeks; w += 1) {
    const colStart = addDays(start, w * 7);
    const cells = isoWeekDates(colStart).map((date): HeatCell | null => {
      if (daysBetween(today, date) > 0) {
        return { date, state: 'future', level: 0, minutes: 0, dayType: null, isToday: false };
      }
      if (daysBetween(endDate, date) > 0) return null;
      const input = byDate.get(date);
      const minutes = input && Number.isFinite(input.minutes) && input.minutes > 0 ? input.minutes : 0;
      const hasRecords = input ? (input.hasRecords ?? minutes > 0) : false;
      const dayType = input?.dayType ?? null;
      const isToday = date === today;
      if (hasRecords) {
        return { date, state: 'data', level: heatLevel(minutes), minutes, dayType, isToday };
      }
      const state: HeatCellState = dayType === 'recovery' ? 'rest' : 'empty';
      return { date, state, level: 0, minutes: 0, dayType, isToday };
    });

    const firstOfMonth = cells.find((c) => c !== null && c.date.slice(8) === '01');
    const labelMonth = Number((firstOfMonth?.date ?? colStart).slice(5, 7));
    const monthLabel = labelMonth === prevMonth ? null : labelMonth;
    prevMonth = labelMonth;

    columns.push({ weekStart: colStart, cells, monthLabel });
  }
  return { start, end: endDate, today, columns };
}
