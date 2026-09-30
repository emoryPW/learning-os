import { QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createQueryClient } from '../../api';
import { resetClientState } from '../../api/client';
import { resetServerClock } from '../../api/serverClock';
import EffortPage, { type EffortPageProps } from './index';
import {
  MONDAY_0928,
  NOW,
  SESSION,
  stubEffortApi,
  THRESHOLD_DAYS,
  type DayFixture,
  type StubOptions,
} from './testFixtures';

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(NOW);
  resetClientState();
  resetServerClock();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function renderPage(opts: StubOptions = {}, props: EffortPageProps = {}) {
  const api = stubEffortApi(opts);
  const client = createQueryClient();
  const utils = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/effort']}>
        <EffortPage {...props} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...utils, api, user: userEvent.setup() };
}

function cell(date: string): HTMLButtonElement {
  const el = screen.getByRole('grid').querySelector<HTMLButtonElement>(`[data-date="${date}"]`);
  if (!el) throw new Error(`no heatmap cell for ${date}`);
  return el;
}

async function loaded() {
  await screen.findByTestId('total-raw');
  await screen.findByRole('grid');
}

async function detail() {
  return screen.findByTestId('effort-day-detail');
}

describe('EffortPage empty states', () => {
  it('uninitialized: points to 今日 and does not ask for a summary', async () => {
    const { api } = renderPage({ session: { ...SESSION, initialized: false } });
    expect(await screen.findByText('还没有初始化计划')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '去今日' })).toHaveAttribute('href', '/');
    expect(api.summaryUrls()).toHaveLength(0);
    expect(screen.queryByRole('grid')).not.toBeInTheDocument();
  });

  it('fresh install: plan only, no records, no coloured cells', async () => {
    renderPage({ days: [] });
    await loaded();
    expect(screen.getByText('还没有实际记录')).toBeInTheDocument();
    expect(screen.getByText(/在今日页计时或补记后这里才会有颜色/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '去今日记录' })).toHaveAttribute('href', '/');
    expect(screen.getByRole('grid').querySelectorAll('[data-state="data"]')).toHaveLength(0);
    expect(screen.getByRole('grid').querySelectorAll('[data-level]:not([data-level="0"])')).toHaveLength(0);
    expect(screen.getByTestId('total-raw')).toHaveTextContent('0分');
    expect(screen.getByTestId('total-effort')).toHaveTextContent('0 effort 分钟');
    // 12 seeded focus days (2026-09-14..09-29) x 420 planned minutes: shown, but labelled as plan.
    expect(screen.getByTestId('total-planned')).toHaveTextContent('84小时');
    expect(await screen.findByText('这一天没有实际记录')).toBeInTheDocument();
  });
});

describe('EffortPage totals', () => {
  it('90 deep + 120 normal + 60 low: 270 raw minutes and 165 effort minutes, shown separately', async () => {
    renderPage({ days: [MONDAY_0928] });
    await loaded();
    expect(screen.getByTestId('total-raw')).toHaveTextContent(/^4小时30分$/);
    expect(screen.getByTestId('total-effort')).toHaveTextContent(/^165 effort 分钟$/);
    expect(screen.getByTestId('total-planned')).not.toHaveTextContent(/4小时30分|165/);
    expect(screen.getByText(/用户自定义的记录口径，不是科学生产力评分/)).toBeInTheDocument();

    const totals = screen.getByTestId('total-raw').closest('section');
    if (!totals) throw new Error('totals card');
    const coding = within(totals).getByRole('row', { name: /编码与算法/ });
    expect(coding).toHaveTextContent('1小时30分');
    expect(coding).toHaveTextContent('90 effort 分钟');
    expect(within(totals).getByRole('row', { name: /课程作业/ })).toHaveTextContent('60 effort 分钟');
    expect(within(totals).getByRole('row', { name: /求职与申请/ })).toHaveTextContent('15 effort 分钟');
  });

  it('marking a block done does not create effort', async () => {
    const doneOnly: DayFixture = { ...MONDAY_0928, records: [] };
    renderPage({ days: [doneOnly] });
    await loaded();
    expect(screen.getByText(/已完成 1 项/)).toBeInTheDocument();
    expect(screen.getByTestId('total-raw')).toHaveTextContent('0分');
    expect(cell('2026-09-28')).toHaveAttribute('data-state', 'empty');
    expect(cell('2026-09-28')).toHaveAttribute('data-level', '0');
  });
});

