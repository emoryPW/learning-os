import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { createQueryClient, resetClientState, type ProposalDetail } from '../../api';
import { ProposalsSection } from './ProposalsSection';
import { parseJsonObject, stripCodeFence } from './files';

const id = 'd214263f-86c6-49d3-b0aa-993787ad31fd';
let detail: ProposalDetail;
let calls: { path: string; method: string; body: unknown }[];
const client = createQueryClient();
const onOpen = vi.fn();
const json = (v: unknown) => new Response(JSON.stringify(v), { headers: { 'Content-Type': 'application/json' } });
beforeEach(() => {
  resetClientState(); onOpen.mockReset(); calls = [];
  detail = {
    proposal: { id, status: 'pending', source: 'ui', summary: '<img src=x onerror=alert(1)>', base_plan_version: 1, operation_count: 1, created_at: '2026-09-29T15:00:00Z', updated_at: '2026-09-29T15:00:00Z', payload_sha256: 'test' },
    validity: 'valid', current_plan_version: 1, base_plan_version: 1,
    allowed_range: { declared: true, start_date: '2026-09-30', end_date: '2026-10-13' },
    errors: [], warnings: [], needs_ack: [], skipped: [],
    totals: { operations: 1, blocks_added: 0, blocks_updated: 1, blocks_cancelled: 0, template_sets_created: 0, net_work_minutes_delta: 0 },
    operations: [{ index: 0, op: 'update_block', ok: true, summary: '更新周五标题', reason: '准备面试', changes: [{ entity: 'block', entity_id: 'b1', op: 'update', before: { title: '旧标题' }, after: { title: '新标题' } }] }],
    daily_load: [{ date: '2026-10-02', day_type: 'focus', before_minutes: 420, after_minutes: 420, delta_minutes: 0 }], weekly_load: [],
  };
  vi.stubGlobal('fetch', vi.fn(async (url: string, opts: RequestInit = {}) => {
    const path = new URL(url, 'http://localhost').pathname.replace('/api/v1', '');
    const method = opts.method ?? 'GET';
    calls.push({ path, method, body: typeof opts.body === 'string' ? JSON.parse(opts.body) : null });
    if (path === '/session') return json({ csrf_token: 'csrf-test', initialized: true, timezone: 'America/Chicago', plan_version: 1, demo: false, app_version: '0.1.0' });
    if (path === `/ai/proposals/${id}`) return json(detail);
    if (path.endsWith('/apply')) return json({ proposal_id: id, status: 'applied', plan_version: 2, applied_version: 2, idempotent: false, result: {} });
    if (path === '/ai/proposals' && method === 'POST') return json({ proposal_id: id, status: 'pending', idempotent: true, validity: 'valid', preview: detail, preview_url: `/ai?proposal=${id}` });
    return json({ current_plan_version: 1, items: [] });
  }));
});
afterEach(() => { client.clear(); vi.unstubAllGlobals(); });
function mount(selectedId: string | null = id) {
  render(<QueryClientProvider client={client}><ProposalsSection selectedId={selectedId} onOpen={onOpen} onReexport={vi.fn()} /></QueryClientProvider>);
}
it('shows field-level changes and load; renders hostile summary as text', async () => {
  mount();
  expect(await screen.findByText('旧标题')).toBeInTheDocument();
  expect(screen.getByText('新标题')).toBeInTheDocument();
  expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeInTheDocument();
  expect(document.querySelector('img')).toBeNull();
  expect(screen.getByRole('region', { name: '负荷变化' })).toBeInTheDocument();
});
it.each(['stale', 'invalid'] as const)('never applies a %s proposal', async (validity) => {
  detail.validity = validity; mount();
  expect(await screen.findByRole('button', { name: '确认应用提案…' })).toBeDisabled();
  if (validity === 'stale') expect(screen.getByRole('button', { name: '基于最新版本重新预览' })).toBeEnabled();
});
it('requires both warning acknowledgement and a confirmation dialog', async () => {
  detail.warnings = [{ code: 'outside_window', message: '超出时间窗口', ack_required: true }];
  detail.needs_ack = ['outside_window']; mount();
  const apply = await screen.findByRole('button', { name: '确认应用提案…' });
  expect(apply).toBeDisabled();
  await userEvent.click(screen.getByRole('checkbox'));
  await userEvent.click(apply);
  expect(calls.some((c) => c.path.endsWith('/apply'))).toBe(false);
  await userEvent.click(screen.getByRole('button', { name: '确认并应用' }));
  await waitFor(() => expect(calls.find((c) => c.path.endsWith('/apply'))?.body).toEqual({ confirm: true, acknowledged_warnings: ['outside_window'] }));
});
it('invalid JSON never reaches proposal API', async () => {
  mount(null);
  await userEvent.click(screen.getByRole('button', { name: '校验并预览提案' }));
  expect(await screen.findByRole('alert')).toBeInTheDocument();
  expect(calls.some((c) => c.path === '/ai/proposals' && c.method === 'POST')).toBe(false);
});
it('duplicate submission opens the existing proposal instead of implying new changes', async () => {
  mount(null);
  await userEvent.click(screen.getByLabelText('粘贴 proposal JSON'));
  await userEvent.paste(JSON.stringify({ proposal_id: id }));
  await userEvent.click(screen.getByRole('button', { name: '校验并预览提案' }));
  expect(await screen.findByText('同一 proposal_id 的相同提案已存在，没有重复创建。')).toBeInTheDocument();
  expect(onOpen).toHaveBeenCalledWith(id);
});
it('handles omitted default-list fields without crashing the preview', async () => {
  delete detail.needs_ack;
  delete detail.errors;
  delete detail.warnings;
  delete detail.daily_load;
  delete detail.weekly_load;
  delete detail.skipped;
  detail.operations = [{ index: 0, op: 'update_block', ok: true, summary: '没有附加差异的操作' }];
  mount();
  expect(await screen.findByRole('button', { name: '确认应用提案…' })).toBeEnabled();
});
it('does not enable apply when the preview contains no operations', async () => {
  delete detail.operations;
  mount();
  expect(await screen.findByRole('button', { name: '确认应用提案…' })).toBeDisabled();
});
it('file parser accepts a single fenced object, rejects oversized content and arrays', () => {
  expect(stripCodeFence('```json\n{"x":1}\n```')).toBe('{"x":1}');
  expect(parseJsonObject('[]', { maxBytes: 100, label: '提案' }).ok).toBe(false);
  expect(parseJsonObject(' '.repeat(200), { maxBytes: 100, label: '提案' }).ok).toBe(false);
});
