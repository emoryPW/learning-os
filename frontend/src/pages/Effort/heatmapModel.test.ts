import { describe, expect, it } from 'vitest';
import type { EffortDay } from '../../api';
import { daysBetween } from '../../lib/time';
import {
  buildEffortGrid,
  cellAt,
  describeCell,
  findPos,
  moveInGrid,
  rangeFor,
  toHeatInputs,
  type HeatMetric,
} from './heatmapModel';
import { MONDAY_0928, summaryPayload, THRESHOLD_DAYS, TODAY } from './testFixtures';

const ALL = { includeClass: true, category: null } as const;

function days(fixtures = THRESHOLD_DAYS, filter: { includeClass: boolean; category: null } = ALL): EffortDay[] {
  const { start, end } = rangeFor('16w', TODAY);
  return summaryPayload(start, end, fixtures, filter).days;
}

function grid(metric: HeatMetric = 'effort', list: EffortDay[] = days()) {
  return buildEffortGrid(list, metric, '16w', TODAY);
}

function cell(g: ReturnType<typeof grid>, date: string) {
  const pos = findPos(g, date);
  const c = pos ? cellAt(g, pos) : null;
  if (!c) throw new Error(`no cell for ${date}`);
  return c;
}

describe('rangeFor', () => {
  it('16 weeks: Monday of the first column .. today', () => {
    expect(rangeFor('16w', TODAY)).toEqual({ start: '2026-06-15', end: '2026-09-29' });
  });

  it('one year: 53 Monday-first columns, inside the 400-day summary limit', () => {
    const r = rangeFor('1y', TODAY);
    expect(r).toEqual({ start: '2025-09-29', end: '2026-09-29' });
    expect(daysBetween(r.start, r.end)).toBeLessThanOrEqual(400);
  });
});

describe('toHeatInputs', () => {
  it('keeps unrounded minutes for binning, record presence and rest days', () => {
    const list = days();
    const byDate = new Map(toHeatInputs(list, 'effort').map((d) => [d.date, d]));
    expect(byDate.get('2026-09-28')).toEqual({ date: '2026-09-28', minutes: 165, hasRecords: true, dayType: 'focus' });
    expect(byDate.get('2026-09-25')).toEqual({ date: '2026-09-25', minutes: 0, hasRecords: false, dayType: 'recovery' });
    expect(toHeatInputs(list, 'raw').find((d) => d.date === '2026-09-28')?.minutes).toBe(270);
  });
});

describe('buildEffortGrid', () => {
  it('uses the fixed thresholds 0 | <60 | 60–119 | 120–239 | >=240 on weighted effort', () => {
    const g = grid('effort');
    expect(cell(g, '2026-09-21')).toMatchObject({ state: 'data', minutes: 59, level: 1 });
    expect(cell(g, '2026-09-22')).toMatchObject({ state: 'data', minutes: 60, level: 2 });
    expect(cell(g, '2026-09-26')).toMatchObject({ state: 'data', minutes: 239, level: 3 });
    expect(cell(g, '2026-09-27')).toMatchObject({ state: 'data', minutes: 240, level: 4 });
    expect(cell(g, '2026-09-28')).toMatchObject({ state: 'data', minutes: 165, level: 3 });
  });

  it('raw metric uses the same thresholds on raw minutes', () => {
    const g = grid('raw');
    expect(cell(g, '2026-09-21')).toMatchObject({ minutes: 118, level: 2 });
    expect(cell(g, '2026-09-28')).toMatchObject({ minutes: 270, level: 4 });
  });

  it('does not rescale when the maximum changes', () => {
    const only0921 = days(THRESHOLD_DAYS.filter((d) => d.date === '2026-09-21'));
    expect(cell(grid('effort', only0921), '2026-09-21').level).toBe(1);
    expect(cell(grid('effort'), '2026-09-21').level).toBe(1);
  });

  it.each([
    [0, 0],
    [0.25, 1],
    [59.5, 1],
    [59.75, 1],
    [60, 2],
    [119.5, 2],
    [120, 3],
    [239.5, 3],
    [240, 4],
  ])('bins %s weighted effort minutes on the unrounded value -> level %s', (effortMinutes, level) => {
    const list = days([]).map((d) =>
      d.date === '2026-09-22' ? { ...d, effort_seconds: effortMinutes * 60, raw_seconds: effortMinutes * 60, record_count: 1 } : d,
    );
    expect(cell(grid('effort', list), '2026-09-22')).toMatchObject({ state: 'data', level });
  });

  it('ignores float noise just below a threshold (200 min at weight 0.3 is 60, not 59.99999999999999)', () => {
    const noisy = 60 * 60 - 5e-13;
    expect(noisy / 60).toBeLessThan(60);
    const list = days([]).map((d) =>
      d.date === '2026-09-22' ? { ...d, effort_seconds: noisy, raw_seconds: 12000, record_count: 1 } : d,
    );
    expect(cell(grid('effort', list), '2026-09-22').level).toBe(2);
  });

  it('a tiny real record is data, not the empty look', () => {
    const list = days([]).map((d) =>
      d.date === '2026-09-22' ? { ...d, effort_seconds: 15, raw_seconds: 60, record_count: 1 } : d,
    );
    const c = cell(grid('effort', list), '2026-09-22');
    expect(c).toMatchObject({ state: 'data', level: 1 });
    expect(describeCell(c, list.find((d) => d.date === '2026-09-22'))).toContain('加权 effort 不足 1 分钟');
  });

  it('when rounding would cross a level, the label says so instead of showing the threshold', () => {
    const list = days([]).map((d) =>
      d.date === '2026-09-22' ? { ...d, effort_seconds: 3585, raw_seconds: 7140, record_count: 1 } : d,
    );
    const c = cell(grid('effort', list), '2026-09-22');
    expect(c.level).toBe(1);
    const label = describeCell(c, list.find((d) => d.date === '2026-09-22'));
    expect(label).toContain('加权 effort 略少于 60 分钟');
    expect(label).toContain('原始投入 119 分钟');
  });

  it('marks days after today as future, and the rest day and empty days as level 0', () => {
    const g = grid();
    for (const date of ['2026-09-30', '2026-10-01', '2026-10-04']) {
      expect(cell(g, date)).toMatchObject({ state: 'future', level: 0 });
    }
    expect(cell(g, '2026-09-25')).toMatchObject({ state: 'rest', level: 0, dayType: 'recovery' });
    expect(cell(g, '2026-09-29')).toMatchObject({ state: 'empty', level: 0, isToday: true });
    expect(g.columns).toHaveLength(16);
    expect(g.columns.flatMap((c) => c.cells).every((c) => c != null)).toBe(true);
  });

  it('never colours a day from plan status alone', () => {
    const list = days([{ ...MONDAY_0928, records: [] }]);
    const d = list.find((x) => x.date === '2026-09-28');
    expect(d?.blocks_done).toBe(1);
    expect(cell(grid('effort', list), '2026-09-28')).toMatchObject({ state: 'empty', level: 0 });
  });

  it('class records excluded from the summary leave an empty class day', () => {
    const list = days(THRESHOLD_DAYS, { includeClass: false, category: null });
    expect(cell(grid('effort', list), '2026-09-23')).toMatchObject({ state: 'empty', level: 0, dayType: 'class' });
    expect(cell(grid('effort'), '2026-09-23')).toMatchObject({ state: 'data', minutes: 90, level: 2 });
  });
});