describe('EffortPage heatmap', () => {
  it('applies the fixed thresholds 59 / 60 / 239 / 240 effort minutes', async () => {
    renderPage({ days: THRESHOLD_DAYS });
    await loaded();
    expect(cell('2026-09-21')).toHaveAttribute('data-level', '1');
    expect(cell('2026-09-22')).toHaveAttribute('data-level', '2');
    expect(cell('2026-09-26')).toHaveAttribute('data-level', '3');
    expect(cell('2026-09-27')).toHaveAttribute('data-level', '4');
    expect(cell('2026-09-21')).toHaveAccessibleName(/加权 effort 59 分钟/);
    expect(cell('2026-09-27')).toHaveAttribute('title', expect.stringContaining('加权 effort 240 分钟'));
    expect(screen.getByText('240 分钟及以上')).toBeInTheDocument();
  });

  it('bins on unrounded effort: 59.75 stays below 60 and a 0.25-minute record is not the empty look', async () => {
    renderPage({
      days: [
        { date: '2026-09-22', records: [{ id: 'r_low1', category: 'coding', level: 'low', start: '09:00', end: '12:59' }] },
        { date: '2026-09-23', records: [{ id: 'r_low2', category: 'coding', level: 'low', start: '09:00', end: '09:01' }] },
      ],
    });
    await loaded();
    expect(cell('2026-09-22')).toHaveAttribute('data-level', '1');
    expect(cell('2026-09-22')).toHaveAccessibleName(/加权 effort 略少于 60 分钟/);
    expect(cell('2026-09-23')).toHaveAttribute('data-state', 'data');
    expect(cell('2026-09-23')).toHaveAttribute('data-level', '1');
    expect(cell('2026-09-23')).toHaveAccessibleName(/加权 effort 不足 1 分钟/);
  });

  it('labels future days as future, never as missed', async () => {
    renderPage({ days: THRESHOLD_DAYS });
    await loaded();
    for (const date of ['2026-09-30', '2026-10-01', '2026-10-02', '2026-10-03', '2026-10-04']) {
      expect(cell(date)).toHaveAttribute('data-state', 'future');
      expect(cell(date)).toHaveAttribute('data-level', '0');
      expect(cell(date)).toHaveAccessibleName(/未来日期/);
      expect(cell(date)).not.toHaveAccessibleName(/无实际记录/);
    }
    expect(cell('2026-09-29')).toHaveAccessibleName(/今天/);
    expect(screen.getAllByRole('gridcell')).toHaveLength(16 * 7);
  });

  it('shows a rest day without records as neutral rest, distinct from an empty day', async () => {
    renderPage({ days: THRESHOLD_DAYS });
    await loaded();
    expect(cell('2026-09-25')).toHaveAttribute('data-state', 'rest');
    expect(cell('2026-09-25')).toHaveAttribute('data-level', '0');
    expect(cell('2026-09-25')).toHaveAccessibleName(/休息日，无实际记录/);
    expect(cell('2026-09-24')).toHaveAttribute('data-state', 'empty');
    expect(screen.getByText('休息日（不算缺勤）')).toBeInTheDocument();
  });

  it('metric toggle switches colours to raw minutes without refetching', async () => {
    const { api, user } = renderPage({ days: THRESHOLD_DAYS });
    await loaded();
    expect(cell('2026-09-28')).toHaveAttribute('data-level', '3');
    const before = api.summaryUrls().length;

    await user.click(screen.getByRole('radio', { name: '原始投入分钟' }));
    expect(cell('2026-09-28')).toHaveAttribute('data-level', '4');
    expect(cell('2026-09-21')).toHaveAttribute('data-level', '2');
    expect(screen.getByRole('grid')).toHaveAccessibleName(/原始投入分钟/);
    expect(api.summaryUrls()).toHaveLength(before);

    await user.click(screen.getByRole('radio', { name: '加权 effort' }));
    expect(cell('2026-09-28')).toHaveAttribute('data-level', '3');
  });

  it('sends the category filter to the backend and shows only that category', async () => {
    const { api, user } = renderPage({ days: THRESHOLD_DAYS });
    await loaded();
    expect(api.summaryUrls()[0]?.searchParams.has('category')).toBe(false);

    await user.selectOptions(screen.getByRole('combobox', { name: '类别' }), 'coding');
    await waitFor(() => expect(api.summaryUrls().at(-1)?.searchParams.get('category')).toBe('coding'));
    await waitFor(() => expect(cell('2026-09-26')).toHaveAttribute('data-state', 'empty'));
    expect(cell('2026-09-22')).toHaveAttribute('data-level', '2');
    // coding only: 60 min on 09-22 + 90 min on 09-28
    expect(screen.getByTestId('total-raw')).toHaveTextContent('2小时30分');
    expect(screen.getByTestId('total-effort')).toHaveTextContent('150 effort 分钟');
    expect(screen.getByText(/仅 编码与算法/)).toBeInTheDocument();
  });

  it('asks for Monday..today: 16 weeks by default, 53 weeks for 最近一年', async () => {
    const { api, user } = renderPage({ days: THRESHOLD_DAYS });
    await loaded();
    const first = api.summaryUrls()[0];
    expect(first?.searchParams.get('start')).toBe('2026-06-15');
    expect(first?.searchParams.get('end')).toBe('2026-09-29');
    expect(screen.getByRole('grid')).toHaveAttribute('aria-colcount', '16');

    await user.click(screen.getByRole('radio', { name: '最近一年' }));
    await waitFor(() => expect(api.summaryUrls().at(-1)?.searchParams.get('start')).toBe('2025-09-29'));
    expect(api.summaryUrls().at(-1)?.searchParams.get('end')).toBe('2026-09-29');
    await waitFor(() => expect(screen.getByRole('grid')).toHaveAttribute('aria-colcount', '53'));
    await waitFor(() => expect(screen.getAllByRole('gridcell')).toHaveLength(53 * 7));
    expect(cell('2026-09-27')).toHaveAttribute('data-level', '4');
  });

  it('include-class follows the backend default and toggling it is sent explicitly', async () => {
    const { api, user } = renderPage({ days: THRESHOLD_DAYS, includeClassDefault: false });
    await loaded();
    expect(api.summaryUrls()[0]?.searchParams.has('include_class')).toBe(false);
    const box = screen.getByRole('checkbox', { name: '包含已确认的课堂投入' });
    expect(box).not.toBeChecked();
    expect(cell('2026-09-23')).toHaveAttribute('data-state', 'empty');
    expect(cell('2026-09-23')).toHaveAttribute('data-daytype', 'class');

    await user.click(box);
    await waitFor(() => expect(api.summaryUrls().at(-1)?.searchParams.get('include_class')).toBe('true'));
    await waitFor(() => expect(cell('2026-09-23')).toHaveAttribute('data-level', '2'));
    expect(box).toBeChecked();
    await waitFor(() => expect(api.dayUrls().at(-1)?.searchParams.get('include_class')).toBe('true'));
  });
});

