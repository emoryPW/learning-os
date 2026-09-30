import { describe, expect, it } from 'vitest';
import {
  buildHeatGrid,
  HEAT_LEVELS,
  heatGridRange,
  heatLevel,
  LEVEL_LABELS,
  levelLabel,
  type HeatCell,
  type HeatDayInput,
} from './heatmap';

function cellAt(grid: ReturnType<typeof buildHeatGrid>, date: string): HeatCell | null {
  for (const col of grid.columns) for (const c of col.cells) if (c?.date === date) return c;
  throw new Error(`date ${date} not in grid`);
}

describe('heatLevel fixed thresholds', () => {
  it.each([
    [0, 0],
    [0.01, 1],
    [1, 1],
    [59, 1],
    [59.99, 1],
    [60, 2],
    [119, 2],
    [119.99, 2],
    [120, 3],
    [239, 3],
    [239.99, 3],
    [240, 4],
    [241, 4],
    [1000, 4],
  ])('%s minutes -> level %s', (minutes, level) => {
    expect(heatLevel(minutes)).toBe(level);
  });

  it('maps negative and NaN to level 0', () => {
    expect(heatLevel(-5)).toBe(0);
    expect(heatLevel(Number.NaN)).toBe(0);
  });

  it('is never scaled by the maximum of the data', () => {
    const small = [30, 45, 50].map(heatLevel);
    const withHugeDay = [30, 45, 50, 5000].map(heatLevel);
    expect(withHugeDay.slice(0, 3)).toEqual(small);
    expect(heatLevel(30)).toBe(1);
  });

  it('has a zh label for each of the five levels', () => {
    expect(HEAT_LEVELS).toEqual([0, 1, 2, 3, 4]);
    expect(LEVEL_LABELS).toHaveLength(5);
    expect(levelLabel(0)).toBe('0 分钟');
    expect(levelLabel(4)).toBe('240 分钟及以上');
  });
});

describe('heatGridRange', () => {
  it('starts on the Monday (weeks - 1) weeks before the end week', () => {
    expect(heatGridRange('2027-01-06', 16)).toEqual({ start: '2026-09-21', end: '2027-01-06' });
    expect(heatGridRange('2027-01-04', 1)).toEqual({ start: '2027-01-04', end: '2027-01-04' });
  });

  it('rejects non-positive week counts', () => {
    expect(() => heatGridRange('2027-01-06', 0)).toThrow(RangeError);
    expect(() => heatGridRange('2027-01-06', 1.5)).toThrow(RangeError);
  });
});

