/** Display helpers and label tables for the AI collaboration & settings page. Pure functions, no React. */
import { formatMinutes } from '../../lib/format';
import { timeInTz, todayInTz, weekdayLabelZh, isValidDateStr } from '../../lib/time';

/** `2026-09-29 13:09` in the given IANA time zone; the raw value when it is not a parseable instant. */
export function formatInstant(ts: string | null | undefined, tz: string): string {
  if (!ts) return '—';
  if (Number.isNaN(new Date(ts).getTime())) return ts;
  return `${todayInTz(tz, ts)} ${timeInTz(ts, tz)}`;
}

/** `2026-09-30 周三`. */
export function formatDateWithWeekday(date: string | null | undefined): string {
  if (!date) return '—';
  return isValidDateStr(date) ? `${date} ${weekdayLabelZh(date)}` : date;
}

/** `+2小时`, `-30分`, `不变`. */
export function signedMinutes(minutes: number): string {
  if (minutes === 0) return '不变';
  return minutes > 0 ? `+${formatMinutes(minutes)}` : formatMinutes(minutes);
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function lookup(table: Record<string, string>, key: string | null | undefined, fallback = '—'): string {
  if (!key) return fallback;
  return table[key] ?? key;
}

const PROPOSAL_STATUS: Record<string, string> = { pending: '待确认', applied: '已应用', rejected: '已拒绝' };
export const proposalStatusLabel = (s: string) => lookup(PROPOSAL_STATUS, s);

const PROPOSAL_SOURCE: Record<string, string> = { api: 'API', cli: '命令行', ui: '网页导入' };
export const proposalSourceLabel = (s: string) => lookup(PROPOSAL_SOURCE, s);

const VALIDITY: Record<string, string> = { valid: '校验通过', invalid: '有问题', stale: '版本已过期' };
export const validityLabel = (s: string | null | undefined) => lookup(VALIDITY, s);

const OPS: Record<string, string> = {
  add_block: '新增',
  update_block: '修改',
  cancel_block: '取消',
  update_template: '改模板',
};
export const opLabel = (s: string) => lookup(OPS, s);

const CHANGE_OPS: Record<string, string> = { create: '新增', update: '修改', cancel: '取消', delete: '删除', restore: '恢复' };
export const changeOpLabel = (s: string | null | undefined) => lookup(CHANGE_OPS, s, '变更');

const DAY_TYPES: Record<string, string> = { focus: '主攻日', class: '上课日', recovery: '恢复日' };
export const dayTypeLabel = (s: string) => lookup(DAY_TYPES, s);

const VERSION_SOURCES: Record<string, string> = {
  seed: '初始化',
  manual: '手动编辑',
  proposal: 'AI 提案',
  undo: '撤销',
  settings: '设置',
  stable_phase: '进入稳定阶段',
  restore: '恢复备份',
};
export const versionSourceLabel = (s: string) => lookup(VERSION_SOURCES, s);

const ACTORS: Record<string, string> = { user: '你（网页）', api: 'API token', cli: '命令行', proposal: 'AI 提案', system: '系统' };
export const actorLabel = (s: string) => lookup(ACTORS, s);

const ENTITIES: Record<string, string> = {
  block: '计划块',
  template_set: '每周模板',
  setting: '设置',
  proposal: '提案',
  record: '实际投入',
  day_log: '每日复盘',
  plan: '计划',
  api_token: 'API token',
  backup: '备份',
};
export const entityLabel = (s: string) => lookup(ENTITIES, s);

const AUDIT_ACTIONS: Record<string, string> = {
  create: '创建',
  update: '修改',
  delete: '删除',
  apply: '应用',
  reject: '拒绝',
  rebase: '重新预览',
  rotate: '轮换',
  restore: '恢复',
  cancel: '取消',
};
export const auditActionLabel = (s: string) => lookup(AUDIT_ACTIONS, s);

const BLOCK_STATUSES: Record<string, string> = {
  planned: '已计划',
  done: '完成',
  partial: '部分完成',
  skipped: '跳过',
  cancelled: '已取消',
};
const BLOCK_KINDS: Record<string, string> = { work: '任务', class: '课程', break: '休息', flex: '机动容量' };
const DEPTHS: Record<string, string> = { deep: '深度块', regular: '常规块' };
const ORIGINS: Record<string, string> = { template: '来自模板', custom: '单独添加' };

/** Field names that appear in block/template before/after snapshots. */
export const FIELD_LABELS: Record<string, string> = {
  date: '日期',
  start_time: '开始',
  end_time: '结束',
  kind: '类型',
  title: '标题',
  category: '类别',
  definition_of_done: '完成条件',
  depth: '深度',
  protected: '受保护',
  course_code: '课程代码',
  location: '地点',
  status: '状态',
  origin: '来源',
  slot_key: '模板时段',
  template_set_id: '模板版本',
  effective_from: '生效日期',
  based_on: '基于模板',
  active: '启用',
  budget: '每周预算',
  slot_changes: '时段变更',
  flex_adjusted: '机动容量已调整',
  label: '名称',
  note: '备注',
};
export const fieldLabel = (key: string) => FIELD_LABELS[key] ?? key;

/** Fields that are bookkeeping, not something the user would compare. */
export const HIDDEN_DIFF_FIELDS = new Set(['id', 'customized']);

const WARNING_CODES: Record<string, string> = {
  class_day_load: '上课日 / 恢复日负荷',
  outside_window: '超出每日时间窗口',
};
export const warningLabel = (code: string) => lookup(WARNING_CODES, code);

const BACKUP_COUNTS: Record<string, string> = {
  settings: '设置项',
  plan_versions: '计划版本',
  plan_changes: '计划变更明细',
  template_sets: '每周模板',
  template_blocks: '模板时段',
  plan_blocks: '计划块',
  records: '实际投入记录',
  record_segments: '投入记录分段',
  timers: '计时器',
  timer_segments: '计时分段',
  day_logs: '每日复盘',
  audit_log: '审计记录',
  proposals: 'AI 提案',
};
export const backupCountLabel = (key: string) => lookup(BACKUP_COUNTS, key);

const BACKUP_KINDS: Record<string, string> = { 'pre-restore': '恢复前自动备份', manual: '手动备份' };
export const backupKindLabel = (key: string) => lookup(BACKUP_KINDS, key);

/** Human text for one snapshot value; `field` picks the right vocabulary. Always plain text. */
export function formatFieldValue(field: string, value: unknown, categoryLabel: (c: string) => string): string {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value === 'string') {
    switch (field) {
      case 'status':
        return lookup(BLOCK_STATUSES, value);
      case 'kind':
        return lookup(BLOCK_KINDS, value);
      case 'depth':
        return lookup(DEPTHS, value);
      case 'origin':
        return lookup(ORIGINS, value);
      case 'category':
        return `${categoryLabel(value)}（${value}）`;
      default:
        return value;
    }
  }
  if (typeof value === 'number') return String(value);
  if (field === 'budget' && isPlainObject(value)) {
    return Object.entries(value)
      .map(([k, v]) => `${k} ${typeof v === 'number' ? formatMinutes(v) : String(v)}`)
      .join('，');
  }
  if (field === 'slot_changes' && isPlainObject(value)) {
    return `调整 ${String(value.set ?? 0)} · 新增 ${String(value.add ?? 0)} · 移除 ${String(value.remove ?? 0)}`;
  }
  return JSON.stringify(value);
}

/** Keys whose values differ between two snapshots, in a stable, readable order. */
export function changedKeys(before: Record<string, unknown> | null | undefined, after: Record<string, unknown> | null | undefined): string[] {
  const keys = new Set([...Object.keys(before ?? {}), ...Object.keys(after ?? {})]);
  const order = Object.keys(FIELD_LABELS);
  return [...keys]
    .filter((k) => !HIDDEN_DIFF_FIELDS.has(k))
    .filter((k) => JSON.stringify(before?.[k] ?? null) !== JSON.stringify(after?.[k] ?? null))
    .sort((a, b) => {
      const ia = order.indexOf(a);
      const ib = order.indexOf(b);
      return (ia < 0 ? 999 : ia) - (ib < 0 ? 999 : ib);
    });
}