describe('describeCell', () => {
  const list = days();
  const byDate = new Map(list.map((d) => [d.date, d]));
  const g = grid();
  const text = (date: string) => describeCell(cell(g, date), byDate.get(date));

  it('data cells carry both numbers and the record count', () => {
    expect(text('2026-09-28')).toBe('2026年9月28日 周一，主攻日，原始投入 270 分钟，加权 effort 165 分钟，3 条记录');
  });

  it('future cells say future and nothing that reads like a miss', () => {
    const t = text('2026-10-01');
    expect(t).toBe('2026年10月1日 周四，未来日期，还没有发生');
    expect(t).not.toMatch(/0 分钟|无实际记录/);
  });

  it('rest and empty days are described, not scored', () => {
    expect(text('2026-09-25')).toBe('2026年9月25日 周五，恢复日，休息日，无实际记录');
    expect(text('2026-09-29')).toBe('2026年9月29日 周二，今天，主攻日，无实际记录（0 分钟）');
    expect(text('2026-09-24')).toContain('上课日');
  });
});

describe('moveInGrid', () => {
  const g = grid();
  const at = (date: string) => {
    const p = findPos(g, date);
    if (!p) throw new Error(date);
    return p;
  };
  const dateAt = (pos: ReturnType<typeof moveInGrid>) => (pos ? cellAt(g, pos)?.date : null);

  it('left/right move a week, up/down a day across columns', () => {
    expect(at('2026-09-28')).toEqual({ col: 15, row: 0 });
    expect(dateAt(moveInGrid(g, at('2026-09-28'), 'ArrowLeft'))).toBe('2026-09-21');
    expect(dateAt(moveInGrid(g, at('2026-09-21'), 'ArrowRight'))).toBe('2026-09-28');
    expect(dateAt(moveInGrid(g, at('2026-09-28'), 'ArrowUp'))).toBe('2026-09-27');
    expect(dateAt(moveInGrid(g, at('2026-09-27'), 'ArrowDown'))).toBe('2026-09-28');
  });

  it('stops at the edges and ignores other keys', () => {
    expect(moveInGrid(g, at('2026-09-28'), 'ArrowRight')).toBeNull();
    expect(moveInGrid(g, at('2026-06-15'), 'ArrowLeft')).toBeNull();
    expect(moveInGrid(g, at('2026-06-15'), 'ArrowUp')).toBeNull();
    expect(moveInGrid(g, at('2026-10-04'), 'ArrowDown')).toBeNull();
    expect(moveInGrid(g, at('2026-09-28'), 'a')).toBeNull();
  });

  it('Home/End go to the row ends, Ctrl+Home/End to the grid ends', () => {
    expect(dateAt(moveInGrid(g, at('2026-09-23'), 'Home'))).toBe('2026-06-17');
    expect(dateAt(moveInGrid(g, at('2026-06-17'), 'End'))).toBe('2026-09-30');
    expect(dateAt(moveInGrid(g, at('2026-09-23'), 'Home', { ctrl: true }))).toBe('2026-06-15');
    expect(dateAt(moveInGrid(g, at('2026-09-23'), 'End', { ctrl: true }))).toBe('2026-10-04');
  });
});
