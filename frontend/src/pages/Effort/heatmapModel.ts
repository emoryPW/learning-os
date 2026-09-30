/**
 * Pure helpers behind the Effort heatmap: API days -> fixed-threshold grid, accessible cell text, keyboard moves.
 * Levels come from lib/heatmap (0 | <60 | 60–119 | 120–239 | >=240 minutes) and are never rescaled.
 * Only actual records colour a cell: plan data (planned minutes, block status) is ignored here on purpose.
 */
import type { EffortDay } from '../../api';
import { secondsToMinutes } from '../../lib/format';
import { buildHeatGrid, heatGridRange, heatLevel, type HeatCell, type HeatDayInput, type HeatGrid } from '../../lib/heatmap';
import { formatDateZh } from '../../lib/time';
import { dayTypeLabel } from './labels';

export type HeatMetric = 'effort' | 'raw';
export type HeatRange = '16w' | '1y';

/** 53 columns cover a full year up to this week and stay inside the backend's 400-day summary limit. */
export const RANGE_WEEKS: Record<HeatRange, number> = { '16w': 16, '1y': 53 };

export const METRIC_LABELS: Record<HeatMetric, string> = {
  effort: '加权 effort',
  raw: '原始投入分钟',
};

/** Summary request range for a view: Monday of the first column .. today (future days have no records). */
export function rangeFor(range: HeatRange, today: string): { start: string; end: string } {
  return heatGridRange(today, RANGE_WEEKS[range]);
}

export function metricSeconds(day: Pick<EffortDay, 'raw_seconds' | 'effort_seconds'>, metric: HeatMetric): number {
  return metric === 'effort' ? day.effort_seconds : day.raw_seconds;
}

/** Unrounded minutes for binning; rounding to 1e-6 only strips float noise (200 min x 0.3 = 59.99999999999999). */
function binMinutes(seconds: number): number {
  return Number.isFinite(seconds) ? Math.round((seconds / 60) * 1e6) / 1e6 : 0;
}

/** Levels are chosen from unrounded minutes, so a day just under a threshold keeps its level; rounding is display-only. */
export function toHeatInputs(days: readonly EffortDay[], metric: HeatMetric): HeatDayInput[] {
  return days.map((d) => ({
    date: d.date,
    minutes: binMinutes(metricSeconds(d, metric)),
    hasRecords: d.record_count > 0,
    dayType: d.is_rest_day ? 'recovery' : d.day_type,
  }));
}

export function buildEffortGrid(
  days: readonly EffortDay[],
  metric: HeatMetric,
  range: HeatRange,
  today: string,
): HeatGrid {
  return buildHeatGrid(toHeatInputs(days, metric), today, RANGE_WEEKS[range], { today });
}

/** Short state text; together with the numbers it carries every meaning the colours carry. */
export function cellStateText(cell: HeatCell): string {
  switch (cell.state) {
    case 'future':
      return '未来日期，还没有发生';
    case 'rest':
      return '休息日，无实际记录';
    case 'empty':
      return '无实际记录（0 分钟）';
    case 'data':
      return '有实际记录';
  }
}

/** Whole minutes, or a wording that keeps the text consistent with the colour when rounding would cross a level. */
function minutesText(seconds: number): string {
  const exact = binMinutes(seconds);
  const shown = secondsToMinutes(seconds);
  if (exact > 0 && shown === 0) return '不足 1 分钟';
  if (heatLevel(shown) !== heatLevel(exact)) return `略少于 ${shown} 分钟`;
  return `${shown} 分钟`;
}

/**
 * Tooltip / accessible name: date, today marker, day type, then raw and weighted minutes (both, whatever the
 * metric), e.g. `2026年9月28日 周一，主攻日，原始投入 270 分钟，加权 effort 165 分钟，3 条记录`.
 */
export function describeCell(cell: HeatCell, day: EffortDay | undefined): string {
  const parts = [formatDateZh(cell.date, { weekday: true })];
  if (cell.isToday) parts.push('今天');
  if (cell.state === 'future') {
    parts.push(cellStateText(cell));
    return parts.join('，');
  }
  const type = day ? dayTypeLabel(day.is_rest_day ? 'recovery' : day.day_type) : dayTypeLabel(cell.dayType);
  if (type) parts.push(type);
  if (cell.state === 'data' && day) {
    parts.push(`原始投入 ${minutesText(day.raw_seconds)}`);
    parts.push(`加权 effort ${minutesText(day.effort_seconds)}`);
    parts.push(`${day.record_count} 条记录`);
  } else {
    parts.push(cellStateText(cell));
  }
  return parts.join('，');
}

export interface GridPos {
  col: number;
  row: number;
}

export function findPos(grid: HeatGrid, date: string): GridPos | null {
  for (const [col, column] of grid.columns.entries()) {
    const row = column.cells.findIndex((c) => c?.date === date);
    if (row >= 0) return { col, row };
  }
  return null;
}

export function cellAt(grid: HeatGrid, pos: GridPos): HeatCell | null {
  return grid.columns[pos.col]?.cells[pos.row] ?? null;
}

function firstInGrid(grid: HeatGrid, fromEnd: boolean): GridPos | null {
  const cols = grid.columns.length;
  for (let i = 0; i < cols * 7; i += 1) {
    const k = fromEnd ? cols * 7 - 1 - i : i;
    const pos = { col: Math.floor(k / 7), row: k % 7 };
    if (cellAt(grid, pos)) return pos;
  }
  return null;
}

function firstInRow(grid: HeatGrid, row: number, fromEnd: boolean): GridPos | null {
  const cols = grid.columns.length;
  for (let i = 0; i < cols; i += 1) {
    const pos = { col: fromEnd ? cols - 1 - i : i, row };
    if (cellAt(grid, pos)) return pos;
  }
  return null;
}

/**
 * Keyboard target from `from`, or null when the key is not a grid key or the move leaves the grid.
 * Left/Right: previous/next week (same weekday). Up/Down: previous/next day (wrapping between weeks).
 * Home/End: first/last day of the row; Ctrl/Cmd + Home/End: first/last day of the grid.
 */
export function moveInGrid(
  grid: HeatGrid,
  from: GridPos,
  key: string,
  mods: { ctrl?: boolean } = {},
): GridPos | null {
  let target: GridPos | null;
  switch (key) {
    case 'ArrowLeft':
      target = { col: from.col - 1, row: from.row };
      break;
    case 'ArrowRight':
      target = { col: from.col + 1, row: from.row };
      break;
    case 'ArrowUp':
      target = from.row > 0 ? { col: from.col, row: from.row - 1 } : { col: from.col - 1, row: 6 };
      break;
    case 'ArrowDown':
      target = from.row < 6 ? { col: from.col, row: from.row + 1 } : { col: from.col + 1, row: 0 };
      break;
    case 'Home':
      return mods.ctrl ? firstInGrid(grid, false) : firstInRow(grid, from.row, false);
    case 'End':
      return mods.ctrl ? firstInGrid(grid, true) : firstInRow(grid, from.row, true);
    default:
      return null;
  }
  return cellAt(grid, target) ? target : null;
}
