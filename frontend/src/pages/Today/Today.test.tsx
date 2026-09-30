import { QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { createQueryClient, resetClientState, type PlanStatus, type Settings, type TodayBlock, type TodayView } from '../../api';
import { ToastProvider } from '../../components/ui';
import TodayPage from './index';

const block: TodayBlock = {
  id: 'b_a', date: '2026-09-29', start_time: '09:00', end_time: '10:30', kind: 'work', title: '独立编码',
  category: 'coding', definition_of_done: '完成并测试', depth: 'deep', protected: false, course_code: null,
  location: null, note: null, output_link: null, status: 'planned', origin: 'template', slot_key: 'tue-A',
  customized: false, duration_minutes: 90, actual_seconds: 0, effort_seconds: 0, record_count: 0,
};
const settings: Settings = {
  timezone: 'America/Chicago', day_window: { start: '09:00', end: '21:00' }, timer_stale_minutes: 20,
  include_class_default: true, course_range: { valid_from: null, valid_until: null, confirmed: false }, goals: {},
  effort_levels: { deep: { label: '深度投入', weight: 1 }, normal: { label: '普通投入', weight: 0.5 }, low: { label: '低投入', weight: 0.25 }, rest: { label: '休息/纯等待', weight: 0 } },
};
let today: TodayView;
let planStatus: PlanStatus;
let requests: { path: string; method: string; body: Record<string, unknown> }[];
const client = createQueryClient();
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

beforeEach(() => {
  resetClientState(); requests = [];
  today = {
    date: block.date, weekday: 1, weekday_label: '周二', day_type: 'focus', day_type_label: '主攻日',
    timezone: 'America/Chicago', local_time: '09:30', server_now: new Date().toISOString(), initialized: true,
    plan_version: 1, course_range_confirmed: false, include_class: true,
    blocks: [{ ...block }, { ...block, id: 'b_b', start_time: '10:45', end_time: '12:15', title: 'Python 作业' }],
    current_block_id: 'b_a', next_block_id: 'b_b', focus_block_ids: [],
    totals: { planned_work_minutes: 180, planned_class_minutes: 0, flex_minutes: 120, actual_raw_seconds: 16200, actual_effort_seconds: 9900 },
    unfinished_block_ids: [], active_timer: null, pending_timers: [],
    log: { date: block.date, done_text: '', blocked_text: '', tomorrow_text: '', focus_block_ids: [], day_type_override: null, exists: false, updated_at: null },
  };
  planStatus = {
    initialized: true, plan_start_date: '2026-09-14', horizon_end: '2026-10-25', weeks: 6, plan_version: 1,
    timezone: 'America/Chicago', today: block.date, course_range: settings.course_range, course_range_confirmed: false,
    undo_available: false, undo_version: null,
  };
  vi.stubGlobal('fetch', vi.fn(async (url: string, opts: RequestInit = {}) => {
    const path = new URL(url, 'http://localhost').pathname.replace('/api/v1', '');
    const method = opts.method ?? 'GET';
    const body = typeof opts.body === 'string' ? JSON.parse(opts.body) as Record<string, unknown> : {};
    requests.push({ path, method, body });
    if (path === '/session') return json({ csrf_token: 'test-csrf', app_version: '0.1.0', initialized: today.initialized, plan_version: 1, timezone: today.timezone, demo: false });
    if (path === '/today') return json(today);
    if (path === '/settings') return json(settings);
    if (path === '/plan/status') return json(planStatus);
    if (path === '/timer') return json({ active: null, pending: [], server_now: today.server_now, stale_minutes: 20 });
    if (path.endsWith('/status')) { today.blocks[0]!.status = body.status as TodayBlock['status']; return json(today.blocks[0]); }
    if (path.endsWith('/log')) return json({ ...today.log, ...body, exists: true });
    if (path === '/plan/init') { today.initialized = true; return json({ start_date: block.date, weeks: 6, horizon_end: '2026-11-09', plan_version: 1, blocks_created: 450, template_set_id: 't1', course_range: settings.course_range, course_range_confirmed: false }); }
    if (path === '/records' && method === 'POST') return json({ error: { code: 'record_overlap', message: '实际记录重叠', hint: '修改开始或结束时间。', details: { conflicts: [] } } }, 409);
    if (path === '/records') return json({ items: [] });
    return json({}, 404);
  }));
});
afterEach(() => { client.clear(); vi.unstubAllGlobals(); });
function mount() {
  render(<QueryClientProvider client={client}><MemoryRouter><ToastProvider><TodayPage /></ToastProvider></MemoryRouter></QueryClientProvider>);
}

it('shows current and next tasks, with planned/raw/weighted as separate values', async () => {
  mount();
  expect(await screen.findByTestId('now-current')).toHaveTextContent('独立编码');
  expect(screen.getByTestId('now-next')).toHaveTextContent('Python 作业');
  expect(screen.getByTestId('total-planned')).toHaveTextContent('计划时长');
  expect(screen.getByTestId('total-actual')).toHaveTextContent('实际投入');
  expect(screen.getByTestId('total-effort')).toHaveTextContent('165');
});
it('marking done writes only block status, never records or timer', async () => {
  mount();
  await userEvent.selectOptions(await screen.findByLabelText('任务状态：独立编码'), 'done');
  await waitFor(() => expect(requests.some((r) => r.path === '/plan/blocks/b_a/status' && r.body.status === 'done')).toBe(true));
  expect(requests.filter((r) => r.method === 'POST' && (r.path === '/records' || r.path.startsWith('/timer')))).toEqual([]);
});
it('manual logging sends local date/time and presents server overlap rejection', async () => {
  mount(); await userEvent.click(await screen.findByRole('button', { name: '快速补记' }));
  const dialog = screen.getByRole('dialog', { name: '补记投入' });
  await userEvent.type(within(dialog).getByLabelText('开始', { exact: false }), '09:00');
  await userEvent.type(within(dialog).getByRole('textbox', { name: '结束' }), '10:00');
  await userEvent.selectOptions(within(dialog).getByLabelText('类别', { exact: false }), 'coding');
  await userEvent.click(within(dialog).getByRole('button', { name: '保存记录' }));
  expect(await within(dialog).findByText('实际记录重叠')).toBeInTheDocument();
  const saved = requests.find((r) => r.path === '/records' && r.method === 'POST');
  expect(saved?.body).toMatchObject({ date: '2026-09-29', start_time: '09:00', end_time: '10:00', category: 'coding' });
});
it('saves the three-sentence review and explicit recovery-day marker', async () => {
  mount(); await userEvent.type(await screen.findByLabelText('今天完成了什么？'), '写了测试');
  await userEvent.click(screen.getByRole('checkbox', { name: /将今天标为休息/ }));
  await userEvent.click(screen.getByRole('button', { name: '保存复盘' }));
  await screen.findByText('复盘已保存。');
  expect(requests.find((r) => r.path.endsWith('/log'))?.body).toMatchObject({ done_text: '写了测试', day_type_override: 'recovery' });
});
it('first-run setup chooses a start date and makes no actual records', async () => {
  today.initialized = false; mount();
  const input = await screen.findByLabelText(/计划起始日期/);
  fireEvent.change(input, { target: { value: '2026-09-29' } });
  await userEvent.click(screen.getByRole('button', { name: '生成计划' }));
  await waitFor(() => expect(requests.some((r) => r.path === '/plan/init' && r.body.weeks === 6)).toBe(true));
  expect(requests.some((r) => r.path === '/records' && r.method === 'POST')).toBe(false);
});

function emptyDay(dayType: TodayView['day_type'], label: string) {
  today = { ...today, day_type: dayType, day_type_label: label, blocks: [], current_block_id: null, next_block_id: null, unfinished_block_ids: [] };
}

it('a day before the plan starts says so and points to the plan, not to fixed courses or recovery', async () => {
  emptyDay('class', '上课日');
  planStatus = { ...planStatus, plan_start_date: '2026-10-05', horizon_end: '2026-11-15' };
  mount();
  await waitFor(() => expect(screen.getByTestId('now-idle')).toHaveTextContent('计划从 2026年10月5日 开始'));
  expect(screen.getByTestId('now-idle')).not.toHaveTextContent('除了固定课程');
  expect(await screen.findByText('今天不在已生成的计划范围内')).toBeInTheDocument();
  expect(screen.queryByText('今天没有计划块')).not.toBeInTheDocument();
  expect(screen.queryByText(/可以留作恢复/)).not.toBeInTheDocument();
  expect(screen.getByRole('link', { name: '查看计划的第一周' })).toHaveAttribute('href', '/week?week=2026-10-05');
});
it('a day beyond the generated horizon says the plan ends there and links to extend it', async () => {
  emptyDay('focus', '主攻日');
  planStatus = { ...planStatus, plan_start_date: '2026-09-07', horizon_end: '2026-09-20' };
  mount();
  await waitFor(() => expect(screen.getByTestId('now-idle')).toHaveTextContent('计划目前只生成到 2026年9月20日'));
  expect(screen.getByTestId('now-idle')).not.toHaveTextContent('今天没有安排。');
  expect(await screen.findByText('今天不在已生成的计划范围内')).toBeInTheDocument();
  expect(screen.getByRole('link', { name: '去周计划延长计划' })).toHaveAttribute('href', '/week');
});
it('an empty day inside the plan keeps the recovery / fixed-course copy', async () => {
  emptyDay('class', '上课日');
  mount();
  expect(await screen.findByText('今天没有计划块')).toBeInTheDocument();
  expect(screen.getByTestId('now-idle')).toHaveTextContent('今天除了固定课程没有别的安排');
  expect(screen.queryByText('今天不在已生成的计划范围内')).not.toBeInTheDocument();
});
it('the unconfirmed-course notice is one inline sentence with the link inside it', async () => {
  mount();
  const notice = (await screen.findByText(/待确认的课表模板/)).closest('.notice');
  if (!(notice instanceof HTMLElement)) throw new Error('no notice');
  expect(notice.childNodes).toHaveLength(1);
  expect(notice.textContent).toBe('待确认的课表模板：请在周计划填写课程生效日期，不根据课表自动记录投入。');
  expect(within(notice).getByRole('link', { name: '周计划' })).toHaveAttribute('href', '/week');
});
