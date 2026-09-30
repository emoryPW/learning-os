import type { Page } from '@playwright/test';
import { expect, test } from './fixtures';
import type { ContextDoc, EffortSummary, RecordItem, RecordList, TimerState, TodayView } from '../src/api/models';
import { addDays, weekStart } from '../src/lib/time';

// All calls hit the real FastAPI/SQLite server launched in a fresh directory by e2e-server.sh.
// Browser-origin fetch supplies the same Origin + CSRF checks as the application; no database mocks.
async function request<T>(page: Page, path: string, method = 'GET', body?: unknown): Promise<{ status: number; data: T }> {
  return page.evaluate(async ({ path, method, body }) => {
    const session = await fetch('/api/v1/session').then((r) => r.json());
    const response = await fetch(`/api/v1${path}`, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf_token },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    return { status: response.status, data: await response.json() };
  }, { path, method, body });
}

async function ensurePlan(page: Page): Promise<TodayView> {
  await page.goto('/');
  const initial = (await request<TodayView>(page, '/today')).data;
  if (!initial.initialized) {
    await page.getByLabel('计划起始日期', { exact: false }).fill(weekStart(addDays(initial.date, -14)));
    await page.getByRole('button', { name: '生成计划', exact: true }).click();
  }
  await expect(page.getByRole('heading', { name: '现在做什么', exact: true })).toBeVisible();
  return (await request<TodayView>(page, '/today')).data;
}

test('manual logging → effort heatmap → historical correction, with real overlap validation', async ({ page }, info) => {
  const today = await ensurePlan(page);
  const date = addDays(today.date, info.project.name === 'desktop' ? -2 : -3);
  await page.getByRole('button', { name: '快速补记', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: '补记投入' });
  await dialog.getByLabel('日期', { exact: false }).fill(date);
  await dialog.getByLabel('开始', { exact: false }).fill('09:00');
  await dialog.getByRole('textbox', { name: '结束', exact: true }).fill('10:30');
  await dialog.getByLabel('类别', { exact: false }).selectOption('coding');
  await dialog.getByRole('radio', { name: /深度投入/ }).check();
  await dialog.getByRole('button', { name: '保存记录' }).click();
  await expect(dialog).not.toBeVisible();
  for (const item of [{ start_time: '11:00', end_time: '13:00', level: 'normal' }, { start_time: '14:00', end_time: '15:00', level: 'low' }]) {
    const saved = await request(page, '/records', 'POST', { date, category: 'coding', ...item });
    expect(saved.status, JSON.stringify(saved.data)).toBe(201);
  }
  const overlap = await request(page, '/records', 'POST', { date, start_time: '09:30', end_time: '10:00', level: 'deep', category: 'coding' });
  expect(overlap.status).toBe(409);
  expect(overlap.data).toMatchObject({ error: { code: 'record_overlap' } });
  const summary = (await request<EffortSummary>(page, `/effort/summary?start=${date}&end=${date}`)).data;
  expect(summary.totals.raw_seconds).toBe(270 * 60);
  expect(summary.totals.effort_seconds).toBe(165 * 60);

  await page.goto('/effort');
  // Every local date has a stable, keyboard-accessible grid cell.
  await page.locator(`[role="gridcell"][data-date="${date}"]`).click();
  await expect(page.getByRole('button', { name: '修改记录', exact: true }).first()).toBeVisible();
  await page.getByRole('button', { name: '修改记录', exact: true }).first().click();
  await expect(page.getByRole('dialog', { name: '修改投入记录' })).toBeVisible();
  await page.getByRole('dialog', { name: '修改投入记录' }).getByRole('button', { name: '取消', exact: true }).click();
  // Selecting a day and opening an edit form must not itself change recorded time.
  const after = (await request<EffortSummary>(page, `/effort/summary?start=${date}&end=${date}`)).data;
  expect(after.totals).toEqual(summary.totals);
});

test('persistent single timer survives reload and another tab; stopping requires confirmation', async ({ page }) => {
  const today = await ensurePlan(page);
  const before = (await request<RecordList>(page, `/records?start=${today.date}&end=${today.date}`)).data.items.length;
  await page.getByRole('button', { name: '开始临时计时', exact: true }).click();
  await expect.poll(async () => (await request<TimerState>(page, '/timer')).data.active?.elapsed_seconds ?? 0).toBeGreaterThan(0);
  await page.getByRole('button', { name: '暂停', exact: true }).click();
  const first = (await request<TimerState>(page, '/timer')).data.active!;
  await page.reload();
  await expect(page.getByRole('button', { name: '继续', exact: true })).toBeVisible();
  const other = await page.context().newPage();
  await other.goto('/');
  const second = (await request<TimerState>(other, '/timer')).data.active!;
  expect(second.id).toBe(first.id);
  expect(second.elapsed_seconds).toBe(first.elapsed_seconds);
  const duplicate = await request(other, '/timer/start', 'POST', { category: 'coding' });
  expect(duplicate.status).toBe(409);
  await other.close();
  await page.getByRole('button', { name: '继续', exact: true }).click();
  await page.getByRole('button', { name: '停止并核对', exact: true }).click();
  const confirmation = page.getByRole('dialog', { name: '核对并确认这段计时' });
  await expect(confirmation).toBeVisible();
  expect((await request<RecordList>(page, `/records?start=${today.date}&end=${today.date}`)).data.items).toHaveLength(before);
  await confirmation.getByLabel('类别', { exact: false }).selectOption('coding');
  await confirmation.getByRole('button', { name: '确认记录', exact: true }).click();
  await expect(confirmation).not.toBeVisible();
  const records = (await request<RecordList>(page, `/records?start=${today.date}&end=${today.date}`)).data.items;
  expect(records).toHaveLength(before + 1);
  expect(records.filter((r) => r.source === 'timer').length).toBeGreaterThan(0);
});