describe('EffortPage day detail', () => {
  it('starts on today and loads a clicked day: records, category totals, tasks and review', async () => {
    const { api, user } = renderPage({ days: THRESHOLD_DAYS });
    await loaded();
    let panel = await detail();
    expect(within(panel).getByRole('heading', { name: '2026年9月29日 周二' })).toBeInTheDocument();
    expect(within(panel).getByText('这一天没有实际记录')).toBeInTheDocument();
    expect(cell('2026-09-29')).toHaveAttribute('aria-selected', 'true');

    await user.click(cell('2026-09-28'));
    await waitFor(() => expect(api.dayUrls().some((u) => u.pathname.endsWith('/2026-09-28'))).toBe(true));
    await screen.findByRole('heading', { name: '2026年9月28日 周一' });
    panel = await detail();
    expect(cell('2026-09-28')).toHaveAttribute('aria-selected', 'true');
    expect(within(panel).getByText('LeetCode')).toBeInTheDocument();
    expect(within(panel).getByText('实际投入记录（3 条）')).toBeInTheDocument();
    expect(within(panel).getByTestId('detail-raw')).toHaveTextContent('4小时30分');
    expect(within(panel).getByTestId('detail-effort')).toHaveTextContent('165 effort 分钟');

    const byCat = within(panel).getByRole('region', { name: '当天各类别时间' });
    expect(within(byCat).getByRole('row', { name: /编码与算法/ })).toHaveTextContent('90 effort 分钟');
    expect(within(byCat).getByRole('row', { name: /课程作业/ })).toHaveTextContent('2小时');
    expect(within(byCat).getByRole('row', { name: /求职与申请/ })).toHaveTextContent('15 effort 分钟');

    const tasks = within(panel).getByRole('region', { name: '完成与部分完成的任务' });
    expect(within(tasks).getByText(/独立编码 \/ 算法/)).toBeInTheDocument();
    expect(within(tasks).getByText(/Intermediate Python 作业/)).toBeInTheDocument();

    const review = within(panel).getByRole('region', { name: '当天复盘' });
    expect(within(review).getByText('完成两道题')).toBeInTheDocument();
    expect(within(review).getByText('DP 状态设计')).toBeInTheDocument();
    expect(within(review).getByText('数据库作业')).toBeInTheDocument();

    expect(screen.getByRole('button', { name: '回到今天' })).toBeInTheDocument();
  });

  it('renders notes as plain text, never HTML', async () => {
    const { user } = renderPage({ days: [MONDAY_0928] });
    await loaded();
    await user.click(cell('2026-09-28'));
    const panel = await screen.findByRole('region', { name: '2026年9月28日 周一' });
    expect(within(panel).getByText('<b>not html</b>')).toBeInTheDocument();
    expect(panel.querySelector('b')).toBeNull();
  });

  it('keyboard: arrows move the roving focus, Enter and Space select', async () => {
    const { user } = renderPage({ days: THRESHOLD_DAYS });
    await loaded();
    expect(cell('2026-09-29')).toHaveAttribute('tabindex', '0');
    expect(cell('2026-09-28')).toHaveAttribute('tabindex', '-1');

    act(() => cell('2026-09-29').focus());
    await user.keyboard('{ArrowUp}');
    expect(cell('2026-09-28')).toHaveFocus();
    expect(cell('2026-09-28')).toHaveAttribute('tabindex', '0');
    expect(cell('2026-09-29')).toHaveAttribute('tabindex', '-1');

    await user.keyboard('{Enter}');
    const panel = await screen.findByRole('region', { name: '2026年9月28日 周一' });
    expect(await within(panel).findByText('LeetCode')).toBeInTheDocument();
    expect(within(panel).getByText('完成两道题')).toBeInTheDocument();

    await user.keyboard('{ArrowLeft}');
    expect(cell('2026-09-21')).toHaveFocus();
    await user.keyboard(' ');
    const next = await screen.findByRole('region', { name: '2026年9月21日 周一' });
    expect(await within(next).findByText('作业')).toBeInTheDocument();
    expect(within(next).getByText('这一天没有填写复盘。')).toBeInTheDocument();
    expect(cell('2026-09-21')).toHaveAttribute('aria-selected', 'true');
  });

  it('exposes renderRecordActions as the extension point for record editing', async () => {
    const { user } = renderPage(
      { days: [MONDAY_0928] },
      { renderRecordActions: (r) => <button type="button">编辑 {r.id}</button> },
    );
    await loaded();
    await user.click(cell('2026-09-28'));
    expect(await screen.findByRole('button', { name: '编辑 r_d68db8edce59' })).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /^编辑 / })).toHaveLength(3);
  });
});