describe('buildHeatGrid', () => {
  it('produces Monday-first columns of seven cells', () => {
    const grid = buildHeatGrid([], '2027-01-06', 16);
    expect(grid.columns).toHaveLength(16);
    expect(grid.start).toBe('2026-09-21');
    for (const col of grid.columns) {
      expect(col.cells).toHaveLength(7);
      expect(col.cells[0]?.date).toBe(col.weekStart);
    }
    expect(grid.columns[0]?.weekStart).toBe('2026-09-21');
    expect(grid.columns[15]?.weekStart).toBe('2027-01-04');
  });

  it('pads the last column: days after today are future, not failures', () => {
    const grid = buildHeatGrid([], '2027-01-06', 4); // Wednesday
    const last = grid.columns[3]?.cells;
    expect(last?.map((c) => c?.state)).toEqual(['empty', 'empty', 'empty', 'future', 'future', 'future', 'future']);
    expect(last?.[3]?.level).toBe(0);
    expect(cellAt(grid, '2027-01-06')?.isToday).toBe(true);
    expect(cellAt(grid, '2027-01-07')?.isToday).toBe(false);
  });

  it('never fabricates data: no input means every past cell is empty at level 0', () => {
    const grid = buildHeatGrid([], '2027-01-10', 16);
    const cells = grid.columns.flatMap((c) => c.cells);
    expect(cells.every((c) => c !== null && c.state === 'empty' && c.level === 0 && c.minutes === 0)).toBe(true);
  });

  it('marks data cells with fixed-threshold levels', () => {
    const days: HeatDayInput[] = [
      { date: '2027-01-04', minutes: 165 },
      { date: '2027-01-05', minutes: 59 },
      { date: '2027-01-06', minutes: 240 },
    ];
    const grid = buildHeatGrid(days, '2027-01-06', 2);
    expect(cellAt(grid, '2027-01-04')).toMatchObject({ state: 'data', level: 3, minutes: 165 });
    expect(cellAt(grid, '2027-01-05')).toMatchObject({ state: 'data', level: 1 });
    expect(cellAt(grid, '2027-01-06')).toMatchObject({ state: 'data', level: 4 });
    expect(cellAt(grid, '2027-01-03')).toMatchObject({ state: 'empty', level: 0 });
  });

  it('distinguishes explicit rest days from empty days, and keeps records visible on rest days', () => {
    const days: HeatDayInput[] = [
      { date: '2027-01-05', minutes: 0, dayType: 'recovery' },
      { date: '2027-01-06', minutes: 0, dayType: 'class' },
      { date: '2027-01-07', minutes: 45, dayType: 'recovery' },
    ];
    const grid = buildHeatGrid(days, '2027-01-10', 2);
    expect(cellAt(grid, '2027-01-05')?.state).toBe('rest');
    expect(cellAt(grid, '2027-01-06')?.state).toBe('empty');
    expect(cellAt(grid, '2027-01-06')?.dayType).toBe('class');
    expect(cellAt(grid, '2027-01-07')).toMatchObject({ state: 'data', level: 1, dayType: 'recovery' });
  });

  it('distinguishes "records with zero effort" from "no records"', () => {
    const grid = buildHeatGrid([{ date: '2027-01-05', minutes: 0, hasRecords: true }], '2027-01-10', 1);
    expect(cellAt(grid, '2027-01-05')).toMatchObject({ state: 'data', level: 0 });
    expect(cellAt(grid, '2027-01-04')).toMatchObject({ state: 'empty' });
  });

  it('ignores data for future days', () => {
    const grid = buildHeatGrid([{ date: '2027-01-08', minutes: 300 }], '2027-01-06', 1);
    expect(cellAt(grid, '2027-01-08')).toMatchObject({ state: 'future', level: 0, minutes: 0 });
  });

  it('supports a today later than the visible end date (padding after the end)', () => {
    const grid = buildHeatGrid([], '2027-01-06', 1, { today: '2027-01-20' });
    const cells = grid.columns[0]?.cells ?? [];
    expect(cells.slice(0, 3).every((c) => c?.state === 'empty')).toBe(true);
    expect(cells.slice(3)).toEqual([null, null, null, null]);
  });

  it('handles DST weeks without skipping or duplicating a day', () => {
    const grid = buildHeatGrid([], '2027-03-14', 2);
    const dates = grid.columns.flatMap((c) => c.cells.map((x) => x?.date));
    expect(dates).toHaveLength(14);
    expect(new Set(dates).size).toBe(14);
    expect(dates[0]).toBe('2027-03-01');
    expect(dates[13]).toBe('2027-03-14');

    const fall = buildHeatGrid([], '2026-11-01', 2);
    const fallDates = fall.columns.flatMap((c) => c.cells.map((x) => x?.date));
    expect(new Set(fallDates).size).toBe(14);
    expect(fallDates[13]).toBe('2026-11-01');
  });

  it('labels the month once, where a new month begins', () => {
    const grid = buildHeatGrid([], '2027-01-10', 16);
    const labels = grid.columns.map((c) => c.monthLabel).filter((m): m is number => m !== null);
    expect(labels).toEqual([9, 10, 11, 12, 1]);
  });

  it('works for the one-year view (53 columns)', () => {
    const grid = buildHeatGrid([], '2027-01-10', 53);
    expect(grid.columns).toHaveLength(53);
    expect(grid.columns[52]?.cells[6]?.date).toBe('2027-01-10');
  });
});