test('weekly edit previews before save, and AI export/import/apply changes only future plans', async ({ page }, info) => {
  await ensurePlan(page);
  await page.goto('/week');
  await page.getByRole('button', { name: '下一周', exact: true }).click();
  await page.getByRole('button', { name: /^修改「/ }).first().click();
  const edit = page.getByRole('dialog');
  await edit.getByLabel('标题', { exact: false }).fill(`端到端测试：独立编码 ${info.project.name}`);
  await edit.getByRole('button', { name: '预览修改', exact: true }).click();
  await expect(edit.getByRole('button', { name: '确认保存', exact: true })).toBeEnabled();
  await edit.getByRole('button', { name: '确认保存', exact: true }).click();
  await expect(edit).not.toBeVisible();

  await page.goto('/ai');
  await page.getByRole('button', { name: '生成导出预览' }).click();
  await expect(page.getByRole('button', { name: '下载 context.json' })).toBeVisible();
  const context = (await request<ContextDoc>(page, '/ai/context')).data;
  const target = context.upcoming_plan.days.flatMap((day) => day.blocks).find((b) => b.kind === 'work' && b.proposal_editable)!;
  expect(target).toBeTruthy();
  const proposal = {
    ...context.proposal_header,
    proposal_id: await page.evaluate(() => crypto.randomUUID()),
    summary: '端到端：面试准备',
    operations: [{ op: 'update_block', block_id: target.id, changes: { title: `端到端：面试准备 ${info.project.name}` }, reason: '测试计划调整闭环' }],
  };
  await page.getByRole('tab', { name: '计划提案', exact: true }).click();
  await page.getByLabel('粘贴 proposal JSON').fill(JSON.stringify(proposal));
  await page.getByRole('button', { name: '校验并预览提案' }).click();
  await expect(page.getByRole('button', { name: '确认应用提案…' })).toBeEnabled();
  await page.getByRole('button', { name: '确认应用提案…' }).click();
  await page.getByRole('button', { name: '确认并应用', exact: true }).click();
  await expect(page.getByRole('dialog')).not.toBeVisible();
  await expect(page.getByRole('button', { name: '确认应用提案…' })).not.toBeVisible();
});

test('backup inspection and confirmed restore roundtrip keeps records and creates a safety backup', async ({ page }) => {
  const today = await ensurePlan(page);
  const recordsBefore = (await request<RecordList>(page, `/records?start=${today.date}&end=${today.date}`)).data.items;
  // Match the real download: never parse/re-serialize a checksummed backup in JavaScript.
  const backup = await page.evaluate(() => fetch('/api/v1/backup/export').then((response) => response.text()));
  expect(backup).not.toContain('csrf_token');
  await page.goto('/ai?tab=backup');
  await page.getByLabel('选择备份 JSON 文件').setInputFiles({ name: 'backup.json', mimeType: 'application/json', buffer: Buffer.from(backup) });
  await expect(page.getByRole('button', { name: '恢复这份备份…' })).toBeVisible();
  await page.getByRole('button', { name: '恢复这份备份…' }).click();
  await expect(page.getByRole('dialog', { name: '确认替换当前数据？' })).toBeVisible();
  await page.getByRole('button', { name: '确认恢复并替换' }).click();
  await expect(page.getByText(/恢复完成。恢复前的数据已保存为/)).toBeVisible();
  const recordsAfter = (await request<RecordList>(page, `/records?start=${today.date}&end=${today.date}`)).data.items;
  const ids = (items: RecordItem[]) => items.map((r) => r.id).sort();
  expect(ids(recordsAfter)).toEqual(ids(recordsBefore));
});

test('all populated pages work at phone width in light and dark modes', async ({ page }) => {
  await ensurePlan(page);
  await page.setViewportSize({ width: 375, height: 740 });
  for (const theme of ['light', 'dark']) {
    for (const path of ['/', '/week', '/effort', '/ai', '/ai?tab=settings', '/ai?tab=backup']) {
      await page.goto(path);
      await page.evaluate((mode) => document.documentElement.setAttribute('data-theme', mode), theme);
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
      await expect.poll(async () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    }
  }
});
