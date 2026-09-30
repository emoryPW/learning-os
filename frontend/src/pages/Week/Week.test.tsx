import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { createQueryClient, resetClientState, type ApplyResult, type PlanDay, type TemplateSet, type WeekTotals } from '../../api';
import { ToastProvider } from '../../components/ui';
import { BlockEditorDialog } from './BlockEditorDialog';
import { TemplateChangeDialog } from './TemplateChangeDialog';
import { WeekGrid } from './WeekGrid';
import { WeekTotalsPanel } from './WeekTotalsPanel';

const client = createQueryClient();
let result: ApplyResult;
let bodies: Record<string, unknown>[];
beforeEach(() => {
  resetClientState(); bodies = [];
  result = { ok: true, dry_run: true, base_version: 7, new_version: null, errors: [], warnings: [], needs_ack: [], daily_load: [], weekly_load: [], skipped: [], operations: [{ index: 0, op: 'add_block', ok: true, summary: '新增任务', changes: [] }] };
  vi.stubGlobal('fetch', vi.fn(async (url: string, opts: RequestInit = {}) => {
    if (url.endsWith('/session')) return new Response(JSON.stringify({ csrf_token: 'csrf', initialized: true, timezone: 'America/Chicago', plan_version: 7 }));
    const body = JSON.parse(String(opts.body)) as Record<string, unknown>;
    bodies.push(body);
    return new Response(JSON.stringify({ ...result, dry_run: body.dry_run, new_version: body.dry_run ? null : 8 }));
  }));
});
afterEach(() => { client.clear(); vi.unstubAllGlobals(); });
function editor() {
  render(<QueryClientProvider client={client}><ToastProvider><BlockEditorDialog target={{ mode: 'add', date: '2026-10-02' }} onClose={vi.fn()} /></ToastProvider></QueryClientProvider>);
}
it('shows work, class and flex separately, never labels them actual effort', () => {
  const totals: WeekTotals = { work_minutes: 2100, class_minutes: 500, flex_minutes: 600, break_minutes: 900, by_group: {}, target_total_minutes: 2100 };
  render(<WeekTotalsPanel totals={totals} />);
  expect(screen.getByText('35小时')).toBeInTheDocument();
  expect(screen.getByText('8小时20分')).toBeInTheDocument();
  expect(screen.getByText('10小时')).toBeInTheDocument();
  expect(screen.getByText('计划时长，不是实际投入')).toBeInTheDocument();
});
it('does a dry run before saving and pins the preview version', async () => {
  editor(); await userEvent.type(screen.getByLabelText(/标题/), '限时模拟');
  await userEvent.click(screen.getByRole('button', { name: '预览修改' }));
  await screen.findByRole('button', { name: '确认保存' });
  expect(bodies).toHaveLength(1); expect(bodies[0]?.dry_run).toBe(true);
  await userEvent.click(screen.getByRole('button', { name: '确认保存' }));
  await waitFor(() => expect(bodies).toHaveLength(2));
  expect(bodies[1]).toMatchObject({ dry_run: false, base_version: 7, acknowledge_warnings: [] });
});
it('requires acknowledgement of outside-window warnings', async () => {
  result.ok = false;
  result.errors = [{ code: 'warnings_require_ack', message: '需要确认', details: {} }];
  result.warnings = [{ code: 'outside_window', message: '超出默认时间窗口', ack_required: true }];
  result.needs_ack = ['outside_window'];
  editor(); await userEvent.type(screen.getByLabelText(/标题/), '临时任务');
  await userEvent.click(screen.getByRole('button', { name: '预览修改' }));
  expect(await screen.findByRole('button', { name: '确认保存' })).toBeDisabled();
  await userEvent.click(screen.getByRole('checkbox'));
  await userEvent.click(screen.getByRole('button', { name: '确认保存' }));
  await waitFor(() => expect(bodies[1]?.acknowledge_warnings).toEqual(['outside_window']));
});
it('conflicts display both blocks and cannot be silently saved', async () => {
  result.ok = false;
  result.errors = [{ code: 'time_conflict', message: '时间冲突', details: { blocks: [{ title: '数据库课程', date: '2026-10-02', start_time: '17:00', end_time: '19:30' }, { title: '新任务', date: '2026-10-02', start_time: '19:00', end_time: '20:00' }] } }];
  editor(); await userEvent.type(screen.getByLabelText(/标题/), '新任务');
  await userEvent.click(screen.getByRole('button', { name: '预览修改' }));
  expect(await screen.findByRole('button', { name: '确认保存' })).toBeDisabled();
  expect(screen.getByRole('list', { name: '冲突的两个计划块' })).toHaveTextContent('数据库课程');
  expect(bodies).toHaveLength(1);
});
it('protected classes offer no edit or cancel controls', () => {
  const day: PlanDay = {
    date: '2026-09-30', weekday: 2, weekday_label: '周三', day_type: 'class', materialized: true, plan_version: 1, course_range_confirmed: false,
    totals: { planned_work_minutes: 0, class_minutes: 180, flex_minutes: 0, break_minutes: 0 },
    blocks: [{ id: 'class1', date: '2026-09-30', start_time: '14:00', end_time: '17:00', kind: 'class', title: 'Python 课程', category: 'coursework', depth: null, protected: true, status: 'planned', origin: 'template', customized: false, duration_minutes: 180, record_count: 0 }],
  };
  render(<WeekGrid days={[day]} today="2026-09-29" onEdit={vi.fn()} />);
  expect(screen.getByText('固定课程受保护，不能在这里修改或取消。')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '修改「Python 课程」' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /取消这一次/ })).not.toBeInTheDocument();
});

const emptySet = { id: 'ts1', effective_from: '2026-10-12', active: true, budget: {}, timezone: 'America/Chicago', label: null, created_version: 1, created_at: '2026-09-30T00:00:00Z', blocks: [], totals: {} } as unknown as TemplateSet;
function templateDialog(planStart: string | null) {
  render(<QueryClientProvider client={client}><ToastProvider><TemplateChangeDialog target={{ mode: 'add', weekday: 0 }} today="2026-09-30" set={emptySet} sets={[emptySet]} planStart={planStart} onClose={vi.fn()} /></ToastProvider></QueryClientProvider>);
}
it('template dialog defaults to the plan start when the plan begins later than next Monday', () => {
  templateDialog('2026-10-26');
  const date = screen.getByLabelText(/生效日期/);
  expect(date).toHaveValue('2026-10-26');
  expect(date).toHaveAttribute('min', '2026-10-26');
});
it('template dialog keeps next Monday as the default once the plan has started', () => {
  templateDialog('2026-09-14');
  const date = screen.getByLabelText(/生效日期/);
  expect(date).toHaveValue('2026-10-05');
  expect(date).toHaveAttribute('min', '2026-10-01');
});
it('template dialog explains a date before the plan start and sends nothing', async () => {
  templateDialog('2026-10-26');
  const date = screen.getByLabelText(/生效日期/);
  await userEvent.clear(date);
  await userEvent.type(date, '2026-10-12');
  await userEvent.type(screen.getByLabelText(/标题/), '模板任务');
  await userEvent.click(screen.getByRole('button', { name: '预览影响' }));
  expect(await screen.findByText(/计划从 2026-10-26 才开始/)).toBeInTheDocument();
  expect(bodies).toHaveLength(0);
});
